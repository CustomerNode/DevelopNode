"""Durable Jobs: a job says how it ended, and the supervisor acts on it.

The registry, the result line and the decision code are real; the process
list and the launch are faked, as in tests/test_job_supervisor.py.  Each
launch gets its own log file, as a real launch does (the file name carries
the launch time).

What is held here:

* a job that ends on a failure line its done test does not match is reported
  as failed, never as finished;
* ``ok`` with nothing left and ``stopped`` end silently; everything else that
  is not relaunched reaches a person with the job's own counts;
* a relaunch happens only when the job asked for it, the registration allows
  it, no irreversible step was passed and the process is gone; it must finish
  more records than the try before, and waits between tries;
* a result line that cannot be read is never guessed at;
* a launch is judged by what it wrote itself: the ending of the run before
  is not read again, and a resumed job that writes less than its first run
  still counts as moving.
"""

from __future__ import annotations

import itertools
import json
import threading
import time
from pathlib import Path

import pytest

from engine import durable_jobs as dj
from engine import job_supervisor as js


class FakeInfo:
    def __init__(self):
        self.entries = []
        self._lock = threading.Lock()


class FakeManager:
    def __init__(self):
        self.pushes = []
        self.emitted = []
        self._lock = threading.Lock()
        self._sessions = {"sess-1": FakeInfo()}
        self._push_callback = lambda ev, data: self.pushes.append((ev, data))

    def _emit_entry(self, sid, entry, index):
        self.emitted.append((sid, entry.text, index))


class World:
    def __init__(self, tmp_path):
        self.reg = tmp_path / "jobs.json"
        self.dir = tmp_path
        self.procs = []
        self.launches = []
        self.now = time.time()      # launches are stamped with the real clock
        self.sm = FakeManager()

    def launch(self, command, cwd, log_path, env):
        self.launches.append((command, log_path))
        Path(log_path).touch()          # a real launch appends; it never empties a log
        return {"ok": True, "pid": 42, "launcher": "", "error": ""}

    def supervisor(self):
        return js.JobSupervisor(self.sm, proc_lister=lambda: self.procs,
                                launch=self.launch, path=self.reg, clock=lambda: self.now)

    def register(self, **over):
        fields = dict(name="free sources", command="python -u sources.py --all",
                      cwd=str(self.dir), done_test=r"^RESULT \{", session_id="sess-1",
                      job_id="src", log_path=str(self.dir / "src-{ts}.log"))
        fields.update(over)
        return dj.run_job(launch=self.launch, path=self.reg, **fields)

    def job(self):
        return dj.get_job("src", self.reg)

    def write(self, text):
        with Path(self.job()["last_log"]).open("a") as fh:
            fh.write(text)

    def result(self, **fields):
        self.write("RESULT " + json.dumps(fields) + "\n")


@pytest.fixture
def w(tmp_path, monkeypatch):
    monkeypatch.setattr(js, "find_session", lambda rec: None)
    # Every launch writes its own log, as launches seconds apart do.
    real, count = dj.expand_log_path, itertools.count(1)
    monkeypatch.setattr(dj, "expand_log_path",
                        lambda rec, ts=None: real(rec, 0 if ts == 0 else next(count)))
    return World(tmp_path)


def tick(w, sup, seconds=600):
    w.now += seconds
    return sup.tick()[0]


# ── A failure is never read as finished ──────────────────────────────────

@pytest.mark.parametrize("ending,state", [
    ("JOB DONE failed", "failed"),
    ("SOURCES DONE failed: 12 companies, 40 facts, $0.00", "failed"),
    ("JOB DONE done", "finished"),
    ("JOB DONE trial_done", "finished"),
    ("SOURCES DONE stopped: 3 companies, 9 facts, $0.00", "finished"),
])
def test_an_end_marker_that_names_good_endings_reports_a_failure(w, ending, state):
    """A job that prints its end marker on every ending is registered with the
    good endings only; its failure line then raises the failed notice."""
    w.register(done_test=r"^(JOB|SOURCES) DONE (done|trial_done|stopped)", resumable=False)
    w.write("company 12 of 40\n" + ending + "\n")
    d = tick(w, w.supervisor())
    assert w.job()["state"] == state, d
    assert len(w.launches) == 1
    assert [ev for ev, _ in w.sm.pushes] == (["job_needs_person"] if state == "failed" else [])


# ── What each result does ────────────────────────────────────────────────

def test_ok_with_nothing_left_finishes_silently_and_keeps_its_measures(w):
    w.register()
    w.result(state="ok", requested=40, processed=40, successful=38, errors=2, remaining=0,
             cost_usd=0.25, calls=3, tokens=9000, seconds=310, external={"pages_fetched": 120})
    d = tick(w, w.supervisor())
    assert d["action"] == "finish"
    rec = w.job()
    assert rec["state"] == "finished" and rec["reason"] == ""
    assert rec["result"]["processed"] == 40 and rec["result"]["cost_usd"] == 0.25
    assert rec["result"]["external"] == {"pages_fetched": 120}
    assert rec["run_seconds"] == int(w.now - rec["registered_at"]) and rec["run_seconds"] > 0
    assert w.sm.pushes == [] and w.sm.emitted == [] and len(w.launches) == 1


def test_stopped_on_purpose_is_respected_and_tells_nobody(w):
    w.register()
    w.result(state="stopped", relaunch=True, processed=7, remaining=33)
    d = tick(w, w.supervisor())
    assert d["action"] == "finish"
    rec = w.job()
    assert rec["state"] == "finished" and rec["reason"] == "stopped on purpose"
    assert w.sm.pushes == [] and len(w.launches) == 1, "a stop is never undone by a relaunch"


def test_failed_without_a_relaunch_request_reaches_a_person_with_the_counts(w):
    w.register()
    w.result(state="failed", requested=100, processed=40, errors=3, remaining=60,
             note="the source   site refused every request")
    d = tick(w, w.supervisor())
    assert d["action"] == "fail"
    rec = w.job()
    assert rec["state"] == "failed" and len(w.launches) == 1
    assert "40 of 100 processed, 3 errors, 60 remaining" in rec["reason"]
    assert "the source site refused every request" in rec["reason"]
    assert "did not ask to be relaunched" in rec["reason"]
    (ev, data), = w.sm.pushes
    assert ev == "job_needs_person" and data["state"] == "failed" and data["reason"] == rec["reason"]


def test_partial_without_a_relaunch_request_needs_a_person(w):
    w.register()
    w.result(state="partial", processed=40, remaining=60)
    assert tick(w, w.supervisor())["action"] == "needs_person"
    assert w.job()["state"] == "needs_person" and len(w.sm.pushes) == 1


def test_ok_with_work_remaining_is_not_finished(w):
    w.register()
    w.result(state="ok", processed=40, remaining=5)
    d = tick(w, w.supervisor())
    assert d["action"] == "needs_person" and "5 remaining" in d["reason"]
    assert w.job()["state"] == "needs_person"


def test_a_job_can_ask_for_a_person_whatever_its_state(w):
    w.register()
    w.result(state="ok", processed=40, remaining=0, needs_person=True, note="two records disagree")
    d = tick(w, w.supervisor())
    assert d["action"] == "needs_person" and "two records disagree" in d["reason"]
    assert len(w.sm.pushes) == 1


# ── Relaunch on request, inside its limits ───────────────────────────────

def test_a_safe_job_is_relaunched_and_finishes_without_a_notice(w):
    w.register()
    w.result(state="partial", relaunch=True, requested=100, processed=40, remaining=60)
    sup = w.supervisor()
    d = tick(w, sup)
    assert d["action"] == "relaunch" and len(w.launches) == 2
    rec = w.job()
    assert rec["state"] == "relaunched" and rec["result"]["processed"] == 40
    assert rec["relaunches_without_progress"] == 0 and rec["result_tries"] == 0
    assert w.launches[1][1] != w.launches[0][1], "the new launch writes its own log"

    # The new launch is running: the result of the run before is not read again.
    w.procs = ["python -u sources.py --all"]
    assert tick(w, sup, 30)["action"] == "alive" and len(w.launches) == 2
    w.procs = []
    w.result(state="ok", requested=100, processed=100, remaining=0)
    assert tick(w, sup)["action"] == "finish"
    assert w.job()["state"] == "finished" and w.sm.pushes == [] and len(w.launches) == 2
    assert len(w.sm.emitted) == 1, "the launching session is told of the relaunch once"


def test_the_same_failure_three_times_stops_the_relaunches(w):
    """Each try ends on the same record: no more records are finished, so
    after three relaunches in a row it reaches a person."""
    w.register()
    sup = w.supervisor()
    w.result(state="failed", relaunch=True, processed=40, remaining=60, errors=1)
    assert tick(w, sup)["action"] == "relaunch"          # the first result always counts
    for tries in (1, 2):
        w.result(state="failed", relaunch=True, processed=40, remaining=60, errors=1)
        assert tick(w, sup)["action"] == "relaunch"
        assert w.job()["result_tries"] == tries
    w.result(state="failed", relaunch=True, processed=40, remaining=60, errors=1)
    d = tick(w, sup)
    assert d["action"] == "needs_person" and "3 times in a row" in d["reason"]
    assert w.job()["state"] == "needs_person" and len(w.launches) == 4
    assert [ev for ev, _ in w.sm.pushes] == ["job_needs_person"]
    assert sup.tick() == [], "and it is asked once"


def test_tries_that_finish_more_records_keep_their_relaunches(w):
    w.register()
    sup = w.supervisor()
    for done in range(10, 90, 10):
        w.result(state="partial", relaunch=True, processed=done, remaining=100 - done)
        assert tick(w, sup)["action"] == "relaunch", done
        assert w.job()["result_tries"] == 0
    assert len(w.launches) == 9 and w.sm.pushes == []


def test_fewer_left_counts_as_progress_when_each_try_counts_its_own_records(w):
    w.register()
    sup = w.supervisor()
    for done, left in ((40, 60), (30, 30), (25, 5)):
        w.result(state="partial", relaunch=True, processed=done, remaining=left)
        assert tick(w, sup)["action"] == "relaunch"
        assert w.job()["result_tries"] == 0


def test_results_with_no_counts_show_no_progress(w):
    w.register()
    sup = w.supervisor()
    for _ in range(3):
        w.result(state="partial", relaunch=True)
        assert tick(w, sup)["action"] == "relaunch"
    w.result(state="partial", relaunch=True)
    assert tick(w, sup)["action"] == "needs_person" and len(w.launches) == 4


def test_a_job_that_fails_at_once_waits_before_its_next_try(w):
    w.register()
    sup = w.supervisor()
    w.result(state="failed", relaunch=True, processed=0)
    assert tick(w, sup, seconds=10)["action"] == "wait"
    assert w.job()["state"] == "running" and len(w.launches) == 1
    assert w.job()["result"] is None, "a result only waited on is not kept, or it would be set against itself"
    assert tick(w, sup, seconds=dj.RESULT_RELAUNCH_WAIT_SECONDS)["action"] == "relaunch"
    assert len(w.launches) == 2 and w.job()["result_tries"] == 0


def test_a_paid_step_wins_over_a_relaunch_request(w):
    w.register(irreversible_after="ledger reserved one call")
    w.write("company 3\nledger reserved one call\n")
    w.result(state="failed", relaunch=True, processed=2, remaining=38)
    d = tick(w, w.supervisor())
    assert d["action"] == "needs_person" and "irreversible" in d["reason"]
    rec = w.job()
    assert rec["state"] == "needs_person" and len(w.launches) == 1
    assert rec["irreversible_seen_at"], "the step is kept on the record"
    assert len(w.sm.pushes) == 1


def test_a_job_registered_as_never_relaunched_is_not_relaunched_on_request(w):
    w.register(resumable=False)
    w.result(state="partial", relaunch=True, processed=40, remaining=60)
    d = tick(w, w.supervisor())
    assert d["action"] == "needs_person" and "never relaunched" in d["reason"]
    assert len(w.launches) == 1


def test_no_relaunch_while_the_process_is_still_there(w):
    w.register()
    w.result(state="partial", relaunch=True, processed=40, remaining=60)
    w.procs = ["python -u sources.py --all"]
    sup = w.supervisor()
    assert tick(w, sup)["action"] == "alive" and len(w.launches) == 1
    w.procs = []
    assert tick(w, sup, 30)["action"] == "relaunch" and len(w.launches) == 2


def test_no_relaunch_when_the_process_list_cannot_be_read(w):
    w.register()
    w.result(state="partial", relaunch=True, processed=40, remaining=60)
    sup = js.JobSupervisor(w.sm, proc_lister=lambda: None, launch=w.launch,
                           path=w.reg, clock=lambda: w.now)
    assert tick(w, sup)["action"] == "unknown" and len(w.launches) == 1
    # A clean ending needs no process list.
    w.result(state="ok", processed=100, remaining=0)
    assert tick(w, sup)["action"] == "finish"


def test_a_job_a_person_left_alone_ends_without_a_notice_or_a_relaunch(w):
    w.register()
    w.procs = ["python -u sources.py --all"]
    sup = w.supervisor()
    assert tick(w, sup)["action"] == "alive"
    dj.leave_job("src", path=w.reg)
    w.procs = []
    w.result(state="failed", relaunch=True, processed=1, remaining=9)
    assert tick(w, sup)["action"] == "left"
    assert w.job()["state"] == "failed" and w.sm.pushes == [] and len(w.launches) == 1


def test_a_person_s_relaunch_gives_fresh_tries(w):
    w.register()
    sup = w.supervisor()
    for _ in range(4):
        w.result(state="failed", relaunch=True, processed=40, remaining=60)
        tick(w, sup)
    assert w.job()["state"] == "needs_person"
    rec, res = dj.relaunch_job("src", by="user", launch=w.launch, path=w.reg)
    assert res["ok"] and rec["result_tries"] == 0 and rec["state"] == "relaunched"
    w.result(state="failed", relaunch=True, processed=40, remaining=60)
    assert tick(w, sup)["action"] == "relaunch", "one more try, counted from one"
    assert w.job()["result_tries"] == 1


# ── A line that cannot be read ───────────────────────────────────────────

@pytest.mark.parametrize("line", [
    'RESULT {"state": "ok", "processed": 40',                 # cut short
    'RESULT {"state": "done"}',                               # not a state
    'RESULT {"state": "ok", "remaining": "12"}',              # a count as text
    'RESULT {"state": "partial", "relaunch": "yes"}',         # not true or false
    'RESULT {"state": "ok", "processed": -1}',
    'RESULT {"state": "ok", "cost_usd": NaN}',
    'RESULT {"state": "ok", "processed": true}',
    'RESULT {"state": "ok", "external": {"pages": "many"}}',
    'RESULT {"state": "ok", "note": 7}',
    'RESULT {}',
])
def test_an_unreadable_result_line_is_never_guessed_at(w, line):
    w.register()
    w.write(line + "\n")
    d = tick(w, w.supervisor())
    assert d["action"] == "needs_person" and "cannot be read" in d["reason"], d
    assert w.job()["state"] == "needs_person" and len(w.launches) == 1
    assert len(w.sm.pushes) == 1


def test_parse_result_keeps_known_fields_only():
    got = dj.parse_result(json.dumps({"state": "partial", "relaunch": True, "processed": 4,
                                      "secret_plan": "x", "note": "a  b\n c" + "!" * 400}))
    assert got["state"] == "partial" and got["relaunch"] is True and got["processed"] == 4
    assert "secret_plan" not in got
    assert got["note"].startswith("a b c") and len(got["note"]) == dj.RESULT_NOTE_CHARS
    assert dj.parse_result('{"state": "ok"}') == {"state": "ok", "relaunch": False}
    assert dj.parse_result("[1, 2]")["unreadable"]
    too_many = {"k%d" % i: 1 for i in range(dj.RESULT_EXTERNAL_MAX + 1)}
    assert dj.parse_result(json.dumps({"state": "ok", "external": too_many}))["unreadable"]


def test_the_last_result_line_is_the_one_that_counts(w):
    w.register()
    w.result(state="failed", processed=1)
    w.write("retrying inside the job\n")
    w.result(state="ok", processed=40, remaining=0)
    w.write("closing the database\n")
    assert tick(w, w.supervisor())["action"] == "finish"


def test_a_job_without_a_result_line_is_judged_by_its_done_test_alone(w):
    w.register(done_test="ALL DONE")
    w.write("ALL DONE\n")
    d = tick(w, w.supervisor())
    assert d["action"] == "finish" and w.job()["result"] is None


# ── A launch is judged by what it wrote itself ───────────────────────────

def test_a_job_that_appends_to_one_log_is_not_judged_by_its_earlier_ending(w):
    log = w.dir / "fixed.log"
    w.register(log_path=str(log))
    w.result(state="partial", relaunch=True, processed=40, remaining=60)
    sup = w.supervisor()
    assert tick(w, sup)["action"] == "relaunch" and len(w.launches) == 2
    assert w.job()["last_log"] == str(log), "the same file again"

    # Running, nothing new written: not done, and not relaunched a second time.
    w.procs = ["python -u sources.py --all"]
    assert tick(w, sup, 30)["action"] == "alive"
    # It dies before writing anything: an ordinary death, not "the job asked".
    w.procs = []
    d = tick(w, sup, 30)
    assert d["action"] == "relaunch" and "process absent" in d["reason"]
    assert w.job()["relaunches_without_progress"] == 1

    w.result(state="ok", processed=100, remaining=0)
    assert tick(w, sup)["action"] == "finish" and w.job()["result"]["processed"] == 100


def test_a_finished_job_a_person_relaunches_is_not_finished_again_at_once(w):
    log = w.dir / "fixed.log"
    w.register(log_path=str(log), done_test="ALL DONE")
    w.write("ALL DONE\n")
    sup = w.supervisor()
    assert tick(w, sup)["action"] == "finish"
    dj.relaunch_job("src", by="user", launch=w.launch, path=w.reg)
    w.procs = ["python -u sources.py --all"]
    assert tick(w, sup, 30)["action"] == "alive", "the old ALL DONE is not this launch's"
    w.write("ALL DONE\n")
    assert tick(w, sup, 30)["action"] == "finish"


def test_a_resumed_job_that_writes_less_than_its_first_run_still_counts_as_moving(w):
    """The first run wrote a long log.  Each relaunch writes its own, shorter
    log: its size is that launch's output, not a shortfall against the first."""
    w.register(done_test="ALL DONE")
    sup = w.supervisor()
    w.write("x" * 10_000 + "\n")
    assert tick(w, sup)["action"] == "relaunch"           # the first death
    for _ in range(5):
        w.write("resumed at record 400\n" + "y" * 2_000 + "\n")
        d = tick(w, sup)                                  # lived ten minutes each time
        assert d["action"] == "relaunch" and "no progress" not in d["reason"], d
        assert w.job()["relaunches_without_progress"] == 1
    assert w.sm.pushes == [] and len(w.launches) == 7


def test_a_relaunch_that_writes_nothing_is_still_no_progress(w):
    w.register(done_test="ALL DONE")
    sup = w.supervisor()
    w.write("x" * 10_000 + "\n")
    assert tick(w, sup)["action"] == "relaunch"
    for streak in (2, 3):
        assert tick(w, sup)["action"] == "relaunch"       # lived, wrote nothing
        assert w.job()["relaunches_without_progress"] == streak
    assert tick(w, sup)["action"] == "needs_person"


def test_a_record_relaunched_before_the_log_was_noted_keeps_the_old_comparison(w):
    w.register(done_test="ALL DONE")
    sup = w.supervisor()
    assert tick(w, sup)["action"] == "relaunch"
    with dj.edit_registry(w.reg) as reg:                  # as an older version left it
        reg["jobs"]["src"].pop("log_at_relaunch")
        reg["jobs"]["src"].pop("done_floor")
        reg["jobs"]["src"]["log_size_at_relaunch"] = 500
    w.write("z" * 100)
    d = tick(w, sup)
    assert d["action"] == "relaunch" and "no progress" in d["reason"]
    assert dj.output_since_relaunch(w.job()) >= 0
