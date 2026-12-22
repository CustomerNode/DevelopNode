"""The "Needs you" inbox across projects and the morning brief, in the page.

``src/web/static/js/needs-you-ui.js`` on the REAL ``index.html`` with every
real script in headless Chromium; only the network is faked
(``tests/_fake_app.py``): ``/api/needs-you``, ``/api/brief``,
``/api/brief/seen`` and ``/api/session-hold/`` answer here and record what the
page sent.  The sessions and projects are made up.
"""

from __future__ import annotations

import json
import time

import pytest

from tests._browser import shared_browser_scope
from tests._fake_app import CWD, PROJECT, FakeApp, fake_sessions, init_script

XDIST_SPLITTABLE = True

OTHER = "C--work-ledgerline"
NOW = time.time()


def _item(sid, title, wait_min, *, project=OTHER, pname="Ledgerline", kind="decide", ask="", replies=None):
    return {"session_id": sid, "project": project, "project_name": pname, "title": title,
            "verb": "decide" if kind in ("decide", "approve") else kind, "kind": kind,
            "ask": ask or (title + "?"), "waiting_since": NOW - wait_min * 60,
            "replies": replies or [], "pinned": False}


ITEMS = [
    # Out of order on purpose: the page lists the newest first.
    _item("bbbb0002-aaaa-4aaa-8aaa-000000000002", "Late-fee wording", 180,
          ask="Which late-fee line goes on overdue invoices?",
          replies=[{"key": "A", "label": "Friendly reminder", "reply": "Use the friendly reminder", "recommended": True},
                   {"key": "B", "label": "Firm notice", "reply": "Use the firm notice", "recommended": False}]),
    _item("bbbb0001-aaaa-4aaa-8aaa-000000000001", "Invoice numbering", 1560,
          ask="Restart invoice numbers each year, or keep one running count?",
          replies=[{"key": "A", "label": "Keep one running count", "reply": "Keep one running count", "recommended": True},
                   {"key": "B", "label": "Restart each year", "reply": "Restart each year", "recommended": False}]),
    _item("bbbb0003-aaaa-4aaa-8aaa-000000000003", "Route export speed", 120, project=PROJECT,
          pname="Test proj", kind="review", ask="A 500-stop export now takes 6 seconds, down from 41."),
]
ORDER = ["Route export speed", "Late-fee wording", "Invoice numbering"]        # newest first
OLDEST = ORDER[::-1]


@pytest.fixture(scope="module")
def browser():
    with shared_browser_scope() as b:
        yield b


class _Server:
    def __init__(self, items, brief=None):
        self.items = list(items)
        self.brief = brief
        self.seen_posts = 0
        self.brief_gets = 0
        self.holds = []

    def routes(self):
        def needs(_req):
            return 200, {"ok": True, "items": self.items, "total": len(self.items)}

        def seen(_req):
            self.seen_posts += 1
            return 200, {"ok": True, "seen": time.time()}

        def brief(_req):
            self.brief_gets += 1
            return (200, self.brief) if self.brief else (404, {"error": "absent"})

        def hold(req):
            self.holds.append((req.url.split("/api/session-hold/")[1], json.loads(req.post_data or "{}")))
            return 200, {"ok": True}

        def session(req):
            sid = req.url.split("/api/session/")[1].split("?")[0]
            return 200, {"id": sid, "display_title": "Session", "messages": []}

        # The brief's "seen" route before the brief's own: routes match by prefix.
        return {"/api/needs-you": needs, "/api/brief/seen": seen, "/api/brief": brief,
                "/api/session-hold/": hold, "/api/session/": session}


def _app(browser, server, *, phone=False, brief_ok=False, extra=""):
    opt_in = "localStorage.setItem('vnBriefAutomation', '1');" if brief_ok else ""
    vp = {"width": 390, "height": 760} if phone else {"width": 1400, "height": 900}
    app = FakeApp(browser, fake_sessions(3), init=init_script("sessions", "grid", opt_in + extra),
                  extra_routes=server.routes(), viewport=vp, clock=True)
    app.advance(3000)          # the inbox's first, lazy read of the queue
    return app


def _badge(app):
    return app.eval("""() => { const b = document.getElementById('vn-inbox-btn');
      const d = b && b.querySelector('.vni-bdg');
      const r = document.getElementById('vn-inbox-row');
      return {btn: !!b && b.getClientRects().length > 0, has: !!b && b.classList.contains('has'),
              badge: d && !d.hidden ? d.textContent : null,
              row: r && !r.hidden && r.getClientRects().length ? r.textContent : null}; }""")


@pytest.mark.parametrize("phone", [False, True])
def test_the_button_and_the_row_show_the_count(browser, phone):
    server = _Server(ITEMS)
    app = _app(browser, server, phone=phone)
    try:
        got = _badge(app)
        assert got["btn"] or phone, got            # on a phone the session list hides the top bar
        assert got["has"] and got["badge"] == "3", got
        # The row is the phone's: on a computer the button says the same, always in view.
        if phone:
            assert got["row"] and "Needs you · 3" in got["row"], got
        else:
            assert got["row"] is None, got
        # Nothing waits: the button stays, quiet, with no count; the row goes.
        server.items = []
        app.eval("() => VNInbox.refresh()")
        app.advance(200)
        got = _badge(app)
        assert got["badge"] is None and not got["has"], got
        assert got["row"] is None, got
        assert app.eval("() => !!document.getElementById('vn-inbox-btn')")
        assert not app.errors, app.errors
    finally:
        app.close()


def test_the_inbox_opens_lists_newest_first_and_closes_back_to_its_button(browser):
    app = _app(browser, _Server(ITEMS))
    try:
        app.eval("() => document.getElementById('vn-inbox-btn').focus()")
        app.page.click("#vn-inbox-btn")
        app.advance(300)
        got = app.eval("""() => ({open: !document.getElementById('vn-inbox').hidden,
          rows: [...document.querySelectorAll('#vn-inbox .vni-row .vni-t')].map(x => x.textContent),
          on: document.querySelector('#vn-inbox .vni-row.on .vni-t').textContent,
          title: document.querySelector('#vn-inbox .vni-card .lm-title').textContent,
          sub: document.querySelector('#vn-inbox .vni-sub').textContent})""")
        assert got["open"], got
        assert got["rows"] == ORDER, got
        assert got["on"] == "Route export speed" and got["title"] == "Route export speed", got
        assert got["sub"] == "3 across 2 projects", got
        app.page.keyboard.press("Escape")
        app.advance(100)
        assert app.eval("() => document.getElementById('vn-inbox').hidden")
        assert app.eval("() => document.activeElement && document.activeElement.id") == "vn-inbox-btn"
        # The close button closes it too.
        app.page.click("#vn-inbox-btn")
        app.advance(200)
        assert not app.eval("() => document.getElementById('vn-inbox').hidden")
        app.page.click("#vn-inbox .vni-x")
        app.advance(100)
        assert app.eval("() => document.getElementById('vn-inbox').hidden")
        assert app.eval("() => document.activeElement && document.activeElement.id") == "vn-inbox-btn"
        assert not app.errors, app.errors
    finally:
        app.close()


def test_on_a_phone_the_row_opens_the_inbox(browser):
    app = _app(browser, _Server(ITEMS), phone=True)
    try:
        app.page.click("#vn-inbox-row")
        app.advance(200)
        assert not app.eval("() => document.getElementById('vn-inbox').hidden")
        app.page.click("#vn-inbox .vni-x")
        app.advance(100)
        assert app.eval("() => document.activeElement && document.activeElement.id") == "vn-inbox-row"
        assert not app.errors, app.errors
    finally:
        app.close()


def test_an_answer_goes_to_that_session_and_the_item_leaves(browser):
    app = _app(browser, _Server(ITEMS))
    sid = ITEMS[1]["session_id"]        # Invoice numbering, in another project
    try:
        app.eval("() => localStorage.setItem('vnInboxOrder', 'oldest')")
        app.eval("(sid) => VNInbox.open(sid)", sid)
        app.advance(200)
        app.eval("() => { window.__emits.length = 0; }")
        app.page.click("#vn-inbox .vni-card .lm-row.reply:nth-child(2)")
        app.advance(200)
        sent = app.eval("""() => window.__emits.filter(e => e[0] === 'send_message' || e[0] === 'start_session')
          .map(e => [e[0], e[1].session_id, e[1].text || e[1].prompt])""")
        assert sent, "nothing was sent"
        ev, to, text = sent[0]
        assert ev == "send_message" and to == sid, sent
        assert text.endswith("Restart each year"), text
        assert "sent by a summary button" in text, "not marked as a card tap: " + text
        got = app.eval("""() => ({rows: [...document.querySelectorAll('#vn-inbox .vni-row .vni-t')].map(x => x.textContent),
          on: document.querySelector('#vn-inbox .vni-row.on .vni-t').textContent,
          said: (document.querySelector('#vn-inbox .vni-said') || {}).textContent || '',
          badge: document.querySelector('#vn-inbox-btn .vni-bdg').textContent})""")
        assert got["rows"] == OLDEST[1:], got
        assert got["on"] == "Late-fee wording", got
        assert "Invoice numbering" in got["said"], got
        assert got["badge"] == "2", got
        # A later read of the queue that still lists it (the session has not
        # started yet) does not bring it back.
        app.eval("() => VNInbox.refresh()")
        app.advance(200)
        assert app.eval("() => VNInbox.count()") == 2
        assert not app.errors, app.errors
    finally:
        app.close()


def test_standby_is_saved_in_the_sessions_own_project(browser):
    server = _Server(ITEMS)
    app = _app(browser, server)
    try:
        app.eval("(sid) => VNInbox.open(sid)", ITEMS[1]["session_id"])
        app.advance(200)
        app.page.click("#vn-inbox .vni-chip.vni-sb")
        app.advance(300)
        assert server.holds == [(ITEMS[1]["session_id"], {"state": "standby", "project": OTHER})], server.holds
        assert app.eval("() => VNInbox.count()") == 2
        assert not app.errors, app.errors
    finally:
        app.close()


def _brief(last_seen_h, finished=2, needs=1):
    top = dict(ITEMS[1])
    return {"ok": True, "device": "Test", "last_seen": NOW - last_seen_h * 3600, "since": NOW - last_seen_h * 3600,
            "until": NOW, "finished": [{"session_id": "f1", "project": OTHER, "project_name": "Ledgerline",
                                        "title": "Bank feed retry", "headline": "", "at": NOW - 3600}][:finished],
            "needs_you": {"total": needs, "top": [top][:needs]}, "working": [],
            "spend": {"week_used": 0.37, "units": {}}, "ledger": {"available": False},
            "counts": {"finished": finished, "needs_you": needs, "working": 3, "standby": 0}}


def test_the_brief_shows_once_after_six_hours_away(browser):
    server = _Server(ITEMS, _brief(9))
    app = _app(browser, server, brief_ok=True)
    try:
        got = app.eval("""() => { const s = document.getElementById('vn-brief');
          return s && {text: s.innerText, top: (s.querySelector('.vnb-top .q') || {}).textContent}; }""")
        assert got, "no brief after a 9 hour gap"
        assert "need you" in got["text"] and "still working" in got["text"], got
        assert "Week 37% used" in got["text"].replace("\n", " "), got
        assert "$" not in got["text"], "a spend number the brief did not return"
        assert got["top"] == ITEMS[1]["ask"], got
        assert server.seen_posts >= 1
        # Start with what needs you opens the inbox.
        app.page.click("#vn-brief .vnb-go")
        app.advance(200)
        assert not app.eval("() => !!document.getElementById('vn-brief')")
        assert not app.eval("() => document.getElementById('vn-inbox').hidden")
        # The next open is not after a gap: no brief, and the server is not even asked.
        gets = server.brief_gets
        app.page.reload(wait_until="domcontentloaded")
        app.page.wait_for_function("document.querySelector('#workforce-grid .wf-card')", timeout=20000)
        app.advance(3000)
        assert not app.eval("() => !!document.getElementById('vn-brief')")
        assert server.brief_gets == gets
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.parametrize("case", ["nothing happened", "not away", "first open here", "automation"])
def test_the_brief_stays_away(browser, case):
    brief = {"nothing happened": _brief(9, finished=0, needs=0), "not away": _brief(2),
             "first open here": dict(_brief(9), last_seen=None), "automation": _brief(9)}[case]
    server = _Server(ITEMS, brief)
    app = _app(browser, server, brief_ok=case != "automation")
    try:
        assert not app.eval("() => !!document.getElementById('vn-brief')"), case
        if case == "automation":
            # A browser run by automation never reads the brief or records an open.
            assert server.brief_gets == 0 and server.seen_posts == 0
        assert not app.errors, app.errors
    finally:
        app.close()


OVERLAP = """() => {
  const box = el => el && el.getClientRects().length ? el.getBoundingClientRect() : null;
  const hit = (a, b) => a && b && a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;
  const mine = ['vn-inbox-btn', 'vn-inbox-row'].map(id => box(document.getElementById(id))).filter(Boolean);
  const btns = ['live-image-btn', 'live-voice-btn', 'live-send-btn'].map(id => box(document.getElementById(id))).filter(Boolean);
  return {btns: btns.length, hits: mine.some(m => btns.some(b => hit(m, b)))};
}"""


@pytest.mark.parametrize("phone", [False, True])
def test_nothing_covers_the_composer_buttons(browser, phone):
    app = _app(browser, _Server(ITEMS), phone=phone)
    sid = fake_sessions(3)[0]["id"]
    try:
        app.push("session_state", {"session_id": sid, "state": "idle", "cwd": CWD})
        app.eval(f"() => openInGUI('{sid}')")
        app.page.wait_for_function(f"typeof liveSessionId !== 'undefined' && liveSessionId === '{sid}'", timeout=10000)
        app.advance(600)
        got = app.eval(OVERLAP)
        assert got["btns"] >= 1, got
        assert not got["hits"], got
        assert not app.errors, app.errors
    finally:
        app.close()


def test_the_arrow_flips_the_order_and_this_device_keeps_it(browser):
    app = _app(browser, _Server(ITEMS))
    try:
        app.eval("() => VNInbox.open()")
        app.advance(200)
        rows = "() => [...document.querySelectorAll('#vn-inbox .vni-row .vni-t')].map(x => x.textContent)"
        label = "() => document.querySelector('#vn-inbox .vni-ord').textContent"
        assert app.eval(rows) == ORDER
        assert app.eval(label) == "Newest first"
        app.page.click("#vn-inbox .vni-ord")
        app.advance(100)
        assert app.eval(rows) == OLDEST
        assert app.eval(label) == "Oldest first"
        assert app.eval("() => localStorage.getItem('vnInboxOrder')") == "oldest"
        # Closed and opened again, and after a new read of the queue: still oldest first.
        app.page.keyboard.press("Escape")
        app.advance(100)
        app.eval("() => VNInbox.open()")
        app.advance(300)
        assert app.eval(rows) == OLDEST
        # Back to newest first.
        app.page.click("#vn-inbox .vni-ord")
        app.advance(100)
        assert app.eval(rows) == ORDER
        assert app.eval("() => localStorage.getItem('vnInboxOrder')") is None
        assert not app.errors, app.errors
    finally:
        app.close()


def test_the_arrow_hides_with_fewer_than_two_waiting(browser):
    app = _app(browser, _Server(ITEMS[:1]))
    try:
        app.eval("() => VNInbox.open()")
        app.advance(200)
        assert app.eval("() => document.querySelector('#vn-inbox .vni-ord').hidden")
    finally:
        app.close()


def _older_server(feed):
    """A running server from before /api/needs-you: that route is a 404."""
    routes = _Server([]).routes()
    routes["/api/needs-you"] = lambda _req: (404, {"error": "absent"})
    routes["/api/feed"] = feed
    return type("Older", (), {"routes": lambda self: routes})()


PANEL = "() => document.querySelector('#vn-inbox .vni-body').innerText"


def test_a_server_without_the_queue_still_lists_what_waits(browser):
    # After an Update the page is newer than the running server until it
    # restarts; a missing route must not read as "Nothing needs you".
    def feed(_req):
        return 200, {"items": [
            {"session_id": "bbbb0009-aaaa-4aaa-8aaa-000000000009", "name": "Export totals", "verb": "decide",
             "group": "needs", "line": "Round totals to cents?", "ts": NOW - 600,
             "card": {"type": "needs_you", "needs": {"kind": "approve", "replies": [
                 {"key": "A", "label": "Round them", "reply": "Round them", "recommended": True}]}}},
            {"session_id": "bbbb0010-aaaa-4aaa-8aaa-000000000010", "name": "Busy one", "verb": "working",
             "group": "working", "ts": NOW, "card": None}]}

    app = _app(browser, _older_server(feed))
    try:
        # The older-server path chains three requests (/api/needs-you's 404, /api/projects, then each
        # /api/feed): real network, which the page clock does not drive, so wait for the badge to be drawn.
        app.page.wait_for_function("() => { const d = document.querySelector('#vn-inbox-btn .vni-bdg');"
                                   " return !!d && !d.hidden; }", timeout=10000)
        assert _badge(app)["badge"] == "1"
        app.eval("() => VNInbox.open()")
        app.advance(200)
        text = app.eval(PANEL)
        assert "Export totals" in text and "Round totals to cents?" in text and "Round them" in text, text
        assert "Busy one" not in text and "Nothing needs you" not in text, text
        assert not app.errors, app.errors
    finally:
        app.close()


def test_a_read_that_failed_never_says_nothing_needs_you(browser):
    app = _app(browser, _older_server(lambda _req: (500, {"error": "down"})))
    try:
        app.eval("() => VNInbox.open()")
        app.advance(200)
        text = app.eval(PANEL)
        assert "Couldn\u2019t check your sessions" in text and "Nothing needs you" not in text, text
    finally:
        app.close()
