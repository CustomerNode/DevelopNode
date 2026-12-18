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


def test_a_page_already_open_shows_a_window_opened_later_and_relays_a_tap(browser, html):
    state = {"open": False, "sent": [], "status_calls": 0}

    def serve(route):
        url, req = route.request.url, route.request
        if url.endswith("/chatgpt"):
            route.fulfill(status=200, content_type="text/html", body=html)
        elif url.endswith("/api/chatgpt/status"):
            state["status_calls"] += 1
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"ok": True, "logged_in": False, "busy": state["open"], "error": None}))
        elif url.endswith("/api/chatgpt/login/view"):
            if state["open"]:
                # a 1x1 picture; the page scales taps by the size the header names
                gif = bytes.fromhex("47494638396101000100800000000000ffffff21f90401000000002c00000000010001000002024401003b")
                route.fulfill(status=200, content_type="image/gif", body=gif, headers={"X-View-Size": "430x820"})
            else:
                route.fulfill(status=410, content_type="application/json", body="{}")
        elif url.endswith("/api/chatgpt/login/input"):
            state["sent"].append(json.loads(req.post_data))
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
        box = page.locator("#cgb-remote-img").bounding_box()
        page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 4)
        page.wait_for_function("true")
        page.wait_for_timeout(200)
        tap = state["sent"][-1]
        assert tap["type"] == "click" and abs(tap["x"] - 215) < 3 and abs(tap["y"] - 205) < 3
        page.fill("#cgb-remote-text", "made-up words")
        page.click("#cgb-remote-type")
        page.wait_for_timeout(200)
        assert state["sent"][-1] == {"type": "text", "text": "made-up words"}
        assert page.input_value("#cgb-remote-text") == "", "nothing typed stays on the page"
        state["open"] = False                    # logged in: the window closed itself
        page.wait_for_function("document.getElementById('cgb-remote').hidden", timeout=8000)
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
