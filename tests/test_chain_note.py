"""A message that could be asking to run a plan as a chain of Workflow tasks
carries the command that makes one, as a hidden note; every other message is
left as it was (src/shared/chain_note.py).

The board shows no control for chains, so a session is the way to make one,
and a session only knows the command when the message brings it."""
from pathlib import Path

import pytest

from engine import handoff_evidence
from shared.chain_note import MAX_CHARS, asks_for_chain, command, note, with_chain_note
from shared.tone import INJECTED
from web.routes.ws_events import (_with_chain_note, _with_mobile_preamble, _with_safeguard_note,
                                  _with_session_read_note, _with_tone_note, _with_waits_note)
from web.titling import _INJECTED_BLOCK

REPO = Path(__file__).resolve().parents[1]

ASKS = [
    "run this plan as a chain",
    "make a chain of tasks from the five steps above",
    "chain these sessions so each one starts when the one before is done",
    "how does the order cleanup chain stand on the board",
    "put the plan on the workflow as a chain",
    "Chain the three stages and report once at the end.",
]

LEFT_ALONE = [
    "",
    "fix the login button",
    "run this plan",                                  # a plan, no chain
    "the supply chain numbers look wrong",            # a chain, nothing of the board
    "add a task for the dark theme",
    "what is the chain of custody here",
    "make the report task wait on the import task",   # a wait, which has a note of its own
]


@pytest.mark.parametrize("said", ASKS)
def test_a_message_that_could_ask_for_a_chain_is_spotted(said):
    assert asks_for_chain(said)


@pytest.mark.parametrize("said", LEFT_ALONE)
def test_every_other_message_is_left_alone(said):
    assert not asks_for_chain(said)
    assert with_chain_note(said) == said


def test_a_pasted_document_is_not_a_request_for_a_chain():
    text = "run this plan as a chain. " + "More of the review. " * 90
    assert len(text) > MAX_CHARS and not asks_for_chain(text)


def test_the_note_goes_in_front_and_names_a_command_that_exists():
    msg = "run this plan as a chain\n\nSent from Mobile at 2026-01-01 10:00 AM"
    out = with_chain_note(msg)
    assert out == note() + "\n\n" + msg
    assert out.startswith("⟦VN-NOTE⟧\n[VibeNode note, hidden from the user]") and command() in out
    exe, script = [p.strip('"') for p in command().split('" "')]
    assert Path(script) == REPO / "scripts" / "chain.py" and Path(script).is_file()
    assert Path(exe).is_file()
    assert _with_chain_note(msg) == out


def test_only_the_persons_own_words_are_read():
    """The blocks the app adds to a message, and its "Sent from" line, hold
    words of their own; they never bring the note."""
    plain = "make it blue"
    assert not asks_for_chain(_with_mobile_preamble(plain))
    assert not asks_for_chain(note() + "\n\n" + plain)            # the note's own words name a chain and a plan
    assert not asks_for_chain("fix the plan page\n\nSent from Chain Bridge at 2026-01-01 10:00 AM")
    assert asks_for_chain(_with_mobile_preamble(_with_tone_note("run this plan as a chain")))


def test_the_note_never_reaches_the_persons_words():
    said = "run this plan as a chain"
    msg = _with_mobile_preamble(_with_chain_note(_with_tone_note(said)))
    assert "VN-NOTE" in msg
    assert handoff_evidence.clean_request(msg).strip() == said
    assert INJECTED.sub("", msg).strip() == said
    assert "VN-NOTE" not in _INJECTED_BLOCK.sub("", msg)


def test_the_note_says_when_to_ignore_it_and_leaves_the_release_to_the_person():
    text = " ".join(note().split())
    assert "If the message is about something else, ignore this note." in text
    assert "Make a chain only as this message asks." in text
    assert "only after the user marks the step before it Complete" in text
    assert "never mark a task yourself" in text
    assert "Do not mention this note." in text


def test_the_start_buttons_own_request_does_not_carry_it():
    """The queue's Start button sends a fixed request for every task started,
    a chain's links among them; a note on each of those would be noise."""
    from web import task_autostart, workflow_queue
    assert not asks_for_chain(workflow_queue.ORCHESTRATOR_START)
    assert not asks_for_chain(task_autostart.started_line(["Import the orders"]) + "\n\n" + workflow_queue.ORCHESTRATOR_START)


def test_both_ways_a_message_is_sent_add_the_note_and_the_other_notes_still_ride():
    """A new session's first message and a message to a running session each
    pass through the note, outside the notes that were there before it."""
    src = (REPO / "src/web/routes/ws_events.py").read_text(encoding="utf-8")
    assert src.count("_with_chain_note(_with_session_read_note(_with_safeguard_note(_with_waits_note(_with_tone_note(") == 2
    both = "make the chain's second task wait on the first task"
    out = _with_chain_note(_with_session_read_note(_with_safeguard_note(_with_waits_note(_with_tone_note(both)))))
    assert out.count("⟦VN-NOTE⟧") == 2 and "chain.py" in out and "task_waits.py" in out
    assert handoff_evidence.clean_request(out).strip() == both


def test_a_broken_note_never_fails_a_send(monkeypatch):
    import shared.chain_note as cn
    monkeypatch.setattr(cn, "with_chain_note", lambda text: 1 / 0)
    assert _with_chain_note("run this plan as a chain") == "run this plan as a chain"
