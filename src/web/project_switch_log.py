"""Project switch log: every change of the active project, and the folder
each new session starts in, written to ``logs/project_switches.log``.

Why: a session typed in one project can start in another when the active
project drifts (a second window, the All projects view, a stale browser
value).  Nothing recorded those switches, so the drift could not be traced
after the fact.  Each line says when, who switched (server function or
browser code path), from what, to what, and why.

A new session whose folder differs from the project on screen is logged as
``MISMATCH``, so the line to look for is easy to find.

The file is size-capped: past ``_MAX_BYTES`` it rolls to ``.1`` (one old
copy kept).  Failures never raise: this is a record, not load-bearing state.
"""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

_LOG_DIR = Path(__file__).resolve().parents[2] / "logs"
_LOG_NAME = "project_switches.log"
_MAX_BYTES = 1024 * 1024
_lock = threading.Lock()


def log_file() -> Path:
    return _LOG_DIR / _LOG_NAME


def _clip(v, n: int = 300) -> str:
    s = str(v if v is not None else "")
    s = s.replace("\r", " ").replace("\n", " | ")
    return s if len(s) <= n else s[: n - 1] + "…"


def write(kind: str, **fields) -> None:
    """Append one line: time, kind, then key=value pairs in the given order."""
    parts = [time.strftime("%Y-%m-%d %H:%M:%S"), f"[{_clip(kind, 40)}]"]
    for k, v in fields.items():
        if v is None or v == "":
            continue
        parts.append(f"{k}={_clip(v, 1200 if k == 'stack' else 300)}")
    line = " ".join(parts) + "\n"
    with _lock:
        try:
            _LOG_DIR.mkdir(parents=True, exist_ok=True)
            p = log_file()
            if p.exists() and p.stat().st_size > _MAX_BYTES:
                old = p.with_suffix(p.suffix + ".1")
                try:
                    old.unlink()
                except OSError:
                    pass
                p.rename(old)
            with open(p, "a", encoding="utf-8") as fh:
                fh.write(line)
        except OSError:
            pass


def _caller(depth: int) -> str:
    """``module.function:line`` of the code that asked for the switch."""
    try:
        f = sys._getframe(depth)
        mod = f.f_globals.get("__name__", "?")
        return f"{mod}.{f.f_code.co_name}:{f.f_lineno}"
    except Exception:
        return "?"


def server_switch(old: str, new: str) -> None:
    """Called from ``config.set_active_project`` on a real change."""
    if old == new:
        return
    write("server", old=old or "(none)", new=new or "(none)",
          by=f"{_caller(3)} <- {_caller(4)}")


def session_start(session_id: str, cwd: str, cwd_project: str, server_project: str,
                  ui_project: str = "", ui_label: str = "", all_view=None,
                  window: str = "") -> None:
    """Called when a new session starts: the folder it was given against the
    project the person had on screen.  ``ui_project`` is the browser's stored
    project; ``ui_label`` is the name drawn on the project button."""
    ref = ui_project or server_project
    mismatch = bool(cwd_project and ref and cwd_project.lower() != ref.lower())
    write("session-start MISMATCH" if mismatch else "session-start",
          session=session_id, cwd=cwd or "(none)", cwd_project=cwd_project,
          ui_project=ui_project, ui_label=ui_label,
          all_view=None if all_view is None else ("yes" if all_view else "no"),
          server_project=server_project, window=window)


_SID_OK = frozenset("0123456789abcdefABCDEF-")


def session_own_cwd(session_id: str) -> str:
    """The folder a saved session runs in: the folder of the project its
    transcript is filed under.  Looks in every project folder (a session id
    is unique).

    The project folder decides, not the first ``cwd`` the transcript
    records: a session moved to another project (a sub-project made for it)
    keeps its old folder on every earlier line, and waking it there filed it
    back under the project it left.  In order: the project folder's name
    decoded to an existing directory (read from the disk, so its spelling is
    real), else a recorded ``cwd`` among the first lines whose encoding is
    that name, else the first recorded ``cwd`` (a name that decodes to no
    folder).  '' when there is no transcript."""
    if not session_id or len(session_id) > 64 or not set(session_id) <= _SID_OK:
        return ""
    import json
    from . import config as _cfg
    base = Path(_cfg._CLAUDE_PROJECTS)
    try:
        dirs = [d for d in base.iterdir() if d.is_dir()]
    except OSError:
        return ""
    for d in dirs:
        f = d / f"{session_id}.jsonl"
        if not f.is_file():
            continue
        home = d.name.lower()
        try:
            decoded = _cfg._decode_project(d.name)
        except Exception:
            decoded = ""
        if decoded and _cfg._encode_cwd(decoded).lower() == home and Path(decoded).is_dir():
            return decoded
        first = ""
        try:
            with open(f, encoding="utf-8", errors="replace") as fh:
                for i, line in enumerate(fh):
                    if i > 200:
                        break
                    if '"cwd"' not in line:
                        continue
                    try:
                        cwd = json.loads(line).get("cwd")
                    except ValueError:
                        continue
                    if not isinstance(cwd, str) or not cwd:
                        continue
                    if _cfg._encode_cwd(cwd).lower() == home and Path(cwd).is_dir():
                        return cwd
                    if not first and Path(cwd).is_dir():
                        first = cwd
        except OSError:
            return ""
        if first:
            return first
        # Nothing this name or this transcript records exists here (a
        # transcript carried over from another machine): the same directory
        # may be filed under a second, local name, so keep looking.
    return ""


def client_event(data: dict, remote: str = "") -> None:
    """A switch the browser made or saw (POST /api/project-switch-log)."""
    if not isinstance(data, dict):
        return
    write("client " + _clip(data.get("event") or "switch", 30),
          old=data.get("old"), new=data.get("new"), reason=data.get("reason"),
          label=data.get("label"), all_view=data.get("all_view"),
          window=data.get("window"), url=data.get("url"), remote=remote,
          stack=data.get("stack"))
