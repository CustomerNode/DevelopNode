"""A record of every time a session changes project, and why.

Why this exists.  A session belongs to a project by which
``~/.claude/projects/<encoded>/`` folder its transcript lives in, and the
Claude CLI files it under whatever folder it was started in.  So a session can
end up listed under two projects, and nothing recorded why.  This log keeps
the cause of each change so it can be traced after the fact.

Two kinds of change are recorded:

* ``moved``: the transcript was moved to another project (the Move action).
* ``resumed_elsewhere``: the session was started again in a working folder
  that is not its home project, so the CLI begins filing it there too.

Each line of ``data/project_moves.jsonl`` is one JSON object:
``{ts, session_id, kind, from, to, reason, caller}``.  ``caller`` names the
VibeNode code path that asked for the change, so a change nobody chose can be
traced to the button, route or wake that caused it.

Stdlib only.  Never raises: losing a log line must never break a move or wake.
"""

from __future__ import annotations

import json
import os
import threading
import time
import traceback
from pathlib import Path

from shared.logfiles import rotate_if_over

_LOG = Path(__file__).resolve().parents[2] / "data" / "project_moves.jsonl"
_MAX_BYTES = 2 * 1024 * 1024
_lock = threading.Lock()


def log_path() -> Path:
    return _LOG


def _same_folder(a: str, b: str) -> bool:
    return os.path.normcase(os.path.normpath(a or "")) == \
        os.path.normcase(os.path.normpath(b or ""))


_REPO = os.path.normcase(os.path.realpath(Path(__file__).resolve().parents[2]))


def _norm(path: str) -> str:
    return os.path.normcase(os.path.realpath(path)) if path else ""


def _caller(skip_file: str) -> str:
    """The nearest VibeNode frames outside this module and the caller's own
    file, newest last, e.g. ``src/web/routes/sessions_api.py:1450
    api_move_session``.  Library and standard-library frames are left out.
    """
    here, skip = _norm(__file__), _norm(skip_file)
    out = []
    for fr in traceback.extract_stack()[:-1]:
        f = _norm(fr.filename)
        if f in (here, skip) or not f.startswith(_REPO + os.sep):
            continue
        rel = f[len(_REPO) + 1:].replace(os.sep, "/")
        if "site-packages/" in rel or rel.startswith("."):
            continue
        out.append("%s:%d %s" % (rel, fr.lineno, fr.name))
    return " > ".join(out[-3:])


def record(session_id: str, kind: str, from_: str, to: str,
           reason: str = "", caller_file: str = "") -> bool:
    """Append one project change.  Returns True when written.

    Skips a change whose two sides are the same folder.  Never raises.
    """
    try:
        if not session_id or not to or _same_folder(from_, to):
            return False
        entry = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "session_id": session_id,
            "kind": kind,
            "from": from_ or "",
            "to": to,
            "reason": reason or "",
            "caller": _caller(caller_file),
        }
        line = json.dumps(entry, ensure_ascii=False) + "\n"
        with _lock:
            _LOG.parent.mkdir(parents=True, exist_ok=True)
            rotate_if_over(_LOG, _MAX_BYTES, 1)
            with open(_LOG, "a", encoding="utf-8") as fh:
                fh.write(line)
        return True
    except Exception:
        return False


def history(session_id: str = "", limit: int = 200) -> list:
    """Recorded changes, newest last; one session's when ``session_id`` is
    given.  Never raises."""
    rows = []
    try:
        with open(_LOG, "r", encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if session_id and row.get("session_id") != session_id:
                    continue
                rows.append(row)
    except OSError:
        return []
    return rows[-limit:]
