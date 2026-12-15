"""The project switch log: every active-project change and each new session's
folder against the project on screen (src/web/project_switch_log.py)."""

import pytest


@pytest.fixture
def plog(tmp_path, monkeypatch):
    from web import project_switch_log as m
    monkeypatch.setattr(m, "_LOG_DIR", tmp_path)
    return m


def _lines(m):
    p = m.log_file()
    return p.read_text(encoding="utf-8").splitlines() if p.exists() else []


def test_server_switch_is_logged_with_its_caller(plog, monkeypatch):
    from web import config
    monkeypatch.setattr(config, "_active_project", "C--Users-x-Documents-Garden")
    config.set_active_project("C--Users-x-Documents-Ledger")
    config.set_active_project("C--Users-x-Documents-Ledger")   # no change: no line
    lines = _lines(plog)
    assert len(lines) == 1
    assert "[server]" in lines[0]
    assert "old=C--Users-x-Documents-Garden" in lines[0]
    assert "new=C--Users-x-Documents-Ledger" in lines[0]
    assert "test_server_switch_is_logged_with_its_caller" in lines[0]


def test_session_in_another_project_than_on_screen_is_a_mismatch(plog):
    plog.session_start("s1", r"C:\Users\x\Documents\Ledger", "C--Users-x-Documents-Ledger",
                       "C--Users-x-Documents-Ledger", ui_project="C--Users-x-Documents-Garden",
                       ui_label="Garden Tools", all_view=False, window="ab12")
    plog.session_start("s2", r"C:\Users\x\Documents\Garden", "C--Users-x-Documents-Garden",
                       "C--Users-x-Documents-Garden", ui_project="C--Users-x-Documents-Garden")
    a, b = _lines(plog)
    assert "[session-start MISMATCH]" in a and "ui_label=Garden Tools" in a and "window=ab12" in a
    assert "[session-start]" in b and "MISMATCH" not in b


def test_client_report_endpoint_writes_a_line(plog):
    from web import create_app
    app = create_app(testing=True)
    with app.test_client() as c:
        r = c.post("/api/project-switch-log", json={
            "event": "other-window", "old": "A", "new": "B", "reason": "another window changed it",
            "window": "w1", "stack": "x.js:1\ny.js:2"})
        assert r.status_code == 200
    (line,) = _lines(plog)
    assert "[client other-window]" in line and "old=A" in line and "new=B" in line
    assert "\n" not in line.rstrip("\n") and "x.js:1 | y.js:2" in line


def test_log_rolls_over_when_large(plog, monkeypatch):
    monkeypatch.setattr(plog, "_MAX_BYTES", 200)
    for i in range(20):
        plog.write("server", old="a" * 20, new=str(i))
    assert plog.log_file().with_suffix(".log.1").exists()
    assert plog.log_file().stat().st_size < 400


# ── A resumed session keeps its own folder ───────────────────────────────

SID = "0f0e0d0c-1111-2222-3333-444455556666"


def _saved_session(tmp_path, monkeypatch):
    """A saved session of a 'Ledger' project, with the window on 'Garden'."""
    from web import config
    projects = tmp_path / "projects"
    ledger = tmp_path / "Ledger"
    garden = tmp_path / "Garden"
    for d in (ledger, garden):
        d.mkdir()
    pdir = projects / "C--x-Ledger"
    pdir.mkdir(parents=True)
    (pdir / f"{SID}.jsonl").write_text(
        '{"type":"session-owner"}\n' + '{"type":"user","cwd":' + __import__("json").dumps(str(ledger)) + '}\n',
        encoding="utf-8")
    monkeypatch.setattr(config, "_CLAUDE_PROJECTS", projects)
    return ledger, garden


def test_session_own_cwd_reads_the_transcript(plog, tmp_path, monkeypatch):
    ledger, _ = _saved_session(tmp_path, monkeypatch)
    assert plog.session_own_cwd(SID) == str(ledger)
    assert plog.session_own_cwd("1234abcd-0000-0000-0000-000000000000") == ""
    assert plog.session_own_cwd("../../etc") == ""


def test_resume_from_another_projects_window_keeps_the_sessions_folder(plog, tmp_path, monkeypatch):
    """The window shows Garden; the session lives in Ledger.  Resuming it must
    run it in Ledger, or it continues in Garden and turns up there."""
    from unittest.mock import MagicMock, patch
    ledger, garden = _saved_session(tmp_path, monkeypatch)
    sm = MagicMock()
    sm.get_all_states.return_value = []
    sm.start_session.return_value = {"ok": True}
    with patch.dict("sys.modules", {"claude_code_sdk": MagicMock(), "claude_code_sdk.types": MagicMock()}):
        from flask import Flask
        from flask_socketio import SocketIO
        from web.routes.ws_events import register_ws_events
        app = Flask(__name__)
        app.config["TESTING"] = True
        sio = SocketIO(app, async_mode="threading")
        app.session_manager = sm
        register_ws_events(sio, app)
        c = sio.test_client(app)
        try:
            c.emit("start_session", {"session_id": SID, "prompt": "go on", "cwd": str(garden), "resume": True})
            assert sm.start_session.call_args.kwargs["cwd"] == str(ledger)
            # A brand-new session still starts where the window asks.
            c.emit("start_session", {"session_id": "new-1", "prompt": "hi", "cwd": str(garden), "resume": False})
            assert sm.start_session.call_args.kwargs["cwd"] == str(garden)
        finally:
            c.disconnect()
    assert any("[resume-kept-folder]" in l and "kept=" + str(ledger) in l for l in _lines(plog))


# ── Each window keeps its own project ────────────────────────────────────

def test_another_windows_switch_does_not_move_this_windows_new_sessions():
    """Two windows of the app share localStorage.  A project picked in one
    must not change where the other window starts its next session."""
    from pathlib import Path
    from tests._browser import shared_browser_scope
    js = (Path(__file__).resolve().parents[1] / "src/web/static/js/project-switch-log.js").read_text(encoding="utf-8")
    with shared_browser_scope() as browser:
        ctx = browser.new_context()
        try:
            ctx.route("http://app.test/**", lambda r: r.fulfill(status=200, content_type="text/html", body="<p>x</p>")
                      if r.request.url.endswith("/") else r.fulfill(status=200, body="{}"))
            a, b = ctx.new_page(), ctx.new_page()
            for p in (a, b):
                p.goto("http://app.test/")
                p.add_script_tag(content=js)
            a.evaluate("() => localStorage.setItem('activeProject', 'C--x-Garden')")
            b.evaluate("() => localStorage.setItem('activeProject', 'C--x-Ledger')")   # the other window switches
            a.wait_for_timeout(100)
            assert a.evaluate("() => localStorage.getItem('activeProject')") == "C--x-Ledger"   # shared store moved
            assert a.evaluate("() => VNWindowProject.get()") == "C--x-Garden"                 # this window did not
            assert b.evaluate("() => VNWindowProject.get()") == "C--x-Ledger"
            a.reload(); a.add_script_tag(content=js)
            assert a.evaluate("() => VNWindowProject.get()") == "C--x-Garden"                 # survives a reload
        finally:
            ctx.close()


def test_a_moved_session_wakes_in_the_project_it_was_moved_to(plog, short_tmp, monkeypatch):
    """A session started in Garden and then moved to a Ledger sub-project
    records Garden as its folder; waking it there would file it back under
    Garden.  The project its transcript is filed in decides the folder."""
    from web import config
    garden = short_tmp / "Garden"
    ledger = garden / "subprojects" / "Ledger"
    ledger.mkdir(parents=True)
    projects = short_tmp / "projects"
    pdir = projects / config._encode_cwd(str(ledger))
    pdir.mkdir(parents=True)
    (pdir / f"{SID}.jsonl").write_text(
        '{"type":"user","cwd":' + __import__("json").dumps(str(garden)) + '}\n', encoding="utf-8")
    monkeypatch.setattr(config, "_CLAUDE_PROJECTS", projects)
    monkeypatch.setattr(config, "_decode_project", lambda enc: str(ledger) if enc == pdir.name else "")
    assert plog.session_own_cwd(SID) == str(ledger)


def test_a_session_filed_where_it_started_keeps_that_folder(plog, short_tmp, monkeypatch):
    from web import config
    garden = short_tmp / "Garden"
    garden.mkdir()
    projects = short_tmp / "projects"
    pdir = projects / config._encode_cwd(str(garden))
    pdir.mkdir(parents=True)
    (pdir / f"{SID}.jsonl").write_text(
        '{"type":"user","cwd":' + __import__("json").dumps(str(garden)) + '}\n', encoding="utf-8")
    monkeypatch.setattr(config, "_CLAUDE_PROJECTS", projects)
    monkeypatch.setattr(config, "_decode_project", lambda enc: "")
    assert plog.session_own_cwd(SID) == str(garden)
