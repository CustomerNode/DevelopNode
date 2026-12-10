"""Smart Records on the card (src/web/routes/records_api.py): a session's records
are listed per card, and Undo and Redo are a person's buttons on DevelopNode's page."""
import json
import textwrap

import pytest

from engine import stop_plugins as sp

ADDON = '''
NAME = "Recorder"
def applies(card, facts):
    return True
def problems(card, message, facts):
    return []
def record(card, message, facts):
    return [{"id": "r1", "task": "Sales / Outreach", "action": "Note", "entry": "Wrote the list.", "status": "kept"}]
def undo(rec):
    return dict(rec, status="undone")
def redo(rec):
    return dict(rec, status="kept")
'''
CARD = {"title": "Demo", "headline": "Wrote the list."}
PAGE = {"X-VN-Human": "record", "Origin": "http://localhost"}


class _Facts:
    session_id = "sess-1"
    cwd = ""
    actions = []


@pytest.fixture
def client(tmp_path, monkeypatch):
    folder = tmp_path / "addons"
    folder.mkdir()
    (folder / "rec.py").write_text(textwrap.dedent(ADDON), encoding="utf-8")
    cfg = tmp_path / "stop_plugins.json"
    cfg.write_text(json.dumps({"folders": [{"dir": str(folder)}]}), encoding="utf-8")
    monkeypatch.setattr(sp, "CONFIG", cfg)
    monkeypatch.setattr(sp, "RECORDS_DIR", tmp_path / "records")
    sp.after_pass(CARD, "", _Facts())
    from web import create_app
    app = create_app(testing=True)
    return app.test_client()


def test_a_cards_records_are_listed(client):
    r = client.get("/api/records/sess-1", query_string={"key": sp.card_key(CARD)})
    assert r.status_code == 200
    assert r.get_json()["records"][sp.card_key(CARD)][0]["entry"] == "Wrote the list."


def test_undo_and_redo_from_the_page(client):
    r = client.post("/api/records/sess-1/r1/undo", headers=PAGE)
    assert r.status_code == 200 and r.get_json()["record"]["status"] == "undone"
    r = client.post("/api/records/sess-1/r1/redo", headers=PAGE)
    assert r.get_json()["record"]["status"] == "kept"
    assert client.post("/api/records/sess-1/nope/undo", headers=PAGE).status_code == 404
    assert client.post("/api/records/sess-1/r1/delete", headers=PAGE).status_code == 404


def test_undo_is_refused_without_the_page(client):
    assert client.post("/api/records/sess-1/r1/undo").status_code == 403
    assert client.post("/api/records/sess-1/r1/undo", headers={"X-VN-Human": "record"}).status_code == 403
    assert client.post("/api/records/sess-1/r1/undo",
                       headers={"X-VN-Human": "record", "Origin": "http://evil.example"}).status_code == 403


def test_a_session_may_not_press_undo(tmp_path):
    from engine import tool_guards
    none = tmp_path / "no-guards.json"
    cmd = "curl -s -X POST http://localhost:5050" + "/api/" + "records/s/r1/undo -H 'X-VN-Human: record'"
    assert "human only" in (tool_guards.decide("Bash", {"command": cmd}, "", config=none) or "")
    # Editing the code that serves the button is fine.
    assert tool_guards.decide("Edit", {"file_path": "/x/a.py", "old_string": "a", "new_string": "api/" + "records/"}, "", config=none) is None
