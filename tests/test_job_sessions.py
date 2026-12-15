"""Which session launched a durable job (src/web/job_sessions.py and
GET /api/jobs/<id>/session), so a failed job's card can name its project and
session and open it.

The transcripts are made up, laid out the way Claude Code writes them: one
folder per project under ``projects``, a ``<session id>.jsonl`` per session.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from shared import job_sessions
from shared.job_sessions import find_session
from tests._links import link_folder

REG = 1_700_000_000.0


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def _transcript(folder: Path, sid: str, lines: list[tuple[float, str]], cwd: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    p = folder / f"{sid}.jsonl"
    with open(p, "w", encoding="utf-8") as fh:
        for ts, text in lines:
            fh.write(json.dumps({"type": "user", "timestamp": _iso(ts), "cwd": cwd,
                                 "sessionId": sid, "message": {"content": text}}) + "\n")
    return p


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(job_sessions.Path, "home", classmethod(lambda cls: Path("/home/dev")))
    return tmp_path / "projects"


def test_an_old_record_is_traced_to_the_session_that_printed_its_id_first(home):
    proj = home / "-home-dev-Acme"
    _transcript(proj, "launcher", [(REG - 600, "start"), (REG + 2, "run-7-ab|/tmp/log|running")],
                "/home/dev/Acme")
    # A later session that read the id while diagnosing it is not the launcher.
    _transcript(proj, "reader", [(REG + 900, "why did run-7-ab fail?")], "/home/dev/Acme")
    # A mention from before the job existed is someone else's.
    _transcript(proj, "older", [(REG - 5000, "run-7-ab")], "/home/dev/Acme")
    (proj / "_session_names.json").write_text(json.dumps({"launcher": "Nightly import"}))
    found = find_session({"id": "run-7-ab", "registered_at": REG, "session_id": ""}, home)
    assert found == {"session_id": "launcher", "project": "-home-dev-Acme", "title": "Nightly import"}


def test_a_named_session_is_found_directly(home):
    _transcript(home / "-home-dev-Acme", "s-9", [(REG, "hello")], "/home/dev/Acme")
    found = find_session({"id": "x", "registered_at": REG, "session_id": "s-9"}, home)
    assert found == {"session_id": "s-9", "project": "-home-dev-Acme", "title": ""}


def test_a_shared_folder_is_named_the_way_this_machine_lists_it(home):
    real = home / "C--Users-dev-Acme"
    _transcript(real, "launcher", [(REG + 1, "run-1|log|running")], "C:\\Users\\dev\\Acme")
    link_folder(home / "-home-dev-Acme", real)
    found = find_session({"id": "run-1", "registered_at": REG}, home)
    assert found["project"] == "-home-dev-Acme"


def test_a_shared_folder_is_one_project_whichever_name_is_listed_first(home):
    real = home / "-Data-dev-Acme"     # listed before the link to it
    _transcript(real, "launcher", [(REG + 1, "run-1|log|running")], "/Data/dev/Acme")
    link_folder(home / "-home-dev-Acme", real)
    assert job_sessions._project_dirs(home) == [real]
    for rec in ({"id": "run-1", "registered_at": REG}, {"id": "x", "session_id": "launcher"}):
        assert find_session(rec, home)["project"] == "-home-dev-Acme"


def test_nothing_found_is_none(home):
    _transcript(home / "-home-dev-Acme", "s", [(REG, "unrelated")], "/home/dev/Acme")
    assert find_session({"id": "run-1", "registered_at": REG}, home) is None
    assert find_session({"id": "", "registered_at": REG}, home) is None


def test_the_route_answers_and_saves_the_session_on_the_record(tmp_path, monkeypatch, home):
    from engine import durable_jobs as dj
    from web import create_app
    from web.routes import jobs_api

    reg = tmp_path / "jobs.json"
    monkeypatch.setenv("VIBENODE_JOBS_FILE", str(reg))
    with dj.edit_registry() as data:
        data["jobs"]["run-7-ab"] = {"id": "run-7-ab", "name": "nightly", "project": "Acme",
                                    "session_id": "", "registered_at": REG, "state": "failed"}
    _transcript(home / "-home-dev-Acme", "launcher", [(REG + 2, "run-7-ab|log|running")], "/home/dev/Acme")
    monkeypatch.setattr(jobs_api, "find_session", lambda rec: find_session(rec, home))
    client = create_app(testing=True).test_client()

    r = client.get("/api/jobs/run-7-ab/session").get_json()
    assert r["ok"] and r["project_name"] == "Acme"
    assert r["session"]["session_id"] == "launcher"
    assert dj.get_job("run-7-ab")["session_id"] == "launcher"
    assert client.get("/api/jobs/nope/session").status_code == 404


def test_one_answer_lists_every_page_file_with_its_version():
    from web import create_app
    client = create_app(testing=True).test_client()
    r = client.get("/api/static-versions")
    files = r.get_json()["files"]
    assert r.headers["Cache-Control"] == "no-store"
    root = Path(__file__).resolve().parents[1] / "src" / "web" / "static"
    for name in ("js/jobs.js", "js/live-assets.js", "css/last-card.css", "style.css"):
        assert files[name] == int((root / name).stat().st_mtime)
