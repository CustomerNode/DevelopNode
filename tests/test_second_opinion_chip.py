"""The "Second opinion" chip on a finished summary.

A summary of finished work ends in the verdict chips Done · Something else ·
Problem · Second opinion · Standby (expected answer first, other ways to keep
going next, Standby last).  Second opinion shows in the "verdict" state and on an answer (Read):
never on a text to send (Send), a question or Standby.
Tapping it sends the session a fixed message that starts with the
second-opinion playbook's own starting words, as plain words (not reply words
the session wrote), and the chip then says it was asked, alone, with no second
send.  Runs the real ``last-card.js`` and ``last-card.css`` in headless
Chromium through Playwright (skips without it).
"""
import json
import re
from pathlib import Path

import pytest

from tests._browser import shared_browser_scope

ROOT = Path(__file__).resolve().parents[1]
LAST_CARD = ROOT / "src" / "web" / "static" / "js" / "last-card.js"
CSS = ROOT / "src" / "web" / "static" / "css" / "last-card.css"
PLAYBOOK = ROOT / "src" / "features" / "workforce" / "second-opinion.md"
ASK = "second opinion: check this work with another AI and bring back where it agrees and disagrees"

NONE = {"kind": "none", "why": "This is in place.", "next": "Nothing runs after this."}
DONE = {"type": "done", "title": "Rounding fix", "headline": "Totals match receipts.",
        "status": {"done": ["Rounded once"]}, "needs": NONE}
ANSWER = {"type": "explain", "title": "T", "headline": "H", "answer": "A.", "needs": NONE}
EMAIL = {"type": "deliverable", "title": "T", "headline": "H", "needs": NONE,
         "deliverable": {"kind": "email", "title": "Lease", "body": "Hi"}}


@pytest.fixture(scope="module")
def browser():
    with shared_browser_scope() as b:
        yield b


def _open(browser, card, shown, tmp_path):
    ph = ("<div class=\"msg asst\"><div class=\"msg-body\"><div class=\"vn-card-ph\" data-card='"
          + json.dumps(card).replace("'", "&#39;") + "'></div></div></div>")
    f = tmp_path / "card.html"
    f.write_text(f"""<!doctype html><html><head><meta charset="utf-8">
<link rel="stylesheet" href="{CSS.as_uri()}"></head><body><div id="live-log">{ph}</div>
<script>var liveSessionId='s1', sessionKinds={{s1:'idle'}}; window.__sent=[]; window.__marked=[];
window.SessionVerb={{display:()=>{json.dumps(shown)}}};
window._liveSubmitDirect=(sid,text)=>{{ const w=text.replace(/^⟦VN-NOTE⟧[\\s\\S]*?⟦\\/VN-NOTE⟧\\s*/, ''); window.__marked.push(w!==text); window.__sent.push([sid,w]); }};
window.fetch=()=>Promise.reject(new Error('offline'));</script>
<script src="{LAST_CARD.as_uri()}"></script>
<script>VNLastCard.renderIn(document.getElementById('live-log'));</script></body></html>""", encoding="utf-8")
    page = browser.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f.as_uri(), wait_until="load")
    assert not errors, errors
    page.wait_for_function("document.querySelector('.lm.skim .lm-finish') && document.querySelector('.lm.skim .lm-finish').dataset.state")
    return page


def _visible_chips(page):
    return page.evaluate("""() => [...document.querySelectorAll('.lm-finish [data-verdict]')]
        .filter(b => b.getClientRects().length && getComputedStyle(b).display !== 'none').map(b => b.dataset.verdict)""")


def test_the_message_starts_with_the_playbooks_own_words():
    say = re.search(r"^playbook_say:\s*(.+)$", PLAYBOOK.read_text(encoding="utf-8"), re.M).group(1)
    first = say.split("|")[0].strip()
    assert first == "second opinion" and ASK.startswith(first)
    assert "'" + ASK + "'" in LAST_CARD.read_text(encoding="utf-8")


def test_finished_work_shows_it_just_before_standby(browser, tmp_path):
    page = _open(browser, DONE, "review", tmp_path)
    try:
        assert _visible_chips(page) == ["done", "next", "bad", "second", "standby"]
        assert page.locator(".lm-finish .v-second .tt").inner_text() == "Second opinion"
    finally:
        page.close()


def test_an_answer_shows_it_just_before_standby(browser, tmp_path):
    page = _open(browser, ANSWER, "review", tmp_path)
    try:
        assert _visible_chips(page) == ["gotit", "ask", "second", "standby"]
    finally:
        page.close()


def test_an_answer_with_a_suggestion_shows_it_just_before_standby(browser, tmp_path):
    card = dict(ANSWER, offer="Add the missing sources")
    page = _open(browser, card, "review", tmp_path)
    try:
        assert _visible_chips(page) == ["offer", "ask", "gotit", "second", "standby"]
        page.locator(".lm-finish .v-second").click()
        assert page.evaluate("window.__sent") == [["s1", ASK]]
        assert _visible_chips(page) == ["second"]
    finally:
        page.close()


@pytest.mark.parametrize("card,shown", [(EMAIL, "review"), (DONE, "decide"), (DONE, "standby")],
                         ids=["send", "question", "standby"])
def test_no_chip_on_any_other_card_or_status(browser, tmp_path, card, shown):
    page = _open(browser, card, shown, tmp_path)
    try:
        chips = _visible_chips(page)
        assert chips and "second" not in chips
    finally:
        page.close()


def test_tapping_it_sends_the_ask_once_and_the_chip_says_asked(browser, tmp_path):
    page = _open(browser, DONE, "review", tmp_path)
    try:
        page.locator(".lm-finish .v-second").click()
        assert page.evaluate("window.__sent") == [["s1", ASK]]
        # the hidden note names the playbook, how to load it, and forbids a stand-in reviewer
        assert page.evaluate("window.__marked") == [True]
        js = LAST_CARD.read_text(encoding="utf-8")
        note = js[js.index("const SECOND_OPINION_NOTE"):js.index("VN-NOTE\\u27e7';", js.index("const SECOND_OPINION_NOTE"))]
        assert "/api/playbooks/second-opinion" in note and "Never stand in another reviewer" in note
        assert "CARD_TAP_MARK" not in note               # fixed words, not the session's reply words
        assert page.evaluate("document.querySelector('.lm-finish').dataset.state") == "asked"
        assert page.locator(".lm-finish .v-second .tt").inner_text() == "Second opinion asked"
        assert page.locator(".lm-finish .v-second .lm-sodots").count() == 1
        # the other answers step aside while it is asked
        assert _visible_chips(page) == ["second"]
        page.locator(".lm-finish .v-second").click(force=True)
        assert page.evaluate("window.__sent.length") == 1
        # still asked after another sync, even though the status moved on
        page.evaluate("window.SessionVerb.display = () => 'working'; VNLastCard.syncDone()")
        assert _visible_chips(page) == ["second"]
    finally:
        page.close()
