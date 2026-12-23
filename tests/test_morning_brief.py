"""The brief: what finished, what needs the person, what is still working,
spend, and the capability ledger's weekly line.

Server: ``src/web/morning_brief.py`` and ``GET /api/brief`` /
``POST /api/brief/seen`` (``src/web/routes/inbox_api.py``).  Every data file
points at ``tmp_path``; the ledger is never computed over the real projects.
"""

import json
from pathlib import Path

import pytest

from tests.test_needs_you_inbox import NOW, _FakeEngine, _card, _decide, world  # noqa: F401  (fixture)


@pytest.fixture()
def files(tmp_path, monkeypatch):
    from web import morning_brief as mb
    monkeypatch.setattr(mb, "CACHE_PATH", tmp_path / "data" / "brief_cache.json")
    monkeypatch.setattr(mb, "SEEN_PATH", tmp_path / "data" / "brief_seen.json")
    # No reading of the machine's own usage files.
    monkeypatch.setattr(mb, "_weekly_reading", lambda: {})
    monkeypatch.setattr(mb, "_usage_samples", lambda: [])
    mb._ledger_wanted.clear()
    yield mb
    mb.stop()


@pytest.fixture()
def app():
    from web import create_app
    from web.routes import inbox_api
    app = create_app(testing=True)
    if inbox_api.bp.name not in app.blueprints:
        app.register_blueprint(inbox_api.bp)
    app.session_manager = None
    return app


def _build(app, mb, **kw):
    with app.test_request_context("/api/brief"):
        return mb.build(now=NOW, **kw)


# ── The window ─────────────────────────────────────────────────────────

def test_window_defaults_clamps_and_prefers_since(files):
    mb = files
    assert mb.window(None, 16, NOW) == (NOW - 16 * 3600, NOW)
    assert mb.window(NOW - 100, 16, NOW) == (NOW - 100, NOW)
    assert mb.window(NOW + 999, 16, NOW) == (NOW, NOW)                       # never in the future
    assert mb.window(0, 16, NOW) == (NOW - mb.MAX_WINDOW_S, NOW)             # never past 14 days
    assert mb.window(None, -5, NOW) == (NOW - 16 * 3600, NOW)                # nonsense hours: default


def test_finished_is_inside_the_window_edges_included(app, world, files):
    since = NOW - 3600
    world("ny-alpha", {
        "edge": (_card(type="done", headline="On the edge"), since),
        "inside": (_card(type="deliverable", headline="Inside", deliverable={"body": "x"}), NOW - 60),
        "before": (_card(type="done", headline="Too early"), since - 1),
        "asked": (_card(type="explain", headline="An answer", answer="42"), NOW - 30),
        "decide": (_decide(), NOW - 10),
    })
    b = _build(app, files, since=since)
    assert (b["since"], b["until"]) == (since, NOW)
    assert [f["session_id"] for f in b["finished"]] == ["asked", "inside", "edge"]   # newest first
    assert b["finished"][2]["headline"] == "On the edge"
    assert set(b["finished"][0]) >= {"session_id", "project_name", "title", "headline", "at"}
    assert b["counts"]["finished"] == 3


def test_needs_you_top_five_and_working(app, world, files):
    world("ny-alpha", {f"d{i}": (_decide(), NOW - 1000 + i) for i in range(7)})
    world("ny-beta", {"busy": (_card(type="done", headline="x"), NOW - 5)})
    app.session_manager = _FakeEngine([{"session_id": "busy", "state": "working"}])
    b = _build(app, files, hours=1, session_manager=app.session_manager)
    assert b["needs_you"]["total"] == 7
    assert [it["session_id"] for it in b["needs_you"]["top"]] == ["d0", "d1", "d2", "d3", "d4"]
    assert [w["session_id"] for w in b["working"]] == ["busy"]
    assert b["finished"] == []                      # running again: not finished
    assert b["counts"] == {"finished": 0, "needs_you": 7, "working": 1, "standby": 0}


# ── Spend: only what is measured ───────────────────────────────────────

def test_spend_keys_are_left_out_when_data_is_missing(app, world, files):
    b = _build(app, files)
    assert b["spend"] == {}


def test_spend_from_the_weekly_reading_and_history(files, monkeypatch):
    mb = files
    reset = NOW + 86400
    monkeypatch.setattr(mb, "_weekly_reading", lambda: {"windows": {"seven_day": {
        "utilization": 0.4, "resets_at": reset, "seen_at": NOW - 30}}})
    monkeypatch.setattr(mb, "_usage_samples", lambda: [
        {"t": NOW - 7200, "u": 0.30, "r": reset},
        {"t": NOW - 1800, "u": 0.35, "r": reset},
        {"t": NOW - 60, "u": 0.40, "r": reset},
    ])
    s = mb.spend(NOW - 3600, NOW, [{"state": "idle", "cost_usd": 1.5},
                                   {"state": "stopped", "cost_usd": 9},
                                   {"state": "working", "cost_usd": 0.25}])
    assert s["week_used"] == 0.4 and s["week_resets_at"] == reset and s["week_as_of"] == NOW - 30
    assert s["window_used"] == pytest.approx(0.10)       # two rises inside the hour
    assert s["window_measured_from"] == NOW - 3600
    assert s["awake_cost_usd"] == 1.75 and s["awake_sessions"] == 2
    assert set(s["units"]) == set(s) - {"units"}
    # A reading whose week already reset says nothing about this week.
    monkeypatch.setattr(mb, "_weekly_reading", lambda: {"windows": {"seven_day": {
        "utilization": 0.9, "resets_at": NOW - 1}}})
    assert "week_used" not in mb.spend(NOW - 3600, NOW, [])


def test_used_between_counts_a_new_week_from_zero(files):
    mb = files
    got = mb.used_between([{"t": 10, "u": 0.9, "r": 1}, {"t": 20, "u": 0.05, "r": 2},
                           {"t": 30, "u": 0.10, "r": 2}], 15, 40)
    assert got[0] == pytest.approx(0.10) and got[1] == 15
    assert mb.used_between([], 0, 100) is None
    assert mb.used_between([{"t": 50, "u": 0.1, "r": 1}], 0, 40) is None


# ── The ledger: read from the kept file, never computed in a request ──

def test_ledger_is_unavailable_until_computed_and_never_computed_inline(app, world, files):
    mb = files
    b = _build(app, mb)
    assert b["ledger"] == {"available": False}     # no thread in a test app: no "pending"
    assert not mb.CACHE_PATH.exists()


def test_ledger_line_after_a_computation(files):
    mb = files
    week = mb._week_of(NOW)
    import datetime as dt
    prev = (dt.date.fromisoformat(week) - dt.timedelta(days=7)).isoformat()
    assert mb.refresh_ledger(now=NOW, compute=lambda: [[prev, 4, 40, 20.0], [week, 5, 25, 10.0]])
    line = mb.ledger_status(NOW + 60)
    assert line["available"] and line["week_of"] == week and line["capabilities"] == 5
    assert line["messages_each"] == 5.0 and line["minutes_each"] == 2.0
    assert line["previous"] == {"week_of": prev, "capabilities": 4, "messages_each": 10.0,
                                "minutes_each": 5.0}
    assert line["stale"] is False
    assert mb.ledger_status(NOW + mb.LEDGER_EVERY_S)["stale"] is True


def test_the_full_line_rides_along_when_the_ledger_offers_it(files):
    mb = files
    week = mb._week_of(NOW)
    import datetime as dt
    prev = (dt.date.fromisoformat(week) - dt.timedelta(days=7)).isoformat()
    full = [{"week_of": prev, "requested": 9, "delivered": 4, "verified": 3, "accepted": 2, "came_back": 1},
            {"week_of": week, "requested": 7, "delivered": 5, "verified": 5, "accepted": 1, "came_back": 0}]
    assert mb.refresh_ledger(now=NOW, compute=lambda: {
        "weeks": [[prev, 4, 40, 20.0], [week, 5, 25, 10.0]], "lines": full,
        "verified_means": "the summary lists a passing check"})
    line = mb.ledger_status(NOW + 60)
    assert line["capabilities"] == 5 and line["previous"]["capabilities"] == 4      # the short form as before
    assert line["line"] == full[1] and line["previous_line"] == full[0]
    assert line["verified_means"] == "the summary lists a passing check"
    # A ledger that offers only the short form keeps working, with no full line.
    assert mb.refresh_ledger(now=NOW, compute=lambda: [[week, 3, 9, 3.0]])
    assert "line" not in mb.ledger_status(NOW + 60)


def test_the_real_ledger_script_feeds_both_forms(files, tmp_path, monkeypatch):
    mb = files
    from web import config as cfg
    projects = tmp_path / "projects"
    (projects / "P").mkdir(parents=True)
    card = {"type": "done", "title": "Export", "headline": "Export works",
            "verified": [{"check": "export test", "result": "passed", "ok": True}]}
    entries = [
        {"type": "user", "timestamp": "2026-11-02T10:00:00Z", "uuid": "u1",
         "message": {"role": "user", "content": "add an export button"}},
        {"type": "assistant", "timestamp": "2026-11-02T10:05:00Z", "uuid": "a1",
         "message": {"role": "assistant", "content": [
             {"type": "text", "text": "Finished.\n```handoff\n" + json.dumps(card) + "\n```"}]}},
    ]
    (projects / "P" / "s.jsonl").write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
    monkeypatch.setattr(cfg, "_CLAUDE_PROJECTS", projects)
    found = mb._compute_weeks()
    assert found["weeks"] == [["2026-11-02", 1, 1, 1.0]]
    [line] = found["lines"]
    assert (line["requested"], line["delivered"], line["verified"], line["accepted"], line["came_back"]) \
        == (1, 1, 1, 0, 0)
    assert line["active_hours"] == 0.0 and line["starting_min"] == 1.0 and found["verified_means"]


def test_a_failed_ledger_keeps_the_old_line_and_is_not_retried_at_once(files):
    mb = files
    week = mb._week_of(NOW)
    mb.refresh_ledger(now=NOW - mb.LEDGER_EVERY_S - 1, compute=lambda: [[week, 3, 9, 3.0]])
    assert mb._ledger_due(NOW)

    def boom():
        raise RuntimeError("no transcripts")
    assert mb.refresh_ledger(now=NOW, compute=boom) is False
    assert mb.ledger_status(NOW)["capabilities"] == 3
    assert not mb._ledger_due(NOW + 60)


def test_the_background_thread_computes_when_asked(files, monkeypatch):
    mb = files
    import threading
    import time
    done = threading.Event()
    week = mb._week_of(time.time())       # the thread stamps the real time

    def fake():
        done.set()
        return [[week, 2, 4, 1.0]]
    monkeypatch.setattr(mb, "_compute_weeks", fake)
    mb.start()
    assert mb.worker_running()
    assert mb.request_ledger() is True
    assert done.wait(10)
    for _ in range(200):
        if mb.CACHE_PATH.exists():
            break
        threading.Event().wait(0.01)
    assert mb.ledger_status()["capabilities"] == 2
    assert mb.request_ledger() is False             # fresh now: nothing to do
    monkeypatch.setenv("VIBENODE_BRIEF_LEDGER", "0")
    assert mb.request_ledger(NOW + 10 * mb.LEDGER_EVERY_S) is False


# ── Routes, and "last opened" per device ──────────────────────────────

def test_brief_route_defaults_to_the_last_open_of_this_device(app, world, files):
    client = app.test_client()
    first = client.get("/api/brief?device=Test%20Phone").get_json()
    assert first["ok"] and first["device"] == "Test Phone"
    assert first["until"] - first["since"] == pytest.approx(16 * 3600, abs=5)
    assert "last_seen" not in first
    seen = client.post("/api/brief/seen", json={"device": "Test Phone"}).get_json()
    assert seen["ok"] and "previous" not in seen
    again = client.get("/api/brief?device=Test%20Phone").get_json()
    assert again["since"] == seen["seen"] == again["last_seen"]
    second = client.post("/api/brief/seen", json={"device": "Test Phone"}).get_json()
    assert second["previous"] == seen["seen"]
    # Another device keeps its own.
    other = client.get("/api/brief?device=Test%20Laptop").get_json()
    assert "last_seen" not in other
    saved = json.loads(files.SEEN_PATH.read_text(encoding="utf-8"))
    assert set(saved["devices"]) == {"Test Phone"}


def test_brief_route_since_and_hours_and_bad_input(app, world, files):
    client = app.test_client()
    b = client.get("/api/brief?hours=2").get_json()
    assert b["until"] - b["since"] == pytest.approx(7200, abs=5)
    s = client.get("/api/brief?since=1000").get_json()
    assert s["until"] - s["since"] == pytest.approx(files.MAX_WINDOW_S, abs=5)
    for bad in ("since=x", "since=nan", "hours=0", "hours=x", "hours=inf"):
        assert client.get("/api/brief?" + bad).status_code == 400, bad
    assert set(b) >= {"since", "until", "finished", "needs_you", "working", "spend", "ledger", "counts"}


def test_seen_file_keeps_numbers_only(files):
    mb = files
    mb.mark_seen("Test\x00Phone  one", now=NOW)
    data = json.loads(Path(mb.SEEN_PATH).read_text(encoding="utf-8"))
    assert data == {"devices": {"TestPhone one": {"seen": NOW}}}
    assert mb.mark_seen("   ") == {}
