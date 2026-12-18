"""The request a summary answers is drawn in a box that opens the summary.

A summary did not show the request it answers: the only place it appeared was
a floating bar that shows only once the message has scrolled off the screen.
Now every summary starts with a small box holding the request.  The session
writes a short version (``you_asked``); a summary without one shows the
reader's own message instead, so the box never depends on the session.
Tapping the box shows the whole message.

The rule side runs directly; the box runs the real ``last-card.js``,
``last-card.css`` and ``sticky-user-msg.js`` in headless Chromium.
"""
import json
from pathlib import Path

import pytest

from engine import handoff_check as hc
from engine import handoff_evidence as ev
from engine import handoff_rules as rules

from tests.test_handoff_check import GOOD

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "src" / "web" / "static"

DONE = dict(GOOD, type="done", headline="The orders page export button saves the file.",
            status={"done": ["Export button saves the file"], "remaining": [], "broken": []})
SHORT = "Fix the empty export on the orders page, and keep the dates."
LONG = ("The export on the orders page writes a file with nothing in it. " * 6).strip()
PICTURE = "Image: /srv/app/uploads/20260101-101010-image.png"


def _facts(*requests):
    return ev.TurnFacts(requests=list(requests), last_user=requests[-1] if requests else "", turn_actions=[])


# ── the line a session writes ────────────────────────────────────────────

def test_a_summary_without_the_line_is_not_refused():
    assert rules.you_asked_format_problems(DONE) == []
    assert not [p for p in rules.format_problems(DONE) if "you_asked" in p]


def test_the_line_is_one_short_line():
    assert rules.you_asked_format_problems(dict(DONE, you_asked=SHORT)) == []
    assert rules.you_asked_format_problems(dict(DONE, you_asked="x" * rules.YOU_ASKED_MAX_CHARS)) == []
    for bad in ("", "   ", 7, ["Fix the export"], "Fix the export\nand the dates"):
        assert rules.you_asked_format_problems(dict(DONE, you_asked=bad)) == [rules.YOU_ASKED_HELP], bad
    over = rules.you_asked_format_problems(dict(DONE, you_asked="x" * (rules.YOU_ASKED_MAX_CHARS + 1)))
    assert len(over) == 1 and f"{rules.YOU_ASKED_MAX_CHARS + 1} characters" in over[0]
    assert over[0] in rules.format_problems(dict(DONE, you_asked="x" * (rules.YOU_ASKED_MAX_CHARS + 1)))


def test_the_line_is_not_counted_toward_the_length():
    assert rules.card_words(dict(DONE, you_asked=SHORT)) == rules.card_words(DONE)
    row = [r for r in rules.word_table(dict(DONE, you_asked=SHORT)) if r[0] == "you_asked"]
    assert row == [("you_asked", len(SHORT.split()), False, None)]


def test_the_line_keeps_the_requests_wording():
    # It restates a request, which may well hold a phrase a session may not use about its own work.
    said = "Should I keep the known issue in the follow-up note, as in option C"
    plain = dict(DONE)
    assert rules._checks(dict(plain, you_asked=said), "") == rules._checks(plain, "")
    assert rules.label_problems(dict(plain, you_asked=said), "") == rules.label_problems(plain, "")
    # The same words anywhere else are still caught.
    assert rules._checks(dict(plain, context=said), "") != rules._checks(plain, "")


def test_a_missing_line_is_recorded_and_nothing_is_refused_for_it():
    found = ev.you_asked_problems(DONE, _facts("fix the export button on the orders page"))
    assert len(found) == 1 and "you_asked" in found[0]
    assert ev.you_asked_problems(dict(DONE, you_asked=SHORT), _facts("x y z")) == []
    assert ev.you_asked_problems(dict(DONE, you_asked="  "), _facts("x y z")) == found
    assert ("what was asked", found[0]) in ev.quality_findings(DONE, _facts("fix the export button on the orders page"))
    assert "what was asked" in [name for name, _rule in ev.QUALITY_RULES]


def test_a_number_repeated_in_the_box_is_not_a_count_delivered():
    said = "make the 10 charts for the board deck"
    assert ev.count_problems(dict(DONE, you_asked="Make the 10 charts for the board deck"), _facts(said))
    done = dict(DONE, you_asked="Make the charts", status={"done": ["10 of 10 charts are in the deck"], "remaining": [], "broken": []})
    assert ev.count_problems(done, _facts(said)) == []


def test_the_skeleton_asks_for_the_line_on_every_kind():
    for kind in ("done", "explain", "needs_you", "blocked", "deliverable"):
        sk = hc.skeleton(kind)
        assert list(sk)[:3] == ["type", "stands", "you_asked"], kind
        assert f"at most {rules.YOU_ASKED_MAX_CHARS} characters" in sk["you_asked"]
    assert list(hc.skeleton("working"))[:2] == ["type", "you_asked"]
    assert "you_asked" in [x.strip() for x in hc._PREAMBLE.split("Not counted:")[1].split("\n")[0].rstrip(".").split(",")]


def test_sessions_are_told_about_the_line():
    assert '"you_asked": "' in rules.INSTRUCTIONS
    assert f"at most {rules.YOU_ASKED_MAX_CHARS} characters" in rules.INSTRUCTIONS


# ── the box ──────────────────────────────────────────────────────────────

sync_api = pytest.importorskip("playwright.sync_api")

from tests._browser import shared_browser_scope  # noqa: E402

CARD = {"type": "done", "stands": "applied", "you_asked": SHORT, "path": ["Orders page"], "title": "Export button",
        "headline": "The export on the orders page saves every row.", "answer": "It waits for the list now.",
        "explained": "## What changed\nThe export waits for the list of orders before it writes the file.",
        "full_answer": "## Detail\nThe export waits for the list.", "what_was_done": "Changed the export",
        "checked": "Opened the file", "zoom": {"big": "Orders export", "task": "Export saves an empty file", "now": "Fixed"},
        "needs": {"kind": "none", "why": "It is in place.", "next": "Nothing more."}}
PLAIN = {k: v for k, v in CARD.items() if k != "you_asked"}


@pytest.fixture(scope="module")
def browser():
    with shared_browser_scope() as b:
        yield b


def _user(text, extra=""):
    return f'<div class="msg user{extra}"><div class="msg-role">me</div><div class="msg-body msg-content">{text}</div></div>'


def _summary(card):
    return ('<div class="msg assistant"><div class="msg-body msg-content"><div class="vn-card-ph" data-card="'
            + json.dumps(card).replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;") + '"></div></div></div>')


_OPEN = []


@pytest.fixture(autouse=True)
def _hand_pages_back():
    """A page left open stays out of the worker's shared browser for the rest of the file."""
    yield
    while _OPEN:
        _OPEN.pop().close()


def _pre(text):
    """A message as the thread draws it: its line breaks kept."""
    return '<pre style="white-space:pre-wrap;margin:0;">' + text + '</pre>'


def _open(browser, tmp_path, body, width=390, sticky=False, tail="", before=""):
    css = [STATIC / "style.css"] if sticky else []
    links = "".join(f'<link rel="stylesheet" href="{c.as_uri()}">' for c in css + [STATIC / "css" / "last-card.css"])
    extra = (f'<script>var liveSessionId="s1";</script><script src="{(STATIC / "js" / "sticky-user-msg.js").as_uri()}"></script>'
             '<script>initStickyUserMessages(document.getElementById("live-log"));</script>') if sticky else ""
    html = f"""<!doctype html><html><head><meta charset="utf-8">{links}
<style>body{{margin:0}} #wrap{{height:600px}} #live-log{{height:600px;overflow:auto;display:block}} .msg{{display:block}}</style></head>
<body><div id="wrap"><div class="conversation" id="live-log">{body}{tail}</div></div>
<script>window.fetch = () => Promise.resolve({{ok: false, json: () => Promise.resolve({{}})}});</script>
<script>{before}</script>
<script src="{(STATIC / "js" / "last-card.js").as_uri()}"></script>
<script>VNLastCard.renderIn(document.getElementById('live-log'));</script>{extra}</body></html>"""
    f = tmp_path / "p.html"
    f.write_text(html, encoding="utf-8")
    page = browser.new_page(viewport={"width": width, "height": 700})
    _OPEN.append(page)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f.as_uri(), wait_until="load")
    page.wait_for_function("() => { const b = document.querySelector('.lm-ya'); return b && (b._stamp !== undefined); }")
    return page, errors


def _box(page, i=0):
    return page.evaluate("""(i) => { const b = document.querySelectorAll('#live-log .lm-ya')[i];
        const shown = e => getComputedStyle(e).display !== 'none';
        // Right under the status line (Needs you, Check it, Flag), above the path.
        return {first: b.parentElement.classList.contains('lm-head') && !!b.previousElementSibling
                       && b.previousElementSibling.classList.contains('lm-pillrow') && b.parentElement.firstElementChild === b.previousElementSibling,
                label: b.querySelector('.lm-ya-l').textContent, short: b.querySelector('.lm-ya-s').textContent,
                full: b.querySelector('.lm-ya-ft').textContent, fullShown: shown(b.querySelector('.lm-ya-full')),
                arrow: shown(b.querySelector('.lm-ya-chev')), role: b.getAttribute('role'), open: b.classList.contains('open'),
                expanded: b.getAttribute('aria-expanded'), hidden: b.hidden, h: b.getBoundingClientRect().height,
                lines: Math.round(b.querySelector('.lm-ya-s').getBoundingClientRect().height / parseFloat(getComputedStyle(b.querySelector('.lm-ya-s')).lineHeight))}; }""", i)


def test_the_box_sits_right_under_the_status_line(browser, tmp_path):
    page, errors = _open(browser, tmp_path, _user(LONG) + _summary(CARD))
    b = _box(page)
    assert b["first"] and not b["hidden"] and b["label"] == "You asked" and b["short"] == SHORT, b
    assert not b["fullShown"] and b["expanded"] == "false" and b["lines"] <= 2, b
    assert not errors, errors


def test_a_tap_shows_the_whole_message_and_a_second_tap_closes_it(browser, tmp_path):
    page, errors = _open(browser, tmp_path, _user(LONG) + _summary(CARD))
    closed = _box(page)
    assert closed["role"] == "button" and closed["arrow"], closed
    page.click(".lm-ya")
    opened = _box(page)
    assert opened["open"] and opened["fullShown"] and opened["full"] == LONG and opened["expanded"] == "true", opened
    assert opened["short"] == SHORT and opened["h"] > closed["h"]
    page.click(".lm-ya")
    again = _box(page)
    assert not again["open"] and not again["fullShown"] and again["h"] == closed["h"], again
    page.focus(".lm-ya")
    page.keyboard.press("Enter")
    assert _box(page)["open"]
    assert not errors, errors


def test_without_a_short_version_the_readers_own_message_fills_the_box(browser, tmp_path):
    page, errors = _open(browser, tmp_path, _user(LONG) + _summary(PLAIN))
    b = _box(page)
    assert b["short"] == LONG and b["lines"] == 2 and b["role"] == "button" and b["arrow"], b
    page.click(".lm-ya")
    opened = _box(page)
    # The message is already in the box: opening shows the rest of it, not a second copy.
    assert opened["open"] and opened["lines"] > 2 and not opened["fullShown"] and opened["full"] == "", opened
    assert not errors, errors


def test_a_box_with_nothing_more_to_show_is_plain_text(browser, tmp_path):
    page, errors = _open(browser, tmp_path, _user("Fix the empty export.") + _summary(PLAIN), width=820)
    b = _box(page)
    assert b["short"] == "Fix the empty export." and b["role"] is None and not b["arrow"], b
    page.click(".lm-ya")
    assert not _box(page)["open"]
    assert not errors, errors


def test_with_no_message_on_the_page_the_task_line_fills_the_box(browser, tmp_path):
    page, errors = _open(browser, tmp_path, _summary(PLAIN), width=820)
    b = _box(page)
    assert b["short"] == "Export saves an empty file" and not b["hidden"] and b["role"] is None, b
    page2, errors2 = _open(browser, tmp_path, _summary({k: v for k, v in PLAIN.items() if k != "zoom"}))
    assert _box(page2)["hidden"]            # no words at all: no empty box
    assert not errors and not errors2, (errors, errors2)


def test_an_attached_pictures_address_is_never_shown_as_the_request(browser, tmp_path):
    words = "Move the export button up."
    page, errors = _open(browser, tmp_path, _user(_pre(PICTURE + "\n" + words)) + _summary(PLAIN), width=820)
    assert _box(page)["short"] == words
    # Only a picture was sent: the summary's own line for the task, never an address.
    page2, errors2 = _open(browser, tmp_path, _user(_pre(PICTURE)) + _summary(PLAIN), width=820)
    assert _box(page2)["short"] == "Export saves an empty file"
    # No such line either: the box says a picture was sent.
    bare = {k: v for k, v in PLAIN.items() if k != "zoom"}
    page3, errors3 = _open(browser, tmp_path, _user(_pre(PICTURE)) + _summary(bare), width=820)
    assert _box(page3)["short"] == "(picture attached)" and not _box(page3)["hidden"]
    # Words that only begin like an attachment line are the reader's words.
    page4, errors4 = _open(browser, tmp_path, _user(_pre("Image: the logo is cut off")) + _summary(PLAIN), width=820)
    assert _box(page4)["short"] == "Image: the logo is cut off"
    assert not (errors or errors2 or errors3 or errors4), (errors, errors2, errors3, errors4)


def test_the_whole_message_names_an_attachment_in_place_of_its_address(browser, tmp_path):
    sent = PICTURE + "\n" + LONG + "\nFile: /srv/app/uploads/notes.txt"
    page, errors = _open(browser, tmp_path, _user(_pre(sent)) + _summary(CARD))
    page.click(".lm-ya")
    assert _box(page)["full"] == "(picture attached)\n" + LONG + "\n(file attached)"
    assert not errors, errors


def test_the_whole_message_is_shown_where_the_thread_cut_the_bubble(browser, tmp_path):
    # The thread shows the start of a long message; the bubble keeps all of it.
    whole = LONG + " And keep the dates in the first column."
    keep = "document.querySelector('.msg.user')._vnFullText = " + json.dumps(whole) + ";"
    page, errors = _open(browser, tmp_path, _user(LONG[:60] + "...") + _summary(CARD), before=keep)
    page.click(".lm-ya")
    assert _box(page)["full"] == whole
    page2, errors2 = _open(browser, tmp_path, _user(LONG[:60] + "...") + _summary(PLAIN), before=keep)
    assert _box(page2)["short"] == whole
    assert not errors and not errors2, (errors, errors2)


def test_a_line_a_script_posted_is_not_the_readers_message(browser, tmp_path):
    body = _user(LONG) + _user("Build finished", " vn-event-msg") + _summary(CARD)
    page, errors = _open(browser, tmp_path, body)
    page.click(".lm-ya")
    assert _box(page)["full"] == LONG
    assert not errors, errors


def test_each_summary_shows_the_message_above_it(browser, tmp_path):
    body = _user("First request " * 12) + _summary(PLAIN) + _user("Second request " * 12) + _summary(PLAIN)
    page, errors = _open(browser, tmp_path, body)
    assert _box(page, 0)["short"].startswith("First request") and _box(page, 1)["short"].startswith("Second request")
    assert not errors, errors


def test_the_words_are_drawn_as_text(browser, tmp_path):
    nasty = '<img src=x onerror="window.__hit=1"> & "quoted"'
    page, errors = _open(browser, tmp_path, _user("ok") + _summary(dict(CARD, you_asked=nasty)))
    assert _box(page)["short"] == nasty
    assert page.evaluate("() => !window.__hit && !document.querySelector('.lm-ya img')")
    assert not errors, errors


TOOLS = "".join(f'<div class="msg assistant"><div class="msg-body">tool step {i}</div></div>' for i in range(60))
# Put the summary's top at the top of the thread (where a new summary lands), plus `by` more.
SCROLL = """(by) => { const log = document.getElementById('live-log'), c = log.querySelector('.lm');
    log.scrollTop += c.getBoundingClientRect().top - log.getBoundingClientRect().top + by; }"""


def test_the_full_screen_handle_never_covers_the_box(browser, tmp_path):
    page, errors = _open(browser, tmp_path, _user(LONG) + _summary(CARD), tail=TOOLS)
    over = """() => { const b = document.querySelector('.lm-ya').getBoundingClientRect(),
        r = document.querySelector('.lm-fs-ride'), h = r.querySelector('.lm-fs').getBoundingClientRect();
        return {inside: r.classList.contains('in'), over: !(h.right <= b.left || h.left >= b.right || h.bottom <= b.top || h.top >= b.bottom)}; }"""
    page.wait_for_selector(".lm-fs-ride .lm-fs")
    clear = {"inside": True, "over": False}
    assert page.evaluate(over) == clear
    # Where a new summary lands, and at every step of scrolling the box away.
    for by in (0, 20, 40, 60, 90, 130):
        page.evaluate(SCROLL, by)
        assert page.evaluate(over) == clear, by
        page.evaluate(SCROLL, -by)
    page.click(".lm-ya")
    for by in (0, 40, 120, 200, 280):
        page.evaluate(SCROLL, by)
        assert page.evaluate(over) == clear, ("open", by)
        page.evaluate(SCROLL, -by)
    assert not errors, errors


def test_the_handle_rides_at_its_usual_height_once_the_box_has_scrolled_away(browser, tmp_path):
    height = """() => Math.round(document.querySelector('.lm-fs-ride .lm-fs').getBoundingClientRect().top
        - document.getElementById('live-log').getBoundingClientRect().top)"""
    boxed, errors = _open(browser, tmp_path, _user(LONG) + _summary(CARD), tail=TOOLS)
    bare = {k: v for k, v in PLAIN.items() if k != "zoom"}        # no words at all: no box
    plain, errors2 = _open(browser, tmp_path, _summary(bare), tail=TOOLS)
    assert plain.evaluate("() => document.querySelector('.lm-ya').hidden")
    for page in (boxed, plain):
        page.wait_for_selector(".lm-fs-ride .lm-fs")
        page.evaluate(SCROLL, 320)
    assert boxed.evaluate(height) == plain.evaluate(height) == 112
    # Landed, the summary without a box has it there already; the box moves it down.
    for page in (boxed, plain):
        page.evaluate(SCROLL, -320)
    assert plain.evaluate(height) == 112 and boxed.evaluate(height) > 112
    assert not errors and not errors2, (errors, errors2)


def test_the_floating_bar_steps_aside_while_the_box_is_on_screen(browser, tmp_path):
    page, errors = _open(browser, tmp_path, _user(LONG) + _summary(CARD), sticky=True, tail=TOOLS)
    bar = "() => document.querySelector('.sticky-user-bar').classList.contains('visible')"
    # The message has scrolled off the top and the summary's box is in view: the box says it.
    page.evaluate("""() => { const log = document.getElementById('live-log'), u = log.querySelector('.msg.user');
        log.scrollTop = u.offsetTop + u.offsetHeight + 4; }""")
    page.wait_for_timeout(120)
    assert page.evaluate("() => { const b = document.querySelector('.lm-ya').getBoundingClientRect(), c = document.getElementById('live-log').getBoundingClientRect(); return b.bottom > c.top && b.top < c.bottom; }")
    assert not page.evaluate(bar)
    # Scrolled past the box too: the bar is the only place left that shows the request.
    page.evaluate("() => { document.getElementById('live-log').scrollTop = 1e6; }")
    page.wait_for_timeout(120)
    assert page.evaluate(bar)
    assert not errors, errors
