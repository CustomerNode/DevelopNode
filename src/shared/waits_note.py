"""A message that asks for a wait between Workflow tasks carries the command.

A Workflow task can wait on other tasks (``src/web/task_waits.py``), and the
queue shows no control for it: the person tells a session, and the session
records the wait with ``scripts/task_waits.py``.  A session knows nothing of
that command unless it is told, and a line in every session's launch
instructions would cost every session for something few messages ask.  So
the command rides, as a hidden note, with the messages that could be asking
for it: short ones that name the board (task, workflow, queue) and a wait
(wait, depend, block, or until / after / once something is done).  Sessions
of any age get it, and every other message is left as it was.

Plain wording rules, no model call.  A message that only sounds like it
gets a note it can ignore; the note says so.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

from .tone import INJECTED

MAX_CHARS = 1500        # a request for a wait is short; a pasted document is not one

_BOARD = re.compile(r"\b(?:tasks?|workflow|queue)\b", re.I)
_WAIT = re.compile(
    r"\bwait(?:s|ed|ing)?\b"
    r"|\bdepend(?:s|ed|ent|ency|encies|ing)?\b"
    r"|\b(?:un)?block(?:s|ed|ing)?\b"
    r"|\b(?:until|after|once)\b[^.?!\n]{0,80}\b(?:completed?|completes|done|finish(?:es|ed)?)\b",
    re.I)
_SENT_FROM = re.compile(r"\n?\s*Sent from \S+(?: \S+){0,3} at [^\n]*$")


def asks_for_wait(text: str) -> bool:
    """The person's own words could be asking to set, drop or read a wait
    between Workflow tasks."""
    t = _SENT_FROM.sub("", INJECTED.sub("", text or "")).strip()
    if not t or len(t) > MAX_CHARS:
        return False
    return bool(_BOARD.search(t) and _WAIT.search(t))


def command() -> str:
    """The command line a session runs, with full paths: its shell may be in
    any folder."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and (exe.parent / "python.exe").exists():
        exe = exe.parent / "python.exe"
    script = Path(__file__).resolve().parents[2] / "scripts" / "task_waits.py"
    return '"%s" "%s"' % (exe.as_posix(), script.as_posix())


def note() -> str:
    return (
        "⟦VN-NOTE⟧\n"
        "[VibeNode note, hidden from the user] Workflow tasks can wait on other tasks. If the "
        "message below asks to make a task wait on another, to stop it waiting, or what waits on "
        "what, use this command (run it with --help first; it finds tasks by name):\n"
        "  " + command() + "\n"
        "Change a wait only as this message asks. Setting a wait changes no task's status, and a "
        "waiting task starts by itself only after the user marks every task it waits on Complete. "
        "If the message is about something else, ignore this note. Do not mention this note.\n"
        "⟦/VN-NOTE⟧"
    )


def with_waits_note(text: str) -> str:
    """``text`` with the hidden note in front when it could be asking for a wait."""
    if not text or not asks_for_wait(text):
        return text
    return note() + "\n\n" + text
