"""The four-dot More button never lands inside the voice recording buttons.

The More button places itself before the X, which used to be the mic's
neighbour; with pause between them it could land X, pause, More, send. The page
is the REAL src/web/templates/index.html with every real script; only the network and the
microphone are faked (the harness of test_enter_to_send.py).
"""
import pytest

from tests._browser import shared_browser_scope
from tests.test_enter_to_send import _open


@pytest.fixture(scope="module")
def browser():
    with shared_browser_scope() as b:
        yield b


REAL_FAKE_MIC = r"""
window.SpeechRecognition = class {
  constructor() { window._rec = this; }
  start() { this._started = true; this.onstart && this.onstart(); }
  stop() { setTimeout(() => this.onend && this.onend(), 0); }
  say(text) { this.onresult({ resultIndex: 0, results: [Object.assign([{ transcript: text }], { isFinal: true })] }); }
};
window.webkitSpeechRecognition = window.SpeechRecognition;
"""


def _bar_order(pg):
    return pg.evaluate("""() => [...document.getElementById('live-voice-btn').parentNode.children]
        .filter(e => getComputedStyle(e).display !== 'none')
        .map(e => e.id || e.className.split(' ')[0])""")


IPAD = ("Mozilla/5.0 (iPad; CPU OS 18_0 like Mac OS X) AppleWebKit/605.1.15 "
        "(KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1")
IPHONE = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 "
          "(KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1")


@pytest.mark.parametrize("width", [1400, 390])
def test_more_button_never_lands_inside_the_recording_buttons(browser, width):
    """The four-dot More button must not land between X, pause and send (it
    places itself before the X, which used to be the mic's neighbour)."""
    if True:
        pg = _open(browser, width, extra_init=REAL_FAKE_MIC)
        # The splash and the server-reachable overlay sit over the page; no test here is about them.
        pg.evaluate("() => { for (const id of ['vn-splash', 'health-blocker']) document.getElementById(id)?.remove(); }")
        pg.wait_for_selector("#live-image-btn", state="attached")
        # A phone-width page with no session open leaves the sidebar over the composer,
        # so press the buttons directly; order and spacing are checked below.
        pg.evaluate("document.getElementById('live-voice-btn').click()")
        pg.wait_for_selector(".voice-insert-btn", state="visible")
        pg.wait_for_timeout(100)   # let the More button's observer run after the re-render
        order = _bar_order(pg)
        i = order.index
        # On a computer the voice group sits on the right; More comes before
        # it, never inside the capsule.
        assert i("live-image-btn") < i("voice-listening") < i("voice-cancel-btn") \
            < i("voice-insert-btn") < i("live-voice-btn"), order
        # The three recording buttons touch: one capsule, nothing between them
        boxes = pg.evaluate("""() => ['.voice-cancel-btn', '.voice-insert-btn', '#live-voice-btn']
            .map(s => document.querySelector(s).getBoundingClientRect()).map(r => [r.left, r.right])""")
        assert abs(boxes[0][1] - boxes[1][0]) <= 2 and abs(boxes[1][1] - boxes[2][0]) <= 2, boxes
        pg.evaluate("window._rec.say('fix the header')")
        pg.evaluate("document.querySelector('.voice-insert-btn').click()")
        pg.wait_for_function("document.getElementById('live-input-ta').value === 'fix the header'")
        assert pg.evaluate("window.__sent") == 0



def _typed_bar(browser, width, touch=False, ua=None):
    pg = _open(browser, width, touch=touch, user_agent=ua, extra_init=REAL_FAKE_MIC)
    pg.evaluate("() => { for (const id of ['vn-splash', 'health-blocker']) document.getElementById(id)?.remove(); }")
    pg.wait_for_selector("#live-image-btn", state="attached")
    pg.evaluate("() => { const t = document.getElementById('live-input-ta'); t.value = 'draft text'; t.dispatchEvent(new Event('input')); }")
    return pg


@pytest.mark.parametrize("width,ua", [(1024, IPAD), (390, IPHONE)])
def test_on_a_tablet_or_phone_send_takes_the_mics_place(browser, width, ua):
    """On a touch screen the last button is the mic while the box is empty and
    Send once there is text, never both, so a near miss on Send never starts a
    recording. More sits before it, and the last button ends on the text box's
    right edge."""
    pg = _open(browser, width, touch=True, user_agent=ua, extra_init=REAL_FAKE_MIC)
    pg.evaluate("() => { for (const id of ['vn-splash', 'health-blocker']) document.getElementById(id)?.remove(); }")
    pg.wait_for_selector("#live-image-btn", state="attached")
    order = _bar_order(pg)
    assert order[-2:] == ["live-image-btn", "live-voice-btn"], order
    pg.evaluate("() => { const t = document.getElementById('live-input-ta'); t.value = 'draft text'; t.dispatchEvent(new Event('input')); }")
    order = _bar_order(pg)
    assert "live-voice-btn" not in order and order[-2:] == ["live-image-btn", "live-send-btn"], order
    if width <= 700:
        edges = pg.evaluate("""() => [document.getElementById('live-input-ta').getBoundingClientRect().right,
            document.querySelector('.live-send-btn-send').getBoundingClientRect().right]""")
        assert abs(edges[0] - edges[1]) <= 1.5, edges
    pg.evaluate("() => { const t = document.getElementById('live-input-ta'); t.value = ''; t.dispatchEvent(new Event('input')); }")
    assert _bar_order(pg)[-1] == "live-voice-btn"


@pytest.mark.parametrize("width", [1400, 1024])
def test_on_a_computer_the_mic_stays_on_the_right_beside_send(browser, width):
    """A computer keeps the mic on the right, next to Send: a mouse does not
    miss, and the left-hand mic was meant for touch screens only."""
    pg = _typed_bar(browser, width)
    order = _bar_order(pg)
    i = order.index
    assert i("bar-left-group") < i("live-image-btn") < i("live-voice-btn") < i("live-send-btn"), order
    assert not pg.evaluate("document.querySelector('.live-bar-row').classList.contains('vn-mic-left')")
    gap = pg.evaluate("""() => document.querySelector('.live-send-btn-send').getBoundingClientRect().left
        - document.getElementById('live-voice-btn').getBoundingClientRect().right""")
    assert 0 <= gap < 30, gap
