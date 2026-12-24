"""Durable Jobs: the registry of long-running work that must survive a restart.

A Claude session can launch work that runs for hours.  run-detached keeps it
alive when the session closes; without a registry nothing brings it back when
the computer restarts, because nothing knows the job exists.

This module is the shared library behind every entry point:

* ``vibenode.py job run`` (the CLI the run-detached skill calls),
* ``POST /api/jobs/run`` and the other routes in ``src/web/routes/jobs_api.py``,
* ``src/engine/job_supervisor.py``, the thread beside the health monitor that
  relaunches dead jobs.

**Registration IS the launch.**  ``run_job()`` launches the command detached
on the current OS and writes its record in the same step; there is no other
way to launch a long job through the skill, so nothing is ever unregistered.
It refuses only a missing done test.

**The registry** is ``data/jobs.json`` next to the code (on the machine, not in
the cloud: a registry that needs the network cannot be read at boot).
One record per job; see ``new_record`` for the fields.  States: ``running``,
``finished``, ``needs_person``, ``relaunched``, ``failed``.  A file that
cannot be parsed is reported, never rewritten (``RegistryError``).

**Evaluation** is file-based and exact.  The done test, the irreversible
marker and the progress pattern are each a regex over a log file: the job's
own log by default, or the newest file matching a glob next to it (jobs that
write their own log).  ``last_line`` restricts a
pattern to the file's last non-empty line (a state file whose history may
contain the words).

**The result line.**  A job may say how it ended.  The last line of its log
that starts with ``RESULT`` and a JSON object is read once the done test
matches (register such a job with the done test ``^RESULT \\{``)::

    RESULT {"state": "partial", "relaunch": true, "processed": 40, "remaining": 60}

``state`` is ``ok`` (all of it is done), ``partial`` (it ended with work left),
``failed`` or ``stopped`` (ended on purpose; nobody is told).  ``relaunch``
true says repeating the command is safe: the job itself knows what may be
done twice, the supervisor only manages the repeat.  Optional numbers:
``requested``, ``processed`` (finished so far, counted across launches),
``successful``, ``errors``, ``remaining``, ``changed``, ``calls``, ``tokens``,
``cost_usd``, ``seconds``, and ``external`` (a small map of name to number
for anything else it used).  ``needs_person`` true brings it to a person
whatever the state; ``note`` is one short sentence for them.  A line that
cannot be read, or holds a value of the wrong kind, is never guessed at: the
job comes to a person (``parse_result``), once its process is gone, since a
line still being written reads as cut short.  ``null`` for a number, the note
or ``external`` means "not given"; for ``relaunch`` and ``needs_person`` it is
a wrong value, because what is safe is never guessed.  A whole, readable
result line counts for a job whose own done test never matched too, once the
process is gone, but only to hold a relaunch back: without the done marker a
result never finishes a job (it may be one of several the job wrote before it
died), and a line that cannot be read stops the relaunch, because what the
job was saying about safety is unknown.  A job that wrote no such line is
judged by its done test alone.  The done test and the result line are read
from one look at the file (``read_ending``).  A file that ends on the word
``RESULT`` alone is a result line cut short, not a job without one.

**A log that cannot be read decides nothing.**  A file that is there but
cannot be opened or read is not an empty file: the reads a judgement rests on
raise ``ObservationError``, and the supervisor leaves that job as it is for
the pass.  A file that is not there is empty, as it always was.

**A launch is judged by what it wrote itself.**  Every relaunch notes where
the done test's file ended and a digest of the bytes just before that point,
up to ``MARK_BYTES`` of them, kept for that launch alone (``apply_relaunch``).
While the file is still that file, at least that long, and holds the same
bytes there, only what was written after the point is read for the done test
and the result line; otherwise it was written anew and is read whole.  What
this cannot tell: a file written anew that is at least as long and repeats
those bytes exactly reads as appended to.  A file no longer than
``MARK_BYTES`` at the relaunch is covered whole.

Nothing here touches session state.  The supervisor reads logs and process
lists and only writes this registry and launches processes.
"""

from __future__ import annotations

import errno
import glob as _glob
import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[2]
STATES = ("running", "finished", "needs_person", "relaunched", "failed")
VERSION = 1
# How many relaunches a job gets without new output between them.  After the
# third one dies with nothing new in its log, the job needs a person.
MAX_RELAUNCHES_WITHOUT_PROGRESS = 3
# A log is read from its tail only; a marker older than this is not "the end".
TAIL_BYTES = 256 * 1024
# How a job may say it ended (see "The result line" above).
RESULT_STATES = ("ok", "partial", "failed", "stopped")
# A job relaunched because its result asked for it starts no sooner than this
# after its last launch: one that fails at once must not spin.
RESULT_RELAUNCH_WAIT_SECONDS = 60.0
RESULT_NUMBERS = ("requested", "processed", "successful", "errors", "remaining",
                  "changed", "calls", "tokens", "cost_usd", "seconds")
RESULT_NOTE_CHARS = 300
RESULT_EXTERNAL_MAX = 12

_local = threading.local()


class RegistryError(Exception):
    """The registry file exists but cannot be used.  It is never rewritten."""


class JobError(ValueError):
    """A job cannot be registered (bad or missing fields)."""


# ── Paths ────────────────────────────────────────────────────────────────

def registry_path() -> Path:
    override = os.environ.get("VIBENODE_JOBS_FILE")
    if override:
        return Path(override)
    return ROOT / "data" / "jobs.json"


def jobs_dir() -> Path:
    """Where launch logs and launcher scripts go by default."""
    return registry_path().parent / "jobs"


# ── Registry file ────────────────────────────────────────────────────────

@contextmanager
def _locked(path: Path):
    """Cross-process lock on ``<registry>.lock`` (the CLI, the web server and
    the daemon all write).  Re-entrant within a thread."""
    depth = getattr(_local, "depth", 0)
    if depth:
        _local.depth = depth + 1
        try:
            yield
        finally:
            _local.depth -= 1
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(path.suffix + ".lock")
    fh = open(lock_path, "a+b")
    try:
        deadline = time.time() + 10.0
        while True:
            try:
                if sys.platform == "win32":
                    import msvcrt
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.time() > deadline:
                    raise RegistryError(f"could not lock {lock_path} within 10s")
                time.sleep(0.05)
        _local.depth = 1
        try:
            yield
        finally:
            _local.depth = 0
            try:
                if sys.platform == "win32":
                    import msvcrt
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
    finally:
        fh.close()


def load_registry(path: Path | None = None) -> dict:
    """``{"version": 1, "jobs": {id: record}}``.  A missing file is empty.

    Raises ``RegistryError`` for a file that is not valid, with the reason;
    the file is left exactly as it was."""
    path = path or registry_path()
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return {"version": VERSION, "jobs": {}}
    except OSError as exc:
        raise RegistryError(f"{path}: {exc}") from exc
    if not raw.strip():
        return {"version": VERSION, "jobs": {}}
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise RegistryError(f"{path} is not valid JSON ({exc}); left untouched")
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), dict):
        raise RegistryError(f"{path} does not hold a jobs registry; left untouched")
    for jid, rec in data["jobs"].items():
        if not isinstance(rec, dict) or rec.get("state") not in STATES:
            raise RegistryError(f"{path}: job {jid!r} has no valid state; left untouched")
    return data


def save_registry(data: dict, path: Path | None = None) -> None:
    """Atomic write (temp file + replace)."""
    path = path or registry_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


@contextmanager
def edit_registry(path: Path | None = None):
    """``with edit_registry() as reg:`` loads under the lock and saves on exit."""
    path = path or registry_path()
    with _locked(path):
        data = load_registry(path)
        yield data
        save_registry(data, path)


def get_job(job_id: str, path: Path | None = None) -> dict | None:
    return load_registry(path)["jobs"].get(job_id)


def list_jobs(path: Path | None = None) -> list[dict]:
    jobs = list(load_registry(path)["jobs"].values())
    jobs.sort(key=lambda r: r.get("registered_at", 0), reverse=True)
    return jobs


# ── Records ──────────────────────────────────────────────────────────────

_ID_JUNK = re.compile(r"[^A-Za-z0-9._-]+")


def _slug(name: str) -> str:
    return _ID_JUNK.sub("-", (name or "job").strip()).strip("-.")[:40] or "job"


def _pattern_spec(value, *, what: str, last_line: bool = False, file: str = "") -> dict | None:
    """Normalise a done/irreversible/progress spec to
    ``{"pattern": regex, "file": glob-or-empty, "last_line": bool}``."""
    if value is None or value == "" or value == {}:
        return None
    if isinstance(value, str):
        value = {"pattern": value}
    if not isinstance(value, dict):
        raise JobError(f"{what}: a pattern (regex) or an object with one is required")
    if not str(value.get("pattern") or "").strip():
        return None  # an empty spec is no spec (a missing done test is refused by the caller)
    pattern = str(value["pattern"])
    try:
        re.compile(pattern)
    except re.error as exc:
        raise JobError(f"{what}: bad pattern {pattern!r}: {exc}")
    return {
        "pattern": pattern,
        "file": str(value.get("file") or file or ""),
        "last_line": bool(value.get("last_line", last_line)),
    }


def new_record(*, name: str, command: str, cwd: str, done_test, job_id: str = "",
               project: str = "", session_id: str = "", env_file: str = "",
               running_match: str = "", progress=None, irreversible_after=None,
               log_path: str = "", resumable: bool = True) -> dict:
    """Build and validate a registry record.  Nothing is launched here.

    Refuses a missing done test (spec rule 5: no launch of a job whose done
    test is missing) and a missing command or folder."""
    command = str(command or "").strip()
    if not command:
        raise JobError("a command is required")
    cwd = str(cwd or "").strip()
    if not cwd or not Path(cwd).is_dir():
        raise JobError(f"cwd must be an existing folder (got {cwd!r})")
    done = _pattern_spec(done_test, what="done test")
    if done is None:
        raise JobError("a done test is required: how will anyone know this job finished?")
    env_file = str(env_file or "")
    if env_file and not Path(env_file).is_file():
        raise JobError(f"env_file not found: {env_file}")
    job_id = job_id or f"{_slug(name)}-{int(time.time())}-{uuid.uuid4().hex[:4]}"
    if _ID_JUNK.search(job_id):
        raise JobError(f"bad job id {job_id!r}")
    return {
        "id": job_id,
        "name": str(name or job_id),
        "project": str(project or ""),
        # A job launched from inside a Claude session names that session, so
        # its notice can say where it came from and open it; any caller that
        # passes nothing gets the launching CLI's own id.
        "session_id": str(session_id or os.environ.get("CLAUDE_CODE_SESSION_ID", "") or ""),
        "command": command,
        "cwd": cwd,
        "env_file": env_file,
        "running_match": str(running_match or "").strip() or command,
        "done_test": done,
        "progress": _pattern_spec(progress, what="progress"),
        "irreversible_after": _pattern_spec(irreversible_after, what="irreversible_after"),
        "resumable": bool(resumable),
        # ``{ts}`` is replaced at each launch, so a relaunch gets its own file
        # and a glob like ``name-[0-9]*.log`` finds the newest.
        "log_path": str(log_path or str(jobs_dir() / (job_id + "-{ts}.log"))),
        "last_log": "",
        "registered_at": time.time(),
        "last_seen_alive": 0.0,
        "last_launch_at": 0.0,
        "relaunch_count": 0,
        "relaunches_without_progress": 0,
        # Size of the log when the last relaunch was made: "progress" means
        # the log grew past this before the job died again.
        "log_size_at_relaunch": -1,
        # The file that size was read from.  A relaunch that writes a new log
        # is judged by that log alone (``output_since_relaunch``).
        "log_at_relaunch": None,
        # Set at every relaunch: the done test and the result line count
        # only past this byte of that same file, so no earlier launch's
        # ending is ever read as this one's (``_floor``).
        "done_floor": None,
        # ``{"at", "bytes", "launch", "digest"}``: a digest of the ``bytes``
        # bytes just before byte ``at``, taken for relaunch number
        # ``launch``.  When they no longer match, the file was written anew
        # and all of it is this launch's.
        "log_mark_at_relaunch": None,
        # Seconds the launches already added up ran (``close_launch``), and
        # the launch time of the last one added, so none is added twice.
        "ran_seconds": 0,
        "ran_counted_launch": None,
        # The last result line acted on, and how many relaunches in a row it
        # asked for without finishing any more records.
        "result": None,
        "result_tries": 0,
        "state": "running",
        "reason": "",
        "progress_value": None,
        "acknowledged": False,
        "history": [],
    }


def note(rec: dict, text: str) -> None:
    """One line of history per decision (kept short; newest last)."""
    hist = rec.setdefault("history", [])
    hist.append({"ts": time.time(), "text": text})
    del hist[:-30]


# ── Launching ────────────────────────────────────────────────────────────

def _read_env_file(path: str) -> dict:
    env = {}
    if not path:
        return env
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def expand_log_path(rec: dict, ts: int | None = None) -> str:
    ts = int(ts if ts is not None else time.time())
    return os.path.expandvars(str(rec["log_path"]).replace("{ts}", str(ts)))


def launch_detached(command: str, cwd: str, log_path: str, env: dict | None = None,
                    launcher_dir: Path | None = None) -> dict:
    """Start ``command`` in ``cwd`` detached from this process on the current
    OS, with stdout+stderr appended to ``log_path``.  Returns
    ``{"ok", "pid", "launcher", "error"}``.  ``pid`` is the detached wrapper's
    pid (the real job is its child); the job is recognised later by its
    command line, not this pid.

    Windows: the proven hidden-console pattern from run-detached and
    ``reviver.py``.  ``wscript.exe`` runs a one-line .vbs that starts
    ``cmd /c <command>`` with window style 0 (SW_HIDE).  Task Scheduler is not
    used: it can refuse launches (0x80070420), and a detached
    wscript survives the session that launched it just the same.

    macOS/Linux: ``nohup sh -c '...' &`` in a new session, as launch.sh and
    the restart path in src/web/routes/main.py do."""
    full_env = dict(os.environ)
    full_env.update(env or {})
    Path(log_path).parent.mkdir(parents=True, exist_ok=True)
    try:
        if sys.platform == "win32":
            launcher_dir = launcher_dir or Path(log_path).parent
            launcher_dir.mkdir(parents=True, exist_ok=True)
            vbs = launcher_dir / (Path(log_path).stem + ".vbs")
            inner = f'cmd /c cd /d "{cwd}" && {command} >> "{log_path}" 2>&1'
            body = 'CreateObject("WScript.Shell").Run "' + inner.replace('"', '""') + '", 0, False'
            vbs.write_text(body + "\r\n", encoding="ascii", errors="replace")
            flags = (subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
                     | getattr(subprocess, "CREATE_NO_WINDOW", 0))
            proc = subprocess.Popen(["wscript.exe", str(vbs)], cwd=cwd, env=full_env,
                                    creationflags=flags, close_fds=True,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL)
            return {"ok": True, "pid": proc.pid, "launcher": str(vbs), "error": ""}
        q = lambda s: "'" + str(s).replace("'", "'\\''") + "'"  # noqa: E731
        script = f"cd {q(cwd)} && {command} >> {q(log_path)} 2>&1"
        proc = subprocess.Popen(["nohup", "sh", "-c", script], cwd=cwd, env=full_env,
                                start_new_session=True, close_fds=True,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        return {"ok": True, "pid": proc.pid, "launcher": "", "error": ""}
    except Exception as exc:
        return {"ok": False, "pid": 0, "launcher": "", "error": str(exc)}


def _launch_record(rec: dict, launch=None) -> dict:
    """Launch ``rec``'s command and update its bookkeeping (no registry I/O).
    ``launch`` defaults to ``launch_detached`` at call time (tests patch it)."""
    launch = launch or launch_detached
    now = time.time()
    log_path = expand_log_path(rec, now)
    try:
        env = _read_env_file(rec.get("env_file") or "")
    except (OSError, ValueError) as exc:
        return {"ok": False, "error": f"env_file: {exc}"}
    try:
        result = launch(rec["command"], rec["cwd"], log_path, env)
    except Exception as exc:
        # A launcher that raises (its log folder cannot be made, say) is a
        # start that failed, reported like any other.  Left to escape, it
        # skipped this job's bookkeeping and ended the pass for every job.
        logger.exception("launch of job %s raised", rec.get("id"))
        result = {"ok": False, "pid": 0, "launcher": "", "error": f"{type(exc).__name__}: {exc}"}
    rec["last_launch_at"] = now
    if result.get("ok"):
        rec["last_log"] = log_path
        rec["last_seen_alive"] = now
    return result


def run_job(*, launch=None, path: Path | None = None, **fields) -> dict:
    """Register AND launch in one step (the only way a long job is launched).

    Returns the record.  Raises ``JobError`` for a bad request.  A launch that
    fails is still registered, as ``failed``, so it is seen."""
    rec = new_record(**fields)
    path = path or registry_path()
    with edit_registry(path) as reg:
        if rec["id"] in reg["jobs"]:
            raise JobError(f"job id {rec['id']!r} already registered")
        # The record is saved BEFORE the process starts.  A registry that
        # cannot be written stops here with nothing running; saved after the
        # launch, the same failure left a process nothing knew about.  Should
        # the save after the launch fail instead, the supervisor finds this
        # record and settles it against the process list.
        rec["launch_pending"] = True
        reg["jobs"][rec["id"]] = rec
        save_registry(reg, path)
        result = _launch_record(rec, launch)
        rec.pop("launch_pending", None)
        if result.get("ok"):
            rec["state"] = "running"
            note(rec, "launched")
        else:
            rec["state"] = "failed"
            rec["reason"] = f"launch failed: {result.get('error')}"
            note(rec, rec["reason"])
        reg["jobs"][rec["id"]] = rec
    return rec


def register_existing(*, path: Path | None = None, **fields) -> dict:
    """Register a job that is ALREADY running (migration of the laptop patch;
    spec: register without restarting).  Validated like any other record."""
    rec = new_record(**fields)
    now = time.time()
    rec["last_seen_alive"] = now
    rec["last_launch_at"] = now
    note(rec, "registered while already running (migrated)")
    with edit_registry(path) as reg:
        reg["jobs"][rec["id"]] = rec
    return rec


class ConfirmNeeded(JobError):
    """A person asked to relaunch a job past its irreversible step without
    naming that step.  ``step`` is the step's name; ``seen`` is False when the
    log could not be read, so it cannot be told whether the step was passed."""

    def __init__(self, job_id: str, step: str, seen: bool = True):
        self.job_id, self.step, self.seen = job_id, step, seen
        how = ("passed a step that cannot be undone" if seen else
               "may have passed a step that cannot be undone (its log cannot be read)")
        super().__init__(f"job {job_id!r} {how}: {step!r}. Relaunching runs its command "
                         "again. Ask again naming that step to relaunch it anyway.")


def step_to_confirm(rec: dict) -> tuple[str, bool]:
    """``(step, seen)`` for a job that is relaunched only on a second ask
    naming its irreversible step; ``("", True)`` for a job that needs none.

    The step is named as the supervisor's own reason names it: by the pattern
    the job was registered with.  A log that cannot be read is not taken for
    "the step was not passed": the second ask is needed all the same, and
    ``seen`` is False so the question can say so."""
    step = (rec.get("irreversible_after") or {}).get("pattern") or ""
    if not step:
        return "", True
    try:
        return (step, True) if is_past_irreversible(rec) else ("", True)
    except ObservationError:
        return step, False


def relaunch_job(job_id: str, *, by: str = "supervisor", launch=None,
                 path: Path | None = None, past_step: str = "") -> dict:
    """Launch a registered job again.  ``by="user"`` (the Relaunch button)
    resets the no-progress count and the acknowledgement.

    A job that passed its irreversible step is relaunched only by a person,
    and only on a second ask: the first raises :class:`ConfirmNeeded` with the
    step's name and leaves the record as it was, and ``past_step`` must then
    carry that name.  A bare yes is not enough, because it does not say the
    person was shown which step would be repeated."""
    with edit_registry(path) as reg:
        rec = reg["jobs"].get(job_id)
        if rec is None:
            raise JobError(f"no job {job_id!r}")
        step, seen = step_to_confirm(rec)
        if step:
            if by != "user":
                raise JobError(f"job {job_id!r} is past a step that cannot be undone "
                               f"({step!r}): only a person relaunches it")
            if not isinstance(past_step, str) or past_step != step:
                raise ConfirmNeeded(job_id, step, seen)
            note(rec, f"a person confirmed a relaunch past the irreversible step ({step!r})")
        if by == "user":
            rec["relaunches_without_progress"] = 0
            rec["result_tries"] = 0
            rec["acknowledged"] = False
        result = apply_relaunch(rec, by=by, launch=launch)
        return dict(rec), result


def apply_relaunch(rec: dict, *, by: str, launch=None, streak: int | None = None,
                   now: float | None = None) -> dict:
    """Relaunch ``rec`` in place (no registry I/O; the caller holds the
    record).  ``streak`` is the new count of relaunches without progress
    (the supervisor's bookkeeping); the launch marks where the log and the
    progress stood, so the next death can tell whether anything moved.
    ``now`` is the caller's clock, for the time the ended launch ran."""
    now = time.time() if now is None else now
    close_launch(rec, now)
    rec["ended_at"] = None
    rec["run_seconds"] = None
    rec["log_size_at_relaunch"] = log_size(rec)
    rec["log_at_relaunch"] = resolve_log(rec, rec.get("done_test"))
    # Every launch starts a fresh boundary, whether or not the launch before
    # it reached its done test: a launch that died silent must not hand the
    # next one an older launch's ending.
    rec["done_floor"] = rec["log_size_at_relaunch"]
    rec["log_mark_at_relaunch"] = {
        "at": rec["done_floor"], "bytes": MARK_BYTES,
        "launch": int(rec.get("relaunch_count", 0)) + 1,
        "digest": _mark_before(rec["log_at_relaunch"], rec["done_floor"])}
    try:
        p = parse_progress(rec)
    except ObservationError:
        p = None
    rec["progress_at_relaunch"] = p["n"] if p else None
    result = _launch_record(rec, launch)
    rec["relaunch_count"] = int(rec.get("relaunch_count", 0)) + 1
    if streak is not None:
        rec["relaunches_without_progress"] = streak
    if result.get("ok"):
        rec["state"] = "relaunched"
        rec["reason"] = ""
        note(rec, f"relaunched by {by} (#{rec['relaunch_count']})")
    else:
        # A launch that could not start is an ending of its own, whoever
        # asked for it: it has a time, the job ran for as long as its earlier
        # launches did, and it reported nothing.  What the launch before it
        # reported is kept as a line of history, not as this ending's result.
        before = rec.get("result")
        rec["state"] = "failed"
        rec["reason"] = f"relaunch failed: {result.get('error')}"
        rec["result"] = None
        rec["ended_at"] = now
        rec["run_seconds"] = total_run_seconds(rec, now)
        note(rec, rec["reason"])
        if isinstance(before, dict) and not before.get("unreadable"):
            counts = describe_result(before)
            note(rec, "the launch before it reported %s%s"
                 % (before.get("state"), ": " + counts if counts else ""))
    return result


def leave_job(job_id: str, path: Path | None = None) -> dict:
    """The Leave-it button: the person has decided; stop asking."""
    with edit_registry(path) as reg:
        rec = reg["jobs"].get(job_id)
        if rec is None:
            raise JobError(f"no job {job_id!r}")
        rec["acknowledged"] = True
        note(rec, "left alone by the user")
        return dict(rec)


# ── Observation ──────────────────────────────────────────────────────────

def list_command_lines() -> list[str] | None:
    """Command lines of every process, or None when they cannot be listed."""
    try:
        if sys.platform == "win32":
            out = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command",
                 "Get-CimInstance Win32_Process | ForEach-Object { $_.CommandLine }"],
                capture_output=True, text=True, timeout=40,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ).stdout
        else:
            out = subprocess.run(["ps", "-eo", "args"], capture_output=True,
                                 text=True, timeout=20).stdout
    except Exception as exc:
        logger.warning("could not list processes: %s", exc)
        return None
    lines = [ln for ln in out.splitlines() if ln.strip()]
    if not lines:
        # A real listing always holds at least the lister itself.  Nothing
        # back means the command failed without raising, and that is "cannot
        # tell", never "no job is running" (which would relaunch every job).
        logger.warning("process list came back empty; treated as unavailable")
        return None
    return lines


def _norm(s: str) -> str:
    return " ".join(str(s).split()).lower()


def is_running(rec: dict, command_lines: list[str]) -> bool:
    """A process whose command line contains ``running_match`` (case- and
    whitespace-insensitive substring; ``*`` is a wildcard).  The job's own
    launcher wrapper (``cmd /c ...``) matches too, which is fine: it lives
    exactly as long as the job.  A process that is only LOOKING at the job
    (this scan, a ``vibenode job`` command) does not carry the command."""
    pat = _norm(rec.get("running_match") or rec.get("command") or "")
    if not pat:
        return False
    if "*" in pat:
        rx = re.compile(".*".join(re.escape(p) for p in pat.split("*")))
        test = lambda s: rx.search(s) is not None  # noqa: E731
    else:
        test = lambda s: pat in s  # noqa: E731
    for line in command_lines:
        n = _norm(line)
        if "vibenode.py job" in n or "jobs_api" in n or "durable_jobs" in n:
            continue
        if test(n):
            return True
    return False


def resolve_log(rec: dict, spec: dict | None) -> str:
    """The file a pattern reads: the newest match of ``spec.file`` (a glob,
    relative to the job's log folder unless absolute), else the last launch
    log, else the expanded log_path with no timestamp."""
    base = Path(os.path.expandvars(str(rec.get("last_log") or expand_log_path(rec, 0)))).parent
    pattern = (spec or {}).get("file") or ""
    if pattern:
        pattern = os.path.expandvars(pattern)
        if not os.path.isabs(pattern):
            pattern = str(base / pattern)
        if any(ch in pattern for ch in "*?["):
            matches = _glob.glob(pattern)
            if not matches:
                return ""
            return max(matches, key=lambda p: os.path.getmtime(p))
        return pattern
    if rec.get("last_log"):
        return os.path.expandvars(rec["last_log"])
    tmpl = str(rec.get("log_path") or "")
    if "{ts}" in tmpl:
        matches = _glob.glob(os.path.expandvars(tmpl.replace("{ts}", "*")))
        return max(matches, key=lambda p: os.path.getmtime(p)) if matches else ""
    return os.path.expandvars(tmpl)


class ObservationError(Exception):
    """A file that is there could not be read.  Nothing is decided from it."""


def _not_there(exc: OSError) -> bool:
    return exc.errno in (errno.ENOENT, errno.ENOTDIR)


def read_tail(path: str, limit: int = TAIL_BYTES, start: int = 0, strict: bool = False) -> str:
    """The last ``limit`` bytes of the file, and nothing before byte ``start``.

    A file that cannot be read gives "" (what a log tail shown to a person
    wants).  ``strict``, for a read a judgement rests on: only a file that is
    not there gives ""; one that is there and cannot be read raises
    ``ObservationError``, because an unread log is not an empty one."""
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            begin = max(size - limit, start, 0)
            if begin:
                fh.seek(begin)
            return fh.read().decode("utf-8", "replace")
    except OSError as exc:
        if strict and not _not_there(exc):
            raise ObservationError(f"{path}: {exc}") from exc
        return ""


def _same_file(a: str, b: str) -> bool:
    if not a or not b:
        return False
    try:
        return os.path.samefile(a, b)
    except OSError:
        return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


# How many bytes before a boundary are digested to tell an appended file from
# one written anew.  A done file no longer than this (a state file) is
# covered whole; of a longer one, its last lines before the boundary.
MARK_BYTES = 4096


def _mark_before(path: str, upto, width: int = MARK_BYTES, strict: bool = False) -> str | None:
    """A digest of the bytes of ``path`` that end at byte ``upto`` (at most
    ``width`` of them), or None when there is nothing there to mark.
    ``strict``: a file that is there and cannot be read raises
    ``ObservationError`` instead (see ``read_tail``)."""
    try:
        upto = int(upto)
        if not path or upto <= 0:
            return None
        start = max(0, upto - int(width))
        with open(path, "rb") as fh:
            fh.seek(start)
            data = fh.read(upto - start)
    except OSError as exc:
        if strict and not _not_there(exc):
            raise ObservationError(f"{path}: {exc}") from exc
        return None
    except (TypeError, ValueError):
        return None
    return hashlib.sha1(data).hexdigest() if len(data) == upto - start else None


def _appended_since(rec: dict, path: str, mark: int) -> bool:
    """Is ``path`` still the file noted at the last relaunch, at least ``mark``
    bytes long, with the same bytes just before that byte?  Then what follows
    the byte is taken as what this launch appended.

    The digest counts only when it was taken for this relaunch and this byte.
    A relaunch written by older code moves both and keeps no digest; one left
    from an earlier launch says nothing about it, so that boundary is trusted
    on file and length alone, as that code trusted it."""
    if not _same_file(path, rec.get("log_at_relaunch") or ""):
        return False
    try:
        if os.path.getsize(path) < mark:
            return False
    except OSError:
        return False
    noted = rec.get("log_mark_at_relaunch")
    if (not isinstance(noted, dict) or not noted.get("digest") or noted.get("at") != mark
            or noted.get("launch") != rec.get("relaunch_count")):
        return True
    # Strict: bytes that cannot be read this pass are not bytes that changed.
    return _mark_before(path, mark, noted.get("bytes") or MARK_BYTES, strict=True) == noted["digest"]


def _floor(rec: dict, path: str) -> int:
    """Where this launch's own writing starts in ``path``: the byte the file
    ended on when the job was launched again (``done_floor``), while the file
    was only appended to since.  A file that is another file now, shorter
    than that, or changed before that byte was written anew, so all of it is
    this launch's: 0.  (What the check before that byte covers, and what it
    cannot tell: ``_appended_since`` and the module's account.)"""
    try:
        floor = int(rec.get("done_floor"))
    except (TypeError, ValueError):
        return 0
    return floor if floor > 0 and _appended_since(rec, path, floor) else 0


# Whole-file search reads this much at a time, and keeps this much of what it
# already searched so a match that spans two reads is still found.
WHOLE_CHUNK = 4 * 1024 * 1024
WHOLE_OVERLAP = 64 * 1024


def search_whole(path: str, rx) -> bool:
    """Does ``rx`` match anywhere in the file?  Read in pieces, each searched
    up to its last complete line, so ``^`` and ``$`` mean what they mean in the
    whole file and a log of any size costs bounded memory.  A file that is
    there and cannot be read raises ``ObservationError``."""
    import codecs
    decode = codecs.getincrementaldecoder("utf-8")("replace").decode
    try:
        with open(path, "rb") as fh:
            carry = ""
            while True:
                raw = fh.read(WHOLE_CHUNK)
                piece = decode(raw, final=not raw).replace("\r\n", "\n").replace("\r", "\n")
                text = carry + piece
                if not raw:
                    return rx.search(text) is not None
                cut = text.rfind("\n")
                if cut < 0:
                    carry = text          # one unfinished line so far
                    continue
                head, rest = text[:cut + 1], text[cut + 1:]
                if rx.search(head):
                    return True
                keep = head[-WHOLE_OVERLAP:]
                start = keep.find("\n")
                carry = (keep[start + 1:] if start >= 0 else "") + rest
    except OSError as exc:
        # Its one use is "has this job passed a step that must never repeat":
        # a log that cannot be searched has not been shown to be free of it.
        if not _not_there(exc):
            raise ObservationError(f"{path}: {exc}") from exc
        return False


def match_pattern(rec: dict, spec: dict | None, whole: bool = False, fresh: bool = False):
    """The regex match for ``spec`` in its file (tail), or None.  ``whole``
    searches the entire file instead and returns True or None; a ``last_line``
    spec is always its last line.  ``fresh`` reads only what this launch wrote
    (``_floor``)."""
    if not spec:
        return None
    path = resolve_log(rec, spec)
    if not path:
        return None
    if whole and not spec.get("last_line"):
        return True if search_whole(path, re.compile(spec["pattern"], re.MULTILINE)) else None
    return _match_in(spec, _tail_text(path, _floor(rec, path) if fresh else 0))


def _tail_text(path: str, start: int = 0) -> str:
    """The file's tail from byte ``start``, in one read, line ends made plain:
    Windows text files end lines with CRLF, and a ``$`` anchor must still
    match.  Every pattern a judgement rests on is read here, strictly."""
    return read_tail(path, start=start, strict=True).replace("\r\n", "\n").replace("\r", "\n")


def _match_in(spec: dict, text: str):
    """The newest match of ``spec`` in ``text``, or None; a ``last_line`` spec
    looks at the last line that is not blank."""
    if not text:
        return None
    rx = re.compile(spec["pattern"], re.MULTILINE)
    if spec.get("last_line"):
        lines = [ln for ln in text.splitlines() if ln.strip()]
        return rx.search(lines[-1]) if lines else None
    last = None
    for m in rx.finditer(text):
        last = m
    return last


def read_ending(rec: dict) -> tuple[bool, dict | None]:
    """``(done, result)``: whether the done test matches, and the newest
    result line (as ``parse_result`` gives it, or None), in what this launch
    wrote to the done test's file.

    Both come from ONE read.  Read twice, a file being written anew can show
    its done marker to the first read and no result to the second, which
    reads as a clean finish."""
    spec = rec.get("done_test")
    path = resolve_log(rec, spec) if spec else ""
    if not path:
        return False, None
    text = _tail_text(path, _floor(rec, path))
    last = None
    for m in _RESULT_LINE.finditer(text):
        last = m
    if _RESULT_CUT.search(text):
        result = _unreadable("it stops after the word RESULT")
    else:
        result = parse_result(last.group(1).strip()) if last else None
    return _match_in(spec, text) is not None, result


def is_done(rec: dict) -> bool:
    return read_ending(rec)[0]


# ── The result line ──────────────────────────────────────────────────────

# Anything after ``RESULT {`` is taken as the result, so a line cut short is
# found and refused, never mistaken for "no result".
_RESULT_LINE = re.compile(r"^RESULT[ \t]+(\{.*)$", re.MULTILINE)
# The file ends on the word alone, its line not ended: a result line that was
# being written.  A line that says only RESULT and ends is a job's own output.
_RESULT_CUT = re.compile(r"(?:^|\n)RESULT[ \t]*\Z")


def _unreadable(why: str) -> dict:
    return {"unreadable": True, "why": why}


def _plain_number(value) -> bool:
    import math
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value) and value >= 0
    except OverflowError:       # an integer too large to be a count of anything
        return False


def parse_result(raw: str) -> dict:
    """A result line's JSON as a checked dict, or ``{"unreadable": True,
    "why": ...}``.

    Only known fields are kept.  A known field holding the wrong kind of
    value makes the whole line unreadable: dropping it could turn "12 left"
    into "nothing left"."""
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):    # nested past what the parser reads
        return _unreadable("it is not valid JSON")
    if not isinstance(data, dict):
        return _unreadable("it is not a JSON object")
    state = data.get("state")
    if state not in RESULT_STATES:
        return _unreadable("its state is not one of " + ", ".join(RESULT_STATES))
    out = {"state": state, "relaunch": False}
    for key in ("relaunch", "needs_person"):
        if key in data:
            if not isinstance(data[key], bool):
                return _unreadable(f"{key} is not true or false")
            out[key] = data[key]
    for key in RESULT_NUMBERS:
        if data.get(key) is not None:
            if not _plain_number(data[key]):
                return _unreadable(f"{key} is not a plain number")
            out[key] = data[key]
    if data.get("note") is not None:
        if not isinstance(data["note"], str):
            return _unreadable("note is not text")
        out["note"] = " ".join(data["note"].split())[:RESULT_NOTE_CHARS]
    if data.get("external") is not None:
        ext = data["external"]
        if (not isinstance(ext, dict) or len(ext) > RESULT_EXTERNAL_MAX
                or not all(isinstance(k, str) and 0 < len(k) <= 40 and _plain_number(v)
                           for k, v in ext.items())):
            return _unreadable("external is not a small map of name to number")
        out["external"] = dict(ext)
    return out


def read_result(rec: dict) -> dict | None:
    """The newest result line this launch wrote to the done test's file, as
    ``parse_result`` gives it, or None when there is none."""
    return read_ending(rec)[1]


def result_progressed(before: dict | None, now: dict) -> bool:
    """Did the job finish more records between two results?  Fewer left, or
    more finished.  The first result always counts; two results that give
    neither number show nothing, which is not progress."""
    if not before or before.get("unreadable"):
        return True
    a, b = before.get("remaining"), now.get("remaining")
    if a is not None and b is not None and b < a:
        return True
    a, b = before.get("processed"), now.get("processed")
    return a is not None and b is not None and b > a


def _count(value) -> str:
    return str(int(value)) if float(value).is_integer() else str(value)


def describe_result(result: dict) -> str:
    """The counts of a result in words: "40 of 100 processed, 3 errors, 60
    remaining"."""
    parts = []
    if result.get("processed") is not None:
        of = f" of {_count(result['requested'])}" if result.get("requested") is not None else ""
        parts.append(f"{_count(result['processed'])}{of} processed")
    elif result.get("requested") is not None:
        parts.append(f"{_count(result['requested'])} requested")
    if result.get("errors"):
        parts.append(f"{_count(result['errors'])} error" + ("" if result["errors"] == 1 else "s"))
    if result.get("remaining") is not None:
        parts.append(f"{_count(result['remaining'])} remaining")
    return ", ".join(parts)


def output_since_relaunch(rec: dict) -> int:
    """Bytes the current launch has written to the done test's file.

    Each launch writes a new log by default, so the new log's size is this
    launch's output; set against the old log's size, a job that resumed and
    wrote less than its first run read as having written nothing.  A launch
    that appends to the file it had before is measured past the size it
    had then.  A record relaunched before the file was noted keeps the old
    comparison."""
    size = log_size(rec)
    mark = int(rec.get("log_size_at_relaunch", -1))
    if rec.get("log_at_relaunch") is None:
        return size - mark
    if _appended_since(rec, resolve_log(rec, rec.get("done_test")), max(mark, 0)):
        return size - max(mark, 0)
    return size


def launch_seconds(rec: dict, now: float) -> float:
    """How long the current launch ran: from its launch to the later of the
    last pass that saw it alive and the last write to its log, never past
    ``now``.  Waits between launches, and time spent waiting for a person,
    are not run time."""
    try:
        start = float(rec.get("last_launch_at") or 0)
        if start <= 0:
            return 0.0
        end = float(rec.get("last_seen_alive") or 0)
        path = os.path.expandvars(str(rec.get("last_log") or ""))
        if path:
            try:
                end = max(end, os.path.getmtime(path))
            except OSError:
                pass
        return max(0.0, min(end, float(now)) - start)
    except (TypeError, ValueError):
        return 0.0


def close_launch(rec: dict, now: float) -> None:
    """Add the current launch's run time to ``ran_seconds``, once.  A next
    start that fails before it is stamped leaves the same launch current;
    it is not added a second time."""
    launched = rec.get("last_launch_at")
    if launched and rec.get("ran_counted_launch") != launched:
        rec["ran_seconds"] = float(rec.get("ran_seconds") or 0) + launch_seconds(rec, now)
        rec["ran_counted_launch"] = launched


def total_run_seconds(rec: dict, now: float) -> int:
    """Seconds the job ran, over every launch so far."""
    counted = rec.get("ran_counted_launch") == rec.get("last_launch_at")
    return int(float(rec.get("ran_seconds") or 0) + (0 if counted else launch_seconds(rec, now)))


def is_past_irreversible(rec: dict) -> bool:
    """Has this job ever passed its irreversible step?

    The marker is searched in the WHOLE log, not its tail: a job that keeps
    writing pushes the marker out of any tail, and a job relaunched past it
    repeats work that must never repeat.  Once seen it is kept on the record
    (``irreversible_seen_at``, set by the supervisor) and never cleared, so a
    later launch that writes a new log cannot forget it either."""
    if rec.get("irreversible_seen_at"):
        return True
    return match_pattern(rec, rec.get("irreversible_after"), whole=True) is not None


def parse_progress(rec: dict) -> dict | None:
    """``{"n", "m", "pct", "text"}`` from the newest progress match, or None.
    A pattern with two groups gives n of m; one group gives a bare number."""
    m = match_pattern(rec, rec.get("progress"))
    if m is None:
        return None
    groups = [g for g in m.groups() if g is not None]
    out = {"text": m.group(0).strip(), "n": None, "m": None, "pct": None}
    try:
        if len(groups) >= 2:
            n, total = float(groups[0]), float(groups[1])
            out.update(n=n, m=total, pct=round(100.0 * n / total, 1) if total > 0 else None)
        elif len(groups) == 1:
            out["n"] = float(groups[0])
    except ValueError:
        pass
    return out


def log_size(rec: dict) -> int:
    path = resolve_log(rec, rec.get("done_test"))
    try:
        return os.path.getsize(path) if path else 0
    except OSError:
        return 0


# ── Migration of the laptop patch (resume_jobs.json) ─────────────────────

def migrate_resume_jobs(src: Path, rd_dir: Path, collect_dir: Path,
                        waiter_command: str) -> list[dict]:
    """Translate ``run-detached\\resume_jobs.json`` entries (the per-laptop
    patch) into registry records WITHOUT launching anything.

    The patch's three shapes map onto the registry like this:

    * ``doneLogGlob`` + ``doneText``  → done test on the newest matching log;
    * ``stopIfLastLineMatches`` on ``lastLineFile`` → the file's last line:
      ``done$`` is the done test, the rest is the irreversible marker;
    * ``stopIfFileMatches`` on ``matchFile`` → ``Z DONE$`` is the done test,
      the other alternatives are the irreversible marker.

    Patterns in the patch were ``-like`` globs (``*x*``); the registry's
    running_match is a substring with ``*`` wildcards, so they carry over."""
    cfg = json.loads(Path(src).read_text(encoding="utf-8"))
    out = []
    for j in cfg.get("jobs", []):
        name = j.get("name", "job")
        launch = j.get("launch") or {}
        fields = dict(name=name, running_match=j.get("running", ""), project="Imported")
        if launch.get("via") == "collect":
            fields.update(command=launch["command"], cwd=str(collect_dir),
                          log_path=str(rd_dir / (launch["name"] + "-{ts}.log")),
                          job_id=_slug(launch["name"]))
        elif launch.get("via") == "task":
            fields.update(command=waiter_command, cwd=str(rd_dir),
                          log_path=str(rd_dir / "final-rebuild-waiter.out"),
                          job_id=_slug(launch["task"].replace("ClaudeRunDetached_", "")))
        else:
            raise JobError(f"{name}: unknown launch kind {launch.get('via')!r}")
        if j.get("doneLogGlob"):
            fields["done_test"] = {"pattern": re.escape(j["doneText"]), "file": j["doneLogGlob"]}
        elif j.get("lastLineFile"):
            alts = [a for a in str(j["stopIfLastLineMatches"]).split("|")]
            done = [a for a in alts if a.rstrip("$").strip().lower() == "done"]
            rest = [a for a in alts if a not in done]
            fields["done_test"] = {"pattern": "|".join(done) or "done$",
                                   "file": j["lastLineFile"], "last_line": True}
            if rest:
                fields["irreversible_after"] = {"pattern": "|".join(rest),
                                                "file": j["lastLineFile"], "last_line": True}
        elif j.get("matchFile"):
            alts = [a for a in str(j["stopIfFileMatches"]).split("|")]
            done = [a for a in alts if "DONE" in a]
            rest = [a for a in alts if a not in done]
            fields["done_test"] = {"pattern": "|".join(done), "file": j["matchFile"]}
            if rest:
                fields["irreversible_after"] = {"pattern": "|".join(rest), "file": j["matchFile"]}
        if j.get("doneLogGlob"):
            # A job that writes its own log reports progress there: "cells N/M"
            # unless the record names another pattern.
            fields["progress"] = {"pattern": j.get("progressPattern") or r"cells (\d+)/(\d+)",
                                  "file": j["doneLogGlob"]}
        out.append(fields)
    return out
