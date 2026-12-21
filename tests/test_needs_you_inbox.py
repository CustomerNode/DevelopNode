"""One "Needs you" queue across every project.

Server: ``src/web/needs_you.py`` and ``GET /api/needs-you``
(``src/web/routes/inbox_api.py``).  Browser: ``src/web/static/js/needs-you.js``.
Fake project folders with small transcripts live under ``tmp_path``; the real
projects folder is never read.
"""

import builtins
import io
import json
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NOW = 1_900_000_000.0            # a fixed "now" so waits are exact


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


def _line(kind, text, epoch, sid):
    return json.dumps({"type": kind, "message": {"role": kind, "content": text},
                       "timestamp": _iso(epoch), "sessionId": sid})


def _card(**c):
    return "Here it is.\n\n```handoff\n" + json.dumps(c) + "\n```"


class _FakeEngine:
    def __init__(self, states):
        self.states = states

    def get_all_states(self):
        return [dict(s) for s in self.states]


@pytest.fixture()
def world(tmp_path, monkeypatch):
    """``make(name, {sid: (reply or None, epoch of the reply)})`` writes a
    project folder under home's encoding; returns the folder."""
    root = tmp_path / "projects"
    root.mkdir()
    import web.config as cfg
    import web.routes.project_api as pa
    import web.sessions as sess
    from web import needs_you
    monkeypatch.setattr(cfg, "_CLAUDE_PROJECTS", root)
    monkeypatch.setattr(pa, "_CLAUDE_PROJECTS", root)
    cfg._summary_cache.clear()
    cfg._summary_cache_index.clear()
    sess._orphan_cache.clear()
    sess._card_cache.clear()
    needs_you.reset_caches()

    def make(name, sessions):
        enc = cfg._encode_cwd(str(Path.home() / name))
        d = root / enc
        d.mkdir(exist_ok=True)
        for sid, (reply, at) in sessions.items():
            lines = [_line("user", "Do the thing", at - 60, sid)]
            if reply is not None:
                lines.append(_line("assistant", reply, at, sid))
            (d / f"{sid}.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
        return d

    yield make
    needs_you.reset_caches()


@pytest.fixture()
def app():
    from web import create_app
    from web.routes import inbox_api
    app = create_app(testing=True)
    # Until src/web/__init__.py registers the blueprint, the test does.
    if inbox_api.bp.name not in app.blueprints:
        app.register_blueprint(inbox_api.bp)
    return app


def _queue(app, engine=None):
    from web import needs_you
    app.session_manager = engine
    with app.test_request_context("/api/needs-you"):
        return needs_you.queue(engine, NOW)


def _decide(headline="Pick a layout", ask="Which layout?", replies=None, kind="decision"):
    needs = {"kind": kind, "ask": ask}
    if replies is not None:
        needs["replies"] = replies
    return _card(type="needs_you", headline=headline, needs=needs)


# ── The rule is the sidebar's ──────────────────────────────────────────

def test_needs_verbs_match_the_sidebars_needs_you_group():
    """The server's Needs-you verbs are exactly session-verb.js's GROUP
    entries that read 'needs', and project_status.group_of agrees for every
    verb a summary card can carry (src/shared/handoff_status.py)."""
    from web import needs_you
    from web.project_status import group_of
    from shared import handoff_status
    js = (ROOT / "src/web/static/js/session-verb.js").read_text(encoding="utf-8")
    m = re.search(r"const GROUP = \{(.*?)\};", js, re.S)
    assert m, "GROUP not found in session-verb.js"
    group = dict(re.findall(r"(\w+):\s*'(\w+)'", m.group(1)))
    js_needs = {v for v, g in group.items() if g == "needs"}
    assert js_needs == set(needs_you.NEEDS_VERBS)
    for verb in handoff_status.VERBS:
        server = group_of({"next_step": {"verb": verb}}, None)
        assert (server == "needs") == (group.get(verb) == "needs"), verb
    # An open permission is the JS 'approve' verb, and Needs you on both sides.
    assert group_of({}, {"state": "waiting"}) == "needs" and group["approve"] == "needs"


# ── The queue ──────────────────────────────────────────────────────────

def test_longest_wait_first_across_projects(app, world):
    world("ny-alpha", {"a-new": (_decide(), NOW - 100),
                       "a-old": (_card(type="done", headline="Shipped"), NOW - 5000)})
    world("ny-beta", {"b-mid": (_decide(headline="Choose"), NOW - 2000)})
    items = _queue(app)
    assert [it["session_id"] for it in items] == ["a-old", "b-mid", "a-new"]
    first = items[0]
    assert first["verb"] == "review" and first["kind"] == "review"
    assert first["ask"] == "Shipped"
    assert abs(first["waiting_since"] - (NOW - 5000)) < 1
    assert first["project_name"] and first["project"].endswith("ny-alpha")
    assert items[2]["verb"] == "decide" and items[2]["ask"] == "Which layout?"
    assert set(first) == {"session_id", "project", "project_name", "title", "verb", "kind",
                          "ask", "waiting_since", "replies", "pinned"}


def test_ask_is_cut_to_200_characters(app, world):
    world("ny-alpha", {"s": (_decide(ask="x" * 500), NOW - 10)})
    assert len(_queue(app)[0]["ask"]) == 200


def test_replies_are_carried_at_most_four(app, world):
    replies = [{"key": k, "label": "Option " + k, "reply": "Go with " + k, "recommended": k == "B"}
               for k in "ABCDE"]
    world("ny-alpha", {"s": (_decide(replies=replies), NOW - 10),
                       "plain": (_decide(), NOW - 20)})
    by = {it["session_id"]: it for it in _queue(app)}
    got = by["s"]["replies"]
    assert [r["key"] for r in got] == ["A", "B", "C", "D"]
    assert got[1] == {"key": "B", "label": "Option B", "reply": "Go with B", "recommended": True}
    assert by["plain"]["replies"] == []


def test_an_approve_card_is_kind_approve(app, world):
    world("ny-alpha", {"s": (_decide(kind="approve", ask="Ship it?"), NOW - 10)})
    it = _queue(app)[0]
    assert (it["verb"], it["kind"]) == ("decide", "approve")


def test_a_hold_removes_a_session_and_a_newer_message_brings_it_back(app, world):
    from web import session_holds
    d = world("ny-alpha", {"s": (_decide(), NOW - 1000), "t": (_decide(), NOW - 900)})
    session_holds.set_hold(d, "s", "standby", NOW - 1000)
    session_holds.set_hold(d, "t", "done", NOW - 900)
    assert _queue(app) == []
    # He writes to "s" again: the hold ends.
    with open(d / "s.jsonl", "a", encoding="utf-8") as f:
        f.write(_line("user", "Another thing", NOW - 50, "s") + "\n")
    assert [it["session_id"] for it in _queue(app)] == ["s"]


def test_permission_and_question_come_from_live_state(app, world):
    world("ny-alpha", {"p": (_card(type="done", headline="x"), NOW - 300),
                       "q": (_card(type="done", headline="y"), NOW - 200)})
    engine = _FakeEngine([
        {"session_id": "p", "state": "waiting",
         "permission": {"tool_name": "Bash", "tool_input": {"command": "make deploy"}}},
        {"session_id": "q", "state": "waiting",
         "permission": {"tool_name": "AskUserQuestion",
                        "tool_input": {"questions": [{"question": "Which colour?"}]}}},
    ])
    by = {it["session_id"]: it for it in _queue(app, engine)}
    assert (by["p"]["verb"], by["p"]["kind"]) == ("approve", "permission")
    assert "make deploy" in by["p"]["ask"]
    assert (by["q"]["verb"], by["q"]["kind"]) == ("approve", "question")
    assert by["q"]["ask"] == "Which colour?"
    assert by["p"]["replies"] == []


def test_a_working_session_is_not_in_the_queue(app, world):
    world("ny-alpha", {"w": (_decide(), NOW - 300)})
    assert _queue(app, _FakeEngine([{"session_id": "w", "state": "working"}])) == []


def test_a_sleeping_session_that_needs_a_decision_stays(app, world):
    world("ny-alpha", {"z": (_decide(), NOW - 300)})
    items = _queue(app, _FakeEngine([{"session_id": "z", "state": "stopped"}]))
    assert [it["session_id"] for it in items] == ["z"]
    assert items[0]["verb"] == "decide"


def test_the_hidden_utility_project_is_skipped(app, world, monkeypatch):
    import web.config as cfg
    world(".claude/_system", {"u": (_decide(), NOW - 300)})
    world("ny-alpha", {"s": (_decide(), NOW - 100)})
    monkeypatch.setattr(cfg, "_SYSTEM_UTILITY_CWD", str(Path.home() / ".claude" / "_system"))
    assert [it["session_id"] for it in _queue(app)] == ["s"]
    # Without a request context the module lists folders itself: still skipped.
    from web import needs_you
    needs_you.reset_caches()
    assert [it["session_id"] for it in needs_you.queue(None, NOW)] == ["s"]


def test_trashed_and_utility_sessions_are_skipped(app, world, monkeypatch):
    import web.session_store as store
    world("ny-alpha", {"gone": (_decide(), NOW - 300), "util": (_decide(), NOW - 200),
                       "s": (_decide(), NOW - 100)})
    real_deleted, real_utility = store._get_deleted_ids, store._get_utility_ids
    monkeypatch.setattr(store, "_get_deleted_ids", lambda p="": real_deleted(p) | {"gone"})
    monkeypatch.setattr(store, "_get_utility_ids", lambda p="": real_utility(p) | {"util"})
    import web.sessions as sess
    monkeypatch.setattr(sess, "_get_deleted_ids", store._get_deleted_ids)
    monkeypatch.setattr(sess, "_get_utility_ids", store._get_utility_ids)
    assert [it["session_id"] for it in _queue(app)] == ["s"]


def _count_opens(monkeypatch):
    opened = []
    real_open, real_io_open = builtins.open, io.open

    def counting(f, *a, **k):
        if str(f).endswith(".jsonl"):
            opened.append(Path(str(f)).name)
        return real_open(f, *a, **k)
    monkeypatch.setattr(builtins, "open", counting)
    monkeypatch.setattr(io, "open", counting)
    return opened


def test_a_cache_hit_does_not_reopen_unchanged_files(app, world, monkeypatch):
    from web import needs_you
    d = world("ny-alpha", {"a": (_decide(), NOW - 300), "b": (_decide(), NOW - 200)})
    world("ny-beta", {"c": (_decide(), NOW - 100)})
    first = _queue(app)
    assert len(first) == 3
    opened = _count_opens(monkeypatch)
    assert _queue(app) == first
    assert opened == []
    # Past the 20 s keep, an unchanged world is still not reopened.
    needs_you._built.clear()
    assert _queue(app) == first
    assert opened == []
    # One transcript changes: only that one is read again.
    with open(d / "b.jsonl", "a", encoding="utf-8") as f:
        f.write(_line("user", "More", NOW - 10, "b") + "\n")
    opened.clear()
    items = _queue(app)
    assert set(opened) == {"b.jsonl"}
    assert [it["session_id"] for it in items] == ["a", "c", "b"]     # b waits since its new message


def test_a_fault_in_one_project_leaves_the_rest(app, world, monkeypatch):
    from web import needs_you
    world("ny-alpha", {"a": (_decide(), NOW - 300)})
    world("ny-beta", {"b": (_decide(), NOW - 100)})
    real = needs_you._records

    def broken(encoded, folder):
        if encoded.endswith("ny-alpha"):
            raise RuntimeError("boom")
        return real(encoded, folder)
    monkeypatch.setattr(needs_you, "_records", broken)
    assert [it["session_id"] for it in _queue(app)] == ["b"]


# ── The route ──────────────────────────────────────────────────────────

def test_route_counts_filters_and_limits(app, world):
    a = world("ny-alpha", {"a1": (_decide(), NOW - 300), "a2": (_decide(), NOW - 200)})
    world("ny-beta", {"b1": (_decide(), NOW - 100)})
    app.session_manager = None
    client = app.test_client()
    data = client.get("/api/needs-you").get_json()
    assert data["ok"] and data["total"] == 3 and len(data["items"]) == 3
    assert sum(data["by_project"].values()) == 3
    assert data["by_project_id"][a.name] == 2
    one = client.get("/api/needs-you?project=" + a.name + "&limit=1").get_json()
    assert one["total"] == 2 and [it["session_id"] for it in one["items"]] == ["a1"]
    assert sum(one["by_project"].values()) == 3            # always the whole queue
    assert client.get("/api/needs-you?limit=x").status_code == 400
    assert client.get("/api/needs-you?limit=-1").status_code == 400
    assert client.get("/api/needs-you?project=../x").status_code == 400


def test_route_with_no_projects_is_empty(app, world):
    app.session_manager = None
    data = app.test_client().get("/api/needs-you").get_json()
    assert data == {"ok": True, "items": [], "total": 0, "by_project": {}, "by_project_id": {}}


# ── The browser module ────────────────────────────────────────────────

def test_the_js_module_is_data_only():
    js = (ROOT / "src/web/static/js/needs-you.js").read_text(encoding="utf-8")
    assert "window.VNNeedsYou = { refresh: refresh, items: items, count: count, failed: failed, nextAfter: nextAfter, brief: brief }" in js
    assert "20000" in js
    for dom in ("document.", "innerHTML", "createElement", "querySelector"):
        assert dom not in js, dom


def test_the_js_module_runs(tmp_path):
    """The real file in node with a fake fetch: cache, nextAfter, 404."""
    import shutil
    import subprocess
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    script = tmp_path / "run.js"
    script.write_text(r"""
const fs = require('fs');
global.window = {};
let calls = 0, mode = 'ok';
global.fetch = (url, opts) => {
  calls++;
  if (mode === 'down') return Promise.reject(new Error('offline'));
  if (mode === '404') return Promise.resolve({ status: 404, ok: false });
  if (url.startsWith('/api/brief')) return Promise.resolve({ status: 200, ok: true, json: () => Promise.resolve({ ok: true, url }) });
  return Promise.resolve({ status: 200, ok: true, json: () => Promise.resolve({ items: [
    { session_id: 'a', replies: [{ key: 'A' }] }, { session_id: 'b', replies: [] }, { session_id: 'c' } ] }) });
};
eval(fs.readFileSync(process.argv[2], 'utf8'));
const N = window.VNNeedsYou;
(async () => {
  const out = {};
  out.empty = N.count();
  out.items = (await N.refresh()).map(i => i.session_id);
  const c0 = calls;
  out.count = N.count();
  out.cachedNoFetch = calls === c0;
  out.after_a = N.nextAfter('a').session_id;
  out.after_c = N.nextAfter('c').session_id;
  out.after_x = N.nextAfter('zzz').session_id;
  N.items()[0].replies[0].key = 'changed';
  out.copySafe = N.items()[0].replies[0].key === 'A';
  out.brief = (await N.brief({ hours: 8 })).url;
  mode = '404';
  out.brief404 = await N.brief({});
  // Nothing answers: the last good queue stays, and the page is told.
  out.after404 = (await N.refresh()).length;
  out.failed404 = N.failed();
  mode = 'down';
  await N.refresh();
  out.failedDown = N.failed();
  mode = 'ok';
  await N.refresh();
  out.failedOk = N.failed();
  console.log(JSON.stringify(out));
})();
""", encoding="utf-8")
    res = subprocess.run([node, str(script), str(ROOT / "src/web/static/js/needs-you.js")],
                         capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, res.stderr
    out = json.loads(res.stdout.strip().splitlines()[-1])
    assert out == {"empty": 0, "items": ["a", "b", "c"], "count": 3, "cachedNoFetch": True,
                   "after_a": "b", "after_c": "a", "after_x": "a", "copySafe": True,
                   "brief": "/api/brief?hours=8", "brief404": None, "after404": 3,
                   "failed404": True, "failedDown": True, "failedOk": False}
