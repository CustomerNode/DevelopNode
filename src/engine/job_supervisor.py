"""Durable Jobs supervisor: brings registered long jobs back after a restart.

One daemon thread beside the health monitor (``src/engine/health_monitor.py``),
same tick, started from ``SessionManager.start()``.    The registry and every file-based judgement
live in ``src/engine/durable_jobs.py``; this module only decides and acts.

What a tick does, for every job in ``running`` or ``relaunched``:

* **Alive** (a process carries its command line): refresh
  ``last_seen_alive`` and the progress reading.  If the done marker appears,
  the job is ``finished``.
* **Done** (marker present, process or not): ``finished``.  Never relaunched,
  unless the job wrote a result line (``durable_jobs``, "The result line"):
  - ``ok`` with nothing remaining, or ``stopped`` → ``finished``, silently.
  - ``needs_person`` → ``needs_person``.
  - a line that cannot be read → ``needs_person`` once the process is gone.
    While the process is there the line may still be being written, and the
    pass waits.
  - ``partial`` or ``failed`` (``ok`` with work remaining counts as partial):
    relaunched only when the line says ``relaunch`` true, the job is
    registered as resumable, it is not past its irreversible marker, and the
    process is gone.  It starts no sooner than
    ``RESULT_RELAUNCH_WAIT_SECONDS`` after the last launch.  Otherwise
    ``failed`` (it said failed) or ``needs_person``, with its counts.
* **Absent and not done:**
  - it wrote a result line → the line can hold a relaunch back, and no more.
    It is relaunched only when the line is readable and says ``relaunch``
    true, under the rules above.  A line that cannot be read, one that asks
    for a person, or one that does not ask for a relaunch → ``needs_person``
    (``failed`` when it said failed).  Without the done marker a result
    never finishes a job: it may be one of several the job wrote before it
    died.
  - past its irreversible marker → ``needs_person``.  A launch is never
    repeated past an irreversible step; this wins over everything.
  - marked non-resumable → ``failed``.
  - dead three times in a row with no progress between the relaunches →
    ``needs_person``.  "Progress" is the progress pattern advancing when the
    job has one; otherwise the log growing AND the job having lived past
    ``YOUNG_DEATH_SECONDS`` (a job that crashes at once with a traceback has
    written output, but has not progressed).  A job that dies after real
    progress is not broken: its count resets and it keeps its relaunches.
  - otherwise → relaunched, and the session that launched it gets ONE
    system entry in its own transcript.  Nothing else is shown: the normal
    path is invisible.

**One count of relaunches without progress** (``relaunches_without_progress``),
whichever way each relaunch was decided.  A relaunch a result asked for is
progress when the result finished more records than the readable result
before it; a first result is progress only on the first run, since it has
nothing to be set against.  ``MAX_RELAUNCHES_WITHOUT_PROGRESS`` in a row →
``needs_person``.

**The irreversible marker is looked for on every pass, whatever the pass
decides,** and kept on the record the moment it shows: the step and the
ending can both land between two passes.  A pass reads the log's tail; a
decision that ends the job searches the whole log once, since a long log may
have carried the marker out of the tail by then.

**One job that cannot be judged stops no other.**  Its decision is "unknown"
for that pass, with the error in the log; every other job is judged as usual.
A log that is there but cannot be read is such a case
(``durable_jobs.ObservationError``): it is not an empty log, so nothing is
decided from it, and nothing is relaunched.

**Reconcile on start** is the first tick, run ``FIRST_TICK_SECONDS`` after
the daemon starts (login, or boot via boot_access), with the entry worded
"after restart".

**What surfaces.**  Only ``needs_person`` and ``failed``: a ``job_needs_person``
push to every open tab (and the phone, which is a tab), with the reason and
two buttons, Relaunch and Leave it (src/web/static/js/socket.js).  Each is pushed once
per decision; the Leave-it button acknowledges, Relaunch resets.

**Safety.**  The supervisor changes nothing on the hot path: it reads logs
and process lists, and only writes the registry and launches processes.  A
registry it cannot parse is reported (log + one ``job_registry_error`` push
per file version) and never rewritten.  When the process list cannot be
read, nothing is relaunched: a job that might be alive is left alone.

Kill switch: ``VIBENODE_DURABLE_JOBS=0``.  Tests: tests/test_job_supervisor.py.
"""

from __future__ import annotations

import logging
import os
import threading
import time

from engine import durable_jobs as dj

logger = logging.getLogger(__name__)

ENABLED = os.environ.get("VIBENODE_DURABLE_JOBS", "1") != "0"
TICK_SECONDS = 30.0
FIRST_TICK_SECONDS = 15.0
# A job that dies this soon after a launch has not run: its output (a
# traceback, a usage line) is not progress.
YOUNG_DEATH_SECONDS = 120.0
PUSH_EVENT = "job_needs_person"


def find_session(rec: dict):
    """``{session_id, project, title}`` of the session that launched ``rec``."""
    from shared.job_sessions import find_session as _find
    return _find(rec)
REGISTRY_EVENT = "job_registry_error"


class JobSupervisor:
    def __init__(self, manager=None, *, proc_lister=None, launch=None, path=None,
                 clock=None) -> None:
        self._sm = manager
        self._procs = proc_lister or dj.list_command_lines
        self._launch = launch
        self._path = path
        self._now = clock or time.time
        self._stop_event = threading.Event()
        self._thread = None
        self._ticks = 0
        # (path, mtime_ns, size) of the last registry version reported corrupt.
        self._reported_corrupt = None

    # ── Lifecycle ─────────────────────────────────────────────────────

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, daemon=True, name="job-supervisor")
        self._thread.start()
        logger.info("JobSupervisor started (registry %s)", self._path or dj.registry_path())

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None

    def _run(self) -> None:
        if self._stop_event.wait(FIRST_TICK_SECONDS):
            return
        while True:
            try:
                self.tick()
            except Exception:
                logger.exception("JobSupervisor tick failed")
            if self._stop_event.wait(TICK_SECONDS):
                return

    # ── One tick (public for tests) ───────────────────────────────────

    def tick(self, dry_run: bool = False) -> list[dict]:
        """One pass.  Returns the decisions, ``[{id, action, reason}]``.
        ``dry_run`` decides without writing, launching or pushing."""
        path = self._path or dj.registry_path()
        after_restart = self._ticks == 0
        if not dry_run:
            self._ticks += 1
        try:
            if dry_run:
                reg = dj.load_registry(path)
                return self._decide_all(reg, self._now())
            with dj.edit_registry(path) as reg:
                decisions = self._decide_all(reg, self._now())
                self._apply_all(reg, decisions, after_restart)
                return decisions
        except dj.RegistryError as exc:
            self._report_corrupt(path, exc)
            return []

    def _decide_all(self, reg: dict, now: float) -> list[dict]:
        active = [r for r in reg["jobs"].values() if r.get("state") in ("running", "relaunched")]
        if not active:
            return []
        lines = self._procs()
        if lines is None:
            logger.warning("JobSupervisor: process list unavailable; no job is relaunched this tick")
        decisions = []
        for jid, rec in reg["jobs"].items():
            if rec.get("state") not in ("running", "relaunched"):
                continue
            try:
                decisions.append(self.decide(rec, lines, now))
            except dj.ObservationError as exc:
                # An unread log is not an empty one: it may hold the ending,
                # a refusal, or the irreversible step.
                logger.warning("JobSupervisor: job %s: its log could not be read this pass (%s)",
                               jid, exc)
                decisions.append({"id": jid, "action": "unknown",
                                  "reason": "its log could not be read this pass"})
            except Exception:
                # One record or log this pass cannot make sense of must not
                # leave every other job unsupervised.
                logger.exception("JobSupervisor: job %s could not be judged this pass", jid)
                decisions.append({"id": jid, "action": "unknown",
                                  "reason": "could not be judged this pass"})
        return decisions

    @staticmethod
    def decide(rec: dict, lines, now: float) -> dict:
        """The decision for one job, from files and the process list only."""
        d = JobSupervisor._judge(rec, lines, now)
        # An ending is the last pass that looks at this launch.  The tail a
        # pass reads may no longer hold a marker written early in a long
        # log, so the whole log is searched once before the job ends.
        if (d["action"] in ("finish", "needs_person", "fail", "left")
                and not d.get("irreversible_seen") and not rec.get("irreversible_seen_at")
                and rec.get("irreversible_after") and dj.is_past_irreversible(rec)):
            d["irreversible_seen"] = True
        return d

    @staticmethod
    def _judge(rec: dict, lines, now: float) -> dict:
        jid = rec["id"]
        progress = dj.parse_progress(rec)
        # The irreversible marker is looked for on every pass, whatever the
        # pass decides, and kept on the record the moment it shows
        # (_apply_all): by the time the job dies the marker may be far behind
        # the log's tail, and a job can pass the step and end between two
        # passes.
        seen = (not rec.get("irreversible_seen_at")
                and dj.match_pattern(rec, rec.get("irreversible_after")) is not None)
        # The done test and the result line, from one look at the file.
        done, result = dj.read_ending(rec)
        if done:
            if result is None:
                return {"id": jid, "action": "finish", "reason": "done marker present",
                        "progress": progress, "irreversible_seen": seen}
            return JobSupervisor.decide_result(rec, result, lines, now, progress, seen)
        alive = lines is not None and dj.is_running(rec, lines)
        if alive:
            return {"id": jid, "action": "alive", "reason": "process present", "progress": progress,
                    "irreversible_seen": seen}
        if lines is None:
            return {"id": jid, "action": "unknown", "reason": "process list unavailable",
                    "progress": progress, "irreversible_seen": seen}
        # The process is gone and the done test never matched.  A result
        # line this launch wrote still counts, to hold a relaunch back: the
        # job's word on what is safe to repeat is not set aside because its
        # marker is missing, and a line that cannot be read is not taken for
        # "safe".  It never finishes the job (``marked`` False).
        if result is not None:
            return JobSupervisor.decide_result(rec, result, lines, now, progress, seen,
                                               marked=False)
        if rec.get("acknowledged"):
            # Leave it was pressed while the job still ran (Relaunch by a
            # person clears the flag).  It stopped after the person decided:
            # no notice, no relaunch.
            return {"id": jid, "action": "left", "progress": progress,
                    "reason": "stopped after it was left alone"}
        if seen or dj.is_past_irreversible(rec):
            return {"id": jid, "action": "needs_person", "progress": progress,
                    "irreversible_seen": True,
                    "reason": "stopped past an irreversible step (%r matched); not relaunched"
                              % rec["irreversible_after"]["pattern"]}
        if not rec.get("resumable", True):
            return {"id": jid, "action": "fail", "progress": progress,
                    "reason": "stopped and marked non-resumable"}
        # Progress since the previous relaunch?
        if rec.get("relaunch_count", 0) == 0:
            progressed = True  # the first run counts as progress
        elif rec.get("progress") and progress and rec.get("progress_at_relaunch") is not None:
            progressed = (progress.get("n") or 0) > (rec.get("progress_at_relaunch") or 0)
        else:
            lived = now - float(rec.get("last_launch_at") or 0) > YOUNG_DEATH_SECONDS
            progressed = lived and dj.output_since_relaunch(rec) > 0
        streak = 0 if progressed else int(rec.get("relaunches_without_progress", 0))
        if streak >= dj.MAX_RELAUNCHES_WITHOUT_PROGRESS:
            return {"id": jid, "action": "needs_person", "progress": progress,
                    "reason": "died %d times in a row with no new output; not relaunched again" % streak}
        return {"id": jid, "action": "relaunch", "progress": progress, "streak": streak + 1,
                "reason": "process absent and not done" + ("" if progressed else " (no progress since the last relaunch)")}

    @staticmethod
    def decide_result(rec: dict, result: dict, lines, now: float, progress,
                      seen: bool = False, marked: bool = True) -> dict:
        """The decision for a job that wrote a result line.  The job says
        what is safe to repeat; the registration and the irreversible marker
        can only narrow that, never widen it.  ``seen``: this pass found the
        irreversible marker for the first time.  ``marked``: the registered
        done test matched; when it did not, the result can hold a relaunch
        back but never finishes the job."""
        out = {"id": rec["id"], "progress": progress, "irreversible_seen": seen}

        def bring(action: str, reason: str, **more) -> dict:
            """A decision that tells a person, unless Leave it was pressed
            while the job still ran: then it ends without a notice."""
            if rec.get("acknowledged"):
                return {**out, "action": "left", "reason": "stopped after it was left alone"}
            return {**out, "action": action, "reason": reason, **more}

        if result.get("unreadable"):
            # A line still being written reads as cut short: wait for the
            # process to go before calling it unreadable.
            if lines is None:
                return {**out, "action": "unknown", "reason": "process list unavailable"}
            if dj.is_running(rec, lines):
                return {**out, "action": "alive",
                        "reason": "a result line is being written; the process is still there"}
            return bring("needs_person", "ended with a result line that cannot be read (%s); "
                                         "not relaunched" % result["why"])
        out["result"] = result
        state = result["state"]
        counts = dj.describe_result(result)
        said = "the job reported %s" % state + (": " + counts if counts else "")
        if result.get("note"):
            said += " (%s)" % result["note"]
        if result.get("needs_person"):
            return bring("needs_person", said + "; it asked for a person")
        ended = state == "stopped" or (state == "ok" and not result.get("remaining"))
        if ended and not marked:
            # A result line alone does not finish a job: it may be one of
            # several the job wrote before it died.
            return bring("needs_person", said + "; but its done marker never appeared, so it "
                                               "is not recorded as finished")
        if state == "stopped":
            return {**out, "action": "finish", "ended": "stopped on purpose", "reason": said}
        if ended:
            return {**out, "action": "finish", "reason": said}
        # partial, failed, or "ok" with work remaining: it did not finish.
        stuck = "fail" if state == "failed" else "needs_person"
        if not result.get("relaunch"):
            return bring(stuck, said + "; it did not ask to be relaunched")
        if lines is None:
            return {**out, "action": "unknown", "reason": "process list unavailable"}
        if dj.is_running(rec, lines):
            return {**out, "action": "alive", "reason": "result written; the process is still closing"}
        if seen or dj.is_past_irreversible(rec):
            return bring("needs_person", said + "; past an irreversible step (%r matched), so "
                         "not relaunched" % rec["irreversible_after"]["pattern"],
                         irreversible_seen=True)
        if not rec.get("resumable", True):
            return bring(stuck, said + "; registered as never relaunched")
        if rec.get("acknowledged"):
            # Leave it was pressed while it ran: it is not started again.
            return {**out, "action": "left", "reason": "stopped after it was left alone"}
        # Progress since the previous relaunch?  One count for every kind of
        # relaunch (``relaunches_without_progress``): a job that starts
        # writing results gets no tries beyond those it already used.
        before = rec.get("result")
        if isinstance(before, dict) and not before.get("unreadable"):
            progressed = dj.result_progressed(before, result)
        else:
            # Nothing to set this result against: only the first run counts.
            progressed = int(rec.get("relaunch_count", 0)) == 0
        streak = 0 if progressed else int(rec.get("relaunches_without_progress", 0))
        if streak >= dj.MAX_RELAUNCHES_WITHOUT_PROGRESS:
            return bring("needs_person", said + "; relaunched %d times in a row with no more "
                         "records finished, so not relaunched again" % streak)
        if now - float(rec.get("last_launch_at") or 0) < dj.RESULT_RELAUNCH_WAIT_SECONDS:
            return {**out, "action": "wait", "reason": "relaunch asked for; waiting before the next try"}
        # ``result_tries`` decides nothing: it records how many relaunches in
        # a row the job itself asked for without finishing more records.
        tries = 0 if dj.result_progressed(before, result) else int(rec.get("result_tries", 0)) + 1
        return {**out, "action": "relaunch", "streak": streak + 1, "result_tries": tries,
                "reason": said + "; relaunched as it asked"}

    def _apply_all(self, reg: dict, decisions: list[dict], after_restart: bool) -> None:
        now = self._now()
        for d in decisions:
            rec = reg["jobs"][d["id"]]
            if d.get("progress") is not None:
                rec["progress_value"] = d["progress"]
            # A result is kept once it is acted on: the next one is set
            # against it.  A decision that only waits keeps nothing, or the
            # same line would be compared with itself on the next pass.
            if d.get("result") and d["action"] == "relaunch":
                rec["result"] = d["result"]
            if d["action"] in ("finish", "needs_person", "fail", "left"):
                # The ending keeps the result of the launch that ended, or
                # none: counts an earlier launch reported are not this
                # ending's.
                rec["result"] = d.get("result") or None
                rec["ended_at"] = now
                # Time it ran, over every launch: not the time since it was
                # registered, which counts every wait and every hour the
                # machine was off.
                rec["run_seconds"] = dj.total_run_seconds(rec, now)
            if d.get("irreversible_seen") and not rec.get("irreversible_seen_at"):
                rec["irreversible_seen_at"] = now
                dj.note(rec, "passed its irreversible step")
            action = d["action"]
            if action == "alive":
                rec["last_seen_alive"] = now
            elif action == "finish":
                rec["state"] = "finished"
                rec["reason"] = d.get("ended", "")
                dj.note(rec, d.get("ended") or "finished")
                logger.info("job %s %s", rec["id"], d.get("ended") or "finished")
            elif action == "needs_person":
                rec["state"] = "needs_person"
                rec["reason"] = d["reason"]
                rec["acknowledged"] = False
                dj.note(rec, d["reason"])
                logger.warning("job %s needs a person: %s", rec["id"], d["reason"])
                self._push(rec)
            elif action == "fail":
                rec["state"] = "failed"
                rec["reason"] = d["reason"]
                rec["acknowledged"] = False
                dj.note(rec, d["reason"])
                logger.error("job %s failed: %s", rec["id"], d["reason"])
                self._push(rec)
            elif action == "left":
                rec["state"] = "failed"
                rec["reason"] = d["reason"]
                dj.note(rec, d["reason"])
                logger.info("job %s %s", rec["id"], d["reason"])
            elif action == "relaunch":
                result = dj.apply_relaunch(rec, by="supervisor", launch=self._launch,
                                           streak=d["streak"], now=now)
                if "result_tries" in d:
                    rec["result_tries"] = d["result_tries"]
                if result.get("ok"):
                    logger.warning("job %s relaunched (%s)", rec["id"], d["reason"])
                    self._announce(rec, after_restart)
                else:
                    # ``apply_relaunch`` recorded the ending of a start that
                    # failed, the same for every caller.
                    logger.error("job %s relaunch failed: %s", rec["id"], result.get("error"))
                    self._push(rec)

    # ── Surfacing ─────────────────────────────────────────────────────

    def _push(self, rec: dict) -> None:
        push = getattr(self._sm, "_push_callback", None)
        if not push:
            return
        # Where it came from, so the notice names the project and session and
        # can open it.  An older record names no session: it is traced from
        # the transcripts once and kept on the record.
        session = None
        try:
            session = find_session(rec)
            if session and not rec.get("session_id"):
                rec["session_id"] = session["session_id"]
        except Exception:
            logger.exception("job %s: could not tell which session launched it", rec["id"])
        try:
            push(PUSH_EVENT, {
                "job_id": rec["id"], "name": rec.get("name", ""), "state": rec["state"],
                "reason": rec.get("reason", ""), "progress": rec.get("progress_value"),
                "session_id": rec.get("session_id", ""), "project": rec.get("project", ""),
                "session": session,
            })
            rec["notified_at"] = self._now()
        except Exception:
            logger.exception("job push failed for %s", rec["id"])

    def _announce(self, rec: dict, after_restart: bool) -> None:
        """ONE system entry in the transcript of the session that launched the
        job, so it can tell the user in its own words if it matters."""
        sid = rec.get("session_id") or ""
        sm = self._sm
        if not sid or sm is None:
            return
        p = rec.get("progress_value") or {}
        where = p.get("text") or ""
        if not where:
            tail = dj.read_tail(dj.resolve_log(rec, rec.get("done_test")) or "", 2000)
            lines = [ln for ln in tail.splitlines() if ln.strip()]
            where = lines[-1][:160] if lines else "the start"
        text = "Durable job %r relaunched %s; resumed from %s." % (
            rec.get("name", rec["id"]), "after restart" if after_restart else "after it stopped", where)
        try:
            with sm._lock:
                info = sm._sessions.get(sid)
            if info is None:
                logger.info("job %s: session %s not live; no entry", rec["id"], sid)
                return
            from engine.session_manager import LogEntry
            entry = LogEntry(kind="system", text=text)
            with info._lock:
                info.entries.append(entry)
                index = len(info.entries) - 1
            sm._emit_entry(sid, entry, index)
        except Exception:
            logger.exception("job announce failed for %s", rec["id"])

    def _report_corrupt(self, path, exc) -> None:
        try:
            st = os.stat(path)
            key = (str(path), st.st_mtime_ns, st.st_size)
        except OSError:
            key = (str(path), 0, 0)
        if key == self._reported_corrupt:
            return
        self._reported_corrupt = key
        logger.error("Durable Jobs registry unusable: %s (nothing relaunched; file left as is)", exc)
        push = getattr(self._sm, "_push_callback", None)
        if push:
            try:
                push(REGISTRY_EVENT, {"path": str(path), "error": str(exc)})
            except Exception:
                logger.exception("registry error push failed")
