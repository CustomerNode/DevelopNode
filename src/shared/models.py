"""The model list both layers need: what sessions have confirmed, plus the
models the picker always offers.

The Session Engine records every model a CLI confirms
(:func:`record_confirmed_model`), and falls back to :func:`known_model_ids`
when a session's own CLI does not report the models it can run (the usage
limit auto-switch, ``SessionManager._newest_model_of``).

``src/web/routes/live_api.py`` builds ``/api/models`` from these and rebuilds
it whenever :func:`sources_stamp` changes, so a model the Session Engine
records (every model a session's CLI reports) or a line added to
``model_list.json`` reaches the picker with no restart.
"""

import json
import re
from pathlib import Path

from shared.paths import REPO_ROOT

CONFIRMED_MODELS_FILE = REPO_ROOT / "confirmed_models.json"

# The models offered before any session has run them.  A data file, read
# again whenever it changes, so editing it never needs a restart.
MODEL_LIST_FILE = Path(__file__).resolve().with_name("model_list.json")

KNOWN_FAMILIES = ("fable", "opus", "sonnet", "haiku")

_VALID_ID = re.compile(r"claude-[A-Za-z0-9-]+")

# Last good parse of MODEL_LIST_FILE, keyed by its (mtime, size).  A broken
# edit keeps the previous list instead of emptying the picker.
_list_cache: dict = {"stamp": None, "data": {"always_offer": [], "fallback": []}}


def _stamp(path: Path):
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _model_list() -> dict:
    stamp = _stamp(MODEL_LIST_FILE)
    if stamp != _list_cache["stamp"]:
        try:
            raw = json.loads(MODEL_LIST_FILE.read_text())
            data = {}
            for key in ("always_offer", "fallback"):
                data[key] = [
                    {"id": m["id"], "name": m.get("name") or _display_name(m["id"])}
                    for m in raw.get(key, [])
                    if isinstance(m, dict) and _VALID_ID.fullmatch(str(m.get("id", "")))
                ]
            _list_cache["data"] = data
        except Exception:
            pass
        _list_cache["stamp"] = stamp
    return _list_cache["data"]


def always_offer_models() -> list:
    """Offered even when a same-family model is already known (newly
    launched ones).  Fresh copies, safe to mutate."""
    return [dict(m) for m in _model_list()["always_offer"]]


def fallback_known_models() -> list:
    """Used for a family nothing else represents.  Newest first per family."""
    return [dict(m) for m in _model_list()["fallback"]]


def sources_stamp() -> tuple:
    """Changes whenever a file the model list is built from changes, so a
    cached list can be rebuilt the moment a new model is recorded or listed."""
    return (_stamp(CONFIRMED_MODELS_FILE), _stamp(MODEL_LIST_FILE))


def load_confirmed_models() -> dict:
    """``{model_id: display_name}`` from the confirmed-models file.  Entries
    that are not plain SDK ids (an old ``[1m]`` write) are left out."""
    try:
        if CONFIRMED_MODELS_FILE.exists():
            raw = json.loads(CONFIRMED_MODELS_FILE.read_text())
            if isinstance(raw, dict):
                return {k: v for k, v in raw.items() if _VALID_ID.fullmatch(str(k))}
    except Exception:
        pass
    return {}


def _display_name(model_id: str) -> str:
    """``claude-sonnet-4-6-20251022`` -> ``Sonnet 4.6``."""
    name = re.sub(r"-\d{8}$", "", model_id).replace("claude-", "")
    parts = name.split("-")
    family = parts[0].capitalize()
    version = ".".join(parts[1:]) if len(parts) > 1 else ""
    return f"{family} {version}".strip()


def _clean_id(model_id: str) -> str:
    model_id = re.sub(r"\[[^\]]*\]", "", model_id or "").strip()
    return model_id if _VALID_ID.fullmatch(model_id) else ""


def record_confirmed_models(model_ids) -> bool:
    """Add CLI-confirmed model ids to the persistent list in one write.

    The CLI reports ``[1m]`` (and other bracketed markers) on its model id;
    the list stores SDK-valid ids only, so markers are stripped and anything
    that is not ``claude-<name>`` is ignored.  Returns True when the file
    changed.  Never raises.
    """
    try:
        confirmed = load_confirmed_models()
        added = False
        for mid in model_ids or ():
            mid = _clean_id(mid)
            if mid and mid not in confirmed:
                confirmed[mid] = _display_name(mid)
                added = True
        if added:
            CONFIRMED_MODELS_FILE.write_text(json.dumps(confirmed, indent=2))
        return added
    except Exception:
        return False


def record_confirmed_model(model_id: str) -> None:
    """One id; see :func:`record_confirmed_models`.  Never raises."""
    if model_id:
        record_confirmed_models([model_id])


def known_model_ids() -> list:
    """The ids the web's fast model list (``_build_models_quickly``) holds:
    confirmed, plus always-offered, plus a fallback for any family still
    missing.  Order is not meaningful.  Never raises."""
    try:
        ids = list(load_confirmed_models())
    except Exception:
        ids = []
    for extra in always_offer_models():
        if extra["id"] not in ids:
            ids.append(extra["id"])
    present = {fam for fam in KNOWN_FAMILIES if any(fam in mid for mid in ids)}
    for fallback in fallback_known_models():
        fam = next((f for f in KNOWN_FAMILIES if f in fallback["id"]), None)
        if fam and fam not in present and fallback["id"] not in ids:
            ids.append(fallback["id"])
            present.add(fam)
    return ids
