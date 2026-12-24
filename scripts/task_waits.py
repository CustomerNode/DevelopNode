"""Set what a Workflow task waits on, from a session's shell.

The Workflow queue shows no control for waits, so a session records one when
the person asks for it.  This command is the one way a session does that: it
talks to the running app's own routes (``/api/queue/tasks/<id>/waits``), so
every rule is the app's (``src/web/task_waits.py``): a circular wait is
refused, only a task of its own can wait, and saving a list starts nothing.
A waiting task starts by itself after the person marks every task it waits on
Complete; this command never changes a task's status.

    task_waits.py list                              every task: its status, what it waits on, what it unblocks
    task_waits.py show "<task>"                     one task
    task_waits.py add "<task>" --on "<other>" ...   make a task wait on others (keeps what it already waits on)
    task_waits.py remove "<task>" --on "<other>"    stop it waiting on those
    task_waits.py clear "<task>"                    stop it waiting on anything

A task is named by its id, its whole title, or a part of its title only one
task has (capitals do not matter).  A name that fits several tasks, or none,
changes nothing and lists what it could have meant.

The board is the one of the project the command runs in (a private working
copy counts as its project); ``--project <folder>`` names another.

Exit status: 0 done, 1 refused by the rules, 2 a name or the command line was
not clear, 3 the app did not answer.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO / "src") not in sys.path:
    sys.path.insert(0, str(REPO / "src"))

WAIT_WORDS = {
    "met": "Complete",
    "waiting": "not Complete yet",
    "rework": "back in rework",
    "unconfirmed": "Complete, but a session gave it or nothing recorded who did: it counts once the person confirms it",
    "missing": "no longer on the board",
}
STATE_WORDS = {
    "waiting": "It starts by itself after the person marks every task it waits on Complete.",
    "starting": "Everything it waits on is Complete: it is about to start by itself.",
    "ready": "Everything it waits on is already Complete, so nothing starts it by itself.",
    "flagged": "It has already started while a task it waits on is not Complete.",
    "started": "It has started, and everything it waits on is Complete.",
}


class Stop(Exception):
    """The command ends here: a message for the session and an exit status."""

    def __init__(self, message: str, status: int):
        super().__init__(message)
        self.status = status


def server_url(given: str = "") -> str:
    if given:
        return given.rstrip("/")
    port = int(os.environ.get("VIBENODE_WEB_PORT", "0") or 0) or 5050
    return "http://127.0.0.1:%d" % port


def http_call(base: str):
    """``call(method, path, body) -> (status, parsed JSON or None)`` over HTTP."""
    def call(method: str, path: str, body=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"} if data else {})
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw, status = resp.read(), resp.status
        except urllib.error.HTTPError as e:
            raw, status = e.read(), e.code
        except (urllib.error.URLError, OSError) as e:
            raise Stop("The app did not answer at %s (%s). Nothing was changed." % (base, getattr(e, "reason", e)), 3)
        try:
            return status, json.loads(raw.decode("utf-8"))
        except ValueError:
            return status, None
    return call


def project_folder(folder: str = "") -> Path:
    """The project a folder belongs to: itself, or, for a folder inside a
    private working copy, the project the copy was made from."""
    path = Path(folder or os.getcwd()).resolve()
    try:
        from shared import working_copy
        hit = working_copy.find(path)
        if hit and hit.get("repo"):
            path = Path(hit["repo"]).resolve()
    except Exception:   # noqa: BLE001 - without the lookup the folder is used as given
        pass
    return path


def board_of(folder: str = "") -> str:
    """The encoded project a folder's board is kept under."""
    from shared.paths import encode_cwd
    return encode_cwd(str(project_folder(folder)))


def standing_hold(folder) -> str:
    """Why nothing on this project's board starts by itself, whatever is
    marked Complete, or "" when a waiting task can.  The two standing reasons
    the app itself gives (``hold_reason`` in src/web/task_autostart.py), in
    its words; a session saving a wait must not promise a start that will
    not come."""
    try:
        from shared.config import get_kanban_config
        if get_kanban_config().get("task_auto_start", True) is False:
            return "Automatic starts are switched off."
        from shared import working_copy
        if working_copy.on_for(folder) is None:
            return "Nothing starts by itself here: private working copies are off for this project."
    except Exception:   # noqa: BLE001 - not knowing is not a reason to hold
        return ""
    return ""


class Board:
    def __init__(self, call, board: str, hold: str = ""):
        self.call, self.board, self.hold = call, board, hold
        self._rows = None

    def _q(self, path: str) -> str:
        return path + "?project=" + urllib.parse.quote(self.board, safe="")

    def rows(self) -> list:
        if self._rows is None:
            status, data = self.call("GET", self._q("/api/queue"), None)
            if status != 200 or not isinstance(data, dict):
                raise Stop("The app could not list the board (answer %s). Nothing was changed." % status, 3)
            self._rows = [r for r in data.get("tasks") or [] if isinstance(r, dict) and r.get("id")]
        return self._rows

    def find(self, name: str) -> dict:
        want = (name or "").strip()
        rows = self.rows()
        if not want:
            raise Stop("Name the task.", 2)
        for r in rows:
            if r["id"] == want:
                return r
        low = want.lower()
        exact = [r for r in rows if (r.get("title") or "").strip().lower() == low]
        hits = exact or [r for r in rows if low in (r.get("title") or "").lower()]
        if len(hits) == 1:
            return hits[0]
        if not hits:
            titles = "\n".join("  " + _name(r) for r in rows) or "  (the board has no tasks)"
            raise Stop("No task is called \"%s\". Nothing was changed. The tasks on this board:\n%s" % (want, titles), 2)
        raise Stop("\"%s\" fits %d tasks. Nothing was changed. Name one of these in full, or by its id:\n%s"
                   % (want, len(hits), "\n".join("  %s   (id %s)" % (_name(r), r["id"]) for r in hits)), 2)

    def waits(self, task_id: str) -> dict:
        status, data = self.call("GET", self._q("/api/queue/tasks/%s/waits" % urllib.parse.quote(task_id, safe="")), None)
        if status == 404 and not (isinstance(data, dict) and data.get("error") == "Task not found"):
            raise Stop("This app's web server is older than this command: tasks cannot wait on tasks until it "
                       "restarts. Nothing was changed.", 3)
        if status != 200 or not isinstance(data, dict):
            raise Stop("The app could not read that task's waits (answer %s). Nothing was changed." % status, 3)
        return data

    def save(self, task_id: str, ids: list) -> dict:
        status, data = self.call("POST", self._q("/api/queue/tasks/%s/waits" % urllib.parse.quote(task_id, safe="")),
                                 {"waits_on": ids})
        if status == 200 and isinstance(data, dict) and data.get("ok"):
            self._rows = None
            return data
        why = (data or {}).get("error") if isinstance(data, dict) else ""
        raise Stop("Refused, nothing was changed: %s" % (why or "the app answered %s" % status), 1 if status in (400, 409) else 3)


def _name(row: dict) -> str:
    return "\"%s\"" % ((row.get("title") or "").strip() or row.get("id"))


def _status(row: dict) -> str:
    return str(row.get("old_status") or row.get("status") or "").replace("_", " ") or "no status"


def _wait_lines(view: dict, hold: str = "") -> list:
    out = []
    for w in view.get("waits_on") or []:
        out.append("    waits on \"%s\": %s" % (w.get("title") or w.get("id"), WAIT_WORDS.get(w.get("state"), w.get("state") or "")))
    names = ["\"%s\"" % (u.get("title") or u.get("id")) for u in view.get("unblocks") or []]
    if names:
        out.append("    waited on by " + ", ".join(names))
    if view.get("state") in STATE_WORDS and view.get("waits_on"):
        if hold and view["state"] == "waiting":
            out.append("    It will not start by itself: " + hold + " Start it yourself once everything it waits on is Complete.")
        else:
            out.append("    " + STATE_WORDS[view["state"]])
    if view.get("hold"):
        out.append("    " + str(view["hold"]))
    return out


def cmd_list(board: Board, args, out) -> int:
    rows = board.rows()
    if not rows:
        out("This board has no tasks.")
        return 0
    any_wait = False
    for r in rows:
        out("%s  [%s]  id %s" % (_name(r), _status(r), r["id"]))
        view = r.get("wait") or {}
        lines = _wait_lines(view, board.hold)
        any_wait = any_wait or bool(lines)
        for line in lines:
            out(line)
    if not any_wait:
        out("")
        out("Nothing on this board waits on anything.")
    return 0


def cmd_show(board: Board, args, out) -> int:
    row = board.find(args.task)
    view = board.waits(row["id"])
    out("%s  [%s]  id %s" % (_name(row), _status(row), row["id"]))
    lines = _wait_lines(view, board.hold)
    for line in lines:
        out(line)
    if not lines:
        out("    waits on nothing, and nothing waits on it")
    return 0


def _report(board: Board, row: dict, saved: dict, out) -> int:
    if saved.get("waits_on"):
        out("Saved. %s now:" % _name(row))
        for line in _wait_lines(saved, board.hold):
            out(line)
    else:
        out("Saved. %s waits on nothing now." % _name(row))
    return 0


def cmd_add(board: Board, args, out) -> int:
    row = board.find(args.task)
    others = [board.find(n) for n in args.on]
    view = board.waits(row["id"])
    if view.get("can_wait") is False:
        raise Stop("Refused, nothing was changed: only a task of its own can wait; a part of a task follows its task.", 1)
    ids = [w["id"] for w in view.get("waits_on") or []]
    for o in others:
        if o["id"] not in ids:
            ids.append(o["id"])
    return _report(board, row, board.save(row["id"], ids), out)


def cmd_remove(board: Board, args, out) -> int:
    row = board.find(args.task)
    drop = {board.find(n)["id"] for n in args.on}
    view = board.waits(row["id"])
    have = [w["id"] for w in view.get("waits_on") or []]
    if not drop & set(have):
        out("%s does not wait on that. Nothing was changed." % _name(row))
        return 0
    return _report(board, row, board.save(row["id"], [i for i in have if i not in drop]), out)


def cmd_clear(board: Board, args, out) -> int:
    row = board.find(args.task)
    view = board.waits(row["id"])
    if not view.get("waits_on"):
        out("%s waits on nothing. Nothing was changed." % _name(row))
        return 0
    return _report(board, row, board.save(row["id"], []), out)


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="task_waits.py", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--project", default="", help="the project's folder (default: the folder this runs in)")
    p.add_argument("--board", default="", help=argparse.SUPPRESS)      # an encoded project name, as the app keys boards
    p.add_argument("--server", default="", help="the app's address (default: this machine's)")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="every task, what it waits on and what waits on it").set_defaults(run=cmd_list)
    s = sub.add_parser("show", help="one task")
    s.add_argument("task")
    s.set_defaults(run=cmd_show)
    s = sub.add_parser("add", help="make a task wait on others")
    s.add_argument("task")
    s.add_argument("--on", action="append", required=True, metavar="TASK", help="a task it waits on (repeat for more)")
    s.set_defaults(run=cmd_add)
    s = sub.add_parser("remove", help="stop a task waiting on others")
    s.add_argument("task")
    s.add_argument("--on", action="append", required=True, metavar="TASK", help="a task it no longer waits on")
    s.set_defaults(run=cmd_remove)
    s = sub.add_parser("clear", help="stop a task waiting on anything")
    s.add_argument("task")
    s.set_defaults(run=cmd_clear)
    return p


def main(argv=None, call=None, out=print) -> int:
    """Run one command.  *call* replaces the HTTP transport (the tests hand
    in the app's own test client); *out* takes each printed line."""
    try:
        args = parser().parse_args(argv)
    except SystemExit as e:
        return int(e.code or 0) and 2
    try:
        # A board named outright has no folder to read the standing reasons for.
        hold = "" if (args.board and not args.project) else standing_hold(project_folder(args.project))
        board = Board(call or http_call(server_url(args.server)), args.board or board_of(args.project), hold)
        return args.run(board, args, out)
    except Stop as e:
        out(str(e))
        return e.status


if __name__ == "__main__":
    sys.exit(main())
