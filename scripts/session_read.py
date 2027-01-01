"""Read another session's status and latest summary, from a session's shell.

A session is told which files other sessions are editing, not what they
found or finished, so the person ends up carrying results between them.
This command is the one way a session reads another: it asks the running
app (``GET /api/session-read``), which answers with the other session's
status, as the person sees it, and the readable part of its latest summary
(``src/web/session_read.py`` holds the list of what is read).

    session_read.py list                 the project's sessions: each one's status and its summary's first line
    session_read.py list --all           every one, however long idle
    session_read.py show "<session>"     one session: its status and its latest summary
    session_read.py show "<session>" --full    the same, with the summary's long version

A session is named by its id, a leading part of its id, its whole name, or a
part of its name only one session has (capitals do not matter).  A name that
fits several sessions, or none, lists what it could have meant.

Reading is all it does.  It sends nothing to the other session, which is not
told it was read, and it has no command that passes work or starts a
session.

The project is the one the command runs in (a private working copy counts as
its project); ``--project <folder>`` names another.

Exit status: 0 shown, 2 a name or the command line was not clear, 3 the app
did not answer.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
for _p in (str(REPO / "src"), str(HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from task_waits import Stop, board_of, http_call, server_url  # noqa: E402 - the shared helpers of this folder's commands

SESSION_ENV = "CLAUDE_CODE_SESSION_ID"

STANDS_WORDS = {
    "applied": "what was asked for is in place",
    "partly": "some of what was asked for is in place",
    "proposed": "nothing was changed; it is a plan or an answer",
}
TYPE_WORDS = {
    "done": "finished and checked",
    "needs_you": "waiting on the person",
    "working": "its own background work is running",
    "blocked": "stopped by something outside its control",
    "deliverable": "handed over a text or files",
    "explain": "answered a question",
}
READ_ONLY = "Read only: nothing was sent to that session, and it was not told."
LIST_SHOWN = 25         # a project can hold hundreds of sessions; the list leads with the ones in play


def ago(ts: float, now: float | None = None) -> str:
    if not ts:
        return "no activity recorded"
    secs = max(0.0, (now if now is not None else time.time()) - ts)
    if secs < 90:
        return "active just now"
    if secs < 90 * 60:
        return "last active %d min ago" % round(secs / 60)
    if secs < 36 * 3600:
        return "last active %d h ago" % round(secs / 3600)
    return "last active %d days ago" % round(secs / 86400)


class Reader:
    def __init__(self, call, project: str, asker: str = ""):
        self.call, self.project, self.asker = call, project, asker

    def _q(self, path: str, **more) -> str:
        args = {"project": self.project}
        args.update({k: v for k, v in more.items() if v})
        return path + "?" + urllib.parse.urlencode(args)

    def _older_server(self, who: str, full: bool) -> dict:
        """The answer a web server that predates the route would have given,
        built from the two listings it does have with the same rule
        (``web.session_read``)."""
        from web import session_read
        s1, feed = self.call("GET", self._q("/api/feed"), None)
        s2, rows = self.call("GET", self._q("/api/sessions"), None)
        if s1 != 200 or not isinstance(feed, dict) or feed.get("project") != self.project:
            raise Stop("The app has no project for this folder, or could not list its sessions (answer %s)." % s1, 3)
        records = [session_read.record(it, full=bool(who) and full, asker=self.asker)
                   for it in feed.get("items") or [] if isinstance(it, dict)]
        seen = {r["id"] for r in records}
        for row in rows if s2 == 200 and isinstance(rows, list) else []:
            if isinstance(row, dict) and row.get("id") and row["id"] not in seen:
                seen.add(row["id"])
                records.append(session_read.bare(row, asker=self.asker))
        if not who:
            return {"ok": True, "sessions": records}
        one, could_be = session_read.pick(records, who)
        if one is not None:
            return {"ok": True, "session": one}
        return {"code": "several" if could_be else "none", "sessions": could_be or records}

    def ask(self, who: str = "", full: bool = False) -> dict:
        status, data = self.call("GET", self._q("/api/session-read", who=who, asker=self.asker, full="1" if full else ""), None)
        code = data.get("code") if isinstance(data, dict) else None
        if status == 404 and code is None:
            data = self._older_server(who, full)
            code = data.get("code")
        elif status == 404 and code == "unknown_project":
            raise Stop("The app has no project for this folder. Name the project's folder with --project.", 2)
        elif status not in (200, 404, 409) or not isinstance(data, dict):
            raise Stop("The app could not read its sessions (answer %s)." % status, 3)
        if code in ("several", "none"):
            names = "\n".join("  \"%s\"   %s   (id %s)" % (r.get("name"), r.get("status") or "", r.get("id"))
                              for r in data.get("sessions") or []) or "  (this project has no sessions)"
            if code == "several":
                raise Stop("\"%s\" fits more than one session. Name one of these in full, or by its id:\n%s" % (who, names), 2)
            raise Stop("No session is called \"%s\". The sessions of this project:\n%s" % (who, names), 2)
        return data


def _status(rec: dict) -> str:
    return rec.get("status") or "No status"


def _first_line(rec: dict) -> str:
    s = rec.get("summary") or {}
    needs = s.get("needs") or {}
    if needs.get("ask") and needs.get("kind") not in ("", "none", None):
        return "asks: " + needs["ask"]
    return s.get("headline") or s.get("title") or ""


def cmd_list(reader: Reader, args, out) -> int:
    records = reader.ask().get("sessions") or []
    if not records:
        out("This project has no sessions.")
        return 0
    out("Sessions of this project (%d):" % len(records))
    shown = records if args.all else records[:LIST_SHOWN]
    for r in shown:
        you = "  (this session)" if r.get("you") else ""
        out("  %-12s \"%s\"%s   %s" % (_status(r), r.get("name"), you, ago(r.get("last_active") or 0)))
        line = _first_line(r)
        if line:
            out("               " + line)
    if len(shown) < len(records):
        out("  ... and %d more, longer idle.  list --all shows every one." % (len(records) - len(shown)))
    out("Read one with: show \"<name>\".  " + READ_ONLY.replace("that session", "any session"))
    return 0


def summary_lines(rec: dict) -> list:
    s = rec.get("summary")
    if not s:
        if rec.get("group") == "working":
            return ["It is working on a request now and has written no summary of it yet."]
        return ["It has written no summary yet."]
    out = []
    if rec.get("group") == "working":
        out.append("It is working now, so this summary is from before its current work.")
    out.append("Its latest summary:")
    if s.get("you_asked"):
        out.append("  It was asked: " + s["you_asked"])
    head = ". ".join(x.rstrip(".") for x in (s.get("title"), s.get("headline")) if x)
    if head:
        out.append("  " + head + ".")
    kind = TYPE_WORDS.get(s.get("type") or "")
    stands = STANDS_WORDS.get(s.get("stands") or "")
    if kind or stands:
        out.append("  Where it stands: " + "; ".join(x for x in (kind, stands) if x) + ".")
    if s.get("answer"):
        out.append("  In short: " + s["answer"])
    for key, label in (("done", "Done"), ("remaining", "Remaining"), ("broken", "Broken")):
        items = (s.get("status") or {}).get(key) or []
        if items:
            out.append("  %s:" % label)
            out.extend("    - " + i for i in items)
    needs = s.get("needs") or {}
    if needs.get("kind") not in ("", "none", None):
        out.append("  It waits on the person (%s): %s" % (needs["kind"], needs.get("ask") or needs.get("why") or "no question given"))
    elif needs.get("next"):
        out.append("  Next, by its own account: " + needs["next"])
    if s.get("what_was_done"):
        out.append("  What it did: " + s["what_was_done"])
    if s.get("checked"):
        out.append("  What it checked: " + s["checked"])
    if s.get("full_answer"):
        out.append("  The long version:")
        out.extend("    " + line for line in s["full_answer"].splitlines())
    return out


def cmd_show(reader: Reader, args, out) -> int:
    rec = reader.ask(args.session, full=args.full).get("session") or {}
    you = "  (this session)" if rec.get("you") else ""
    out("\"%s\"%s   %s   %s   (id %s)" % (rec.get("name"), you, _status(rec), ago(rec.get("last_active") or 0), rec.get("id")))
    for line in summary_lines(rec):
        out(line)
    out(READ_ONLY)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="session_read.py", description="Read another session's status and latest summary.")
    p.add_argument("--project", default="", help="the project's folder (default: the folder the command runs in)")
    p.add_argument("--server", default="", help=argparse.SUPPRESS)
    p.add_argument("--encoded", default="", help=argparse.SUPPRESS)      # the project by the app's own name for it
    p.add_argument("--json", action="store_true", help="print the app's answer as JSON")
    sub = p.add_subparsers(dest="cmd", required=True)
    ls = sub.add_parser("list", help="the sessions of the project, what needs the person and what is working first")
    ls.add_argument("--all", action="store_true", help="every session, however long idle")
    show = sub.add_parser("show", help="one session")
    show.add_argument("session", help="its id, its name, or a part of its name only one session has")
    show.add_argument("--full", action="store_true", help="include the summary's long version")
    return p


COMMANDS = {"list": cmd_list, "show": cmd_show}


def main(argv=None, call=None, out=None, asker=None) -> int:
    out = out or print
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as e:
        return 2 if e.code else 0
    try:
        reader = Reader(call or http_call(server_url(args.server)), args.encoded or board_of(args.project),
                        os.environ.get(SESSION_ENV, "") if asker is None else asker)
        if args.json:
            data = reader.ask(getattr(args, "session", ""), full=getattr(args, "full", False))
            out(json.dumps(data.get("session") or data.get("sessions") or [], indent=2))
            return 0
        return COMMANDS[args.cmd](reader, args, out)
    except Stop as e:
        out(str(e))
        return e.status


if __name__ == "__main__":
    sys.exit(main())
