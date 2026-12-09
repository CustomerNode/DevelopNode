"""Looping animations settle onto one slow shared beat (js/calm-motion.js):
a loop that glides forever makes the browser redraw the page on every screen
refresh for as long as it shows."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "src" / "web" / "static"

PAGE = """<!doctype html><html><head><style>
@keyframes loop { from { transform: translateX(0); } to { transform: translateX(100px); } }
@keyframes spin { to { transform: rotate(360deg); } }
@keyframes once { from { opacity: 0; } to { opacity: 1; } }
.a, .b, .s, .o { width: 10px; height: 10px; background: #000; }
.a { animation: loop 1.6s linear infinite; }
.b { animation: loop 1.6s linear infinite; }
.s { animation: spin .7s linear infinite; }
.o { animation: once 30s linear 1; }
</style></head><body><div class="a"></div><div class="s"></div><div class="o"></div></body></html>"""

STATE = """() => document.getAnimations().map(a => ({
  name: a.animationName, cls: a.effect.target.className, state: a.playState, t: a.currentTime }))"""


def test_the_page_loads_it_once():
    html = (ROOT / "src" / "web" / "templates" / "index.html").read_text(encoding="utf-8")
    assert html.count("versioned_static('js/calm-motion.js')") == 1


def test_the_working_pickaxe_is_drawn_in_poses_on_the_shared_beat():
    css = (STATIC / "css" / "hairline.css").read_text(encoding="utf-8")
    for name in ("hl-swing", "hl-chips"):
        body = re.search(r"@keyframes %s \{(.*?)\n\}" % name, css, re.S).group(1)
        frames = re.findall(r"([\d.]+)%\s*\{([^}]*)\}", body)
        assert len(frames) >= 5
        for pct, rule in frames:
            # a 1.6s cycle on a 200ms beat: every pose starts on an eighth
            assert float(pct) % 12.5 == 0, (name, pct)
            if float(pct) < 100:
                assert "step-end" in rule, (name, pct)


@pytest.fixture(scope="module")
def page():
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        pg = browser.new_page()
        pg.set_content(PAGE)
        pg.add_script_tag(path=str(STATIC / "js" / "calm-motion.js"))
        yield pg
        browser.close()


def by_class(pg):
    return {a["cls"]: a for a in pg.evaluate(STATE)}


def test_a_loop_glides_first_then_is_held_and_moved_on_the_beat(page):
    page.wait_for_timeout(1500)
    assert by_class(page)["a"]["state"] == "running"
    page.wait_for_timeout(5500)
    first = by_class(page)
    assert first["a"]["state"] == "paused"
    # held just past a 200ms beat of the page's clock
    assert round(first["a"]["t"]) % 200 == 1
    page.wait_for_timeout(700)
    later = by_class(page)
    assert later["a"]["t"] > first["a"]["t"]
    assert round(later["a"]["t"]) % 200 == 1


def test_a_spinner_and_a_one_time_animation_are_left_alone(page):
    now = by_class(page)
    assert now["s"]["state"] == "running"
    assert now["o"]["state"] == "running"


def test_a_row_drawn_anew_joins_the_beat_without_a_new_grace(page):
    page.evaluate("() => { const d = document.createElement('div'); d.className = 'b'; document.body.appendChild(d); }")
    page.wait_for_timeout(2500)
    assert by_class(page)["b"]["state"] == "paused"
