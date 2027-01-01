"""Run a plan as a chain of Workflow tasks, from a session's shell.

A plan with several steps is carried from step to step by the person: they
start each session and tell it what the one before delivered.  A chain puts
the plan on the board as one task per step, each waiting on the step before
it (``src/web/task_waits.py``).  Each step's session then starts by itself
when the step before it is marked Complete, is told where to read what that
step delivered, and one report covers the whole plan.

    chain.py check <plan file>     read a plan and say what chain it would make; creates nothing
    chain.py make <plan file>      create one task per link, each waiting on the link before it
    chain.py list                  the chains on this board and where each stands
    chain.py show "<task>"         the chain a task is a link of, link by link
    chain.py report "<task>"       the same with each link's latest summary: the whole chain in one report

The plan file is Markdown.  An optional first-level heading names the chain.
Each second-level heading is a link, in order, and the text under it is what
that link's session is asked to do.

Nothing is kept apart from the board.  A chain IS the run of tasks in which
each waits on the one before it and on nothing else, and is waited on by the
next and by nothing else.  So a run made by hand with task_waits.py counts,
and a chain whose waits are changed stops being one.

The release of a link is the person's.  A link starts by itself only after
the person marks the link before it Complete.  This command never marks a
task, never starts a session and never passes work to one; it has no command
that does.  The first link waits on nothing, so the person starts it.

A task is named by its id, its whole title, or a part of its title only one
task has.  The board is the one of the project the command runs in (a
private working copy counts as its project); ``--project <folder>`` names
another.

Exit status: 0 done, 1 refused by the rules, 2 a name, the plan or the
command line was not clear, 3 the app did not answer.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
for _p in (str(REPO / "src"), str(HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import session_read as reader_cli  # noqa: E402 - this folder's command for reading a session
from task_waits import (  # noqa: E402 - the shared helpers of this folder's commands
    WAIT_WORDS, Board, Stop, board_of, http_call, project_folder, server_url, standing_hold)

MIN_LINKS = 2
MAX_LINKS = 12
TITLE_MAX = 80          # a link's session is named after its task, and a session's name is cut at this length
BRIEF_MAX = 8000
COMPLETE = "complete"
REWORK = "remediating"
# A session is given only the opening of its task's description (the limit is
# in src/web/kanban/context_builder.py), so a link's description opens with
# where to read all of it.  The line must stay inside that limit.
POINTER = ("Link {k} of {n} in a chain. Only the start of this brief fits here: read all of it before you "
           "begin, with GET {base}/api/kanban/tasks/<your task id> (its \"description\").")

_FENCE = re.compile(r"^\s*(```|~~~)")
_H1 = re.compile(r"^#\s+(.+?)\s*#*\s*$")
_H2 = re.compile(r"^##\s+(.+?)\s*#*\s*$")


# ── The plan file ──────────────────────────────────────────────────────────

def read_plan(text: str, name: str = "") -> dict:
    """``{name, links: [{title, brief}]}`` from a plan's Markdown.  Raises
    ``Stop`` (status 2) with every fault at once when the plan cannot make a
    chain."""
    links, title, cur, fenced = [], "", None, False
    for line in (text or "").splitlines():
        if _FENCE.match(line):
            fenced = not fenced
        if not fenced:
            h2 = _H2.match(line)
            if h2:
                cur = {"title": " ".join(h2.group(1).split()), "lines": []}
                links.append(cur)
                continue
            h1 = _H1.match(line)
            if h1 and cur is None and not title:
                title = " ".join(h1.group(1).split())
                continue
        if cur is not None:
            cur["lines"].append(line)
    plan = {"name": (name or title).strip(), "links": [
        {"title": link["title"], "brief": "\n".join(link["lines"]).strip()} for link in links]}
    faults = plan_faults(plan)
    if faults:
        raise Stop("This plan cannot make a chain. Nothing was created.\n" + "\n".join("  - " + f for f in faults), 2)
    return plan


def plan_faults(plan: dict) -> list:
    links, out = plan["links"], []
    if not plan["name"]:
        out.append("It has no name: open the file with a first-level heading, or pass --name.")
    if len(links) < MIN_LINKS:
        out.append("It has %d link%s, and a chain needs at least %d. A link is a second-level heading with its brief "
                   "under it." % (len(links), "" if len(links) == 1 else "s", MIN_LINKS))
    if len(links) > MAX_LINKS:
        out.append("It has %d links, and a chain holds at most %d." % (len(links), MAX_LINKS))
    seen = {}
    for i, link in enumerate(links, 1):
        low = link["title"].lower()
        if len(link["title"]) > TITLE_MAX:
            out.append("Link %d's title is %d characters, and the limit is %d." % (i, len(link["title"]), TITLE_MAX))
        if low in seen:
            out.append("Links %d and %d have the same title, \"%s\"." % (seen[low], i, link["title"]))
        seen.setdefault(low, i)
        if not link["brief"]:
            out.append("Link %d, \"%s\", has no brief under its heading." % (i, link["title"]))
        elif len(link["brief"]) > BRIEF_MAX:
            out.append("Link %d's brief is %d characters, and the limit is %d." % (i, len(link["brief"]), BRIEF_MAX))
    return out


def _command(script: str) -> str:
    """One of this folder's commands with full paths, to the project's own
    copy of it (not a private working copy's, which does not outlive its
    session)."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and (exe.parent / "python.exe").exists():
        exe = exe.parent / "python.exe"
    return '"%s" "%s"' % (exe.as_posix(), (project_folder(str(REPO)) / "scripts" / script).as_posix())


def reader_command() -> str:
    """The command a link's session runs to read another session."""
    return _command("session_read.py")


def chain_command() -> str:
    """The command the last link's session runs to read the whole chain."""
    return _command("chain.py")


def description(plan: dict, k: int, base: str) -> str:
    """The description of link *k* (1-based): where to read all of it, its
    place in the chain, how to read the link before it, then its brief."""
    links, n = plan["links"], len(plan["links"])
    link = links[k - 1]
    out = [POINTER.format(k=k, n=n, base=base), "", "Chain: \"%s\"." % plan["name"]]
    if k == 1:
        out.append("This is the first link: it waits on nothing, and the person starts it.")
    else:
        before = links[k - 2]["title"]
        out += ["This link starts by itself after the person marks \"%s\" Complete. Nothing else releases it." % before,
                "Read what that link delivered before you begin:",
                "  %s show \"%s\"" % (reader_command(), before)]
    if k < n:
        out.append("When your part is finished, say so on your summary. Marking this task Complete is the person's, "
                   "and it releases the next link, \"%s\"." % links[k]["title"])
    else:
        out += ["This is the last link, so your summary is the whole chain's report. When your part is finished, "
                "read every link's result and say on your summary where the whole plan stands:",
                "  %s report \"%s\"" % (chain_command(), link["title"])]
    return "\n".join(out + ["", "What to do:", link["brief"]])


# ── Chains read off the board ──────────────────────────────────────────────

def chains_of(rows: list) -> list:
    """Every chain on the board, each a list of queue rows in order.  A task
    follows another when it waits on that task alone and that task is waited
    on by it alone; a chain is a longest run of such tasks, two or more."""
    by_id = {r["id"]: r for r in rows}
    ups = {r["id"]: [w.get("id") for w in (r.get("wait") or {}).get("waits_on") or []] for r in rows}
    downs = {}
    for tid, waits_on in ups.items():
        for u in waits_on:
            downs.setdefault(u, []).append(tid)
    after = {}
    for tid, waits_on in ups.items():
        if len(waits_on) == 1 and waits_on[0] in by_id and downs.get(waits_on[0]) == [tid]:
            after[waits_on[0]] = tid
    followers = set(after.values())
    out = []
    for r in rows:
        if r["id"] in after and r["id"] not in followers:
            run, seen = [r], {r["id"]}
            while run[-1]["id"] in after and after[run[-1]["id"]] not in seen:
                run.append(by_id[after[run[-1]["id"]]])
                seen.add(run[-1]["id"])
            out.append(run)
    return out


def chain_with(rows: list, task_id: str):
    for run in chains_of(rows):
        if any(r["id"] == task_id for r in run):
            return run
    return None


def _title(row: dict) -> str:
    return "\"%s\"" % ((row.get("title") or "").strip() or row.get("id"))


def _done(row: dict) -> bool:
    return row.get("old_status") == COMPLETE


def _began(row: dict) -> bool:
    return bool(row.get("has_session") or row.get("sessions")) or row.get("old_status") not in ("not_started", None, "")


def link_words(run: list, i: int) -> str:
    """Where link *i* (0-based) stands, in a few words."""
    row, wait = run[i], run[i].get("wait") or {}
    if _done(row):
        return "Complete, but not by the person: it releases nothing until the person confirms it" \
            if wait.get("unconfirmed") and i + 1 < len(run) else "Complete"
    if row.get("old_status") == REWORK:
        return "back in rework"
    if row.get("sessions"):
        return str(row.get("label") or "started")
    if _began(row):
        return "started"
    state = wait.get("state") or ""
    if i == 0:
        return "not started: it waits on nothing, so the person starts it"
    if state == "waiting":
        return "waiting on " + _title(run[i - 1])
    if state == "starting":
        return "released, and held: " + str(wait["hold"]) if wait.get("hold") else "released: about to start by itself"
    if state == "ready":
        return "released, and nothing starts it by itself" + (": " + str(wait["hold"]) if wait.get("hold") else "")
    return "not started"


def standing(run: list, hold: str = "") -> tuple:
    """``(where the chain stands, what it needs from the person or "")``."""
    n = len(run)
    if all(_done(r) for r in run):
        return "Finished: all %d links are Complete." % n, ""
    i = next(k for k, r in enumerate(run) if not _done(r))
    row, wait, name = run[i], run[i].get("wait") or {}, _title(run[i])
    done = "%d of %d links Complete. " % (sum(1 for r in run if _done(r)), n)
    if row.get("old_status") == REWORK:
        return done + "Link %d, %s, is back in rework." % (i + 1, name), ""
    if row.get("sessions") or _began(row):
        line = done + "Link %d, %s: %s." % (i + 1, name, row.get("label") or "started")
        if row.get("group") == "needs":
            nxt = " That releases link %d." % (i + 2) if i + 1 < n else ""
            return line, ("Link %d's session waits on the person. If its part is finished, marking %s Complete on "
                          "the board is the person's.%s" % (i + 1, name, nxt))
        return line, ""
    if i == 0:
        return done + "Not started.", "The first link waits on nothing: the person starts %s on the board." % name
    before = run[i - 1]
    if (before.get("wait") or {}).get("unconfirmed") or any(
            w.get("state") == "unconfirmed" for w in wait.get("waits_on") or []):
        return (done + "Link %d, %s, is Complete, but not by the person." % (i, _title(before)),
                "Confirm %s Complete on the board: that releases link %d, %s." % (_title(before), i + 1, name))
    state = wait.get("state") or ""
    if state == "starting" and not wait.get("hold"):
        return done + "Link %d, %s, is released and about to start by itself." % (i + 1, name), ""
    why = str(wait.get("hold") or hold or "nothing starts it by itself")
    return (done + "Link %d, %s, is released and has not started: %s" % (i + 1, name, why),
            "Start %s on the board, or lift what holds it." % name)


def chain_lines(run: list, hold: str = "") -> list:
    where, needs = standing(run, hold)
    out = ["Chain of %d links, from %s to %s." % (len(run), _title(run[0]), _title(run[-1])), where]
    if needs:
        out.append("Needs the person: " + needs)
    return out


# ── The commands ───────────────────────────────────────────────────────────

def _plan_of(args) -> dict:
    path = Path(args.plan)
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise Stop("The plan file %s could not be read (%s). Nothing was created." % (path, e), 2)
    return read_plan(text, args.name or "")


def _taken(board: Board, plan: dict) -> list:
    have = {(r.get("title") or "").strip().lower() for r in board.rows()}
    return [link["title"] for link in plan["links"] if link["title"].lower() in have]


def _outline(plan: dict, out) -> None:
    for k, link in enumerate(plan["links"], 1):
        waits = "waits on nothing" if k == 1 else "waits on \"%s\"" % plan["links"][k - 2]["title"]
        out("  %d. \"%s\"   %s" % (k, link["title"], waits))


def _how_it_runs(board: Board, plan: dict, out) -> None:
    out("The first link waits on nothing, so nothing starts it by itself: the person starts \"%s\" on the board."
        % plan["links"][0]["title"])
    out("Each later link starts by itself after the person marks the link before it Complete. Nothing else "
        "releases a link, and this command never marks one.")
    if board.hold:
        out("As things stand no link will start by itself: " + board.hold)


def cmd_check(board: Board, args, out) -> int:
    plan = _plan_of(args)
    taken = _taken(board, plan)
    if taken:
        raise Stop("The board already has a task called %s. Nothing was created. Give the link another title."
                   % ", ".join("\"%s\"" % t for t in taken), 1)
    out("The plan \"%s\" would make a chain of %d links. Nothing was created." % (plan["name"], len(plan["links"])))
    _outline(plan, out)
    _how_it_runs(board, plan, out)
    return 0


def cmd_make(board: Board, args, out) -> int:
    plan = _plan_of(args)
    taken = _taken(board, plan)
    if taken:
        raise Stop("The board already has a task called %s. Nothing was created. Give the link another title."
                   % ", ".join("\"%s\"" % t for t in taken), 1)
    made = []
    for k, link in enumerate(plan["links"], 1):
        status, data = board.call("POST", board._q("/api/kanban/tasks"), {
            "title": link["title"], "description": description(plan, k, args.base), "status": "not_started"})
        if status != 200 or not isinstance(data, dict) or not data.get("id"):
            why = (data or {}).get("error") if isinstance(data, dict) else ""
            listed = "\n".join("  \"%s\"   (id %s)" % (t, i) for t, i in made) or "  (none)"
            raise Stop("The app did not create link %d, \"%s\" (%s). Nothing waits on anything. The links created "
                       "before it are on the board as ordinary tasks:\n%s"
                       % (k, link["title"], why or "answer %s" % status, listed), 3)
        made.append((link["title"], data["id"]))
    board._rows = None
    for k in range(1, len(made)):
        try:
            board.save(made[k][1], [made[k - 1][1]])
        except Stop as e:
            rest = "\n".join("  task_waits.py add \"%s\" --on \"%s\"" % (made[j][0], made[j - 1][0])
                             for j in range(k, len(made)))
            raise Stop("All %d tasks were created, but link %d could not be made to wait on link %d: %s\n"
                       "The chain is not whole until these waits are set:\n%s" % (len(made), k + 1, k, e, rest), e.status)
    out("Made the chain \"%s\": %d links on this board." % (plan["name"], len(made)))
    _outline(plan, out)
    _how_it_runs(board, plan, out)
    out("The whole chain in one report, at any time: chain.py report \"%s\"" % made[0][0])
    return 0


def cmd_list(board: Board, args, out) -> int:
    runs = chains_of(board.rows())
    if not runs:
        out("This board has no chains. A chain is a run of tasks, each waiting on the one before it alone.")
        return 0
    for n, run in enumerate(runs):
        if n:
            out("")
        for line in chain_lines(run, board.hold):
            out(line)
    return 0


def _chain_for(board: Board, name: str) -> list:
    row = board.find(name)
    run = chain_with(board.rows(), row["id"])
    if run is None:
        raise Stop("%s is not a link of a chain: it does not wait on one task alone, and no task waits on it alone. "
                   "task_waits.py show says what it waits on." % _title(row), 2)
    return run


def _link_lines(run: list, i: int) -> list:
    row = run[i]
    out = ["%d. %s   %s   (id %s)" % (i + 1, _title(row), link_words(run, i), row["id"])]
    for w in (row.get("wait") or {}).get("waits_on") or []:
        out.append("     waits on \"%s\": %s" % (w.get("title") or w.get("id"), WAIT_WORDS.get(w.get("state"), w.get("state") or "")))
    return out


def cmd_show(board: Board, args, out) -> int:
    run = _chain_for(board, args.task)
    for line in chain_lines(run, board.hold):
        out(line)
    out("")
    for i in range(len(run)):
        for line in _link_lines(run, i):
            out(line)
    return 0


def cmd_report(board: Board, args, out) -> int:
    run = _chain_for(board, args.task)
    reader = reader_cli.Reader(board.call, board.board, os.environ.get(reader_cli.SESSION_ENV, ""))
    for line in chain_lines(run, board.hold):
        out(line)
    for i, row in enumerate(run):
        out("")
        for line in _link_lines(run, i):
            out(line)
        sessions = row.get("sessions") or []
        if not sessions:
            out("     No session has worked on it yet.")
            continue
        try:
            rec = reader.ask(sessions[0].get("session_id") or "").get("session") or {}
        except Stop as e:
            out("     Its session's summary could not be read: " + str(e).splitlines()[0])
            continue
        for line in reader_cli.summary_lines(rec):
            out("     " + line)
        if len(sessions) > 1:
            out("     (%d more sessions worked on this link; this is the one that most needs a look.)" % (len(sessions) - 1))
    out("")
    out(reader_cli.READ_ONLY.replace("that session", "any session"))
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="chain.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--project", default="", help="the project's folder (default: the folder this runs in)")
    p.add_argument("--board", default="", help=argparse.SUPPRESS)      # an encoded project name, as the app keys boards
    p.add_argument("--server", default="", help="the app's address (default: this machine's)")
    sub = p.add_subparsers(dest="command", required=True)
    for name, run, text in (("check", cmd_check, "read a plan and say what chain it would make; creates nothing"),
                            ("make", cmd_make, "create one task per link, each waiting on the link before it")):
        s = sub.add_parser(name, help=text)
        s.add_argument("plan", help="the plan's Markdown file")
        s.add_argument("--name", default="", help="the chain's name (default: the file's first-level heading)")
        s.set_defaults(run=run)
    sub.add_parser("list", help="the chains on this board and where each stands").set_defaults(run=cmd_list)
    for name, run, text in (("show", cmd_show, "the chain a task is a link of, link by link"),
                            ("report", cmd_report, "the same with each link's latest summary")):
        s = sub.add_parser(name, help=text)
        s.add_argument("task", help="any link of the chain: its id, its title, or a part of its title only one task has")
        s.set_defaults(run=run)
    return p


def main(argv=None, call=None, out=print) -> int:
    """Run one command.  *call* replaces the HTTP transport (the tests hand
    in the app's own test client); *out* takes each printed line."""
    try:
        args = parser().parse_args(argv)
    except SystemExit as e:
        return int(e.code or 0) and 2
    try:
        args.base = server_url(args.server)
        # A board named outright has no folder to read the standing reasons for.
        hold = "" if (args.board and not args.project) else standing_hold(project_folder(args.project))
        board = Board(call or http_call(args.base), args.board or board_of(args.project), hold)
        return args.run(board, args, out)
    except Stop as e:
        out(str(e))
        return e.status


if __name__ == "__main__":
    sys.exit(main())
