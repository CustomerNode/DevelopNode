"""Release auto-fix: when the Publish test gate fails, a hidden session fixes
the failures, the gate's own tests run again, and the Publish dialog comes
back with what failed, what was changed and whether it passes now.

The person used to press "Fix errors", watch a visible session, retire it and
press Publish again.  Now the browser posts the failure report to
``POST /api/release-fix/start`` and this module does the rest on its own
thread, so it carries on when the dialog is closed or the tab reloads:

1. **Fix.**  A session the sidebar never lists: its id starts with ``_``
   (the browser's hidden-session convention, ``_isHiddenSession``), it is a
   ``planner`` session (no Smart termination card, marked utility), and it
   runs in the hidden ``~/.claude/_system`` project with the repository added
   as a working folder (``--add-dir``), so its transcript never lands in a
   user project.  It edits files but never commits or pushes.
2. **Re-test.**  The same gate run as Publish (``start_run``), never the
   session's word for it.  A failure goes back to a fresh fixer, at most
   ``MAX_ATTEMPTS`` times in all.
3. **Report.**  ``GET /api/release-fix`` gives the stage, the failed tests,
   the fixer's own summary, the files it changed and the verifying run.  The
   dialog offers Release only when that run passed on the files as they are
   now (``fingerprint`` again at read time; any later edit means the gate runs
   again first).

State lives in memory and in ``data/release_fix.json`` (gitignored), so a
finished report survives a web restart; a job that was running when the
server went away is reported as interrupted, never as passing.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import subprocess
import threading
import time
import uuid
from pathlib import Path

log = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[2]
STATE_FILE = REPO_ROOT / "data" / "release_fix.json"

MAX_ATTEMPTS = 2           # fixer sessions per failed Publish
POLL_S = 3.0
FIX_TIMEOUT_S = 60 * 60    # one fixer may work this long
PERMISSION_STALL_S = 120   # a hidden session cannot show a permission prompt
TEST_WAIT_S = 45 * 60

_lock = threading.Lock()
_job: dict | None = None
_stop = threading.Event()


# ── state ───────────────────────────────────────────────────────────────────

def _save() -> None:
    try:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(_job or {}, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, STATE_FILE)
    except OSError as e:
        log.warning("release fix: could not save state: %s", e)


def _load() -> dict | None:
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("id"):
        return None
    if data.get("stage") in ("fixing", "testing"):
        # This process did not start it: its thread is gone.
        data["stage"] = "interrupted"
        data["error"] = "The web server restarted while the fix was running."
    return data


def _update(**fields) -> None:
    with _lock:
        if _job is not None:
            _job.update(fields)
            _job["updated_at"] = time.time()
            _save()


def status() -> dict:
    """The current job for the browser, with ``fresh`` saying whether the
    verifying run still covers the files as they are now."""
    global _job
    with _lock:
        if _job is None:
            _job = _load()
        job = dict(_job) if _job else None
    if not job:
        return {"ok": True, "job": None}
    if job.get("stage") == "ready":
        job["fresh"] = _fingerprint() == job.get("verified_fp")
    return {"ok": True, "job": job}


def dismiss(job_id: str) -> bool:
    with _lock:
        if not _job or _job.get("id") != job_id:
            return False
        _job["dismissed"] = True
        _save()
    return True


# ── the working tree ────────────────────────────────────────────────────────

def _git(*args, timeout=30) -> str:
    try:
        r = subprocess.run(["git", *args], cwd=str(REPO_ROOT), capture_output=True,
                           text=True, timeout=timeout, stdin=subprocess.DEVNULL)
        return r.stdout if r.returncode == 0 else ""
    except Exception:
        return ""


def _tree_state() -> dict:
    """{path: content hash} of every file that differs from HEAD or is new."""
    out = {}
    for line in _git("status", "--porcelain", "-z", "--untracked-files=all").split("\0"):
        if len(line) < 4:
            continue
        rel = line[3:]
        p = REPO_ROOT / rel
        try:
            out[rel] = hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else "deleted"
        except OSError:
            out[rel] = "unreadable"
    return out


def changed_since(before: dict, after: dict) -> list[str]:
    return sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))


def _diffstat(files: list[str]) -> list[dict]:
    rows = []
    stat = {}
    for line in _git("diff", "--numstat", "HEAD", "--", *files).splitlines() if files else []:
        parts = line.split("\t")
        if len(parts) == 3:
            stat[parts[2]] = (parts[0], parts[1])
    for f in files:
        add, rem = stat.get(f, ("", ""))
        rows.append({"file": f, "added": add, "removed": rem})
    return rows


def _fingerprint() -> str:
    try:
        from . import gate_reuse
        # Only the whole-tree digest is compared here; ``fingerprint()`` would
        # also walk the A/B tests' imports (an AST parse of each file), which
        # was ~80% of every /api/release-fix call.
        return gate_reuse.whole_digest(REPO_ROOT)
    except Exception as e:
        log.warning("release fix: fingerprint failed: %s", e)
        return ""


# ── the fixer session ───────────────────────────────────────────────────────

AUTOFIX_NOTE = """

## You are running unattended
Nobody is watching this session; DevelopNode re-runs the Publish tests itself
when you stop and shows the developer your final message.
- The repository is {root}. Read its CLAUDE.md first and follow it. Work and
  run every command there (`cd {root}`).
- Run everything in the foreground. Never start background commands or agents
  and never end your turn waiting on one.
- Do not commit, push, restart any server, or ask questions.
- End with a short plain-language report, at most 8 lines, that the developer
  reads before releasing: one line per failure saying what was wrong and what
  you changed, then one line on how you checked it. No headings, no code.
"""


def _summary(entries) -> str:
    for e in reversed(entries or []):
        if isinstance(e, dict) and e.get("kind") == "asst" and (e.get("text") or "").strip():
            return e["text"].strip()[:4000]
    return ""


def _state_of(sm, sid):
    try:
        s = sm.get_session_state(sid)
    except Exception:
        return None
    if isinstance(s, dict):
        s = s.get("state")
    return s


def _dispose(sm, sid) -> None:
    for call in (lambda: sm.close_session_sync(sid), lambda: sm.remove_session(sid)):
        try:
            call()
        except Exception as e:
            log.debug("release fix: dispose %s: %s", sid, e)


def _run_fixer(sm, prompt: str, attempt: int) -> tuple[bool, str]:
    """One fixer session to the end.  (finished, summary or error)."""
    from .config import _SYSTEM_UTILITY_CWD
    Path(_SYSTEM_UTILITY_CWD).mkdir(parents=True, exist_ok=True)
    sid = "_relfix_" + uuid.uuid4().hex[:10]
    _update(session_id=sid, attempt=attempt)
    res = sm.start_session(
        session_id=sid,
        prompt=prompt + AUTOFIX_NOTE.format(root=REPO_ROOT),
        cwd=_SYSTEM_UTILITY_CWD,
        name="Release fix",
        permission_mode="acceptEdits",
        session_type="planner",
        extra_args={"add-dir": str(REPO_ROOT)},
    )
    if not res or not res.get("ok"):
        return False, "The fixer session did not start: %s" % ((res or {}).get("error") or "no reply")
    started = time.time()
    waiting_since = None
    seen_work = False
    try:
        while not _stop.wait(POLL_S):
            st = _state_of(sm, sid)
            if st in ("working", "waiting"):
                seen_work = True
            if st == "waiting":
                waiting_since = waiting_since or time.time()
                if time.time() - waiting_since > PERMISSION_STALL_S:
                    return False, "The fixer stopped to ask for a permission nobody could see."
            else:
                waiting_since = None
            if st in ("idle", "stopped") and (seen_work or time.time() - started > 20):
                entries = []
                try:
                    entries = sm.get_entries(sid, since=0) or []
                except Exception:
                    pass
                if isinstance(entries, dict):
                    entries = entries.get("entries") or []
                return True, _summary(entries)
            if st is None and time.time() - started > 60:
                return False, "The fixer session ended unexpectedly."
            if time.time() - started > FIX_TIMEOUT_S:
                return False, "The fixer ran out of time (%d minutes)." % (FIX_TIMEOUT_S // 60)
            if _job and _job.get("stage") == "cancelled":
                return False, "Stopped."
        return False, "Stopped."
    finally:
        _dispose(sm, sid)


# ── the gate run ────────────────────────────────────────────────────────────

def _gate(mode: str) -> dict:
    """Run (or join) the Publish test run and wait for its result."""
    from .routes import test_api
    deadline = time.time() + TEST_WAIT_S
    while time.time() < deadline:
        res = test_api.start_run(mode, source="release-fix")
        run = res.get("run") or res.get("active")
        if run is None:
            if res.get("busy"):
                time.sleep(10)
                continue
            return {"ok": False, "error": res.get("error") or "Tests could not run."}
        _update(run_id=run["id"])
        with test_api._run_cond:
            test_api._run_cond.wait_for(lambda: run["done"] is not None or _stop.is_set(),
                                        timeout=max(1, deadline - time.time()))
            done = run["done"]
            lines = list(run["lines"])
        if done is None:
            return {"ok": False, "error": "The test run did not finish in time."}
        out = dict(done)
        out["fail_lines"] = [l for l in lines if l.startswith(("FAILED", "ERROR"))][:40]
        return out
    return {"ok": False, "error": "Another test run kept the tests busy."}


def _retry_prompt(result: dict) -> str:
    fails = "\n".join(result.get("fail_lines") or []) or "(no FAILED lines; see the log)"
    return ("TEST FAILURES ARE STILL BLOCKING PUBLISH\n\n"
            "An earlier automatic fix ran and the DevelopNode Publish tests still fail.\n\n"
            "## Failing tests\n%s\n\nFull output (every traceback): `%s`\n\n"
            "## Instructions\n"
            "1. Read the log and reproduce each failure by running only that test.\n"
            "2. Fix the root cause in the app or a stale test. Never skip, delete or weaken tests.\n"
            "3. Re-run the failing tests, then the whole suite as the log's header shows, until 0 fail.\n"
            % (fails, result.get("log_path") or "logs/last_test_run.log"))


# ── the job ─────────────────────────────────────────────────────────────────

def _work(sm, prompt: str, mode: str) -> None:
    fixes = []
    try:
        for attempt in range(1, MAX_ATTEMPTS + 1):
            before = _tree_state()
            _update(stage="fixing")
            ok, text = _run_fixer(sm, prompt, attempt)
            files = changed_since(before, _tree_state())
            if text or files:
                fixes.append({"attempt": attempt, "summary": text if ok else "",
                              "files": _diffstat(files)})
                _update(fixes=fixes)
            if _job.get("stage") == "cancelled":
                return
            if not ok:
                _update(stage="failed", error=text)
                return
            if not files:
                _update(stage="failed", error="The fixer finished without changing any file.")
                return
            _update(stage="testing")
            result = _gate(mode)
            if _job.get("stage") == "cancelled":
                return
            slim = {k: result.get(k) for k in ("ok", "mode", "passed", "failed", "errors",
                                                "skipped", "seconds", "reused_from",
                                                "rerun_passed", "log_path", "error")}
            slim["fail_lines"] = result.get("fail_lines") or []
            _update(verify=slim)
            if result.get("ok"):
                _update(stage="ready", verified_fp=_fingerprint(), finished_at=time.time())
                return
            if result.get("error"):
                _update(stage="failed", error=result["error"])
                return
            prompt = _retry_prompt(result)
        _update(stage="still_failing", finished_at=time.time())
    except Exception as e:
        log.exception("release fix failed")
        _update(stage="failed", error="The automatic fix broke: %s" % e)


def start(sm, prompt: str, mode: str, failed: list, context: dict) -> dict:
    global _job
    if mode not in ("fast", "full"):
        mode = "fast"
    with _lock:
        if _job is None:
            _job = _load()
        if _job and _job.get("stage") in ("fixing", "testing"):
            return {"ok": True, "job": dict(_job), "already": True}
        _stop.clear()
        _job = {"id": uuid.uuid4().hex[:12], "stage": "fixing", "mode": mode,
                "failed": [str(f) for f in (failed or [])][:40], "context": context or {},
                "started_at": time.time(), "updated_at": time.time(), "attempt": 0,
                "fixes": [], "dismissed": False}
        _save()
        job = dict(_job)
    threading.Thread(target=_work, args=(sm, prompt, mode), name="release-fix",
                     daemon=True).start()
    return {"ok": True, "job": job}


def cancel(sm) -> bool:
    with _lock:
        if not _job or _job.get("stage") not in ("fixing", "testing"):
            return False
        _job["stage"] = "cancelled"
        _job["dismissed"] = True
        sid = _job.get("session_id")
        _save()
    _stop.set()
    if sid:
        threading.Thread(target=_dispose, args=(sm, sid), daemon=True).start()
    return True
