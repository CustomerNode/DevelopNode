"""Starting a task whose waits are met.

``src/web/task_waits.py`` holds the rules and the record; this module reads
the board, decides whether a released task may start now, and starts its
orchestrator session the way the queue's Start button does.

A released task is held, not dropped, while any of these stands (the
reason is shown on the board and the next pass tries again):

- automatic starts are switched off (preference ``task_auto_start``);
- the project does not use private working copies: a session nobody is
  watching must not edit the folder the app and other sessions run from;
- a weekly usage warning nobody has answered is open;
- as many sessions are working as the cap allows (preference
  ``task_auto_start_max_working``), or the Session Engine did not say how
  many are (unknown counts as full).

Passes run when a route moves a task and from one background thread every
``TICK_SECONDS``.  Every start goes through ``task_waits.claim``, so two
passes at once start one session.

The session's first message is the same request the Start button sends,
under one plain line saying it started by itself.  It is not marked as an
automated message: the end-of-turn rules tie a decision to a request, and
an automated mark would leave the session with none.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from pathlib import Path

from . import task_waits as tw

log = logging.getLogger(__name__)

TICK_SECONDS = 60
RECOVER_AFTER_S = 600     # a claim this old with no session tied was interrupted, not in flight
CLAUDE_PROJECTS = Path.home() / ".claude" / "projects"
DEFAULT_CAP = 3
PREF_ON = "task_auto_start"
PREF_CAP = "task_auto_start_max_working"
_BUSY = ("working", "starting")

AUTOMATED_NOTE = ("## This session was started automatically\n\n"
                  "Nobody pressed Start. DevelopNode started this task's session because every task it waited on "
                  "was marked Complete by the person: {names}. Work as you would for a person who is not watching: "
                  "state what done means before your first change, and put anything that needs the person on your "
                  "summary card.")


def started_line(names: list) -> str:
    return "Started automatically: every task this one waited on is Complete (" + ", ".join(names or ["its tasks"]) + ")."


def _pref(key, default):
    try:
        from .config import get_kanban_config
        return get_kanban_config().get(key, default)
    except Exception:
        return default


def cap() -> int:
    try:
        n = int(_pref(PREF_CAP, DEFAULT_CAP))
    except (TypeError, ValueError):
        n = DEFAULT_CAP
    return max(1, min(n, 50))


def working_count(session_manager):
    """How many sessions are working now, or None when the engine did not say."""
    try:
        from . import needs_you
        states = needs_you.live_states(session_manager)
    except Exception:
        return None
    if not isinstance(states, list):
        return None
    return sum(1 for s in states if str(s.get("state") or "").lower() in _BUSY)


def _usage_warning() -> bool:
    try:
        from . import usage_pace
        return any(e.get("kind") == "fast_day" for e in usage_pace.pending())
    except Exception:
        return False


def _copies_on(cwd: str) -> bool:
    try:
        from shared import working_copy
        return bool(cwd) and working_copy.on_for(cwd) is not None
    except Exception:
        return False


def _cwd(folder: str) -> str:
    if not folder:
        return ""
    try:
        from .config import _decode_project
        return _decode_project(folder) or ""
    except Exception:
        return ""


def hold_reason(session_manager, cwd: str, extra_working: int = 0) -> str:
    """Why a released task may not start now, in words for the board; ``""``
    when it may.  *extra_working* counts the sessions this pass has started
    already: the engine's states are read through a short cache."""
    if _pref(PREF_ON, True) is False:
        return "Automatic starts are switched off."
    if not _copies_on(cwd):
        return "Nothing starts by itself here: private working copies are off for this project."
    if _usage_warning():
        return "Holding while the weekly usage warning stands."
    n = working_count(session_manager)
    if n is None:
        return "Holding: the Session Engine did not say how many sessions are working."
    limit = cap()
    if n + extra_working >= limit:
        return f"Holding until a session finishes: {n + extra_working} are working and the cap is {limit}."
    return ""


def board_view(repo, board: str) -> dict:
    """The board as the rules need it: every task's status, the top-level
    tasks' titles, and a test for whether a task has a work session."""
    got = repo.get_board(board)
    tasks = [t for group in (got.get("tasks") or {}).values() for t in group]
    statuses = {t.id: (t.status.value if hasattr(t.status, "value") else str(t.status)) for t in tasks}
    tops = {t.id: t.title or "" for t in tasks if not t.parent_id}
    seen: dict = {}

    def has_session(task_id: str) -> bool:
        if task_id not in seen:
            try:
                seen[task_id] = any(getattr(ts, "session_type", "session") == "session"
                                    for ts in repo.get_task_sessions(task_id))
            except Exception:
                seen[task_id] = True        # unknown: never start a second session
        return seen[task_id]

    return {"statuses": statuses, "tops": tops, "has_session": has_session}


def _emit(event: str, data) -> None:
    """Tell open pages a task changed, so the board and the queue redraw."""
    try:
        from . import socketio
        socketio.emit(event, data.to_dict() if hasattr(data, "to_dict") else data)
    except Exception:
        pass


def _start(app, repo, board: str, folder: str, task_id: str, after: list, titles: dict) -> dict:
    from . import workflow_queue as wq
    from .kanban.context_builder import build_task_context
    sm = app.session_manager
    new_id = str(uuid.uuid4())
    if not tw.claim(board, task_id, new_id, after):
        return {"task_id": task_id, "skipped": "already claimed"}
    names = [titles[u] for u in after if titles.get(u)]
    try:
        task = repo.get_task(task_id)
        if task is None:
            raise ValueError("the task is gone")
        try:
            context = build_task_context(repo, task_id, daemon_client=sm)
        except ValueError:
            context = ""
        system = (context + "\n\n" if context else "") + wq.orchestrator_prompt(task_id, new_id) + "\n\n" + \
            AUTOMATED_NOTE.format(names=", ".join(names) or "its tasks")
        result = sm.start_session(session_id=new_id, prompt=started_line(names) + "\n\n" + wq.ORCHESTRATOR_START,
                                  cwd=_cwd(folder), name=(task.title or "")[:80], system_prompt=system)
        ok = isinstance(result, dict) and bool(result.get("ok"))
        err = "" if ok else str((result.get("error") if isinstance(result, dict) else "") or "the session did not start")
    except Exception as e:  # noqa: BLE001 - a start that raises is a start that failed
        ok, err = False, f"{type(e).__name__}: {e}"
    if not ok:
        tw.unclaim(board, task_id, err)
        log.warning("task waits: automatic start of %s failed: %s", task_id, err)
        return {"task_id": task_id, "error": err}
    _tie(repo, board, task_id, new_id)
    log.info("task waits: started %s for task %s after %s", new_id, task_id, ", ".join(after))
    return {"task_id": task_id, "session_id": new_id}


def _tie(repo, board: str, task_id: str, session_id: str) -> None:
    """Tie a started session to its task and settle the claim."""
    from .kanban.state_machine import handle_session_start
    repo.link_session(task_id, session_id, "session")
    try:
        updated = handle_session_start(repo, task_id, session_id=session_id)
    except Exception:
        updated = repo.get_task(task_id)
    tw.mark_linked(board, task_id, session_id)
    _emit("kanban_task_updated", updated)


def _transcript_ids(session_id: str, folder: str) -> list:
    """The ids a started session can be found under: its own, and the one the
    Session Engine or the project recorded when the CLI renamed it."""
    ids = [session_id]
    try:
        from shared import session_names
        new = session_names.load_engine_aliases().get(session_id)
        if new:
            ids.append(str(new))
        if folder:
            remaps = session_names.load_remaps_at(session_names.remaps_path(CLAUDE_PROJECTS / folder))
            new = remaps.get(session_id) if isinstance(remaps, dict) else None
            if isinstance(new, str) and new:
                ids.append(new)
    except Exception:
        pass
    return ids


def session_began(session_manager, session_id: str, folder: str):
    """Did the session a claim names begin?  True when the Session Engine
    knows it or a transcript exists for it, False when the engine answered
    that it does not know it and no transcript exists, None when that cannot
    be told (the engine did not answer, or the folders could not be read)."""
    ids = _transcript_ids(session_id, folder)
    unknown = True
    for sid in ids:
        try:
            state = session_manager.get_session_state(sid)
        except Exception:
            return None
        if isinstance(state, dict) and state.get("ok") is False:
            return None                     # no answer is not "no such session"
        if state is not None:
            unknown = False
    if not unknown:
        return True
    try:
        for d in CLAUDE_PROJECTS.iterdir():
            if d.is_dir() and any((d / f"{sid}.jsonl").exists() for sid in ids):
                return True
    except OSError:
        return None
    return False


def recover(app, repo, board: str, folder: str, data: dict, view: dict, now: float | None = None) -> list:
    """Settle the claims a stop left between the claim and the link
    (``task_waits.stranded``): tie the session when it began, free the claim
    (one try counted) when it surely did not, leave it when nobody can say.
    A start whose outcome is uncertain is never repeated."""
    now = time.time() if now is None else now
    out = []
    for task_id, sid in tw.stranded(data, view["statuses"], view["has_session"], now, RECOVER_AFTER_S):
        began = session_began(app.session_manager, sid, folder) if sid else False
        if began is True:
            try:
                _tie(repo, board, task_id, sid)
            except Exception as e:  # noqa: BLE001 - try again next pass
                out.append({"task_id": task_id, "held": f"Could not tie its session yet: {type(e).__name__}"})
                continue
            log.info("task waits: tied interrupted start %s to task %s", sid, task_id)
            out.append({"task_id": task_id, "session_id": sid, "recovered": True})
        elif began is False:
            if tw.unclaim(board, task_id, "the automatic start was interrupted before its session began",
                          session_id=sid):
                log.info("task waits: freed interrupted start of task %s", task_id)
                out.append({"task_id": task_id, "freed": True})
        else:
            out.append({"task_id": task_id, "held": "Checking whether an interrupted automatic start began."})
    return out


def evaluate(app, repo, board: str, folder: str = "") -> list:
    """One pass over a board: start every task an automatic start is owed
    to, or say why it is held.  Returns one result per such task."""
    data = tw.load(board)
    if not data["waits"]:
        return []
    folder = folder or data["folder"]
    view = board_view(repo, board)
    out = recover(app, repo, board, folder, data, view)
    if out:
        data, view = tw.load(board), board_view(repo, board)
    due = tw.to_start(data, view["statuses"], view["has_session"])
    begun = 0
    for task_id in due:
        why = hold_reason(app.session_manager, _cwd(folder), extra_working=begun)
        if why:
            out.append({"task_id": task_id, "held": why})
            continue
        res = _start(app, repo, board, folder, task_id, list(data["waits"].get(task_id) or []), view["tops"])
        if res.get("session_id"):
            begun += 1
        out.append(res)
    return out


def status_changed(app, repo, board: str, folder: str, task_id: str, status: str, by: str) -> None:
    """A route moved a task.  Records who gave a Complete at once; the pass
    that starts what it released runs on its own thread so the route
    answers without waiting for a session to start."""
    tw.note_status(board, task_id, status, by, folder=folder)
    if status != tw.COMPLETE or by != "person":
        return
    _in_background(app, board, folder)


def _in_background(app, board: str, folder: str) -> None:
    if getattr(app, "testing", False):
        _pass(app, board, folder)
        return
    threading.Thread(target=_pass, args=(app, board, folder), daemon=True, name="task-waits-pass").start()


def _pass(app, board: str, folder: str) -> list:
    try:
        from .db import create_repository
        with app.app_context():
            return evaluate(app, create_repository(), board, folder)
    except Exception:
        log.warning("task waits: a pass over %s failed", board, exc_info=True)
        return []


def start(app) -> None:
    """The background pass: held starts are tried again every
    ``TICK_SECONDS``.  Never in a test app."""
    def loop():
        while True:
            time.sleep(TICK_SECONDS)
            for board in tw.boards():
                if tw.load(board)["waits"]:
                    _pass(app, board, "")
    threading.Thread(target=loop, daemon=True, name="task-waits-tick").start()
