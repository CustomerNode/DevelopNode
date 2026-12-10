"""The Publish test gate copes instead of failing (src/web/routes/test_api.py).

It waits while changed files are still being written, saying why; it runs the
tests that failed in the parallel run again alone before calling the run
failed; and the commit's gate line records a rerun.  pytest itself is faked:
each fake run writes the JUnit report it is given.
"""
import json
import os
import subprocess
import threading
import time

import pytest
from flask import Flask

import web.routes.test_api as ta
from web.git_ops import format_publish_gate

JUNIT = """<testsuites><testsuite tests="{tests}" failures="{failures}" errors="0" skipped="0">{cases}</testsuite></testsuites>"""
PASS = '<testcase classname="tests.test_alpha" name="test_ok"/>'
FAIL = '<testcase classname="tests.test_alpha.TestBox" name="test_slow[a-1]"><failure>boom</failure></testcase>'
FAIL2 = '<testcase classname="tests.test_beta" name="test_other"><failure>boom</failure></testcase>'


class FakeRun:
    """A pytest that prints ``lines``, writes ``report`` and exits ``rc``."""
    def __init__(self, cmd, lines, report, rc, junit):
        self.cmd, self.pid, self.returncode = cmd, 4242, None
        self._lines, self._report, self._rc, self._junit = lines, report, rc, junit
        self.terminated = False

    @property
    def stdout(self):
        for line in self._lines:
            yield line + "\n"
        self._junit.write_text(self._report, encoding="utf-8")
        self.returncode = self._rc

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = 1

    kill = terminate


@pytest.fixture
def gate(tmp_path, monkeypatch):
    """A client, the list of fake pytest runs started, and a script for them."""
    monkeypatch.setenv("VIBENODE_PUBLISH_SMART", "1")
    monkeypatch.setenv("VIBENODE_TEST_REUSE", "0")
    root = tmp_path / "repo"
    (root / "tests").mkdir(parents=True)
    for name in ("test_alpha.py", "test_beta.py"):
        (root / "tests" / name).write_text("", encoding="utf-8")
    monkeypatch.setattr(ta, "_REPO_ROOT", root)
    monkeypatch.setattr(ta, "LAST_RUN_LOG", tmp_path / "run.log")
    monkeypatch.setattr(ta, "LAST_RUN_JUNIT", tmp_path / "run.xml")
    monkeypatch.setattr(ta, "LAST_RERUN_JUNIT", tmp_path / "rerun.xml")
    monkeypatch.setattr(ta, "_test_proc", None)
    monkeypatch.setattr(ta, "_run", None)
    monkeypatch.setattr(ta, "_parallel_args", lambda: [])
    monkeypatch.setattr(ta, "busy_files", lambda *a, **k: [])
    script, started = [], []
    real_popen = subprocess.Popen

    def fake_popen(cmd, *a, **kw):
        if not (isinstance(cmd, list) and "pytest" in cmd):
            return real_popen(cmd, *a, **kw)
        lines, report, rc = script.pop(0)
        junit = ta.LAST_RERUN_JUNIT if str(ta.LAST_RERUN_JUNIT) in cmd else ta.LAST_RUN_JUNIT
        p = FakeRun(cmd, lines, report, rc, junit)
        started.append(p)
        return p

    monkeypatch.setattr(ta.subprocess, "Popen", fake_popen)
    app = Flask("t")
    app.register_blueprint(ta.bp)
    yield app.test_client(), started, script
    run = ta._run
    if run is not None:
        with ta._run_cond:
            run["cancelled"] = True
            ta._run_cond.notify_all()
            ta._run_cond.wait_for(lambda: run["done"] is not None, timeout=10)


def _events(text):
    return [json.loads(p[6:]) for p in text.split("\n\n") if p.startswith("data: ")]


def _run(client):
    ev = _events(client.post("/api/run-tests", json={"mode": "full"}).get_data(as_text=True))
    return ev[-1], [e["line"] for e in ev if e["type"] == "line"]


# ── failed tests are run again alone ──────────────────────────────────────────

def test_tests_that_pass_alone_do_not_fail_the_publish(gate):
    client, started, script = gate
    script.append((["..F [100%]"], JUNIT.format(tests=3, failures=1, cases=PASS + PASS + FAIL), 1))
    script.append(([". [100%]"], JUNIT.format(tests=1, failures=0, cases=PASS), 0))
    done, lines = _run(client)
    assert done["ok"] is True and done["failed"] == 0 and done["rerun_passed"] == 1
    assert done["passed"] == 3
    # The rerun names exactly the failed test, in one process, with the mode's timeout.
    rerun = started[1].cmd
    assert rerun[-1] == "tests/test_alpha.py::TestBox::test_slow[a-1]"
    assert "-n" not in rerun and "--timeout=120" in rerun
    assert any(l.startswith("[tests] 1 test failed in the full run") for l in lines)
    assert "[rerun] . [100%]" in lines and "[tests] All 1 passed when run alone." in lines


def test_a_test_that_fails_again_alone_still_fails_the_publish(gate):
    client, started, script = gate
    script.append((["FF [100%]"], JUNIT.format(tests=2, failures=2, cases=FAIL + FAIL2), 1))
    script.append((["F. [100%]"], JUNIT.format(tests=2, failures=1, cases=FAIL + PASS), 1))
    done, lines = _run(client)
    assert done["ok"] is False and done["failed"] == 1 and done["rerun_passed"] == 1
    assert "[tests] 1 of 2 still failed when run alone." in lines


def test_a_rerun_that_ends_badly_without_a_report_proves_nothing(gate):
    client, started, script = gate
    script.append((["F [100%]"], JUNIT.format(tests=1, failures=1, cases=FAIL), 1))
    script.append((["crashed"], "not xml", 3))
    done, _ = _run(client)
    assert done["ok"] is False and done["failed"] == 1 and done["rerun_passed"] == 0


def test_too_many_failures_are_not_rerun(gate, monkeypatch):
    client, started, script = gate
    monkeypatch.setattr(ta, "RERUN_MAX", 1)
    script.append((["FF [100%]"], JUNIT.format(tests=2, failures=2, cases=FAIL + FAIL2), 1))
    done, _ = _run(client)
    assert done["ok"] is False and done["failed"] == 2 and len(started) == 1


def test_a_passing_run_is_never_rerun_and_off_means_off(gate, monkeypatch):
    client, started, script = gate
    script.append(([".. [100%]"], JUNIT.format(tests=2, failures=0, cases=PASS + PASS), 0))
    done, _ = _run(client)
    assert done["ok"] is True and done["rerun_passed"] == 0 and len(started) == 1
    monkeypatch.setenv("VIBENODE_PUBLISH_SMART", "0")
    script.append((["F [100%]"], JUNIT.format(tests=1, failures=1, cases=FAIL), 1))
    done, _ = _run(client)
    assert done["ok"] is False and len(started) == 2


def test_the_commit_says_how_many_passed_on_a_rerun():
    line = format_publish_gate({"mode": "full", "passed": 10, "skipped": 1, "failed": 0,
                                "seconds": 5, "rerun_passed": 3})
    assert line == "Publish gate: full (10 passed, 1 skipped, 0 failed, 5s), 3 passed when rerun alone"
    assert "rerun" not in format_publish_gate({"mode": "full", "passed": 1})


# ── the run waits while files are still being written ─────────────────────────

def test_busy_files_are_the_changed_files_written_just_now(tmp_path):
    r = tmp_path / "r"
    r.mkdir()
    git = lambda *a: subprocess.run(["git", "-C", str(r), *a], check=True, capture_output=True)
    git("init", "-q")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Test Person")
    for name in ("old.py", "same.py"):
        (r / name).write_text("x = 1\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-q", "-m", "start")
    (r / "old.py").write_text("x = 2\n", encoding="utf-8")
    (r / "new.py").write_text("y = 1\n", encoding="utf-8")
    past = time.time() - 600
    os.utime(r / "old.py", (past, past))          # changed, but long settled
    assert ta.busy_files(root=r, within=30) == ["new.py"]
    assert ta.busy_files(root=r, within=30, now=time.time() + 60) == []
    assert ta.busy_files(root=tmp_path / "not-a-repo") == []


def test_the_run_waits_for_edits_to_finish_and_says_so(gate, monkeypatch):
    client, started, script = gate
    monkeypatch.setattr(ta, "QUIET_POLL_S", 0.05)
    busy = {"files": ["src/web/static/js/sessions.js", "a.py", "b.py", "c.py"]}
    monkeypatch.setattr(ta, "busy_files", lambda *a, **k: list(busy["files"]))
    script.append(([". [100%]"], JUNIT.format(tests=1, failures=0, cases=PASS), 0))
    res = ta.start_run("full")
    run = res["run"]
    assert run["phase"] == "waiting" and not started
    assert run["lines"] == ["[tests] Waiting for edits in progress to finish: sessions.js, a.py, b.py "
                            "and 1 more changed in the last 30 seconds."]
    assert ta.run_in_progress()                                  # a second Publish joins it
    assert ta.start_run("full") == {"active": run}
    busy["files"] = []                                            # the other session is done
    with ta._run_cond:
        assert ta._run_cond.wait_for(lambda: run["done"] is not None, timeout=10)
    assert run["done"]["ok"] is True and len(started) == 1


def test_the_wait_gives_up_after_its_limit_and_runs_anyway(gate, monkeypatch):
    client, started, script = gate
    monkeypatch.setattr(ta, "QUIET_POLL_S", 0.05)
    monkeypatch.setattr(ta, "QUIET_MAX_WAIT_S", 0)
    monkeypatch.setattr(ta, "busy_files", lambda *a, **k: ["a.py"])
    script.append(([". [100%]"], JUNIT.format(tests=1, failures=0, cases=PASS), 0))
    run = ta.start_run("full")["run"]
    with ta._run_cond:
        assert ta._run_cond.wait_for(lambda: run["done"] is not None, timeout=10)
    assert run["done"]["ok"] is True
    assert "[tests] Files are still changing after 0 minutes; running on them as they are." in run["lines"]


def test_stop_during_the_wait_ends_the_run_and_starts_nothing(gate, monkeypatch):
    client, started, script = gate
    monkeypatch.setattr(ta, "QUIET_POLL_S", 5)
    monkeypatch.setattr(ta, "busy_files", lambda *a, **k: ["a.py"])
    run = ta.start_run("full")["run"]
    assert client.post("/api/cancel-tests").get_json()["ok"] is True
    with ta._run_cond:
        assert ta._run_cond.wait_for(lambda: run["done"] is not None, timeout=10)
    assert run["done"]["cancelled"] is True and run["done"]["ok"] is False and not started
    assert not ta.run_in_progress()


def test_the_background_run_never_waits(gate, monkeypatch):
    client, started, script = gate
    monkeypatch.setattr(ta, "busy_files", lambda *a, **k: ["a.py"])
    script.append(([". [100%]"], JUNIT.format(tests=1, failures=0, cases=PASS), 0))
    run = ta.start_run("full", source="prewarm")["run"]
    assert run["phase"] == "running" and len(started) == 1
    with ta._run_cond:
        assert ta._run_cond.wait_for(lambda: run["done"] is not None, timeout=10)
