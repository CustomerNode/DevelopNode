"""Web Push: the device store, sending, the alert trigger, the relay watcher
and the routes.  No test makes a network call: ``push._open`` is replaced by
a fake that records the request."""

import json
import os
import re
import threading
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from web import push


def _b64u(raw: bytes) -> str:
    return push._b64u(raw)


def _device():
    priv = ec.generate_private_key(ec.SECP256R1())
    return {"p256dh": _b64u(push._public_point(priv)), "auth": _b64u(os.urandom(16))}


def _sub(endpoint="https://fcm.googleapis.com/fcm/send/dev-1", **extra):
    return {"endpoint": endpoint, "expirationTime": None, "keys": _device(), **extra}


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class FakeNet:
    """Stands in for the network: records each request, answers ``status``."""

    def __init__(self, status=201):
        self.status = status
        self.requests = []

    def __call__(self, request, timeout):
        self.requests.append(request)
        if isinstance(self.status, Exception):
            raise self.status
        return self.status


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(push, "SUBS_PATH", tmp_path / "data" / "push_subscriptions.json")
    monkeypatch.setattr(push, "VAPID_PATH", tmp_path / "data" / "push_vapid.json")
    monkeypatch.setattr(push, "_vapid", {"path": None, "mtime": None, "signer": None, "public": ""})
    monkeypatch.setattr(push, "_config", lambda: {})
    monkeypatch.setattr(push, "_logged", set())
    monkeypatch.setattr(push, "_sent_at", {})
    monkeypatch.setattr(push, "_last_for", {})
    clock = Clock()
    monkeypatch.setattr(push, "_clock", clock)
    net = FakeNet()
    monkeypatch.setattr(push, "_open", net)
    monkeypatch.delenv("VIBENODE_PUSH", raising=False)
    return {"path": tmp_path / "data" / "push_subscriptions.json", "clock": clock, "net": net}


@pytest.fixture
def inline(monkeypatch):
    """Run the sending thread's work at once, on the caller's thread."""
    monkeypatch.setattr(push, "_submit", lambda fn, *args: fn(*args))


# ---------------------------------------------------------------- endpoints

@pytest.mark.parametrize("endpoint", [
    "https://fcm.googleapis.com/fcm/send/abc",
    "https://web.push.apple.com/QGx-abc",
    "https://updates.push.services.mozilla.com/wpush/v2/abc",
    "https://wns2-par02p.notify.windows.com/w/?token=abc",
    "https://fcm.googleapis.com:443/fcm/send/abc",
])
def test_known_push_services_are_accepted(endpoint):
    assert push.endpoint_allowed(endpoint)


@pytest.mark.parametrize("endpoint", [
    "http://fcm.googleapis.com/fcm/send/abc",           # not https
    "https://127.0.0.1/fcm/send/abc",                   # loopback
    "https://localhost/x",
    "https://[::1]/x",
    "https://example.com/push",                         # unlisted host
    "https://fcm.googleapis.com.example.com/x",         # a listed name as a prefix only
    "https://evilfcm.googleapis.com.example.net/x",
    "https://push.apple.com/x",                         # the bare suffix is not a service host
    "https://x:@fcm.googleapis.com/x",                  # a user / password part
    "https://fcm.googleapis.com:8443/x",                # another port
    "https://fcm.googleapis.com\\@example.com/x",
    "https://fcm.googleapis.com /x",
    "ftp://fcm.googleapis.com/x",
    "", None, 42,
])
def test_anything_else_is_refused(endpoint):
    assert not push.endpoint_allowed(endpoint)


# ---------------------------------------------------------------- the store

def test_subscribe_keeps_the_record_in_a_private_file(store):
    record, reason = push.subscribe(_sub(alert_on=["needs"]),
                                    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0) Safari/604.1")
    assert reason == "" and record["device"] == "iPhone Safari"
    assert record["alert_on"] == ["needs"] and record["last_ok"] is None
    saved = json.loads(store["path"].read_text())
    assert [s["endpoint"] for s in saved] == ["https://fcm.googleapis.com/fcm/send/dev-1"]
    if os.name == "posix":
        assert (store["path"].stat().st_mode & 0o777) == 0o600
    # The same address again updates, never duplicates; unknown kinds are dropped.
    push.subscribe(_sub(alert_on=["needs", "everything"]))
    assert len(push.subscriptions()) == 1
    assert push.subscriptions()[0]["alert_on"] == ["needs"]
    assert push.unsubscribe(endpoint="https://fcm.googleapis.com/fcm/send/dev-1") is True
    assert push.subscriptions() == []
    assert push.unsubscribe(endpoint="https://fcm.googleapis.com/fcm/send/dev-1") is False


@pytest.mark.parametrize("bad, reason", [
    ({"endpoint": "http://fcm.googleapis.com/x", "keys": _device()}, "bad_endpoint"),
    ({"endpoint": "https://127.0.0.1/x", "keys": _device()}, "bad_endpoint"),
    ({"endpoint": "https://push.example.net/x", "keys": _device()}, "bad_endpoint"),
    ({"endpoint": "https://fcm.googleapis.com/x", "keys": {"p256dh": "abc", "auth": "abc"}}, "bad_keys"),
    ({"endpoint": "https://fcm.googleapis.com/x"}, "bad_keys"),
    ("not a dict", "bad_request"),
])
def test_subscribe_refuses_bad_input(store, bad, reason):
    assert push.subscribe(bad) == (None, reason)
    assert not store["path"].exists()


def test_at_most_fifty_devices_and_the_least_used_goes(store):
    for i in range(push.MAX_SUBSCRIPTIONS):
        store["clock"].t += 1
        push.subscribe(_sub("https://fcm.googleapis.com/fcm/send/d%d" % i))
    push._mark_delivered("https://fcm.googleapis.com/fcm/send/d0", store["clock"].t + 100)
    push.subscribe(_sub("https://fcm.googleapis.com/fcm/send/new"))
    ends = {s["endpoint"] for s in push.subscriptions()}
    assert len(ends) == push.MAX_SUBSCRIPTIONS
    assert "https://fcm.googleapis.com/fcm/send/d0" in ends       # used recently: kept
    assert "https://fcm.googleapis.com/fcm/send/d1" not in ends   # oldest unused: dropped
    assert "https://fcm.googleapis.com/fcm/send/new" in ends


def test_a_renewed_subscription_replaces_the_old_one(store):
    push.subscribe(_sub("https://fcm.googleapis.com/fcm/send/old"), "Android Chrome/120")
    push.subscribe(_sub("https://fcm.googleapis.com/fcm/send/new",
                        replaces="https://fcm.googleapis.com/fcm/send/old"))
    subs = push.subscriptions()
    assert [s["endpoint"] for s in subs] == ["https://fcm.googleapis.com/fcm/send/new"]
    assert subs[0]["device"] == "Android Chrome"


def test_the_device_list_shows_no_key_or_address(store):
    push.subscribe(_sub(), "Mozilla/5.0 (Linux; Android 14) Chrome/120")
    listed = push.devices()
    text = json.dumps(listed)
    assert listed[0]["device"] == "Android Chrome" and listed[0]["service"] == "Google"
    assert "fcm.googleapis.com" not in text and "dev-1" not in text
    saved = push.subscriptions()[0]["keys"]
    assert saved["p256dh"] not in text and saved["auth"] not in text
    assert push.unsubscribe(device_id=listed[0]["id"]) is True


# ---------------------------------------------------------------- sending

def test_send_posts_an_encrypted_message_with_the_required_headers(store):
    push.subscribe(_sub())
    sub = push.subscriptions()[0]
    assert push.send(sub, {"title": "Release notes", "body": "Pick one"}, ttl=120, topic="abc") is True
    (req,) = store["net"].requests
    headers = {k.lower(): v for k, v in req.header_items()}
    assert req.get_method() == "POST" and req.full_url == sub["endpoint"]
    assert headers["ttl"] == "120"
    assert headers["content-encoding"] == "aes128gcm"
    assert headers["urgency"] == "high"
    assert headers["topic"] == "abc"
    assert re.fullmatch(r"vapid t=[\w-]+\.[\w-]+\.[\w-]+, k=[\w-]+", headers["authorization"])
    assert b"Release notes" not in req.data       # encrypted
    assert push.subscriptions()[0]["last_ok"] == store["clock"].t


@pytest.mark.parametrize("status", [404, 410])
def test_a_gone_subscription_is_removed(store, status):
    push.subscribe(_sub())
    store["net"].status = status
    assert push.send(push.subscriptions()[0], {"title": "x"}) is False
    assert push.subscriptions() == []


def test_other_failures_never_raise_and_log_once(store, caplog):
    push.subscribe(_sub())
    sub = push.subscriptions()[0]
    store["net"].status = 500
    assert push.send(sub, {"title": "x"}) is False
    assert push.send(sub, {"title": "x"}) is False
    store["net"].status = TimeoutError("slow")
    assert push.send(sub, {"title": "x"}) is False
    assert len([r for r in caplog.records if r.name == "web.push"]) == 1
    assert len(push.subscriptions()) == 1        # kept: it may answer next time


def test_an_address_changed_on_disk_is_refused_at_send_time(store):
    push.subscribe(_sub())
    subs = json.loads(store["path"].read_text())
    subs[0]["endpoint"] = "https://127.0.0.1:5050/api/shutdown"
    store["path"].write_text(json.dumps(subs))
    assert push.send(push.subscriptions()[0], {"title": "x"}) is False
    assert store["net"].requests == []


def test_a_redirect_is_never_followed():
    handler = push._NoRedirect()
    assert handler.redirect_request(None, None, 302, "Found", {}, "https://elsewhere.example/") is None


def test_payload_stays_small():
    p = push.build_payload("T" * 500, "B" * 20000, "/?chat=s1", sid="s1", tag="t",
                           project="-proj", actions=[{"action": "a", "title": "A"}] * 5)
    assert len(json.dumps(p).encode()) < push.MAX_PAYLOAD_BYTES
    assert len(p["actions"]) == 2 and p["sid"] == "s1" and p["url"] == "/?chat=s1"


# ---------------------------------------------------------------- the trigger

def test_notify_dedupes_and_rate_limits(store, inline):
    push.subscribe(_sub())
    net, clock = store["net"], store["clock"]
    assert push.notify_needs_you("s1", "Release notes", "Pick a layout", "/?chat=s1", tag="q1")
    assert len(net.requests) == 1
    # Another question within 20 s: too soon.
    clock.t += 5
    assert not push.notify_needs_you("s1", "Release notes", "Approve it?", "/?chat=s1", tag="q2")
    # The same question again: once per 6 hours.
    clock.t += 60
    assert not push.notify_needs_you("s1", "Release notes", "Pick a layout", "/?chat=s1", tag="q1")
    # Past the 20 s gap the other question goes out.
    assert push.notify_needs_you("s1", "Release notes", "Approve it?", "/?chat=s1", tag="q2")
    # Another session is not held back by the first.
    assert push.notify_needs_you("s2", "Other work", "Pick one", "/?chat=s2", tag="q1")
    assert len(net.requests) == 3
    clock.t += push.DEDUPE_S
    assert push.notify_needs_you("s1", "Release notes", "Pick a layout", "/?chat=s1", tag="q1")
    assert len(net.requests) == 4


def test_only_devices_that_asked_for_the_kind_hear(store, inline):
    push.subscribe(_sub("https://fcm.googleapis.com/fcm/send/a", alert_on=["needs"]))
    push.subscribe(_sub("https://fcm.googleapis.com/fcm/send/b", alert_on=[]))
    push.notify_needs_you("s1", "T", "B", "/?chat=s1")
    assert [r.full_url for r in store["net"].requests] == ["https://fcm.googleapis.com/fcm/send/a"]


def test_no_device_uses_nothing_up(store, inline):
    assert push.notify_needs_you("s1", "T", "B", "/", tag="q")
    push.subscribe(_sub())
    assert push.notify_needs_you("s1", "T", "B", "/", tag="q")     # not a duplicate
    assert len(store["net"].requests) == 1


def test_switches_stop_every_send(store, inline, monkeypatch):
    push.subscribe(_sub())
    monkeypatch.setattr(push, "_config", lambda: {"push_alerts": False})
    push.notify_needs_you("s1", "T", "B", "/", tag="a")
    assert store["net"].requests == []
    monkeypatch.setattr(push, "_config", lambda: {})
    monkeypatch.setenv("VIBENODE_PUSH", "0")
    assert push.notify_needs_you("s1", "T", "B", "/", tag="b") is False
    assert store["net"].requests == []


def test_the_caller_never_waits_for_the_network(store, monkeypatch):
    push.subscribe(_sub())
    release, entered = threading.Event(), threading.Event()

    def slow(request, timeout):
        entered.set()
        release.wait(5)
        return 201

    monkeypatch.setattr(push, "_open", slow)
    assert push.notify_needs_you("s1", "T", "B", "/", tag="slow")   # returns at once
    assert entered.wait(5)
    release.set()


def test_session_url_opens_the_session():
    assert push.session_url("abc") == "/?chat=abc"
    assert push.session_url("abc", "-home-proj") == "/?chat=abc&push_project=-home-proj"


# ---------------------------------------------------------------- the watcher

DECIDE = 'Done.\n```handoff\n{"type": "needs_you", "title": "Layout", "headline": "Two layouts",' \
         ' "needs": {"kind": "decision", "ask": "Pick a layout"}}\n```'
DONE = 'Done.\n```handoff\n{"type": "done", "title": "Fixed", "headline": "It works"}\n```'


def _state(sid, state, **kw):
    data = {"session_id": sid, "state": state, "name": "", "cwd": "/work/proj"}
    data.update(kw)
    return push._digest_event("session_state", data)


def _said(sid, text):
    return push._digest_event("session_entry", {"session_id": sid, "entry": {"kind": "asst", "text": text}})


@pytest.fixture
def watcher():
    clock = Clock()
    offers = []

    def offer(sid, title, body, url, tag=None, kind="needs", project="", actions=None):
        offers.append({"sid": sid, "title": title, "body": body, "url": url, "tag": tag})
        return "queued"

    w = push.Watcher(offer=offer, clock=clock, title_of=lambda sid, info: "Session " + sid)
    return w, clock, offers


def _settle(w, clock):
    clock.t += push.SETTLE_S + 0.1
    w.fire_due()


def test_a_waiting_question_alerts_after_it_settles(watcher):
    w, clock, offers = watcher
    w.handle(_state("s1", "working"))
    w.handle(_state("s1", "waiting", permission={"tool_name": "AskUserQuestion",
                                                 "tool_input": {"questions": [{"question": "Which port?"}]}}))
    w.fire_due()
    assert offers == []
    _settle(w, clock)
    assert offers[0]["body"] == "Which port?" and offers[0]["title"] == "Session s1"
    assert offers[0]["url"].startswith("/?chat=s1")


def test_a_prompt_answered_at_the_desk_sends_nothing(watcher):
    w, clock, offers = watcher
    w.handle(_state("s1", "working"))
    w.handle(_state("s1", "waiting", permission={"tool_name": "Bash", "tool_input": {"command": "ls"}}))
    clock.t += 1
    w.handle(_state("s1", "working"))
    _settle(w, clock)
    assert offers == []


def test_a_turn_ending_on_a_decision_alerts_and_a_done_does_not(watcher):
    w, clock, offers = watcher
    w.handle(_state("s1", "working"))
    w.handle(_said("s1", DECIDE))
    w.handle(_state("s1", "idle"))
    w.handle(_state("s2", "working"))
    w.handle(_said("s2", DONE))
    w.handle(_state("s2", "idle"))
    _settle(w, clock)
    assert [o["sid"] for o in offers] == ["s1"]
    assert offers[0]["body"] == "Pick a layout"


def test_no_alert_for_what_was_not_seen_working_or_continues_alone(watcher):
    w, clock, offers = watcher
    w.handle(_said("s1", DECIDE))
    w.handle(_state("s1", "idle"))                       # never seen working
    w.handle(_state("s2", "working"))
    w.handle(_said("s2", DECIDE))
    w.handle(_state("s2", "idle", retry_at=12345))       # an auto-retry continues it
    w.handle(_state("s3", "working", session_type="title"))
    w.handle(_said("s3", DECIDE))
    w.handle(_state("s3", "idle", session_type="title"))  # a helper session
    w.handle(_state("s4", "working"))
    w.handle(_said("s4", DECIDE))
    w.handle(push._digest_event("session_entry", {"session_id": "s4", "entry": {"kind": "tool_use"}}))
    w.handle(_state("s4", "idle"))                       # the card was not the final message
    _settle(w, clock)
    assert offers == []


def test_a_renamed_session_keeps_its_pending_alert(watcher):
    w, clock, offers = watcher
    w.handle(_state("tmp", "working"))
    w.handle(_state("tmp", "waiting", permission={"tool_name": "Bash", "tool_input": {"command": "make"}}))
    w.handle(push._digest_event("session_id_remapped", {"old_id": "tmp", "new_id": "real"}))
    _settle(w, clock)
    assert offers[0]["sid"] == "real" and offers[0]["body"] == "Asks to use Bash: make"


def test_too_soon_waits_instead_of_dropping():
    clock = Clock()
    answers = ["too_soon", "queued"]
    calls = []

    def offer(*a, **k):
        calls.append(a[0])
        return answers.pop(0)

    w = push.Watcher(offer=offer, clock=clock, title_of=lambda s, i: s)
    w.handle(_state("s1", "working"))
    w.handle(_state("s1", "waiting", permission={"tool_name": "Bash", "tool_input": {}}))
    _settle(w, clock)
    assert calls == ["s1"] and "s1" in w.pending
    clock.t += push.SESSION_GAP_S
    w.fire_due()
    assert calls == ["s1", "s1"] and "s1" not in w.pending


def test_note_event_is_inert_until_started_and_never_raises(monkeypatch):
    monkeypatch.setattr(push, "_events", push.queue.Queue(maxsize=1))
    monkeypatch.setattr(push, "_running", False)
    push.note_event("session_state", {"session_id": "s1", "state": "working"})
    assert push._events.empty()
    monkeypatch.setattr(push, "_running", True)
    push.note_event("session_state", {"session_id": "s1", "state": "working"})
    push.note_event("session_state", {"session_id": "s2", "state": "working"})   # full: dropped
    push.note_event("session_entry", "not a dict")
    push.note_event("other_event", {"session_id": "s1"})
    assert push._events.qsize() == 1


# ---------------------------------------------------------------- routes

@pytest.fixture
def client(store):
    from web import create_app
    from web.routes import push_api
    app = create_app(testing=True)
    if "push_api" not in app.blueprints:
        app.register_blueprint(push_api.bp)
    push_api._tested_at.clear()
    with app.test_client() as c:
        yield c


def test_key_route(client):
    j = client.get("/api/push/key").get_json()
    assert j["ok"] and j["enabled"] and len(push._unb64u(j["key"])) == 65


def test_subscribe_devices_test_and_unsubscribe_routes(client, store):
    body = _sub()
    body["alert_on"] = ["needs"]
    r = client.post("/api/push/subscribe", json=body,
                    headers={"User-Agent": "Mozilla/5.0 (Linux; Android 14) Chrome/120"})
    assert r.status_code == 200 and r.get_json()["device"] == "Android Chrome"

    listed = client.get("/api/push/devices").get_json()
    assert listed["devices"][0]["device"] == "Android Chrome"
    assert "fcm.googleapis.com" not in json.dumps(listed)

    r = client.post("/api/push/test", json={"endpoint": body["endpoint"]})
    assert r.status_code == 200 and r.get_json()["sent"] is True
    assert [q.full_url for q in store["net"].requests] == [body["endpoint"]]
    assert client.post("/api/push/test", json={"endpoint": body["endpoint"]}).status_code == 429
    # Only a device that is subscribed can be tested: never an address handed over.
    r = client.post("/api/push/test", json={"endpoint": "https://fcm.googleapis.com/fcm/send/other"})
    assert r.status_code == 404 and len(store["net"].requests) == 1

    r = client.post("/api/push/unsubscribe", json={"endpoint": body["endpoint"]})
    assert r.get_json()["removed"] is True
    assert client.get("/api/push/devices").get_json()["devices"] == []


def test_subscribe_route_refuses_bad_addresses(client, store):
    for endpoint in ("http://fcm.googleapis.com/x", "https://127.0.0.1/x", "https://push.example.net/x"):
        r = client.post("/api/push/subscribe", json=_sub(endpoint))
        assert r.status_code == 400 and r.get_json()["error"] == "bad_endpoint"
    assert client.post("/api/push/subscribe", data="x", content_type="text/plain").status_code == 400
    assert not store["path"].exists()


def test_another_site_cannot_add_a_device(client, store):
    r = client.post("/api/push/subscribe", json=_sub(), headers={"Origin": "https://attacker.example"})
    assert r.status_code == 403
    assert not store["path"].exists()


def test_routes_honour_the_switch(client, store, monkeypatch):
    monkeypatch.setenv("VIBENODE_PUSH", "0")
    assert client.get("/api/push/key").get_json() == {"ok": True, "key": "", "enabled": False}
    assert client.post("/api/push/subscribe", json=_sub()).status_code == 409


def test_service_worker_is_served_from_the_root(client):
    r = client.get("/sw.js")
    assert r.status_code == 200
    assert r.headers["Service-Worker-Allowed"] == "/"
    assert r.headers["Cache-Control"] == "no-cache"
    assert r.headers["Content-Type"].startswith("text/javascript")
    text = r.get_data(as_text=True)
    assert "addEventListener('push'" in text and "notificationclick" in text
    assert "pushsubscriptionchange" in text


def test_the_service_worker_never_handles_fetches():
    text = (Path(push.__file__).resolve().parent / "static" / "sw.js").read_text()
    code = re.sub(r"/\*.*?\*/|//[^\n]*", "", text, flags=re.S)
    assert not re.search(r"""addEventListener\(\s*['"]fetch['"]""", code)
    assert "onfetch" not in code
    assert "respondWith" not in code


def test_push_js_offers_the_api_without_drawing_anything():
    text = (Path(push.__file__).resolve().parent / "static" / "js" / "push.js").read_text()
    assert "window.VNPush = { supported, state, enable, disable, test }" in text
    assert "createElement" not in text and "innerHTML" not in text
    assert "userVisibleOnly: true" in text and "vn:open-session" in text
