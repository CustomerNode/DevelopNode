"""A message that asks for a plan to run as a chain carries the command.

A plan can be put on the Workflow board as a chain: one task per step, each
waiting on the step before it, so each step's session starts by itself when
the person marks the step before it Complete (``scripts/chain.py``).  The
board shows no control for it: the person tells a session.  A session knows
nothing of that command unless it is told, and a line in every session's
launch instructions would cost every session for something few messages ask.
So the command rides, as a hidden note, with the messages that could be
asking for it: short ones that say chain and name what is chained (a plan,
steps, tasks, sessions, the board).  Every other message is left as it was.

Plain wording rules, no model call.  A message that only sounds like it
gets a note it can ignore; the note says so.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

from .tone import INJECTED

MAX_CHARS = 1500        # a request for a chain is short; a pasted document is not one

_CHAIN = re.compile(r"\bchain(?:s|ed|ing)?\b", re.I)
_OF_WHAT = re.compile(r"\b(?:plans?|steps?|stages?|tasks?|sessions?|links?|workflow|queue|board)\b", re.I)
_SENT_FROM = re.compile(r"\n?\s*Sent from \S+(?: \S+){0,3} at [^\n]*$")


def asks_for_chain(text: str) -> bool:
    """The person's own words could be asking to run a plan as a chain, or
    how a chain stands."""
    t = _SENT_FROM.sub("", INJECTED.sub("", text or "")).strip()
    if not t or len(t) > MAX_CHARS:
        return False
    return bool(_CHAIN.search(t) and _OF_WHAT.search(t))


def command() -> str:
    """The command line a session runs, with full paths: its shell may be in
    any folder."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and (exe.parent / "python.exe").exists():
        exe = exe.parent / "python.exe"
    script = Path(__file__).resolve().parents[2] / "scripts" / "chain.py"
    return '"%s" "%s"' % (exe.as_posix(), script.as_posix())


def note() -> str:
    return (
        "⟦VN-NOTE⟧\n"
        "[VibeNode note, hidden from the user] A plan can run as a chain on the Workflow board: one "
        "task per step, each waiting on the step before it. If the message below asks to run a plan "
        "as a chain, or how a chain stands, use this command (run it with --help first):\n"
        "  " + command() + "\n"
        "Write the plan as a Markdown file in a temporary folder (a second-level heading per step, "
        "its brief under it), run \"check\" on it, then \"make\". Make a chain only as this message "
        "asks. A step starts by itself only after the user marks the step before it Complete, and "
        "the user starts the first one: never mark a task yourself. If the message is about "
        "something else, ignore this note. Do not mention this note.\n"
        "⟦/VN-NOTE⟧"
    )


def with_chain_note(text: str) -> str:
    """``text`` with the hidden note in front when it could be asking for a chain."""
    if not text or not asks_for_chain(text):
        return text
    return note() + "\n\n" + text
