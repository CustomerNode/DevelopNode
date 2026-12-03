"""Freeform in the card: a fourth tab in the main Summary switch only, Short
still the tab a card opens on, Copy copying exactly the open tab, nothing
truncated, and the info popups unchanged (src/web/static/js/last-card.js).

The Python-to-browser round trip uses the real extractor, the real renderer and
the real stylesheet in headless Chromium."""

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from engine import handoff_rules  # noqa: E402
from tests._browser import shared_browser_scope  # noqa: E402  (a module-level import keeps the shared browser warm across this file)
from tests._freeform_helpers import card, done, msg  # noqa: E402

LAST_CARD = ROOT / "src" / "web" / "static" / "js" / "last-card.js"
CSS = ROOT / "src" / "web" / "static" / "css" / "last-card.css"

SCRIPT = r"""
global.window = global;
global.location = { host: '127.0.0.1:5050' };
global.document = { addEventListener() {}, querySelectorAll() { return []; } };
eval(require('fs').readFileSync(process.argv[1], 'utf8'));
const cards = JSON.parse(process.argv[2]);
const out = {};
for (const [k, c] of Object.entries(cards)) out[k] = VNLastCard.render(c, {});
process.stdout.write(JSON.stringify(out));
"""

# Hostile on purpose: markdown, a table, fenced code, quotes, backslashes, Unicode, embedded JSON, an embedded
# handoff card, markup that must stay text, and a line that is only a fence marker.
HOSTILE = ("# A heading\n\nSome **bold** text with \"double\" and 'single' quotes, a back\\slash, C:\\temp\\x and "
           "Unicode: caf\u00e9 \u65e5\u672c\u8a9e \u2192 \u2713.\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n"
           "```python\nprint(\"hi\")\n```\n\n"
           "```handoff\n{\"type\": \"done\", \"headline\": \"I am inside the text\", \"needs\": {\"kind\": \"approve\"}}\n```\n\n"
           "{\"json\": [1, 2, {\"nested\": true}]}\n\n</div><script>window.__owned = 1</script><img src=x onerror=\"window.__owned=1\">\n"
           "\n~~~\ntilde fence\n~~~\n")


def _render(cards: dict) -> dict:
    if shutil.which("node") is None:
        pytest.skip("node not installed")
    r = subprocess.run(["node", "-e", SCRIPT, str(LAST_CARD), json.dumps(cards)],
                       capture_output=True, text=True, encoding="utf-8", timeout=60, check=True)
    return json.loads(r.stdout)


def _band(h):
    return h[h.index(">Summary<"):]


# ── The tabs (markup) ────────────────────────────────────────────────────

def test_scenario_four_tabs_in_order_with_short_open():
    h = _render({"c": card(freeform="A chat reply.")})["c"]
    band = _band(h)
    tabs = re.findall(r'class="lm-depth-b" data-depth="(\w+)" aria-pressed="(true|false)">([^<]+)<', band)
    assert 'data-depth="freeform"' in band, "Freeform tab not drawn"
    assert tabs == [("short", "true", "Short"), ("plain", "false", "Plain words"), ("full", "false", "Full"),
                    ("freeform", "false", "Freeform")], "Freeform tab not drawn"
    panes = re.findall(r'class="lm-depth-p" data-depth="(\w+)"([^>]*)>', band)
    assert [p[0] for p in panes] == ["short", "plain", "full", "freeform"]
    assert " hidden" not in panes[0][1] and all(" hidden" in p[1] for p in panes[1:])
    assert band.count('class="lm-depth-copy"') == 1


def test_scenario_four_tabs_a_card_without_freeform_draws_three():
    h = _render({"c": card(), "d": done()})
    for k in ("c", "d"):
        band = _band(h[k])
        assert re.findall(r'class="lm-depth-b" data-depth="(\w+)"', band) == ["short", "plain", "full"]
        assert "freeform" not in band.lower()
    # An empty or non-string freeform draws nothing.
    for bad in ("", "   ", None, 5, ["x"], {"a": 1}):
        assert 'data-depth="freeform"' not in _render({"c": card(freeform=bad)})["c"], bad


def test_scenario_four_tabs_freeform_alone_shows_no_switch():
    c = card(freeform="Only this.")
    for k in ("answer", "explained", "full_answer"):
        c.pop(k)
    band = _band(_render({"c": c})["c"])
    assert 'class="lm-depth-b"' not in band and "Only this." in band and 'data-depth="freeform"' in band


def test_scenario_four_tabs_a_working_card_and_code_pipeline_cards_are_unaffected():
    working = card(type="working", needs={"kind": "none", "why": "A job runs.", "next": "I report back."})
    from features.pipeline import cards as pc
    pipe, _ = pc.permission_card({"cmd": "pytest -q", "criterion": "tests", "baseline": False}, "0a1b2c3d", "A helper")
    out = _render({"w": working, "p": pipe})
    for k in ("w", "p"):
        assert 'data-depth="freeform"' not in out[k]
    assert re.findall(r'data-depth="(\w+)"', _band(out["p"]).split('class="lm-depth-p"')[0]) == ["short", "plain", "full"]


def test_scenario_popups_unchanged_info_popups_stay_three_tabs_and_ignore_freeform():
    finding = {"what": "A thing", "risk": "A risk", "recommend": "Look at it", "answer": "Short text.",
               "explained": "Plain words " * 20, "full_answer": "Full text.", "freeform": "not a tab here"}
    approval = {"id": "ab12", "what": "Ship it", "answer": "Short.", "explained": "Plain " * 20,
                "full_answer": "Full.", "freeform": "not a tab here"}
    offer = {"type": "done", "offer": "Do more", "offer_info": {"answer": "Short.", "explained": "Plain " * 20,
                                                              "full_answer": "Full.", "freeform": "nope"}}
    out = _render({"f": done(finding=finding), "a": card(approval=approval), "o": done(**offer)})
    for k in ("f", "a", "o"):
        h = out[k]
        assert 'data-depth="freeform"' not in h, k
        assert "not a tab here" not in h and "nope" not in h
        panel = re.findall(r'data-depth="(\w+)"', h)
        assert set(panel) <= {"short", "plain", "full"} and panel, k
    # The same three tabs as before are still drawn there.
    assert set(re.findall(r'data-depth="(\w+)"', out["f"])) >= {"short", "plain", "full"}


# ── Real browser ─────────────────────────────────────────────────────────

def _page(card_dict):
    css = CSS.read_text(encoding="utf-8")
    js = LAST_CARD.read_text(encoding="utf-8")
    # The card goes inside a script block: a "</script>" in its text must not end it.
    payload = json.dumps(card_dict).replace("</", "<\\/")
    return f"""<!doctype html><html data-theme="dark"><head><meta charset="utf-8"><style>{css}</style></head>
<body><div class="msg assistant"><div class="msg-body" id="slot"></div></div>
<script>window.__copied = []; window.vnCopyText = t => {{ window.__copied.push(t); return true; }};</script>
<script>{js}</script>
<script>document.getElementById('slot').innerHTML = VNLastCard.render({payload}, {{}});</script></body></html>"""


@pytest.fixture(scope="module")
def browser():
    with shared_browser_scope() as b:
        yield b


def _open(browser, c, width=1280):
    pg = browser.new_page(viewport={"width": width, "height": 900})
    pg.set_content(_page(c))
    return pg


def test_scenario_four_tabs_switching_and_copy_in_a_real_browser(browser):
    c = card(freeform=HOSTILE, full_answer="## Full\nThe full text.")
    pg = _open(browser, c)
    try:
        assert pg.locator('.lm-depth-p[data-depth="short"]').is_visible()
        for k in ("plain", "full", "freeform"):
            assert not pg.locator(f'.lm-depth-p[data-depth="{k}"]').is_visible()
        expect = {"short": c["answer"], "plain": c["explained"], "full": c["full_answer"], "freeform": HOSTILE}
        for i, k in enumerate(("freeform", "short", "full", "plain", "freeform")):
            pg.click(f'.lm-depth-b[data-depth="{k}"]')
            for other in ("short", "plain", "full", "freeform"):
                assert pg.locator(f'.lm-depth-p[data-depth="{other}"]').is_visible() == (other == k), (k, other)
                assert pg.get_attribute(f'.lm-depth-b[data-depth="{other}"]', "aria-pressed") == str(other == k).lower()
            pg.click(".lm-depth-copy")
            pg.wait_for_function(f"() => window.__copied.length === {i + 1}")
            assert pg.evaluate(f"() => window.__copied[{i}]") == expect[k], k      # exactly the open tab
    finally:
        pg.close()


def test_scenario_escaping_roundtrip_python_to_the_page_and_back(browser):
    sent = card(freeform=HOSTILE)
    # Generation -> serialisation -> extraction: the same string, whatever the spacing.
    for kw in ({}, {"indent": 1}, {"indent": 2}, {"ensure_ascii": False}):
        got, prose, err = handoff_rules.extract(msg(sent, **kw))
        assert err is None and prose.strip() == "" and got == sent, kw
        assert set(got) == set(sent)                      # no extra field appears from the text
    # Rendering -> Copy: unchanged, and none of it acts as markup or as a card.
    pg = _open(browser, sent)
    try:
        pg.click('.lm-depth-b[data-depth="freeform"]')
        assert pg.evaluate("() => window.__owned") is None
        assert pg.locator('.lm-depth-p[data-depth="freeform"] script').count() == 0
        assert pg.locator('.lm-depth-p[data-depth="freeform"] img[onerror]').count() == 0
        assert pg.locator(".lm.skim").count() == 1        # the embedded card text is not a second card
        pg.click(".lm-depth-copy")
        pg.wait_for_function("() => window.__copied.length === 1")
        assert pg.evaluate("() => window.__copied[0]") == HOSTILE
        text = pg.inner_text('.lm-depth-p[data-depth="freeform"]')
        assert "caf\u00e9" in text and "\u65e5\u672c\u8a9e" in text and "tilde fence" in text
        assert pg.locator('.lm-depth-p[data-depth="freeform"] table').count() == 1
    finally:
        pg.close()


def test_scenario_escaping_roundtrip_a_raw_line_break_in_the_json_is_not_a_card():
    raw = '```handoff\n{"type": "explain", "freeform": "line one\nline two"}\n```'
    card_, _prose, err = handoff_rules.extract(raw)
    assert card_ is None and "not valid JSON" in err


def test_scenario_four_tabs_stay_on_one_line_on_a_phone_and_a_desktop(browser):
    for width in (340, 1280):
        pg = _open(browser, card(freeform="x"), width=width)
        try:
            tops = pg.evaluate("() => [...document.querySelectorAll('.lm-answer .lm-depth-b')].map(b => Math.round(b.getBoundingClientRect().top))")
            assert len(tops) == 4 and len(set(tops)) == 1, (width, tops)
            right = pg.evaluate("() => document.querySelector('.lm-answer .lm-depth-b[data-depth=\"freeform\"]').getBoundingClientRect().right")
            assert right <= width, (width, right)       # nothing runs off the card
        finally:
            pg.close()


def test_scenario_four_tabs_a_very_long_freeform_is_not_truncated_and_later_bands_stay(browser):
    words = " ".join(f"word{i}" for i in range(20000))
    c = card(freeform=words + " THE-LAST-WORD")
    base = _open(browser, card())
    pg = _open(browser, c)
    try:
        pg.click('.lm-depth-b[data-depth="freeform"]')
        assert "THE-LAST-WORD" in pg.inner_text('.lm-depth-p[data-depth="freeform"]')
        pg.click(".lm-depth-copy")
        pg.wait_for_function("() => window.__copied.length === 1")
        assert pg.evaluate("() => window.__copied[0].endsWith('THE-LAST-WORD')")
        # The bands after the Summary are all still there, as on a card without freeform.
        names = "() => [...document.querySelectorAll('.lm-sec')].map(s => s.className)"
        assert pg.evaluate(names) == base.evaluate(names)
        # Short is still what a fresh card shows; switching back hides the long pane again.
        pg.click('.lm-depth-b[data-depth="short"]')
        assert not pg.locator('.lm-depth-p[data-depth="freeform"]').is_visible()
    finally:
        pg.close()
        base.close()


def test_scenario_four_tabs_the_default_tab_is_never_a_choice(browser):
    # The Summary opens on Short with Short pressed, whatever else the card holds.
    pg = _open(browser, card(freeform="x"))
    try:
        assert pg.get_attribute('.lm-depth-b[data-depth="short"]', "aria-pressed") == "true"
        assert pg.get_attribute('.lm-depth-b[data-depth="freeform"]', "aria-pressed") == "false"
    finally:
        pg.close()
