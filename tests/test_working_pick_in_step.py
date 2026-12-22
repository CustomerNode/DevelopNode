"""Every working pickaxe swings on one clock (src/web/static/js/hairline-sync.js).

The sidebar's pick (hl-swing) and the working line over the text box (vn-swing, with its chips and light) are drawn
at different moments, so without a shared origin they strike at different times. The page is the real style.css,
hairline.css and hairline-sync.js; the two picks are drawn 0.7 s apart and must sit at the same point of the cycle.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests._browser import shared_browser_scope

STATIC = Path(__file__).resolve().parents[1] / "src" / "web" / "static"


def _page_html() -> str:
    css = (STATIC / "style.css").read_text(encoding="utf-8") + (STATIC / "css" / "hairline.css").read_text(encoding="utf-8")
    sync = (STATIC / "js" / "hairline-sync.js").read_text(encoding="utf-8")
    return f"""<!doctype html><html data-theme="dark" data-finish="hairline"><head><meta charset="utf-8">
<style>{css}</style></head><body>
<div class="sidebar"><div class="session-item"><img class="state-icon" src="/static/svg/pickaxe.svg" width="12" height="12"></div></div>
<div id="bar"></div>
<script>{sync}</script>
</body></html>"""


@pytest.fixture(scope="module")
def browser():
    with shared_browser_scope() as b:
        yield b


def _phases(page):
    """Every running animation's point in the 1.6 s cycle, read in one task so they share one timeline time.

    Pausing first would not freeze them together: pause() is pending until each animation's next ready time, and a
    compositor-driven animation can settle a frame after a main-thread one, so their held times differ by a frame
    even when they run in step."""
    return page.evaluate("""() => Object.fromEntries(document.getAnimations()
      .map(a => [a.animationName, a.currentTime % 1600]))""")


def test_the_working_line_pick_strikes_with_the_sidebar_pick(browser):
    page = browser.new_page()
    try:
        page.set_content(_page_html())
        page.wait_for_timeout(700)   # the working line appears later than the sidebar row
        page.evaluate("""() => {
          document.getElementById('bar').innerHTML =
            '<div class="vn-card"><span class="vn-st-mask vn-st-pick"></span>'
            + '<div class="vn-st-shimmer"></div><div class="vn-st-sparks"><i></i></div></div>';
        }""")
        page.wait_for_timeout(100)
        phase = _phases(page)
        side, bar = phase.get("hl-swing"), phase.get("vn-swing")
        assert side is not None and bar is not None
        assert abs(side - bar) < 1, (side, bar)
        for name in ("vn-slide", "vn-spark"):
            assert name in phase and abs(phase[name] - side) < 1, (name, phase)
    finally:
        page.close()
