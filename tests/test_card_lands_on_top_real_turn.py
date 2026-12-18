"""A summary that closes a real turn is shown from its title when it arrives.

``test_card_lands_on_top.py`` drives a summary arriving on its own.  A real
turn ends differently, and this file replays that ending on the real page
at phone size: Smart termination on (the steps fold into one line), a run of
tool steps, the summary's own check, the summary itself right after the
check's result, then the turn going idle and the text box redrawing.  After
all of it the summary's title must sit at the upper edge of the thread, with
Auto scroll on and with it off.

The real ``index.html`` in headless Chromium; only the network is faked.
"""

from __future__ import annotations

import json

import pytest

from tests._browser import shared_browser_scope


@pytest.fixture(scope="module")
def browser():
    with shared_browser_scope() as b:
        yield b


CONFIG = {"smart_termination": True, "summary_by_reference": True, "end_turn_at_check": True}


def _card() -> str:
    card = {
        "freeform": "Done. " + "The whole reply, written as a chat message, in a few sentences. " * 8,
        "type": "done", "stands": "applied", "you_asked": "Show new summaries from their title",
        "path": ["Summaries"], "title": "Summary landing",
        "headline": "A new summary now opens on its title as it arrives.",
        "context": "Where a summary is shown when it arrives.",
        "answer": "It opens on its title, with Auto scroll on or off.",
        "explained": " ".join(["This explains the summary in more words for someone who is lost."] * 6),
        "full_answer": " ".join(["Everything behind it, in full."] * 20),
        "what_was_done": "Changed where a summary opens.", "checked": "Ran the landing tests.",
        "status": {"done": [f"Part {i} is in and checked" for i in range(1, 5)], "remaining": [], "broken": []},
        "verified": [{"check": f"Check {i}", "result": "passed", "ok": True} for i in range(1, 5)],
        "links": [{"label": "The change", "kind": "file", "url": "/static/style.css"}],
        "validate": {"how": "Open a session and look", "url": "/static/style.css"},
        "zoom": {"big": "Smart termination", "task": "Open summaries on their title", "now": "Opens on its title"},
        "needs": {"kind": "none", "why": "It is finished.", "next": "New summaries open this way."},
    }
    return "```handoff\n" + json.dumps(card) + "\n```"


# How far the thread is from its very end, in px (0 = at the bottom).
TO_END = """() => { const l = document.getElementById('live-log');
  return Math.round(l.scrollHeight - l.clientHeight - l.scrollTop); }"""

# Where the summary's title block is, in px below the thread's upper edge.
CARD_OFF = """() => { const l = document.getElementById('live-log');
  const c = [...l.querySelectorAll('.msg')].pop();
  return Math.round(c.getBoundingClientRect().top - l.getBoundingClientRect().top); }"""

# Aligned: the 8px pad plus the pinned request bar's room (--vn-stick-top).
ON_TOP = """() => { const l = document.getElementById('live-log');
  const c = [...l.querySelectorAll('.msg')].pop();
  const off = c.getBoundingClientRect().top - l.getBoundingClientRect().top;
  const stick = parseFloat(getComputedStyle(l).getPropertyValue('--vn-stick-top')) || 0;
  return off >= -1 && off <= 8 + stick + 2; }"""


def _turn(browser, live_scroll: bool):
    from tests._fake_app import CWD, FakeApp, fake_sessions, init_script
    s = fake_sessions(1)
    sid = s[0]["id"]
    extra = "" if live_scroll else "localStorage.setItem('liveScroll', 'off');"
    app = FakeApp(browser, s, init=init_script("sessions", "grid", extra=extra),
                  viewport={"width": 390, "height": 760}, clock=True,
                  context={"is_mobile": True, "has_touch": True},
                  extra_routes={"/api/session/": lambda r: (200, {"id": sid, "display_title": "T", "messages": []}),
                                "/api/kanban/config": lambda r: (200, CONFIG),
                                "/api/session-steps/": lambda r: (200, {"steps": {}})})
    app.push("session_state", {"session_id": sid, "state": "idle", "cwd": CWD})
    app.eval(f"() => openInGUI('{sid}')")
    app.page.wait_for_function(f"typeof liveSessionId !== 'undefined' && liveSessionId === '{sid}'", timeout=10000)
    app.advance(400)
    earlier = [{"kind": "user", "text": "first request about the thread"}] + [
        {"kind": "asst", "text": "\n\n".join(["Earlier reply, step %d of the work." % i] * 6)} for i in range(6)]
    app.push("session_log", {"session_id": sid, "total": len(earlier), "offset": 0, "has_more": False,
                             "entries": earlier})
    app.page.wait_for_function("document.querySelectorAll('#live-log .msg').length >= 7", timeout=5000)
    app.advance(300)
    # The next request arrives and the turn runs.
    app.push("session_entry", {"session_id": sid, "index": len(earlier),
                               "entry": {"kind": "user", "text": "second request about the thread"}})
    app.push("session_state", {"session_id": sid, "state": "working", "cwd": CWD})
    app.advance(200)
    i = len(earlier) + 1
    steps = []
    for n in range(5):
        steps += [{"kind": "tool_use", "id": f"s{n}", "name": "Bash", "desc": f"run step {n}"},
                  {"kind": "tool_result", "tool_use_id": f"s{n}", "text": "ok " * 40}]
    steps += [{"kind": "asst", "text": "Checking the summary now."},
              {"kind": "tool_use", "id": "chk", "name": "Bash", "desc": "python handoff_check.py <<'CARD'"},
              {"kind": "tool_result", "tool_use_id": "chk", "text": "Words: 96 of 120\nOK: this summary passed"}]
    for e in steps:
        app.push("session_entry", {"session_id": sid, "index": i, "entry": e})
        i += 1
        app.advance(120)
    return app, sid, CWD, i


def _end_turn(app, sid, cwd, i):
    # The summary arrives right after the check's result; the turn ends.
    app.push("session_entry", {"session_id": sid, "index": i, "entry": {"kind": "asst", "text": _card()}})
    app.advance(30)
    app.push("session_state", {"session_id": sid, "state": "idle", "cwd": cwd})
    app.page.wait_for_function("!!document.querySelector('#live-log .lm')", timeout=5000)
    app.advance(3000)


@pytest.mark.slow
@pytest.mark.parametrize("live_scroll", [True, False], ids=["auto-scroll-on", "auto-scroll-off"])
def test_a_summary_closing_a_real_turn_opens_on_its_title(browser, live_scroll):
    app, sid, cwd, i = _turn(browser, live_scroll)
    try:
        assert app.eval("() => ThreadScroll.isLiveScroll()") is live_scroll
        _end_turn(app, sid, cwd, i)
        assert app.eval(ON_TOP), f"summary title is {app.eval(CARD_OFF)}px below the edge, {app.eval(TO_END)}px from the end"
        assert app.eval(TO_END) > 100, "went to the summary's end, not its title"
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
@pytest.mark.parametrize("live_scroll", [True, False], ids=["auto-scroll-on", "auto-scroll-off"])
def test_a_summary_redrawn_on_return_opens_on_its_title(browser, live_scroll):
    """A phone tab is often away while the turn ends: when it comes back the
    socket reconnects and the whole thread is drawn again from the server,
    steps folding into their lines as it settles.  The summary at its end
    still opens on its title."""
    app, sid, cwd, i = _turn(browser, live_scroll)
    try:
        entries = app.eval("""() => [...document.querySelectorAll('#live-log > *')].length""")
        assert entries
        log = [{"kind": "user", "text": "first request about the thread"}] + [
            {"kind": "asst", "text": "\n\n".join(["Earlier reply, step %d of the work." % n] * 6)} for n in range(6)]
        log.append({"kind": "user", "text": "second request about the thread"})
        for n in range(5):
            log += [{"kind": "tool_use", "id": f"s{n}", "name": "Bash", "desc": f"run step {n}"},
                    {"kind": "tool_result", "tool_use_id": f"s{n}", "text": "ok " * 40}]
        log += [{"kind": "asst", "text": "Checking the summary now."},
                {"kind": "tool_use", "id": "chk", "name": "Bash", "desc": "python handoff_check.py <<'CARD'"},
                {"kind": "tool_result", "tool_use_id": "chk", "text": "Words: 96 of 120\nOK: this summary passed"},
                {"kind": "asst", "text": _card()}]
        app.push("session_state", {"session_id": sid, "state": "idle", "cwd": cwd})
        app.push("session_log", {"session_id": sid, "total": len(log), "offset": 0, "has_more": False, "entries": log})
        app.page.wait_for_function("!!document.querySelector('#live-log .lm')", timeout=5000)
        app.advance(3000)
        assert app.eval(ON_TOP), f"summary title is {app.eval(CARD_OFF)}px below the edge, {app.eval(TO_END)}px from the end"
        assert app.eval(TO_END) > 100, "went to the summary's end, not its title"
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
@pytest.mark.parametrize("live_scroll", [True, False], ids=["auto-scroll-on", "auto-scroll-off"])
def test_a_summary_in_a_burst_on_return_opens_on_its_title(browser, live_scroll):
    """A phone tab in the background gets the end of the turn all at once when
    it comes back: the last steps, the check, the summary and the turn going
    idle, in one go, before the screen draws.  The summary still opens on its
    title, never on its last line."""
    app, sid, cwd, i = _turn(browser, live_scroll)
    try:
        app.eval("() => { const l = document.getElementById('live-log'); l.scrollTop = l.scrollHeight; }")
        app.advance(300)
        burst = []
        for n in range(5, 9):
            burst += [{"kind": "tool_use", "id": f"s{n}", "name": "Bash", "desc": f"run step {n}"},
                      {"kind": "tool_result", "tool_use_id": f"s{n}", "text": "ok " * 40}]
        burst += [{"kind": "asst", "text": "One more note before the summary."},
                  {"kind": "asst", "text": _card()}]
        items = [{"session_id": sid, "index": i + k, "entry": e} for k, e in enumerate(burst)]
        app.eval("""([items, idle]) => { for (const d of items) window.__push('session_entry', d);
                                        window.__push('session_state', idle); }""",
                 [items, {"session_id": sid, "state": "idle", "cwd": cwd}])
        app.page.wait_for_function("!!document.querySelector('#live-log .lm')", timeout=5000)
        app.advance(3000)
        assert app.eval(ON_TOP), f"summary title is {app.eval(CARD_OFF)}px below the edge, {app.eval(TO_END)}px from the end"
        assert app.eval(TO_END) > 100, "went to the summary's end, not its title"
        assert not app.errors, app.errors
    finally:
        app.close()


def _redraw_log(with_card: bool):
    log = [{"kind": "user", "text": "first request about the thread"}] + [
        {"kind": "asst", "text": "\n\n".join(["Earlier reply, step %d of the work." % n] * 6)} for n in range(6)]
    log.append({"kind": "user", "text": "second request about the thread"})
    for n in range(5):
        log += [{"kind": "tool_use", "id": f"s{n}", "name": "Bash", "desc": f"run step {n}"},
                {"kind": "tool_result", "tool_use_id": f"s{n}", "text": "ok " * 40}]
    log += [{"kind": "asst", "text": "Checking the summary now."},
            {"kind": "tool_use", "id": "chk", "name": "Bash", "desc": "python handoff_check.py <<'CARD'"},
            {"kind": "tool_result", "tool_use_id": "chk", "text": "Words: 96 of 120\nOK: this summary passed"}]
    if with_card:
        log.append({"kind": "asst", "text": _card()})
    return log


@pytest.mark.slow
def test_a_new_summary_redrawn_on_return_opens_on_its_title_after_he_scrolled_up(browser):
    """He scrolled up during the turn, then left the tab; the turn ended while
    it was away.  The redraw on return brings a summary this tab never showed:
    it opens on its title all the same."""
    app, sid, cwd, _i = _turn(browser, True)
    try:
        app.eval("() => { const l = document.getElementById('live-log'); l.dispatchEvent(new WheelEvent('wheel')); l.scrollTop = 0; }")
        app.advance(300)
        assert app.eval("() => ThreadScroll.state()") == "READING"
        log = _redraw_log(True)
        app.push("session_state", {"session_id": sid, "state": "idle", "cwd": cwd})
        app.push("session_log", {"session_id": sid, "total": len(log), "offset": 0, "has_more": False, "entries": log})
        app.page.wait_for_function("!!document.querySelector('#live-log .lm')", timeout=5000)
        app.advance(3000)
        assert app.eval(ON_TOP), f"summary title is {app.eval(CARD_OFF)}px below the edge, {app.eval(TO_END)}px from the end"
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
def test_a_redraw_of_a_summary_already_shown_leaves_his_place_alone(browser):
    """The same summary drawn again (a reconnect while he reads further up)
    is not news: the thread stays where he put it."""
    app, sid, cwd, i = _turn(browser, True)
    try:
        _end_turn(app, sid, cwd, i)
        assert app.eval(ON_TOP)
        app.eval("() => { const l = document.getElementById('live-log'); l.dispatchEvent(new WheelEvent('wheel')); l.scrollTop = 300; }")
        app.advance(300)
        assert app.eval("() => ThreadScroll.state()") == "READING"
        log = _redraw_log(True)
        app.push("session_log", {"session_id": sid, "total": len(log), "offset": 0, "has_more": False, "entries": log})
        app.advance(3000)
        assert not app.eval(ON_TOP), "a redraw of a summary already shown moved him"
        assert not app.errors, app.errors
    finally:
        app.close()
