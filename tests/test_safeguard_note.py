"""A message that sends finished work back carries the way to make it a
check, as a hidden note; so does the tap that answers a safeguard's Approve
button; every other message is left as it was (src/shared/safeguard_note.py).

A paragraph in every session's launch instructions would cost every session
for a step few messages start, so the instruction rides with exactly the
messages that start it."""
from pathlib import Path

import pytest

from engine import handoff_evidence
from engine import safeguards as sg
from shared.safeguard_note import (CAME_BACK, approved_note, approves, command, note, sends_back,
                                   with_safeguard_note)
from shared.tone import INJECTED
from web.routes.ws_events import (_with_mobile_preamble, _with_safeguard_note, _with_tone_note,
                                  _with_waits_note)
from web.titling import _INJECTED_BLOCK

REPO = Path(__file__).resolve().parents[1]

SENDS_BACK = [
    "Problem: the export drops the last row",
    "Problem:",
    "Flagged summary: too long, and the title names the wrong page",
    "  Problem: the total is wrong",
    "Problem: the total is wrong\n\nSent from Mobile at 2026-01-01 10:00 AM",
]

LEFT_ALONE = [
    "",
    "fix the login button",
    "there is a problem: the total is wrong",        # the word, not the button's opening
    "the problem: nobody tested it",
    "I think Problem: is the wrong word for that button",
    "Something else: make it blue",
    "Wrong kind of card: you ended on a Done card.",
    "Approve the plan and go",                       # an approval of something else
    "Approve bar-0a1b2c3d: leave out the look at the page",
    "please Approve sg-0a1b2c3d",
    "Approve sg-0a1b: too short to be an id",
]


@pytest.mark.parametrize("said", SENDS_BACK)
def test_a_message_that_sends_work_back_is_spotted(said):
    assert sends_back(said)
    assert with_safeguard_note(said) == note() + said


@pytest.mark.parametrize("said", LEFT_ALONE)
def test_every_other_message_is_left_alone(said):
    assert not sends_back(said) and not approves(said)
    assert with_safeguard_note(said) == said
    assert _with_safeguard_note(said) == said


@pytest.mark.parametrize("prefix", ["sg-", "so-", "sr-", "sn-"])
def test_the_tap_on_an_approve_button_brings_the_command_that_applies_it(prefix):
    said = f"Approve {prefix}0a1b2c3d: Add an ordinary safeguard to shop: refuse a step that deletes the orders table"
    assert approves(said) == prefix + "0a1b2c3d"
    out = with_safeguard_note(said)
    assert out == approved_note(prefix + "0a1b2c3d") + said
    assert command() + " sync" in out and prefix + "0a1b2c3d" in out.split("⟦/VN-NOTE⟧")[0]


def test_both_sides_open_on_the_same_words():
    """What the web side spots and what the stop rule counts are one list."""
    assert tuple(prefix for prefix, _ in sg.CAME_BACK) == CAME_BACK
    for said in SENDS_BACK:
        assert sg.came_back(said)
    for prefix in sg.PREFIXES:
        assert approves(f"Approve {prefix}0a1b2c3d: something")


def test_the_note_names_a_command_that_exists_and_answers():
    exe, script = [p.strip('"') for p in command().split('" "')]
    assert Path(script) == REPO / "src" / "engine" / "safeguards.py" and Path(script).is_file()
    assert Path(exe).is_file()
    assert command() == sg.command()
    said = []
    assert sg.main(["help"], out=said.append) == 0
    text = "\n".join(said)
    for word in ("propose", "none", "sync", "override", "retire", "review", "notes"):
        assert word in text


def test_only_the_persons_own_words_are_read():
    """The blocks the app adds to a message hold words of their own; they
    never bring the note, and they never hide the person's opening."""
    assert not sends_back(_with_mobile_preamble("make it blue"))
    assert not sends_back(note() + "make it blue")               # the note's own words name a fault and a check
    assert not approves(approved_note("sg-0a1b2c3d") + "make it blue")
    assert sends_back(_with_mobile_preamble(_with_tone_note("Problem: why is the total wrong?")))


def test_the_note_never_reaches_the_persons_words():
    said = "Problem: the export drops the last row"
    msg = _with_mobile_preamble(_with_safeguard_note_on(said))
    assert "VN-NOTE" in msg
    assert handoff_evidence.clean_request(msg).strip() == said
    assert INJECTED.sub("", msg).strip() == said
    assert "VN-NOTE" not in _INJECTED_BLOCK.sub("", msg)
    assert sg.came_back(msg) == "problem"                        # the stop rule still reads it as sent back


def _with_safeguard_note_on(text):
    import os
    old = os.environ.get("VIBENODE_SAFEGUARDS")
    os.environ["VIBENODE_SAFEGUARDS"] = "1"
    try:
        return _with_safeguard_note(_with_waits_note(_with_tone_note(text)))
    finally:
        if old is None:
            os.environ.pop("VIBENODE_SAFEGUARDS", None)
        else:
            os.environ["VIBENODE_SAFEGUARDS"] = old


def test_an_approval_sent_with_its_note_is_still_the_persons_approval(tmp_path):
    """The record reads the tap from the session's history, where the note
    sits in front of it."""
    import json
    said = "Approve sg-0a1b2c3d: Add an ordinary safeguard to shop: refuse a step that deletes the orders table"
    history = tmp_path / "session.jsonl"
    rows = [{"type": "user", "message": {"content": _with_mobile_preamble(_with_safeguard_note_on(said))}},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "Approve sg-11111111: no"}]}}]
    history.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    assert sg.approvals_in(history) == ["sg-0a1b2c3d"]


def test_the_note_says_what_a_proposal_is_and_is_not():
    text = " ".join(note().split())
    assert "Fix it first." in text
    assert "propose ONE safeguard for this project" in text
    assert "A proposal enforces nothing" in text and "only the user's tap turns it on" in text
    assert "A test must be seen failing on the fault before you fix it" in text
    assert "record why" in text
    assert "Do not mention this note." in text
    assert "Do not mention this note." in " ".join(approved_note("so-0a1b2c3d").split())


def test_both_ways_a_message_is_sent_add_the_note():
    """A new session's first message and a message to a running session each
    pass through the note, outside the two notes that were there before."""
    src = (REPO / "src/web/routes/ws_events.py").read_text(encoding="utf-8")
    assert src.count("_with_safeguard_note(_with_waits_note(_with_tone_note(") == 2


def test_switched_off_no_message_carries_it(monkeypatch):
    monkeypatch.setenv("VIBENODE_SAFEGUARDS", "0")
    assert _with_safeguard_note("Problem: the export drops the last row") == "Problem: the export drops the last row"
    monkeypatch.setenv("VIBENODE_SAFEGUARDS", "1")
    assert _with_safeguard_note("Problem: the export drops the last row").startswith("⟦VN-NOTE⟧")


def test_a_broken_note_never_fails_a_send(monkeypatch):
    import shared.safeguard_note as sn
    monkeypatch.setenv("VIBENODE_SAFEGUARDS", "1")
    monkeypatch.setattr(sn, "with_safeguard_note", lambda text: 1 / 0)
    assert _with_safeguard_note("Problem: the export drops the last row") == "Problem: the export drops the last row"
