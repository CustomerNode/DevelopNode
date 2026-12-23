"""A message that could be asking for a wait between Workflow tasks carries
the command that sets one, as a hidden note; every other message is left as
it was (src/shared/waits_note.py).

The queue shows no control for waits, so a session is the way to set one,
and a session only knows the command when the message brings it."""
from pathlib import Path

import pytest

from engine import handoff_evidence
from shared.tone import INJECTED
from shared.waits_note import MAX_CHARS, asks_for_wait, command, note, with_waits_note
from web.routes.ws_events import _with_mobile_preamble, _with_tone_note, _with_waits_note
from web.titling import _INJECTED_BLOCK

REPO = Path(__file__).resolve().parents[1]

ASKS = [
    "make the report task wait on the import task",
    "Make task Build the report wait on task Import the orders.",
    "which tasks are waiting, and on what?",
    "what waits on what in the workflow",
    "the digest task depends on the report task",
    "what is blocking the release task",
    "the import unblocks two tasks, which ones",
    "don't start the deploy task until the migration task is complete",
    "once the import task is done, the report task can start",
    "after the export is finished the cleanup task should run",
    "stop the digest task waiting on the import",
    "put the report in the queue behind the import: it waits for it",
]

LEFT_ALONE = [
    "",
    "fix the login button",
    "add a task for the dark theme",                 # the board, no wait
    "wait, that is wrong",                           # a wait, no board
    "it depends on the weather",
    "after the tests are done, publish it",
    "rename the workflow column",
    "why is the sidebar blocked on my phone",
]


@pytest.mark.parametrize("said", ASKS)
def test_a_message_that_could_ask_for_a_wait_is_spotted(said):
    assert asks_for_wait(said)


@pytest.mark.parametrize("said", LEFT_ALONE)
def test_every_other_message_is_left_alone(said):
    assert not asks_for_wait(said)
    assert with_waits_note(said) == said


def test_a_pasted_document_is_not_a_request_for_a_wait():
    text = "make the report task wait on the import task. " + "More of the review. " * 90
    assert len(text) > MAX_CHARS and not asks_for_wait(text)


def test_the_note_goes_in_front_and_names_a_command_that_exists():
    msg = "make the report task wait on the import task\n\nSent from Mobile at 2026-01-01 10:00 AM"
    out = with_waits_note(msg)
    assert out == note() + "\n\n" + msg
    assert out.startswith("⟦VN-NOTE⟧\n[VibeNode note, hidden from the user]") and command() in out
    exe, script = [p.strip('"') for p in command().split('" "')]
    assert Path(script) == REPO / "scripts" / "task_waits.py" and Path(script).is_file()
    assert Path(exe).is_file()
    assert _with_waits_note(msg) == out


def test_only_the_persons_own_words_are_read():
    """The blocks the app adds to a message, and its "Sent from" line, hold
    words of their own; they never bring the note."""
    plain = "make it blue"
    assert not asks_for_wait(_with_mobile_preamble(plain))
    assert not asks_for_wait(note() + "\n\n" + plain)             # the note's own words name tasks and waits
    assert not asks_for_wait("fix the task list\n\nSent from Waiting Room at 2026-01-01 10:00 AM")
    assert asks_for_wait(_with_mobile_preamble(_with_tone_note("make the report task wait on the import task")))


def test_the_note_never_reaches_the_persons_words():
    said = "make the report task wait on the import task"
    msg = _with_mobile_preamble(_with_waits_note(_with_tone_note(said)))
    assert "VN-NOTE" in msg
    assert handoff_evidence.clean_request(msg).strip() == said
    assert INJECTED.sub("", msg).strip() == said
    assert "VN-NOTE" not in _INJECTED_BLOCK.sub("", msg)
    js = (REPO / "src/web/static/js/live-panel.js").read_text(encoding="utf-8")
    assert "⟦VN-(?:MOBILE|NOTE)⟧" in js


def test_the_note_says_when_to_ignore_it_and_claims_no_status_change():
    text = " ".join(note().split())
    assert "If the message is about something else, ignore this note." in text
    assert "Change a wait only as this message asks." in text
    assert "Setting a wait changes no task's status" in text
    assert "Do not mention this note." in text


def test_the_start_buttons_own_request_does_not_carry_it():
    """The queue's Start button sends a fixed request for every task started;
    a note on each of those would be noise."""
    from web import workflow_queue
    assert not asks_for_wait(workflow_queue.ORCHESTRATOR_START)


def test_both_ways_a_message_is_sent_add_the_note():
    """A new session's first message and a message to a running session each
    pass through the note, beside the tone note."""
    src = (REPO / "src/web/routes/ws_events.py").read_text(encoding="utf-8")
    assert src.count("_with_waits_note(_with_tone_note(") == 2


def test_a_broken_note_never_fails_a_send(monkeypatch):
    import shared.waits_note as wn
    monkeypatch.setattr(wn, "with_waits_note", lambda text: 1 / 0)
    assert _with_waits_note("make the report task wait on the import task") == "make the report task wait on the import task"
