"""
Test runner API — runs pytest and streams results via SSE.

Two modes, both running the SAME files: unit, API and headless-browser
(Playwright) tests are all in tests/ and run in both modes.  What differs:
  - fast: 60s per-test timeout
  - full: 120s per-test timeout, so a slow browser test is not cut short
The honest labels are in MODES below and reach the browser in the "run" and
"done" events.

The run belongs to the SERVER, not to the request that streams it, so a
dropped connection (a phone locking its screen mid-Publish) never ends it and
never leaves the dialog stuck on "running".  A background thread runs pytest and collects its
output; a stream attaches to the run and can REATTACH after a dropout with the
run id and the number of lines it already has, receiving the rest including
the final result.  Only /api/cancel-tests stops a run.  The browser side is
_streamTestRun() in src/web/static/js/test-runner.js.  Tests:
tests/test_publish_test_runner.py.
"""

import json
import logging
import os
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from flask import Blueprint, Response, jsonify, request

bp = Blueprint('test_api', __name__)
log = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[3]
from .. import gate_reuse
from ..platform_utils import NO_WINDOW as _NO_WINDOW
from ..mobile_auth import local_only  # starts a session that edits code

# Track running test process so we can cancel
_test_proc = None
_test_lock = threading.Lock()

# The current or most recent run: {"id", "mode", "cmd", "lines", "done",
# "cancelled"}.  Only the latest run is kept, so a stream can reattach to it
# (and fetch its result) until the next run starts.
_run = None
_run_cond = threading.Condition()
KEEPALIVE_S = 15  # an SSE comment this often: dead connections are noticed


LAST_RUN_LOG = _REPO_ROOT / "logs" / "last_test_run.log"  # logs/ is gitignored
LAST_RUN_JUNIT = _REPO_ROOT / "logs" / "last_test_run.xml"

# Code Pipeline is a separate tool that lives in this repository; it is not
# part of what an Update publishes, so its tests do not gate one.  They were 61% of a local run's time.  A plain `pytest` of the
# whole suite still runs them.
CODE_PIPELINE_TESTS = "--ignore-glob=tests/test_code_pipeline*.py"
PUBLISH_LOCK_WAIT_S = 600  # how long the app's run waits for another session's parallel run

# What each mode really runs.  Shown in the Publish dialog (src/web/static/js/git-sync.js)
# and recorded in the commit message's "Publish gate" line.
MODES = {
    "fast": {
        "label": "Fast: unit + browser tests, 60s timeout (Code Pipeline tests not included)",
        "pytest_args": [CODE_PIPELINE_TESTS, "--timeout=60"],
    },
    "full": {
        "label": "Full: unit + browser tests, 120s timeout (Code Pipeline tests not included)",
        "pytest_args": [CODE_PIPELINE_TESTS, "--timeout=120"],
    },
}


# A Publish that copes instead of failing (VIBENODE_PUBLISH_SMART=0 turns all
# of it off; the test suite does, and turns each piece on per test):
# - QUIET: the run does not start while files of the working tree are still
#   being written (another session mid-edit: half a change fails tests that
#   the finished change passes).  It waits until nothing changed for QUIET_S,
#   at most QUIET_MAX_WAIT_S, saying what it waits for; then it runs anyway.
# - RERUN: tests that failed in the parallel run are run again by themselves,
#   one process, before the run is called failed.  A test that only fails
#   beside ten busy workers passes there; one that is really broken fails
#   again.  The result says how many passed that way, and so does the commit.
#   The second chance is for a run that ended normally (exit status 1: tests
#   ran and some failed) on a report of its own in which every failure is a
#   test that can be named.  It passes the run only when every one of those
#   tests is shown passing in the rerun's own report: a test skipped there, or
#   missing from it, has not passed.
# - AGAIN: the files are looked at again where time has passed.  What may be
#   left out is decided when pytest starts, so after the QUIET wait it is
#   decided on the files as they are then; and a run that ends on other files
#   than it started on is not accepted, because it passed neither version.
QUIET_S = 30
QUIET_MAX_WAIT_S = 300
QUIET_POLL_S = 3
RERUN_MAX = 25
LAST_RERUN_JUNIT = _REPO_ROOT / "logs" / "last_test_rerun.xml"

# Whatever the switch above says, a run is accepted only on what it shows:
# - its own report.  A report older than the run is another run's result (one
#   the start could not remove, or one left when this run died before writing
#   its own), so it is not read.  REPORT_SLACK_S allows for file systems that
#   keep times to two seconds.
# - its required parts.  Tests skipped because the test browser or Node is
#   absent did not run (gate_reuse.missing_parts); an exit status of 0 with
#   such skips is not accepted, and the last output lines say which part.
REPORT_SLACK_S = 2


def smart() -> bool:
    return os.environ.get("VIBENODE_PUBLISH_SMART", "1") != "0"


def busy_files(root=None, within=None, now=None) -> list:
    """Changed or new files of the working tree written in the last ``within``
    seconds, newest first.  [] when git cannot say (the run then starts)."""
    root = Path(root or _REPO_ROOT)
    within = QUIET_S if within is None else within
    now = time.time() if now is None else now
    try:
        r = subprocess.run(["git", "-C", str(root), "status", "--porcelain", "-uall", "-z"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=20, stdin=subprocess.DEVNULL, creationflags=_NO_WINDOW)
    except Exception:
        return []
    if r.returncode != 0:
        return []
    out = []
    for entry in r.stdout.split("\0"):
        if len(entry) < 4 or "D" in entry[:2]:
            continue
        rel = entry[3:]
        try:
            age = now - (root / rel).stat().st_mtime
        except OSError:
            continue
        if age < within:
            out.append((age, rel))
    return [rel for _age, rel in sorted(out)]


def _quiet_note(files) -> str:
    names = [Path(f).name for f in files[:3]]
    more = len(files) - len(names)
    return ("[tests] Waiting for edits in progress to finish: %s%s changed in the last %d seconds."
            % (", ".join(names), (" and %d more" % more) if more > 0 else "", QUIET_S))


def _node_id(case, root) -> str:
    """The node id of a JUnit test case, or "" when no test file stands behind
    it (an error of pytest itself, a file that did not load)."""
    parts = [p for p in (case.get("classname") or "").split(".") if p]
    name = case.get("name") or ""
    for i in range(len(parts), 0, -1):
        rel = "/".join(parts[:i]) + ".py"
        if (root / rel).is_file():
            return rel + "".join("::" + p for p in parts[i:]) + "::" + name
    return ""


def report_cases(junit=None, root=None):
    """Every test case of a JUnit report as ``(node id, outcome, skip reason)``,
    outcome "passed", "failed" or "skipped"; None when it cannot be read.  An
    expected failure is "skipped" with no reason: it names no missing tool."""
    root = Path(root or _REPO_ROOT)
    try:
        import xml.etree.ElementTree as ET
        tree = ET.parse(str(junit or LAST_RUN_JUNIT)).getroot()
    except Exception:
        return None
    out = []
    for case in tree.iter("testcase"):
        skip = case.find("skipped")
        if case.find("failure") is not None or case.find("error") is not None:
            outcome, why = "failed", ""
        elif skip is not None:
            outcome = "skipped"
            why = "" if skip.get("type") == "pytest.xfail" else (skip.get("message") or skip.text or "")
        else:
            outcome, why = "passed", ""
        out.append((_node_id(case, root), outcome, why))
    return out


def failed_ids(junit=None, root=None) -> list:
    """The node ids of the tests the last run's JUnit report marks failed."""
    out = []
    for nodeid, outcome, _why in report_cases(junit, root) or []:
        if outcome == "failed" and nodeid and nodeid not in out:
            out.append(nodeid)
    return out


def report_is_this_runs(junit, since) -> bool:
    """Was the report at ``junit`` written by the run that started at ``since``?"""
    try:
        return Path(junit).stat().st_mtime >= float(since) - REPORT_SLACK_S
    except (OSError, TypeError, ValueError):
        return False


def _tree_now():
    """The digest of the working tree's files (src/web/gate_reuse.py), or None
    when it cannot be taken (no git here): the run is then judged without it."""
    try:
        return gate_reuse.whole_digest(_REPO_ROOT)
    except Exception:
        return None


def _rerunnable(rc, cases):
    """``(node ids to run again, "")``, or ``([], why none is run again)``."""
    if rc != 1:
        return [], ("[tests] The full run did not finish normally (exit %s): "
                    "its failed tests are not run again." % rc)
    if cases is None:
        return [], ("[tests] The full run left no report of its own: its failed tests "
                    "cannot be named, so none is run again.")
    bad = [nodeid for nodeid, outcome, _why in cases if outcome == "failed"]
    unnamed = sum(1 for nodeid in bad if not nodeid)
    if unnamed:
        return [], ("[tests] %d failure%s in the report %s not a test that can be run again "
                    "(an error of the test tool, or a test file that did not load): "
                    "nothing is run again." % (unnamed, "" if unnamed == 1 else "s",
                                               "is" if unnamed == 1 else "are"))
    ids = list(dict.fromkeys(bad))
    if not ids or len(ids) > RERUN_MAX:
        return [], ""
    return ids, ""


def _refusals(run, cases):
    """Why a run that exited 0 is still not accepted, as output lines, and the
    parts that did not run: ``([], {})`` when it is accepted."""
    lines, missing = [], {}
    if cases is None:
        lines.append("[tests] Not accepted: this run left no report of its own, "
                     "so what ran in it is not known.")
    else:
        missing = gate_reuse.missing_parts(why for _id, outcome, why in cases if outcome == "skipped")
        lines += gate_reuse.missing_lines(missing)
    before = run.get("tree")
    if before is not None:
        after = _tree_now()
        if after is not None and after != before:
            lines.append("[tests] Not accepted: files changed while the tests ran, so this result "
                         "is not for the files as they are now. Run the tests again.")
    return lines, missing


def mode_label(mode) -> str:
    return MODES.get(mode, MODES["fast"])["label"]


def _junit_counts():
    """Exact counts from pytest's JUnit report, or None if unavailable.

    The progress-dot count below is approximate: daemon log lines print in the
    middle of the dot rows (worse with parallel workers), so it undercounts.
    """
    try:
        import xml.etree.ElementTree as ET
        root = ET.parse(str(LAST_RUN_JUNIT)).getroot()
        suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
        tot = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
        for s in suites:
            for k in tot:
                tot[k] += int(s.get(k, 0) or 0)
        return {
            "passed": tot["tests"] - tot["failures"] - tot["errors"] - tot["skipped"],
            "failed": tot["failures"],
            "errors": tot["errors"],
            "skipped": tot["skipped"],
        }
    except Exception:
        return None


def _console_python():
    """The interpreter to run tests with: python.exe, never pythonw.exe.

    The web server runs under pythonw (no console).  pythonw's standard
    streams are unusable, which breaks pytest-xdist workers (they talk to the
    parent over stdio and die with "couldn't load message header") and any
    test that inherits them.  Use the same environment's python.exe instead;
    the NO_WINDOW creation flag still keeps a console from appearing.
    """
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        console = exe.with_name("python.exe")
        if console.exists():
            return str(console)
    return sys.executable


def _parallel_args():
    """Run the suite across CPU cores when pytest-xdist is installed.

    ``--dist loadfile`` keeps every test file on one worker: many daemon test
    files share module-level state inside a file (fake-SDK reloads, one
    SessionManager per fixture), so splitting a file across workers is where
    parallel runs get flaky.  Workers are capped so a big machine does not
    starve the live VibeNode it is testing (``src/shared/test_workers.py``, shared
    with a plain ``pytest``).  Without xdist the run is serial, exactly as
    before.
    """
    try:
        import xdist  # noqa: F401
    except Exception:
        return []
    # On Linux the suite's own conftest forks its workers from one collected
    # process (tests/_fork_runner.py), which a whole-suite run gets by default.
    if sys.platform.startswith("linux"):
        return []
    from shared.test_workers import worker_count
    return ["-n", str(worker_count()), "--dist", "loadfile"]


def _save_run_log(mode, cmd, lines, exit_code):
    """Write the complete output of the last run to logs/last_test_run.log.

    The publish dialog only shows FAILED lines; the "Fix errors" session
    needs the full tracebacks, which can be far larger than a prompt should
    carry.  Returns the absolute path, or "" if the write failed.
    """
    try:
        LAST_RUN_LOG.parent.mkdir(parents=True, exist_ok=True)
        header = [
            "# DevelopNode test run (mode=%s, exit=%s)" % (mode, exit_code),
            "# command: " + " ".join(str(c) for c in cmd),
            "",
        ]
        LAST_RUN_LOG.write_text("\n".join(header + list(lines)) + "\n", encoding="utf-8")
        return str(LAST_RUN_LOG)
    except OSError as e:
        log.warning("Could not save test run log: %s", e)
        return ""


def _sse(obj):
    return f"data: {json.dumps(obj)}\n\n"


def _pump(run, proc):
    """Read the run's output to the end and record its result.  Runs in its
    own thread, so nothing a client does can stop it early."""
    global _test_proc
    passed = failed = errors = skipped = 0
    try:
        for raw_line in proc.stdout:
            line = raw_line.rstrip("\n\r")
            # Count from progress dots (pytest -q output); exact counts come
            # from the JUnit report below when it exists.
            for ch in line:
                if ch == '.':
                    passed += 1
                elif ch == 'F':
                    failed += 1
                elif ch == 'E':
                    errors += 1
                elif ch == 's':
                    skipped += 1
            with _run_cond:
                run["lines"].append(line)
                _run_cond.notify_all()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
    except Exception as e:
        log.error("Test run error: %s", e)
        with _run_cond:
            run["lines"].append(f"[test runner error: {e}]")
    finally:
        rc = proc.poll()
        # Only this run's own report is read (see REPORT_SLACK_S above).
        own = report_is_this_runs(LAST_RUN_JUNIT, run.get("launched_at"))
        cases = report_cases() if own else None
        exact = _junit_counts() if own else None
        if exact:
            passed, failed = exact["passed"], exact["failed"]
            errors, skipped = exact["errors"], exact["skipped"]
        rerun_passed = 0
        if rc not in (0, None) and not run.get("cancelled") and smart():
            ids, why_not = _rerunnable(rc, cases)
            if why_not:
                _say(run, why_not)
            again = None
            if ids:
                try:
                    again = _rerun_failed(run, ids)
                except Exception as e:   # the rerun is a second chance, never a new failure
                    log.warning("Rerun of failed tests did not run: %s", e)
            if again is not None:
                tried, still = again
                rerun_passed = tried - still
                passed += rerun_passed
                failed, errors = still, 0
                if still == 0 and not run.get("cancelled"):
                    rc = 0
        refused, missing = [], {}
        if rc == 0 and not run.get("cancelled"):
            try:
                refused, missing = _refusals(run, cases)
            except Exception as e:   # a check that cannot run accepts nothing
                log.error("Could not check what the test run covered: %s", e)
                refused = ["[tests] Not accepted: what this run covered could not be checked (%s)." % e]
            for line in refused:     # last, so they are what the dialog shows
                _say(run, line)
        log_path = _save_run_log(run["mode"], run["cmd"], run["lines"],
                                 rc if rc is not None else -1)
        summary = {
            "type": "done",
            "run_id": run["id"],
            "mode": run["mode"],
            "mode_label": mode_label(run["mode"]),
            "seconds": int(time.time() - run.get("started_at", time.time())),
            "exit_code": rc if rc is not None else -1,
            "passed": passed,
            "failed": failed,
            "errors": errors,
            "skipped": skipped,
            # A cancelled run never passes the publish gate, whatever its
            # exit code says; nor does one that exited 0 without showing
            # that its required parts ran on the files as they are.
            "ok": rc == 0 and not run.get("cancelled", False) and not refused,
            "refused": refused,
            "missing": missing,
            "cancelled": run.get("cancelled", False),
            "log_path": log_path,
            "source": run.get("source", "publish"),
            # The A/B tests were left out because nothing they depend on
            # changed since this passing run (src/web/gate_reuse.py); the
            # commit's gate line says so.
            "ab_reused_from": run.get("ab_reused_from") or "",
            # Tests that failed in the parallel run and passed when run again
            # by themselves (see RERUN above); the commit's gate line says so.
            "rerun_passed": rerun_passed,
        }
        log.info("Test run complete: %s", summary)
        with _test_lock:
            if _test_proc is proc:
                _test_proc = None
        with _run_cond:
            run["done"] = summary
            _run_cond.notify_all()


def _say(run, line):
    with _run_cond:
        run["lines"].append(line)
        _run_cond.notify_all()


def _rerun_failed(run, ids):
    """Run the failed tests ``ids`` again by themselves.  ``(tried, still not
    passed)``: a test counts as passed only when the rerun's own report shows
    it passing."""
    global _test_proc
    n = len(ids)
    _say(run, "[tests] %d test%s failed in the full run. Running %s again alone, without the other tests competing."
         % (n, "" if n == 1 else "s", "it" if n == 1 else "them"))
    try:
        LAST_RERUN_JUNIT.unlink()
    except OSError:
        pass
    cmd = [_console_python(), "-m", "pytest", "--tb=short", "-q", "--no-header", "-p", "no:cacheprovider"]
    cmd += [a for a in MODES[run["mode"]]["pytest_args"] if a.startswith("--timeout")]
    cmd += ["--junitxml", str(LAST_RERUN_JUNIT)] + ids
    env = dict(os.environ, VIBENODE_TEST_SOURCE="publish-rerun", VIBENODE_TEST_REUSE="0")
    began = time.time()
    proc = subprocess.Popen(cmd, cwd=str(_REPO_ROOT), env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1,
                            creationflags=_NO_WINDOW)
    with _test_lock:
        _test_proc = proc
    run["phase"] = "rerun"
    for raw in proc.stdout:
        # Prefixed, so the dialog's progress count does not read these rows
        # as more results of the full run.
        _say(run, "[rerun] " + raw.rstrip("\n\r"))
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)
    with _test_lock:
        if _test_proc is proc:
            _test_proc = None
    if run.get("cancelled"):
        return n, n
    # Read from the rerun's own report, test by test.  No report of its own
    # proves nothing, whatever the exit status; a test it shows skipped, or
    # does not show, has not passed.
    cases = report_cases(LAST_RERUN_JUNIT) if report_is_this_runs(LAST_RERUN_JUNIT, began) else None
    shown = {}
    for nodeid, outcome, _why in cases or []:
        shown[nodeid] = outcome if shown.get(nodeid, "passed") == "passed" else shown[nodeid]
    passed_alone = [i for i in ids if shown.get(i) == "passed"]
    not_run = [i for i in ids if shown.get(i) in (None, "skipped")]
    still = n - len(passed_alone)
    if proc.returncode != 0 and still == 0:
        still = n       # it ended badly without naming a test: nothing is proven
        not_run = []
    _say(run, "[tests] " + ("All %d passed when run alone." % n if still == 0
                            else "%d of %d still failed when run alone." % (still, n)))
    if not_run:
        _say(run, "[tests] %d of those did not run again (skipped, or not in the rerun's own "
                  "report): that is not a pass." % len(not_run))
    return n, still


def _wait_then_launch(run, launch):
    """The QUIET wait, on its own thread: say what is still changing, start
    the run once nothing has for QUIET_S (or after QUIET_MAX_WAIT_S), and end
    the run as cancelled if it is cancelled meanwhile."""
    started = time.time()
    said = run["lines"][-1] if run["lines"] else ""   # start_run already said the first one
    try:
        while not run.get("cancelled"):
            files = busy_files()
            if not files:
                break
            if time.time() - started >= QUIET_MAX_WAIT_S:
                _say(run, "[tests] Files are still changing after %d minutes; running on them as they are."
                     % (QUIET_MAX_WAIT_S // 60))
                break
            note = _quiet_note(files)
            if note != said:
                said = note
                _say(run, note)
            with _run_cond:
                _run_cond.wait_for(lambda: bool(run.get("cancelled")), timeout=QUIET_POLL_S)
        if not run.get("cancelled"):
            err = launch()
            if err is None:
                return
            _say(run, "[test runner error: %s]" % err)
    except Exception as e:
        log.error("Publish quiet wait failed: %s", e)
        _say(run, "[test runner error: %s]" % e)
    with _run_cond:
        run["phase"] = "done"
        run["done"] = {
            "type": "done", "run_id": run["id"], "mode": run["mode"],
            "mode_label": mode_label(run["mode"]),
            "seconds": int(time.time() - run.get("started_at", time.time())), "exit_code": -1,
            "passed": 0, "failed": 0, "errors": 0, "skipped": 0, "ok": False,
            "cancelled": bool(run.get("cancelled")), "log_path": "",
            "source": run.get("source", "publish"), "ab_reused_from": "", "rerun_passed": 0,
            "refused": [], "missing": {},
        }
        _run_cond.notify_all()


def _waiting(run) -> bool:
    return run is not None and run["done"] is None and run.get("phase") in ("waiting", "rerun")


def _stream(run, since):
    """SSE for one run from line ``since`` on: the run id, each line, then
    the result.  A client that goes away only ends this stream."""
    def generate():
        i = max(0, since)
        yield _sse({"type": "run", "run_id": run["id"], "mode": run["mode"],
                    "mode_label": mode_label(run["mode"])})
        try:
            while True:
                with _run_cond:
                    if i >= len(run["lines"]) and run["done"] is None:
                        _run_cond.wait(timeout=KEEPALIVE_S)
                    new = run["lines"][i:]
                    done = run["done"]
                for line in new:
                    yield _sse({"type": "line", "line": line})
                i += len(new)
                if done is not None and i >= len(run["lines"]):
                    yield _sse(done)
                    return
                if not new:
                    yield ": keepalive\n\n"
        except GeneratorExit:
            log.info("Test stream for run %s detached at line %d; the run continues",
                     run["id"], i)
            raise

    return Response(generate(), mimetype='text/event-stream',
                    headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})


def _error_stream(message, **extra):
    def generate():
        yield _sse({"type": "error", "line": message, **extra})
    return Response(generate(), mimetype='text/event-stream',
                    headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})


@bp.route("/api/run-tests", methods=["POST"])
def api_run_tests():
    """Start a test run (or attach to one) and stream it via SSE.

    POST body: {"mode": "fast"|"full"} starts a run, or attaches to the run
    already in progress when it has the same mode.
    {"run_id": ..., "since": N} reattaches to that run from line N, e.g.
    after the connection dropped; the final result is included if the run
    finished meanwhile.
    """
    global _test_proc, _run
    body = request.get_json(silent=True) or {}
    mode = body.get("mode", "fast")
    if mode not in ("fast", "full"):
        mode = "fast"

    run_id = body.get("run_id")
    if run_id:
        try:
            since = int(body.get("since") or 0)
        except (TypeError, ValueError):
            since = 0
        with _run_cond:
            run = _run if (_run is not None and _run["id"] == run_id) else None
        if run is None:
            return _error_stream("That test run is no longer available.", lost=True)
        return _stream(run, since)

    res = start_run(mode)
    if "active" in res:
        return _stream(res["active"], 0)
    if "error" in res:
        return _error_stream(res["error"], busy=bool(res.get("busy")))
    return _stream(res["run"], 0)


def run_in_progress() -> bool:
    with _test_lock:
        if _test_proc is not None and _test_proc.poll() is None:
            return True
    with _run_cond:
        return _waiting(_run)


def _reuse_plan():
    """What src/web/gate_reuse.py says may be reused for the tree as it is now;
    {} when reuse is off or the check itself fails (then everything runs)."""
    if not gate_reuse.enabled():
        return {}
    try:
        return gate_reuse.plan(_REPO_ROOT)
    except Exception as e:
        log.warning("Test reuse check failed; running everything: %s", e)
        return {}


def _reused_run(mode, rec, source):
    """A run that is done before it starts: a recorded whole-suite run passed
    on files identical to the working tree (src/web/gate_reuse.py)."""
    label = gate_reuse.when_label(float(rec["finished"]))
    run = {"id": uuid.uuid4().hex[:12], "mode": mode, "cmd": [], "lines": [],
           "done": None, "cancelled": False, "started_at": time.time(), "source": source}
    run["lines"].append(
        "Reused the full run that passed at %s on identical files (%d passed, %d skipped)."
        % (label, int(rec.get("passed") or 0), int(rec.get("skipped") or 0)))
    run["done"] = {
        "type": "done", "run_id": run["id"], "mode": mode, "mode_label": mode_label(mode),
        "seconds": 0, "exit_code": 0,
        "passed": int(rec.get("passed") or 0), "failed": 0, "errors": 0,
        "skipped": int(rec.get("skipped") or 0),
        "ok": True, "cancelled": False, "log_path": "", "source": source,
        "reused_from": label, "reused_run_at": rec["finished"], "ab_reused_from": "",
        "refused": [], "missing": {},
    }
    return run


def start_run(mode, source="publish"):
    """Start a test run, reuse a recorded one, or join the run in progress.

    Returns ``{"run": run}`` for a run this call started (already finished
    when it reused a recorded run), ``{"active": run}`` when a run already in
    progress covers the request, or ``{"error": message, "busy": bool}``.
    ``source`` is "publish" (the dialog) or "prewarm" (src/web/test_prewarm.py)
    and is written into the run's record.
    """
    global _test_proc, _run
    with _test_lock:
        with _run_cond:
            held = _waiting(_run)
        if held or (_test_proc and _test_proc.poll() is None):
            with _run_cond:
                active = _run
            # Join the run in progress when it covers what was asked for: a
            # full run is a fast run with a longer timeout, so a Sync asking
            # for fast tests waits on it instead of being refused.  Refusing
            # left "Tests already running" with nothing on screen to watch or
            # cancel when the run was started from another tab or device.
            if (active is not None and active["done"] is None
                    and (active["mode"] == mode or active["mode"] == "full")):
                return {"active": active}
            running = active["mode"] if active is not None else "a"
            return {"error": f"A {running} test run is already in progress. "
                             "Wait for it to finish, or cancel it.", "busy": True}

        plan = _reuse_plan()
        if plan.get("whole"):
            run = _reused_run(mode, plan["whole"], source)
            with _run_cond:
                _run = run
            log.info("Test run reused: mode=%s, run=%s, from %s", mode, run["id"],
                     run["done"]["reused_from"])
            return {"run": run}

        base = [_console_python(), "-m", "pytest", "--tb=short", "-q", "--no-header"]
        base += MODES[mode]["pytest_args"]
        base += _parallel_args()
        env = dict(os.environ, VIBENODE_TEST_SOURCE=source)
        # The app's own run waits for another parallel run on this machine
        # (src/shared/test_run_lock.py), but not the lock's default hour, so
        # a Publish never sits behind other runs with only a spinner.  After this it
        # runs alongside them (slower, but moving), and the dialog shows the
        # wait meanwhile.
        env.setdefault("VIBENODE_TEST_RUN_LOCK_WAIT", str(PUBLISH_LOCK_WAIT_S))

        run = {"id": uuid.uuid4().hex[:12], "mode": mode, "cmd": base + ["tests/"],
               "lines": [], "done": None, "cancelled": False,
               "started_at": time.time(), "source": source,
               "ab_reused_from": "", "phase": "running"}

        def launch(plan):
            """Start pytest for ``run`` on the files as they are now; ``plan``
            is what may be reused for them, so what is left out is decided
            here and not before a wait.  Returns None on success, else the
            error text."""
            global _test_proc
            cmd = list(base)
            ab = plan.get("ab")
            env.pop("VIBENODE_TEST_AB_REUSED", None)
            env.pop("VIBENODE_TEST_AB_EVIDENCE", None)
            if ab:
                # Nothing the A/B tests depend on changed since that passing
                # run: leave them out, and hand the run the time of the run
                # they are reused from, so its own record can be checked
                # against it and keeps its age.
                ab_label = gate_reuse.when_label(float(ab["finished"]))
                cmd += ["--ignore=" + f for f in gate_reuse.AB_TESTS]
                env["VIBENODE_TEST_AB_REUSED"] = ab_label
                env["VIBENODE_TEST_AB_EVIDENCE"] = repr(float(ab["finished"]))
                run["ab_reused_from"] = ab_label
                _say(run, "A/B tests reused from %s: nothing they depend on changed." % ab_label)
            try:
                LAST_RUN_JUNIT.unlink()
            except OSError:
                pass
            cmd += ["--junitxml", str(LAST_RUN_JUNIT), "tests/"]
            run["cmd"] = cmd
            if smart():
                # The files this run starts on; looked at again when it ends.
                run["tree"] = (plan.get("fingerprint") or {}).get("all") or _tree_now()
            run["launched_at"] = time.time()
            try:
                proc = subprocess.Popen(
                    cmd,
                    cwd=str(_REPO_ROOT),
                    env=env,
                    # REQUIRED on Windows: the web server runs under pythonw,
                    # which has no console and therefore no valid stdin.
                    # Inherited, that invalid handle reaches every subprocess
                    # a test starts (git, the security scanner, ...) and
                    # Windows refuses them with "[WinError 6] The handle is
                    # invalid".  That made 9 tests fail ONLY via Publish while
                    # passing from a terminal.  Do not remove.
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                    creationflags=_NO_WINDOW,
                )
            except Exception as e:
                return str(e)
            _test_proc = proc
            run["phase"] = "running"
            run["started_at"] = time.time()
            log.info("Test run started: mode=%s, pid=%s, run=%s, source=%s%s", mode, proc.pid,
                     run["id"], source,
                     (", A/B tests reused from " + run["ab_reused_from"]) if run["ab_reused_from"] else "")
            threading.Thread(target=_pump, args=(run, proc), name="test-run-pump",
                             daemon=True).start()
            return None

        # A Publish does not start on files another session is still writing.
        still = busy_files() if (source == "publish" and smart()) else []
        if still:
            run["phase"] = "waiting"
            run["lines"].append(_quiet_note(still))
            with _run_cond:
                _run = run
            log.info("Test run %s waits for edits in progress: %s", run["id"], ", ".join(still[:5]))
            # The files are changing: what may be left out is asked again
            # once they have settled.
            threading.Thread(target=_wait_then_launch, args=(run, lambda: launch(_reuse_plan())),
                             name="test-run-quiet-wait", daemon=True).start()
            return {"run": run}
        err = launch(plan)
        if err is not None:
            return {"error": err}
        with _run_cond:
            _run = run
    return {"run": run}


@bp.route("/api/test-modes", methods=["GET"])
def api_test_modes():
    """What each Publish-gate mode really runs (labels for the dialog)."""
    return jsonify({"modes": {k: {"label": v["label"], "pytest_args": v["pytest_args"]}
                              for k, v in MODES.items()}})


@bp.route("/api/cancel-tests", methods=["POST"])
def api_cancel_tests():
    """Cancel a running test process."""
    global _test_proc
    with _test_lock:
        if _test_proc and _test_proc.poll() is None:
            with _run_cond:
                if _run is not None and _run["done"] is None:
                    _run["cancelled"] = True
            _test_proc.terminate()
            try:
                _test_proc.wait(timeout=5)
            except Exception:
                _test_proc.kill()
            _test_proc = None
            log.info("Test run cancelled by user")
            return jsonify({"ok": True, "message": "Tests cancelled"})
    with _run_cond:
        if _waiting(_run):
            # Cancelled before pytest started (the quiet wait), or between the
            # full run and the rerun: the waiting thread ends the run.
            _run["cancelled"] = True
            _run_cond.notify_all()
            log.info("Test run cancelled by user while waiting")
            return jsonify({"ok": True, "message": "Tests cancelled"})
    return jsonify({"ok": False, "message": "No tests running"})


# ── Release auto-fix (src/web/release_fix.py) ───────────────────────────────

@bp.route("/api/release-fix", methods=["GET"])
def api_release_fix_status():
    """The automatic fix after a failed Publish gate: its stage, the fixes and
    the verifying run."""
    from .. import release_fix
    return jsonify(release_fix.status())


@bp.route("/api/release-fix/start", methods=["POST"])
@local_only
def api_release_fix_start():
    """Start a hidden session that fixes the failed tests, then re-run the gate.
    Body: {prompt, mode, failed: [...], context: {...}} (context is handed back
    so the dialog can release with the same button and summary)."""
    from flask import current_app
    from .. import release_fix
    body = request.get_json(silent=True) or {}
    prompt = str(body.get("prompt") or "").strip()
    if not prompt:
        return jsonify({"ok": False, "error": "Nothing to fix."}), 400
    sm = getattr(current_app, "session_manager", None)
    if sm is None or not getattr(sm, "is_connected", True):
        return jsonify({"ok": False, "error": "The Session Engine is not running."}), 503
    ctx = body.get("context") if isinstance(body.get("context"), dict) else {}
    failed = body.get("failed") if isinstance(body.get("failed"), list) else []
    return jsonify(release_fix.start(sm, prompt, str(body.get("mode") or "fast"), failed, ctx))


@bp.route("/api/release-fix/stop", methods=["POST"])
@local_only
def api_release_fix_stop():
    from flask import current_app
    from .. import release_fix
    return jsonify({"ok": release_fix.cancel(getattr(current_app, "session_manager", None))})


@bp.route("/api/release-fix/dismiss", methods=["POST"])
def api_release_fix_dismiss():
    from .. import release_fix
    body = request.get_json(silent=True) or {}
    return jsonify({"ok": release_fix.dismiss(str(body.get("id") or ""))})
