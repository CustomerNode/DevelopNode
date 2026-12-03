"""Which Summary tab people use: whitelisted events, impressions as the
denominator, the default tab never counted as a choice, and a transport that can
fail without ever touching rendering or a click (src/web/summary_tab_use.py and
the card script).  Everything here is made-up data."""

import html
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from shared import freeform as sw  # noqa: E402
from tests._browser import shared_browser_scope  # noqa: E402  (a module-level import keeps the shared browser warm across this file)
from tests._freeform_helpers import card, done  # noqa: E402
from web import summary_tab_use as tu  # noqa: E402

LAST_CARD = ROOT / "src" / "web" / "static" / "js" / "last-card.js"
CSS = ROOT / "src" / "web" / "static" / "css" / "last-card.css"
H12, H8 = "0123456789ab", "89abcdef"


def ev(**over):
    e = {"k": "tab", "tab": "freeform", "ff": True, "card": H12, "sid": H8, "ts": 1700000000000}
    e.update(over)
    return e


# ── The server only ever stores enums, flags and short hashes ────────────

def test_a_good_event_is_stored_as_given(tmp_path):
    out = tu.record({"events": [ev(), ev(k="impression", tab=""), ev(k="copy", tab="short", ff=False)]})
    assert out == {"ok": True, "accepted": 3}
    rows = [json.loads(line) for line in sw.TAB_USE_PATH.read_text(encoding="utf-8").splitlines()]
    assert [r["k"] for r in rows] == ["tab", "impression", "copy"]
    assert all(set(r) == {"k", "tab", "ff", "card", "sid", "ts"} for r in rows)


@pytest.mark.parametrize("bad", [
    ev(text="the whole answer"), ev(freeform="secret words"), ev(note="x"),         # a key outside the whitelist
    ev(k="view"), ev(k=None), ev(tab="notes"), ev(tab=""),                          # not an enum
    ev(card="not-a-hash"), ev(card="0123456789abcdef"), ev(card=5),                  # not a short digest
    ev(sid="x" * 40), ev(sid="ZZZZZZZZ"), ev(ff="yes"), ev(ts="now"), ev(ts=-1), ev(ts=True),
    ev(tab="this is much longer than sixteen characters"),
])
def test_scenario_tab_use_no_content_anything_else_is_refused(bad):
    with pytest.raises(ValueError):
        tu.record({"events": [bad]})
    assert not sw.TAB_USE_PATH.exists()


def test_a_batch_with_one_bad_event_stores_none_of_it():
    with pytest.raises(ValueError):
        tu.record({"events": [ev(), ev(text="x")]})
    assert not sw.TAB_USE_PATH.exists()
    for body in ({"events": []}, {"events": [ev()] * 51}, {"events": "x"}, None, [], 5):
        with pytest.raises(ValueError):
            tu.record(body)


def test_a_single_event_body_works_and_no_text_can_be_smuggled_in_a_long_value():
    assert tu.record(ev()) == {"ok": True, "accepted": 1}
    for k in ("tab", "sid", "card"):
        with pytest.raises(ValueError):
            tu.record(ev(**{k: "a" * 17}))


def test_the_route_stores_and_refuses():
    from web import create_app
    app = create_app(testing=True)
    with app.test_client() as client:
        ok = client.post("/api/summary-tab-use", json={"events": [ev()]})
        assert ok.status_code == 200 and ok.get_json()["accepted"] == 1
        bad = client.post("/api/summary-tab-use", json={"events": [ev(text="x")]})
        assert bad.status_code == 400 and bad.get_json()["ok"] is False
        assert client.post("/api/summary-tab-use", data="not json", content_type="text/plain").status_code == 400


def test_scenario_tab_use_no_content_impressions_are_the_denominator():
    events = ([ev(k="impression", tab="", ff=True, card=f"{i:012x}") for i in range(10)]
              + [ev(k="impression", tab="", ff=False, card=f"{i + 100:012x}") for i in range(5)]
              + [ev(k="tab", tab="freeform") for _ in range(3)] + [ev(k="tab", tab="full")]
              + [ev(k="copy", tab="freeform")])
    r = tu.report(events)
    assert r["impressions"] == 15 and r["impressions_with_freeform"] == 10
    assert r["freeform_open_rate"] == 0.3 and r["freeform_copy_rate"] == 0.1
    assert r["tabs"]["freeform"] == {"opens": 3, "copies": 1} and r["tabs"]["full"]["opens"] == 1
    assert tu.report([])["freeform_open_rate"] is None        # no impressions: no rate, never a divide by zero


def test_the_report_reads_what_was_stored(capsys):
    tu.record({"events": [ev(k="impression", tab=""), ev(k="tab", tab="freeform")]})
    assert tu.main() == 0
    assert "freeform_open_rate: 100.0%" in capsys.readouterr().out


# ── The page: nothing is counted that the person did not do ──────────────

@pytest.fixture(scope="module")
def browser():
    with shared_browser_scope() as b:
        yield b


def _page(c, transport="ok", below=None):
    """The card page.  ``below`` is a second card drawn far under the first (past the fold).
    ``VN_LASTCARD_JS`` points at an altered copy of the script: the mutation guard
    (tests/test_freeform_mutations.py) runs these tests against a deliberately broken one."""
    css = CSS.read_text(encoding="utf-8")
    js = Path(os.environ.get("VN_LASTCARD_JS") or LAST_CARD).read_text(encoding="utf-8")
    payload = html.escape(json.dumps(c), quote=True)
    second = ""
    if below is not None:
        second = ('<div style="height:5000px"></div><div class="msg assistant" data-sid="session-def"><div class="msg-body">'
                  '<div class="vn-card-ph" data-card="%s"></div></div></div>' % html.escape(json.dumps(below), quote=True))
    stub = {
        # In-flight bodies are counted so a test can wait on a condition, not on a clock.
        "ok": ("window.__inflight = 0; navigator.sendBeacon = (u, b) => { window.__inflight++; "
               "b.text().then(t => { window.__sent.push(...JSON.parse(t).events); window.__inflight--; }); return true; };"),
        "throws": "navigator.sendBeacon = () => { throw new Error('beacon blocked'); }; window.fetch = () => Promise.reject(new Error('offline'));",
        "refused": "navigator.sendBeacon = () => false; window.fetch = (u, o) => { window.__fetched.push(o.body); return Promise.resolve({}); };",
    }[transport]
    return f"""<!doctype html><html data-theme="dark"><head><meta charset="utf-8"><style>{css}</style></head>
<body><div class="msg assistant" data-sid="session-abc"><div class="msg-body" id="slot"><div class="vn-card-ph" data-card="{payload}"></div></div></div>{second}
<script>window.__sent = []; window.__fetched = []; window.__copied = []; window.vnCopyText = t => {{ window.__copied.push(t); return true; }}; {stub}</script>
<script>{js}</script>
<script>VNLastCard.renderIn(document.body);</script></body></html>"""


def _flush(pg):
    """Send what is queued and wait, on a condition, until every beacon body has been read."""
    pg.evaluate("() => VNLastCard.tabUse._flushForTest()")
    pg.wait_for_function("() => window.__inflight === 0")
    return pg.evaluate("() => window.__sent.slice()")


def _wait_impression(pg):
    """Wait until an impression has been sent (flushing as it polls)."""
    pg.wait_for_function("() => (VNLastCard.tabUse._flushForTest(), window.__sent.some(e => e.k === 'impression'))",
                         timeout=10000)
    return _flush(pg)


def _open(browser, c, **kw):
    pg = browser.new_page(viewport={"width": 1000, "height": 900})
    pg.set_content(_page(c, **kw))
    return pg


def test_scenario_tab_use_no_content_an_impression_counts_once_and_the_default_is_not_a_choice(browser):
    pg = _open(browser, card(freeform="A chat reply."))
    try:
        sent = _wait_impression(pg)
        assert [e["k"] for e in sent] == ["impression"]               # showing Short is not a choice
        imp = sent[0]
        assert imp["ff"] is True and imp["tab"] == "" and len(imp["card"]) == 12 and len(imp["sid"]) == 8
        # Rendering the same card again in the same page adds no second impression.
        # A second copy of the same card is drawn and watched; the wait is on its own impression timer
        # having run (a condition), so the second-impression path is really exercised before we look.
        pg.evaluate("""() => {
            const first = document.querySelector('.lm[data-card]');
            const ph = document.createElement('div');
            ph.className = 'vn-card-ph';
            ph.setAttribute('data-card', first.getAttribute('data-card'));
            const msg = document.createElement('div');
            msg.className = 'msg assistant'; msg.dataset.sid = first.dataset.sid || 'session-abc';
            msg.appendChild(ph); document.body.appendChild(msg);
            VNLastCard.renderIn(document.body);
            document.querySelectorAll('.lm[data-card]')[1].scrollIntoView();   // on screen, so its timer runs
        }""")
        pg.wait_for_function("() => { const c = document.querySelectorAll('.lm[data-card]'); return c.length === 2 && c[1]._vnImpDone === true; }", timeout=8000)
        assert [e["k"] for e in _flush(pg)] == ["impression"]
    finally:
        pg.close()


def test_scenario_tab_use_no_content_a_switch_and_a_copy_are_counted_a_click_on_the_open_tab_is_not(browser):
    pg = _open(browser, card(freeform="A chat reply."))
    try:
        _wait_impression(pg)
        pg.click('.lm-depth-b[data-depth="short"]')                    # already open: nothing happened
        pg.click('.lm-depth-b[data-depth="freeform"]')
        pg.click(".lm-depth-copy")
        pg.click('.lm-depth-b[data-depth="plain"]')
        sent = _flush(pg)
        assert [(e["k"], e["tab"]) for e in sent] == [("impression", ""), ("tab", "freeform"), ("copy", "freeform"),
                                                      ("tab", "plain")]
        for e in sent:
            assert set(e) == {"k", "tab", "ff", "card", "sid", "ts"}
            assert all(not isinstance(v, str) or len(v) <= 16 for v in e.values())    # no response content can ride along
        assert "A chat reply." not in json.dumps(sent)
        for e in sent:
            tu.clean(e)                                                 # every event the page sends is one the server accepts
    finally:
        pg.close()


def test_scenario_tab_use_no_content_a_card_without_freeform_reports_it_as_such(browser):
    pg = _open(browser, card())
    try:
        sent = _wait_impression(pg)
        assert sent[0]["ff"] is False
    finally:
        pg.close()


def test_scenario_tab_use_no_content_the_info_popups_are_not_the_summary(browser):
    finding = {"what": "A thing", "risk": "A risk", "recommend": "Look", "answer": "Short.",
               "explained": "Plain words " * 20, "full_answer": "Full text."}
    pg = _open(browser, done(finding=finding))
    try:
        _wait_impression(pg)
        assert pg.evaluate("() => document.querySelectorAll('.lm-find-xp .lm-depth-b').length") >= 2
        pg.evaluate("() => document.querySelector('.lm-find-xp .lm-depth-b[data-depth=\"full\"]').click()")
        pg.evaluate("() => document.querySelector('.lm-find-xp .lm-depth-copy').click()")
        assert [e["k"] for e in _flush(pg)] == ["impression"]
    finally:
        pg.close()


def test_scenario_tab_use_no_content_a_failing_transport_never_blocks_a_click_or_a_draw(browser):
    for transport in ("throws", "refused"):
        pg = _open(browser, card(freeform="A chat reply."), transport=transport)
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        try:
            pg.click('.lm-depth-b[data-depth="freeform"]')
            assert pg.locator('.lm-depth-p[data-depth="freeform"]').is_visible()
            pg.click(".lm-depth-copy")
            pg.wait_for_function("() => window.__copied.length === 1")
            pg.evaluate("() => VNLastCard.tabUse._flushForTest()")
            if transport == "refused":      # the beacon said no: the same events go by fetch with keepalive
                pg.wait_for_function("() => window.__fetched.length >= 1")
            pg.evaluate("() => new Promise(r => requestAnimationFrame(() => r()))")   # one frame: any error has been raised
            assert errors == [], (transport, errors)
        finally:
            pg.close()


def test_scenario_tab_use_no_content_a_card_below_the_fold_is_not_an_impression(browser):
    """What makes an impression one: the card is on screen.  The first card (on screen) is the control:
    once its impression has been sent, the observer has long since seen the card below."""
    pg = _open(browser, card(freeform="Top card."), below=card(freeform="Far below the fold."))
    try:
        _wait_impression(pg)
        far = pg.evaluate("() => { const c = document.querySelectorAll('.lm[data-card]')[1]; return [!!c._vnImpT, !!c._vnImpDone]; }")
        assert far == [False, False], "a card nobody scrolled to started or finished counting"
        impressions = [e for e in _flush(pg) if e["k"] == "impression"]
        assert len(impressions) == 1
    finally:
        pg.close()


def test_scenario_tab_use_no_content_a_card_scrolled_away_before_a_second_is_not_an_impression(browser):
    """What makes an impression one: it stays on screen for a second.  The page scrolls away in the
    frame after the card's timer starts, so the dwell is cut short and nothing may be counted."""
    pg = _open(browser, card(freeform="A chat reply."), below=card(freeform="Another card."))
    try:
        started = pg.evaluate("""() => new Promise(done => {
            const c = document.querySelector('.lm[data-card]'), t0 = performance.now();
            (function tick() {
                if (c._vnImpT) { window.scrollTo(0, 3000); done(true); }
                else if (performance.now() - t0 > 4000) done(false);
                else requestAnimationFrame(tick);
            })();
        })""")
        assert started, "the card's one-second timer never started, so there was no dwell to cut short"
        pg.wait_for_function("() => document.querySelector('.lm[data-card]')._vnImpT === 0", timeout=10000)
        assert pg.evaluate("() => !!document.querySelector('.lm[data-card]')._vnImpDone") is False
        assert [e for e in _flush(pg) if e["k"] == "impression"] == []
    finally:
        pg.close()
