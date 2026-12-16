"""No test may create a project folder in the user's real ~/.claude/projects.

Every folder there is a project in the sidebar. ``app.routes.project_api``
holds its own copy of ``_CLAUDE_PROJECTS``; if the sandbox does not patch it,
``test_add_project_mode_*`` leaves empty pytest projects in the real sidebar.
"""

import importlib
import os
from pathlib import Path

import pytest

from tests import conftest


def test_every_module_holding_the_projects_dir_is_sandboxed():
    fake = Path.home() / ".claude" / "projects"
    assert "web.routes.project_api" in conftest._CLAUDE_PROJECTS_HOLDERS
    for name in conftest._CLAUDE_PROJECTS_HOLDERS:
        mod = importlib.import_module(name)
        if hasattr(mod, "_CLAUDE_PROJECTS"):
            assert Path(mod._CLAUDE_PROJECTS) == fake, name
            assert Path(mod._CLAUDE_PROJECTS).resolve() != conftest._REAL_CLAUDE_PROJECTS, name


def test_creating_a_folder_in_the_real_projects_dir_fails_loudly():
    probe = conftest._REAL_CLAUDE_PROJECTS / "C--vibenode-sandbox-probe-should-not-exist"
    with pytest.raises(RuntimeError, match="REAL Claude projects directory"):
        probe.mkdir(parents=True, exist_ok=True)
    assert not probe.exists()


def test_add_project_lands_in_the_sandbox(tmp_path):
    from web import create_app

    app = create_app(testing=True)
    folder = tmp_path / "some_project"
    folder.mkdir()
    resp = app.test_client().post(
        "/api/add-project", json={"mode": "path", "path": str(folder)})
    assert resp.status_code == 200
    created = [d for d in (Path.home() / ".claude" / "projects").iterdir()
               if "some-project" in d.name]
    assert created, "add-project should have registered the folder in the sandbox"


def test_created_project_keeps_the_typed_name():
    # A created project is named what the user typed, not "<home folder>/<name>".
    from web import create_app
    from web.config import _load_project_names

    app = create_app(testing=True)
    resp = app.test_client().post(
        "/api/add-project", json={"mode": "create", "name": "Typed Name Probe"})
    assert resp.status_code == 200
    encoded = resp.get_json()["encoded"]
    assert _load_project_names().get(encoded) == "Typed Name Probe"


def test_created_sub_project_keeps_the_typed_name(tmp_path, monkeypatch):
    # A sub-project is named what the user typed, not "subprojects/<name>".
    from web import create_app
    from web.config import _load_project_names
    from web.routes import project_api

    parent = tmp_path / "parent_probe"
    parent.mkdir()
    monkeypatch.setattr(project_api, "_listed_projects", lambda: [
        {"encoded": "parent-probe", "display": str(parent), "parent": ""}])
    client = create_app(testing=True).test_client()
    resp = client.post("/api/sub-project", json={"parent": "parent-probe", "name": "Child Probe"})
    assert resp.status_code == 200, resp.get_json()
    assert _load_project_names().get(resp.get_json()["encoded"]) == "Child Probe"


def test_a_project_with_a_very_long_path_is_added(tmp_path):
    # The encoded folder name holds the whole project path, so its path under
    # ~/.claude/projects passes the length Windows accepts by default.
    from web import create_app
    from web.routes import project_api

    folder = tmp_path / ("d" * max(1, 200 - len(str(tmp_path)) - 1))
    folder.mkdir()
    resp = create_app(testing=True).test_client().post(
        "/api/add-project", json={"mode": "path", "path": str(folder)})
    assert resp.status_code == 200, resp.get_json()
    added = project_api._CLAUDE_PROJECTS / resp.get_json()["encoded"]
    assert project_api._person_added(added, {})


@pytest.mark.skipif(os.name != "nt", reason="the extended path form is Windows only")
def test_the_guard_sees_the_real_projects_dir_in_its_extended_form():
    from shared.paths import long_path

    probe = conftest._REAL_CLAUDE_PROJECTS / ("C--vibenode-sandbox-probe-" + "x" * 225)
    assert str(long_path(probe)) != str(probe)
    with pytest.raises(RuntimeError, match="REAL Claude projects directory"):
        long_path(probe).mkdir(parents=True, exist_ok=True)
    assert not long_path(probe).exists()
