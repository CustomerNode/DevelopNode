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
    assert 0 <= rec["run_seconds"] < 5, \
        "it ended at once: the ten minutes before a pass found it are not time it ran"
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
    assert rec["relaunches_without_progress"] == 1 and rec["result_tries"] == 0, \
        "a relaunch the job asked for is counted like any other"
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
    assert w.job()["relaunches_without_progress"] == 2, "one count: the relaunch it asked for, then this one"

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


# ── Guarantees, each held on every path that could break it ──────────────

CMD = "python -u sources.py --all"


def by_id(decisions):
    return {d["id"]: d for d in decisions}


def test_no_later_launch_is_judged_by_an_earlier_ending_on_one_log(w):
    """Every relaunch starts a fresh boundary in a log that is appended to,
    whether or not the launch before it reached its done test."""
    log = w.dir / "fixed.log"
    w.register(log_path=str(log), done_test="ALL DONE")
    w.write("ALL DONE\n")
    sup = w.supervisor()
    assert tick(w, sup)["action"] == "finish"
    dj.relaunch_job("src", by="user", launch=w.launch, path=w.reg)     # launch 2
    assert tick(w, sup)["action"] == "relaunch"                        # it died: launch 3
    w.procs = [CMD]
    d = tick(w, sup, 30)
    assert d["action"] == "alive" and w.job()["state"] == "relaunched", \
        "launch 3 wrote nothing: launch 1's ALL DONE is not its ending"
    w.procs = []
    w.write("ALL DONE\n")
    assert tick(w, sup, 30)["action"] == "finish"


def test_a_result_from_two_launches_back_is_never_read_again(w):
    log = w.dir / "fixed.log"
    w.register(log_path=str(log))
    w.result(state="partial", relaunch=True, processed=40, remaining=60)
    sup = w.supervisor()
    assert tick(w, sup)["action"] == "relaunch"                        # the job asked
    assert tick(w, sup)["action"] == "relaunch"                        # launch 2 died silent
    d = tick(w, sup)                                                   # launch 3 died silent
    assert "process absent" in d["reason"], "launch 1's result is not launch 3's: %r" % d


def test_a_log_written_anew_is_read_whole(w):
    """A done file the job rewrites (a state file) is not an appended log:
    past the old boundary there may be nothing, and the ending is before it."""
    log = w.dir / "fixed.log"
    w.register(log_path=str(log), done_test="ALL DONE")
    w.write("x" * 5000 + "\nALL DONE\n")
    sup = w.supervisor()
    assert tick(w, sup)["action"] == "finish"
    dj.relaunch_job("src", by="user", launch=w.launch, path=w.reg)
    log.write_text("ALL DONE\n" + "y" * 6000 + "\n")                   # written anew, and longer
    assert dj.output_since_relaunch(w.job()) == log.stat().st_size, "all of it is this launch's"
    assert tick(w, sup, 30)["action"] == "finish", "the ending sits before the old boundary"


def test_a_job_s_refusal_holds_without_its_done_marker(w):
    """The job said repeating it is not safe.  That holds even when its
    registered done test never matched."""
    w.register(done_test="JOB DONE")
    w.result(state="failed", relaunch=False, processed=3, remaining=9)
    d = tick(w, w.supervisor())
    assert d["action"] == "fail" and "did not ask to be relaunched" in d["reason"], d
    assert len(w.launches) == 1 and w.job()["state"] == "failed"
    assert [ev for ev, _ in w.sm.pushes] == ["job_needs_person"]


def test_a_result_without_the_done_marker_waits_for_the_process_to_go(w):
    w.register(done_test="JOB DONE")
    w.result(state="failed", relaunch=False)
    w.procs = [CMD]
    assert tick(w, w.supervisor())["action"] == "alive"


@pytest.mark.parametrize("ending", [
    'RESULT {"state": "ok", "processed": 9, "remaining": 0}',
    'RESULT {"state": "stopped"}',
    'RESULT {"state": "failed", "needs_person": true}',
    'RESULT {"state": "ok", "processed": 9',                           # cannot be read
])
def test_an_irreversible_step_is_kept_whatever_the_ending(w, ending):
    """The step and the ending can both land between two passes.  The step is
    kept on the record all the same, so a later launch with a new log is
    still never relaunched blind."""
    w.register(irreversible_after="charged the card")
    w.write("charged the card\n" + ending + "\n")
    sup = w.supervisor()
    tick(w, sup)
    assert w.job()["irreversible_seen_at"], "the step was passed: %r" % w.job()["state"]
    dj.relaunch_job("src", by="user", launch=w.launch, path=w.reg,     # a person's own decision,
                    past_step="charged the card")                      # asked twice
    d = tick(w, sup)                                                   # the new launch died
    assert d["action"] == "needs_person" and "irreversible" in d["reason"], d
    assert len(w.launches) == 2


def test_a_done_marker_with_an_irreversible_step_keeps_the_step_too(w):
    w.register(done_test="ALL DONE", irreversible_after="charged the card")
    w.write("charged the card\nALL DONE\n")
    assert tick(w, w.supervisor())["action"] == "finish"
    assert w.job()["irreversible_seen_at"]


@pytest.mark.parametrize("line", [
    'RESULT {"state": "ok", "processed": ' + "9" * 400 + "}",          # too large for a float
    'RESULT {"state": "ok", "external": ' + "[" * 100_000,             # nested past any limit
], ids=["too-large-number", "nested-past-any-limit"])   # a 100k-character id cannot go in PYTEST_CURRENT_TEST on Windows
def test_a_malformed_result_stops_no_other_job(w, line):
    w.register()
    dj.run_job(launch=w.launch, path=w.reg, name="healthy", command="python healthy.py",
               cwd=str(w.dir), done_test="ALL DONE", job_id="ok", log_path=str(w.dir / "ok-{ts}.log"))
    w.write(line + "\n")
    w.procs = ["python healthy.py"]
    w.now += 600
    d = by_id(w.supervisor().tick())
    assert d["ok"]["action"] == "alive"
    assert d["src"]["action"] == "needs_person" and "cannot be read" in d["src"]["reason"]


def test_one_job_s_broken_decision_leaves_the_others_supervised(w, monkeypatch):
    w.register()
    dj.run_job(launch=w.launch, path=w.reg, name="healthy", command="python healthy.py",
               cwd=str(w.dir), done_test="ALL DONE", job_id="ok", log_path=str(w.dir / "ok-{ts}.log"))
    real = dj.parse_progress
    monkeypatch.setattr(dj, "parse_progress",
                        lambda rec: 1 / 0 if rec["id"] == "src" else real(rec))
    w.procs = ["python healthy.py", CMD]
    w.now += 600
    d = by_id(w.supervisor().tick())
    assert d["ok"]["action"] == "alive" and d["src"]["action"] == "unknown"
    assert w.job()["state"] == "running", "nothing is decided for the job that could not be read"


def test_a_result_still_being_written_is_waited_for(w):
    w.register()
    w.write('RESULT {"state": "ok", "proc')                            # the line is not whole yet
    w.procs = [CMD]
    sup = w.supervisor()
    d = tick(w, sup)
    assert d["action"] == "alive" and w.job()["state"] == "running" and w.sm.pushes == []
    w.write('essed": 9, "remaining": 0}\n')
    w.procs = []
    assert tick(w, sup, 30)["action"] == "finish" and w.sm.pushes == []


def test_a_result_cut_short_reaches_a_person_once_the_process_is_gone(w):
    w.register()
    w.write('RESULT {"state": "ok", "proc')
    assert tick(w, w.supervisor())["action"] == "needs_person"


def test_a_first_result_is_not_progress_for_a_job_already_out_of_tries(w):
    """Relaunches without progress are counted once, whichever way each was
    asked for: a job that starts writing results gets no extra tries."""
    w.register()
    sup = w.supervisor()
    for streak in (1, 2, 3):
        assert tick(w, sup)["action"] == "relaunch"                    # died, wrote nothing
        assert w.job()["relaunches_without_progress"] == streak
    w.result(state="partial", relaunch=True)
    d = tick(w, sup)
    assert d["action"] == "needs_person" and len(w.launches) == 4, d


def test_a_result_relaunch_and_a_silent_death_share_one_count(w):
    w.register()
    sup = w.supervisor()
    w.result(state="failed", relaunch=True, processed=4, remaining=6)
    assert tick(w, sup)["action"] == "relaunch"                        # first run: counts
    assert tick(w, sup)["action"] == "relaunch"                        # died silent
    w.result(state="failed", relaunch=True, processed=4, remaining=6)
    assert tick(w, sup)["action"] == "relaunch"                        # same record again
    assert w.job()["relaunches_without_progress"] == 3
    assert tick(w, sup)["action"] == "needs_person" and len(w.launches) == 4


def test_counts_from_an_earlier_launch_are_not_kept_as_this_ending_s(w):
    w.register()
    sup = w.supervisor()
    w.result(state="partial", relaunch=True, processed=40, remaining=60)
    assert tick(w, sup)["action"] == "relaunch"
    w.write('RESULT {"state": "ok", "proc\n')
    assert tick(w, sup)["action"] == "needs_person"
    assert w.job()["result"] is None, "the launch that ended reported nothing readable"


def test_a_relaunch_clears_the_ending_s_time(w):
    w.register()
    sup = w.supervisor()
    w.result(state="ok", processed=9, remaining=0)
    assert tick(w, sup)["action"] == "finish" and w.job()["ended_at"]
    rec, _ = dj.relaunch_job("src", by="user", launch=w.launch, path=w.reg)
    assert rec["ended_at"] is None and rec["run_seconds"] is None


def test_run_time_is_the_time_it_ran_not_the_time_since_it_was_registered(w):
    """Seen running for ten minutes, then the machine is off for a day and the
    job is found ended: it ran ten minutes."""
    w.register()
    w.procs = [CMD]
    sup = w.supervisor()
    assert tick(w, sup, 600)["action"] == "alive"
    w.procs = []
    w.result(state="ok", processed=9, remaining=0)
    assert tick(w, sup, 86_400)["action"] == "finish"
    assert 590 <= w.job()["run_seconds"] <= 700, w.job()["run_seconds"]


def test_run_time_adds_up_over_relaunches_and_leaves_the_waits_out(w):
    w.register()
    w.procs = [CMD]
    sup = w.supervisor()
    assert tick(w, sup, 300)["action"] == "alive"
    w.procs = []
    w.result(state="partial", relaunch=True, processed=4, remaining=6)
    assert tick(w, sup, 7_200)["action"] == "relaunch"                 # found two hours later
    w.procs = [CMD]
    launched = w.job()["last_launch_at"]
    w.now = launched + 200
    assert sup.tick()[0]["action"] == "alive"
    w.procs = []
    w.result(state="ok", processed=10, remaining=0)
    w.now = launched + 9_000
    assert sup.tick()[0]["action"] == "finish"
    assert 480 <= w.job()["run_seconds"] <= 620, w.job()["run_seconds"]


@pytest.mark.parametrize("raw,expected", [
    ('{"state": "ok", "remaining": null, "note": null, "external": null}', {"state": "ok", "relaunch": False}),
    ('{"state": "ok", "relaunch": null}', None),                       # safety is never guessed
    ('{"state": "ok", "needs_person": null}', None),
])
def test_null_means_not_given_except_for_the_two_switches(raw, expected):
    got = dj.parse_result(raw)
    assert (got == expected) if expected else got.get("unreadable"), got


# ── Without its done marker a result can hold a relaunch back, no more ────

def test_a_result_cut_short_without_the_done_marker_is_not_relaunched(w):
    """The job died while writing its result.  What it was saying about a
    relaunch is unknown, and what is safe is never guessed."""
    w.register(done_test="JOB DONE")
    w.write('RESULT {"state": "failed", "relaunch": fal')
    d = tick(w, w.supervisor())
    assert d["action"] == "needs_person" and "cannot be read" in d["reason"], d
    assert len(w.launches) == 1


@pytest.mark.parametrize("ending", [
    'RESULT {"state": "ok"}\nTraceback (most recent call last):\n  boom\n',
    'RESULT {"state": "ok", "processed": 9, "remaining": 0}\n',
    'RESULT {"state": "stopped"}\n',
])
def test_a_result_never_finishes_a_job_whose_done_marker_is_missing(w, ending):
    """A result line for one piece of the work, then a crash: the registered
    done test never matched, so the job is not recorded as finished."""
    w.register(done_test="JOB DONE")
    w.write(ending)
    d = tick(w, w.supervisor())
    assert d["action"] == "needs_person" and "done marker never appeared" in d["reason"], d
    assert w.job()["state"] == "needs_person" and len(w.launches) == 1


def test_a_result_that_says_a_relaunch_is_safe_holds_without_the_done_marker(w):
    w.register(done_test="JOB DONE")
    w.result(state="partial", relaunch=True, processed=4, remaining=6)
    d = tick(w, w.supervisor())
    assert d["action"] == "relaunch" and "as it asked" in d["reason"], d


def test_a_job_with_no_result_line_and_no_done_marker_is_relaunched_as_ever(w):
    w.register(done_test="JOB DONE")
    w.write("company 3 of 40\nTraceback (most recent call last):\n  boom\n")
    d = tick(w, w.supervisor())
    assert d["action"] == "relaunch" and "process absent" in d["reason"], d


def test_the_done_marker_and_the_result_come_from_one_look_at_the_file(w, monkeypatch):
    """Two looks can see two versions of a file that is being written anew: a
    done marker from one and no result from the other reads as a clean end."""
    w.register()
    w.result(state="failed", relaunch=False, processed=1, remaining=9)
    real, looks = dj.read_tail, []

    def changing(path, *args, **kwargs):
        looks.append(path)
        return real(path, *args, **kwargs) if len(looks) == 1 else ""

    monkeypatch.setattr(dj, "read_tail", changing)
    d = tick(w, w.supervisor())
    assert d["action"] == "fail", d


# ── The irreversible step, however far behind the ending ─────────────────

def test_an_irreversible_step_far_behind_the_ending_is_still_kept(w):
    """The step, then more output than the tail holds, then a clean ending,
    all between two passes."""
    w.register(irreversible_after="charged the card")
    w.write("charged the card\n" + ("x" * 99 + "\n") * 4000)
    w.result(state="ok", processed=9, remaining=0)
    assert tick(w, w.supervisor())["action"] == "finish"
    assert w.job()["irreversible_seen_at"]


# ── The boundary's digest belongs to one launch and covers what it can ───

def test_a_digest_from_another_launch_is_not_set_against_this_boundary(w):
    """A relaunch written by older code moves the boundary and keeps no
    digest.  A digest left from an earlier launch says nothing about it, even
    at the same byte: the boundary is then trusted on file and length, as
    that code trusted it, and never read as a file written anew."""
    log = w.dir / "fixed.log"
    w.register(log_path=str(log), done_test="ALL DONE")
    w.write("ALL DONE\n")
    sup = w.supervisor()
    assert tick(w, sup)["action"] == "finish"
    dj.relaunch_job("src", by="user", launch=w.launch, path=w.reg)     # digest kept for byte 9
    log.write_text("ALL GONE\n")                                       # the launch wrote its own 9 bytes
    with dj.edit_registry(w.reg) as reg:                               # then older code relaunched it
        rec = reg["jobs"]["src"]
        rec["relaunch_count"] += 1
        rec["log_size_at_relaunch"] = rec["done_floor"] = 9
    assert dj._floor(w.job(), str(log)) == 9


def test_a_file_written_anew_that_keeps_its_closing_lines_is_read_whole(w):
    """Same length, same closing lines, another beginning: the digest covers
    more than the last line or two, so this is seen as written anew."""
    log = w.dir / "state.txt"
    closing = "-- end of the notes, the same closing words every time --\n" * 2
    w.register(log_path=str(log), done_test="ALL DONE")
    w.write("step 1 of 3\n" + closing)
    sup = w.supervisor()
    assert tick(w, sup)["action"] == "relaunch"
    log.write_text("ALL DONE 3!\n" + closing)
    assert tick(w, sup, 30)["action"] == "finish"


# ── A relaunch that cannot start ─────────────────────────────────────────

def test_a_relaunch_that_cannot_start_is_an_ending_of_its_own(w):
    w.register()
    w.result(state="partial", relaunch=True, processed=40, remaining=60)
    assert tick(w, w.supervisor())["action"] == "relaunch"             # launch 2, which dies silent
    broken = js.JobSupervisor(w.sm, proc_lister=lambda: w.procs, path=w.reg, clock=lambda: w.now,
                              launch=lambda *a: {"ok": False, "pid": 0, "error": "no such program"})
    assert tick(w, broken)["action"] == "relaunch"
    rec = w.job()
    assert rec["state"] == "failed" and "no such program" in rec["reason"]
    assert rec["result"] is None, "launch 2 reported nothing; launch 1's counts are not this ending's"
    assert rec["ended_at"] and isinstance(rec["run_seconds"], int)


def test_a_launch_s_time_is_added_once_whatever_happens_to_the_next_start(w):
    env = w.dir / "job.env"
    env.write_text("MODE=all\n")
    w.register(env_file=str(env))
    w.procs = [CMD]
    sup = w.supervisor()
    assert tick(w, sup, 300)["action"] == "alive"
    w.procs = []
    env.unlink()                                                       # the next start cannot read it
    assert tick(w, sup, 300)["action"] == "relaunch"
    assert w.job()["state"] == "failed" and "env_file" in w.job()["reason"]
    for _ in range(2):                                                 # two more tries, on this test's clock
        with dj.edit_registry(w.reg) as reg:
            dj.apply_relaunch(reg["jobs"]["src"], by="user", launch=w.launch, now=w.now)
    assert 290 <= w.job()["ran_seconds"] <= 320, w.job()["ran_seconds"]


# ── A log that cannot be read authorizes nothing ─────────────────────────

def unreadable_to(monkeypatch, reader=None):
    """Make the job's log unreadable to the supervisor's own reads (all of
    them, or only those made inside ``reader``), as a file held by another
    program or with its permissions taken away is.  Returns a switch that
    makes it readable again."""
    import builtins
    import sys
    state = {"on": True}

    def refusing(path, *args, **kwargs):
        inside = reader is None or sys._getframe(1).f_code.co_name == reader
        if state["on"] and inside and str(path).endswith(".log"):
            raise PermissionError(13, "Permission denied", str(path))
        return builtins.open(path, *args, **kwargs)

    monkeypatch.setattr(dj, "open", refusing, raising=False)
    return lambda: state.update(on=False)


def test_a_log_that_cannot_be_read_authorizes_nothing(w, monkeypatch):
    """The log is there and says a relaunch is not safe, but this pass cannot
    read it.  That is not an empty log: nothing is decided until it reads."""
    w.register(done_test="JOB DONE")
    w.result(state="failed", relaunch=False, processed=3, remaining=9)
    readable_again = unreadable_to(monkeypatch)
    sup = w.supervisor()
    d = tick(w, sup)
    assert d["action"] == "unknown" and "could not be read" in d["reason"], d
    assert w.job()["state"] == "running" and len(w.launches) == 1 and w.sm.pushes == []
    readable_again()
    assert tick(w, sup, 30)["action"] == "fail" and len(w.launches) == 1


def test_a_log_that_is_not_there_is_an_empty_log_as_ever(w):
    w.register(done_test="JOB DONE")
    Path(w.job()["last_log"]).unlink()
    d = tick(w, w.supervisor())
    assert d["action"] == "relaunch" and "process absent" in d["reason"], d


def test_a_boundary_that_cannot_be_checked_is_not_dropped(w, monkeypatch):
    """The bytes before the boundary cannot be read this pass.  That does not
    make the file one written anew, with the earlier ending back in view."""
    log = w.dir / "fixed.log"
    w.register(log_path=str(log), done_test="ALL DONE")
    w.write("ALL DONE\n")
    sup = w.supervisor()
    assert tick(w, sup)["action"] == "finish"
    dj.relaunch_job("src", by="user", launch=w.launch, path=w.reg)
    unreadable_to(monkeypatch, reader="_mark_before")
    d = tick(w, sup)
    assert d["action"] == "unknown", "launch 2 wrote nothing: %r" % d
    assert w.job()["state"] == "relaunched"


def test_an_irreversible_step_that_cannot_be_looked_for_stops_the_relaunch(w, monkeypatch):
    w.register(irreversible_after="charged the card")
    w.write("charged the card\n" + ("x" * 99 + "\n") * 4000)           # the step is behind the tail
    unreadable_to(monkeypatch, reader="search_whole")
    d = tick(w, w.supervisor())
    assert d["action"] == "unknown" and len(w.launches) == 1, d


# ── A result cut short at its first word ─────────────────────────────────

def test_a_result_cut_short_after_its_first_word_is_not_relaunched(w):
    w.register(done_test="JOB DONE")
    w.write("company 3 of 40\nRESULT ")
    d = tick(w, w.supervisor())
    assert d["action"] == "needs_person" and "cannot be read" in d["reason"], d
    assert len(w.launches) == 1


def test_a_line_that_only_says_result_and_ends_is_not_a_result_cut_short(w):
    """A heading a job prints, with its line ended, then more output."""
    w.register(done_test="JOB DONE")
    w.write("RESULT\ncompany 3 of 40\n")
    assert tick(w, w.supervisor())["action"] == "relaunch"


# ── A start that fails, whoever asked for it and however it fails ────────

def test_a_person_s_relaunch_that_cannot_start_shows_no_counts_from_before(w):
    w.register()
    w.result(state="ok", processed=40, remaining=0)
    assert tick(w, w.supervisor())["action"] == "finish"
    rec, res = dj.relaunch_job("src", by="user", path=w.reg,
                               launch=lambda *a: {"ok": False, "pid": 0, "error": "no such program"})
    assert not res["ok"] and rec["state"] == "failed" and rec["ended_at"]
    assert rec["result"] is None, "the start that failed reported nothing"
    assert any("40 processed" in h["text"] for h in rec["history"]), \
        "what the launch before it reported is kept, as history"


def test_a_launcher_that_raises_is_a_start_that_failed(w):
    """Its log folder cannot be made, say.  The job fails with the reason and
    a notice; the pass goes on to every other job."""
    w.register()
    dj.run_job(launch=w.launch, path=w.reg, name="other", command="python other.py",
               cwd=str(w.dir), done_test="ALL DONE", job_id="ok", log_path=str(w.dir / "ok-{ts}.log"))
    with open(dj.get_job("ok", w.reg)["last_log"], "a") as fh:
        fh.write("ALL DONE\n")

    def raising(*args):
        raise PermissionError(13, "Permission denied", "the log folder")

    sup = js.JobSupervisor(w.sm, proc_lister=lambda: w.procs, launch=raising, path=w.reg,
                           clock=lambda: w.now)
    w.now += 600
    d = by_id(sup.tick())
    assert d["src"]["action"] == "relaunch" and d["ok"]["action"] == "finish"
    rec = w.job()
    assert rec["state"] == "failed" and "Permission denied" in rec["reason"] and rec["ended_at"]
    assert dj.get_job("ok", w.reg)["state"] == "finished", "the other job's decision is kept"
    assert [ev for ev, _ in w.sm.pushes] == ["job_needs_person"]


# ── A person's relaunch past a step that cannot be undone ────────────────

STEP = "charged the card"


def past_the_step(w):
    """A job that passed its irreversible step and stopped: it needs a person."""
    w.register(irreversible_after=STEP)
    w.write(STEP + "\n")
    sup = w.supervisor()
    assert tick(w, sup)["action"] == "needs_person"
    return sup


def test_a_person_s_relaunch_past_the_step_is_asked_for_once_more_and_names_the_step(w):
    past_the_step(w)
    before = w.job()
    with pytest.raises(dj.ConfirmNeeded) as asked:
        dj.relaunch_job("src", by="user", launch=w.launch, path=w.reg)
    assert asked.value.step == STEP and asked.value.seen and STEP in str(asked.value)
    assert len(w.launches) == 1, "the first ask launches nothing"
    assert w.job() == before, "and leaves the record as it was: no count reset, no note"


@pytest.mark.parametrize("named", ["", "yes", "charged", STEP.upper(), STEP + " ", True, 1, None, [STEP]])
def test_only_the_step_s_own_name_counts_as_the_second_ask(w, named):
    """The second ask carries the name the person was shown.  A bare yes was
    never shown anything."""
    past_the_step(w)
    with pytest.raises(dj.ConfirmNeeded):
        dj.relaunch_job("src", by="user", launch=w.launch, path=w.reg, past_step=named)
    assert len(w.launches) == 1 and w.job()["state"] == "needs_person"


def test_the_second_ask_that_names_the_step_relaunches_and_is_kept_as_history(w):
    past_the_step(w)
    rec, res = dj.relaunch_job("src", by="user", launch=w.launch, path=w.reg, past_step=STEP)
    assert res["ok"] and rec["state"] == "relaunched" and len(w.launches) == 2
    assert any(STEP in h["text"] and "confirmed" in h["text"] for h in rec["history"]), rec["history"]


def test_the_step_is_asked_about_again_before_every_later_relaunch(w):
    """The new launch writes a new log with no marker in it.  The step was
    passed all the same, so the next relaunch asks again."""
    sup = past_the_step(w)
    dj.relaunch_job("src", by="user", launch=w.launch, path=w.reg, past_step=STEP)
    assert tick(w, sup)["action"] == "needs_person"                    # the new launch died too
    with pytest.raises(dj.ConfirmNeeded):
        dj.relaunch_job("src", by="user", launch=w.launch, path=w.reg)
    assert len(w.launches) == 2


def test_a_job_that_has_not_reached_its_step_relaunches_on_one_ask(w):
    w.register(irreversible_after=STEP)
    w.write("company 3 of 40\n")
    rec, res = dj.relaunch_job("src", by="user", launch=w.launch, path=w.reg)
    assert res["ok"] and len(w.launches) == 2


def test_a_step_that_cannot_be_looked_for_is_asked_about_and_says_so(w, monkeypatch):
    """A log that cannot be read is not taken for "the step was not passed"."""
    w.register(irreversible_after=STEP)
    w.write(STEP + "\n" + ("x" * 99 + "\n") * 4000)
    unreadable_to(monkeypatch, reader="search_whole")
    with pytest.raises(dj.ConfirmNeeded) as asked:
        dj.relaunch_job("src", by="user", launch=w.launch, path=w.reg)
    assert asked.value.step == STEP and not asked.value.seen
    assert "cannot be read" in str(asked.value) and len(w.launches) == 1


def test_only_a_person_relaunches_past_the_step(w):
    """Naming the step is a person's second ask.  Anything else that asks is
    refused, with or without the name."""
    past_the_step(w)
    for named in ("", STEP):
        with pytest.raises(dj.JobError) as refused:
            dj.relaunch_job("src", launch=w.launch, path=w.reg, past_step=named)
        assert not isinstance(refused.value, dj.ConfirmNeeded) and STEP in str(refused.value)
    assert len(w.launches) == 1
