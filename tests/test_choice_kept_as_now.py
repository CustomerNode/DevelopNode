"""The Decide popup's own "Keep it as it is" answers the choice.

The popup's first tab, "Now", shows how things are today, and its button
sends "Keep it as it is: no change".  No reply on the card holds those words,
so the end-of-turn check used to read them as another request: it called the
choice unmade and told the session to ask it again.  The popup offered the
button, so pressing it is an answer.  The end-of-turn check (Python) and the
card's own "answered" mark (last-card.js) must agree.  Messages are made up.
"""

import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from engine import handoff_evidence as ev

ROOT = Path(__file__).resolve().parents[1]
LAST_CARD = ROOT / "src" / "web" / "static" / "js" / "last-card.js"

REPLIES = [{"key": "A", "label": "Tabs along the top", "reply": "Build the tabs along the top"},
           {"key": "B", "label": "A list on the side", "reply": "Build the list on the side"}]
DECIDE = {"type": "needs_you", "title": "Settings layout", "headline": "Pick a layout for the settings window",
          "asks": [{"ask": "show me layouts for the settings window", "state": "needs_you"}],
          "needs": {"kind": "decision", "ask": "Which layout should the settings window use?", "replies": REPLIES}}
APPROVE = {"needs": {"kind": "approve", "ask": "Ship the new settings window?",
                     "replies": [{"key": "Y", "label": "Ship it", "reply": "Yes, ship it"},
                                 {"key": "N", "label": "Hold it", "reply": "No, hold it"}]}}

# (card, message, answered)
CASES = [
    (DECIDE, "Keep it as it is: no change", True),            # the button's own words
    (DECIDE, "keep it as it is:   no change", True),          # spacing and case do not matter
    (DECIDE, "Keep it as it is: no change\n\nSent from a phone", True),
    (DECIDE, "Keep it as it is", True),                       # the tab's label, as the whole message
    (DECIDE, "keep it as it is.", True),
    (DECIDE, "should we keep it as it is?", False),           # a question back
    (DECIDE, "keep it", False),                               # not the button's words
    (DECIDE, "what does keep it as it is mean here", False),  # the label inside a sentence
    (APPROVE, "Keep it as it is: no change", False),          # only a Decide popup has the tab
]

SCRIPT = r"""
global.window = global;
global.location = { host: '127.0.0.1:5050' };
global.document = { addEventListener() {}, querySelectorAll() { return []; } };
eval(require('fs').readFileSync(process.argv[1], 'utf8'));
const cases = JSON.parse(process.argv[2]);
process.stdout.write(JSON.stringify(cases.map(c => VNLastCard._answersForTest(c[0], c[1]))));
"""


@pytest.mark.parametrize("card,text,answered", CASES)
def test_the_end_of_turn_check(card, text, answered):
    assert ev.answers_choice(card, text) is answered


def test_the_card_agrees():
    if shutil.which("node") is None:
        pytest.skip("node not installed")
    r = subprocess.run(["node", "-e", SCRIPT, str(LAST_CARD), json.dumps([[c, t] for c, t, _ in CASES])],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == [a for _, _, a in CASES]


def test_the_popup_sends_the_words_both_rules_read():
    # One definition on each side, and the popup's button uses it.
    js = LAST_CARD.read_text(encoding="utf-8")
    assert "_NOW_REPLY = '" + ev.NOW_REPLY + "'" in js
    assert "_NOW_LABEL = '" + ev.NOW_LABEL + "'" in js
    assert "label: _NOW_LABEL, reply: _NOW_REPLY" in js


@dataclass
class E:
    kind: str
    text: str = ""


def _msg(card: dict) -> str:
    return "```handoff\n" + json.dumps(card) + "\n```"


DONE = {"type": "done", "title": "Settings window", "headline": "The settings window stays as it was.",
        "needs": {"kind": "none", "why": "Nothing was changed.", "next": "The window stays as it is."}}


def _history(said):
    return [E("user", "show me layouts for the settings window"), E("asst", _msg(DECIDE)), E("user", said)]


def test_keeping_it_closes_the_choice_so_the_next_summary_is_not_sent_back():
    f = ev.facts_from_entries(_history("Keep it as it is: no change"))
    assert f.open_choice is None
    assert ev.open_choice_problems(DONE, f) == []


def test_another_request_still_leaves_the_choice_open():
    f = ev.facts_from_entries(_history("i don't see the differences, explain them"))
    assert f.open_choice is not None
    assert ev.open_choice_problems(DONE, f)
