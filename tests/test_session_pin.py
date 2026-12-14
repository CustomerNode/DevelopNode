"""Pinned sessions: a pinned session stays first in the sidebar whatever the sort.

Server: ``src/web/session_pins.py`` and ``POST /api/session-pin/<sid>`` (kept per
project, listed as ``pinned: true``, broadcast as ``session_pin``).
Browser: ``src/web/static/js/sessions.js`` (``_pinnedFirst``, ``_pinButtonHtml``,
``toggleSessionPin``, the right-click item), ``workforce.js`` (the card),
``socket.js`` (the broadcast) and the ``.vn-pin`` rules in ``style.css``,
against the real page in headless Chromium (``tests/_fake_app.py``).
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone

import pytest

from tests._browser import shared_browser_scope
from tests._fake_app import ANIMATIONS_DONE, PROJECT, FakeApp, fake_sessions, init_script

XDIST_SPLITTABLE = True


# ── Server ─────────────────────────────────────────────────────────────────

def _line(kind, text, ts, sid):
    return json.dumps({"type": kind, "message": {"role": kind, "content": text}, "timestamp": ts, "sessionId": sid})


def _iso(minutes_ago: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat()


@pytest.fixture()
def proj(tmp_path, monkeypatch):
    root = tmp_path / "projects"
    root.mkdir()
    import web.config as cfg
    import web.routes.sessions_api as sa
    import web.sessions as sess
    monkeypatch.setattr(cfg, "_CLAUDE_PROJECTS", root)
    monkeypatch.setattr(sa, "_CLAUDE_PROJECTS", root)
    cfg._summary_cache.clear()
    cfg._summary_cache_index.clear()
    sess._orphan_cache.clear()
    name = "C--Users-test-pin"
    (root / name).mkdir()
    for sid in ("deck", "other"):
        (root / name / f"{sid}.jsonl").write_text(
            _line("user", "Make the deck", _iso(30), sid) + "\n" + _line("assistant", "Done.", _iso(29), sid) + "\n",
            encoding="utf-8")
    return root / name


@pytest.fixture()
def client():
    from web import create_app
    return create_app(testing=True).test_client()


def _list(client, proj):
    return {s["id"]: s for s in client.get(f"/api/sessions?project={proj.name}").get_json()}


def test_no_pins_lists_exactly_as_before(client, proj):
    rows = _list(client, proj)
    assert "pinned" not in rows["deck"] and "pinned" not in rows["other"]
    assert not (proj / "_session_pins.json").exists()


def test_a_pin_is_kept_listed_and_cleared(client, proj):
    r = client.post("/api/session-pin/deck", json={"pinned": True, "project": proj.name})
    assert r.status_code == 200 and r.get_json() == {"ok": True, "pinned": True, "rank": 0}
    rows = _list(client, proj)
    assert rows["deck"]["pinned"] is True and rows["deck"]["pin_rank"] == 0
    assert "pinned" not in rows["other"] and "pin_rank" not in rows["other"]
    client.post("/api/session-pin/deck", json={"pinned": False, "project": proj.name})
    assert "pinned" not in _list(client, proj)["deck"]


def test_a_pin_outlives_new_messages(client, proj):
    """Unlike Standby, a pin stays until it is unpinned."""
    client.post("/api/session-pin/deck", json={"pinned": True, "project": proj.name})
    with open(proj / "deck.jsonl", "a", encoding="utf-8") as f:
        f.write(_line("user", "one more thing", _iso(0), "deck") + "\n")
    assert _list(client, proj)["deck"]["pinned"] is True


def test_the_route_refuses_bad_input(client, proj):
    assert client.post("/api/session-pin/deck", json={"pinned": "yes", "project": proj.name}).status_code == 400
    assert client.post("/api/session-pin/deck", json={"project": proj.name}).status_code == 400
    assert client.post("/api/session-pin/a..b", json={"pinned": True, "project": proj.name}).status_code == 400
    assert client.post("/api/session-pin/deck", json={"pinned": True, "project": "../x"}).status_code == 400


def test_a_pin_is_broadcast(client, proj, monkeypatch):
    import web as appmod
    sent = []
    monkeypatch.setattr(appmod.socketio, "emit", lambda ev, data=None, **kw: sent.append((ev, data)))
    client.post("/api/session-pin/deck", json={"pinned": True, "project": proj.name})
    assert sent == [("session_pin", {"session_id": "deck", "pinned": True, "rank": 0, "project": proj.name})]
    client.post("/api/session-pin-order", json={"order": ["deck"], "project": proj.name})
    assert sent[-1] == ("session_pin_order", {"order": ["deck"], "project": proj.name})


def test_marking_a_session_done_unpins_it(client, proj, monkeypatch):
    """Done leaves the pinned group; Standby does not."""
    import web as appmod
    sent = []
    monkeypatch.setattr(appmod.socketio, "emit", lambda ev, data=None, **kw: sent.append((ev, data)))
    for sid in ("deck", "other"):
        client.post(f"/api/session-pin/{sid}", json={"pinned": True, "project": proj.name})
    client.post("/api/session-hold/other", json={"state": "standby", "project": proj.name})
    assert _list(client, proj)["other"]["pinned"] is True
    sent.clear()
    client.post("/api/session-hold/deck", json={"state": "done", "project": proj.name})
    rows = _list(client, proj)
    assert "pinned" not in rows["deck"] and rows["other"]["pinned"] is True
    assert ("session_pin", {"session_id": "deck", "pinned": False, "rank": None, "project": proj.name}) in sent
    # Done on an unpinned session sends no pin event.
    sent.clear()
    client.post("/api/session-hold/deck", json={"state": "done", "project": proj.name})
    assert not [e for e, _ in sent if e == "session_pin"]


def test_a_new_pin_goes_to_the_top_and_a_drag_order_is_kept(client, proj):
    for sid in ("deck", "other"):
        client.post(f"/api/session-pin/{sid}", json={"pinned": True, "project": proj.name})
    rows = _list(client, proj)
    assert rows["other"]["pin_rank"] < rows["deck"]["pin_rank"]      # newest pin on top
    r = client.post("/api/session-pin-order", json={"order": ["deck", "other", "nope"], "project": proj.name})
    assert r.status_code == 200 and r.get_json()["order"] == ["deck", "other"]   # unpinned ids skipped
    rows = _list(client, proj)
    assert (rows["deck"]["pin_rank"], rows["other"]["pin_rank"]) == (0, 1)
    # Re-pinning a pinned session keeps its place.
    client.post("/api/session-pin/other", json={"pinned": True, "project": proj.name})
    assert _list(client, proj)["other"]["pin_rank"] == 1


def test_the_order_route_refuses_bad_input(client, proj):
    bad = [{"order": "deck"}, {"order": []}, {"order": [1]}, {"order": ["a/b"]}, {"order": ["a..b"]}]
    for body in bad:
        assert client.post("/api/session-pin-order", json={**body, "project": proj.name}).status_code == 400, body
    assert client.post("/api/session-pin-order", json={"order": ["deck"], "project": "..\\x"}).status_code == 400


def test_a_drag_order_finds_a_pin_under_its_launch_id(proj):
    from web import session_pins
    session_pins.set_pin(proj, "launch", True)
    session_pins.set_pin(proj, "deck", True)
    assert session_pins.set_order(proj, ["shown", "deck"], {"launch": "shown"}) == ["shown", "deck"]
    pins = session_pins.load(proj)
    assert (pins["launch"]["rank"], pins["deck"]["rank"]) == (0, 1)


def test_a_pin_follows_a_renamed_id_and_unpins_under_it(client, proj, monkeypatch):
    """Pinned under the launch id during the first turn, listed under the
    CLI's id later; unpinning under the new id must not leave the old pin
    to be found through the alias."""
    import web.routes.sessions_api as sa
    client.post("/api/session-pin/deck", json={"pinned": True, "project": proj.name})
    monkeypatch.setattr(sa, "_load_remaps_cached", lambda project="": {"deck": {"new_id": "deck-new"}})
    rows = _list(client, proj)
    assert rows["deck-new"]["pinned"] is True
    client.post("/api/session-pin/deck-new", json={"pinned": False, "project": proj.name})
    assert "pinned" not in _list(client, proj)["deck-new"]
    assert json.loads((proj / "_session_pins.json").read_text(encoding="utf-8")) == {}


def test_old_pins_of_gone_sessions_are_forgotten(proj):
    from web import session_pins
    (proj / "_session_pins.json").write_text(json.dumps({
        "gone-old": {"set": time.time() - 100 * 86400},
        "gone-new": {"set": time.time()},
        "deck": {"set": time.time() - 100 * 86400},
    }), encoding="utf-8")
    session_pins.set_pin(proj, "other", True)
    assert set(session_pins.load(proj)) == {"gone-new", "deck", "other"}


# ── Browser: the real page ─────────────────────────────────────────────────

@pytest.fixture(scope="module")
def browser():
    with shared_browser_scope() as b:
        yield b


def _sessions(pinned_index=None):
    rows = fake_sessions(6, base_ts=int(time.time()))
    for s in rows:
        s["hold"] = "done"
    if pinned_index is not None:
        rows[pinned_index]["pinned"] = True
    return rows


def _ids(rows):
    return [r["id"] for r in rows]


CARD_ORDER = "() => [...document.querySelectorAll('#workforce-grid .wf-card')].map(c => c.dataset.sid)"
ROW_ORDER = "() => [...document.querySelectorAll('#session-list .session-item')].map(c => c.dataset.sid)"
# The boot splash never lifts in this harness, and the health checks' blocker
# shows (no server answers its probe); both would take a real pointer click.
NO_SPLASH = "() => { for (const id of ['vn-splash', 'health-blocker']) { const s = document.getElementById(id); if (s) s.remove(); } }"


def _pin_route(log, status=200):
    def handler(req):
        log.append(json.loads(req.post_data or "{}"))
        return status, ({"ok": True} if status == 200 else {"error": "nope"})
    return {"/api/session-pin/": handler}


@pytest.mark.slow
def test_marking_a_pinned_session_done_unpins_it_on_screen(browser):
    rows = _sessions(pinned_index=2)
    for s in rows:
        s.pop("hold", None)
    ids = _ids(rows)
    posts = []
    routes = _pin_route(posts)
    routes["/api/session-hold/"] = lambda req: (200, {"ok": True})
    app = FakeApp(browser, rows, extra_routes=routes, clock=True)
    try:
        assert app.eval(CARD_ORDER)[0] == ids[2]
        app.eval("(id) => SessionVerb.setHold(id, 'done')", ids[2])
        app.page.wait_for_function("(id) => !isSessionPinned(id)", arg=ids[2])
        assert posts and posts[-1]["pinned"] is False
        assert app.eval("() => document.querySelectorAll('.wf-card .vn-pin.on').length") == 0
        # Standby keeps a pin.
        app.eval("(id) => toggleSessionPin(id)", ids[4])
        app.eval("(id) => SessionVerb.setHold(id, 'standby')", ids[4])
        assert app.eval("(id) => isSessionPinned(id)", ids[4])
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
def test_a_pinned_session_comes_first_in_cards_and_list_under_every_sort(browser):
    rows = _sessions(pinned_index=4)
    ids = _ids(rows)
    for sort in ("recent", "status", "name"):
        extra = "localStorage.setItem('wfSort', %r); localStorage.setItem('sortMode', %r);" % (
            sort, "date" if sort == "recent" else sort)
        app = FakeApp(browser, rows, init=init_script(extra=extra), clock=True)
        try:
            order = app.eval(CARD_ORDER)
            assert order[0] == ids[4], (sort, order)
            assert app.eval("(id) => !!document.querySelector(`.wf-card[data-sid='${id}'].is-pinned .vn-pin.on`)", ids[4])
            assert app.eval("() => document.querySelectorAll('.wf-card .vn-pin.on').length") == 1
            assert not app.errors, app.errors
        finally:
            app.close()
    app = FakeApp(browser, rows, init=init_script(display_mode="list"), clock=True)
    try:
        order = app.eval(ROW_ORDER)
        assert order[0] == ids[4] and order[1:] == [i for i in ids if i != ids[4]], order
        assert app.eval("(id) => !!document.querySelector(`.session-item[data-sid='${id}'].is-pinned .vn-pin.on`)", ids[4])
    finally:
        app.close()


@pytest.mark.slow
def test_the_pin_on_a_card_pins_and_unpins_without_opening_it(browser):
    rows = _sessions()
    ids = _ids(rows)
    posts = []
    app = FakeApp(browser, rows, extra_routes=_pin_route(posts), clock=True)
    try:
        app.eval(NO_SPLASH)
        card = f".wf-card[data-sid='{ids[3]}']"
        pin = card + " .vn-pin"
        rest = f".wf-card[data-sid='{ids[5]}'] .vn-pin"
        op = "(s) => +getComputedStyle(document.querySelector(s)).opacity"
        assert app.eval(op, pin) == 0                      # nothing at rest
        app.page.hover(card)
        app.page.wait_for_function(f"({op})({json.dumps(pin)}) > 0.3", timeout=2000)   # faint grey on hover
        assert app.eval(op, rest) == 0
        app.page.click(pin)
        app.page.wait_for_function(f"({CARD_ORDER})()[0] === {json.dumps(ids[3])}", timeout=3000)
        # The card moves at once; the save follows, so wait for it to land.
        assert _wait_posts(app, posts, 1) == [{"pinned": True, "project": PROJECT}]
        app.page.mouse.move(2, 2)
        pinned = app.eval("(s) => { const c = getComputedStyle(document.querySelector(s));"
                          " return [c.opacity, c.color, getComputedStyle(document.documentElement).getPropertyValue('--accent')]; }", pin)
        assert float(pinned[0]) == 1
        app.advance(500)   # past singleOrDouble's double-click window: the session was not opened
        assert app.eval("() => typeof activeId === 'undefined' ? null : activeId") in (None, "")
        assert "chat=" not in app.page.url
        app.page.hover(card)
        app.page.click(pin)
        app.page.wait_for_function(f"({CARD_ORDER})()[0] === {json.dumps(ids[0])}", timeout=3000)
        assert app.eval(CARD_ORDER) == ids
        assert _wait_posts(app, posts, 2)[-1] == {"pinned": False, "project": PROJECT}
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
def test_a_pinned_pin_is_one_colour_with_no_dot(browser):
    # Every pinned pin is one colour whatever the session's status (white in
    # dark theme, the colour of Send's arrow; the Send colour in light; the
    # slate ink of hairline.css in the hairline finish's light theme) and
    # draws no dot behind it, on cards and list rows alike.  The theme follows
    # the time of day by default, so either branch can run.
    rows = _sessions(pinned_index=2)
    rows[3]["pinned"] = True
    rows[2]["hold"] = "standby"
    look = ("(s) => { const e = document.querySelector(s), c = getComputedStyle(e);"
            " return [c.color, c.backgroundColor]; }")
    send = ("() => { if (document.documentElement.dataset.theme !== 'light') return 'rgb(255, 255, 255)';"
            " if (document.documentElement.dataset.finish === 'hairline') return 'rgb(40, 48, 64)';"
            " const p = document.createElement('i'); p.style.color = 'var(--accent)';"
            " document.body.appendChild(p); const c = getComputedStyle(p).color; p.remove(); return c; }")
    for mode, sel in (("cards", ".wf-card[data-sid='{}'] .vn-pin.on"),
                      ("list", ".session-item[data-sid='{}'] .vn-pin.on")):
        init = init_script(display_mode="list") if mode == "list" else None
        app = FakeApp(browser, rows, **({"init": init} if init else {}), clock=True)
        try:
            accent = app.eval(send)
            for row in (rows[2], rows[3]):
                color, bg = app.eval(look, sel.format(row["id"]))
                assert color == accent, (mode, color, accent)
                assert bg == "rgba(0, 0, 0, 0)", (mode, bg)
            assert not app.errors, app.errors
        finally:
            app.close()


@pytest.mark.slow
def test_right_click_menu_pins_and_unpins(browser):
    rows = _sessions()
    ids = _ids(rows)
    posts = []
    app = FakeApp(browser, rows, extra_routes=_pin_route(posts), clock=True)
    try:
        app.eval(NO_SPLASH)
        card = f".wf-card[data-sid='{ids[2]}']"
        items = "() => [...document.querySelectorAll('.session-ctx-menu .ws-ctx-item')].map(e => e.textContent.trim())"
        app.page.click(card, button="right")
        labels = app.eval(items)
        assert "Pin to top" in labels and labels.index("Pin to top") == labels.index("Rename") + 1, labels
        app.page.click(".session-ctx-menu .ws-ctx-item:has-text('Pin to top')")
        app.page.wait_for_function(f"({CARD_ORDER})()[0] === {json.dumps(ids[2])}", timeout=3000)
        assert posts == [{"pinned": True, "project": PROJECT}]
        app.page.click(card, button="right")
        assert "Unpin" in app.eval(items) and "Pin to top" not in app.eval(items)
        app.page.click(".session-ctx-menu .ws-ctx-item:has-text('Unpin')")
        app.page.wait_for_function(f"({CARD_ORDER})()[0] === {json.dumps(ids[0])}", timeout=3000)
        assert posts[-1] == {"pinned": False, "project": PROJECT}
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
def test_a_pin_from_another_device_resorts_this_sidebar(browser):
    rows = _sessions()
    ids = _ids(rows)
    app = FakeApp(browser, rows, clock=True)
    try:
        app.push("session_pin", {"session_id": ids[5], "pinned": True, "project": PROJECT})
        app.page.wait_for_function(f"({CARD_ORDER})()[0] === {json.dumps(ids[5])}", timeout=3000)
        app.push("session_pin", {"session_id": ids[5], "pinned": False, "project": PROJECT})
        app.page.wait_for_function(f"({CARD_ORDER})()[5] === {json.dumps(ids[5])}", timeout=3000)
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
def test_a_pin_the_server_did_not_keep_is_taken_back(browser):
    rows = _sessions()
    ids = _ids(rows)
    posts = []
    app = FakeApp(browser, rows, extra_routes=_pin_route(posts, status=500), clock=True)
    try:
        app.eval("(id) => { toggleSessionPin(id); }", ids[4])   # not awaited: the save is still out
        assert app.eval(CARD_ORDER)[0] == ids[4]          # at once
        _wait_posts(app, posts, 1)
        app.advance(_RETRY_MS)
        app.page.wait_for_function(f"({CARD_ORDER})()[4] === {json.dumps(ids[4])}", timeout=5000)
        assert len(posts) == 2                              # one retry
        assert "pin" in app.eval("() => document.getElementById('toast').textContent").lower()
    finally:
        app.close()


def _ranked(ranks: dict):
    """Six Done sessions; ``ranks`` maps an index to a saved pin place."""
    rows = _sessions()
    for i, r in ranks.items():
        rows[i]["pinned"] = True
        rows[i]["pin_rank"] = r
    return rows


def _order_route(log, status=200):
    def handler(req):
        log.append(json.loads(req.post_data or "{}"))
        return status, ({"ok": True} if status == 200 else {"error": "nope"})
    return {"/api/session-pin-order": handler}


_RETRY_MS = 1500   # _PIN_RETRY_MS, sessions.js


def _center(page, sel):
    b = page.locator(sel).bounding_box()
    return b["x"] + b["width"] / 2, b["y"] + b["height"] / 2


def _lift(page, sel):
    """Press on `sel` and move a little: the drag has started, nothing moved."""
    x, y = _center(page, sel)
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + 8, y + 4, steps=3)


def _over(page, sel, steps=14):
    """Move the held mouse to the middle of `sel`, then let the slide finish."""
    x, y = _center(page, sel)
    page.mouse.move(x, y, steps=steps)
    page.wait_for_function(ANIMATIONS_DONE, timeout=3000)
    return x, y


SETTLED = "() => !document.querySelector('.vn-pin-lifted, .vn-pin-settling') && !document.body.classList.contains('vn-pin-dragging')"


def _wait_posts(app, posts, n, timeout=3.0):
    """The save goes out as the card settles; give the request time to land."""
    end = time.time() + timeout
    while len(posts) < n and time.time() < end:
        app.page.wait_for_timeout(50)
    return posts


@pytest.mark.slow
def test_pinned_sessions_follow_their_saved_order(browser):
    rows = _ranked({1: 1, 4: 0})
    ids = _ids(rows)
    app = FakeApp(browser, rows, clock=True)
    try:
        assert app.eval(CARD_ORDER)[:3] == [ids[4], ids[1], ids[0]]
        drag = app.eval("() => [...document.querySelectorAll('#workforce-grid .wf-card')].map(c => c.hasAttribute('data-pin-drag'))")
        assert drag[:2] == [True, True] and not any(drag[2:]), drag   # only pinned ones move
        # No browser drag: the card itself follows the mouse.
        assert app.eval("() => document.querySelectorAll('[draggable=true]').length") == 0
    finally:
        app.close()


@pytest.mark.slow
def test_pinned_cards_reorder_live_while_dragging_and_save_on_release(browser):
    """The cards reorder live as the dragged one moves, like iOS."""
    rows = _ranked({1: 0, 3: 1, 5: 2})
    ids = _ids(rows)
    posts = []
    app = FakeApp(browser, rows, extra_routes=_order_route(posts), clock=True)
    try:
        app.eval(NO_SPLASH)
        assert app.eval(CARD_ORDER)[:3] == [ids[1], ids[3], ids[5]]
        _lift(app.page, f".wf-card[data-sid='{ids[5]}']")
        assert app.eval("(id) => document.querySelector(`.wf-card[data-sid='${id}']`).classList.contains('vn-pin-lifted')", ids[5])
        mouse = _over(app.page, f".wf-card[data-sid='{ids[1]}']")
        # Mouse still down: the others already moved out of its way.
        assert app.eval(CARD_ORDER)[:4] == [ids[5], ids[1], ids[3], ids[0]]
        assert posts == []
        # The lifted card stays under the mouse (it was picked up by its middle).
        lifted = app.eval("(id) => { const r = document.querySelector(`.wf-card[data-sid='${id}']`).getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; }", ids[5])
        assert abs(lifted[0] - mouse[0]) < 3 and abs(lifted[1] - mouse[1]) < 3, (lifted, mouse)
        assert not app.eval("() => !!document.querySelector('.session-ctx-menu')")   # no press-and-hold menu
        app.page.mouse.up()
        app.page.wait_for_function(SETTLED, timeout=3000)
        assert _wait_posts(app, posts, 1) == [{"order": [ids[5], ids[1], ids[3]], "project": PROJECT}]
        assert app.eval(CARD_ORDER)[:4] == [ids[5], ids[1], ids[3], ids[0]]
        app.advance(400)
        assert app.eval("() => typeof activeId === 'undefined' ? null : activeId") in (None, "")   # not opened
        # Back to the end, passing over the middle one on the way.
        _lift(app.page, f".wf-card[data-sid='{ids[5]}']")
        _over(app.page, f".wf-card[data-sid='{ids[3]}']", steps=20)
        assert app.eval(CARD_ORDER)[:3] == [ids[1], ids[3], ids[5]]
        app.page.mouse.up()
        app.page.wait_for_function(SETTLED, timeout=3000)
        assert _wait_posts(app, posts, 2)[-1]["order"] == [ids[1], ids[3], ids[5]]
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
def test_holding_a_lifted_card_still_never_opens_the_menu(browser):
    """The drag starts 5px in, inside the press-and-hold menu's 20px slop:
    without the `vn:press-cancel` hook (mobile.js) the menu opens at 500ms."""
    rows = _ranked({1: 0, 3: 1})
    ids = _ids(rows)
    app = FakeApp(browser, rows, clock=True)
    try:
        app.eval(NO_SPLASH)
        _lift(app.page, f".wf-card[data-sid='{ids[3]}']")
        app.advance(800)
        assert not app.eval("() => !!document.querySelector('.session-ctx-menu')")
        # Nor the cards' hover tooltip, carried across the others.
        _over(app.page, f".wf-card[data-sid='{ids[1]}']")
        app.advance(900)
        assert not app.eval("() => !!document.querySelector('.vn-tip.visible')")
        app.page.mouse.up()
    finally:
        app.close()


@pytest.mark.slow
def test_hold_still_then_drag_moves_the_card_and_opens_no_menu(browser):
    """Press, hold still past the press-and-hold time, then move: a mouse
    user picking a card up.  The menu used to open at 500 ms and the drag never
    happened; a right-click is the menu for a mouse."""
    rows = _ranked({1: 0, 3: 1})
    ids = _ids(rows)
    posts = []
    app = FakeApp(browser, rows, extra_routes=_order_route(posts), clock=True)
    try:
        app.eval(NO_SPLASH)
        x, y = _center(app.page, f".wf-card[data-sid='{ids[3]}']")
        app.page.mouse.move(x, y)
        app.page.mouse.down()
        app.advance(900)
        assert not app.eval("() => !!document.querySelector('.session-ctx-menu')")
        app.page.mouse.move(x + 8, y + 4, steps=3)
        _over(app.page, f".wf-card[data-sid='{ids[1]}']")
        assert app.eval(CARD_ORDER)[:2] == [ids[3], ids[1]]
        app.page.mouse.up()
        app.page.wait_for_function(SETTLED, timeout=3000)
        assert _wait_posts(app, posts, 1) == [{"order": [ids[3], ids[1]], "project": PROJECT}]
        assert not app.eval("() => !!document.querySelector('.session-ctx-menu')")
        # An unpinned card still opens its menu on a hold.
        x, y = _center(app.page, f".wf-card[data-sid='{ids[0]}']")
        app.page.mouse.move(x, y)
        app.page.mouse.down()
        app.advance(900)
        assert app.eval("() => !!document.querySelector('.session-ctx-menu')")
        app.page.mouse.up()
    finally:
        app.close()


@pytest.mark.slow
def test_pinned_cards_drag_with_several_projects_shown(browser):
    """The "3 of 5 projects" view used to give no card data-pin-drag, so a
    press only ever opened the hold menu.  A pinned card moves among its own
    project's pinned ones and the order is saved to that project."""
    rows = _ranked({1: 0, 3: 1, 5: 2})
    ids = _ids(rows)
    other = "-made-up-other-project"
    posts = []
    app = FakeApp(browser, rows, extra_routes=_order_route(posts), clock=True)
    try:
        app.eval(NO_SPLASH)
        app.eval("""([ids, mine, other]) => {
            localStorage.setItem('vnAllProjects', '1');
            ids.forEach((id, i) => { SessionStore.get(id)._project = i === 5 ? other : mine; });
            filterSessions(); }""", [ids, PROJECT, other])
        app.page.wait_for_function("() => document.querySelectorAll('[data-pin-drag]').length === 3", timeout=3000)
        x, y = _center(app.page, f".wf-card[data-sid='{ids[3]}']")
        app.page.mouse.move(x, y)
        app.page.mouse.down()
        app.advance(900)
        assert not app.eval("() => !!document.querySelector('.session-ctx-menu')")
        app.page.mouse.move(x + 8, y + 4, steps=3)
        _over(app.page, f".wf-card[data-sid='{ids[1]}']")
        assert app.eval(CARD_ORDER)[:2] == [ids[3], ids[1]]
        app.page.mouse.up()
        app.page.wait_for_function(SETTLED, timeout=3000)
        # Saved to its own project, with only that project's pinned sessions.
        assert _wait_posts(app, posts, 1) == [{"order": [ids[3], ids[1]], "project": PROJECT}]
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
def test_a_plain_click_on_a_pinned_card_still_opens_it(browser):
    rows = _ranked({1: 0})
    ids = _ids(rows)
    app = FakeApp(browser, rows, clock=True)
    try:
        app.eval(NO_SPLASH)
        app.eval("() => { window.__opened = []; const o = window.openInGUI; window.openInGUI = (id, ...a) => { window.__opened.push(id); return Promise.resolve(); }; }")
        app.page.click(f".wf-card[data-sid='{ids[1]}']")
        app.page.wait_for_function(f"window.__opened.includes({json.dumps(ids[1])}) || (typeof activeId !== 'undefined' && activeId === {json.dumps(ids[1])})", timeout=3000)
    finally:
        app.close()


@pytest.mark.slow
def test_pinned_rows_reorder_live_in_the_list(browser):
    rows = _ranked({0: 0, 2: 1, 4: 2})
    ids = _ids(rows)
    posts = []
    app = FakeApp(browser, rows, init=init_script(display_mode="list"), extra_routes=_order_route(posts), clock=True)
    try:
        app.eval(NO_SPLASH)
        _lift(app.page, f".session-item[data-sid='{ids[0]}'] .session-col-date")
        _over(app.page, f".session-item[data-sid='{ids[2]}']")
        assert app.eval(ROW_ORDER)[:3] == [ids[2], ids[0], ids[4]]
        _over(app.page, f".session-item[data-sid='{ids[4]}']")
        assert app.eval(ROW_ORDER)[:3] == [ids[2], ids[4], ids[0]]
        app.page.mouse.up()
        app.page.wait_for_function(SETTLED, timeout=3000)
        assert _wait_posts(app, posts, 1) == [{"order": [ids[2], ids[4], ids[0]], "project": PROJECT}]
        assert not app.errors, app.errors
    finally:
        app.close()


# Chrome on a display whose only mouse is a remote-desktop one (X11's XTEST
# pointer), and on Windows touchscreen laptops, answers "no" to the hover and
# fine-pointer queries even while a real mouse moves.
_NO_FINE_POINTER = """(() => { const mm = window.matchMedia.bind(window);
  window.matchMedia = q => /hover|pointer/.test(q)
    ? {matches: false, media: q, onchange: null, addListener() {}, removeListener() {},
       addEventListener() {}, removeEventListener() {}, dispatchEvent() { return false; }}
    : mm(q); })();"""


@pytest.mark.slow
def test_pinned_cards_drag_when_the_browser_denies_a_fine_pointer(browser):
    rows = _ranked({1: 0, 3: 1})
    ids = _ids(rows)
    posts = []
    app = FakeApp(browser, rows, extra_routes=_order_route(posts), clock=True,
                  init=_NO_FINE_POINTER + "\n" + init_script())
    try:
        app.eval(NO_SPLASH)
        assert not app.eval("() => matchMedia('(hover: hover) and (pointer: fine)').matches")
        app.page.mouse.move(5, 5)
        app.page.mouse.move(9, 9)
        app.page.wait_for_function("() => document.querySelectorAll('[data-pin-drag]').length === 2", timeout=3000)
        _lift(app.page, f".wf-card[data-sid='{ids[3]}']")
        _over(app.page, f".wf-card[data-sid='{ids[1]}']")
        assert app.eval(CARD_ORDER)[:2] == [ids[3], ids[1]]
        app.page.mouse.up()
        app.page.wait_for_function(SETTLED, timeout=3000)
        assert _wait_posts(app, posts, 1) == [{"order": [ids[3], ids[1]], "project": PROJECT}]
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
def test_escape_puts_it_back_and_saves_nothing(browser):
    rows = _ranked({0: 0, 1: 1})
    ids = _ids(rows)
    posts = []
    app = FakeApp(browser, rows, extra_routes=_order_route(posts), clock=True)
    try:
        app.eval(NO_SPLASH)
        app.eval("() => { window.__opened = []; window.openInGUI = (id) => { window.__opened.push(id); return Promise.resolve(); }; }")
        _lift(app.page, f".wf-card[data-sid='{ids[1]}']")
        _over(app.page, f".wf-card[data-sid='{ids[0]}']")
        assert app.eval(CARD_ORDER)[:2] == [ids[1], ids[0]]
        app.page.keyboard.press("Escape")
        app.page.wait_for_function(SETTLED, timeout=3000)
        app.page.wait_for_function(f"({CARD_ORDER})()[0] === {json.dumps(ids[0])}", timeout=3000)
        app.page.mouse.up()
        app.advance(400)
        assert posts == [] and app.eval("() => window.__opened") == []
    finally:
        app.close()


@pytest.mark.slow
def test_an_unpinned_session_does_not_move(browser):
    rows = _ranked({0: 0, 1: 1})
    ids = _ids(rows)
    posts = []
    app = FakeApp(browser, rows, extra_routes=_order_route(posts), clock=True)
    try:
        app.eval(NO_SPLASH)
        _lift(app.page, f".wf-card[data-sid='{ids[0]}']")
        _over(app.page, f".wf-card[data-sid='{ids[4]}']")
        assert app.eval(CARD_ORDER) == ids
        app.page.mouse.up()
        app.page.wait_for_function(SETTLED, timeout=3000)
        assert app.eval(CARD_ORDER) == ids and posts == []
        # An unpinned card is not picked up at all.
        _lift(app.page, f".wf-card[data-sid='{ids[3]}']")
        assert app.eval("() => !document.querySelector('.vn-pin-lifted')")
        app.page.mouse.up()
    finally:
        app.close()


@pytest.mark.slow
def test_an_order_the_server_did_not_keep_is_taken_back(browser):
    rows = _ranked({0: 0, 1: 1})
    ids = _ids(rows)
    posts = []
    app = FakeApp(browser, rows, extra_routes=_order_route(posts, status=500), clock=True)
    try:
        app.eval("([a, b]) => { movePinnedSession(a, b, false); }", [ids[1], ids[0]])
        assert app.eval(CARD_ORDER)[:2] == [ids[1], ids[0]]      # at once
        _wait_posts(app, posts, 1)
        app.advance(_RETRY_MS)
        app.page.wait_for_function(f"({CARD_ORDER})()[0] === {json.dumps(ids[0])}", timeout=5000)
        assert len(posts) == 2
        assert "order" in app.eval("() => document.getElementById('toast').textContent").lower()
    finally:
        app.close()


@pytest.mark.slow
def test_an_order_from_another_device_resorts_this_sidebar(browser):
    rows = _ranked({0: 0, 1: 1, 2: 2})
    ids = _ids(rows)
    app = FakeApp(browser, rows, clock=True)
    try:
        app.push("session_pin_order", {"order": [ids[2], ids[0], ids[1]], "project": PROJECT})
        app.page.wait_for_function(f"({CARD_ORDER})()[0] === {json.dumps(ids[2])}", timeout=3000)
        assert app.eval(CARD_ORDER)[:3] == [ids[2], ids[0], ids[1]]
        assert not app.errors, app.errors
    finally:
        app.close()


# Headless Chromium sends one trusted mouse move at (0, 0) about 50 ms after a
# page loads, even in a touch-only context; a phone has no mouse and never does.
# Whether sessions.js was listening by then is a race, so the touch page drops
# mouse moves before the app sees them: the page is what a phone would show.
_NO_MOUSE = """for (const t of ['pointermove', 'mousemove'])
  window.addEventListener(t, e => { if (e.pointerType !== 'touch') e.stopImmediatePropagation(); }, true);"""


@pytest.mark.slow
def test_a_touch_screen_shows_only_pinned_pins(browser):
    rows = _sessions(pinned_index=1)
    app = FakeApp(browser, rows, viewport={"width": 390, "height": 844},
                  context={"is_mobile": True, "has_touch": True}, clock=True,
                  init=_NO_MOUSE + "\n" + init_script())
    try:
        if not app.eval("() => matchMedia('(hover: none)').matches"):
            pytest.skip("this Chromium does not emulate a touch-only screen")
        shown = app.eval("""() => [...document.querySelectorAll('#workforce-grid .wf-card')].map(c =>
            [c.dataset.sid, getComputedStyle(c.querySelector('.vn-pin')).display !== 'none'])""")
        assert shown[0] == [rows[1]["id"], True]
        assert all(not vis for _sid, vis in shown[1:]), shown
        # Press-and-hold is the menu there: a touch press never lifts a card.
        app.eval("""() => { const el = document.querySelector('[data-pin-drag]');
            _pinDragDown({button: 0, pointerType: 'touch', target: el, clientX: 0, clientY: 0, pointerId: 1}); }""")
        assert app.eval("() => _pinDrag === null")
    finally:
        app.close()


# ── The pin is on EVERY session card, in every view ─────────────────────────
# Not only .session-item and .wf-card: the main panel's .ws-card and .mc-card
# need it too.  So any session card that carries a session id (data-sid) in a
# view the user can land on must render
# a .vn-pin child, and hover must bring its opacity above zero on a device with
# hover.  Guard: a new view with session cards fails this test until its
# render is wired through _pinButtonHtml and the CSS covers it.

@pytest.mark.slow
def test_the_pin_is_rendered_on_workplace_cards_and_fades_in_on_hover(browser):
    rows = _sessions()
    ids = _ids(rows)
    app = FakeApp(
        browser, rows,
        init=init_script(view_mode="workplace"),
        wait_for="document.querySelector('.ws-card') !== null",
        clock=True,
    )
    try:
        app.eval(NO_SPLASH)
        card = f".ws-card[data-sid='{ids[2]}']"
        count = app.eval("() => document.querySelectorAll('.ws-card .vn-pin').length")
        total = app.eval("() => document.querySelectorAll('.ws-card').length")
        assert count == total and total >= 1, (count, total)
        op = "(s) => +getComputedStyle(document.querySelector(s)).opacity"
        assert app.eval(op, card + " .vn-pin") == 0
        app.page.hover(card)
        app.page.wait_for_function(f"({op})({json.dumps(card + ' .vn-pin')}) > 0.3", timeout=2000)
    finally:
        app.close()


@pytest.mark.slow
def test_the_pin_is_rendered_on_mission_control_cards_and_fades_in_on_hover(browser):
    rows = _sessions()
    ids = _ids(rows)
    app = FakeApp(
        browser, rows,
        init=init_script(view_mode="sessions", display_mode="control"),
        wait_for="document.querySelector('.mc-card') !== null",
        clock=True,
    )
    try:
        app.eval(NO_SPLASH)
        card = f".mc-card[data-sid='{ids[2]}']"
        count = app.eval("() => document.querySelectorAll('.mc-card .vn-pin').length")
        total = app.eval("() => document.querySelectorAll('.mc-card').length")
        assert count == total and total >= 1, (count, total)
        op = "(s) => +getComputedStyle(document.querySelector(s)).opacity"
        assert app.eval(op, card + " .vn-pin") == 0
        app.page.hover(card)
        app.page.wait_for_function(f"({op})({json.dumps(card + ' .vn-pin')}) > 0.3", timeout=2000)
    finally:
        app.close()


# ── Pin visibility uses JS pointer detection, not media queries ─────────────
# A Windows touchscreen can report (hover: none) and even (any-hover: none)
# with a mouse plugged in (touchPoints: 10, any-pointer: coarse, no fine
# pointer), so a media-query gate hides the pin.  sessions.js listens for a mouse-or-pen pointermove and
# sets html.vn-has-hover on the first one.  CSS hides the unpinned pin while
# the class is absent, reveals it on hover otherwise.  Guard below is a
# static check: the reveal rule must NOT be gated on a hover media query, and
# the hide rule must use the class (not a media query).

def test_pin_reveal_rule_is_not_gated_on_a_media_query():
    import re, pathlib
    css = pathlib.Path("src/web/static/style.css").read_text(encoding="utf-8")
    # The reveal rule for .wf-card:hover .vn-pin should NOT be inside any
    # @media block.  Find it and walk back to check its enclosing context.
    m = re.search(r"\.wf-card:hover\s+\.vn-pin:not\(\.on\)[^{]*\{\s*opacity:\s*\.6", css)
    assert m, "pin hover-reveal rule missing in style.css"
    # Count unclosed { and @media before the match.
    head = css[:m.start()]
    # Last @media before the match
    last_media = head.rfind("@media")
    if last_media != -1:
        # Count { and } between last_media and the match
        between = css[last_media:m.start()]
        opens = between.count("{")
        closes = between.count("}")
        assert opens == closes, (
            "pin hover-reveal rule is INSIDE an @media block; it must be top-level "
            "so :hover works on devices whose Chrome reports no hover input (a "
            "touchscreen Windows setup can report both (hover: hover) and (any-hover: "
            "hover) as false even with a mouse)."
        )


def test_pin_hide_rule_uses_vn_has_hover_class_not_a_media_query():
    import re, pathlib
    css = pathlib.Path("src/web/static/style.css").read_text(encoding="utf-8")
    assert "html:not(.vn-has-hover) .vn-pin:not(.on)" in css, (
        "pin hide rule must gate on html.vn-has-hover class presence, which "
        "sessions.js sets on the first mouse/pen pointermove.  A media query "
        "gate (hover / any-hover) fails on Chrome on a Windows "
        "touchscreen laptop."
    )


def test_sessions_js_sets_vn_has_hover_on_first_mouse_pointer_event():
    import pathlib
    js = pathlib.Path("src/web/static/js/sessions.js").read_text(encoding="utf-8")
    assert "vn-has-hover" in js, (
        "sessions.js must set html.vn-has-hover on the first mouse/pen "
        "pointermove so the pin reveals."
    )
    assert "pointerType" in js and "'touch'" in js, (
        "sessions.js must filter pointermove by pointerType !== 'touch' so a "
        "touch tap does not falsely mark the device as hover-capable."
    )
