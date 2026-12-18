"""web_freshness.py: the web server restarts itself once its changed code has
settled and nothing would be cut short.

Every restart here is a fake: nothing in this file asks a real server for
anything.  The files are a made-up tree under tmp_path.
"""

from __future__ import annotations

import json
import os
import time

import pytest

from web import web_freshness as wf


OLD = time.time() - 3600         # long settled


def _write(root, rel, text="x = 1\n", mtime=OLD):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, "utf-8")
    os.utime(p, (mtime, mtime))
    return p


@pytest.fixture
def tree(tmp_path, monkeypatch):
    """A repo with a little of each watched folder, a fresh module state, and
    every busy probe quiet."""
    root = tmp_path / "repo"
    _write(root, "src/web/a.py")
    _write(root, "src/web/routes/b.py")
    _write(root, "src/shared/c.py")
    _write(root, "src/features/d.py")
    _write(root, "src/launcher/e.py")
    _write(root, "src/web/templates/index.html", "<html>")
    _write(root, "src/web/static/js/app.js", "1")           # not Python: not watched
    _write(root, "src/web/__pycache__/a.cpython.pyc", "")
    _write(root, "src/web/static/scratch/s.py")
    _write(root, "src/engine/x.py")                          # not the web server's
    monkeypatch.setattr(wf, "ROOT", root)
    monkeypatch.setattr(wf, "STATE_PATH", tmp_path / "data" / "web_freshness.json")
    monkeypatch.setattr(wf, "_state", wf._State())
    monkeypatch.setattr(wf, "PROBES", [])
    monkeypatch.setattr(wf, "probe_import", lambda stale, root=None, timeout=None: ("", True))
    monkeypatch.setenv(wf.ENV_SWITCH, "1")
    wf._state.templates_reload = False
    wf._state.baseline = wf.scan()
    return root


def test_scan_records_the_web_servers_python_and_templates(tree):
    assert sorted(wf.scan()) == ["src/features/d.py", "src/launcher/e.py", "src/shared/c.py",
                                 "src/web/a.py", "src/web/routes/b.py",
                                 "src/web/templates/index.html"]


def test_stale_files_are_changed_or_new_python(tree):
    assert wf.stale_files() == []
    _write(tree, "src/web/a.py", "x = 2\n", mtime=OLD + 10)
    _write(tree, "src/shared/new.py", mtime=OLD + 10)
    _write(tree, "src/web/static/js/app.js", "2", mtime=OLD + 10)    # a page file
    _write(tree, "src/web/notes.txt", "n", mtime=OLD + 10)            # not Python
    assert wf.stale_files() == ["src/shared/new.py", "src/web/a.py"]


def test_a_template_counts_only_when_the_app_does_not_reread_it(tree):
    _write(tree, "src/web/templates/index.html", "<p>", mtime=OLD + 10)
    assert wf.stale_files() == ["src/web/templates/index.html"]
    wf._state.templates_reload = True
    assert wf.stale_files() == []


def test_fingerprint_follows_the_versions():
    assert wf.fingerprint({"a": 1}) == wf.fingerprint({"a": 1})
    assert wf.fingerprint({"a": 1}) != wf.fingerprint({"a": 2})


# ── busy reasons ──────────────────────────────────────────────────────────

def test_nothing_in_the_way_is_safe(tree):
    _write(tree, "src/web/a.py", "x = 2\n", mtime=OLD + 10)
    assert wf.busy_reasons(None) == []


def test_a_file_changed_inside_the_settle_window_holds_the_restart(tree):
    now = time.time()
    _write(tree, "src/web/a.py", "x = 2\n", mtime=now - 30)
    reasons = wf.busy_reasons(None, now=now)
    assert len(reasons) == 1 and "src/web/a.py changed 30s ago" in reasons[0]
    assert wf.busy_reasons(None, now=now + wf.SETTLE_SECONDS) == []


def test_each_probe_reason_is_reported(tree, monkeypatch):
    _write(tree, "src/web/a.py", "x = 2\n", mtime=OLD + 10)
    monkeypatch.setattr(wf, "PROBES", [
        ("tests are running", lambda app, now: ["a test or publish run is in progress"]),
        ("git is syncing", lambda app, now: []),
        ("a release auto-fix is running", lambda app, now: ["the release auto-fix is fixing"]),
    ])
    assert wf.busy_reasons(None) == ["a test or publish run is in progress",
                                     "the release auto-fix is fixing"]


def test_a_probe_that_cannot_tell_holds_the_restart(tree, monkeypatch):
    def broken(app, now):
        raise RuntimeError("no answer")
    monkeypatch.setattr(wf, "PROBES", [("git is syncing", broken)])
    assert wf.busy_reasons(None) == ["cannot tell whether git is syncing (no answer)"]


def test_the_real_probes_answer_on_an_idle_test_app(monkeypatch, tmp_path):
    """Each real probe runs against this process's state without raising."""
    monkeypatch.setattr(wf, "ROOT", tmp_path)        # no .git markers
    # The probes read process-wide state that earlier tests on the same worker
    # can leave set (a sync cooldown, a release fix, a watched page): start idle.
    from web import approval_watch, git_ops, release_fix
    from web.routes import git_api, test_api
    monkeypatch.setattr(git_ops, "_sync_cooldown_until", 0)
    monkeypatch.setattr(git_api, "_job", None)
    monkeypatch.setattr(release_fix, "_job", None)
    monkeypatch.setattr(approval_watch.watch, "_cards", {})
    monkeypatch.setattr(test_api, "run_in_progress", lambda: False)
    for what, probe in wf.PROBES:
        if probe is wf._probe_requests:
            assert probe(None, time.time()) == [
                "cannot tell when the last request was (requests are not being watched)"]
            continue
        if probe is wf._probe_machine_tests:
            continue          # another process's test run may hold it right now
        assert probe(None, time.time()) == [], what


def test_git_markers_count_as_a_sync(monkeypatch, tmp_path):
    monkeypatch.setattr(wf, "ROOT", tmp_path)
    (tmp_path / ".git" / "rebase-merge").mkdir(parents=True)
    assert "a rebase is in progress" in wf._probe_git(None, time.time())


def test_an_approval_being_watched_holds_the_restart(monkeypatch):
    from web import approval_watch
    monkeypatch.setitem(approval_watch.watch._cards, "card-1", object())
    assert wf._probe_approvals(None, time.time()) == ["1 approval page is being watched"]


def test_changed_code_that_does_not_load_holds_the_restart(tree, monkeypatch):
    _write(tree, "src/web/a.py", "x = 2\n", mtime=OLD + 10)
    calls = []

    def probe(stale, root=None, timeout=None):
        calls.append(sorted(stale))
        return "the changed code does not load (SyntaxError)", True
    monkeypatch.setattr(wf, "probe_import", probe)
    assert wf.busy_reasons(None) == ["the changed code does not load (SyntaxError)"]
    assert wf.busy_reasons(None) == ["the changed code does not load (SyntaxError)"]
    assert calls == [["src/web/a.py"]]           # one check per set of changes
    _write(tree, "src/web/a.py", "x = 3\n", mtime=OLD + 20)
    wf.busy_reasons(None)
    assert len(calls) == 2


def test_an_import_check_that_could_not_run_is_retried_later(tree, monkeypatch):
    _write(tree, "src/web/a.py", "x = 2\n", mtime=OLD + 10)
    calls = []
    monkeypatch.setattr(wf, "probe_import",
                        lambda stale, root=None, timeout=None: calls.append(1) or ("cannot tell (timeout)", False))
    now = time.time()
    wf.busy_reasons(None, now=now)
    wf.busy_reasons(None, now=now + 10)
    assert len(calls) == 1
    wf.busy_reasons(None, now=now + wf.IMPORT_RETRY_SECONDS + 1)
    assert len(calls) == 2


# ── the import probe itself, in a separate interpreter ────────────────────

APP = "def create_app(testing=False):\n    import web.routes_x\n    return object()\n"


@pytest.fixture
def probe_tree(tmp_path):
    root = tmp_path / "p"
    _write(root, "src/web/__init__.py", APP)
    _write(root, "src/web/routes_x.py", "OK = 1\n")
    _write(root, "src/web/lazy.py", "OK = 1\n")
    return root


def test_the_probe_accepts_code_that_loads(probe_tree):
    assert wf.probe_import({"src/web/routes_x.py": 1}, root=probe_tree, timeout=30) == ("", True)


def test_the_probe_refuses_a_broken_file_the_app_imports(probe_tree):
    _write(probe_tree, "src/web/routes_x.py", "def broken(:\n")
    reason, definitive = wf.probe_import({"src/web/routes_x.py": 1}, root=probe_tree, timeout=30)
    assert definitive is True and reason.startswith("the changed code does not load (")


def test_the_probe_refuses_a_broken_file_the_app_loads_later(probe_tree):
    """Imported only on first use: create_app alone would not see it."""
    _write(probe_tree, "src/web/lazy.py", "x = = 1\n")
    reason, definitive = wf.probe_import({"src/web/lazy.py": 1}, root=probe_tree, timeout=30)
    assert definitive is True and "does not load" in reason


def test_the_probe_refuses_an_app_that_raises(probe_tree):
    _write(probe_tree, "src/web/routes_x.py", "raise RuntimeError('half written')\n")
    reason, _ = wf.probe_import({"src/web/routes_x.py": 1}, root=probe_tree, timeout=30)
    assert "half written" in reason


# ── the loop's one look ───────────────────────────────────────────────────

def _no_pause(seconds):
    return False


def test_nothing_changed_does_nothing(tree):
    asked = []
    assert wf.tick(None, restart=lambda: asked.append(1), pause=_no_pause) == "current"
    assert asked == []


def test_a_settled_change_restarts_the_web_server_once(tree):
    _write(tree, "src/web/a.py", "x = 2\n", mtime=OLD + 10)
    asked = []
    assert wf.tick(None, restart=lambda: asked.append(1), pause=_no_pause) == "asked"
    assert asked == [1]
    record = json.loads(wf.STATE_PATH.read_text("utf-8"))
    assert record["reason"] == "code changed" and record["files"] == ["src/web/a.py"]
    assert wf.tick(None, restart=lambda: asked.append(1), pause=_no_pause) == "already asked"
    # The restart did not cure it: a new process with the same stale files
    # (its baseline from before the change) never asks again.
    wf._state.requested = None
    assert wf.tick(None, restart=lambda: asked.append(1), pause=_no_pause) == "already asked"
    assert asked == [1]
    assert wf.status()["last_restart_reason"] == "code changed"
    # Another change is a new set: it may ask again.
    _write(tree, "src/shared/c.py", "y = 1\n", mtime=OLD + 20)
    assert wf.tick(None, restart=lambda: asked.append(1), pause=_no_pause) == "asked"
    assert asked == [1, 1]


def test_busy_holds_the_restart_and_says_why(tree, monkeypatch):
    _write(tree, "src/web/a.py", "x = 2\n", mtime=OLD + 10)
    monkeypatch.setattr(wf, "PROBES", [("x", lambda app, now: ["an Update or Publish is running"])])
    asked = []
    assert wf.tick(None, restart=lambda: asked.append(1), pause=_no_pause) == "busy"
    assert asked == [] and not wf.STATE_PATH.exists()
    assert wf.status()["waiting_on"] == ["an Update or Publish is running"]


def test_the_second_look_catches_work_that_started_in_the_pause(tree, monkeypatch):
    _write(tree, "src/web/a.py", "x = 2\n", mtime=OLD + 10)
    busy = []
    monkeypatch.setattr(wf, "PROBES", [("x", lambda app, now: list(busy))])

    def pause(seconds):
        assert seconds == wf.RECHECK_PAUSE_SECONDS
        busy.append("POST /api/send was answered 1s ago")
        return False
    asked = []
    assert wf.tick(None, restart=lambda: asked.append(1), pause=pause) == "busy"
    assert asked == []


def test_a_file_changing_during_the_pause_waits(tree):
    _write(tree, "src/web/a.py", "x = 2\n", mtime=OLD + 10)

    def pause(seconds):
        _write(tree, "src/web/a.py", "x = 3\n", mtime=OLD + 11)
        return False
    asked = []
    assert wf.tick(None, restart=lambda: asked.append(1), pause=pause) == "changing"
    assert asked == []


def test_a_restart_that_cannot_be_recorded_is_not_asked_for(tree, monkeypatch):
    _write(tree, "src/web/a.py", "x = 2\n", mtime=OLD + 10)
    monkeypatch.setattr(wf, "_remember", lambda fp, stale, now: False)
    asked = []
    assert wf.tick(None, restart=lambda: asked.append(1), pause=_no_pause) == "not recorded"
    assert asked == []


def test_the_restart_asks_for_the_web_server_only(monkeypatch):
    sent = {}

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b"{}"

    def fake_urlopen(req, timeout=None):
        sent["url"] = req.full_url
        sent["body"] = json.loads(req.data.decode())
        return _Resp()
    monkeypatch.setattr(wf.urllib.request, "urlopen", fake_urlopen)
    wf._request_web_restart(port=12345)
    assert sent == {"url": "http://127.0.0.1:12345/api/restart",
                    "body": {"scope": "web", "reason": "code changed"}}


# ── switches ──────────────────────────────────────────────────────────────

def test_off_by_default_and_the_preference_turns_it_on(tree, monkeypatch):
    from web import config
    monkeypatch.delenv(wf.ENV_SWITCH, raising=False)
    monkeypatch.setattr(config, "get_kanban_config", lambda: {})
    assert wf.enabled() is False
    _write(tree, "src/web/a.py", "x = 2\n", mtime=OLD + 10)
    asked = []
    assert wf.tick(None, restart=lambda: asked.append(1), pause=_no_pause) == "off"
    monkeypatch.setattr(config, "get_kanban_config", lambda: {"web_auto_restart": True})
    assert wf.enabled() is True
    monkeypatch.setattr(config, "get_kanban_config", lambda: {"web_auto_restart": "yes"})
    assert wf.enabled() is False                   # only a real true counts


def test_the_environment_overrides_the_preference(monkeypatch):
    from web import config
    monkeypatch.setattr(config, "get_kanban_config", lambda: {"web_auto_restart": True})
    monkeypatch.setenv(wf.ENV_SWITCH, "0")
    assert wf.enabled() is False
    monkeypatch.setattr(config, "get_kanban_config", lambda: {})
    monkeypatch.setenv(wf.ENV_SWITCH, "1")
    assert wf.enabled() is True


def test_start_forced_off_records_but_starts_nothing(tree, monkeypatch):
    from web import create_app
    monkeypatch.setattr(wf, "_state", wf._State())
    monkeypatch.setenv(wf.ENV_SWITCH, "0")
    app = create_app(testing=True)
    assert wf.start(app) is None
    assert wf._state.baseline and wf._state.thread is None
    assert wf._EXT not in app.extensions


# ── the request clock ─────────────────────────────────────────────────────

def test_polling_does_not_count_and_a_persons_request_does(monkeypatch):
    from web import create_app
    now = [10_000.0]
    monkeypatch.setattr(wf, "_clock", lambda: now[0])
    app = create_app(testing=True)
    wf._watch_requests(app)
    client = app.test_client()
    client.get("/api/ping")
    client.get("/api/health")
    client.head("/api/sessions")
    client.get("/static/js/app.js")
    assert wf._probe_requests(app, now[0]) == []
    client.get("/api/kanban/config")
    reasons = wf._probe_requests(app, now[0] + 5)
    assert reasons == ["GET /api/kanban/config was answered 5s ago"]
    assert wf._probe_requests(app, now[0] + wf.QUIET_SECONDS) == []


def test_a_request_still_being_answered_holds_the_restart():
    reqs = wf._Requests()
    rid = reqs.begin("POST", "/api/send")
    assert reqs.reasons(100.0) == ["POST /api/send is still being answered"]
    reqs.end(rid, 100.0)
    assert reqs.reasons(100.0 + wf.QUIET_SECONDS + 1) == []


def test_is_polling():
    assert wf.is_polling("GET", "/api/ping")
    assert wf.is_polling("GET", "/api/live/state/abc")
    assert wf.is_polling("HEAD", "/api/anything")
    assert wf.is_polling("POST", "/socket.io/x")
    assert not wf.is_polling("POST", "/api/ping")
    assert not wf.is_polling("GET", "/api/kanban/config")


# ── status and its route ──────────────────────────────────────────────────

def test_status_shape(tree):
    _write(tree, "src/web/a.py", "x = 2\n", mtime=OLD + 10)
    s = wf.status()
    assert {"ok", "enabled", "started_at", "stale", "files", "waiting_on",
            "last_restart_reason"} <= set(s)
    assert s["ok"] is True and s["stale"] is True and s["files"] == ["src/web/a.py"]
    assert s["started_at"] <= time.time()


def test_the_status_route(tree):
    from flask import Flask
    from web.routes import freshness_api
    app = Flask(__name__)
    app.register_blueprint(freshness_api.bp)
    r = app.test_client().get("/api/web/status")
    assert r.status_code == 200 and r.get_json()["ok"] is True
