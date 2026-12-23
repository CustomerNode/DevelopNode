"""The ChatGPT page shows a login window that was opened after the page.

A session opens the login window for a person who is away from the computer.
Their page is often open already, so the page must notice the window by
itself, show its picture, and pass taps on with the window's own coordinates.
Runs the real template in headless Chromium with the network faked (skips
without Playwright).
"""
import json

import pytest

from tests._browser import shared_browser_scope

ORIGIN = "http://vn.test"


@pytest.fixture(scope="module")
def browser():
    with shared_browser_scope() as b:
        yield b


@pytest.fixture
def html():
    from web import create_app
    return create_app(testing=True).test_client().get("/chatgpt").get_data(as_text=True)


GIF = bytes.fromhex("47494638396101000100800000000000ffffff21f90401000000002c00000000010001000002024401003b")


def _strip(body):
    return {k: v for k, v in body.items() if k not in ("session", "view")}


def test_a_page_already_open_shows_a_window_opened_later_and_relays_a_tap(browser, html):
    state = {"open": False, "sent": [], "status_calls": 0, "refuse": False}

    def serve(route):
        url, req = route.request.url, route.request
        if url.endswith("/chatgpt"):
            route.fulfill(status=200, content_type="text/html", body=html)
        elif url.endswith("/api/chatgpt/status"):
            state["status_calls"] += 1
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"ok": True, "logged_in": False, "busy": state["open"],
                                           "state": "login_open" if state["open"] else "signed_out", "error": None}))
        elif url.endswith("/api/chatgpt/login/view"):
            if state["open"]:
                # a 1x1 picture; the page scales taps by the size the header names
                route.fulfill(status=200, content_type="image/gif", body=GIF,
                              headers={"X-View-Size": "430x820", "X-View-Session": "win-1", "X-View-Id": "4"})
            else:
                route.fulfill(status=410, content_type="application/json", body="{}")
        elif url.endswith("/api/chatgpt/login/input"):
            state["sent"].append(json.loads(req.post_data))
            if state["refuse"]:
                route.fulfill(status=400, content_type="application/json",
                              body='{"ok": false, "error": "The sign-in page changed since your picture."}')
            else:
                route.fulfill(status=200, content_type="application/json", body='{"ok": true}')
        else:
            route.fulfill(status=404, body="")

    page = browser.new_page()
    try:
        page.route(ORIGIN + "/**", serve)
        page.goto(ORIGIN + "/chatgpt", wait_until="load")
        page.wait_for_function("document.getElementById('cgb-status-text').textContent.includes('Not logged in')")
        assert page.evaluate("document.getElementById('cgb-remote').hidden") is True
        calls = state["status_calls"]
        state["open"] = True                     # the window opens somewhere else
        page.wait_for_function("!document.getElementById('cgb-remote').hidden && "
                               "document.getElementById('cgb-remote-img').naturalWidth > 0", timeout=8000)
        # noticing it never asks the login status, which starts a browser on the server
        assert state["status_calls"] == calls
        # what is typed is hidden unless the person shows it
        assert page.evaluate("document.getElementById('cgb-remote-text').type") == "password"
        box = page.locator("#cgb-remote-img").bounding_box()
        page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 4)
        page.wait_for_timeout(200)
        tap = state["sent"][-1]
        assert tap["type"] == "click" and abs(tap["x"] - 215) < 3 and abs(tap["y"] - 205) < 3
        # every action names the window and the picture it was made on
        assert tap["session"] == "win-1" and tap["view"] == 4
        # a phone opens no keyboard for a box in a picture: the tap puts the
        # cursor in the typing box instead
        assert page.evaluate("document.activeElement.id") == "cgb-remote-text"
        page.keyboard.type("someone@example.test")
        page.keyboard.press("Enter")             # Return sends the text, then Enter
        page.wait_for_timeout(300)
        assert [_strip(b) for b in state["sent"][-2:]] == [{"type": "text", "text": "someone@example.test"},
                                                           {"type": "key", "key": "Enter"}]
        page.fill("#cgb-remote-text", "made-up words")
        page.click("#cgb-remote-type")
        page.wait_for_timeout(200)
        assert _strip(state["sent"][-1]) == {"type": "text", "text": "made-up words"}
        assert page.input_value("#cgb-remote-text") == "", "nothing typed stays on the page"
        # the arrows scroll the page in the window
        page.click("[data-scroll='400']")
        page.wait_for_timeout(200)
        assert _strip(state["sent"][-1]) == {"type": "scroll", "dy": 400}
        # a refusal keeps the text to send again, and no Enter follows it
        state["refuse"] = True
        n = len(state["sent"])
        page.fill("#cgb-remote-text", "made-up pass")
        page.focus("#cgb-remote-text")
        page.keyboard.press("Enter")
        page.wait_for_timeout(300)
        assert [_strip(b) for b in state["sent"][n:]] == [{"type": "text", "text": "made-up pass"}]
        assert page.input_value("#cgb-remote-text") == "made-up pass"
        assert "changed since your picture" in page.text_content("#cgb-status-text")
        state["open"] = False                    # logged in: the window closed itself
        page.wait_for_function("document.getElementById('cgb-remote').hidden", timeout=8000)
        # nothing of the sign-in stays on the page once it closed
        assert page.input_value("#cgb-remote-text") == ""
        assert page.evaluate("document.getElementById('cgb-remote-img').getAttribute('src')") is None
    finally:
        page.close()


def test_actions_go_one_at_a_time_in_order(browser, html):
    """A tap is sent only after the one before it was done, however slowly
    the computer answers."""
    import threading
    state = {"open": True, "sent": [], "in_flight": 0, "most": 0}
    gate = threading.Lock()

    def serve(route):
        url, req = route.request.url, route.request
        if url.endswith("/chatgpt"):
            route.fulfill(status=200, content_type="text/html", body=html)
        elif url.endswith("/api/chatgpt/status"):
            route.fulfill(status=200, content_type="application/json",
                          body='{"ok": true, "logged_in": false, "busy": true, "state": "login_open", "error": null}')
        elif url.endswith("/api/chatgpt/login/view"):
            route.fulfill(status=200, content_type="image/gif", body=GIF,
                          headers={"X-View-Size": "430x820", "X-View-Session": "win-1", "X-View-Id": "1"})
        elif url.endswith("/api/chatgpt/login/input"):
            with gate:
                state["in_flight"] += 1
                state["most"] = max(state["most"], state["in_flight"])
            state["sent"].append(json.loads(req.post_data)["type"])
            with gate:
                state["in_flight"] -= 1
            route.fulfill(status=200, content_type="application/json", body='{"ok": true}')
        else:
            route.fulfill(status=404, body="")

    page = browser.new_page()
    try:
        page.route(ORIGIN + "/**", serve)
        page.goto(ORIGIN + "/chatgpt", wait_until="load")
        page.wait_for_function("document.getElementById('cgb-remote-img').naturalWidth > 0", timeout=8000)
        # four actions fired at once, as fast taps do, against a computer
        # that answers each one slowly and the first one slowest
        got = page.evaluate("""async () => {
          const real = window.fetch, log = [];
          let open = 0, most = 0, delay = [300, 50, 120, 10];
          window.fetch = async (url, opts) => {
            if (!String(url).endsWith('/login/input')) return real(url, opts);
            open++; most = Math.max(most, open);
            const kind = JSON.parse(opts.body).type;
            await new Promise(r => setTimeout(r, delay.shift() || 0));
            log.push(kind); open--;
            return new Response('{"ok": true}', {status: 200, headers: {'Content-Type': 'application/json'}});
          };
          const done = await Promise.all([remoteAct({type:'click',x:1,y:1}), remoteAct({type:'text',text:'a'}),
                                          remoteAct({type:'scroll',dy:50}), remoteAct({type:'key',key:'Enter'})]);
          window.fetch = real;
          return {log, most, done};
        }""")
        assert got == {"log": ["click", "text", "scroll", "key"], "most": 1, "done": [True] * 4}
    finally:
        page.close()


def test_a_link_that_asks_for_a_login_opens_the_window_once_with_nothing_to_press(browser, html):
    opened = []

    def serve(route):
        url = route.request.url.split("?")[0]
        if url.endswith("/chatgpt"):
            route.fulfill(status=200, content_type="text/html", body=html)
        elif url.endswith("/api/chatgpt/status"):
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"ok": True, "logged_in": False, "busy": False, "error": None}))
        elif url.endswith("/api/chatgpt/login"):
            opened.append(route.request.method)
            route.fulfill(status=200, content_type="application/json", body='{"ok": true, "message": "opening"}')
        elif url.endswith("/api/chatgpt/login/view"):
            route.fulfill(status=204 if opened else 410, body="")
        else:
            route.fulfill(status=404, body="")

    page = browser.new_page()
    try:
        page.route(ORIGIN + "/**", serve)
        page.goto(ORIGIN + "/chatgpt?signin=1&theme=dark", wait_until="load")
        page.wait_for_function("!document.getElementById('cgb-remote').hidden", timeout=8000)
        page.evaluate("refreshStatus()")          # a later status check never opens a second one
        page.wait_for_timeout(300)
        assert opened == ["POST"]
        page.goto(ORIGIN + "/chatgpt", wait_until="load")   # the plain address opens nothing
        page.wait_for_function("document.getElementById('cgb-status-text').textContent.includes('Not logged in')")
        page.wait_for_timeout(300)
        assert opened == ["POST"]
    finally:
        page.close()


def _stub_page(browser, html, status_body=None):
    status_body = status_body or {"ok": True, "logged_in": False, "busy": True, "state": "login_open", "error": None}

    def serve(route):
        url = route.request.url.split("?")[0]
        if url.endswith("/chatgpt"):
            route.fulfill(status=200, content_type="text/html", body=html)
        elif url.endswith("/api/chatgpt/status"):
            route.fulfill(status=200, content_type="application/json", body=json.dumps(status_body))
        elif url.endswith("/api/chatgpt/login/view"):
            route.fulfill(status=410, content_type="application/json", body="{}")
        else:
            route.fulfill(status=404, body="")
    page = browser.new_page()
    page.route(ORIGIN + "/**", serve)
    page.goto(ORIGIN + "/chatgpt", wait_until="load")
    return page


# A fetch the test controls: each answer waits for the test, and the body
# and the picture ids in force when it was SENT are recorded.
_SLOW_FETCH = """() => {
  window.__sent = []; window.__answers = [];
  const real = window.fetch;
  window.fetch = (url, opts) => {
    if (!String(url).endsWith('/login/input')) return real(url, opts);
    window.__sent.push(JSON.parse(opts.body));
    return new Promise(res => window.__answers.push(ok =>
      res(new Response(JSON.stringify(ok ? {ok: true} : {ok: false, error: 'The sign-in page changed since your picture.'}),
                       {status: ok ? 200 : 400, headers: {'Content-Type': 'application/json'}}))));
  };
}"""


def test_an_action_keeps_the_picture_it_was_made_on_and_nothing_runs_after_a_failure(browser, html):
    page = _stub_page(browser, html)
    try:
        page.evaluate(_SLOW_FETCH)
        page.evaluate("viewSession = 'win-1'; viewId = 4;")
        page.evaluate("window.__r = [remoteAct({type:'click',x:1,y:1}), remoteAct({type:'text',text:'a'})]; 0")
        page.wait_for_function("window.__answers.length === 1")
        # a newer picture arrives while the tap is still on its way
        page.evaluate("viewId = 5; window.__r.push(remoteAct({type:'key',key:'Enter'})); 0")
        page.evaluate("window.__answers.shift()(false)")      # the tap is refused
        page.wait_for_timeout(200)
        got = page.evaluate("Promise.all(window.__r)")
        sent = page.evaluate("window.__sent")
        assert got == [False, False, False]
        assert len(sent) == 1 and sent[0]["view"] == 4, "the text and Enter queued behind it were dropped"
        # a fresh action after the failure goes, naming the picture of its own moment
        page.evaluate("window.__r2 = remoteAct({type:'click',x:2,y:2}); 0")
        page.wait_for_function("window.__answers.length === 1")
        page.evaluate("window.__answers.shift()(true)")
        assert page.evaluate("window.__r2") is True   # awaited: it has answered
        assert page.evaluate("window.__sent")[-1]["view"] == 5
        # typing made on picture 5 while that tap was still on its way keeps
        # picture 5, even though picture 6 is on screen when it is sent
        page.evaluate("window.__r3 = remoteAct({type:'click',x:3,y:3}); window.__r4 = remoteAct({type:'text',text:'b'}); 0")
        page.wait_for_function("window.__answers.length === 1")
        page.evaluate("viewId = 6; window.__answers.shift()(true)")
        page.wait_for_function("window.__answers.length === 1")
        assert page.evaluate("window.__sent")[-1] == {"type": "text", "text": "b", "session": "win-1", "view": 5}
        page.evaluate("window.__answers.shift()(true)")
    finally:
        page.close()


def test_typing_is_sent_once_however_often_type_and_return_are_pressed(browser, html):
    page = _stub_page(browser, html)
    try:
        page.evaluate(_SLOW_FETCH)
        page.evaluate("viewSession = 'win-1'; viewId = 1; document.getElementById('cgb-remote').hidden = false;")
        page.fill("#cgb-remote-text", "made-up words")
        page.click("#cgb-remote-type")
        page.focus("#cgb-remote-text")
        page.keyboard.press("Enter")
        page.click("#cgb-remote-type")
        for _ in range(6):                       # answer everything that was sent
            page.wait_for_timeout(150)
            page.evaluate("while (window.__answers.length) window.__answers.shift()(true)")
        assert [b["type"] for b in page.evaluate("window.__sent")] == ["text"]
        assert page.input_value("#cgb-remote-text") == ""
    finally:
        page.close()


def test_a_status_check_that_failed_is_not_shown_as_signed_out(browser, html):
    page = _stub_page(browser, html, {"ok": False, "logged_in": False, "busy": False, "state": "error",
                                      "error": "Chrome is not installed"})
    try:
        page.wait_for_function("document.getElementById('cgb-status-text').textContent.includes('Could not check')")
        assert "Chrome is not installed" in page.text_content("#cgb-status-text")
    finally:
        page.close()


def test_return_after_typing_names_the_picture_the_typing_was_made_on(browser, html):
    page = _stub_page(browser, html)
    try:
        page.evaluate(_SLOW_FETCH)
        page.evaluate("viewSession = 'win-1'; viewId = 7; document.getElementById('cgb-remote').hidden = false;")
        page.fill("#cgb-remote-text", "made-up words")
        page.evaluate("window.__t = sendTyped(true); 0")
        page.wait_for_function("window.__answers.length === 1")
        # a newer picture arrives while the typing is on its way
        page.evaluate("viewId = 8; window.__answers.shift()(true)")
        page.wait_for_function("window.__answers.length === 1")
        sent = page.evaluate("window.__sent")
        assert [(b["type"], b["view"]) for b in sent] == [("text", 7), ("key", 7)]
        page.evaluate("window.__answers.shift()(true)")
    finally:
        page.close()


def test_a_new_pictures_number_is_taken_only_once_it_is_on_screen(browser, html):
    state = {"open": False}

    def serve(route):
        url = route.request.url.split("?")[0]
        if url.endswith("/chatgpt"):
            route.fulfill(status=200, content_type="text/html", body=html)
        elif url.endswith("/api/chatgpt/status"):
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"ok": True, "logged_in": False, "busy": True,
                                           "state": "login_open", "error": None}))
        elif url.endswith("/api/chatgpt/login/view") and state["open"]:
            route.fulfill(status=200, content_type="image/gif", body=GIF,
                          headers={"X-View-Size": "430x820", "X-View-Session": "win-1", "X-View-Id": "9"})
        elif url.endswith("/api/chatgpt/login/view"):
            route.fulfill(status=410, content_type="application/json", body="{}")
        else:
            route.fulfill(status=404, body="")
    page = browser.new_page()
    try:
        page.route(ORIGIN + "/**", serve)
        page.goto(ORIGIN + "/chatgpt", wait_until="load")
        # drawing a picture waits for the test
        page.evaluate("""() => { window.__drawn = [];
          HTMLImageElement.prototype.decode = function () { return new Promise(r => window.__drawn.push(r)); };
          viewSession = 'win-1'; viewId = 3; }""")
        state["open"] = True
        page.evaluate("watchLogin(); 0")
        page.wait_for_function("window.__drawn.length >= 1")
        page.wait_for_timeout(150)
        assert page.evaluate("viewId") == 3, "the old picture is still on screen, so taps name it"
        page.evaluate("while (window.__drawn.length) window.__drawn.shift()()")
        page.wait_for_function("window.__drawn.length >= 1")      # the shown picture's own draw
        assert page.evaluate("viewId") == 3
        page.evaluate("while (window.__drawn.length) window.__drawn.shift()()")
        page.wait_for_function("viewId === 9")
        page.evaluate("watching = false")
    finally:
        page.close()
