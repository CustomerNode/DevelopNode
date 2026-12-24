"""Checked reads as one summary line with everything else behind Details.

In full (checks, links, the Done means proof) it ran a screen long on a
phone.  Now: the session's plain line, clamped to two lines, and ONE quiet
Details fold that holds the checks, the links it looked at and the bar.
The real last-card.js and last-card.css in headless Chromium.
"""
import pathlib

import pytest

from tests._browser import launch_chromium

sync_api = pytest.importorskip("playwright.sync_api")
ROOT = pathlib.Path(__file__).resolve().parents[1]

LONG = ("All 139 tests in the five related test sets pass; the changes are saved but not committed; "
        "the report page opens and the second report page opens too, and the third, and the fourth.")
CARD = {"type": "done", "title": "Dark mode switch", "path": ["Settings"],
        "headline": "The dark mode switch remembers your choice", "context": "x",
        "checked": LONG,
        "verified": [{"check": "Reload", "result": "Stayed dark", "ok": True}],
        "links": [{"label": "Test results", "kind": "link", "url": "/static/a.html"},
                  {"label": "Shot", "kind": "image", "url": "/static/a.png"}],
        "validate": {"how": "Reload the page", "url": "/static/b.html"},
        "needs": {"kind": "none"}}


def _render(pg, card):
    pg.evaluate("c => { document.getElementById('h').innerHTML = VNLastCard.render(c); }", card)


@pytest.fixture(scope="module")
def page():
    with sync_api.sync_playwright() as p:
        try:
            b = launch_chromium(p.chromium)
        except Exception as e:  # no browser installed
            pytest.skip(f"no Chromium: {e}")
        pg = b.new_page(viewport={"width": 390, "height": 900})
        pg.set_content("<html><head><style>" + (ROOT / "src/web/static/css/last-card.css").read_text(encoding="utf-8")
                       + "</style></head><body><div id=h></div></body></html>")
        pg.add_script_tag(content=(ROOT / "src/web/static/js/last-card.js").read_text(encoding="utf-8"))
        _render(pg, CARD)
        yield pg
        b.close()


def _lines(pg):
    return pg.evaluate("""() => { const e = document.querySelector('.lm-checked .lm-cksum');
      return Math.round(e.getBoundingClientRect().height / parseFloat(getComputedStyle(e).lineHeight)); }""")


def test_checked_starts_as_one_short_summary(page):
    assert page.is_visible(".lm-checked .lm-cksum")
    assert _lines(page) <= 2
    assert page.inner_text(".lm-checked .lm-ckfold").strip().endswith("Details")
    assert not page.is_visible(".lm-checked .lm-ckmore")
    assert page.locator(".lm-checked .lm-row").count() == 1          # the picture is not in Checked
    assert page.locator(".lm-checked .lm-ckfold").count() == 1       # one fold, not two


def test_details_opens_checks_and_links_and_closes(page):
    page.click(".lm-checked .lm-ckfold")
    assert page.is_visible(".lm-checked .lm-ckmore")
    assert "Stayed dark" in page.inner_text(".lm-checked .lm-ckmore")
    assert page.is_visible(".lm-checked .lm-ckrows .lm-row")
    assert "Test results" in page.inner_text(".lm-checked .lm-ckmore")
    assert page.get_attribute(".lm-checked .lm-ckfold", "aria-expanded") == "true"
    assert _lines(page) > 2                                          # the full line shows when open
    page.click(".lm-checked .lm-ckfold")
    assert not page.is_visible(".lm-checked .lm-ckmore")
    assert _lines(page) <= 2


def test_try_it_keeps_its_full_row(page):
    assert page.locator(".lm-ckfold").count() == 1
    assert "Reload the page" in page.inner_text(".lm")


def test_no_plain_line_sums_up_the_checks(page):
    card = dict(CARD, checked="", verified=[{"check": "a", "result": "x", "ok": True},
                                           {"check": "b", "result": "y", "ok": False}])
    _render(page, card)
    try:
        assert page.inner_text(".lm-checked .lm-cksum").strip() == "2 checks, 1 failed"
    finally:
        _render(page, CARD)
