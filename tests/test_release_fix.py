"""Release auto-fix (src/web/release_fix.py): a failed Publish gate is fixed by a
hidden session, the gate runs again, and the report says what changed and
whether it passes.  A fake session manager edits a real throwaway repository
the way a fixer would; the gate run is replaced by a stub."""

import subprocess
import threading
import time

import pytest

from web import release_fix as rf
from web.git_ops import format_publish_gate


class FakeSM:
    """Starts 'sessions' that run ``edit`` (a callable) and then go idle."""

    def __init__(self, edits):
        self.edits = list(edits)
        self.started = []
        self.states = {}
        self.disposed = []

    def start_session(self, session_id, prompt, **kw):
        self.started.append({"sid": session_id, "prompt": prompt, **kw})
        edit = self.edits.pop(0) if self.edits else None
        self.states[session_id] = "working"

        def work():
            time.sleep(0.05)
            if edit:
                edit()
            self.states[session_id] = "idle"
        threading.Thread(target=work, daemon=True).start()
        return {"ok": True}

    def get_session_state(self, sid):
        return self.states.get(sid)

    def get_entries(self, sid, since=0):
        return [{"kind": "user", "text": "x"},
                {"kind": "asst", "text": "The fixture leaked state; reset it per test."}]

    def close_session_sync(self, sid):
        self.disposed.append(sid)

    def remove_session(self, sid):
        pass


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    run = lambda *a: subprocess.run(["git", *a], cwd=root, check=True, capture_output=True)
    run("init", "-q")
    run("config", "user.email", "t@example.invalid")
    run("config", "user.name", "Test Person")
    (root / "app.py").write_text("x = 1\n")
    run("add", ".")
    run("commit", "-qm", "init")
    monkeypatch.setattr(rf, "REPO_ROOT", root)
    monkeypatch.setattr(rf, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(rf, "POLL_S", 0.02)
    monkeypatch.setattr(rf, "_job", None)
    monkeypatch.setattr(rf, "_fingerprint", lambda: "fp-" + (root / "app.py").read_text())
    import web.config as cfg
    monkeypatch.setattr(cfg, "_SYSTEM_UTILITY_CWD", str(tmp_path / "_system"))
    rf._stop.clear()
    return root


def _wait(stage_set, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        job = rf.status()["job"]
        if job and job["stage"] in stage_set:
            return job
        time.sleep(0.02)
    raise AssertionError("stage never reached: %s (last %s)" % (stage_set, rf.status()["job"]))


def test_a_fix_that_passes_is_ready_with_its_changes(repo, monkeypatch):
    monkeypatch.setattr(rf, "_gate", lambda mode: {"ok": True, "mode": mode, "passed": 12,
                                                  "skipped": 1, "seconds": 9, "fail_lines": []})
    sm = FakeSM([lambda: (repo / "app.py").write_text("x = 2\n")])
    rf.start(sm, "TEST FAILURES ARE BLOCKING PUBLISH ...", "fast",
             ["FAILED tests/test_a.py::test_one - boom"], {"btnId": "b"})
    job = _wait({"ready"})
    assert job["fresh"] is True
    assert job["verify"]["passed"] == 12
    fix = job["fixes"][0]
    assert fix["files"][0]["file"] == "app.py"
    assert "reset it per test" in fix["summary"]
    # The session is hidden and unattended, and it is shut down after.
    s = sm.started[0]
    assert s["sid"].startswith("_") and s["session_type"] == "planner"
    assert s["extra_args"] == {"add-dir": str(repo)}
    assert "Do not commit" in s["prompt"]
    assert sm.disposed == [s["sid"]]
    # A later edit means the checking run no longer covers the files.
    (repo / "app.py").write_text("x = 3\n")
    assert rf.status()["job"]["fresh"] is False


def test_a_second_failure_gets_one_more_fixer_then_stops(repo, monkeypatch):
    calls = []

    def gate(mode):
        calls.append(mode)
        return {"ok": False, "mode": mode, "passed": 5, "failed": 1, "log_path": "/x.log",
                "fail_lines": ["FAILED tests/test_a.py::test_one - still"]}
    monkeypatch.setattr(rf, "_gate", gate)
    sm = FakeSM([lambda: (repo / "app.py").write_text("x = 2\n"),
                 lambda: (repo / "app.py").write_text("x = 4\n")])
    rf.start(sm, "fix it", "full", ["FAILED tests/test_a.py::test_one"], {})
    job = _wait({"still_failing"})
    assert len(sm.started) == rf.MAX_ATTEMPTS == len(calls)
    assert "STILL BLOCKING" in sm.started[1]["prompt"] and "/x.log" in sm.started[1]["prompt"]
    assert job["verify"]["fail_lines"]


def test_a_fixer_that_changes_nothing_is_not_called_a_fix(repo, monkeypatch):
    monkeypatch.setattr(rf, "_gate", lambda mode: pytest.fail("no tests without a change"))
    rf.start(FakeSM([None]), "fix it", "fast", ["FAILED x"], {})
    job = _wait({"failed"})
    assert "without changing" in job["error"]


def test_a_job_running_when_the_server_went_away_is_never_reported_as_passing(repo):
    rf.STATE_FILE.write_text('{"id": "abc", "stage": "testing"}')
    job = rf.status()["job"]
    assert job["stage"] == "interrupted"


def test_the_commit_line_says_the_tests_passed_after_an_automatic_fix():
    line = format_publish_gate({"mode": "fast", "passed": 3, "skipped": 0, "failed": 0,
                                "seconds": 4, "autofixed": True})
    assert line == "Publish gate: fast (3 passed, 0 skipped, 0 failed, 4s), after an automatic fix"


def test_the_dialog_starts_the_fix_instead_of_the_manual_screen():
    from pathlib import Path
    js = (Path(__file__).resolve().parents[1] / "src/web/static/js/git-sync.js").read_text(encoding="utf-8")
    assert "_rfStart(report, d, {mode, actionType, actionLabel, btnId" in js
    assert "fetch('/api/release-fix/start'" in js and "_rfResume" in js
