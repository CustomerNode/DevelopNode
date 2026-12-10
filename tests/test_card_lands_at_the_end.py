"""End-of-turn summary cards are shown from their END, so the card's last
section, Review & respond with its answer buttons, shows whole.

Landing a card on its title left Review & respond cut off below the fold,
drawn only as the folded bar at the bottom edge, and "Jump to latest" from
inside a card went back UP to its title. A landing card, opening a session
that ends on a card, and the jump button now all go to the very bottom of
the thread (``thread-scroll.js``, ``live-panel.js``, ``last-card.js``).

The real ``index.html`` in headless Chromium at phone size; only the network
is faked.
"""

from __future__ import annotations

import json

import pytest

from tests._browser import shared_browser_scope


@pytest.fixture(scope="module")
def browser():
    with shared_browser_scope() as b:
        yield b


def _tall_card() -> str:
    card = {
        "type": "done", "path": ["Summaries"], "title": "Summary checker ceiling",
        "headline": "Broken summaries now go back up to five times before they reach you.",
        "context": "Stopping unusable end-of-turn cards.",
        "status": {"done": [f"Fix number {i} is in and checked" for i in range(1, 5)]},
        "verified": [{"check": f"Check {i}", "result": "passed", "ok": True} for i in range(1, 5)],
        "links": [{"label": "The change", "kind": "file", "url": "/static/style.css"}],
        "validate": {"how": "Open a session and look", "url": "/static/style.css"},
        "zoom": {"big": "Smart termination", "task": "Stop broken summaries", "now": "Built all three fixes"},
        "explained": " ".join(["This explains the card in more words for someone who is lost."] * 6),
        "needs": {"kind": "none", "why": "It is finished.", "next": "They go out with your next Update."},
    }
    return "```handoff\n" + json.dumps(card) + "\n```"


# How far the thread is from its very end, in px (0 = at the bottom).
TO_END = """() => { const l = document.getElementById('live-log');
  return Math.round(l.scrollHeight - l.clientHeight - l.scrollTop); }"""

# Is the card's Review & respond section wholly inside the thread's box?
MOVE_SHOWN = """() => { const l = document.getElementById('live-log');
  const cards = l.querySelectorAll('.lm'); const mv = cards[cards.length - 1].querySelector(':scope > .lm-move');
  const a = mv.getBoundingClientRect(), b = l.getBoundingClientRect();
  return a.top >= b.top - 1 && a.bottom <= b.bottom + 1; }"""


@pytest.mark.slow
def test_opening_a_session_shows_its_tall_card_from_the_end(browser):
    from tests._fake_app import CWD, FakeApp, fake_sessions, init_script
    s = fake_sessions(1)
    sid = s[0]["id"]
    app = FakeApp(browser, s, init=init_script("sessions", "grid"),
                  viewport={"width": 390, "height": 760}, clock=True,
                  extra_routes={"/api/session/": lambda r: (200, {"id": sid, "display_title": "T", "messages": []})})
    try:
        app.push("session_state", {"session_id": sid, "state": "idle", "cwd": CWD})
        app.eval(f"() => openInGUI('{sid}')")
        app.page.wait_for_function(f"typeof liveSessionId !== 'undefined' && liveSessionId === '{sid}'", timeout=10000)
        # The thread arrives over the network a moment after the panel opens;
        # by then the scroll code's observers have settled on the empty log.
        app.advance(400)
        app.push("session_log", {"session_id": sid, "total": 3, "offset": 0, "has_more": False, "entries": [
            {"kind": "user", "text": "build all three fixes"},
            {"kind": "asst", "text": "Earlier reply. " * 40},
            {"kind": "asst", "text": _tall_card()}]})
        app.page.wait_for_function("!!document.querySelector('#live-log .lm')", timeout=5000)
        # The card is taller than the thread: it is still shown from its end.
        tall = app.eval("""() => { const log = document.getElementById('live-log');
          const msgs = log.querySelectorAll('.msg');
          return msgs[msgs.length - 1].offsetHeight > log.clientHeight; }""")
        assert tall
        # The text box redraws on the next state push (turn ended / session opened).
        app.push("session_state", {"session_id": sid, "state": "idle", "cwd": CWD})
        app.advance(600)
        gap = app.eval(TO_END)
        assert gap <= 2, f"thread stopped {gap}px short of its end"
        assert app.eval(MOVE_SHOWN), "Review & respond is not wholly in view"
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
def test_a_resize_right_after_the_render_keeps_the_card_end(browser):
    """On a busy page the composer can redraw (holdBottom) after a full render
    but before the observer reports where the view is (only on the next
    rendering frame), so the "at the bottom" it holds is the empty log's. The
    render left the view at the card's end, and holdBottom keeps it there. Render and holdBottom run in one task
    here, with no frame in between: that race every time."""
    from tests._fake_app import CWD, FakeApp, fake_sessions, init_script
    s = fake_sessions(1)
    sid = s[0]["id"]
    app = FakeApp(browser, s, init=init_script("sessions", "grid"),
                  viewport={"width": 390, "height": 760}, clock=True,
                  extra_routes={"/api/session/": lambda r: (200, {"id": sid, "display_title": "T", "messages": []})})
    try:
        app.push("session_state", {"session_id": sid, "state": "idle", "cwd": CWD})
        app.eval(f"() => openInGUI('{sid}')")
        app.page.wait_for_function(f"typeof liveSessionId !== 'undefined' && liveSessionId === '{sid}'", timeout=10000)
        app.advance(400)
        # Caught up on the (still empty) thread, as a reader who just opened it.
        app.eval("() => ThreadScroll.catchUp()")
        app.advance(200)
        assert app.eval("() => ThreadScroll.atBottom()") is True
        log = {"session_id": sid, "total": 3, "offset": 0, "has_more": False, "entries": [
            {"kind": "user", "text": "build all three fixes"},
            {"kind": "asst", "text": "Earlier reply. " * 40},
            {"kind": "asst", "text": _tall_card()}]}
        gap = app.eval("""(d) => { window.__push('session_log', d);
          ThreadScroll.holdBottom();
          return (""" + TO_END + """)(); }""", log)
        assert gap <= 2, f"thread stopped {gap}px short of its end"
        assert not app.errors, app.errors
    finally:
        app.close()


def _open_with_reply(browser):
    from tests._fake_app import CWD, FakeApp, fake_sessions, init_script
    s = fake_sessions(1)
    sid = s[0]["id"]
    app = FakeApp(browser, s, init=init_script("sessions", "grid"),
                  viewport={"width": 390, "height": 760}, clock=True,
                  extra_routes={"/api/session/": lambda r: (200, {"id": sid, "display_title": "T", "messages": []})})
    app.push("session_state", {"session_id": sid, "state": "idle", "cwd": CWD})
    app.eval(f"() => openInGUI('{sid}')")
    app.page.wait_for_function(f"typeof liveSessionId !== 'undefined' && liveSessionId === '{sid}'", timeout=10000)
    app.advance(400)
    # Enough thread to scroll at phone size.
    earlier = [{"kind": "user", "text": "build all three fixes"}] + [
        {"kind": "asst", "text": "\n\n".join(["Earlier reply, step %d of the work." % i] * 6)} for i in range(8)]
    app.push("session_log", {"session_id": sid, "total": len(earlier), "offset": 0, "has_more": False,
                             "entries": earlier})
    app.page.wait_for_function("document.querySelectorAll('#live-log .msg').length >= 9", timeout=5000)
    assert app.eval("() => { const l = document.getElementById('live-log'); return l.scrollHeight > l.clientHeight * 1.5; }")
    app.advance(300)
    app.push("session_state", {"session_id": sid, "state": "working", "cwd": CWD})
    app.advance(200)
    return app, sid, CWD


@pytest.mark.slow
def test_a_card_arriving_live_lands_at_the_end(browser):
    """When the answer card arrives, the thread goes to its end. Auto scroll is on (the default); the card arrives live while
    the reader watches the bottom and the thread ends on its Review & respond."""
    app, sid, cwd = _open_with_reply(browser)
    try:
        assert app.eval("() => ThreadScroll.isLiveScroll()") is True
        app.push("session_entry", {"session_id": sid, "index": 9,
                                   "entry": {"kind": "asst", "text": _tall_card()}})
        app.page.wait_for_function("!!document.querySelector('#live-log .lm')", timeout=5000)
        app.advance(400)
        gap = app.eval(TO_END)
        assert gap <= 2, f"thread stopped {gap}px short of its end"
        assert app.eval(MOVE_SHOWN), "Review & respond is not wholly in view"
        # The turn ends and the text box redraws: the card stays put.
        app.push("session_state", {"session_id": sid, "state": "idle", "cwd": cwd})
        app.advance(600)
        gap = app.eval(TO_END)
        assert gap <= 2, f"thread stopped {gap}px short of its end"
        assert app.eval(MOVE_SHOWN), "Review & respond is not wholly in view"
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
def test_a_card_arriving_live_lands_at_the_end_after_he_scrolled_along(browser):
    """On a phone the reader scrolls down with the work during a turn; a
    touch scroll off the very bottom must not mark them READING and leave the
    card where it is. Following along near the end is not reading history: the
    card must still land at the end of the thread."""
    app, sid, _cwd = _open_with_reply(browser)
    try:
        app.eval("""() => { const l = document.getElementById('live-log');
          l.dispatchEvent(new TouchEvent('touchstart')); l.dispatchEvent(new TouchEvent('touchmove'));
          l.scrollTop = l.scrollHeight - l.clientHeight - 150; }""")
        app.advance(400)
        assert app.eval("() => ThreadScroll.state()") == "READING"
        app.push("session_entry", {"session_id": sid, "index": 9,
                                   "entry": {"kind": "asst", "text": _tall_card()}})
        app.page.wait_for_function("!!document.querySelector('#live-log .lm')", timeout=5000)
        app.advance(400)
        gap = app.eval(TO_END)
        assert gap <= 2, f"thread stopped {gap}px short of its end"
        assert app.eval(MOVE_SHOWN), "Review & respond is not wholly in view"
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
def test_a_card_lands_at_the_end_even_when_he_was_left_screens_behind(browser):
    """With Auto scroll off the thread never follows the work, so when the
    card lands the reader may be screens behind it. Holding back for a reader
    "away from the end" is wrong: it must land at the end of the thread anyway."""
    app, sid, _cwd = _open_with_reply(browser)
    try:
        app.eval("() => { const l = document.getElementById('live-log'); l.dispatchEvent(new WheelEvent('wheel')); l.scrollTop = 0; }")
        app.advance(300)
        assert app.eval("() => ThreadScroll.state()") == "READING"
        app.push("session_entry", {"session_id": sid, "index": 9,
                                   "entry": {"kind": "asst", "text": _tall_card()}})
        app.page.wait_for_function("!!document.querySelector('#live-log .lm')", timeout=5000)
        app.advance(400)
        gap = app.eval(TO_END)
        assert gap <= 2, f"thread stopped {gap}px short of its end"
        assert app.eval(MOVE_SHOWN), "Review & respond is not wholly in view"
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
def test_a_card_lands_at_the_end_in_a_tab_running_older_thread_code(browser):
    """A tab left open can keep older thread code (a tab reloads only out of
    view). The card's own file reaches open tabs live (live-assets.js), so
    the trigger lives there too: with no thread code at all, a new card still
    lands at the end of the thread."""
    app, sid, _cwd = _open_with_reply(browser)
    try:
        app.eval("() => { ThreadScroll.detach(); ThreadScroll.landCard = undefined; }")
        app.eval("() => { document.getElementById('live-log').scrollTop = 0; }")
        app.advance(200)
        app.push("session_entry", {"session_id": sid, "index": 9,
                                   "entry": {"kind": "asst", "text": _tall_card()}})
        app.page.wait_for_function("!!document.querySelector('#live-log .lm')", timeout=5000)
        app.advance(400)
        gap = app.eval(TO_END)
        assert gap <= 2, f"thread stopped {gap}px short of its end"
        assert app.eval(MOVE_SHOWN), "Review & respond is not wholly in view"
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
def test_opening_a_session_does_not_count_as_a_card_arriving(browser):
    """A full render draws many messages in one frame: the card's trigger
    must leave the thread's own positioning alone, and never fire twice."""
    from tests._fake_app import CWD, FakeApp, fake_sessions, init_script
    s = fake_sessions(1)
    sid = s[0]["id"]
    app = FakeApp(browser, s, init=init_script("sessions", "grid"),
                  viewport={"width": 390, "height": 760}, clock=True,
                  extra_routes={"/api/session/": lambda r: (200, {"id": sid, "display_title": "T", "messages": []})})
    try:
        app.push("session_state", {"session_id": sid, "state": "idle", "cwd": CWD})
        app.eval(f"() => openInGUI('{sid}')")
        app.page.wait_for_function(f"typeof liveSessionId !== 'undefined' && liveSessionId === '{sid}'", timeout=10000)
        app.advance(400)
        app.eval("() => { window.__lands = 0; const o = ThreadScroll.landCard; ThreadScroll.landCard = (el) => { window.__lands++; return o(el); }; }")
        # A short card at the end: the thread's own positioning shows it whole.
        app.push("session_log", {"session_id": sid, "total": 3, "offset": 0, "has_more": False, "entries": [
            {"kind": "user", "text": "build all three fixes"},
            {"kind": "asst", "text": "Earlier reply. " * 40},
            {"kind": "asst", "text": _tall_card()}]})
        app.page.wait_for_function("!!document.querySelector('#live-log .lm')", timeout=5000)
        app.advance(500)
        assert app.eval("() => window.__lands") == 0
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
def test_a_card_waits_for_a_swipe_in_progress_then_lands_at_the_end(browser):
    app, sid, _cwd = _open_with_reply(browser)
    try:
        # A finger is moving when the card lands: keep it "driving" for 600ms.
        app.eval("""() => { const l = document.getElementById('live-log'); l.scrollTop = 0;
          l.dispatchEvent(new TouchEvent('touchmove'));
          let n = 0; const t = setInterval(() => { l.dispatchEvent(new TouchEvent('touchmove')); if (++n > 6) clearInterval(t); }, 100); }""")
        app.push("session_entry", {"session_id": sid, "index": 9,
                                   "entry": {"kind": "asst", "text": _tall_card()}})
        app.advance(250)
        assert app.eval("() => document.getElementById('live-log').scrollTop") == 0, "jumped mid-swipe"
        app.advance(1200)
        gap = app.eval(TO_END)
        assert gap <= 2, f"thread stopped {gap}px short of its end"
        assert app.eval(MOVE_SHOWN), "Review & respond is not wholly in view"
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
def test_jump_to_latest_from_a_card_goes_to_the_end_in_one_tap(browser):
    """From anywhere in the final card, "Jump to latest" goes to the very
    bottom in one tap, so Review & respond shows whole."""
    from tests._fake_app import CWD, FakeApp, fake_sessions, init_script
    s = fake_sessions(1)
    sid = s[0]["id"]
    app = FakeApp(browser, s, init=init_script("sessions", "grid"),
                  viewport={"width": 390, "height": 760}, clock=True,
                  extra_routes={"/api/session/": lambda r: (200, {"id": sid, "display_title": "T", "messages": []})})
    try:
        app.push("session_state", {"session_id": sid, "state": "idle", "cwd": CWD})
        app.eval(f"() => openInGUI('{sid}')")
        app.page.wait_for_function(f"typeof liveSessionId !== 'undefined' && liveSessionId === '{sid}'", timeout=10000)
        app.advance(400)
        app.push("session_log", {"session_id": sid, "total": 3, "offset": 0, "has_more": False, "entries": [
            {"kind": "user", "text": "build all three fixes"},
            {"kind": "asst", "text": "Earlier reply. " * 40},
            {"kind": "asst", "text": _tall_card()}]})
        app.page.wait_for_function("!!document.querySelector('#live-log .lm')", timeout=5000)
        app.advance(300)
        # Scroll up to read the card's title.
        app.eval("() => { const l = document.getElementById('live-log'); l.dispatchEvent(new WheelEvent('wheel')); l.scrollTop = Math.max(0, l.scrollTop - 400); }")
        app.advance(200)
        assert app.eval(TO_END) > 150
        # One tap goes all the way down: Review & respond in full view.
        app.eval("() => ThreadScroll.catchUp()")
        app.advance(200)
        assert app.eval(TO_END) <= 2
        assert app.eval(MOVE_SHOWN), "Review & respond is not wholly in view"
        assert not app.errors, app.errors
    finally:
        app.close()
