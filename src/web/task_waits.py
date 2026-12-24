"""Tasks that wait on tasks (the Workflow queue).

A top-level Workflow task can wait on other top-level tasks of the same
board.  A wait is met when the task waited on is Complete and that Complete
was given by the person.  A task whose waits are all met is released; the
release that follows a Complete starts the task's session for it, once
(``src/web/task_autostart.py``).

What is kept, per board, in one JSON file (``data/task_waits/<board>.json``):

  waits    task id -> the ids it waits on
  saved    task id -> when that list was last saved (epoch seconds)
  given    task id -> {"by": "person" | "session", "at": epoch}: who gave
           its Complete
  started  task id -> {"session_id", "at", "after": [ids]}: its automatic
           start, claimed BEFORE the session is started
  failed   task id -> {"error", "at", "tries"}: automatic starts that failed
  folder   the encoded project folder the board's sessions run in, so a
           background pass can start a session without a request

The board's own store (a local database or a hosted one) is not changed, so
there is no migration and both stores behave the same; the file is local to
this machine, as the queue's saved order is.

Rules that are load-bearing:

- **Only the person's Complete meets a wait.**  A Complete a session gave
  through the AI status route is recorded as the session's and meets
  nothing until the person confirms it.  A Complete with no record of who
  gave it (it was Complete before the record existed, or it was moved on
  another machine) meets nothing either until the person confirms it:
  missing evidence is never read as the person's word.
- **An automatic start follows a Complete, never an edit of the list.**  A
  task is released for an automatic start only when a Complete it waited
  on came after its list was saved; saving a list whose tasks are all
  Complete already starts nothing.
- **Exactly once.**  The start is claimed in the file, under the lock,
  before the session is started; a second pass finds the claim.  The claim
  is marked ``linked`` once the session is tied to the task.  A claim left
  unlinked by a stop in between is settled by a later pass
  (``task_autostart.recover``): the session it names is tied to the task
  when it exists, the claim is freed when it surely does not, and it is
  left alone while nobody can say.
- **A circular wait is refused when saved**, with the tasks that form it.
- **Nothing is stored for rework.**  A task that has started while a task
  it waits on is not Complete is flagged from the live statuses, so every
  way a task can leave Complete is covered without an event for each.

The first part is pure (no I/O); the store follows.
"""

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path

from shared.paths import DATA_DIR

MAX_WAITS = 20            # tasks one task may wait on
MAX_TRIES = 3             # automatic starts tried before it is left to the person
COMPLETE = "complete"
REWORK = "remediating"
NOT_STARTED = "not_started"

_DIR = DATA_DIR / "task_waits"
_BOARD_OK = re.compile(r"^[A-Za-z0-9._-]{1,255}$")
_LOCK = threading.RLock()


# ── Pure rules ─────────────────────────────────────────────────────────────

def empty() -> dict:
    return {"waits": {}, "saved": {}, "given": {}, "started": {}, "failed": {}, "folder": ""}


def clean(data) -> dict:
    """A record with every part present and of the right kind; anything
    else in the file is dropped."""
    out = empty()
    if not isinstance(data, dict):
        return out
    for key in ("waits", "saved", "given", "started", "failed"):
        part = data.get(key)
        if isinstance(part, dict):
            out[key] = {str(k): v for k, v in part.items()}
    out["waits"] = {k: [str(x) for x in v if x] for k, v in out["waits"].items() if isinstance(v, list) and v}
    out["given"] = {k: v for k, v in out["given"].items() if isinstance(v, dict)}
    out["started"] = {k: v for k, v in out["started"].items() if isinstance(v, dict)}
    out["failed"] = {k: v for k, v in out["failed"].items() if isinstance(v, dict)}
    out["folder"] = str(data.get("folder") or "")
    return out


def circle(waits: dict, task_id: str, new_ids: list) -> list:
    """The tasks that would wait on each other in a circle if *task_id*
    waited on *new_ids*, first to last (the first waits on the second, and
    the last waits on the first); empty when there is none."""
    if task_id in new_ids:
        return [task_id]
    graph = {k: list(v) for k, v in waits.items()}
    graph[task_id] = list(new_ids)
    # A circle through task_id exists when task_id is reachable from one of
    # the tasks it would wait on.
    for start in new_ids:
        path, seen, stack = {start: None}, {start}, [start]
        while stack:
            cur = stack.pop()
            for nxt in graph.get(cur, []):
                if nxt == task_id:
                    chain, at = [], cur
                    while at is not None:
                        chain.append(at)
                        at = path[at]
                    return [task_id] + chain[::-1]
                if nxt not in seen:
                    seen.add(nxt)
                    path[nxt] = cur
                    stack.append(nxt)
    return []


def unblocks(waits: dict) -> dict:
    """task id -> the tasks that wait on it directly."""
    out: dict = {}
    for tid, ups in waits.items():
        for up in ups:
            if tid not in out.setdefault(up, []):
                out[up].append(tid)
    return out


def unblocks_all(waits: dict, task_id: str) -> list:
    """Every task that waits on *task_id*, directly or through another."""
    direct = unblocks(waits)
    seen, stack = [], list(direct.get(task_id, []))
    while stack:
        cur = stack.pop(0)
        if cur in seen or cur == task_id:
            continue
        seen.append(cur)
        stack.extend(direct.get(cur, []))
    return seen


def wait_state(up_id: str, statuses: dict, given: dict) -> str:
    """One wait: ``met``, ``waiting``, ``rework`` (the task went back to
    rework), ``unconfirmed`` (Complete, but a session gave it or nothing
    recorded who did) or ``missing`` (the task is gone from the board)."""
    status = statuses.get(up_id)
    if status is None:
        return "missing"
    if status == COMPLETE:
        rec = given.get(up_id)
        return "met" if (rec is not None and rec.get("by") == "person") else "unconfirmed"
    return "rework" if status == REWORK else "waiting"


def all_met(data: dict, task_id: str, statuses: dict) -> bool:
    ups = data["waits"].get(task_id) or []
    return bool(ups) and all(wait_state(u, statuses, data["given"]) == "met" for u in ups)


def released(data: dict, task_id: str, statuses: dict) -> bool:
    """All waits met, and a Complete among them came after the list was
    saved: the release an automatic start follows."""
    if not all_met(data, task_id, statuses):
        return False
    saved = float(data["saved"].get(task_id) or 0)
    for up in data["waits"].get(task_id) or []:
        rec = data["given"].get(up)
        if rec and float(rec.get("at") or 0) > saved:
            return True
    return False


def to_start(data: dict, statuses: dict, has_session) -> list:
    """The tasks an automatic start is owed to, in the order their lists
    were saved: released, not started, with no session, never claimed, and
    not given up on."""
    out = []
    for tid in sorted(data["waits"], key=lambda t: float(data["saved"].get(t) or 0)):
        if statuses.get(tid) != NOT_STARTED or tid in data["started"] or has_session(tid):
            continue
        if int((data["failed"].get(tid) or {}).get("tries") or 0) >= MAX_TRIES:
            continue
        if released(data, tid, statuses):
            out.append(tid)
    return out


def stranded(data: dict, statuses: dict, has_session, now: float, after_s: float) -> list:
    """Claimed automatic starts that never got as far as tying their session
    to the task, claimed at least *after_s* seconds ago: the app stopped
    between the claim and the link.  ``[(task id, session id)]``."""
    out = []
    for tid, rec in data["started"].items():
        if rec.get("linked") or statuses.get(tid) != NOT_STARTED or has_session(tid):
            continue
        if now - float(rec.get("at") or 0) >= after_s:
            out.append((tid, str(rec.get("session_id") or "")))
    return out


def describe(data: dict, task_id: str, statuses: dict, titles: dict, has_session: bool, hold: str = "") -> dict:
    """What the board shows for one task: what it waits on, what it
    unblocks, and where it stands.

    ``state``: ``waiting`` (a wait is not met), ``starting`` (released; its
    session is about to start, or is held for the reason in ``hold``),
    ``ready`` (every wait met and nothing starts by itself), ``flagged`` (it
    has started while a task it waits on is not Complete), ``started``
    (running or run, every wait met) or ``""`` (it waits on nothing)."""
    ups = data["waits"].get(task_id) or []
    waits_on = [{"id": u, "title": titles.get(u) or "A task that was removed",
                 "state": wait_state(u, statuses, data["given"])} for u in ups]
    blocks = [{"id": d, "title": titles.get(d, "")} for d in unblocks(data["waits"]).get(task_id, []) if d in statuses]
    began = has_session or statuses.get(task_id) not in (NOT_STARTED, None)
    unmet = [w for w in waits_on if w["state"] != "met"]
    state = ""
    if ups:
        if began:
            state = "flagged" if unmet and statuses.get(task_id) != COMPLETE else "started"
        elif unmet:
            state = "waiting"
        elif released(data, task_id, statuses) and task_id not in data["started"]:
            state = "starting"
        elif (data["started"].get(task_id) or {}) and not data["started"][task_id].get("linked"):
            state = "starting"
            hold = ("Its automatic start was interrupted before the session was tied to the task; "
                    "DevelopNode is checking whether that session began.")
        else:
            state = "ready"
    rec = data["started"].get(task_id) or {}
    fail = data["failed"].get(task_id) or {}
    out = {"waits_on": waits_on, "unblocks": blocks, "unblocks_count": len(
        [d for d in unblocks_all(data["waits"], task_id) if statuses.get(d) not in (COMPLETE, None)]),
           "state": state, "auto_started": bool(rec),
           "unconfirmed": (data["given"].get(task_id) or {}).get("by") != "person" and statuses.get(task_id) == COMPLETE}
    if state == "starting":
        if int(fail.get("tries") or 0) >= MAX_TRIES:
            out["state"] = "ready"
            out["hold"] = "It could not be started by itself: " + str(fail.get("error") or "the session did not start")
        elif hold:
            out["hold"] = hold
    if rec:
        out["started_after"] = [titles.get(u, "") for u in rec.get("after") or [] if titles.get(u)]
    return out


def check(data: dict, task_id: str, ids, tops: dict) -> tuple:
    """A list to save for *task_id*, or why it is refused.  *tops*: the
    board's top-level tasks, id -> title.  Returns ``(ids, None)`` or
    ``(None, {"error", "code", ...})``."""
    if task_id not in tops:
        return None, {"code": "not_top_level", "error": "Only a task of its own can wait; a part of a task follows its task."}
    if not isinstance(ids, list):
        return None, {"code": "bad_list", "error": "waits_on must be a list of task ids"}
    want = []
    for x in ids:
        s = str(x or "").strip()
        if s and s not in want:
            want.append(s)
    if len(want) > MAX_WAITS:
        return None, {"code": "too_many", "error": f"A task can wait on at most {MAX_WAITS} tasks."}
    unknown = [w for w in want if w not in tops]
    if unknown:
        return None, {"code": "unknown_task", "error": "A task can wait only on tasks of its own on this board.", "unknown": unknown}
    ring = circle(data["waits"], task_id, want)
    if ring:
        names = [tops.get(t) or t for t in ring]
        if len(ring) == 1:
            said = f"\"{names[0]}\" cannot wait on itself."
        else:
            said = "That would be a circle: " + ", which waits on ".join(f"\"{n}\"" for n in names) + f", which waits on \"{names[0]}\"."
        return None, {"code": "circle", "error": said, "circle": ring}
    return want, None


# ── The store ──────────────────────────────────────────────────────────────

def _path(board: str) -> Path | None:
    if not board or not _BOARD_OK.match(board):
        return None
    return _DIR / f"{board}.json"


def load(board: str) -> dict:
    p = _path(board)
    if p is None or not p.is_file():
        return empty()
    try:
        return clean(json.loads(p.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return empty()


def _save(board: str, data: dict) -> bool:
    p = _path(board)
    if p is None:
        return False
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    tmp.replace(p)
    return True


def boards() -> list:
    """Every board that has a file, for the background pass."""
    try:
        return sorted(p.stem for p in _DIR.glob("*.json") if _BOARD_OK.match(p.stem))
    except OSError:
        return []


def set_waits(board: str, task_id: str, ids, tops: dict, folder: str = "", now: float | None = None) -> tuple:
    """Save what *task_id* waits on.  Returns ``(ids, None)`` or
    ``(None, error)``; nothing is written when it is refused."""
    with _LOCK:
        data = load(board)
        want, err = check(data, task_id, ids, tops)
        if err:
            return None, err
        if want:
            data["waits"][task_id] = want
            data["saved"][task_id] = time.time() if now is None else now
        else:
            data["waits"].pop(task_id, None)
            data["saved"].pop(task_id, None)
        data["failed"].pop(task_id, None)
        if folder:
            data["folder"] = folder
        if not _save(board, data):
            return None, {"code": "no_board", "error": "No board to save it on."}
        return want, None


def note_status(board: str, task_id: str, status: str, by: str, folder: str = "", now: float | None = None) -> None:
    """A route moved a task: record who gave a Complete, forget the record
    when the task leaves Complete."""
    with _LOCK:
        data = load(board)
        if status == COMPLETE:
            data["given"][task_id] = {"by": "person" if by == "person" else "session",
                                      "at": time.time() if now is None else now}
        elif task_id in data["given"]:
            data["given"].pop(task_id, None)
        else:
            return
        if folder and not data["folder"]:
            data["folder"] = folder
        _save(board, data)


def confirm(board: str, task_id: str, now: float | None = None) -> bool:
    """The person confirms a Complete a session gave."""
    with _LOCK:
        data = load(board)
        data["given"][task_id] = {"by": "person", "at": time.time() if now is None else now}
        return _save(board, data)


def claim(board: str, task_id: str, session_id: str, after: list, now: float | None = None) -> bool:
    """Claim the automatic start of *task_id*.  False when it was claimed
    already: whoever claims starts the session, nobody else does."""
    with _LOCK:
        data = load(board)
        if task_id in data["started"]:
            return False
        data["started"][task_id] = {"session_id": session_id, "after": list(after),
                                    "at": time.time() if now is None else now}
        return _save(board, data)


def mark_linked(board: str, task_id: str, session_id: str) -> None:
    """The claimed start's session is tied to the task: the claim is settled."""
    with _LOCK:
        data = load(board)
        rec = data["started"].get(task_id)
        if rec is not None and str(rec.get("session_id") or "") == session_id:
            rec["linked"] = True
            _save(board, data)


def unclaim(board: str, task_id: str, error: str, now: float | None = None, session_id: str | None = None) -> bool:
    """The claimed start did not happen: free the claim and count the try.
    With *session_id*, only that claim is freed (a newer claim is left
    alone).  True when a claim was freed."""
    with _LOCK:
        data = load(board)
        rec = data["started"].get(task_id)
        if session_id is not None and (rec is None or str(rec.get("session_id") or "") != session_id):
            return False
        data["started"].pop(task_id, None)
        tries = int((data["failed"].get(task_id) or {}).get("tries") or 0) + 1
        data["failed"][task_id] = {"error": str(error or "")[:300], "tries": tries,
                                   "at": time.time() if now is None else now}
        _save(board, data)
        return True


def forget(board: str, task_id: str) -> None:
    """A task was deleted: drop what it waited on and its own records.  A
    task that waited on it keeps the wait, shown as a removed task, until
    the person takes it off the list: a deletion never releases work."""
    with _LOCK:
        data = load(board)
        hit = False
        for key in ("waits", "saved", "given", "started", "failed"):
            if task_id in data[key]:
                data[key].pop(task_id, None)
                hit = True
        if hit:
            _save(board, data)
