"""Dictation's fixed words are underlined in the text box: the real
src/web/static/js/voice-words.js, src/web/static/js/voice.js and the app's CSS
(with src/web/static/css/voice-marks.css), run in headless Chromium with the
network faked, on the composer markup live-panel.js draws.

Every name here is made up.
"""

import json
from pathlib import Path

import pytest

from tests._browser import shared_browser_scope

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "src" / "web" / "static"
ACTION_BUTTONS = ("live-image-btn", "live-voice-btn", "live-send-btn")

ENTRIES = [
    {"write": "AlphaNode", "hear": ["alpha node", "alpha note"], "source": "seed"},
    {"write": "GitHub", "hear": ["git hub"], "source": "seed"},
    {"write": "HarborDesk", "hear": ["harbor desk"], "source": "yours"},
]


def _read(rel):
    return (STATIC / rel).read_text(encoding="utf-8")


def _page(opted_out=False):
    reply = {"ok": True, "enabled": True, "entries": ENTRIES}
    return f"""<!doctype html>
<html data-theme="dark"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>{_read("style.css")}</style>
<style>{_read("css/mobile.css")}</style>
<style>{_read("css/voice-marks.css")}</style>
</head><body>
<div class="layout"><div class="main"><div class="live-panel" id="live-panel">
  <div class="conversation live-log" id="live-log" style="height:300px"></div>
  <div class="live-input-bar" id="live-input-bar">
    <textarea id="live-input-ta" class="live-textarea" rows="3"></textarea>
    <div class="live-bar-row">
      <span class="vn-status">Idle</span>
      <span class="send-hint" style="font-size:10px">Ctrl+Enter to send</span>
      <button type="button" class="live-send-btn live-image-btn" id="live-image-btn">+</button>
      <button class="live-send-btn" id="live-voice-btn">mic</button>
      <button class="live-send-btn" id="live-send-btn">Send</button>
    </div>
  </div>
</div></div></div>
<script>
  window.__calls = [];
  const store = {{ vnVoiceWords: {json.dumps('off' if opted_out else '')} }};
  Object.defineProperty(window, 'localStorage', {{ configurable: true, value: {{
    getItem: (k) => (k in store && store[k] !== '' ? store[k] : null),
    setItem: (k, v) => {{ store[k] = String(v); }},
    removeItem: (k) => {{ delete store[k]; }},
  }} }});
  window.fetch = (url, opts) => {{
    window.__calls.push({{ url, method: (opts && opts.method) || 'GET', body: opts && opts.body }});
    return Promise.resolve({{ status: 200, ok: true, json: () => Promise.resolve({json.dumps(reply)}) }});
  }};
  window.showToast = (m) => {{ window.__toast = m; }};
</script>
<script>{_read("js/voice-words.js")}</script>
<script>{_read("js/voice.js")}</script>
<script>
  // What voice.js's commitTranscript does with a final transcript: fix the
  // dictated words, write the box, tell the page it changed.
  window.dictate = (said, typed) => {{
    const ta = document.getElementById('live-input-ta');
    ta.value = (typed ? typed + ' ' : '') + _voiceWordsFix(said);
    ta.dispatchEvent(new Event('input'));
    ta.focus();
  }};
  window.markInfo = () => Array.from(document.querySelectorAll('.vn-vw-mirror mark')).map((m) => {{
    const r = m.getBoundingClientRect();
    return {{ text: m.textContent, left: r.left, top: r.top, right: r.right, bottom: r.bottom }};
  }});
  window.rectOf = (el) => {{ const r = el.getBoundingClientRect();
    return {{ left: r.left, top: r.top, right: r.right, bottom: r.bottom, w: r.width, h: r.height }}; }};
  window.intersects = (a, b) => a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top;
</script>
</body></html>"""


@pytest.fixture(scope="module")
def browser():
    with shared_browser_scope() as b:
        yield b


def _open(browser, width=1440, height=900, **kw):
    pg = browser.new_page(viewport={"width": width, "height": height})
    pg.set_content(_page(**kw))
    pg.evaluate("() => window.VNVoiceWords.load()")
    return pg


@pytest.fixture
def pg(browser):
    page = _open(browser)
    yield page
    page.close()


def _wait_marks(pg, n):
    pg.wait_for_function("(n) => document.querySelectorAll('.vn-vw-mirror mark').length === n", arg=n)


def _value(pg):
    return pg.evaluate("() => document.getElementById('live-input-ta').value")


def _click_mark(pg, i):
    m = pg.evaluate("() => markInfo()")[i]
    pg.mouse.click((m["left"] + m["right"]) / 2, (m["top"] + m["bottom"]) / 2 - 3)


def test_a_dictation_that_fixes_two_names_marks_exactly_those_words(pg):
    pg.evaluate("() => dictate('open alpha note and push it to git hub now')")
    _wait_marks(pg, 2)
    assert _value(pg) == "open AlphaNode and push it to GitHub now"
    assert [m["text"] for m in pg.evaluate("() => markInfo()")] == ["AlphaNode", "GitHub"]
    marks = pg.evaluate("() => VNVoiceWords.marks()")
    assert [(m["from"], m["to"], m["start"]) for m in marks] == [
        ("alpha note", "AlphaNode", 5), ("git hub", "GitHub", 30)]
    # The mirror lies exactly on the textarea, and its marks sit where the box
    # draws those words: the caret placed by clicking a mark lands inside it.
    ta = pg.evaluate("() => rectOf(document.getElementById('live-input-ta'))")
    mirror = pg.evaluate("() => rectOf(document.querySelector('.vn-vw-mirror'))")
    for k in ("left", "top", "w", "h"):
        assert abs(ta[k] - mirror[k]) < 0.5, (k, ta, mirror)
    for i, m in enumerate(marks):
        _click_mark(pg, i)
        caret = pg.evaluate("() => document.getElementById('live-input-ta').selectionStart")
        assert m["start"] <= caret <= m["end"], (m, caret)
        pg.keyboard.press("Escape")
    # The mirror takes no pointer events, so it can block nothing.
    assert pg.evaluate("() => getComputedStyle(document.querySelector('.vn-vw-mirror')).pointerEvents") == "none"


def test_tap_then_undo_puts_back_what_was_heard(pg):
    pg.evaluate("() => dictate('open alpha note and push it to git hub now', 'Note:')")
    _wait_marks(pg, 2)
    _click_mark(pg, 0)
    pop = pg.locator(".vn-vw-pop")
    pop.wait_for()
    assert "heard “alpha note” and wrote AlphaNode" in pop.inner_text()
    # A seed is not the person's own word: nothing to remove.
    assert pop.locator("[data-a=remove]").count() == 0
    assert pop.locator("[data-a=always]").count() == 0
    # The box moving (a phone keyboard, a resize) moves the menu with it, never closes it.
    pg.set_viewport_size({"width": 1200, "height": 700})
    pg.wait_for_timeout(50)
    assert pg.locator(".vn-vw-pop").count() == 1
    mark = pg.evaluate("() => markInfo()")[0]
    box = pg.evaluate("() => rectOf(document.querySelector('.vn-vw-pop'))")
    assert box["bottom"] <= mark["top"] and box["left"] <= mark["left"] + 1, (box, mark)
    pop.locator("[data-a=undo]").click()
    assert _value(pg) == "Note: open alpha note and push it to GitHub now"
    _wait_marks(pg, 1)
    assert [m["text"] for m in pg.evaluate("() => markInfo()")] == ["GitHub"]
    assert pg.locator(".vn-vw-pop").count() == 0
    # The box kept focus, so the person can keep typing.
    assert pg.evaluate("() => document.activeElement.id") == "live-input-ta"


def test_a_fix_from_the_persons_own_list_can_be_removed(pg):
    pg.evaluate("() => dictate('send it to harbor desk')")
    _wait_marks(pg, 1)
    _click_mark(pg, 0)
    pg.locator(".vn-vw-pop [data-a=remove]").click()
    pg.wait_for_function("() => window.__calls.some((c) => c.method === 'DELETE')")
    call = pg.evaluate("() => window.__calls.find((c) => c.method === 'DELETE')")
    assert call["url"] == "/api/voice-words" and json.loads(call["body"]) == {"hear": "harbor desk"}
    assert _value(pg) == "send it to HarborDesk"


def test_editing_a_fixed_word_drops_its_mark_and_keeps_the_others(pg):
    pg.evaluate("() => dictate('open alpha note and push it to git hub now')")
    _wait_marks(pg, 2)
    # Typing elsewhere moves both words; both marks follow.
    pg.evaluate("() => document.getElementById('live-input-ta').setSelectionRange(0, 0)")
    pg.keyboard.type("Please ")
    _wait_marks(pg, 2)
    assert [m["start"] for m in pg.evaluate("() => VNVoiceWords.marks()")] == [12, 37]
    # Changing a fixed word: its mark goes, the other stays.
    pg.evaluate("() => document.getElementById('live-input-ta').setSelectionRange(43, 43)")
    pg.keyboard.type("s")
    assert _value(pg) == "Please open AlphaNode and push it to GitHubs now"
    _wait_marks(pg, 1)
    assert [m["text"] for m in pg.evaluate("() => markInfo()")] == ["AlphaNode"]
    # Clearing the box (a send) removes the mirror.
    pg.evaluate("() => { const ta = document.getElementById('live-input-ta'); ta.value = ''; ta.dispatchEvent(new Event('input')); }")
    _wait_marks(pg, 0)
    assert pg.locator(".vn-vw-mirror").count() == 0


def test_marks_follow_the_box_when_the_bar_redraws_it(pg):
    pg.evaluate("() => dictate('open alpha note')")
    _wait_marks(pg, 1)
    pg.evaluate("""() => {
      const old = document.getElementById('live-input-ta');
      const ta = document.createElement('textarea');
      ta.id = 'live-input-ta'; ta.className = 'live-textarea'; ta.rows = 3; ta.value = old.value;
      old.replaceWith(ta);
    }""")
    pg.wait_for_function("""() => { const m = document.querySelector('.vn-vw-mirror');
      return m && m.previousElementSibling === document.getElementById('live-input-ta'); }""")
    _wait_marks(pg, 1)


def test_a_retyped_dictated_word_offers_to_remember_its_spelling(pg):
    pg.evaluate("() => dictate('ask quill base for the totals')")
    v = _value(pg)
    at = v.index("quill base")
    pg.evaluate("([a, b]) => document.getElementById('live-input-ta').setSelectionRange(a, b)", [at, at + 10])
    pg.keyboard.type("QuillBase")
    assert _value(pg) == "ask QuillBase for the totals"
    assert pg.locator(".vn-vw-pop").count() == 0          # typing alone opens nothing
    # Selecting the word offers to remember it.
    pg.evaluate("([a, b]) => document.getElementById('live-input-ta').setSelectionRange(a, b)", [at, at + 8])
    pg.keyboard.press("Shift+ArrowRight")
    pop = pg.locator(".vn-vw-pop")
    pop.wait_for()
    assert "You changed “quill base” to QuillBase" in pop.inner_text()
    assert pop.locator("input").input_value() == "quill base"
    pop.locator("[data-a=save]").click()
    pg.wait_for_function("() => window.__calls.some((c) => c.method === 'POST')")
    call = pg.evaluate("() => window.__calls.find((c) => c.method === 'POST')")
    assert call["url"] == "/api/voice-words"
    assert json.loads(call["body"]) == {"hear": "quill base", "write": "QuillBase"}
    pg.wait_for_function("() => (window.__toast || '').startsWith('Saved')")


def test_typing_new_words_never_offers_to_remember_them(pg):
    pg.evaluate("() => dictate('ask a question about the totals')")
    pg.evaluate("() => { const ta = document.getElementById('live-input-ta'); ta.setSelectionRange(ta.value.length, ta.value.length); }")
    pg.keyboard.type(" and the answer")
    pg.evaluate("() => { const ta = document.getElementById('live-input-ta'); const at = ta.value.lastIndexOf('answer'); ta.setSelectionRange(at, at + 5); }")
    pg.keyboard.press("Shift+ArrowRight")
    pg.locator("#live-input-ta").click()
    assert pg.locator(".vn-vw-pop").count() == 0


def test_the_device_opt_out_draws_nothing(browser):
    pg = _open(browser, opted_out=True)
    pg.evaluate("() => dictate('open alpha note')")
    assert _value(pg) == "open alpha note"
    pg.wait_for_timeout(50)
    assert pg.locator(".vn-vw-mirror").count() == 0
    pg.close()


@pytest.mark.parametrize("width,height,label", [(390, 844, "phone"), (1440, 900, "desktop")])
def test_nothing_covers_the_composer_buttons(browser, width, height, label):
    pg = _open(browser, width=width, height=height)
    pg.evaluate("() => dictate('open alpha note and push it to git hub now and tell harbor desk')")
    _wait_marks(pg, 3)
    buttons = [pg.evaluate("(id) => rectOf(document.getElementById(id))", b) for b in ACTION_BUTTONS]
    assert all(b["h"] > 0 for b in buttons), label

    def clear_of_buttons(sel):
        r = pg.evaluate("(s) => rectOf(document.querySelector(s))", sel)
        assert r["h"] > 0, (label, sel)
        bad = [b for b in buttons if pg.evaluate("([a, b]) => intersects(a, b)", [r, b])]
        assert not bad, f"{label}: {sel} covers a composer button: {r} {bad}"

    clear_of_buttons(".vn-vw-mirror")
    for i in range(3):
        _click_mark(pg, i)
        pg.locator(".vn-vw-pop").wait_for()
        clear_of_buttons(".vn-vw-pop")
        pg.keyboard.press("Escape")
    # The buttons still take a click with the marks drawn.
    hit = pg.evaluate("""() => { const b = document.getElementById('live-send-btn').getBoundingClientRect();
      return document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2).id; }""")
    assert hit == "live-send-btn"
    pg.close()
