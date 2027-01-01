"""A message that points at another session carries the command that reads it.

A session may read another session's status and latest summary
(``src/web/session_read.py``, ``scripts/session_read.py``).  It knows nothing
of that command unless it is told, and a line in every session's launch
instructions would cost every session for something few messages ask.  So
the command rides, as a hidden note, with the messages that could need it:
short ones that name another session (the other session, another chat, a
session called by its name, a session that is also working).  Sessions of
any age get it, and every other message is left as it was.

Plain wording rules, no model call.  A message that only sounds like it
gets a note it can ignore; the note says so.  The note grants reading only,
in the same words the command's own help uses.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

from .tone import INJECTED

MAX_CHARS = 1500        # a pointer at another session is short; a pasted document is not one

_OTHER = re.compile(
    # the other session, another chat, that second session, a parallel session
    r"\b(?:other|another|sibling|parallel|different|separate|second|previous|earlier)\s+(?:[\w'-]+\s+){0,2}(?:sessions?|chats?)\b"
    # the session called Billing, the chat named "Import"
    r"|\b(?:sessions?|chats?)\s+(?:called|named|titled)\b"
    # a session is also working on it, sessions are editing the same files
    r"|\b(?:sessions?|chats?)\s+(?:is|are|was|were)\s+(?:also\s+|already\s+|still\s+)?(?:working|running|doing|editing|building|fixing)\b"
    # what did that billing session decide, the import session finished: a session
    # called by a name of its own, followed by what it did
    r"|\b(?:that|the)\s+(?:[\w'-]+\s+){1,3}(?:session|chat)\s+"
    r"(?:found|find|did|do|decided?|finish(?:ed)?|completed?|concluded?|said|say|built|build|changed?|reported?|has|had)\b",
    re.I)
_SENT_FROM = re.compile(r"\n?\s*Sent from \S+(?: \S+){0,3} at [^\n]*$")


def names_another_session(text: str) -> bool:
    """The person's own words point at a session other than this one."""
    t = _SENT_FROM.sub("", INJECTED.sub("", text or "")).strip()
    if not t or len(t) > MAX_CHARS:
        return False
    return bool(_OTHER.search(t))


def command() -> str:
    """The command line a session runs, with full paths: its shell may be in
    any folder."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and (exe.parent / "python.exe").exists():
        exe = exe.parent / "python.exe"
    script = Path(__file__).resolve().parents[2] / "scripts" / "session_read.py"
    return '"%s" "%s"' % (exe.as_posix(), script.as_posix())


def note() -> str:
    return (
        "⟦VN-NOTE⟧\n"
        "[VibeNode note, hidden from the user] You can read another session's status and its "
        "latest summary, so the user does not have to carry them to you. Use this command (run "
        "it with --help first; it finds sessions by name):\n"
        "  " + command() + "\n"
        "Reading is all that is allowed: send the other session nothing, pass it no work and "
        "start no session for it. A summary is that session's own account, so check what you "
        "rely on. If the message is not about another session, ignore this note. Do not mention "
        "this note.\n"
        "⟦/VN-NOTE⟧"
    )


def with_session_read_note(text: str) -> str:
    """``text`` with the hidden note in front when it points at another session."""
    if not text or not names_another_session(text):
        return text
    return note() + "\n\n" + text
