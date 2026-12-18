"""Behaviour tests for compose routes no other test calls.

Routes: /api/compose/projects/<id>/launch-all, /direct-all and
/sections/add-and-link.

The app is built with ``create_app(testing=True)``, so its session manager is
a MagicMock: no session is ever started, and each test asserts what the
manager was asked to start or send.  Compose projects live in the sandbox
folder tests/conftest.py points ``COMPOSE_PROJECTS_DIR`` at, and anything new
there is removed after each test (snapshot cleanup, as in
tests/test_compose_api.py).
"""

import shutil

import pytest

from web import create_app
import web.compose.models as compose_models


@pytest.fixture
def app():
    application = create_app(testing=True)
    application.session_manager.reset_mock()
    return application


@pytest.fixture
def client(app):
    with app.test_client() as c:
        yield c


@pytest.fixture(autouse=True)
def cleanup_projects():
    """Remove every compose project folder a test created (snapshot, not prefix)."""
    base = compose_models.COMPOSE_PROJECTS_DIR
    before = {d.name for d in base.iterdir() if d.is_dir()} if base.is_dir() else set()
    yield
    if base.is_dir():
        for d in base.iterdir():
            if d.is_dir() and d.name not in before:
                shutil.rmtree(d, ignore_errors=True)


def _project(client, name="made-up-composition", root=None):
    resp = client.post("/api/compose/projects", json={"name": name})
    assert resp.status_code == 201
    pid = resp.get_json()["project"]["id"]
    # Creating a project starts its root orchestrator on the (mock) engine.
    # Set the root explicitly (None = no root running) and forget that call,
    # so each test sees only what the route under test asked for.
    resp = client.put(f"/api/compose/projects/{pid}", json={"root_session_id": root})
    assert resp.status_code == 200
    assert compose_models.get_project(pid).root_session_id == root
    client.application.session_manager.reset_mock()
    return pid


def _section(client, pid, name, summary=None, artifact_type=None):
    body = {"name": name}
    if artifact_type:
        body["artifact_type"] = artifact_type
    resp = client.post(f"/api/compose/projects/{pid}/sections", json=body)
    assert resp.status_code == 201
    sec = resp.get_json()["section"]
    if summary:
        r = client.put(f"/api/compose/projects/{pid}/sections/{sec['id']}",
                       json={"summary": summary})
        assert r.status_code == 200
    return sec


def _sections(client, pid):
    return {s["id"]: s for s in
            client.get(f"/api/compose/projects/{pid}").get_json()["sections"]}


# ---------------------------------------------------------------------------
# POST /projects/<id>/launch-all
# ---------------------------------------------------------------------------

class TestLaunchAll:

    def test_unknown_project_is_404_and_starts_nothing(self, app, client):
        resp = client.post("/api/compose/projects/no-such-project/launch-all", json={})
        assert resp.status_code == 404
        app.session_manager.start_session.assert_not_called()
        app.session_manager.send_message.assert_not_called()

    def test_starts_one_session_per_unlinked_section(self, app, client):
        pid = _project(client)
        intro = _section(client, pid, "Intro", summary="Set the scene for gardeners")
        body_sec = _section(client, pid, "Body")
        linked = _section(client, pid, "Appendix")
        client.put(f"/api/compose/projects/{pid}/sections/{linked['id']}",
                   json={"session_id": "sess-already"})
        assert _sections(client, pid)[linked["id"]]["session_id"] == "sess-already"

        sm = app.session_manager
        resp = client.post(f"/api/compose/projects/{pid}/launch-all", json={})
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        assert data["succeeded"] == 2 and data["failed"] == 0
        assert data["root_message"] is False   # no root orchestrator yet

        calls = [c.kwargs for c in sm.start_session.call_args_list]
        assert len(calls) == 2
        by_name = {c["name"]: c for c in calls}
        assert set(by_name) == {"Intro (made-up-composition)", "Body (made-up-composition)"}
        assert by_name["Intro (made-up-composition)"]["prompt"] == \
            "Begin working on this section. Your brief: Set the scene for gardeners"
        assert by_name["Body (made-up-composition)"]["prompt"] == \
            "Begin drafting content for the 'Body' section based on your system prompt."
        pdir = str(compose_models.project_dir(pid))
        for c in calls:
            assert c["cwd"] == pdir
            assert c["system_prompt"]        # the section's compose prompt

        # Each launched session is linked to its section and reported.
        secs = _sections(client, pid)
        launched = {l["section_id"]: l["session_id"] for l in data["launched"]}
        assert set(launched) == {intro["id"], body_sec["id"]}
        for sid, sess in launched.items():
            assert secs[sid]["session_id"] == sess
            assert sess in {c["session_id"] for c in calls}
        assert secs[linked["id"]]["session_id"] == "sess-already"

    def test_root_gets_a_coordination_message_listing_every_section(self, app, client):
        pid = _project(client, root="sess-root")
        _section(client, pid, "Plan", summary="Outline", artifact_type="text")
        _section(client, pid, "Budget")
        data = client.post(f"/api/compose/projects/{pid}/launch-all", json={}).get_json()
        assert data["root_message"] is True
        sm = app.session_manager
        sm.send_message.assert_called_once()
        root, msg = sm.send_message.call_args.args
        assert root == "sess-root"
        assert "2 sections" in msg
        assert "- Plan (text): Outline" in msg
        assert "- Budget" in msg

    def test_orchestrate_only_starts_nothing_but_messages_the_root(self, app, client):
        pid = _project(client, root="sess-root")
        _section(client, pid, "Plan")
        data = client.post(f"/api/compose/projects/{pid}/launch-all",
                           json={"orchestrate_only": True}).get_json()
        assert data["succeeded"] == 0 and data["launched"] == []
        app.session_manager.start_session.assert_not_called()
        assert data["root_message"] is True

    def test_engine_refusal_counts_as_failed_and_links_nothing(self, app, client):
        pid = _project(client)
        sec = _section(client, pid, "Intro")
        app.session_manager.start_session.return_value = {"error": "engine busy"}
        data = client.post(f"/api/compose/projects/{pid}/launch-all", json={}).get_json()
        assert data["succeeded"] == 0 and data["failed"] == 1
        assert _sections(client, pid)[sec["id"]].get("session_id") in (None, "")

    def test_root_message_failure_is_reported_not_raised(self, app, client):
        pid = _project(client, root="sess-root")
        app.session_manager.send_message.side_effect = RuntimeError("root gone")
        resp = client.post(f"/api/compose/projects/{pid}/launch-all", json={})
        assert resp.status_code == 200
        assert resp.get_json()["root_message"] is False


# ---------------------------------------------------------------------------
# POST /projects/<id>/direct-all
# ---------------------------------------------------------------------------

class TestDirectAll:

    def _directives(self, pid):
        from web.compose.context_manager import get_directives
        return get_directives(pid)

    def test_unknown_project_is_404(self, app, client):
        resp = client.post("/api/compose/projects/no-such-project/direct-all",
                           json={"message": "be formal"})
        assert resp.status_code == 404
        app.session_manager.send_message.assert_not_called()

    def test_empty_message_is_400_and_stores_nothing(self, app, client):
        pid = _project(client, root="sess-root")
        resp = client.post(f"/api/compose/projects/{pid}/direct-all", json={"message": "  "})
        assert resp.status_code == 400
        assert self._directives(pid) == []
        app.session_manager.send_message.assert_not_called()

    def test_no_root_orchestrator_is_400(self, app, client):
        pid = _project(client)
        resp = client.post(f"/api/compose/projects/{pid}/direct-all",
                           json={"message": "be formal"})
        assert resp.status_code == 400
        assert "Root orchestrator" in resp.get_json()["error"]
        assert self._directives(pid) == []
        app.session_manager.send_message.assert_not_called()

    def test_stores_a_global_directive_and_tells_the_root(self, app, client):
        pid = _project(client, root="sess-root")
        resp = client.post(f"/api/compose/projects/{pid}/direct-all",
                           json={"message": "  Use a formal tone  "})
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        stored = self._directives(pid)
        assert len(stored) == 1
        d = stored[0]
        assert d["id"] == data["directive_id"]
        assert (d["scope"], d["content"], d["source"]) == ("global", "Use a formal tone", "user")
        root, msg = app.session_manager.send_message.call_args.args
        assert root == "sess-root"
        assert "'Use a formal tone'" in msg

    def test_delivery_failure_is_500(self, app, client):
        pid = _project(client, root="sess-root")
        app.session_manager.send_message.side_effect = RuntimeError("root gone")
        resp = client.post(f"/api/compose/projects/{pid}/direct-all",
                           json={"message": "be formal"})
        assert resp.status_code == 500
        assert resp.get_json()["ok"] is False


# ---------------------------------------------------------------------------
# POST /projects/<id>/sections/add-and-link
# ---------------------------------------------------------------------------

class TestAddAndLink:

    def _url(self, pid):
        return f"/api/compose/projects/{pid}/sections/add-and-link"

    def test_unknown_project_is_404(self, client):
        resp = client.post(self._url("no-such-project"),
                           json={"name": "X", "session_id": "s1"})
        assert resp.status_code == 404

    @pytest.mark.parametrize("body", [
        {"session_id": "s1"}, {"name": "  ", "session_id": "s1"},
        {"name": "Intro"}, {"name": "Intro", "session_id": "  "},
    ])
    def test_missing_name_or_session_is_400_and_creates_nothing(self, client, body):
        pid = _project(client)
        resp = client.post(self._url(pid), json=body)
        assert resp.status_code == 400
        assert _sections(client, pid) == {}

    def test_creates_a_linked_section_at_the_end(self, client):
        pid = _project(client)
        first = _section(client, pid, "First")
        resp = client.post(self._url(pid), json={
            "name": " Second ", "session_id": " sess-two ", "artifact_type": "text"})
        assert resp.status_code == 201
        sec = resp.get_json()["section"]
        assert sec["name"] == "Second" and sec["session_id"] == "sess-two"
        assert sec["artifact_type"] == "text"
        assert sec["order"] == first["order"] + 1
        saved = _sections(client, pid)[sec["id"]]
        assert saved["session_id"] == "sess-two"
        assert (compose_models.project_dir(pid) / "sections" / "second").is_dir()

    def test_order_and_parent_are_honoured(self, client):
        pid = _project(client)
        parent = _section(client, pid, "Parent")
        sec = client.post(self._url(pid), json={
            "name": "Child", "session_id": "sess-c", "parent_id": parent["id"]}).get_json()["section"]
        assert sec["parent_id"] == parent["id"]
        assert sec["order"] == 0          # first among the parent's children
        sec2 = client.post(self._url(pid), json={
            "name": "Pinned", "session_id": "sess-p", "order": 7}).get_json()["section"]
        assert sec2["order"] == 7

    def test_a_session_already_linked_is_409(self, client):
        pid = _project(client)
        first = client.post(self._url(pid), json={"name": "One", "session_id": "sess-x"}).get_json()
        resp = client.post(self._url(pid), json={"name": "Two", "session_id": "sess-x"})
        assert resp.status_code == 409
        body = resp.get_json()
        assert body["linked_section_id"] == first["section"]["id"]
        assert body["linked_section"] == "One"
        assert len(_sections(client, pid)) == 1
        assert not (compose_models.project_dir(pid) / "sections" / "two").exists()

    def test_context_write_failure_leaves_no_folder(self, client, monkeypatch):
        pid = _project(client)
        import web.compose.context_manager as cm

        def boom(*a, **k):
            raise OSError("disk full")

        monkeypatch.setattr(cm, "add_section_to_context", boom)
        resp = client.post(self._url(pid), json={"name": "Doomed", "session_id": "sess-d"})
        assert resp.status_code == 500
        assert not (compose_models.project_dir(pid) / "sections" / "doomed").exists()
        # Nothing was saved either (read straight from the context file).
        assert compose_models.get_sections(pid) == []
