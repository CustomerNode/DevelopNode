"""System -> Preferences has a "Alerts on this <device>" row for Web Push.

The row reads the device's state from ``window.VNPush.state()`` each time the
window opens and shows the matching line: off, on (with "Send a test"),
blocked, not on the Home Screen yet (iPhone, with the two steps) and a browser
that cannot take alerts.  The switch calls ``VNPush.enable()`` inside the tap
(the permission prompt needs the user's gesture) and ``VNPush.disable()`` to
turn off; "Send a test" calls ``VNPush.test()``.

The page is the REAL src/web/templates/index.html with every real script; only
the network and VNPush are faked (push.js's own logic is covered in
tests/test_push.py).
"""

from __future__ import annotations

import json

import pytest

from tests._browser import shared_browser_scope
from tests._fake_app import ServedPage
from tests.test_live_thinking_switch import (
    _CTYPES, FAKE_IO, INIT, MODELS, ORIGIN, PROJECT, ROW, STATIC, CWD, _index_html,
)

_IPHONE_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 "
              "(KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1")

_OPEN: list = []


@pytest.fixture(scope="module")
def browser():
    with shared_browser_scope() as b:
        yield b


@pytest.fixture(autouse=True)
def _close():
    yield
    while _OPEN:
        try:
            _OPEN.pop().close()
        except Exception:
            pass


# A fake VNPush: state() answers what the test set, every call is recorded.
_FAKE = """(cfg) => {
  window.__calls = [];
  window.__toasts = [];
  const orig = window.showToast;
  window.showToast = function (m, err) { window.__toasts.push(String(m)); };
  let st = cfg.state;
  window.VNPush = {
    supported: () => true,
    state: () => { window.__calls.push('state'); return Promise.resolve(st); },
    enable: () => {
      // Recorded synchronously: proves it runs inside the tap, before any await.
      window.__calls.push('enable:' + (window.event ? window.event.type : 'none'));
      st = cfg.enableTo; return Promise.resolve({ ok: cfg.enableTo === 'on', state: cfg.enableTo });
    },
    disable: () => { window.__calls.push('disable'); st = 'off'; return Promise.resolve({ ok: true, state: 'off' }); },
    test: () => { window.__calls.push('test'); return fetch('/api/push/test', { method: 'POST' }).then(() => ({ ok: true })); },
  };
  // The page's splash and server-health cover are not under test: keep them off.
  const css = document.createElement('style');
  css.textContent = '#vn-splash, #health-blocker { display: none !important; }';
  document.head.appendChild(css);
  openPreferences();
}"""


def _open(browser, state, enable_to="on", ua=None, width=390):
    index = _index_html()
    hits: list[str] = []

    def route(route, request):
        url = request.url
        if url.startswith("https://cdn.socket.io/"):
            return route.fulfill(body=FAKE_IO, content_type="application/javascript")
        if not url.startswith(ORIGIN):
            return route.abort()
        path = url[len(ORIGIN):].split("?")[0]
        if path.startswith("/api/push/"):
            hits.append(path)
        if path == "/":
            return route.fulfill(body=index, content_type="text/html")
        if path.startswith("/static/"):
            f = STATIC / path[len("/static/"):]
            if f.is_file():
                return route.fulfill(body=f.read_bytes(),
                                     content_type=_CTYPES.get(f.suffix, "application/octet-stream"))
            return route.fulfill(status=404, body="")
        if path.startswith("/api/projects"):
            return route.fulfill(content_type="application/json", body=json.dumps(
                [{"encoded": PROJECT, "display": CWD, "session_count": 1}]))
        if path.startswith("/api/sessions"):
            return route.fulfill(content_type="application/json", body=json.dumps([ROW]))
        if path == "/api/models":
            return route.fulfill(content_type="application/json", body=json.dumps(MODELS))
        if path.startswith("/api/push/test"):
            return route.fulfill(content_type="application/json", body='{"ok": true}')
        if path.startswith("/api/"):
            return route.fulfill(content_type="application/json", body="{}")
        return route.fulfill(status=404, body="")

    ctx = {"user_agent": ua} if ua else {}
    served = ServedPage(browser, route, viewport={"width": width, "height": 900}, context=ctx, init=INIT)
    _OPEN.append(served)
    page = served.page
    page.goto(ORIGIN + "/", wait_until="domcontentloaded")
    page.wait_for_function("typeof openPreferences === 'function' && !!window.VNPush", timeout=20000)
    page.evaluate(_FAKE, {"state": state, "enableTo": enable_to})
    page.wait_for_function(
        "(s) => { const r = document.querySelector('#pm-overlay .pa-row'); return r && r.dataset.paState === s; }",
        arg=state, timeout=5000)
    return page, hits


def _row(page):
    return page.evaluate("""() => {
      const r = document.querySelector('#pm-overlay .pa-row');
      const b = r.querySelector('.pref-toggle');
      return { label: r.querySelector('.pref-row-label').textContent,
               line: r.querySelector('.pa-state').textContent,
               on: b.classList.contains('on'), aria: b.getAttribute('aria-checked'),
               wait: b.classList.contains('pa-off-wait'),
               first: r === r.parentElement.firstElementChild,
               steps: r.querySelectorAll('.pa-steps li').length,
               test: !!r.querySelector('[data-pa="test"]') };
    }""")


@pytest.mark.slow
def test_off_row_is_first_and_turning_on_calls_enable_in_the_tap(browser):
    page, _ = _open(browser, "off", enable_to="on", ua=_IPHONE_UA)
    r = _row(page)
    assert r["first"] and r["label"] == "Alerts on this iPhone"
    assert r["line"] == "Get an alert when a session needs you, even with the app closed."
    assert not r["on"] and r["aria"] == "false" and not r["test"]
    page.click("#pm-overlay .pa-row .pref-toggle")
    page.wait_for_function("document.querySelector('#pm-overlay .pa-row').dataset.paState === 'on'")
    assert "enable:click" in page.evaluate("window.__calls")
    r = _row(page)
    assert r["on"] and r["aria"] == "true"
    assert r["line"] == "Alerts are on for this iPhone · Send a test"
    assert "Alerts on for this iPhone" in page.evaluate("window.__toasts")


@pytest.mark.slow
def test_on_row_sends_a_test_and_turns_off_with_disable(browser):
    page, hits = _open(browser, "on")
    r = _row(page)
    assert r["label"] == "Alerts on this computer" and r["on"] and r["test"]
    page.click("#pm-overlay .pa-row [data-pa='test']")
    page.wait_for_function("window.__toasts.some(t => t.startsWith('Test alert sent'))")
    assert "/api/push/test" in hits and "test" in page.evaluate("window.__calls")
    page.click("#pm-overlay .pa-row .pref-toggle")
    page.wait_for_function("document.querySelector('#pm-overlay .pa-row').dataset.paState === 'off'")
    assert "disable" in page.evaluate("window.__calls")
    assert not _row(page)["on"]


@pytest.mark.slow
def test_iphone_in_safari_shows_the_two_home_screen_steps(browser):
    page, _ = _open(browser, "needs-install", ua=_IPHONE_UA)
    r = _row(page)
    assert r["line"].startswith("Add DevelopNode to your Home Screen first. An iPhone only sends alerts")
    assert r["steps"] == 2 and r["wait"] and not r["on"]
    page.click("#pm-overlay .pa-row .pref-toggle")
    assert not any(c.startswith("enable") for c in page.evaluate("window.__calls"))
    assert "Add DevelopNode to the Home Screen first" in page.evaluate("window.__toasts")


@pytest.mark.slow
def test_blocked_says_where_to_allow_and_never_asks_again(browser):
    page, _ = _open(browser, "denied", ua=_IPHONE_UA)
    r = _row(page)
    assert r["line"] == "This iPhone said no. To allow them: Settings → Notifications → DevelopNode."
    page.click("#pm-overlay .pa-row .pref-toggle")
    assert not any(c.startswith("enable") for c in page.evaluate("window.__calls"))
    assert not _row(page)["on"]


@pytest.mark.slow
def test_unsupported_browser_says_so_and_the_switch_waits(browser):
    page, _ = _open(browser, "unsupported")
    r = _row(page)
    assert r["line"] == "This browser can’t send alerts while DevelopNode is closed."
    assert r["wait"] and not r["on"]
    page.click("#pm-overlay .pa-row .pref-toggle")
    assert not any(c.startswith("enable") for c in page.evaluate("window.__calls"))


@pytest.mark.slow
def test_a_refused_prompt_shows_blocked(browser):
    page, _ = _open(browser, "off", enable_to="denied", ua=_IPHONE_UA)
    page.click("#pm-overlay .pa-row .pref-toggle")
    page.wait_for_function("document.querySelector('#pm-overlay .pa-row').dataset.paState === 'denied'")
    assert not _row(page)["on"]
