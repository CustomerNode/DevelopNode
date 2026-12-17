"""The Decide popup opens on the screen size the card's screens name.

A decision whose every screen is a phone screen is a phone design: framed at
desktop width it shows the desktop page, not the thing being judged. The popup
opens on Phone when every screen names "phone" (and on Both when every one
names "both"); a card that mixes sizes, or names none, opens on Web. The
switch stays a tap away.

Runs the real last-card.js in headless Chromium over a local HTTP server
(skips without Playwright).
"""
import http.server
import json
import shutil
import threading
from functools import partial
from pathlib import Path

import pytest

from tests._browser import shared_browser_scope

ROOT = Path(__file__).resolve().parents[1]
LAST_CARD = ROOT / "src" / "web" / "static" / "js" / "last-card.js"
CSS = ROOT / "src" / "web" / "static" / "css" / "last-card.css"

PAGE = """<!doctype html><html><head><meta charset="utf-8"></head><body>
<section data-option="A" id="a">sample a</section><section data-option="B" id="b">sample b</section></body></html>"""


def _card(devices):
    replies = [{"key": k, "label": f"Sample look {k}", "reply": f"go {k}",
                "screens": [{"label": k, "url": f"/static/scratch/opts.html#{k.lower()}", "device": d}]}
               for k, d in zip("AB", devices)]
    replies[1]["recommended"] = True
    return {"type": "needs_you", "title": "Sample rows", "headline": "Two sample looks for the rows",
            "needs": {"kind": "decision", "ask": "Which sample look?", "why": "x", "replies": replies}}


@pytest.fixture(scope="module")
def browser():
    with shared_browser_scope() as b:
        yield b


@pytest.fixture
def serve(tmp_path):
    (tmp_path / "static" / "scratch").mkdir(parents=True)
    (tmp_path / "static" / "scratch" / "opts.html").write_text(PAGE, encoding="utf-8")
    shutil.copy(LAST_CARD, tmp_path / "last-card.js")
    shutil.copy(CSS, tmp_path / "last-card.css")
    handler = partial(http.server.SimpleHTTPRequestHandler, directory=str(tmp_path))
    handler.log_message = lambda *a, **k: None
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def page_for(devices):
        name = "card_" + "_".join(devices) + ".html"
        c = _card(devices)
        (tmp_path / name).write_text(f"""<!doctype html><html><head><meta charset="utf-8">
<link rel="stylesheet" href="/last-card.css"></head>
<body><div id="live-log"><div class="msg asst"><div class="msg-body"><div class="vn-card-ph" data-card='{json.dumps(c).replace("'", "&#39;")}'></div></div></div></div>
<script>var liveSessionId='s1', sessionKinds={{s1:'idle'}}; window._liveSubmitDirect=()=>{{}};</script>
<script src="/last-card.js"></script>
<script>VNLastCard.renderIn(document.getElementById('live-log'));</script></body></html>""", encoding="utf-8")
        return f"http://127.0.0.1:{srv.server_address[1]}/{name}"
    try:
        yield page_for
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.parametrize("devices, want", [
    (("phone", "phone"), "phone"),
    (("both", "both"), "both"),
    (("web", "web"), "web"),
    (("phone", "web"), "web"),
])
def test_popup_opens_on_the_size_the_screens_name(browser, serve, devices, want):
    page = browser.new_page(viewport={"width": 1200, "height": 800})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        page.goto(serve(devices), wait_until="load")
        page.wait_for_function("document.querySelectorAll('.lm.skim').length === 1")
        page.locator(".lm-decide").click()
        page.wait_for_selector(".lm-dz [data-dev].on")
        on = page.eval_on_selector(".lm-dz [data-dev].on", "b => b.dataset.dev")
        assert on == want, f"screens named {devices}: the popup opened on {on}, not {want}"
        assert not errors, errors
    finally:
        page.close()
