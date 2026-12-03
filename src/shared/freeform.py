"""Freeform: the per-session switch and the local files behind it.

Freeform is an optional extra tab on the summary, placed after the existing
three; its text is composed the way a normal conversational answer is.  Whether
a session writes and is held to it is decided ONCE, when the session is first
launched, and then fixed for the session's life: a session never changes
rules mid-conversation, and a session with no record is a session that never
had the feature.

This module holds only what both halves of the app need and nothing about the
rules themselves (those live in ``engine/freeform_rules.py``):

* the two environment names and the config keys,
* the capture store, ``data/session_freeform.json``, written once per session at
  launch (first write wins) and read on every resume, wake and reattach.  It
  is NOT kept in ``session_durable``: that record is deleted on Sleep, and a
  value fixed for the session's life must survive it,
* the system-level emergency disable, and
* the paths and the appender of the two local, gitignored logs (the
  unfinished-work observation log and the summary-tab-use log).

Every file operation here swallows its errors: a switch or a log that cannot be
read or written must never stop a session from launching or a turn from ending.
An unreadable store means OFF, never a raised exception.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

#: Set to "1" in the environment of a CLI whose session captured Freeform ON.
#: The self-check and the settings-file hook run inside that CLI and read it;
#: the engine's own stop never does, it holds the captured value itself.
ENV_SESSION = "VIBENODE_FREEFORM_SESSION"
#: Set to "1" to retire Freeform for every session at once without a code change.
ENV_DISABLE = "VIBENODE_FREEFORM_DISABLE"

#: ``kanban_config.json`` keys (config file only; none is in the settings form).
CONFIG_DEFAULT = "freeform_default"
CONFIG_DISABLE = "freeform_emergency_disable"
CONFIG_UNFINISHED_MODE = "freeform_unfinished_mode"

_DATA = Path(__file__).resolve().parents[2] / "data"
#: Module globals so a test can point them at a sandbox (like ``session_durable.DURABLE_DIR``).
STORE_PATH: Path = _DATA / "session_freeform.json"
OBSERVATION_PATH: Path = _DATA / "freeform_observation.jsonl"
TAB_USE_PATH: Path = _DATA / "summary_tab_use.jsonl"

#: A local log is rotated once it passes this size (one older file is kept).
LOG_CAP_BYTES = 1_000_000

_lock = threading.Lock()
_warned: set = set()


def _warn_once(key: str, msg: str, *args) -> None:
    if key not in _warned:
        _warned.add(key)
        logger.warning(msg, *args)


def _config() -> dict:
    try:
        from shared.config import get_kanban_config   # cached 10 s (PERF-CRITICAL #11): never bypassed
        return get_kanban_config()
    except Exception:
        return {}


def config_default() -> bool:
    """What a NEW session captures when its launch does not say: the
    ``freeform_default`` key, ON only when it is exactly true."""
    return _config().get(CONFIG_DEFAULT) is True


def emergency_disabled() -> bool:
    """True while the system-level emergency disable is on (environment or
    config).  Read at every stop, so it takes effect within one config-cache
    period and needs no restart, code change or migration."""
    if os.environ.get(ENV_DISABLE, "") == "1":
        return True
    return _config().get(CONFIG_DISABLE) is True


def unfinished_mode() -> str:
    """``"observe"`` (the default) or ``"enforce"``; any other value is observe."""
    return "enforce" if _config().get(CONFIG_UNFINISHED_MODE) == "enforce" else "observe"


def session_env_on() -> bool:
    """Whether the CLI this process runs in was launched by a session that captured ON."""
    return os.environ.get(ENV_SESSION, "") == "1"


# ── The capture store ────────────────────────────────────────────────────

def _read_store() -> dict:
    try:
        raw = STORE_PATH.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError:
        return {}
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return data
        raise ValueError("not an object")
    except ValueError:
        # Moved aside once and treated as empty: every session then reads OFF.
        try:
            os.replace(STORE_PATH, STORE_PATH.with_name(STORE_PATH.name + ".corrupt"))
        except OSError:
            pass
        _warn_once("store-corrupt", "Freeform: %s was not readable and was moved aside; "
                                    "sessions without a record are OFF", STORE_PATH.name)
        return {}


def _write_store(data: dict) -> bool:
    try:
        STORE_PATH.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".freeform.", suffix=".tmp", dir=str(STORE_PATH.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=1, sort_keys=True)
            os.replace(tmp, STORE_PATH)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        return True
    except Exception as e:   # noqa: BLE001 - a store that cannot be written never stops a launch
        _warn_once("store-write", "Freeform: could not write %s (%s)", STORE_PATH.name, e)
        return False


def capture(session_id: str, on: bool, source: str = "default") -> bool:
    """Record the session's value.  The FIRST write for an id wins: a later
    call for the same id never changes it.  Returns the value now on record
    (the new one, or the one that was already there)."""
    if not session_id:
        return bool(on)
    with _lock:
        data = _read_store()
        rec = data.get(session_id)
        if isinstance(rec, dict) and isinstance(rec.get("on"), bool):
            return rec["on"]
        data[session_id] = {"on": bool(on), "ts": round(time.time()), "src": str(source)[:16]}
        if not _write_store(data) and on:
            # A value that cannot be stored cannot be read back by a resume, which would then judge the
            # session OFF while it still obeys instructions that taught it Freeform.  So the session
            # starts OFF too: one consistent state, and the log says why.
            logger.warning("Freeform: session %s could not be captured (store not writable); "
                           "it starts with Freeform OFF", session_id[:12])
            return False
    return bool(on)


def lookup(session_id: str) -> Optional[bool]:
    """The value captured for this session, or None when there is no record
    (a session that predates the feature, or a store that was lost: OFF for
    life).  Follows the engine's id aliases in both directions, so a record
    filed under a launch id is found under the CLI's id and the other way."""
    if not session_id:
        return None
    with _lock:
        data = _read_store()
    ids = [session_id]
    try:
        from shared.session_names import load_engine_aliases
        for old, rec in (load_engine_aliases() or {}).items():
            new = rec.get("new_id") if isinstance(rec, dict) else rec
            if old == session_id and new:
                ids.append(new)
            elif new == session_id:
                ids.append(old)
    except Exception:
        pass
    for i in ids:
        rec = data.get(i)
        if isinstance(rec, dict) and isinstance(rec.get("on"), bool):
            return rec["on"]
    return None


def copy_record(old_id: str, new_id: str) -> None:
    """When a session adopts the CLI's real id, its record follows."""
    if not old_id or not new_id or old_id == new_id:
        return
    with _lock:
        data = _read_store()
        rec = data.get(old_id)
        if isinstance(rec, dict) and new_id not in data:
            data[new_id] = dict(rec)
            _write_store(data)


# ── Local logs ───────────────────────────────────────────────────────────

def append_line(path: Path, record: dict) -> bool:
    """Append one JSON object as a line; rotate at ``LOG_CAP_BYTES`` keeping
    one older file.  Never raises."""
    try:
        line = json.dumps(record, ensure_ascii=True, separators=(",", ":"))   # ASCII escapes: a lone surrogate in text can never fail the write
        with _lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                if path.exists() and path.stat().st_size > LOG_CAP_BYTES:
                    os.replace(path, path.with_name(path.name + ".1"))
            except OSError:
                pass
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        return True
    except Exception as e:   # noqa: BLE001
        _warn_once("log-" + path.name, "Freeform: could not write %s (%s)", path.name, e)
        return False
