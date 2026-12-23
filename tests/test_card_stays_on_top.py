"""A summary shown from its title stays there until the reader moves the thread.

Opening a session that ends on a summary puts its title at the upper edge of
the thread.  What sits above the summary keeps changing height after that:
steps fold into one line, long replies collapse, pictures load.  A browser
with scroll anchoring corrects the view by itself; one without it (Safari, so
every iPhone) keeps the same scroll offset, and the view slides down the
summary, to its last line when enough went away.  Switching between sessions
on a phone showed every summary from its end.

So the title is pinned (``_settleCardTop`` in ``thread-scroll.js``): every
change of height in the thread puts it back at the top, until the reader
scrolls, a newer message arrives, or something else moves the view on purpose.

Classic scroll (``thread-scroll-classic.js``) is the other thread design, a
per-device switch.  It holds the title the same way (``_cpHold``): a phone
with the switch on opened every summary from its end while the tests above
it, which run the default design, passed.

The real ``index.html`` in headless Chromium at phone size with scroll
anchoring switched off, which is how an iPhone lays the thread out; only the
network is faked.
"""

from __future__ import annotations

import pytest

from tests._browser import shared_browser_scope
from tests.test_card_lands_on_top_real_turn import CARD_OFF, CONFIG, ON_TOP, TO_END, _card


@pytest.fixture(scope="module")
def browser():
    with shared_browser_scope() as b:
        yield b


# No scroll anchoring, as in Safari.
NO_ANCHOR = """() => { const st = document.createElement('style');
  st.textContent = '#live-log, #live-log * { overflow-anchor: none !important; }';
  document.head.appendChild(st); }"""

# Four earlier replies go away: the thread above the summary gets shorter.
SHRINK_ABOVE = """() => { [...document.querySelectorAll('#live-log .msg.assistant')].slice(0, 4)
  .forEach(x => { x.style.display = 'none'; }); }"""

# An earlier reply grows (a picture in it finished loading).
GROW_ABOVE = """() => { const m = document.querySelector('#live-log .msg.assistant');
  const pad = document.createElement('div'); pad.style.height = '600px'; m.appendChild(pad); }"""


def _log(tag: str) -> list[dict]:
    log = [{"kind": "user", "text": f"first request in {tag}"}] + [
        {"kind": "asst", "text": "\n\n".join(["Earlier reply, step %d of the work." % n] * 6)} for n in range(6)]
    log.append({"kind": "user", "text": f"second request in {tag}"})
    for n in range(5):
        log += [{"kind": "tool_use", "id": f"s{n}", "name": "Bash", "desc": f"run step {n}"},
                {"kind": "tool_result", "tool_use_id": f"s{n}", "text": "ok " * 40}]
    log.append({"kind": "asst", "text": _card().replace("Summary landing", "Landing " + tag)})
    return log


def _app(browser, live_scroll: bool = True, sessions: int = 2, classic: bool = False):
    from tests._fake_app import FakeApp, fake_sessions, init_script
    s = fake_sessions(sessions)
    extra = "" if live_scroll else "localStorage.setItem('liveScroll', 'off');"
    if classic:
        extra += "localStorage.setItem('vnClassicScroll', 'on');"
    app = FakeApp(browser, s, init=init_script("sessions", "grid", extra=extra),
                  viewport={"width": 390, "height": 760}, clock=True,
                  context={"is_mobile": True, "has_touch": True},
                  extra_routes={"/api/session/": lambda r: (200, {"id": s[0]["id"], "display_title": "T", "messages": []}),
                                "/api/kanban/config": lambda r: (200, CONFIG),
                                "/api/session-steps/": lambda r: (200, {"steps": {}})})
    app.eval(NO_ANCHOR)
    return app, [x["id"] for x in s]


def _open(app, sid: str, tag: str) -> None:
    app.eval(f"() => openInGUI('{sid}')")
    app.page.wait_for_function(f"typeof liveSessionId !== 'undefined' && liveSessionId === '{sid}'", timeout=10000)
    app.advance(300)
    log = _log(tag)
    app.push("session_log", {"session_id": sid, "total": len(log), "offset": 0, "has_more": False, "entries": log})
    app.page.wait_for_function(
        "(t) => { const c = document.querySelector('#live-log .lm'); return !!c && c.textContent.includes(t); }",
        arg="Landing " + tag, timeout=5000)


def _where(app) -> str:
    return f"summary title is {app.eval(CARD_OFF)}px below the edge, {app.eval(TO_END)}px from the end"


@pytest.mark.slow
@pytest.mark.parametrize("live_scroll", [True, False], ids=["auto-scroll-on", "auto-scroll-off"])
@pytest.mark.parametrize("late", [600, 2500], ids=["half-a-second-in", "seconds-later"])
def test_switching_sessions_keeps_each_summary_on_its_title(browser, live_scroll, late):
    """Session after session: the thread above the summary gets shorter after
    the view was placed, and the title is still at the top every time."""
    app, (a, b) = _app(browser, live_scroll)
    try:
        for sid, tag in ((a, "one"), (b, "two"), (a, "one"), (b, "two")):
            _open(app, sid, tag)
            app.advance(late)
            assert app.eval(ON_TOP), "before anything changed: " + _where(app)
            app.eval(SHRINK_ABOVE)
            app.advance(1500)
            assert app.eval(ON_TOP), f"after the thread got shorter, opening {tag}: " + _where(app)
            assert app.eval(TO_END) > 100, "went to the summary's end, not its title"
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
def test_a_reply_above_growing_keeps_the_summary_on_its_title(browser):
    app, (a, _b) = _app(browser)
    try:
        _open(app, a, "one")
        app.advance(2500)
        app.eval(GROW_ABOVE)
        app.advance(1000)
        assert app.eval(ON_TOP), _where(app)
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
def test_his_own_scroll_ends_it(browser):
    """Once he scrolls, the thread is his: a later change above the summary
    never pulls him back to its title."""
    app, (a, _b) = _app(browser)
    try:
        _open(app, a, "one")
        app.advance(1000)
        assert app.eval(ON_TOP)
        # He swipes further down the summary.
        app.eval("""() => { const l = document.getElementById('live-log');
          l.dispatchEvent(new WheelEvent('wheel')); l.scrollTop += 400; }""")
        app.advance(600)
        assert not app.eval(ON_TOP)
        app.eval(GROW_ABOVE)
        app.advance(1500)
        assert not app.eval(ON_TOP), "pulled him back to the title after he scrolled away"
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
def test_a_newer_message_ends_it(browser):
    """Work that arrives after the summary is followed as usual: the summary
    that is no longer the newest thing does not snap the view back."""
    from tests._fake_app import CWD
    app, (a, _b) = _app(browser)
    try:
        _open(app, a, "one")
        app.advance(1000)
        assert app.eval(ON_TOP)
        n = len(_log("one"))
        app.push("session_entry", {"session_id": a, "index": n, "entry": {"kind": "user", "text": "one more thing"}})
        app.push("session_state", {"session_id": a, "state": "working", "cwd": CWD})
        app.advance(300)
        app.eval("() => { const l = document.getElementById('live-log'); l.scrollTop = l.scrollHeight; }")
        app.advance(300)
        at_end = app.eval(TO_END)
        app.eval(SHRINK_ABOVE)
        app.advance(1500)
        assert app.eval(TO_END) <= max(at_end, 4), "snapped back to an older summary after a newer message arrived"
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
def test_a_jump_made_by_something_else_wins(browser):
    """Find in thread, or a jump to an earlier message, moves the view with
    the thread's height unchanged: the summary lets go."""
    app, (a, _b) = _app(browser)
    try:
        _open(app, a, "one")
        app.advance(1000)
        assert app.eval(ON_TOP)
        app.eval("() => { document.getElementById('live-log').scrollTop = 120; }")
        app.advance(600)
        app.eval(GROW_ABOVE)
        app.advance(1500)
        assert not app.eval(ON_TOP), "the summary took the view back from a jump made elsewhere"
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
@pytest.mark.parametrize("touch", ["touchstart", "mousedown"])
def test_a_tap_is_not_a_scroll(browser, touch):
    """A tap on the thread moves nothing (a tap on the summary, or the tap
    that opened the session reaching the thread late): the title stays put
    through it, also when the thread gets shorter while the finger is down."""
    app, (a, _b) = _app(browser)
    try:
        _open(app, a, "one")
        app.advance(40)
        app.eval("(t) => { document.getElementById('live-log').dispatchEvent(new Event(t, {bubbles: true})); }", touch)
        app.eval(SHRINK_ABOVE)
        app.advance(1500)
        assert app.eval(ON_TOP), _where(app)
        app.eval("(t) => { document.getElementById('live-log').dispatchEvent(new Event(t, {bubbles: true})); }", touch)
        app.advance(1000)
        app.eval(GROW_ABOVE)
        app.advance(1500)
        assert app.eval(ON_TOP), "after a second tap: " + _where(app)
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
def test_the_text_box_redrawing_never_takes_the_view_to_the_end(browser):
    """The text box redraws after a session opens and asks the thread to stay
    at its end if the reader was there.  A summary shown from its title is
    not at the end, whatever was measured a moment earlier."""
    app, (a, _b) = _app(browser)
    try:
        _open(app, a, "one")
        app.advance(400)
        # The view is shoved to the end (the thread got shorter) and the text
        # box redraws before anything corrected it.
        app.eval("""() => { const l = document.getElementById('live-log'); l.scrollTop = l.scrollHeight;
                           ThreadScroll.holdBottom(); }""")
        app.advance(50)
        app.eval("() => ThreadScroll.holdBottom()")
        app.advance(1000)
        assert app.eval(ON_TOP), _where(app)
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
def test_a_summary_left_off_its_title_is_written_down(browser):
    """If a summary is not on its title a few seconds after it was shown from
    it, and the reader did not move it, one line goes to the diagnostic log;
    nothing is written when all is well."""
    app, (a, b) = _app(browser)
    try:
        app.eval("""() => { window.__diag = []; const f = window.fetch;
          window.fetch = function (u, o) { if (String(u).indexOf('/api/client-log') >= 0) { window.__diag.push(JSON.parse(o.body).msg); return Promise.resolve(new Response('{}')); }
                                           return f.apply(this, arguments); }; }""")
        _open(app, a, "one")
        app.advance(4000)
        assert app.eval("() => window.__diag.filter(m => m.indexOf('card-not-on-top') === 0)") == []
        # A fault: the view is taken off the title with no reader and no reason.
        _open(app, b, "two")
        app.advance(500)
        # The thread stops taking a new position, then gets shorter.
        app.eval("""() => { const d = Object.getOwnPropertyDescriptor(Element.prototype, 'scrollTop');
          const l = document.getElementById('live-log');
          Object.defineProperty(l, 'scrollTop', { configurable: true, get() { return d.get.call(l); }, set() {} }); }""")
        app.eval(SHRINK_ABOVE)
        app.advance(4000)
        lines = app.eval("() => window.__diag.filter(m => m.indexOf('card-not-on-top') === 0)")
        assert len(lines) == 1 and "pinned=1" in lines[0], lines
    finally:
        app.close()


# ── Classic scroll: the same promise in the other thread design ─────────────

@pytest.mark.slow
@pytest.mark.parametrize("late", [100, 600, 2500], ids=["at-once", "half-a-second-in", "seconds-later"])
def test_classic_scroll_keeps_each_summary_on_its_title(browser, late):
    """Session after session with Classic scroll on: the thread above the
    summary gets shorter after the view was placed, and the title is still at
    the top every time."""
    app, (a, b) = _app(browser, classic=True)
    try:
        assert app.eval("() => vnClassicScroll()")
        for sid, tag in ((a, "one"), (b, "two"), (a, "one"), (b, "two")):
            _open(app, sid, tag)
            app.advance(late)
            assert app.eval(ON_TOP), "before anything changed: " + _where(app)
            app.eval(SHRINK_ABOVE)
            app.advance(1500)
            assert app.eval(ON_TOP), f"after the thread got shorter, opening {tag}: " + _where(app)
            assert app.eval(TO_END) > 100, "went to the summary's end, not its title"
            app.eval(GROW_ABOVE)
            app.advance(1000)
            assert app.eval(ON_TOP), f"after a reply above grew, opening {tag}: " + _where(app)
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
def test_classic_scroll_the_text_box_redrawing_keeps_the_title(browser):
    """Classic scroll settles the thread each time the text box redraws.  That
    settle, a session state arriving, and the thread getting shorter in
    between leave the summary on its title."""
    from tests._fake_app import CWD
    app, (a, _b) = _app(browser, classic=True)
    try:
        _open(app, a, "one")
        app.advance(200)
        app.push("session_state", {"session_id": a, "state": "idle", "cwd": CWD})
        app.advance(120)
        app.eval(SHRINK_ABOVE)
        app.push("session_state", {"session_id": a, "state": "idle", "cwd": CWD})
        app.advance(1500)
        assert app.eval(ON_TOP), _where(app)
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
@pytest.mark.parametrize("how", ["swipe", "wheel"])
def test_classic_scroll_his_own_scroll_ends_it(browser, how):
    app, (a, _b) = _app(browser, classic=True)
    try:
        _open(app, a, "one")
        app.advance(1000)
        assert app.eval(ON_TOP)
        if how == "swipe":
            app.eval("""() => { const l = document.getElementById('live-log');
              l.dispatchEvent(new Event('touchstart', {bubbles: true}));
              l.dispatchEvent(new Event('touchmove', {bubbles: true})); l.scrollTop += 400;
              setTimeout(() => l.dispatchEvent(new Event('touchend', {bubbles: true})), 100); }""")
        else:
            app.eval("""() => { const l = document.getElementById('live-log');
              l.dispatchEvent(new WheelEvent('wheel', {bubbles: true})); l.scrollTop += 400; }""")
        app.advance(600)
        assert not app.eval(ON_TOP), "his scroll was undone"
        app.eval(GROW_ABOVE)
        app.advance(1500)
        assert not app.eval(ON_TOP), "pulled him back to the title after he scrolled away"
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
def test_classic_scroll_a_tap_is_not_a_scroll(browser):
    app, (a, _b) = _app(browser, classic=True)
    try:
        _open(app, a, "one")
        app.advance(40)
        app.eval("""() => { const l = document.getElementById('live-log');
          l.dispatchEvent(new Event('touchstart', {bubbles: true}));
          l.dispatchEvent(new Event('touchend', {bubbles: true})); }""")
        app.eval(SHRINK_ABOVE)
        app.advance(1500)
        assert app.eval(ON_TOP), _where(app)
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
def test_classic_scroll_a_newer_message_is_followed(browser):
    """Work that arrives after the summary is followed as Classic scroll
    always did: the older summary does not take the view back."""
    from tests._fake_app import CWD
    app, (a, _b) = _app(browser, classic=True)
    try:
        _open(app, a, "one")
        app.advance(1000)
        assert app.eval(ON_TOP)
        n = len(_log("one"))
        app.push("session_entry", {"session_id": a, "index": n, "entry": {"kind": "user", "text": "one more thing"}})
        app.push("session_state", {"session_id": a, "state": "working", "cwd": CWD})
        app.advance(400)
        app.eval(SHRINK_ABOVE)
        app.advance(1500)
        assert app.eval(TO_END) <= 4, "an older summary took the view back from a newer message: " + _where(app)
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
def test_classic_scroll_a_jump_he_pressed_wins(browser):
    """Something he pressed that takes the view far from the title (find in
    thread, a jump to an earlier message) keeps it; with nothing pressed, a
    move nobody asked for is put back."""
    app, (a, _b) = _app(browser, classic=True)
    try:
        _open(app, a, "one")
        app.advance(1000)
        app.eval("() => { document.getElementById('live-log').scrollTop = 120; }")
        app.advance(600)
        assert app.eval(ON_TOP), "a move nobody asked for stayed: " + _where(app)
        app.eval("""() => { document.body.dispatchEvent(new MouseEvent('click', {bubbles: true}));
                           document.getElementById('live-log').scrollTop = 120; }""")
        app.advance(600)
        app.eval(GROW_ABOVE)
        app.advance(1500)
        assert not app.eval(ON_TOP), "the summary took the view back from a jump he pressed"
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
def test_classic_scroll_a_summary_left_off_its_title_is_written_down(browser):
    app, (a, b) = _app(browser, classic=True)
    try:
        app.eval("""() => { window.__diag = []; const f = window.fetch;
          window.fetch = function (u, o) { if (String(u).indexOf('/api/client-log') >= 0) { window.__diag.push(JSON.parse(o.body).msg); return Promise.resolve(new Response('{}')); }
                                           return f.apply(this, arguments); }; }""")
        _open(app, a, "one")
        app.advance(4000)
        assert app.eval("() => window.__diag.filter(m => m.indexOf('card-not-on-top') === 0)") == []
        _open(app, b, "two")
        app.advance(500)
        app.eval("""() => { const d = Object.getOwnPropertyDescriptor(Element.prototype, 'scrollTop');
          const l = document.getElementById('live-log');
          Object.defineProperty(l, 'scrollTop', { configurable: true, get() { return d.get.call(l); }, set() {} }); }""")
        app.eval(SHRINK_ABOVE)
        app.advance(4000)
        lines = app.eval("() => window.__diag.filter(m => m.indexOf('card-not-on-top') === 0)")
        assert len(lines) == 1 and "classic=1" in lines[0] and "pinned=1" in lines[0], lines
    finally:
        app.close()
