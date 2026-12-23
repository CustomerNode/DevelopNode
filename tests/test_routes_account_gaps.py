"""Routes that had no test calling them: orgs (setup SQL, revoke invites,
leave, phoned-session lookup), the ChatGPT bridge's status and login, Mobile
Command on/off, the 5-hour pace setting, the usage-pace project list, the
manual usage refresh and stopping the release auto-fix.

Every test drives the real app (``create_app(testing=True)``) through the
Flask test client. Everything outside the process is faked: the org's cloud
storage (``httpx.post``), Playwright and the browser profile, the tailscale
CLI, the usage probe's session start, and the release fixer's session
manager. Config, state and transcript folders are redirected into tmp_path.
"""

from __future__ import annotations

import json
import os
import threading
import time
import types

import pytest

# Not this machine: a request from another address on the network.
OTHER_MACHINE = {"environ_base": {"REMOTE_ADDR": "192.168.1.20"}}
# A page from another site, loaded in the local browser.
OTHER_SITE = {"headers": {"Origin": "https://evil.example"}}
# What the preview proxy adds when it relays a request.
PROXY_RELAY = {"headers": {"X-Forwarded-For": "127.0.0.1"}}
NOT_THE_OWNER = [OTHER_MACHINE, OTHER_SITE, PROXY_RELAY]

URL = "https://made-up-project.supabase.co"
PUBLISHABLE = "sb_" + "publishable_" + "madeupmadeupmadeup"
MEMBER_CRED = "member-cred-" + "0001"
MEMBER = "11111111-2222-3333-4444-555555555555"


@pytest.fixture
def env(tmp_path, monkeypatch):
    """The real app with kanban_config.json, the pairing files and the
    socket emit redirected; returns a namespace with the app, client, the
    config path and every socket event emitted."""
    import web
    import web.config as config_mod
    from web import create_app, mobile_auth

    cfg = tmp_path / "kanban_config.json"
    cfg.write_text(json.dumps({"kanban_backend": "sqlite"}), encoding="utf-8")
    monkeypatch.setattr(config_mod, "_KANBAN_CONFIG_FILE", cfg)
    config_mod._kanban_config_cache = None
    monkeypatch.setattr(mobile_auth, "PAIR_FILE", tmp_path / "data" / "mobile_pair.json")
    mobile_auth._state_cache.update(mtime=None, state={})
    monkeypatch.setattr(mobile_auth, "OWNER_FILE", tmp_path / "data" / "mobile_owner.json")
    monkeypatch.setitem(mobile_auth._owner, "login", None)
    mobile_auth.reset_rate_limit()
    monkeypatch.setitem(mobile_auth._mobile_host, "host", "")
    monkeypatch.setitem(mobile_auth._mobile_host, "checked", 1e18)      # never shell out
    monkeypatch.setitem(mobile_auth._mobile_host, "refreshing", False)

    app = create_app(testing=True)
    emitted = []
    monkeypatch.setattr(web.socketio, "emit", lambda ev, data=None, **kw: emitted.append((ev, data)))
    with app.test_client() as client:
        yield types.SimpleNamespace(app=app, client=client, cfg=cfg, emitted=emitted,
                                    tmp=tmp_path)
    config_mod._kanban_config_cache = None


def _config(env) -> dict:
    return json.loads(env.cfg.read_text(encoding="utf-8"))


def _refused(resp):
    assert resp.status_code == 403, resp.get_data(as_text=True)
    assert resp.get_json()["error"] == "local_only"


def _wait(cond, limit=3.0):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return cond()


# ── orgs: a fake cloud storage ──────────────────────────────────────────────

class FakeCloud:
    """Stands in for the org's Supabase: records every RPC and answers from
    ``replies`` (a value, or an (http status, body text) pair for an error)."""

    def __init__(self):
        self.calls = []
        self.replies = {}

    def post(self, url, json=None, headers=None, **kw):
        fn = url.rsplit("/", 1)[-1]
        self.calls.append({"url": url, "fn": fn, "params": json, "headers": headers})
        reply = self.replies.get(fn, None)
        if isinstance(reply, tuple):
            code, text = reply
            return types.SimpleNamespace(status_code=code, text=text,
                                         json=lambda: {"message": text})
        return types.SimpleNamespace(status_code=200, text="", json=lambda: reply)


@pytest.fixture
def orgs(env, monkeypatch, tmp_path_factory):
    import httpx
    import web.config as cfg_mod
    from web.orgs import mirror, phone, store

    cloud = FakeCloud()
    monkeypatch.setattr(httpx, "post", cloud.post)
    monkeypatch.setattr(store, "_tls_context", lambda: None)
    monkeypatch.setattr(store, "MEMBERSHIP_FILE", env.tmp / "vibenode_orgs.json")
    monkeypatch.setattr(phone, "STATE_FILE", env.tmp / "phone.json")
    projects = env.tmp / "projects"
    projects.mkdir()
    monkeypatch.setattr(cfg_mod, "_CLAUDE_PROJECTS", projects)
    # A project folder's name holds ROOT's whole path, under a path that is itself
    # in the temp folder: a short ROOT keeps the two inside Windows' 260 characters.
    monkeypatch.setattr(mirror, "ROOT", tmp_path_factory.mktemp("ph") / "phoned")
    env.cloud, env.store, env.mirror, env.phone, env.projects = cloud, store, mirror, phone, projects
    return env


def _join(env, **extra):
    env.store.save({"url": URL, "key": PUBLISHABLE, "token": MEMBER_CRED, "org_id": "org-1",
                    "org_name": "Acme Robots", "member_id": MEMBER, "username": "dana",
                    "role": "member", **extra})


def _phoned(env, sid, owner="Priya"):
    """A phoned session as the mirror writes it: a grant in the phone state
    and a transcript in the caller's "phoned you" project."""
    d = env.projects / env.mirror.project_encoded(owner)
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{sid}.jsonl").write_text("{}\n", encoding="utf-8")
    state = env.phone._load_state()
    state.setdefault("mirrors", {})[sid] = {"owner": owner}
    env.phone._save_state(state)
    return d


# /api/orgs/setup-sql

def test_setup_sql_returns_the_migration_as_plain_text(env):
    from web.routes import orgs_api
    resp = env.client.get("/api/orgs/setup-sql")
    assert resp.status_code == 200
    assert resp.headers["Content-Type"].startswith("text/plain")
    assert resp.get_data(as_text=True) == orgs_api.MIGRATION.read_text(encoding="utf-8")
    assert "create" in resp.get_data(as_text=True).lower()


@pytest.mark.parametrize("how", NOT_THE_OWNER)
def test_setup_sql_is_refused_to_anyone_but_the_owner(env, how):
    _refused(env.client.get("/api/orgs/setup-sql", **how))


# /api/orgs/invites/revoke

def test_revoke_invites_calls_the_cloud_as_this_member(orgs):
    _join(orgs)
    orgs.cloud.replies["orgs_revoke_invites"] = 3
    resp = orgs.client.post("/api/orgs/invites/revoke")
    assert resp.status_code == 200
    assert resp.get_json() == {"ok": True, "revoked": 3}
    [call] = orgs.cloud.calls
    assert call["url"] == f"{URL}/rest/v1/rpc/orgs_revoke_invites"
    assert call["params"] == {"p_token": MEMBER_CRED}
    assert call["headers"]["apikey"] == PUBLISHABLE


def test_revoke_invites_outside_an_org_is_409_and_calls_nothing(orgs):
    resp = orgs.client.post("/api/orgs/invites/revoke")
    assert resp.status_code == 409
    assert resp.get_json()["error"] == "not_set_up"
    assert orgs.cloud.calls == []


def test_revoke_invites_maps_a_refusal_to_403(orgs):
    _join(orgs)
    orgs.cloud.replies["orgs_revoke_invites"] = (400, '{"message":"not_allowed"}')
    resp = orgs.client.post("/api/orgs/invites/revoke")
    assert resp.status_code == 403
    assert resp.get_json()["error"] == "not_allowed"


@pytest.mark.parametrize("how", NOT_THE_OWNER)
def test_revoke_invites_is_refused_to_anyone_but_the_owner(orgs, how):
    _join(orgs)
    _refused(orgs.client.post("/api/orgs/invites/revoke", **how))
    assert orgs.cloud.calls == []


# /api/orgs/leave

def test_leave_removes_this_member_clears_the_membership_and_the_phoned_projects(orgs):
    _join(orgs)
    phoned = _phoned(orgs, "share-1")
    orgs.mirror.ROOT.mkdir(parents=True)
    other = orgs.projects / "-home-someone-code-Unrelated"
    other.mkdir()
    orgs.cloud.replies["orgs_remove_member"] = True
    resp = orgs.client.post("/api/orgs/leave")
    assert resp.status_code == 200 and resp.get_json() == {"ok": True}
    [call] = orgs.cloud.calls
    assert call["fn"] == "orgs_remove_member"
    assert call["params"] == {"p_token": MEMBER_CRED, "p_member": MEMBER}
    assert orgs.store.load() == {}
    assert not orgs.store.MEMBERSHIP_FILE.exists()
    assert not phoned.exists() and not orgs.mirror.ROOT.exists()
    assert other.is_dir(), "a project that is not a phoned one stays"


def test_leave_when_the_org_already_dropped_this_member_still_leaves(orgs):
    _join(orgs)
    orgs.cloud.replies["orgs_remove_member"] = (400, '{"message":"not_a_member"}')
    resp = orgs.client.post("/api/orgs/leave")
    assert resp.status_code == 200 and resp.get_json() == {"ok": True}
    assert orgs.store.load() == {}


def test_leave_keeps_the_membership_when_the_cloud_call_fails(orgs):
    _join(orgs)
    orgs.cloud.replies["orgs_remove_member"] = (500, "upstream down")
    resp = orgs.client.post("/api/orgs/leave")
    assert resp.status_code == 400
    assert resp.get_json()["error"] == "http_500"
    assert orgs.store.load()["member_id"] == MEMBER, "a failed leave must not forget the org"


def test_leave_outside_an_org_succeeds_without_calling_the_cloud(orgs):
    resp = orgs.client.post("/api/orgs/leave")
    assert resp.status_code == 200 and resp.get_json() == {"ok": True}
    assert orgs.cloud.calls == []


@pytest.mark.parametrize("how", NOT_THE_OWNER)
def test_leave_is_refused_to_anyone_but_the_owner(orgs, how):
    _join(orgs)
    _refused(orgs.client.post("/api/orgs/leave", **how))
    assert orgs.store.load()["member_id"] == MEMBER
    assert orgs.cloud.calls == []


# /api/phone/mirror/<session_id>

def test_mirror_names_the_project_a_phoned_session_lives_in(orgs):
    _phoned(orgs, "share-abc", owner="Priya")
    resp = orgs.client.get("/api/phone/mirror/share-abc")
    assert resp.status_code == 200
    assert resp.get_json() == {"ok": True, "project": orgs.mirror.project_encoded("Priya")}


def test_mirror_without_an_owner_uses_the_friend_project(orgs):
    _phoned(orgs, "share-anon", owner="friend")
    st = orgs.phone._load_state()
    st["mirrors"]["share-anon"] = {"title": "Login bug"}
    orgs.phone._save_state(st)
    resp = orgs.client.get("/api/phone/mirror/share-anon")
    assert resp.status_code == 200
    assert resp.get_json()["project"] == orgs.mirror.project_encoded("friend")


def test_mirror_is_404_without_both_a_grant_and_a_phoned_transcript(orgs):
    # A grant with no transcript in a phoned project.
    orgs.phone._save_state({"mirrors": {"share-nofile": {"owner": "Priya"}}})
    assert orgs.client.get("/api/phone/mirror/share-nofile").status_code == 404
    # A transcript in an ordinary project, with a grant naming it.
    d = orgs.projects / "-home-someone-code-Acme"
    d.mkdir()
    (d / "plain-1.jsonl").write_text("{}\n")
    st = orgs.phone._load_state()
    st["mirrors"]["plain-1"] = {"owner": "Priya"}
    orgs.phone._save_state(st)
    resp = orgs.client.get("/api/phone/mirror/plain-1")
    assert resp.status_code == 404 and resp.get_json()["error"] == "not_found"
    # A transcript in a phoned project but no grant for it.
    _phoned(orgs, "share-x")
    st = orgs.phone._load_state()
    del st["mirrors"]["share-x"]
    orgs.phone._save_state(st)
    assert orgs.client.get("/api/phone/mirror/share-x").status_code == 404


@pytest.mark.parametrize("how", NOT_THE_OWNER)
def test_mirror_is_refused_to_anyone_but_the_owner(orgs, how):
    _phoned(orgs, "share-abc")
    _refused(orgs.client.get("/api/phone/mirror/share-abc", **how))


# ── ChatGPT bridge: Playwright faked, no browser ever starts ────────────────

class FakeBrowserPage:
    def __init__(self, ctx):
        self.ctx = ctx
        self.visited = []

    def goto(self, url, **kw):
        self.visited.append(url)

    def is_closed(self):
        return self.ctx.user_closed


class FakeBrowserContext:
    def __init__(self, cookies=()):
        self._cookies = list(cookies)
        self.user_closed = True          # the person closed the window at once
        self.pages = [FakeBrowserPage(self)]
        self.closed = threading.Event()

    def cookies(self, url):
        return list(self._cookies)

    def new_page(self):
        return self.pages[0]

    def close(self):
        self.closed.set()


@pytest.fixture
def chatgpt(env, monkeypatch):
    import sys
    from web import chatgpt_bridge as cg

    monkeypatch.setattr(cg, "_PROFILE_LOCK", threading.Lock())
    monkeypatch.setattr(cg, "_login_active", threading.Event())
    monkeypatch.setattr(cg, "_ask_active", threading.Event())
    monkeypatch.setattr(cg, "_login", {"id": "", "queue": None, "deadline": 0.0})
    monkeypatch.setattr(cg, "_current_view", 0)
    monkeypatch.setattr(cg, "_status_cache", {"at": 0.0, "value": None})
    monkeypatch.setattr(cg, "_login_shot", {"jpeg": None, "at": 0.0, "w": 0, "h": 0,
                                            "view": 0, "page": None, "where": ""})

    class _PW:
        def __enter__(self):
            return "fake-playwright"

        def __exit__(self, *a):
            return False

    fake_sync = types.ModuleType("playwright.sync_api")
    fake_sync.sync_playwright = lambda: _PW()
    fake_pkg = types.ModuleType("playwright")
    fake_pkg.sync_api = fake_sync
    monkeypatch.setitem(sys.modules, "playwright", fake_pkg)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake_sync)

    state = types.SimpleNamespace(ctx=FakeBrowserContext(), launches=[], cg=cg, fail=None)

    def launch(p, headless):
        state.launches.append(headless)
        if state.fail:
            raise state.fail
        return state.ctx

    monkeypatch.setattr(cg, "_launch_context", launch)
    env.gpt = state
    return env


# /api/chatgpt/status

def test_chatgpt_status_reports_logged_in_from_the_session_cookie(chatgpt):
    chatgpt.gpt.ctx = FakeBrowserContext(
        cookies=[{"name": "__Secure-next-auth.session-token", "value": "x"}])
    resp = chatgpt.client.get("/api/chatgpt/status")
    assert resp.status_code == 200
    assert resp.get_json() == {"ok": True, "logged_in": True, "busy": False,
                               "state": "signed_in", "error": None}
    assert chatgpt.gpt.launches == [True], "status reads the profile headless"
    assert chatgpt.gpt.ctx.closed.is_set()
    assert not chatgpt.gpt.cg._PROFILE_LOCK.locked()


def test_asking_the_status_again_and_again_starts_one_browser_not_one_each_time(chatgpt):
    for _ in range(5):
        assert chatgpt.client.get("/api/chatgpt/status").get_json()["state"] == "signed_out"
    assert chatgpt.gpt.launches == [True]


def test_chatgpt_status_without_the_cookie_is_logged_out(chatgpt):
    chatgpt.gpt.ctx = FakeBrowserContext(cookies=[{"name": "cf_clearance", "value": "x"}])
    body = chatgpt.client.get("/api/chatgpt/status").get_json()
    assert body["logged_in"] is False and body["state"] == "signed_out"


def test_chatgpt_status_is_busy_while_the_login_window_is_open(chatgpt):
    chatgpt.gpt.cg._login_active.set()
    resp = chatgpt.client.get("/api/chatgpt/status").get_json()
    assert resp == {"ok": True, "logged_in": False, "busy": True, "state": "login_open", "error": None}
    assert chatgpt.gpt.launches == [], "no browser is opened while the login window holds the profile"


def test_chatgpt_status_reports_a_browser_failure_as_an_error(chatgpt):
    chatgpt.gpt.fail = RuntimeError("Chrome is not installed")
    resp = chatgpt.client.get("/api/chatgpt/status")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["ok"] is False and body["state"] == "error" and "Chrome is not installed" in body["error"]
    assert not chatgpt.gpt.cg._PROFILE_LOCK.locked()


# /api/chatgpt/login

def test_chatgpt_login_opens_a_visible_window_on_chatgpt_and_releases_the_profile(chatgpt):
    cg = chatgpt.gpt.cg
    resp = chatgpt.client.post("/api/chatgpt/login")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["ok"] is True and "Log in to ChatGPT" in body["message"]
    assert chatgpt.gpt.ctx.closed.wait(3), "the login worker never finished"
    assert chatgpt.gpt.launches == [False], "the login window is a visible one"
    assert chatgpt.gpt.ctx.pages[0].visited == [cg.CHATGPT_URL]
    assert _wait(lambda: not cg._login_active.is_set() and not cg._PROFILE_LOCK.locked())


def test_chatgpt_login_twice_does_not_open_a_second_window(chatgpt):
    chatgpt.gpt.cg._login_active.set()
    resp = chatgpt.client.post("/api/chatgpt/login").get_json()
    assert resp == {"ok": True, "message": "Login window is already open."}
    assert chatgpt.gpt.launches == []


# /api/chatgpt/login/view and /input: signing in from another device

class RemotePage:
    """A login page that records what is relayed to it."""
    def __init__(self, ctx, fail_typing=None, url="https://chatgpt.com/auth/login"):
        self.ctx, self.did, self.viewport_size, self.fail_typing = ctx, [], None, fail_typing
        self.url, self.closed, self.focused = url, False, True
        self.mouse = types.SimpleNamespace(click=lambda x, y: self.did.append(("click", x, y)),
                                           move=lambda x, y: None,
                                           wheel=lambda dx, dy: self.did.append(("scroll", dy)))
        self.keyboard = types.SimpleNamespace(type=self._type, press=lambda k: self.did.append(("key", k)))
        self.visited = []

    def _type(self, text):
        if self.fail_typing:
            raise RuntimeError(f"could not type {text}")
        self.did.append(("text", text))

    def goto(self, url, **kw):
        self.visited.append(url)

    def evaluate(self, js):
        return self.focused          # whether a text box has the cursor

    def is_closed(self):
        return self.closed

    def set_viewport_size(self, size):
        self.viewport_size = dict(size)

    def screenshot(self, **kw):
        return b"JPEG-" + str(len(self.did)).encode()


def _open_login(chatgpt, **page_kw):
    """A login window that stays open until the session cookie appears."""
    ctx = chatgpt.gpt.ctx
    ctx.pages = [RemotePage(ctx, **page_kw)]
    assert chatgpt.client.post("/api/chatgpt/login").get_json()["ok"] is True
    assert _wait(chatgpt.gpt.cg._login_active.is_set)
    return ctx.pages[0]


def _look(chatgpt, after=-1):
    """Look at the window until a picture newer than ``after`` is there, as the
    page does; returns what an action on it must name."""
    got = {}

    def seen():
        r = chatgpt.client.get("/api/chatgpt/login/view")
        if r.status_code == 200 and int(r.headers["X-View-Id"]) > after:
            got.update(session=r.headers["X-View-Session"], view=int(r.headers["X-View-Id"]), resp=r)
            return True
        return False
    assert _wait(seen, 5), "no picture of the window"
    return got


def _act(chatgpt, seen, **body):
    return chatgpt.client.post("/api/chatgpt/login/input",
                               json={"session": seen["session"], "view": seen["view"], **body})


def _finish_login(chatgpt):
    chatgpt.gpt.ctx._cookies = [{"name": "__Secure-next-auth.session-token", "value": "x"}]
    assert chatgpt.gpt.ctx.closed.wait(6), "the window did not close itself once logged in"
    assert _wait(lambda: not chatgpt.gpt.cg._login_active.is_set())


def test_the_login_window_can_be_seen_and_used_from_another_device(chatgpt):
    page = _open_login(chatgpt)
    try:
        seen = _look(chatgpt)
        resp = seen["resp"]
        assert resp.mimetype == "image/jpeg" and resp.data.startswith(b"JPEG-")
        assert resp.headers["Cache-Control"] == "no-store" and resp.headers["X-View-Size"] == "430x820"
        assert page.viewport_size == {"width": 430, "height": 820}, "drawn at phone width for the viewer"
        # each request answers once its action was done, so they land in order
        for body, done in (({"type": "click", "x": 200, "y": 300}, ("click", 200.0, 300.0)),
                           ({"type": "scroll", "dy": 400}, ("scroll", 400.0)),
                           ({"type": "text", "text": "someone@example.com"}, ("text", "someone@example.com")),
                           ({"type": "key", "key": "Enter"}, ("key", "Enter"))):
            r = _act(chatgpt, seen, **body)
            assert r.get_json() == {"ok": True} and page.did[-1] == done
            assert r.headers["Cache-Control"] == "no-store", "what was typed is never cached"
            if body["type"] == "scroll":
                # a scroll moves everything: a tap on the picture before it is refused
                stale = _act(chatgpt, seen, type="click", x=200, y=300)
                assert stale.status_code == 400 and "changed" in stale.get_json()["error"]
                seen = _look(chatgpt, after=seen["view"])
        assert len(page.did) == 4
    finally:
        _finish_login(chatgpt)
    # closed: nothing left to see or to type into, and nothing kept
    assert chatgpt.client.get("/api/chatgpt/login/view").status_code == 410
    assert _act(chatgpt, seen, type="key", key="Enter").status_code == 400
    cg = chatgpt.gpt.cg
    assert cg._login_shot["jpeg"] is None and cg._login_shot["page"] is None and cg._login["queue"] is None


def test_an_action_on_an_old_picture_never_reaches_the_page_that_replaced_it(chatgpt):
    first = _open_login(chatgpt)
    try:
        seen = _look(chatgpt)
        popup = RemotePage(chatgpt.gpt.ctx, url="https://accounts.google.com/signin")
        chatgpt.gpt.ctx.pages.append(popup)        # "Continue with Google" opens a popup
        newer = _look(chatgpt, after=seen["view"])
        stale = _act(chatgpt, seen, type="text", text="abc")
        assert stale.status_code == 400 and "changed" in stale.get_json()["error"]
        assert popup.did == [] and first.did == []
        assert _act(chatgpt, newer, type="text", text="abc").get_json() == {"ok": True}
        assert popup.did == [("text", "abc")] and first.did == []
    finally:
        _finish_login(chatgpt)


def test_a_page_that_moved_on_or_left_the_sign_in_gets_nothing(chatgpt):
    cg = chatgpt.gpt.cg
    page = RemotePage(None, url="https://auth.openai.com/log-in")
    cg._login_shot.update(view=3, page=page, where="https://auth.openai.com/log-in")
    cg._current_view = 3
    ok = cg._Action("text", ("someone@example.com",), "win-1", 3)
    assert cg._carry_out(ok, "win-1", time.monotonic() + 60) and page.did == [("text", "someone@example.com")]
    page.did.clear()
    # the page went on to the password step before the picture showed it
    page.url = "https://auth.openai.com/log-in/password?x=1"
    moved = cg._Action("text", ("made-up-pass",), "win-1", 3)
    assert cg._carry_out(moved, "win-1", time.monotonic() + 60) is False
    assert "changed" in moved.error and page.did == []
    # a picture of a page outside the sign-in: nothing is passed to it
    page.url = "https://made-up-elsewhere.example/login"
    for where in ("https://made-up-elsewhere.example/login", "http://chatgpt.com/auth/login",
                  "https://chatgpt.com:8443/auth/login"):
        page.url = where
        cg._current_view += 1
        cg._login_shot.update(view=cg._current_view, where=cg._where(page))
        off = cg._Action("text", ("made-up-pass",), "win-1", cg._current_view)
        assert cg._carry_out(off, "win-1", time.monotonic() + 60) is False, where
        assert "not a secure part of the ChatGPT sign-in" in off.error and page.did == []
    for host in ("https://accounts.google.com/x", "https://appleid.apple.com/x", "https://chatgpt.com/",
                 "https://auth.openai.com/x"):
        assert cg._signin_site(host)
    for host in ("https://chatgpt.com.made-up.example/", "https://evilchatgpt.com/", "about:blank", "",
                 "http://chatgpt.com/", "https://chatgpt.com:8443/", "https://chatgpt.com:x/"):
        assert not cg._signin_site(host)


def test_an_action_from_a_window_that_closed_never_reaches_the_next_one(chatgpt):
    _open_login(chatgpt)
    old = _look(chatgpt)
    _finish_login(chatgpt)
    chatgpt.gpt.ctx = FakeBrowserContext()
    chatgpt.gpt.ctx.user_closed = False
    page = _open_login(chatgpt)
    try:
        r = _act(chatgpt, old, type="text", text="late")
        assert r.status_code == 400 and "closed" in r.get_json()["error"]
        _look(chatgpt)
        assert page.did == []
    finally:
        _finish_login(chatgpt)


@pytest.mark.parametrize("body", [
    {"type": "key", "key": "F12"}, {"type": "click", "x": 9999, "y": 5}, {"type": "click", "x": "left", "y": 5},
    {"type": "text", "text": ""}, {"type": "text", "text": "x" * 501}, {"type": "run", "text": "x"}, {},
    {"type": "scroll", "dy": 0}, {"type": "scroll", "dy": 5000}, {"type": "scroll", "dy": "down"},
    {"type": "scroll", "dy": True}, {"type": 5}, {"type": "key", "key": "Enter", "session": 7},
    {"type": "key", "key": "Enter", "view": "1"}, {"type": "key", "key": ["Enter"]},
    {"type": "key", "key": {"a": 1}}, [1, 2], "a string"])
def test_only_taps_scrolls_typing_and_four_keys_reach_the_login_window(chatgpt, body):
    page = _open_login(chatgpt)
    try:
        seen = _look(chatgpt)
        if isinstance(body, dict):
            body = {"session": seen["session"], "view": seen["view"], **body}
        resp = chatgpt.client.post("/api/chatgpt/login/input", json=body)
        assert resp.status_code == 400 and resp.get_json()["ok"] is False
        assert page.did == [] and chatgpt.gpt.cg._login["queue"].empty()
    finally:
        _finish_login(chatgpt)


def test_a_broken_body_is_a_clean_refusal_not_a_crash(chatgpt):
    for route in ("/api/chatgpt/login/input", "/api/chatgpt/ask"):
        resp = chatgpt.client.post(route, data="{not json", content_type="application/json")
        assert resp.status_code == 400 and resp.get_json()["ok"] is False
        assert resp.headers["Cache-Control"] == "no-store"
    # JSON lets a number be NaN or Infinity: neither is a scroll distance
    _open_login(chatgpt)
    try:
        seen = _look(chatgpt)
        for dy in ("NaN", "Infinity", "-Infinity", "9" * 400, "-" + "9" * 400):
            raw = '{"type": "scroll", "dy": %s, "session": "%s", "view": %d}' % (dy, seen["session"], seen["view"])
            resp = chatgpt.client.post("/api/chatgpt/login/input", data=raw, content_type="application/json")
            assert resp.status_code == 400, dy
        # a number too big to be a float is a refused tap, not a server error
        for x in ("9" * 400, "true"):
            raw = '{"type": "click", "x": %s, "y": 5, "session": "%s", "view": %d}' % (x, seen["session"], seen["view"])
            resp = chatgpt.client.post("/api/chatgpt/login/input", data=raw, content_type="application/json")
            assert resp.status_code == 400 and "position" in resp.get_json()["error"], x
    finally:
        _finish_login(chatgpt)
    chatgpt.gpt.launches.clear()             # that was the sign-in window itself
    for body in ([], {"prompt": 5}, {"prompt": "x", "files": "a.txt"}, {"prompt": "x", "files": [3]},
                 {"prompt": "x", "chat_url": ["https://chatgpt.com/"]}, {"prompt": "x", "files": False},
                 {"prompt": "x", "files": 0}, {"prompt": "x", "chat_url": False}, {"prompt": "x", "chat_url": 0}):
        resp = chatgpt.client.post("/api/chatgpt/ask", json=body)
        assert resp.status_code == 400 and resp.get_json()["ok"] is False, body
    assert chatgpt.gpt.launches == [], "no browser for a wrong body"


def test_what_is_typed_is_never_written_to_the_log(chatgpt, caplog):
    _open_login(chatgpt, fail_typing=True)
    try:
        seen = _look(chatgpt)
        with caplog.at_level("DEBUG"):
            r = _act(chatgpt, seen, type="text", text="made-up-passphrase-77")
            assert r.status_code == 400 and "remote sign-in" in caplog.text
            # typing that broke partway may have left part of it in the box
            body = r.get_json()
            assert body["unknown"] is True and "Clear the box" in body["error"]
        assert "made-up-passphrase-77" not in caplog.text
        assert "made-up-passphrase-77" not in r.get_data(as_text=True)
    finally:
        _finish_login(chatgpt)


def test_an_action_the_window_did_not_take_in_time_never_runs_later(chatgpt, monkeypatch):
    cg = chatgpt.gpt.cg
    monkeypatch.setattr(cg, "_REMOTE_ACK_SECONDS", 0.05)
    page = RemotePage(None)
    q = cg.queue.Queue(maxsize=2)
    cg._login.update(id="win-1", queue=q, deadline=time.monotonic() + 60)
    cg._login_shot.update(view=3, page=page, where="https://chatgpt.com/auth/login")
    cg._current_view = 3
    cg._login_active.set()
    r = cg.login_input("text", session="win-1", view=3, text="abc")
    assert r["ok"] is False and "Nothing was done" in r["error"] and "unknown" not in r
    act = q.get_nowait()
    assert cg._carry_out(act, "win-1", time.monotonic() + 60) is False and page.did == []
    # a full queue says so instead of growing
    q.put_nowait(cg._Action("key", ("Enter",), "win-1", 3))
    q.put_nowait(cg._Action("key", ("Enter",), "win-1", 3))
    assert "Too many" in cg.login_input("key", session="win-1", view=3, key="Enter")["error"]
    # nothing runs past the window's deadline
    late = cg._Action("key", ("Enter",), "win-1", 3)
    assert cg._carry_out(late, "win-1", time.monotonic() - 1) is False and late.error and page.did == []
    # nor is one let in once the deadline passed
    while not q.empty():
        q.get_nowait()
    cg._login["deadline"] = time.monotonic() - 1
    assert "closed" in cg.login_input("key", session="win-1", view=3, key="Enter")["error"] and q.empty()


def test_an_action_still_running_when_the_wait_ends_is_reported_as_unknown(chatgpt, monkeypatch):
    """It may still go through, so it is never called a failure to retry, and
    the picture it was made on is retired: nothing else made on it runs."""
    cg = chatgpt.gpt.cg
    monkeypatch.setattr(cg, "_REMOTE_ACK_SECONDS", 0.05)
    monkeypatch.setattr(cg, "_REMOTE_ACK_MORE_SECONDS", 0.05)
    release, started = threading.Event(), threading.Event()
    page = RemotePage(None)

    def slow_click(x, y):
        started.set()
        release.wait(5)
        page.did.append(("click", x, y))
    page.mouse.click = slow_click
    q = cg.queue.Queue(maxsize=4)
    cg._login.update(id="win-1", queue=q, deadline=time.monotonic() + 60)
    cg._login_shot.update(view=3, page=page, where="https://chatgpt.com/auth/login")
    cg._current_view = 3
    cg._login_active.set()

    def worker():
        act = q.get(timeout=5)
        cg._carry_out(act, "win-1", time.monotonic() + 60)
    t = threading.Thread(target=worker)
    t.start()
    r = cg.login_input("click", session="win-1", view=3, x=10, y=10)
    assert started.is_set()
    assert r["ok"] is False and r["unknown"] is True and "may have gone through" in r["error"]
    release.set()
    t.join(5)
    assert page.did == [("click", 10.0, 10.0)] and cg._current_view > 3
    after = cg._Action("text", ("abc",), "win-1", 3)
    assert cg._carry_out(after, "win-1", time.monotonic() + 60) is False and "changed" in after.error


@pytest.mark.parametrize("how", NOT_THE_OWNER)
def test_the_login_window_is_refused_to_anyone_but_the_owner(chatgpt, how):
    _refused(chatgpt.client.get("/api/chatgpt/login/view", **how))
    _refused(chatgpt.client.get("/api/chatgpt/status", **how))
    _refused(chatgpt.client.post("/api/chatgpt/login/input", json={"type": "key", "key": "Enter"}, **how))
    _refused(chatgpt.client.post("/api/chatgpt/login", **how))
    _refused(chatgpt.client.post("/api/chatgpt/ask", json={"prompt": "hello"}, **how))
    assert chatgpt.gpt.launches == []


# ── Mobile Command on / off: a fake tailscale CLI ───────────────────────────

class FakeTailscale:
    def __init__(self, https=True):
        self.calls = []
        self.serving = None
        self.https = https

    def run(self, args, timeout=15):
        self.calls.append(list(args))
        if args == ["status", "--json"]:
            return 0, json.dumps({
                "BackendState": "Running",
                "Self": {"DNSName": "box.tail1234.ts.net.", "UserID": 7},
                "User": {"7": {"LoginName": "someone@example.com"}},
                "CertDomains": ["box.tail1234.ts.net"] if self.https else None,
                "Peer": {}}), ""
        if args[:2] == ["serve", "--bg"]:
            self.serving = int(args[2])
            return 0, "", ""
        if args == ["serve", "status", "--json"]:
            if self.serving is None:
                return 0, "{}", ""
            return 0, json.dumps({"Web": {"box.tail1234.ts.net:443": {"Handlers": {
                "/": {"Proxy": f"http://127.0.0.1:{self.serving}"}}}}}), ""
        if args == ["serve", "reset"]:
            self.serving = None
            return 0, "", ""
        raise AssertionError(f"unexpected tailscale call {args}")


@pytest.fixture
def mobile(env, monkeypatch):
    from web import mobile_auth, mobile_command as mc

    ts = FakeTailscale()
    side = {"reviver": 0, "retired": 0, "warmed": []}
    monkeypatch.setattr(mc, "tailscale_bin", lambda: "/opt/fake/tailscale")
    monkeypatch.setattr(mc, "_run_ts", ts.run)
    monkeypatch.setattr(mc, "_spawn_reviver", lambda: side.__setitem__("reviver", side["reviver"] + 1))
    monkeypatch.setattr(mc, "_retire_reviver", lambda: side.__setitem__("retired", side["retired"] + 1))
    monkeypatch.setattr(mc, "_warm_https_cert", lambda dns: side["warmed"].append(dns))
    monkeypatch.setattr(mobile_auth, "set_known_mobile_host", lambda host: None)
    env.ts, env.side, env.mobile_auth = ts, side, mobile_auth
    return env


def _set_cfg(env, data):
    import web.config as config_mod
    env.cfg.write_text(json.dumps(data), encoding="utf-8")
    config_mod._kanban_config_cache = None


def test_mobile_enable_serves_the_port_the_browser_used_and_saves_the_flag(mobile):
    resp = mobile.client.post("/api/mobile/enable", headers={"Host": "127.0.0.1:5177"})
    assert resp.status_code == 200
    body = resp.get_json()
    assert ["serve", "--bg", "5177"] in mobile.ts.calls
    assert body["enabled"] is True and body["serving"] is True and body["port"] == 5177
    assert body["url"] == "https://box.tail1234.ts.net/" and body["needs"] is None
    assert body["auth_enabled"] is False and "code" not in body
    cfg = _config(mobile)
    assert cfg["mobile_command_enabled"] is True and cfg["mobile_command_port"] == 5177
    assert mobile.side["reviver"] == 1 and mobile.side["warmed"] == ["box.tail1234.ts.net"]


def test_mobile_enable_without_tailnet_https_never_runs_serve(mobile):
    mobile.ts.https = False
    body = mobile.client.post("/api/mobile/enable", headers={"Host": "127.0.0.1:5050"}).get_json()
    assert body["needs"] == "enable_https" and body["enabled"] is True
    assert not any(c[:2] == ["serve", "--bg"] for c in mobile.ts.calls)


def test_mobile_enable_shows_the_pairing_code_to_this_machine_when_pairing_is_on(mobile):
    _set_cfg(mobile, {"kanban_backend": "sqlite", "mobile_command_auth": True})
    body = mobile.client.post("/api/mobile/enable", headers={"Host": "127.0.0.1:5050"}).get_json()
    assert body["auth_enabled"] is True
    assert mobile.mobile_auth.pair_code() in json.dumps(body)


def test_mobile_disable_resets_serve_and_clears_the_flag(mobile):
    mobile.client.post("/api/mobile/enable", headers={"Host": "127.0.0.1:5050"})
    resp = mobile.client.post("/api/mobile/disable")
    assert resp.status_code == 200
    body = resp.get_json()
    assert ["serve", "reset"] in mobile.ts.calls
    assert body["enabled"] is False and body["serving"] is False
    assert body["auth_enabled"] is False
    assert _config(mobile)["mobile_command_enabled"] is False
    assert mobile.side["retired"] == 1


def test_mobile_disable_without_tailscale_still_turns_the_flag_off(mobile, monkeypatch):
    from web import mobile_command as mc
    _set_cfg(mobile, {"kanban_backend": "sqlite", "mobile_command_enabled": True})
    monkeypatch.setattr(mc, "tailscale_bin", lambda: None)
    body = mobile.client.post("/api/mobile/disable").get_json()
    assert body["enabled"] is False and body["needs"] == "install_tailscale"
    assert mobile.ts.calls == []
    assert _config(mobile)["mobile_command_enabled"] is False


# ── /api/pace-5h/setting ───────────────────────────────────────────────────

@pytest.fixture
def pace(env, monkeypatch):
    from engine import usage_limits
    from web import pace_5h

    window = {"window": {"share": 4.0, "used": 1.0, "reset_at": time.time() + 3600, "hit": False}}
    monkeypatch.setattr(pace_5h, "load", lambda path=None: dict(window))
    monkeypatch.setattr(usage_limits, "load", lambda *a, **k: {})
    env.pace = pace_5h
    return env


def test_pace_setting_saves_a_step_and_returns_the_new_reading(pace):
    resp = pace.client.post("/api/pace-5h/setting", json={"mult": 2})
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["ok"] is True and body["mult"] == 2.0 and body["active"] is True
    assert _config(pace)["pace_5h_mult"] == 2.0
    assert [e for e, _ in pace.emitted] == ["pace_5h"]
    assert pace.emitted[0][1]["mult"] == 2.0


def test_pace_setting_zero_turns_it_off_and_removes_the_setting(pace):
    pace.client.post("/api/pace-5h/setting", json={"mult": 3})
    body = pace.client.post("/api/pace-5h/setting", json={"mult": 0}).get_json()
    assert body["mult"] == 0.0 and body["active"] is False
    assert "pace_5h_mult" not in _config(pace)


@pytest.mark.parametrize("mult", [7, 0.5, -1, "fast", [2]])
def test_pace_setting_refuses_anything_but_a_slider_step(pace, mult):
    pace.client.post("/api/pace-5h/setting", json={"mult": 1.5})
    resp = pace.client.post("/api/pace-5h/setting", json={"mult": mult})
    assert resp.status_code == 400
    assert "mult must" in resp.get_json()["error"]
    assert _config(pace)["pace_5h_mult"] == 1.5, "a refused value leaves the saved one"


# ── /api/usage-pace/projects ───────────────────────────────────────────────

def test_usage_pace_projects_lists_real_projects_busiest_first_with_names(env, monkeypatch):
    import web.config as config_mod
    from web.routes import usage_pace_api

    from pathlib import Path
    # The suite gives each test its own home folder (tests/conftest.py).
    home = Path.home() / "usage-pace-gaps"
    assert not str(env.tmp / "outside").startswith(str(home))
    utility = home / ".claude" / "_system"
    alpha, beta, outside = home / "work" / "alpha", home / "work" / "beta-site", env.tmp / "outside"
    for d in (utility, alpha, beta, outside):
        d.mkdir(parents=True)
    projects = env.tmp / "projects"
    names = env.tmp / "project_names.json"
    names.write_text(json.dumps({"-alpha": "Alpha Team"}), encoding="utf-8")
    monkeypatch.setattr(usage_pace_api, "_CLAUDE_PROJECTS", projects)
    monkeypatch.setattr(usage_pace_api, "_SYSTEM_UTILITY_CWD", str(utility))
    monkeypatch.setattr(config_mod, "_PROJECT_NAMES_FILE", names)

    def proj(enc, cwd, n):
        d = projects / enc
        d.mkdir(parents=True)
        for i in range(n):
            (d / f"s{i}.jsonl").write_text(json.dumps({"type": "user", "cwd": str(cwd)}) + "\n")

    proj("-alpha", alpha, 1)
    proj("-beta", beta, 3)
    proj("-utility", utility, 9)        # VibeNode's hidden project: never offered
    proj("-outside", outside, 5)        # not under the home folder
    old = projects / "-alpha" / "old.jsonl"
    old.write_text(json.dumps({"cwd": str(alpha)}) + "\n")
    t = time.time() - 40 * 86400
    os.utime(old, (t, t))               # older than 30 days: not counted

    resp = env.client.get("/api/usage-pace/projects")
    assert resp.status_code == 200
    out = resp.get_json()["projects"]
    assert [(p["encoded"], p["name"], p["recent"]) for p in out] == [
        ("-beta", "beta-site", 3), ("-alpha", "Alpha Team", 1)]
    assert out[0]["cwd"] == str(beta)


def test_usage_pace_projects_with_no_transcripts_is_empty(env, monkeypatch):
    from web.routes import usage_pace_api
    monkeypatch.setattr(usage_pace_api, "_CLAUDE_PROJECTS", env.tmp / "none")
    assert env.client.get("/api/usage-pace/projects").get_json() == {"projects": []}


# ── /api/usage-limits/refresh ──────────────────────────────────────────────

@pytest.fixture
def probe(env, monkeypatch):
    from engine import usage_limits
    from web import usage_probe

    state = {"windows": {"session": {"percent": 12}}}
    monkeypatch.setattr(usage_limits, "load", lambda *a, **k: state)
    runs = []
    monkeypatch.setattr(usage_probe, "_run", lambda sm: runs.append(sm))
    monkeypatch.setattr(usage_probe, "_last_attempt", 0.0)
    monkeypatch.setattr(usage_probe, "_running", False)
    monkeypatch.setattr(usage_probe, "_backoff_until", 0.0)

    class SM:
        is_connected = True

    env.app.session_manager = SM()
    env.probe, env.runs, env.state = usage_probe, runs, state
    return env


def test_refresh_starts_one_manual_probe_on_the_session_engine(probe, monkeypatch):
    seen = []
    real = probe.probe.maybe_start

    def spy(sm, state, manual=False, now=None):
        seen.append((sm, state, manual))
        return real(sm, state, manual=manual, now=now)

    monkeypatch.setattr(probe.probe, "maybe_start", spy)
    resp = probe.client.post("/api/usage-limits/refresh")
    assert resp.status_code == 200
    assert resp.get_json() == {"ok": True, "started": True}
    assert seen == [(probe.app.session_manager, probe.state, True)]
    assert _wait(lambda: probe.runs == [probe.app.session_manager])


def test_refresh_twice_within_a_minute_starts_only_one_probe(probe):
    assert probe.client.post("/api/usage-limits/refresh").get_json()["started"] is True
    assert _wait(lambda: len(probe.runs) == 1)
    probe.probe._running = False            # the first probe has finished
    assert probe.client.post("/api/usage-limits/refresh").get_json() == {"ok": True, "started": False}
    assert len(probe.runs) == 1


def test_refresh_with_the_session_engine_down_starts_nothing(probe):
    probe.app.session_manager.is_connected = False
    assert probe.client.post("/api/usage-limits/refresh").get_json() == {"ok": True, "started": False}
    assert probe.runs == []


def test_refresh_is_a_post(probe):
    assert probe.client.get("/api/usage-limits/refresh").status_code == 405


# ── /api/release-fix/stop ──────────────────────────────────────────────────

class FixerSM:
    def __init__(self):
        self.closed, self.removed = [], []
        self.done = threading.Event()

    def close_session_sync(self, sid):
        self.closed.append(sid)

    def remove_session(self, sid):
        self.removed.append(sid)
        self.done.set()


@pytest.fixture
def fix(env, monkeypatch):
    from web import release_fix as rf
    monkeypatch.setattr(rf, "STATE_FILE", env.tmp / "release_fix.json")
    monkeypatch.setattr(rf, "_stop", threading.Event())
    monkeypatch.setattr(rf, "_job", None)
    env.app.session_manager = FixerSM()
    env.rf = rf
    return env


@pytest.mark.parametrize("stage", ["fixing", "testing"])
def test_stop_cancels_a_running_fix_and_disposes_of_its_session(fix, stage):
    fix.rf._job = {"id": "job-1", "stage": stage, "session_id": "fixer-7"}
    resp = fix.client.post("/api/release-fix/stop")
    assert resp.status_code == 200 and resp.get_json() == {"ok": True}
    assert fix.rf._stop.is_set()
    assert fix.app.session_manager.done.wait(3)
    assert fix.app.session_manager.closed == ["fixer-7"]
    assert fix.app.session_manager.removed == ["fixer-7"]
    saved = json.loads(fix.rf.STATE_FILE.read_text())
    assert saved["stage"] == "cancelled" and saved["dismissed"] is True


@pytest.mark.parametrize("job", [None, {"id": "job-2", "stage": "ready", "session_id": "fixer-8"},
                                 {"id": "job-3", "stage": "failed"}])
def test_stop_with_nothing_running_changes_nothing(fix, job):
    fix.rf._job = dict(job) if job else None
    resp = fix.client.post("/api/release-fix/stop")
    assert resp.status_code == 200 and resp.get_json() == {"ok": False}
    assert not fix.rf._stop.is_set()
    assert fix.rf._job == job
    assert fix.app.session_manager.closed == []
    assert not fix.rf.STATE_FILE.exists()


@pytest.mark.parametrize("how", NOT_THE_OWNER)
def test_stop_is_refused_to_anyone_but_the_owner(fix, how):
    fix.rf._job = {"id": "job-1", "stage": "fixing", "session_id": "fixer-7"}
    _refused(fix.client.post("/api/release-fix/stop", **how))
    assert fix.rf._job["stage"] == "fixing" and not fix.rf._stop.is_set()


def test_typing_goes_nowhere_unless_a_text_box_has_the_cursor(chatgpt):
    page = _open_login(chatgpt)
    try:
        page.focused = False
        seen = _look(chatgpt)
        r = _act(chatgpt, seen, type="text", text="someone@example.com")
        assert r.status_code == 400 and "No text box has the cursor" in r.get_json()["error"]
        assert page.did == [], "nothing was typed"
        page.focused = True
        assert _act(chatgpt, _look(chatgpt), type="text", text="abc").get_json() == {"ok": True}
    finally:
        _finish_login(chatgpt)


def test_an_answer_is_set_with_its_error_in_one_step(chatgpt):
    """A request giving up must never read "answered" before the error is
    set: the state, the error and the done mark change under one lock."""
    cg = chatgpt.gpt.cg
    seen = []

    class Watched(cg._Action):
        def answer(self, error=""):
            seen.append(self.lock.locked())
            super().answer(error)

    for error in ("", "That did not work."):
        act = Watched("click", (1, 1), "win-1", 3)
        act.state = "running"
        cg._finish(act, error)
        assert act.state == "answered" and act.done.is_set() and act.error == error
    assert seen == [True, True]


def test_status_while_a_message_is_being_sent_says_so_even_with_a_kept_answer(chatgpt):
    cg = chatgpt.gpt.cg
    assert chatgpt.client.get("/api/chatgpt/status").get_json()["state"] == "signed_out"
    cg._ask_active.set()
    try:
        body = chatgpt.client.get("/api/chatgpt/status").get_json()
        assert body["state"] == "asking" and body["busy"] is True
    finally:
        cg._ask_active.clear()


def test_status_checks_at_the_same_moment_start_one_browser(chatgpt, monkeypatch):
    cg = chatgpt.gpt.cg
    gate = threading.Event()
    launched = []

    def slow_launch(p, headless):
        launched.append(headless)
        gate.wait(5)
        return chatgpt.gpt.ctx
    monkeypatch.setattr(cg, "_launch_context", slow_launch)
    results = []
    threads = [threading.Thread(target=lambda: results.append(cg.status())) for _ in range(6)]
    for t in threads:
        t.start()
    assert _wait(lambda: launched)
    time.sleep(0.2)                       # the others are now waiting for the browser
    gate.set()
    for t in threads:
        t.join(5)
    assert launched == [True] and len(results) == 6
    assert {r["state"] for r in results} == {"signed_out"}
