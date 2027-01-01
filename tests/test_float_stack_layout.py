"""The floating-notice stack must never cover the composer's action buttons.

Every bottom-of-screen notice (#toast, #git-sync-mini, .vn-undo-toast,
.compose-undo-toast) is placed by ``_layoutFloats()`` in ``src/web/static/js/utils.js``,
which lifts the stack clear of the chat composer.  Two things broke that in
practice, and both are asserted here against a real browser rather than by
reading the source:

1. ``_updateFloatOffset()`` used ``bar.offsetParent`` as its "is the composer on
   screen" test.  ``offsetParent`` is ``null`` for ANY ``position: fixed``
   element in Blink and WebKit, and the phone layout pins the composer with
   ``position: fixed`` (``mobile.css .live-input-bar``).  So on every phone the
   bar measured as off-screen, the lift fell back to 20px, and the whole stack
   landed on the paste / mic / Send buttons.

2. The composer's "+" menu (``showMenu()`` in ``image-attach.js``) clamped its
   ``top`` into the viewport, which pushed it back DOWN over the same buttons
   whenever it was taller than the space above them.

The page under test is built from the real stylesheets and the real
``utils.js``, so a regression in any of them fails here.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests._browser import shared_browser_scope

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "src" / "web" / "static"

# The composer's right-hand action buttons, in the order the user names them.
ACTION_BUTTONS = ("live-image-btn", "live-voice-btn", "live-send-btn")

# Every float the stack owns (_floatEls in utils.js).  `.show` is what makes
# #toast / #git-sync-mini eligible; the undo toasts are eligible whenever they
# exist in the DOM.
FLOATS = ("toast", "git-sync-mini", "vn-undo", "compose-undo")


def _page_html() -> str:
    """Real CSS + real utils.js + the composer markup live-panel.js emits."""
    style = (STATIC / "style.css").read_text(encoding="utf-8")
    mobile = (STATIC / "css" / "mobile.css").read_text(encoding="utf-8")
    utils = (STATIC / "js" / "utils.js").read_text(encoding="utf-8")
    tooltip = (STATIC / "js" / "tooltip.js").read_text(encoding="utf-8")

    return f"""<!doctype html>
<html data-theme="dark"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>{style}</style>
<style>{mobile}</style>
</head><body>
<div class="layout"><div class="main"><div class="live-panel" id="live-panel">
  <div class="conversation live-log" id="live-log" style="height:300px"></div>
  <div class="live-output-shelf" id="live-output-shelf"></div>
  <div id="live-queue-area"></div>
  <div class="live-input-bar" id="live-input-bar">
    <textarea id="live-input-ta" class="live-textarea" rows="2"></textarea>
    <div class="live-bar-row">
      <span class="vn-status" data-new="0">Idle</span>
      <span class="send-hint" style="font-size:10px">Ctrl+Enter to send</span>
      <button type="button" class="live-send-btn live-image-btn" id="live-image-btn">+</button>
      <button class="live-send-btn" id="live-voice-btn">mic</button>
      <button class="live-send-btn" id="live-send-btn">Send</button>
    </div>
  </div>
</div></div></div>

<div class="toast" id="toast">Saved</div>
<div class="git-sync-mini" id="git-sync-mini">Pulling &amp; pushing…</div>
<div class="vn-undo-toast" id="vn-undo">Session slept
  <button class="vn-undo-toast-btn">Undo</button></div>
<div class="compose-undo-toast" id="compose-undo">Deleted
  <button class="compose-undo-btn">Undo</button></div>

<!-- A titled element parked just above the composer: hovering it is the case
     where a tooltip's preferred "below" placement lands on the button row. -->
<div id="tip-anchor" title="A tooltip long enough to have real height, so that a
downward placement would cover the composer's action buttons.">hover me</div>

<script>{utils}</script>
<script>{tooltip}</script>
<script>
// Show everything the stack can hold at once — the worst case for overlap.
function showAllFloats() {{
  document.getElementById('toast').className = 'toast show';
  document.getElementById('git-sync-mini').className = 'git-sync-mini show';
  document.getElementById('vn-undo').classList.add('show');
  document.getElementById('compose-undo').classList.add('show');
  _updateFloatOffset();
}}
function rect(el) {{ const r = el.getBoundingClientRect();
  return {{top: r.top, right: r.right, bottom: r.bottom, left: r.left, h: r.height}}; }}
function intersects(a, b) {{
  return a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top;
}}
/** Every (float, button) pair that physically overlaps. */
function overlaps(floatIds, btnIds) {{
  const bad = [];
  floatIds.forEach(fid => {{
    const f = rect(document.getElementById(fid));
    if (f.h <= 0) return;                       // not rendered — can't cover anything
    btnIds.forEach(bid => {{
      const b = rect(document.getElementById(bid));
      if (b.h > 0 && intersects(f, b)) bad.push(fid + ' over ' + bid);
    }});
  }});
  return bad;
}}
</script>
</body></html>"""


@pytest.fixture(scope="module")
def page():
    # This worker's shared browser (tests/_browser.py); the page's context is
    # closed when this file is done.
    with shared_browser_scope() as browser:
        pg = browser.new_page(viewport={"width": 390, "height": 844})
        pg.set_content(_page_html())
        yield pg


@pytest.mark.slow
@pytest.mark.parametrize(
    "width,height,label",
    [(390, 844, "phone-portrait"), (844, 390, "phone-landscape"), (1440, 900, "desktop")],
)
def test_floats_never_cover_the_composer_buttons(page, width, height, label):
    """No notice in the shared stack may touch paste / mic / Send."""
    page.set_viewport_size({"width": width, "height": height})
    page.evaluate("showAllFloats()")
    # Sampled twice: once while the slide-in animations are still running (each
    # float travels upward into place, so it is lower than its settled rect for
    # a few hundred ms) and once settled.  Both frames must be clean.
    mid = page.evaluate("([f, b]) => overlaps(f, b)", [list(FLOATS), list(ACTION_BUTTONS)])
    page.wait_for_timeout(500)
    settled = page.evaluate("([f, b]) => overlaps(f, b)", [list(FLOATS), list(ACTION_BUTTONS)])
    assert mid == [], f"{label}: floats cover buttons mid-animation -> {json.dumps(mid)}"
    assert settled == [], f"{label}: floats cover buttons at rest -> {json.dumps(settled)}"


def _css_block(css: str, opener: str) -> str:
    """The body of the first rule/at-rule whose text starts with ``opener``."""
    start = css.index(opener)
    depth, i = 0, css.index("{", start)
    out = i
    while i < len(css):
        if css[i] == "{":
            depth += 1
        elif css[i] == "}":
            depth -= 1
            if depth == 0:
                out = i
                break
        i += 1
    return css[start : out + 1]


def test_entry_animations_cannot_dip_into_the_composer():
    """Each float slides up into place, so its travel is how far it dips.

    The clearance in ``utils.js`` has to be larger than the biggest travel or a
    notice sits over the paste / mic / Send buttons for the length of its
    animation — which is exactly what happened with a 12px clearance against the
    git-sync indicator's 16px slide and the compose undo toast's 20px one.  No
    browser needed: this is pure arithmetic between two files.
    """
    import re

    utils = (STATIC / "js" / "utils.js").read_text(encoding="utf-8")
    m = re.search(r"_FLOAT_CLEARANCE\s*=\s*(\d+)", utils)
    assert m, "_FLOAT_CLEARANCE is gone from utils.js — the stack lost its gap"
    clearance = int(m.group(1))

    css = (STATIC / "style.css").read_text(encoding="utf-8")
    blocks = {
        "git-sync-mini slide-in": _css_block(css, "@keyframes miniSlideIn"),
        ".toast": _css_block(css, ".toast {"),
        ".vn-undo-toast": _css_block(css, ".vn-undo-toast {"),
        ".compose-undo-toast": _css_block(css, ".compose-undo-toast {"),
        ".vn-job-toast": _css_block(css, ".vn-job-toast {"),
    }
    for name, block in blocks.items():
        for travel in re.findall(r"translateY\(\s*(\d+(?:\.\d+)?)px\s*\)", block):
            assert float(travel) < clearance, (
                f"{name} slides up {travel}px into a {clearance}px gap — it will "
                f"cover the composer buttons while animating"
            )


def test_no_float_transitions_its_own_bottom():
    """``bottom`` is written by _layoutFloats and must jump, never animate.

    ``.git-sync-mini`` used ``transition: all``, so each appearance animated its
    ``bottom`` from the 20px corner fallback up to its slot in the stack —
    travelling straight across the paste / mic / Send buttons for 250ms.
    """
    import re

    css = (STATIC / "style.css").read_text(encoding="utf-8")
    for sel in (".git-sync-mini {", ".toast {", ".vn-undo-toast {", ".compose-undo-toast {", ".vn-job-toast {"):
        block = _css_block(css, sel)
        for decl in re.findall(r"transition\s*:\s*([^;}]+)", block):
            props = {p.strip().split()[0] for p in decl.split(",") if p.strip()}
            assert "all" not in props, f"{sel} uses `transition: all`, which animates `bottom`"
            assert "bottom" not in props, f"{sel} transitions `bottom` — it must jump"


@pytest.mark.slow
def test_offsetparent_is_null_for_the_pinned_phone_composer(page):
    """Documents WHY the on-screen test cannot be ``offsetParent``.

    If this ever starts returning an element, the composer stopped being
    ``position: fixed`` on phones and the pin in mobile.css regressed.
    """
    page.set_viewport_size({"width": 390, "height": 844})
    probe = page.evaluate(
        """() => {
          const bar = document.getElementById('live-input-bar');
          return {
            position: getComputedStyle(bar).position,
            offsetParent: bar.offsetParent ? bar.offsetParent.tagName : null,
            clientRects: bar.getClientRects().length,
          };
        }"""
    )
    assert probe["position"] == "fixed", "phone composer is no longer pinned"
    assert probe["offsetParent"] is None, "offsetParent became usable — comment needs updating"
    assert probe["clientRects"] > 0, "getClientRects() must still see the pinned bar"


@pytest.mark.slow
def test_lift_actually_clears_the_composer(page):
    """The computed lift must put the stack above the whole composer."""
    page.set_viewport_size({"width": 390, "height": 844})
    page.evaluate("showAllFloats()")
    res = page.evaluate(
        """() => {
          const bar = document.getElementById('live-input-bar').getBoundingClientRect();
          const lift = parseFloat(getComputedStyle(document.documentElement)
            .getPropertyValue('--vn-float-bottom'));
          return {lift, barTop: bar.top, vh: window.innerHeight};
        }"""
    )
    # bottom:<lift> puts the float's lower edge at (vh - lift) in viewport coords.
    float_baseline = res["vh"] - res["lift"]
    assert float_baseline <= res["barTop"], (
        f"stack baseline {float_baseline} sits inside the composer (top {res['barTop']})"
    )


@pytest.mark.slow
def test_tooltip_flips_above_rather_than_onto_the_composer(page):
    """A tooltip anchored just above the composer must not drop onto it.

    ``tooltip.js::place()`` prefers "below" and only flipped when the VIEWPORT
    bottom would clip it, so an anchor sitting a few pixels above the composer
    put its tooltip squarely on the paste / mic / Send buttons.  The composer's
    top edge is now a clip boundary of its own.
    """
    page.set_viewport_size({"width": 1440, "height": 900})
    page.evaluate(
        """() => {
          const bar = document.getElementById('live-input-bar').getBoundingClientRect();
          const a = document.getElementById('tip-anchor');
          // Right-aligned with the action buttons, so a downward placement
          // lands ON them rather than merely inside the composer.
          const send = document.getElementById('live-send-btn').getBoundingClientRect();
          a.style.cssText = 'position:fixed;width:140px;height:20px;background:#444;' +
            'color:#fff;z-index:1;left:' + Math.round(send.right - 140) + 'px;' +
            'top:' + Math.round(bar.top - 26) + 'px';
        }"""
    )
    page.hover("#tip-anchor")
    page.wait_for_selector(".vn-tip.visible", timeout=4000)
    res = page.evaluate(
        """(btnIds) => {
          const t = document.querySelector('.vn-tip').getBoundingClientRect();
          const bar = document.getElementById('live-input-bar').getBoundingClientRect();
          const hit = btnIds.filter(id => {
            const b = document.getElementById(id).getBoundingClientRect();
            return t.left < b.right && t.right > b.left && t.top < b.bottom && t.bottom > b.top;
          });
          return {hit, dir: document.querySelector('.vn-tip').getAttribute('data-dir'),
                  tipBottom: t.bottom, barTop: bar.top};
        }""",
        list(ACTION_BUTTONS),
    )
    assert res["hit"] == [], f"tooltip covering {res['hit']}"
    assert res["dir"] == "above", f"expected the tooltip to flip above, got {res['dir']!r}"
    assert res["tipBottom"] <= res["barTop"], "tooltip reaches into the composer"
    page.mouse.move(0, 0)


@pytest.mark.slow
def test_plus_menu_opens_above_the_buttons_it_belongs_to(page):
    """``showMenu()`` anchors by ``bottom``, so a tall menu scrolls, never descends.

    Re-implements the positioning from ``image-attach.js::showMenu`` against an
    oversized menu — the case the old ``top: Math.max(8, ...)`` clamp pushed
    down over the composer.
    """
    page.set_viewport_size({"width": 390, "height": 844})
    bad = page.evaluate(
        """(btnIds) => {
          const btn = document.getElementById('live-image-btn');
          const menu = document.createElement('div');
          menu.className = 'vn-more-menu';
          // Deliberately taller than the space above the button.
          menu.style.height = '4000px';
          document.body.appendChild(menu);
          const r = btn.getBoundingClientRect();
          const w = menu.offsetWidth;
          menu.style.left = Math.max(8, Math.min(r.right - w, window.innerWidth - w - 8)) + 'px';
          menu.style.bottom = Math.round(window.innerHeight - r.top + 8) + 'px';
          menu.style.maxHeight = Math.max(80, Math.round(r.top - 16)) + 'px';
          const m = menu.getBoundingClientRect();
          const out = btnIds.filter(id => {
            const b = document.getElementById(id).getBoundingClientRect();
            return m.left < b.right && m.right > b.left && m.top < b.bottom && m.bottom > b.top;
          });
          const top = m.top;
          menu.remove();
          return {out, top};
        }""",
        list(ACTION_BUTTONS),
    )
    assert bad["out"] == [], f"+ menu covering {bad['out']}"
    assert bad["top"] >= 0, "+ menu overflowed the top of the viewport"


def test_phone_toast_opts_out_of_the_bottom_stack():
    """The phone toast is pinned to the TOP (mobile.css) and must not also get
    a ``bottom`` from _layoutFloats: with both edges set it stretched from the
    header to the composer, a capsule the height of the screen.
    Source-level, so it runs without a browser."""
    mobile = (STATIC / "css" / "mobile.css").read_text(encoding="utf-8")
    block = _css_block(mobile, ".toast {")
    assert "--vn-float: top" in block, "the phone toast lost its --vn-float: top opt-out"
    assert "top:" in block and "bottom: auto" in block

    utils = (STATIC / "js" / "utils.js").read_text(encoding="utf-8")
    start = utils.index("function _layoutFloats()")
    body = utils[start:utils.index("\n}\n", start)]
    assert "--vn-float" in body and "e.style.bottom = ''" in body, (
        "_layoutFloats must skip a top-pinned float and clear its inline bottom"
    )
    assert body.index("--vn-float") < body.index("e.style.bottom = y"), (
        "the opt-out check must run before bottom is written"
    )


# ── The phone's session list ──
# At phone width the session list is a full-screen layer over the chat
# (mobile.css).  The Sync notice belongs to the stack, which stood it above a
# composer nobody could see, on a layer under that list: it was drawn and never
# seen.  Over the list it rides above the list and starts the stack at the top
# edge of the list's own row of counts.  The page is the real stylesheets (the
# top bar's draw that row) and the real utils.js.

def _list_page_html() -> str:
    style = (STATIC / "style.css").read_text(encoding="utf-8")
    mobile = (STATIC / "css" / "mobile.css").read_text(encoding="utf-8")
    topbar = (STATIC / "css" / "topbar.css").read_text(encoding="utf-8")
    utils = (STATIC / "js" / "utils.js").read_text(encoding="utf-8")

    return f"""<!doctype html>
<html data-theme="dark" class="vn-has-topbar vn-tb-phone"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>{style}</style>
<style>{mobile}</style>
<style>{topbar}</style>
</head><body>
<div class="layout">
  <div class="sidebar" id="sidebar">
    <div class="vn-mast"><div class="vn-mast-row">Made-up project</div></div>
    <div class="session-list" id="rows" style="flex:1;min-height:0"></div>
    <div class="vn-foot-counts" id="counts"><span class="vn-foot-rail"><button type="button" class="vn-more-btn">...</button></span>
      <span class="vn-ct all"><b>12</b></span><span class="vn-ct needs"><b>2</b></span><span class="vn-ct done"><b>9</b></span></div>
  </div>
  <div class="main"><div class="live-panel" id="live-panel">
    <div class="conversation live-log" id="live-log" style="height:300px"></div>
    <div class="live-input-bar" id="live-input-bar">
      <textarea id="live-input-ta" class="live-textarea" rows="2"></textarea>
      <div class="live-bar-row">
        <button type="button" class="live-send-btn live-image-btn" id="live-image-btn">+</button>
        <button class="live-send-btn" id="live-voice-btn">mic</button>
        <button class="live-send-btn" id="live-send-btn">Send</button>
      </div>
    </div>
  </div></div>
</div>
<div class="git-sync-mini" id="git-sync-mini"><span class="git-sync-mini-label">Syncing</span></div>

<script>{utils}</script>
<script>
const side = document.getElementById('sidebar'), counts = document.getElementById('counts');
const mini = document.getElementById('git-sync-mini');
function box(el) {{ const r = el.getBoundingClientRect();
  return {{top: r.top, right: r.right, bottom: r.bottom, left: r.left, h: r.height, w: r.width}}; }}
function touching(a, b) {{ return a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top; }}
/** Back to the list on screen, its row of counts drawn, nothing showing. */
function reset() {{
  document.documentElement.className = 'vn-has-topbar vn-tb-phone';
  side.classList.remove('collapsed');
  if (!counts.parentNode) side.appendChild(counts);
  document.getElementById('live-input-ta').rows = 2;
  document.querySelectorAll('.vn-undo-toast').forEach(e => e.remove());
  mini.classList.remove('show');
  _updateFloatOffset();
}}
function showSync() {{ mini.classList.add('show'); _updateFloatOffset(); }}
function showUndo() {{
  const t = document.createElement('div');
  t.className = 'vn-undo-toast show'; t.id = 'undo';
  t.innerHTML = 'Session slept <button class="vn-undo-toast-btn">Undo</button>';
  document.body.appendChild(t);
  _updateFloatOffset();
}}
/** Where the Sync notice has come to rest (its slide-in is ended first: mid-slide it is smaller and lower). */
function where() {{
  mini.getAnimations().forEach(a => a.finish());
  const r = box(mini), s = getComputedStyle(mini);
  const at = document.elementFromPoint(r.left + r.w / 2, r.top + r.h / 2);
  const undo = document.getElementById('undo');
  return {{sync: r, counts: counts.getClientRects().length ? box(counts) : null, bar: box(document.getElementById('live-input-bar')),
    undo: undo ? box(undo) : null, onTop: !!(at && mini.contains(at)), layer: s.zIndex, fromRight: innerWidth - r.right,
    fromBottom: innerHeight - r.bottom, onList: mini.classList.contains('on-list'),
    lift: parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--vn-float-bottom'))}};
}}
</script>
</body></html>"""


def _list_gap() -> int:
    import re

    m = re.search(r"_FLOAT_LIST_GAP\s*=\s*(\d+)", (STATIC / "js" / "utils.js").read_text(encoding="utf-8"))
    assert m, "utils.js no longer says how far the stack stands off the list's counts"
    return int(m.group(1))


@pytest.fixture(scope="module")
def list_page():
    with shared_browser_scope() as browser:
        pg = browser.new_page(viewport={"width": 390, "height": 844})
        pg.set_content(_list_page_html())
        yield pg


def _on_the_list(pg, width=390, height=844):
    pg.set_viewport_size({"width": width, "height": height})
    pg.evaluate("reset()")


@pytest.mark.slow
def test_over_the_phones_list_the_sync_notice_is_seen_and_clear_of_the_counts(list_page):
    _on_the_list(list_page)
    list_page.evaluate("showSync()")
    # Sampled at once, while it slides in (it travels up into place), and at rest.
    mid = list_page.evaluate("() => touching(box(mini), box(counts))")
    at = list_page.evaluate("where()")
    assert at["counts"] and at["counts"]["h"] > 0, "the page under test lost the list's counts"
    assert at["onTop"], "the session list covers the Sync notice"
    assert not mid, "the notice crosses the counts while it slides in"
    gap = at["counts"]["top"] - at["sync"]["bottom"]
    assert abs(gap - _list_gap()) <= 1, f"{gap}px off the counts, not {_list_gap()}px"
    assert abs(at["fromRight"] - 16) <= 1, f"{at['fromRight']}px from the right edge: the list's own inset is 16px"


def test_the_gap_over_the_counts_covers_the_slide_in():
    """The notice slides up into place, so its travel is how far it dips toward the counts."""
    import re

    css = (STATIC / "style.css").read_text(encoding="utf-8")
    for travel in re.findall(r"translateY\(\s*(\d+(?:\.\d+)?)px\s*\)", _css_block(css, "@keyframes miniSlideIn")):
        assert float(travel) <= _list_gap(), f"the Sync notice slides {travel}px into a {_list_gap()}px gap"


@pytest.mark.slow
def test_a_composer_hidden_by_the_list_does_not_place_it(list_page):
    _on_the_list(list_page)
    list_page.evaluate("showSync()")
    before = list_page.evaluate("where()")
    # A taller composer raises the stack in the chat; under the list it is not on screen.
    list_page.evaluate("() => { document.getElementById('live-input-ta').rows = 9; _updateFloatOffset(); }")
    after = list_page.evaluate("where()")
    assert after["lift"] > before["lift"], "the composer did not grow: the test proves nothing"
    assert after["sync"]["bottom"] == before["sync"]["bottom"], "the composer under the list moved the notice"


@pytest.mark.slow
def test_the_list_sliding_away_and_back_moves_it_untold(list_page):
    """Nothing calls the stack when the list opens or closes: it has to notice by itself."""
    _on_the_list(list_page)
    list_page.evaluate("showSync()")
    list_page.evaluate("() => side.classList.add('collapsed')")
    list_page.wait_for_function("() => !mini.classList.contains('on-list')", timeout=3000)
    chat = list_page.evaluate("where()")
    assert chat["layer"] == "200" and abs(chat["fromRight"] - 20) <= 1, f"not back on its own layer and corner: {json.dumps(chat)}"
    assert abs(chat["fromBottom"] - chat["lift"]) <= 1, "in the chat it is not where the composer puts the stack"
    assert chat["sync"]["bottom"] <= chat["bar"]["top"], "in the chat it sits inside the composer"
    list_page.evaluate("() => side.classList.remove('collapsed')")
    list_page.wait_for_function("() => mini.classList.contains('on-list')", timeout=3000)
    back = list_page.evaluate("where()")
    assert abs((back["counts"]["top"] - back["sync"]["bottom"]) - _list_gap()) <= 1, "back on the list it is not over the counts"


@pytest.mark.slow
def test_another_notice_stacks_over_it_on_the_list(list_page):
    _on_the_list(list_page)
    list_page.evaluate("() => { showSync(); showUndo(); }")
    at = list_page.evaluate("where()")
    assert at["undo"]["bottom"] <= at["sync"]["top"], "the two notices overlap on the list"
    assert at["sync"]["bottom"] <= at["counts"]["top"]


@pytest.mark.slow
def test_the_list_by_itself_moves_no_other_notice(list_page):
    """Only the Sync notice changes place: with none showing, the stack is where it was."""
    _on_the_list(list_page)
    list_page.evaluate("showUndo()")
    on_list = list_page.evaluate("where()")
    assert abs((844 - on_list["undo"]["bottom"]) - on_list["lift"]) <= 1, "the list moved a notice that is not the Sync one"
    assert not on_list["onList"]


@pytest.mark.slow
def test_a_wide_screen_is_left_as_it_was(list_page):
    _on_the_list(list_page, 1440, 900)
    list_page.evaluate("showSync()")
    at = list_page.evaluate("where()")
    assert not at["onList"] and at["layer"] == "200", f"the desktop changed: {json.dumps(at)}"
    assert abs(at["fromRight"] - 20) <= 1 and abs(at["fromBottom"] - at["lift"]) <= 1


@pytest.mark.slow
def test_a_list_with_no_counts_still_shows_it(list_page):
    """Without the top bar the list draws no counts: the notice keeps the corner, above the list."""
    _on_the_list(list_page)
    list_page.evaluate("() => { document.documentElement.className = ''; showSync(); }")
    at = list_page.evaluate("where()")
    assert at["counts"] is None, "the counts are still drawn: the test proves nothing"
    assert at["onTop"], "the session list covers the Sync notice"
    assert abs(at["fromBottom"] - 20) <= 1


@pytest.mark.slow
def test_counts_drawn_after_it_push_it_up(list_page):
    """The top bar builds the counts after the page loads, and a Sync still running shows at once."""
    _on_the_list(list_page)
    list_page.evaluate("() => { counts.remove(); showSync(); }")
    assert abs(list_page.evaluate("where()")["fromBottom"] - 20) <= 1
    list_page.evaluate("() => side.appendChild(counts)")
    list_page.wait_for_function("() => box(mini).bottom <= box(counts).top", timeout=3000)
