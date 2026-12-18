"""Behaviour tests for Workflow (kanban) routes no other test calls.

Routes: unlinked-sessions, planner/chat, planner/accept, tasks/batch-context,
migrate/test, setup-schema, migrate/status.

Every test runs on the shared ``kanban_app`` fixture (tests/conftest.py): a
throwaway SQLite board in tmp_path, a sandboxed kanban_config.json, and a
MagicMock session manager.  The planner's model call and the Supabase client
are replaced; nothing here reaches the network or the Claude CLI.
"""

import json
import subprocess
import sys
import types

import pytest


def _task(client, title, **extra):
    resp = client.post("/api/kanban/tasks", json={"title": title, **extra})
    assert resp.status_code == 200, resp.get_json()
    return resp.get_json()


# ---------------------------------------------------------------------------
# GET /api/kanban/unlinked-sessions
# ---------------------------------------------------------------------------

class TestUnlinkedSessions:

    def test_lists_only_sessions_with_no_task(self, kanban_app):
        app, client, repo = kanban_app
        task = _task(client, "Paint the shed")
        repo.link_session(task["id"], "sess-linked")
        app.session_manager.get_all_states.return_value = [
            {"id": "sess-linked", "name": "Linked one", "state": "idle"},
            {"id": "sess-free", "display_title": "Free one", "state": "working"},
            {"session_id": "sess-alt", "state": "stopped"},
        ]
        resp = client.get("/api/kanban/unlinked-sessions")
        assert resp.status_code == 200
        rows = resp.get_json()
        assert rows == [
            {"id": "sess-free", "display_title": "Free one", "state": "working"},
            # No name at all: the id stands in for it.
            {"id": "sess-alt", "display_title": "sess-alt", "state": "stopped"},
        ]

    def test_hidden_and_idless_sessions_are_left_out(self, kanban_app):
        app, client, repo = kanban_app
        app.session_manager.get_all_states.return_value = [
            {"id": "sess-util", "name": "_planner helper"},
            {"name": "no id here"},
            {"id": "sess-ok", "name": "Garden notes"},
        ]
        rows = client.get("/api/kanban/unlinked-sessions").get_json()
        assert [r["id"] for r in rows] == ["sess-ok"]
        # A session with no state reports "stopped".
        assert rows[0]["state"] == "stopped"

    def test_engine_failure_is_a_500_with_the_error(self, kanban_app):
        app, client, repo = kanban_app
        app.session_manager.get_all_states.side_effect = RuntimeError("engine gone")
        resp = client.get("/api/kanban/unlinked-sessions")
        assert resp.status_code == 500
        assert "engine gone" in resp.get_json()["error"]


# ---------------------------------------------------------------------------
# POST /api/kanban/planner/chat
# ---------------------------------------------------------------------------

_PLAN_JSON = {
    "response": "Split into two parts",
    "tasks": [
        {"title": "Buy paint", "description": "", "verification_url": None,
         "subtasks": [{"title": "Pick colour", "subtasks": []}]},
    ],
}


class _FakeCLI:
    """Stands in for subprocess.run when the planner falls back to the CLI."""

    def __init__(self, stdout="", returncode=0, stderr=""):
        self.calls = []
        self.stdout, self.returncode, self.stderr = stdout, returncode, stderr

    def __call__(self, cmd, **kw):
        self.calls.append((cmd, kw))
        return types.SimpleNamespace(returncode=self.returncode,
                                     stdout=self.stdout, stderr=self.stderr)


@pytest.fixture
def planner(kanban_app, monkeypatch):
    """No API key, a fake CLI, and a fixed route list for the planner."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    import web.kanban.ai_planner as ai_planner
    monkeypatch.setattr(ai_planner, "detect_verification_urls",
                        lambda *a, **k: {"/garden": "Garden page"})
    fake = _FakeCLI(stdout="```json\n" + json.dumps(_PLAN_JSON) + "\n```")
    monkeypatch.setattr(subprocess, "run", fake)
    return kanban_app, fake


class TestPlannerChat:

    def test_empty_message_is_refused_without_calling_a_model(self, planner):
        (app, client, repo), fake = planner
        resp = client.post("/api/kanban/planner/chat", json={"message": "   "})
        assert resp.status_code == 400
        assert fake.calls == []

    def test_fenced_json_reply_becomes_a_proposal(self, planner):
        (app, client, repo), fake = planner
        _task(client, "Existing chore")
        resp = client.post("/api/kanban/planner/chat", json={
            "message": "Plan the shed",
            "history": [
                {"role": "user", "content": "earlier ask"},
                {"role": "assistant", "content": "earlier answer"},
                {"role": "system", "content": "dropped"},
            ],
        })
        assert resp.status_code == 200
        body = resp.get_json()
        assert body["response"] == "Split into two parts"
        assert body["proposal"] == {"tasks": _PLAN_JSON["tasks"]}

        # One CLI call, never a real one: argv and prompt are what we expect.
        assert len(fake.calls) == 1
        cmd, kw = fake.calls[0]
        assert cmd[0] == "claude" and cmd[1] == "-p"
        prompt = cmd[2]
        assert "[USER]\nearlier ask" in prompt
        assert "[ASSISTANT]\nearlier answer" in prompt
        assert "dropped" not in prompt
        assert prompt.rstrip().endswith("[USER]\nPlan the shed")
        # The board and the detected routes are given to the planner.
        assert "Existing chore" in prompt
        assert "/garden: Garden page" in prompt

    def test_bare_json_with_braces_in_strings_is_extracted(self, planner, monkeypatch):
        (app, client, repo), fake = planner
        plan = {"response": "ok {not a brace}", "tasks": [{"title": "Rake {leaves}"}]}
        fake.stdout = "Here you go: " + json.dumps(plan) + " trailing words"
        body = client.post("/api/kanban/planner/chat",
                           json={"message": "x"}).get_json()
        assert body["response"] == "ok {not a brace}"
        assert body["proposal"] == {"tasks": [{"title": "Rake {leaves}"}]}

    def test_plain_text_reply_has_no_proposal(self, planner):
        (app, client, repo), fake = planner
        fake.stdout = "I could not plan that."
        body = client.post("/api/kanban/planner/chat",
                           json={"message": "x"}).get_json()
        assert body == {"response": "I could not plan that.", "proposal": None}

    def test_cli_failure_is_a_500_with_its_stderr(self, planner):
        (app, client, repo), fake = planner
        fake.returncode, fake.stderr = 1, "auth broke"
        resp = client.post("/api/kanban/planner/chat", json={"message": "x"})
        assert resp.status_code == 500
        assert "auth broke" in resp.get_json()["error"]

    def test_empty_cli_output_is_a_500(self, planner):
        (app, client, repo), fake = planner
        fake.stdout = "   "
        resp = client.post("/api/kanban/planner/chat", json={"message": "x"})
        assert resp.status_code == 500
        assert resp.get_json()["error"] == "No response from AI planner"

    def test_api_key_path_uses_the_api_and_skips_the_cli(self, planner, monkeypatch):
        (app, client, repo), fake = planner
        seen = {}

        class _Messages:
            def create(self, **kw):
                seen.update(kw)
                text = "```json\n" + json.dumps(_PLAN_JSON) + "\n```"
                return types.SimpleNamespace(content=[types.SimpleNamespace(text=text)])

        class _Client:
            def __init__(self):
                self.messages = _Messages()

        monkeypatch.setitem(sys.modules, "anthropic",
                            types.SimpleNamespace(Anthropic=_Client))
        monkeypatch.setenv("ANTHROPIC_API_KEY", "made-up-key")
        body = client.post("/api/kanban/planner/chat",
                           json={"message": "Plan the shed"}).get_json()
        assert body["proposal"] == {"tasks": _PLAN_JSON["tasks"]}
        assert fake.calls == []
        assert seen["messages"][-1] == {"role": "user", "content": "Plan the shed"}
        assert "/garden: Garden page" in seen["system"]

    def test_api_error_falls_back_to_the_cli(self, planner, monkeypatch):
        (app, client, repo), fake = planner

        class _Client:
            def __init__(self):
                raise RuntimeError("api down")

        monkeypatch.setitem(sys.modules, "anthropic",
                            types.SimpleNamespace(Anthropic=_Client))
        monkeypatch.setenv("ANTHROPIC_API_KEY", "made-up-key")
        body = client.post("/api/kanban/planner/chat",
                           json={"message": "x"}).get_json()
        assert body["proposal"] == {"tasks": _PLAN_JSON["tasks"]}
        assert len(fake.calls) == 1


# ---------------------------------------------------------------------------
# POST /api/kanban/planner/accept
# ---------------------------------------------------------------------------

class TestPlannerAccept:

    def test_empty_proposal_is_refused(self, kanban_app):
        app, client, repo = kanban_app
        resp = client.post("/api/kanban/planner/accept", json={"proposal": {"tasks": []}})
        assert resp.status_code == 400
        resp = client.post("/api/kanban/planner/accept", json={})
        assert resp.status_code == 400

    def test_tree_is_inserted_with_parents_and_counts(self, kanban_app):
        app, client, repo = kanban_app
        resp = client.post("/api/kanban/planner/accept", json={"proposal": {"tasks": [
            {"title": "Shed", "description": "outdoor", "verification_url": "http://x.test/shed",
             "subtasks": [{"title": "Walls"}, {"title": "Roof",
                                                "subtasks": [{"title": "Shingles"}]}]},
            {"title": "Fence"},
        ]}})
        assert resp.status_code == 200
        body = resp.get_json()
        assert body["created_count"] == 5
        assert len(body["created_ids"]) == 2

        shed, fence = (repo.get_task(i) for i in body["created_ids"])
        assert shed.title == "Shed" and shed.description == "outdoor"
        assert shed.verification_url == "http://x.test/shed"
        assert shed.parent_id is None and fence.title == "Fence"
        assert shed.position < fence.position
        kids = {c.title: c for c in repo.get_children(shed.id)}
        assert set(kids) == {"Walls", "Roof"}
        assert [c.title for c in repo.get_children(kids["Roof"].id)] == ["Shingles"]
        assert repo.get_task(kids["Walls"].id).status.value == "not_started"

    def test_insert_at_top_goes_above_existing_tasks(self, kanban_app):
        app, client, repo = kanban_app
        old = _task(client, "Old chore")
        body = client.post("/api/kanban/planner/accept", json={
            "insert_position": "top",
            "proposal": {"tasks": [{"title": "Urgent A"}, {"title": "Urgent B"}]},
        }).get_json()
        a, b = (repo.get_task(i) for i in body["created_ids"])
        assert a.position < b.position < old["position"]

    def test_item_with_an_existing_id_is_updated_not_duplicated(self, kanban_app):
        app, client, repo = kanban_app
        existing = _task(client, "Draft title")
        body = client.post("/api/kanban/planner/accept", json={"proposal": {"tasks": [
            {"id": existing["id"], "title": "Final title", "description": "now clear",
             "subtasks": [{"title": "New child"}]},
        ]}}).get_json()
        assert body["created_count"] == 2
        assert body["created_ids"] == [existing["id"]]
        t = repo.get_task(existing["id"])
        assert t.title == "Final title" and t.description == "now clear"
        assert [c.title for c in repo.get_children(existing["id"])] == ["New child"]

    def test_scoped_plan_replaces_the_parents_subtree(self, kanban_app):
        app, client, repo = kanban_app
        parent = _task(client, "Garden")
        stale = _task(client, "Old weeding", parent_id=parent["id"])
        body = client.post("/api/kanban/planner/accept", json={
            "parent_id": parent["id"],
            "proposal": {"tasks": [{"title": "Garden v2", "description": "redo",
                                     "subtasks": [{"title": "Plant"}, {"title": "Water"}]}]},
        }).get_json()
        assert body["created_ids"][0] == parent["id"]
        assert repo.get_task(stale["id"]) is None
        p = repo.get_task(parent["id"])
        assert p.title == "Garden v2" and p.description == "redo"
        assert sorted(c.title for c in repo.get_children(parent["id"])) == ["Plant", "Water"]


# ---------------------------------------------------------------------------
# POST /api/kanban/tasks/batch-context
# ---------------------------------------------------------------------------

class TestBatchContext:

    @pytest.mark.parametrize("body", [{}, {"task_ids": []}, {"task_ids": "abc"}])
    def test_missing_or_wrong_task_ids_is_400(self, kanban_client, body):
        resp = kanban_client.post("/api/kanban/tasks/batch-context", json=body)
        assert resp.status_code == 400

    def test_more_than_twenty_is_refused(self, kanban_client):
        resp = kanban_client.post("/api/kanban/tasks/batch-context",
                                  json={"task_ids": [f"t{i}" for i in range(21)]})
        assert resp.status_code == 400
        assert "20" in resp.get_json()["error"]

    def test_each_context_lists_every_sibling(self, kanban_app):
        app, client, repo = kanban_app
        a = _task(client, "Fix the gate")
        b = _task(client, "Oil the hinge")
        resp = client.post("/api/kanban/tasks/batch-context",
                           json={"task_ids": [a["id"], b["id"], "no-such-task"]})
        assert resp.status_code == 200
        ctx = resp.get_json()["contexts"]
        assert set(ctx) == {a["id"], b["id"], "no-such-task"}
        for tid in (a["id"], b["id"]):
            assert "Batch Execution -- Sibling Sessions" in ctx[tid]
            assert "- Fix the gate\n" in ctx[tid]
            assert "- Oil the hinge\n" in ctx[tid]
        # Each context starts with its own task's context.
        assert ctx[a["id"]].index("Fix the gate") < ctx[a["id"]].index("Batch Execution")
        # A task that does not exist gets an empty context, not an error.
        assert ctx["no-such-task"] == ""


# ---------------------------------------------------------------------------
# Supabase stand-in for migrate/test and setup-schema
# ---------------------------------------------------------------------------

@pytest.fixture
def fake_supabase(monkeypatch):
    import web.db.supabase_backend as sb

    class FakeRepo:
        made = []
        init_error = None
        provisioned = []
        provision_error = None

        def __init__(self, url, key):
            self.url, self.key = url, key
            FakeRepo.made.append(self)

        def initialize(self):
            if FakeRepo.init_error is not None:
                raise FakeRepo.init_error

        @classmethod
        def get_setup_sql(cls):
            return "CREATE TABLE made_up();"

        @classmethod
        def provision_schema(cls, url, token):
            if FakeRepo.provision_error is not None:
                raise FakeRepo.provision_error
            FakeRepo.provisioned.append((url, token))

    monkeypatch.setattr(sb, "SupabaseRepository", FakeRepo)
    return FakeRepo, sb.SchemaNotReady


class TestMigrateTest:

    def test_supabase_without_credentials_is_400_and_builds_no_client(self, kanban_client, fake_supabase):
        FakeRepo, _ = fake_supabase
        resp = kanban_client.post("/api/kanban/migrate/test", json={"target": "supabase"})
        assert resp.status_code == 400
        assert resp.get_json()["ok"] is False
        assert FakeRepo.made == []

    def test_supabase_success(self, kanban_client, fake_supabase):
        FakeRepo, _ = fake_supabase
        resp = kanban_client.post("/api/kanban/migrate/test", json={
            "target": "supabase", "supabase_url": " https://made-up.example ",
            "supabase_secret_key": "k-123456789"})
        assert resp.status_code == 200
        assert resp.get_json() == {"ok": True, "message": "Connection successful"}
        assert (FakeRepo.made[0].url, FakeRepo.made[0].key) == \
            ("https://made-up.example", "k-123456789")

    def test_supabase_without_tables_returns_the_setup_sql(self, kanban_client, fake_supabase):
        FakeRepo, SchemaNotReady = fake_supabase
        FakeRepo.init_error = SchemaNotReady("no tables")
        body = kanban_client.post("/api/kanban/migrate/test", json={
            "target": "supabase", "supabase_url": "https://made-up.example",
            "supabase_secret_key": "k-123456789"}).get_json()
        assert body["ok"] is False and body["needs_schema"] is True
        assert body["setup_sql"] == "CREATE TABLE made_up();"

    def test_supabase_connection_error_is_500(self, kanban_client, fake_supabase):
        FakeRepo, _ = fake_supabase
        FakeRepo.init_error = RuntimeError("dns failed")
        resp = kanban_client.post("/api/kanban/migrate/test", json={
            "target": "supabase", "supabase_url": "https://made-up.example",
            "supabase_secret_key": "k-123456789"})
        assert resp.status_code == 500
        assert resp.get_json() == {"ok": False, "error": "dns failed"}

    def test_empty_key_for_the_saved_url_uses_the_saved_key(self, kanban_app, fake_supabase):
        app, client, repo = kanban_app
        FakeRepo, _ = fake_supabase
        from web import config as config_mod
        cfg = config_mod.get_kanban_config()
        cfg.update({"supabase_url": "https://saved.example", "supabase_secret_key": "saved-key-9876"})
        config_mod.save_kanban_config(cfg)
        client.post("/api/kanban/migrate/test", json={
            "target": "supabase", "supabase_url": "https://saved.example",
            "supabase_secret_key": "••••9876"})
        assert FakeRepo.made[-1].key == "saved-key-9876"
        # Another URL never inherits the saved key.
        resp = client.post("/api/kanban/migrate/test", json={
            "target": "supabase", "supabase_url": "https://other.example"})
        assert resp.status_code == 400
        assert len(FakeRepo.made) == 1

    def test_sqlite_target_initialises_a_sqlite_repo(self, kanban_client, monkeypatch):
        import web.db.sqlite_backend as sq
        inits = []

        class FakeSqlite:
            def initialize(self):
                inits.append(1)

        monkeypatch.setattr(sq, "SqliteRepository", FakeSqlite)
        resp = kanban_client.post("/api/kanban/migrate/test", json={"target": "sqlite"})
        assert resp.get_json() == {"ok": True, "message": "SQLite OK"}
        assert inits == [1]

    def test_unknown_target_is_400(self, kanban_client):
        resp = kanban_client.post("/api/kanban/migrate/test", json={"target": "mongo"})
        assert resp.status_code == 400
        assert resp.get_json()["ok"] is False


# ---------------------------------------------------------------------------
# POST /api/kanban/setup-schema
# ---------------------------------------------------------------------------

class TestSetupSchema:

    @pytest.mark.parametrize("body", [
        {}, {"supabase_url": "https://made-up.example"}, {"access_token": "tok"},
        {"supabase_url": "  ", "access_token": "tok"},
    ])
    def test_missing_settings_is_400_and_provisions_nothing(self, kanban_client, fake_supabase, body):
        FakeRepo, _ = fake_supabase
        resp = kanban_client.post("/api/kanban/setup-schema", json=body)
        assert resp.status_code == 400
        assert resp.get_json()["ok"] is False
        assert FakeRepo.provisioned == []

    def test_success_provisions_with_trimmed_values(self, kanban_client, fake_supabase):
        FakeRepo, _ = fake_supabase
        resp = kanban_client.post("/api/kanban/setup-schema", json={
            "supabase_url": " https://made-up.example ", "access_token": " tok-1 "})
        assert resp.status_code == 200
        assert resp.get_json()["ok"] is True
        assert FakeRepo.provisioned == [("https://made-up.example", "tok-1")]

    def test_provision_failure_is_500_with_the_reason(self, kanban_client, fake_supabase):
        FakeRepo, _ = fake_supabase
        FakeRepo.provision_error = RuntimeError("token rejected")
        resp = kanban_client.post("/api/kanban/setup-schema", json={
            "supabase_url": "https://made-up.example", "access_token": "tok"})
        assert resp.status_code == 500
        assert resp.get_json() == {"ok": False, "error": "token rejected"}


# ---------------------------------------------------------------------------
# GET /api/kanban/migrate/status
# ---------------------------------------------------------------------------

class TestMigrateStatus:

    def test_reports_backend_tags_and_last_migration(self, kanban_app):
        app, client, repo = kanban_app
        from web import config as config_mod
        cfg = config_mod.get_kanban_config()
        cfg["last_migration_at"] = "2026-01-02T03:04:05Z"
        config_mod.save_kanban_config(cfg)
        t = _task(client, "Tagged chore")
        client.post(f"/api/kanban/tasks/{t['id']}/tags", json={"tag": "garden"})
        client.post(f"/api/kanban/tasks/{t['id']}/tags", json={"tag": "weekend"})
        resp = client.get("/api/kanban/migrate/status")
        assert resp.status_code == 200
        body = resp.get_json()
        assert body["backend"] == "sqlite"
        assert body["tag_count"] == 2
        assert body["last_migration"] == "2026-01-02T03:04:05Z"

    def test_empty_board(self, kanban_client):
        body = kanban_client.get("/api/kanban/migrate/status").get_json()
        assert body["task_count"] == 0 and body["tag_count"] == 0
        assert body["last_migration"] is None

    def test_task_count_counts_the_boards_tasks(self, kanban_app):
        # It asked for status None, which matched no row: the count was always 0.
        app, client, repo = kanban_app
        _task(client, "One")
        _task(client, "Two")
        body = client.get("/api/kanban/migrate/status").get_json()
        assert body["task_count"] == 2

    def test_repo_failure_is_500(self, kanban_app, monkeypatch):
        app, client, repo = kanban_app
        monkeypatch.setattr(repo, "get_board",
                            lambda *a: (_ for _ in ()).throw(RuntimeError("db locked")))
        resp = client.get("/api/kanban/migrate/status")
        assert resp.status_code == 500
        assert "db locked" in resp.get_json()["error"]
