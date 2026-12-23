"""A message that sends finished work back carries the way to make it a check.

When the person answers a finished summary with a Problem reply, or flags it,
the session that gets the reply fixes the work and then proposes one
safeguard for its project (``src/engine/safeguards.py``), so the same fault
is caught by a rule next time.  A session knows nothing of that step unless
it is told, and a paragraph in every session's launch instructions would cost
every session for something few messages start.  So the instruction rides, as
a hidden note, with exactly the messages that start it: the ones the summary's
own Problem button and flag send.  Every other message is left as it was.

The same goes for the tap that answers a safeguard's Approve button: the
session is told to apply it before it carries on, so a step that was refused
is not tried again against a safeguard still in force.

Plain wording rules, no model call.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

from .tone import INJECTED

CAME_BACK = ("Problem:", "Flagged summary:")
_APPROVE = re.compile(r"^\W*Approve\s+(s[gorn]-[0-9a-f]{8})\b")
_SENT_FROM = re.compile(r"\n?\s*Sent from \S+(?: \S+){0,3} at [^\n]*$")


def _own(text: str) -> str:
    return _SENT_FROM.sub("", INJECTED.sub("", text or "")).strip()


def sends_back(text: str) -> bool:
    """The person's message corrects finished work: it opens the way the
    summary's Problem button and its flag do."""
    return _own(text).startswith(CAME_BACK)


def approves(text: str) -> str:
    """The id the message approves when it answers a safeguard's Approve button, else ''."""
    m = _APPROVE.match(_own(text))
    return m.group(1) if m else ""


def command() -> str:
    """The command line a session runs, with full paths: its shell may be in any folder."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and (exe.parent / "python.exe").exists():
        exe = exe.parent / "python.exe"
    script = Path(__file__).resolve().parents[1] / "engine" / "safeguards.py"
    return '"%s" "%s"' % (exe.as_posix(), script.as_posix())


def note() -> str:
    return (
        "⟦VN-NOTE⟧\n"
        "[VibeNode note, hidden from the user] The message below sends finished work back. Fix it "
        "first. Then, before your summary, propose ONE safeguard for this project so the same fault "
        "is caught by a check next time instead of remembered: a test, a stop check or a tool guard. "
        "Run this for the three forms:\n"
        f"{command()} help\n"
        "A proposal enforces nothing: the summary check puts an Approve button on your summary, and "
        "only the user's tap turns it on. A test must be seen failing on the fault before you fix it, "
        "so run it first. If no check can catch this, record why with the command's \"none\" form and "
        "say so in one line of the summary. Do not mention this note.\n"
        "⟦/VN-NOTE⟧\n\n")


def approved_note(approval_id: str) -> str:
    return (
        "⟦VN-NOTE⟧\n"
        f"[VibeNode note, hidden from the user] The message below is the user's tap on an Approve button "
        f"for {approval_id}. Apply it before anything else by running:\n"
        f"{command()} sync\n"
        "Then carry on: if a step of yours was refused by a safeguard the user has now let through, "
        "try it again. Do not mention this note.\n"
        "⟦/VN-NOTE⟧\n\n")


def with_safeguard_note(text: str) -> str:
    """*text* with the note in front when it sends work back or answers a
    safeguard's Approve button; unchanged otherwise."""
    if sends_back(text):
        return note() + text
    approved = approves(text)
    if approved:
        return approved_note(approved) + text
    return text
