"""Continue and Branch in the page: each asks its own route for a new session
and opens it.

The real ``index.html`` in headless Chromium; only the network is faked.
"""

from __future__ import annotations

import pytest

from tests._browser import shared_browser_scope


@pytest.fixture(scope="module")
def browser():
    with shared_browser_scope() as b:
        yield b


def _open(browser, reply):
    from tests._fake_app import FakeApp, fake_sessions, init_script
    s = fake_sessions(2)
    hits = []

    def _route(mode):
        def handler(request):
            hits.append((mode, request))
            body = dict(reply)
            body.setdefault("new_id", s[1]["id"])
            return (200, body)
        return handler

    app = FakeApp(browser, s, init=init_script("sessions", "grid"),
                  extra_routes={"/api/continue/": _route("continue"), "/api/branch/": _route("branch"),
                                "/api/session/": lambda r: (200, {"id": s[1]["id"], "display_title": "T",
                                                                  "messages": []})})
    return app, s, hits


def _toast(app):
    return app.page.evaluate("() => (document.getElementById('toast') || {}).textContent || ''")


@pytest.mark.slow
@pytest.mark.parametrize("call, mode", [("continueSession", "continue"), ("branchSession", "branch")])
def test_each_asks_its_own_route_and_opens_the_new_session(browser, call, mode):
    app, s, hits = _open(browser, {"ok": True, "started": mode == "continue", "title": ""})
    app.eval(f"() => {call}('{s[0]['id']}')")
    app.page.wait_for_function(
        f"typeof liveSessionId !== 'undefined' && liveSessionId === '{s[1]['id']}'", timeout=10000)
    assert [m for m, _r in hits] == [mode]
    assert not app.errors


@pytest.mark.slow
def test_a_refusal_is_said_and_nothing_opens(browser):
    app, s, hits = _open(browser, {"ok": False, "error": "This session has nothing to carry yet."})
    app.eval(f"() => branchSession('{s[0]['id']}')")
    app.page.wait_for_function(
        "(document.getElementById('toast') || {textContent: ''}).textContent.indexOf('Branch failed') !== -1",
        timeout=10000)
    assert "nothing to carry" in _toast(app)
    assert app.page.evaluate(
        f"() => typeof liveSessionId === 'undefined' || liveSessionId !== '{s[1]['id']}'")
    assert not app.errors


def test_the_menu_action_reaches_branch():
    """The menu's ``branch`` action calls ``branchSession``; both carried
    actions go through one function, so they cannot drift apart."""
    from pathlib import Path
    js = Path(__file__).resolve().parents[1] / "src" / "web" / "static" / "js"
    sessions = (js / "sessions.js").read_text(encoding="utf-8")
    toolbar = (js / "toolbar.js").read_text(encoding="utf-8")
    assert "case 'branch':\n      branchSession(sessionId);" in sessions
    assert "case 'continue':\n      continueSession(sessionId);" in sessions
    assert "_startCarriedSession(id, 'continue')" in toolbar
    assert "_startCarriedSession(id, 'branch')" in toolbar
    assert "'/api/' + mode + '/' + id" in toolbar


@pytest.mark.slow
def test_branch_sits_in_more_right_under_continue(browser):
    """The real menu, opened on a real row: Branch is the row after Continue
    in the More list, and no row of that list went away."""
    app, s, hits = _open(browser, {"ok": True, "started": False})
    labels = app.page.evaluate(
        """(sid) => {
            sessionContextMenu({preventDefault(){}, stopPropagation(){}, clientX: 40, clientY: 40,
                                pageX: 40, pageY: 40}, sid);
            const lists = Array.from(document.querySelectorAll('.session-ctx-menu .vn-ctx-has-sub'));
            const more = lists.find(r => r.querySelector('.vn-ctx-lbl').textContent === 'More');
            return Array.from(more.querySelectorAll('.vn-ctx-flyout .vn-ctx-lbl')).map(l => l.textContent);
        }""", s[0]["id"])
    assert labels[:6] == ["Auto-name", "Continue", "Branch", "Move to Project…", "Save as Template",
                          "Open in Terminal"]
    assert not app.errors
