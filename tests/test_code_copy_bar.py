"""Code blocks in a reply: a Copy code and a Download button on touch screens.

The copy icon in a code block's corner is small and faint, easy to miss with a
finger, and a tablet has no simple way to save a block as a file.  So a touch
screen gets a row under each block: a full-width Copy code button and a
Download button.  A screen with a mouse keeps the corner icon and shows no row.

Runs the real ``style.css``, ``markdown.js`` and ``smart-copy.js`` in headless
Chromium.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests._browser import shared_browser_scope

STATIC = Path(__file__).resolve().parents[1] / "src" / "web" / "static"
CODE = "cd demo\npython -m http.server 8000"        # as the corner icon copies it: no closing line break


@pytest.fixture(scope="module")
def browser():
    with shared_browser_scope() as b:
        yield b


# The home-screen app on an iPhone or iPad, with the share sheet recorded.
HOME_SCREEN = """Object.defineProperty(Navigator.prototype, 'standalone', { get: () => true, configurable: true });
window.__shares = [];
Navigator.prototype.canShare = function (d) { return !!(d && d.files && d.files.length); };
Navigator.prototype.share = function (d) { window.__shares.push(d.files[0]); return Promise.resolve(); };"""


def _page(lang="bash", before=""):
    style = (STATIC / "style.css").read_text(encoding="utf-8")
    markdown = (STATIC / "js" / "markdown.js").read_text(encoding="utf-8")
    smart = (STATIC / "js" / "smart-copy.js").read_text(encoding="utf-8")
    return f"""<!doctype html><html data-theme="dark"><head><meta charset="utf-8">
<style>{style}</style></head><body>
<div class="toast" id="toast"></div>
<div class="msg assistant"><div class="msg-body msg-content" id="asst"></div></div>
{before}
<script>{markdown}</script>
<script>{smart}</script>
<script>
  const reply = 'Run this:\\n\\n```{lang}\\ncd demo\\npython -m http.server 8000\\n```\\n\\nThen open the page.';
  const asst = document.getElementById('asst');
  asst.innerHTML = mdParse(reply);
  addSmartCopyButtons(asst, reply);
  addSmartCopyButtons(asst, reply);       // a redraw adds no second row
</script></body></html>"""


def _open(browser, touch, lang="bash", before=""):
    options = {"has_touch": True, "is_mobile": True} if touch else {}
    pg = browser.new_page(viewport={"width": 834, "height": 1194}, **options)
    pg.set_content(_page(lang, before))
    pg.wait_for_selector(".code-copy-row", state="attached")
    return pg


def test_a_touch_screen_gets_one_row_with_both_buttons(browser):
    pg = _open(browser, touch=True)
    try:
        row = pg.evaluate("""() => { const rows = document.querySelectorAll('.code-copy-row');
            const r = rows[0], copy = r.children[0], save = r.children[1];
            return { rows: rows.length, after: r.previousElementSibling.tagName,
                     shown: getComputedStyle(r).display, labels: [copy.textContent, save.textContent],
                     tall: copy.getBoundingClientRect().height,
                     wider: copy.getBoundingClientRect().width > save.getBoundingClientRect().width,
                     right: r.getBoundingClientRect().right, vw: document.documentElement.clientWidth }; }""")
        assert row["rows"] == 1 and row["after"] == "PRE"
        assert row["shown"] == "flex"
        assert row["labels"] == ["Copy code", "Download"]
        assert row["tall"] >= 44, "a finger-sized target"
        assert row["wider"], "Copy code takes the row's spare width"
        assert row["right"] <= row["vw"] + 1
    finally:
        pg.close()


def test_a_screen_with_a_mouse_shows_no_row(browser):
    pg = _open(browser, touch=False)
    try:
        assert pg.evaluate("() => getComputedStyle(document.querySelector('.code-copy-row')).display") == "none"
        assert pg.evaluate("() => !!document.querySelector('pre .smart-copy-btn')"), "the corner icon stays"
    finally:
        pg.close()


def test_copy_code_copies_the_block_exactly_inside_the_tap(browser):
    pg = _open(browser, touch=True)
    try:
        got = pg.evaluate("""() => { let got = null;
            window.vnCopyText = (t) => { got = t; return Promise.resolve(); };
            document.querySelector('.code-copy-bar').click();
            return got; }""")  # read synchronously: no await between tap and copy
        assert got == CODE
        pg.wait_for_function("() => document.querySelector('.code-copy-bar').textContent === 'Copied'")
    finally:
        pg.close()


@pytest.mark.parametrize("lang,name", [("bash", "code.sh"), ("python", "code.py"), ("", "code.txt"),
                                       ("madeuplang", "code.txt")])
def test_download_saves_the_block_as_a_text_file_named_by_its_language(browser, lang, name):
    pg = _open(browser, touch=True, lang=lang)
    try:
        saved = pg.evaluate("""async () => { let link = null;
            HTMLAnchorElement.prototype.click = function () { link = { name: this.download, href: this.href }; };
            document.querySelector('.code-download-bar').click();
            const blob = await (await fetch(link.href)).blob();
            return { name: link.name, type: blob.type, text: await blob.text(),
                     left: document.querySelectorAll('a[download]').length }; }""")
        assert saved["name"] == name
        assert saved["text"] == CODE
        assert saved["type"].startswith("text/plain"), "a page type would open in the browser instead of saving"
        assert saved["left"] == 0, "the helper link is removed"
    finally:
        pg.close()


def test_in_the_home_screen_app_download_hands_the_block_to_the_share_sheet(browser):
    # That app saves nothing from a link, and its app-wide rule holds a followed
    # link for a second tap; a fresh link per tap never matches the held one.
    # So the text goes to the share sheet, inside the tap.
    utils = (STATIC / "js" / "utils.js").read_text(encoding="utf-8")
    pg = _open(browser, touch=True, before=f"<script>{HOME_SCREEN}</script><script>{utils}</script>")
    try:
        got = pg.evaluate("""async () => { let link = null;
            HTMLAnchorElement.prototype.click = function () { link = this.download; };
            document.querySelector('.code-download-bar').click();
            const shared = window.__shares.length, f = window.__shares[0];
            return { link, shared, name: f && f.name, type: f && f.type, text: f && await f.text() }; }""")
        assert got["shared"] == 1, "the sheet opened before the click handler returned"
        assert got["name"] == "code.sh" and got["text"] == CODE and got["type"] == "text/plain"
        assert got["link"] is None, "no link is followed there"
    finally:
        pg.close()
