"""A message that points at another session carries the command that reads
it, as a hidden note; every other message is left as it was
(src/shared/session_read_note.py).  The note to a session about the other
sessions of its project names the same command (src/web/session_awareness.py).

A session only knows the command when it is told, and the note grants
reading only."""
from pathlib import Path

import pytest

from shared.session_read_note import MAX_CHARS, command, names_another_session, note, with_session_read_note
from shared.tone import INJECTED
from web.routes.ws_events import (_with_mobile_preamble, _with_safeguard_note, _with_session_read_note,
                                  _with_tone_note, _with_waits_note)
from web.titling import _INJECTED_BLOCK

REPO = Path(__file__).resolve().parents[1]

POINTS = [
    "look at the other session and tell me whether the importer got finished",
    "what did the other session find?",
    "another session is rebuilding the report page, stay clear of its files",
    "another chat already fixed the importer, reuse what it did",
    "the session called Order import has the numbers, use them",
    "ask the chat named Billing what it decided",
    "a session is also editing the report page",
    "two sessions are working on the board right now",
    "what did that billing session decide about refunds",
    "the import session finished, pick up from its result",
    "see what the previous session concluded before you start",
    "a parallel session has the refund numbers",
]

LEFT_ALONE = [
    "",
    "fix the login button",
    "start a new session for this",                  # no other session is pointed at
    "rename this session to Billing",
    "the session timed out, log me back in",         # a sign-in session
    "add a chat box to the page",
    "why did my session stop",
    "sessions should sort by name",
    "make the other button blue",
]


@pytest.mark.parametrize("said", POINTS)
def test_a_message_that_points_at_another_session_gets_the_note(said):
    assert names_another_session(said), said
    out = with_session_read_note(said)
    assert out.startswith("⟦VN-NOTE⟧") and out.endswith(said)
    assert command() in out


@pytest.mark.parametrize("said", LEFT_ALONE)
def test_every_other_message_is_left_as_it_was(said):
    assert not names_another_session(said), said
    assert with_session_read_note(said) == said


def test_a_long_message_is_left_alone():
    long = "the other session found this. " + "x " * MAX_CHARS
    assert not names_another_session(long) and with_session_read_note(long) == long


def test_the_note_grants_reading_only():
    n = note()
    assert "status and its latest summary" in n
    assert "send the other session nothing, pass it no work and start no session for it" in n
    assert "that session's own account" in n and "ignore this note" in n


def test_the_command_is_the_real_script_with_full_paths():
    parts = command().split('"')
    assert Path(parts[1]).is_absolute()
    assert Path(parts[3]).is_absolute() and Path(parts[3]).is_file() and Path(parts[3]).name == "session_read.py"


def test_the_note_is_hidden_the_way_every_hidden_note_is():
    said = "what did the other session find?"
    msg = _with_mobile_preamble(_with_session_read_note(_with_tone_note(said)))
    assert INJECTED.sub("", msg).strip() == said
    assert _INJECTED_BLOCK.sub("", msg).strip() == said


def test_a_hidden_note_never_sets_this_one_off():
    """The wording rules read only what the person typed: the waits note
    in front of a message names no other session for this rule."""
    said = "make the report task wait on the import task"
    out = _with_session_read_note(_with_safeguard_note(_with_waits_note(_with_tone_note(said))))
    assert out.count("⟦VN-NOTE⟧") == 1 and command() not in out
    both = "the other session set a wait: make the report task wait on the import task"
    out = _with_session_read_note(_with_safeguard_note(_with_waits_note(_with_tone_note(both))))
    assert out.count("⟦VN-NOTE⟧") == 2 and out.startswith(note()) and out.endswith(both)


def test_both_ways_a_message_is_sent_add_the_note():
    """A new session's first message and a message to a running session each
    pass through the note, outside the other hidden notes."""
    src = (REPO / "src/web/routes/ws_events.py").read_text(encoding="utf-8")
    assert src.count("_with_session_read_note(_with_safeguard_note(_with_waits_note(_with_tone_note(") == 2


def test_a_broken_note_never_fails_a_send(monkeypatch):
    import shared.session_read_note as rn
    monkeypatch.setattr(rn, "with_session_read_note", lambda text: 1 / 0)
    assert _with_session_read_note("what did the other session find?") == "what did the other session find?"


def test_the_note_about_other_sessions_names_the_command(monkeypatch):
    from web import session_awareness as sa
    monkeypatch.setattr(sa, "_get_all_states_cached", lambda engine: [
        {"session_id": "other-1", "name": "Order import", "state": "idle", "cwd": "/repo/shop",
         "created_ts": 0, "tracked_files": []}])
    monkeypatch.setattr(sa, "state_in_project", lambda state, project: True)
    out = sa.build_cross_session_context(object(), "shop", "me-1")
    assert out and "Order import" in out
    assert "6. **You may read another session's status and latest summary**" in out
    assert command() + ' show "<its name>"' in out
    assert "Do not attempt to coordinate with or send messages to other sessions." in out      # the rule stands


def test_the_note_about_other_sessions_survives_a_missing_command(monkeypatch):
    import shared.session_read_note as rn
    from web import session_awareness as sa
    monkeypatch.setattr(rn, "command", lambda: 1 / 0)
    assert sa._read_command() == "scripts/session_read.py"
