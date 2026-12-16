"""The in-app notice while an approval page waits (src/web/static/js/approval-toast.js).

The page is the real stylesheet, ``utils.js`` (the float stack), ``notify.js``
and ``approval-toast.js``; the ``approvals_open`` handler is cut from the real
``socket.js`` and run against a fake socket; ``fetch`` and the card viewer are
stubbed. The notice must follow the server's list: shown while listed, gone
when not listed or when no list arrives within the lease, and Review & approve
opens the script's own page (never answers it).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests._browser import shared_browser_scope

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "src" / "web" / "static"
OPEN = [{"id": "a1", "title": "Release v42 to production", "message": "", "source": "acme", "since": 0}]


def _handler() -> str:
    src = (STATIC / "js" / "socket.js").read_text(encoding="utf-8")
    m = re.search(r"function _onApprovalsOpen\(data\).*?\n\}\nsocket\.on\('approvals_open', _onApprovalsOpen\);", src, re.S)
    assert m, "the approvals_open handler is gone from socket.js"
    return m.group(0)


def _page_html() -> str:
    parts = {n: (STATIC / "js" / n).read_text(encoding="utf-8") for n in ("utils.js", "notify.js", "approval-toast.js")}
    style = (STATIC / "style.css").read_text(encoding="utf-8")
    return f"""<!doctype html><html data-theme="dark"><head><meta charset="utf-8"><style>{style}</style></head><body>
<div class="live-input-bar" id="live-input-bar" style="position:fixed;bottom:0;left:0;right:0;height:60px"></div>
<div class="toast" id="toast"></div>
<script>
  window.__viewed = []; window.__list = [];
  window.fetch = function (url) {{
    return Promise.resolve({{ ok: true, status: 200, json: function () {{
      return Promise.resolve({{ ok: true, open: window.__list, ttl_ms: 10000 }}); }} }});
  }};
  window.VNLastCard = {{ reviewSrc: function (u) {{ return u + '?framed'; }},
                        openViewer: function (t, src, img, href) {{ window.__viewed.push([t, src, href]); }} }};
  var handlers = {{}}; var socket = {{ on: function (ev, fn) {{ handlers[ev] = fn; }} }};
</script>
<script>{parts['utils.js']}</script><script>{parts['notify.js']}</script>
<script>{parts['approval-toast.js']}</script><script>{_handler()}</script>
</body></html>"""


@pytest.fixture(scope="module")
def browser():
    with shared_browser_scope() as b:
        yield b


@pytest.fixture
def page(browser):
    pg = browser.new_page(viewport={"width": 1100, "height": 800})
    pg.set_content(_page_html())
    yield pg
    pg.close()


def _push(page, items, ttl=10000):
    page.evaluate("([o, t]) => handlers['approvals_open']({open: o, ttl_ms: t})", [items, ttl])


def test_a_listed_approval_shows_a_notice_above_the_composer(page):
    _push(page, OPEN)
    page.wait_for_selector(".vn-approval-toast.show")
    t = page.locator(".vn-approval-toast")
    assert "Release v42 to production" in t.text_content()
    assert [b.strip() for b in t.locator(".vn-approval-toast-actions button").all_text_contents()] == ["Later", "Review & approve"]
    bottom = page.evaluate("() => document.querySelector('.vn-approval-toast').getBoundingClientRect().bottom")
    assert bottom <= page.evaluate("() => document.getElementById('live-input-bar').getBoundingClientRect().top")
    _push(page, OPEN)   # the heartbeat repeats the list: still one notice
    assert page.locator(".vn-approval-toast").count() == 1


def test_review_opens_the_scripts_own_page_and_the_answer_removes_the_notice(page):
    page.evaluate("(o) => { window.__list = o.map(x => Object.assign({url: 'http://127.0.0.1:47001/'}, x)); }", OPEN)
    _push(page, OPEN)
    page.wait_for_selector(".vn-approval-toast.show")
    page.click(".vn-approval-toast [data-act=review]")
    page.wait_for_function("() => window.__viewed.length === 1")
    assert page.evaluate("() => window.__viewed[0]") == [
        "Release v42 to production", "http://127.0.0.1:47001/?framed", "http://127.0.0.1:47001/"]
    _push(page, [])     # answered on the page: the next list no longer names it
    page.wait_for_function("() => !document.querySelector('.vn-approval-toast')")


def test_later_hides_it_in_this_tab_until_it_is_over(page):
    _push(page, OPEN)
    page.wait_for_selector(".vn-approval-toast.show")
    page.click(".vn-approval-toast [data-act=later]")
    page.wait_for_function("() => !document.querySelector('.vn-approval-toast')")
    _push(page, OPEN)
    assert page.locator(".vn-approval-toast").count() == 0


def test_no_list_within_the_lease_removes_the_notice(page):
    page.clock.install()
    _push(page, OPEN, ttl=10000)
    page.wait_for_selector(".vn-approval-toast")
    page.clock.run_for(10500)
    page.wait_for_function("() => !document.querySelector('.vn-approval-toast')")


def test_an_approval_answered_before_the_tap_opens_nothing(page):
    _push(page, OPEN)       # __list stays empty: the server no longer has it
    page.wait_for_selector(".vn-approval-toast.show")
    page.click(".vn-approval-toast [data-act=review]")
    page.wait_for_function("() => !document.querySelector('.vn-approval-toast')")
    assert page.evaluate("() => window.__viewed") == []


@pytest.mark.parametrize("how", ["[data-act=later]", ".vn-approval-toast-x"])
def test_a_dismissed_approval_stays_dismissed_after_a_reload(browser, how):
    """Later or the corner x hides that approval on this device for good: a
    reload (or a second tab) never brings the notice back. A new approval
    still shows."""
    ctx = browser.new_context(viewport={"width": 1100, "height": 800})
    html = _page_html()
    ctx.route("http://approval-toast.test/**", lambda r: r.fulfill(status=200, content_type="text/html", body=html))
    pg = ctx.new_page()
    try:
        pg.goto("http://approval-toast.test/")
        _push(pg, OPEN)
        pg.wait_for_selector(".vn-approval-toast.show")
        pg.click(".vn-approval-toast " + how)
        pg.wait_for_function("() => !document.querySelector('.vn-approval-toast')")
        pg.reload()
        _push(pg, OPEN)
        pg.wait_for_timeout(300)
        assert pg.locator(".vn-approval-toast").count() == 0, "the dismissed notice came back after a reload"
        other = ctx.new_page()
        other.goto("http://approval-toast.test/")
        _push(other, OPEN)
        other.wait_for_timeout(300)
        assert other.locator(".vn-approval-toast").count() == 0, "a second tab showed it again"
        _push(pg, OPEN + [{"id": "b2", "title": "Release v43", "message": "", "source": "acme", "since": 0}])
        pg.wait_for_selector(".vn-approval-toast.show")
        assert "Release v43" in pg.locator(".vn-approval-toast").text_content()
        assert pg.locator(".vn-approval-toast").count() == 1
    finally:
        ctx.close()
