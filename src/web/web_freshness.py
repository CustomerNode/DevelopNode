"""Is the web server running the code on disk?  And restart it when idle.

Why this exists
---------------
The web server keeps the Python it started with, so a merged change to a
route does nothing until somebody restarts it.  The Session Engine already
restarts itself once idle (``src/web/engine_freshness.py``); this is the same
for the web server.

``start(app)`` records the modification time of every Python file the web
server can load (``WATCH_DIRS``) and of its templates.  ``stale_files()`` is
what changed since: a recorded file with another modification time, or a new
``.py`` file.  A template counts only when the app does not re-read templates
by itself (``TEMPLATES_AUTO_RELOAD``): one it re-reads is live without a
restart.

A loop looks every ``CHECK_SECONDS``.  When something is stale and
``busy_reasons()`` is empty it looks once more after a short pause, then asks
this server's own ``/api/restart`` for a web-only restart (the scope is never
anything else: the Session Engine is not this module's to touch).  Restarting
is refused while any of these holds:

* a stale file changed less than ``SETTLE_SECONDS`` ago (still being written);
* the changed code does not load in a separate interpreter, so a half-written
  change never takes the server down;
* a test or publish run, a git sync, or a release auto-fix is in progress;
* an approval page is being watched (a restart forgets watched pages);
* a request other than routine polling was answered in the last
  ``QUIET_SECONDS``, or is still being answered.

Each of those is asked by its own probe; one that cannot tell says so as a
reason, which also means "do not restart".

A restart is asked for at most once per set of changed files (its
fingerprint), remembered in ``data/web_freshness.json`` across the restart,
so a restart that did not make the files live is never repeated.

Off unless the ``web_auto_restart`` preference is true.
``VIBENODE_WEB_AUTO_RESTART`` overrides it: ``0`` forces off, ``1`` forces on.

Also here: ``static_versions()``, the modification time of every page file in
one answer (``GET /api/static-versions``), which open tabs compare with what
they loaded (``static/js/live-assets.js``).
"""

from __future__ import annotations

import hashlib
import itertools
import json
import logging
import os
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[2]
STATE_PATH = ROOT / "data" / "web_freshness.json"

ENV_SWITCH = "VIBENODE_WEB_AUTO_RESTART"
PREFERENCE = "web_auto_restart"
RESTART_REASON = "code changed"

# Python the web server can load.  Folders that never hold its code are left
# out of the walk.
WATCH_DIRS = ("src/web", "src/shared", "src/features", "src/launcher")
TEMPLATE_DIR = "src/web/templates"
SKIP_DIRS = frozenset({"__pycache__", "scratch", "tests"})

SETTLE_SECONDS = 90.0        # a file changed more recently is still being written
QUIET_SECONDS = 20.0         # a person's request this recent means someone is using the app
CHECK_SECONDS = 30.0
# Second look before restarting: a request or another edit can land between
# two checks.
RECHECK_PAUSE_SECONDS = 3.0
IMPORT_TIMEOUT_SECONDS = 60.0
# An import check that could not run (timeout, no interpreter) is tried again
# after this long; one that ran and failed waits for the files to change.
IMPORT_RETRY_SECONDS = 600.0
VERSIONS_CACHE_SECONDS = 5.0

# Requests an open tab (or the recovery page) makes by itself on a timer.
# They say nothing about a person using the app, so they do not hold a restart
# back.  Each was seen on an idle page or read in the script named:
POLL_PATHS = frozenset({
    "/api/ping",              # healthchecks.js, every 3 s; the recovery page
    "/api/health",            # healthchecks.js, every 5 s
    "/api/auth-status",       # healthchecks.js
    "/api/project-status",    # app.js, every 20 s
    "/api/static-versions",   # live-assets.js, every 30 s
    "/api/web/status",        # this module's own status
    "/api/engine/status",     # engine-freshness.js
    "/api/orgs/me",           # phone-a-friend.js, every 30 s
    "/api/phone/out",         # phone-a-friend.js, every 30 s for a member
    "/api/phone/in",
    "/api/disk",              # invoke-workforce.js, every 60 s
    "/api/pace-5h",           # invoke-workforce.js, every 60 s
    "/api/git-status",        # polling.js and socket.js, every 60 s
    "/api/sessions",          # app.js session-list check, every 60 s
    "/api/waiting",           # polling.js, every 2 s
    "/api/agent-fleet",       # agent-fleet.js, every 20 s while its panel is open
})
POLL_PREFIXES = (
    "/api/live/state/",       # socket.js stuck-session check, every 10 s
)
# Never a person's action, whatever the method.
QUIET_PREFIXES = ("/static/", "/socket.io/")

_EXT = "web_freshness"
_clock = time.time            # tests replace these two
_mono = time.monotonic


# ── What changed ──────────────────────────────────────────────────────────

def scan(root=None) -> dict:
    """``{repo-relative path: mtime_ns}`` of every watched file on disk."""
    root = Path(root or ROOT)
    out = {}
    for rel_dir, only_py in [(d, True) for d in WATCH_DIRS] + [(TEMPLATE_DIR, False)]:
        for dirpath, dirnames, filenames in os.walk(root / rel_dir):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            for name in filenames:
                if only_py and not name.endswith(".py"):
                    continue
                full = os.path.join(dirpath, name)
                try:
                    mtime_ns = os.stat(full).st_mtime_ns
                except OSError:
                    continue
                out[os.path.relpath(full, root).replace(os.sep, "/")] = mtime_ns
    return out


def _is_template(rel: str) -> bool:
    return rel.startswith(TEMPLATE_DIR + "/")


def _templates_reload_themselves(app) -> bool:
    """Jinja re-reads a changed template on the next render when this is on."""
    try:
        setting = app.config.get("TEMPLATES_AUTO_RELOAD")
        return bool(app.debug if setting is None else setting)
    except Exception:
        return False


class _State:
    """What this process recorded at ``start()`` and what its loop last saw."""

    def __init__(self):
        self.lock = threading.Lock()
        self.baseline = None           # {path: mtime_ns}; None = never started
        self.templates_reload = True
        self.thread = None
        self.stop = threading.Event()
        self.waiting_on: list = []
        self.requested = None          # fingerprint a restart was asked for here
        self.probe = None              # (fingerprint, reason, when, definitive)


_state = _State()


def changed(root=None, baseline=None, templates_reload=None) -> dict:
    """``{path: mtime_ns}`` of what differs from the baseline: a recorded file
    with another modification time, or a new one.  A deleted file is not
    counted: the code the server holds for it has nothing newer on disk."""
    baseline = _state.baseline if baseline is None else baseline
    if baseline is None:
        return {}
    if templates_reload is None:
        templates_reload = _state.templates_reload
    out = {}
    for rel, mtime_ns in scan(root).items():
        if baseline.get(rel) == mtime_ns:
            continue
        if _is_template(rel) and templates_reload:
            continue
        out[rel] = mtime_ns
    return out


def stale_files(root=None, baseline=None) -> list:
    """Repo-relative paths whose version on disk is not the one this server
    started with."""
    return sorted(changed(root, baseline))


def fingerprint(stale: dict) -> str:
    """One id for a set of changed files at their current versions."""
    text = "\n".join("%s:%d" % (rel, stale[rel]) for rel in sorted(stale))
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


# ── The switch ────────────────────────────────────────────────────────────

def _preference() -> bool:
    try:
        from .config import get_kanban_config
        return get_kanban_config().get(PREFERENCE, False) is True
    except Exception:
        return False


def enabled() -> bool:
    forced = os.environ.get(ENV_SWITCH, "")
    if forced == "0":
        return False
    if forced == "1":
        return True
    return _preference()


# ── Requests: who used the app last, and what is still being answered ─────

def is_polling(method: str, path: str) -> bool:
    """True for a request that says nothing about a person using the app."""
    method = (method or "").upper()
    path = path or ""
    if method in ("HEAD", "OPTIONS") or path.startswith(QUIET_PREFIXES):
        return True
    return method == "GET" and (path in POLL_PATHS or path.startswith(POLL_PREFIXES))


class _Requests:
    """The last request that counted, and the ones not answered yet."""

    def __init__(self):
        self._lock = threading.Lock()
        self._ids = itertools.count(1)
        self._open: dict = {}          # id -> "GET /path"
        self.last = None               # (when answered, "GET /path")

    def begin(self, method: str, path: str) -> int:
        with self._lock:
            rid = next(self._ids)
            self._open[rid] = "%s %s" % (method, path)
            return rid

    def end(self, rid: int, now: float) -> None:
        with self._lock:
            label = self._open.pop(rid, None)
            if label is not None:
                self.last = (now, label)

    def reasons(self, now: float) -> list:
        with self._lock:
            open_now = list(self._open.values())
            last = self.last
        out = []
        if open_now:
            more = " and %d more" % (len(open_now) - 1) if len(open_now) > 1 else ""
            out.append("%s%s is still being answered" % (open_now[0], more))
        if last is not None and now - last[0] < QUIET_SECONDS:
            out.append("%s was answered %ds ago" % (last[1], max(0, int(now - last[0]))))
        return out


def _watch_requests(app) -> _Requests:
    """Keep the request clock for ``app``.  Must run before its first request."""
    from flask import g, request
    reqs = _Requests()
    app.extensions[_EXT] = reqs

    @app.before_request
    def _web_freshness_begin():
        try:
            if not is_polling(request.method, request.path):
                g._web_freshness_id = reqs.begin(request.method, request.path)
        except Exception:      # the clock never breaks a request
            pass
        return None

    @app.after_request
    def _web_freshness_answered(response):
        try:
            rid = g.pop("_web_freshness_id", None)
            if rid is not None:
                if response.is_streamed:
                    # A stream is answered when its last byte is sent, not
                    # when the view returns.
                    response.call_on_close(lambda: reqs.end(rid, _clock()))
                else:
                    reqs.end(rid, _clock())
        except Exception:
            pass
        return response

    @app.teardown_request
    def _web_freshness_gone(_exc):
        try:
            rid = g.pop("_web_freshness_id", None)
            if rid is not None:        # no answer was made: do not leave it open
                reqs.end(rid, _clock())
        except Exception:
            pass

    return reqs


# ── Is anything in the way? ───────────────────────────────────────────────

def _probe_requests(app, now) -> list:
    reqs = app.extensions.get(_EXT) if app is not None else None
    if reqs is None:
        return ["cannot tell when the last request was (requests are not being watched)"]
    return reqs.reasons(now)


def _probe_tests(app, now) -> list:
    from .routes import test_api
    return ["a test or publish run is in progress"] if test_api.run_in_progress() else []


def _probe_machine_tests(app, now) -> list:
    """Another process's parallel test run (src/shared/test_run_lock.py).  The
    lock is an OS lock with no "is it held" question, so it is taken and given
    straight back, as the pre-warm run does."""
    from shared.test_run_lock import RunLock
    lock = RunLock()
    if not lock.try_acquire():
        return ["another parallel test run holds this machine"]
    lock.release()
    return []


def _probe_git(app, now) -> list:
    from . import git_ops
    from .routes import git_api
    out = []
    with git_api._job_lock:
        job = git_api._job
        if (job is not None and job["result"] is None
                and now - job["started_at"] < git_api._JOB_BUSY_MAX_S):
            out.append("an Update or Publish is running")
    if git_ops._git_fetch_lock.locked():
        out.append("git is fetching or finishing a sync")
    if now < git_ops._sync_cooldown_until:
        out.append("a sync just finished")
    # Git's own markers, so a pull or rebase started from anywhere counts:
    # files are being rewritten while one of these exists.
    git_dir = ROOT / ".git"
    for name, what in (("index.lock", "git is writing in this repository"),
                       ("rebase-merge", "a rebase is in progress"),
                       ("rebase-apply", "a rebase is in progress"),
                       ("MERGE_HEAD", "a merge is in progress")):
        if (git_dir / name).exists() and what not in out:
            out.append(what)
    return out


def _probe_release_fix(app, now) -> list:
    from . import release_fix
    with release_fix._lock:
        stage = (release_fix._job or {}).get("stage")
    return ["the release auto-fix is %s" % stage] if stage in ("fixing", "testing") else []


def _probe_approvals(app, now) -> list:
    from . import approval_watch
    watch = approval_watch.watch
    with watch._lock:
        count = len(watch._cards)
    if not count:
        return []
    return ["%d approval page%s being watched" % (count, " is" if count == 1 else "s are")]


# (what the probe answers, the probe).  Tests replace the list.
PROBES = [
    ("a request is being answered", _probe_requests),
    ("tests are running", _probe_tests),
    ("another test run holds this machine", _probe_machine_tests),
    ("git is syncing", _probe_git),
    ("a release auto-fix is running", _probe_release_fix),
    ("an approval page is being watched", _probe_approvals),
]

# Stale .py files are compiled first: create_app only imports what loads at
# startup, and a syntax error in a module imported on first use would
# otherwise pass.  The file list arrives on stdin, never on the command line
# (Windows caps a command line at 32,767 characters).
_PROBE_CODE = (
    "import sys\n"
    "for p in sys.stdin.read().splitlines():\n"
    "    with open(p, 'rb') as fh:\n"
    "        compile(fh.read(), p, 'exec')\n"
    "from web import create_app; create_app(testing=True)\n"
)


def probe_import(stale, root=None, timeout=None):
    """Load the code on disk in a SEPARATE interpreter.

    Returns ``(reason, definitive)``: ``reason`` is ``""`` when it loads;
    ``definitive`` is False when the check itself could not run.  Never
    raises.  ``create_app(testing=True)`` starts no background service.
    """
    root = Path(root or ROOT)
    src = root / "src"
    files = [str(root / rel) for rel in sorted(stale)
             if rel.endswith(".py") and (root / rel).is_file()]
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(p for p in (str(src), env.get("PYTHONPATH", "")) if p)
    env["PYTHONDONTWRITEBYTECODE"] = "1"   # the check leaves nothing behind
    env[ENV_SWITCH] = "0"
    timeout = IMPORT_TIMEOUT_SECONDS if timeout is None else timeout
    extra = {}
    if sys.platform == "win32":
        extra["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        r = subprocess.run([sys.executable, "-c", _PROBE_CODE], input="\n".join(files),
                           cwd=str(src), env=env, capture_output=True, text=True,
                           timeout=timeout, **extra)
    except subprocess.TimeoutExpired:
        return "cannot tell whether the changed code loads (no answer in %ds)" % int(timeout), False
    except Exception as exc:     # noqa: BLE001 - any failure means "do not restart"
        return "cannot tell whether the changed code loads (%s)" % exc, False
    if r.returncode != 0:
        tail = (r.stderr or r.stdout or "").strip().splitlines()[-1:]
        why = tail[0].strip()[:200] if tail else "exit %d" % r.returncode
        return "the changed code does not load (%s)" % why, True
    return "", True


def import_reason(stale: dict, now=None, probe=None) -> str:
    """Why the changed code must not be started, or ``""``.  One check per
    fingerprint: the answer cannot change until a file does."""
    now = _clock() if now is None else now
    fp = fingerprint(stale)
    hit = _state.probe
    if hit is not None and hit[0] == fp and (hit[3] or now - hit[2] < IMPORT_RETRY_SECONDS):
        return hit[1]
    try:
        reason, definitive = (probe or probe_import)(stale)
    except Exception as exc:     # noqa: BLE001
        reason, definitive = "cannot tell whether the changed code loads (%s)" % exc, False
    _state.probe = (fp, reason, now, definitive)
    if reason:
        log.warning("Web server restart held back: %s", reason)
    return reason


def busy_reasons(app, now=None, stale=None) -> list:
    """Why restarting the web server now would cut something short ([] = safe)."""
    now = _clock() if now is None else now
    stale = changed() if stale is None else stale
    reasons = []
    settling = False
    if stale:
        newest = max(stale, key=lambda rel: stale[rel])
        age = now - stale[newest] / 1e9
        if age < SETTLE_SECONDS:
            settling = True
            reasons.append("%s changed %ds ago" % (newest, max(0, int(age))))
    for what, probe in PROBES:
        try:
            reasons.extend(probe(app, now) or [])
        except Exception as exc:     # noqa: BLE001 - a probe that cannot tell holds the restart
            reasons.append("cannot tell whether %s (%s)" % (what, exc))
    # Last, and only when nothing else is in the way: it starts a second
    # interpreter, which a file still being written is not worth.
    if stale and not settling and not reasons:
        why = import_reason(stale, now)
        if why:
            reasons.append(why)
    return reasons


# ── The restart ───────────────────────────────────────────────────────────

def _web_port() -> int:
    from .engine_freshness import _web_port as port
    return port()


def _request_web_restart(port=None) -> None:
    """Ask this server to restart itself, through the route the Server
    section's own button uses.  The scope is "web" and nothing else."""
    req = urllib.request.Request(
        "http://127.0.0.1:%d/api/restart" % (port or _web_port()),
        data=json.dumps({"scope": "web", "reason": RESTART_REASON}).encode(),
        headers={"Content-Type": "application/json"}, method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        resp.read()


def _read_state() -> dict:
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _remember(fp: str, stale: dict, now: float) -> bool:
    """Record the restart before asking for it: the process that asked does
    not live to write it afterwards.  False when it could not be written."""
    record = {"fingerprint": fp, "at": now, "reason": RESTART_REASON,
              "files": sorted(stale)}
    try:
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATE_PATH.with_name(STATE_PATH.name + ".tmp")
        tmp.write_text(json.dumps(record), encoding="utf-8")
        os.replace(tmp, STATE_PATH)
        return True
    except OSError as exc:
        log.error("Web server restart not asked for: cannot record it (%s)", exc)
        return False


def _wait(seconds: float) -> bool:
    """True when the loop was stopped during the wait."""
    return _state.stop.wait(seconds)


def tick(app, restart=None, pause=None) -> str:
    """One look.  Returns what it decided, in a word or two."""
    if not enabled():
        _state.waiting_on = []
        return "off"
    stale = changed()
    if not stale:
        _state.waiting_on = []
        return "current"
    fp = fingerprint(stale)
    if fp == _state.requested or fp == _read_state().get("fingerprint"):
        _state.waiting_on = ["a restart was already asked for these files"]
        return "already asked"
    reasons = busy_reasons(app, stale=stale)
    _state.waiting_on = reasons
    if reasons:
        return "busy"
    if (pause or _wait)(RECHECK_PAUSE_SECONDS):
        return "stopped"
    again = changed()
    if fingerprint(again) != fp:
        _state.waiting_on = ["files are still changing"]
        return "changing"
    reasons = busy_reasons(app, stale=again)
    _state.waiting_on = reasons
    if reasons:
        return "busy"
    if not _remember(fp, again, _clock()):
        _state.waiting_on = ["cannot record the restart in %s" % STATE_PATH.name]
        return "not recorded"
    _state.requested = fp
    log.warning("Web server runs outdated code (%d file(s): %s); nothing is busy, "
                "restarting it now", len(again), ", ".join(sorted(again)[:5]))
    try:
        (restart or _request_web_restart)()
    except Exception:
        log.exception("Web server restart request failed")
        return "failed"
    return "asked"


def start(app, socketio=None):
    """Record what this server loaded and start watching.  Called once from
    ``create_app``, never in a test app.  Returns the loop's thread, or None
    when the environment forces the feature off."""
    with _state.lock:
        if _state.baseline is None:
            _state.templates_reload = _templates_reload_themselves(app)
            _state.baseline = scan()
        if os.environ.get(ENV_SWITCH, "") == "0":
            return None
        if _state.thread is not None and _state.thread.is_alive():
            return _state.thread
        _watch_requests(app)
        _state.stop = stop = threading.Event()

        def _loop():
            while not stop.wait(CHECK_SECONDS):
                try:
                    tick(app)
                except Exception:
                    log.exception("web server freshness check failed")

        _state.thread = threading.Thread(target=_loop, daemon=True, name="web-freshness")
        _state.thread.start()
        return _state.thread


# ── What a caller can ask ─────────────────────────────────────────────────

_process_started = None


def started_at() -> float:
    """When this process started (its own clock when psutil is missing)."""
    global _process_started
    if _process_started is None:
        try:
            import psutil
            _process_started = float(psutil.Process().create_time())
        except Exception:
            _process_started = time.time()
    return _process_started


def boot_id() -> str:
    """Changes with every start of the server."""
    return "%d-%d" % (os.getpid(), int(started_at()))


def status() -> dict:
    """Snapshot for ``GET /api/web/status``."""
    try:
        files = stale_files()
    except Exception as exc:     # noqa: BLE001
        log.warning("web freshness: cannot list changed files: %s", exc)
        files = []
    on = enabled()
    record = _read_state()
    return {
        "ok": True,
        "enabled": on,
        "started_at": started_at(),
        "stale": bool(files),
        "files": files,
        "waiting_on": list(_state.waiting_on) if (on and files) else [],
        "last_restart_reason": str(record.get("reason") or ""),
        "last_restart_at": record.get("at"),
    }


# ── Page files: one answer for every open tab ─────────────────────────────

_versions = {"key": None, "at": 0.0, "value": None}
_versions_lock = threading.Lock()


def _page_files(static_folder) -> dict:
    """``{"js/app.js": mtime, "css/x.css": mtime, "style.css": mtime}``: every
    file under js/ and css/ and the scripts and stylesheets beside them, keyed
    as the page names them after ``/static/``, at the whole second
    ``versioned_static`` stamps into ``?v=``."""
    out = {}
    root = str(static_folder or "")
    for sub in ("js", "css"):
        for dirpath, _dirs, names in os.walk(os.path.join(root, sub)):
            for name in names:
                full = os.path.join(dirpath, name)
                try:
                    out[os.path.relpath(full, root).replace(os.sep, "/")] = int(os.path.getmtime(full))
                except OSError:
                    continue
    try:
        with os.scandir(root) as entries:
            for entry in entries:
                if entry.name.endswith((".css", ".js")) and entry.is_file():
                    out[entry.name] = int(entry.stat().st_mtime)
    except OSError:
        pass
    return out


def static_versions(static_folder, template_folder) -> dict:
    """The body of ``GET /api/static-versions``.  The folders are read at most
    once every ``VERSIONS_CACHE_SECONDS``: every open tab asks every 30 s."""
    key = (str(static_folder), str(template_folder))
    now = _mono()
    with _versions_lock:
        fresh = (_versions["key"] == key and _versions["value"] is not None
                 and now - _versions["at"] < VERSIONS_CACHE_SECONDS)
        if not fresh:
            try:
                page = int(os.path.getmtime(os.path.join(str(template_folder or ""), "index.html")))
            except OSError:
                page = 0
            _versions.update(key=key, at=now,
                             value={"files": _page_files(static_folder), "page": page})
        value = _versions["value"]
    # ``now`` is the server's clock beside ``page``, so a tab can tell how long
    # ago the page changed without trusting its own clock.
    return {"ok": True, "boot": boot_id(), "now": int(_clock()),
            "files": value["files"], "page": value["page"]}
