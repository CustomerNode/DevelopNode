"""/api/repo-project: the VibeNode repo as a project.

The Publish gate's fix sessions ("Fix errors" after a failed test run, "Fix
with AI" after a security scan) work on this repo, so git-sync.js creates them
in this repo's project, not the browser's active project (which may be a
different project entirely).
"""

import web.routes.project_api as project_api
from tests._links import link_folder
from web.config import _VIBENODE_DIR, _encode_cwd


def test_reports_this_repo(kanban_client):
    d = kanban_client.get("/api/repo-project").get_json()
    assert d["ok"] is True
    assert d["root"] == str(_VIBENODE_DIR)
    assert d["project"] == _encode_cwd(str(_VIBENODE_DIR))
    assert isinstance(d["registered"], bool)


def test_registered_reflects_project_dir(kanban_client, tmp_path, monkeypatch):
    monkeypatch.setattr(project_api, "_CLAUDE_PROJECTS", tmp_path)
    assert kanban_client.get("/api/repo-project").get_json()["registered"] is False
    (tmp_path / _encode_cwd(str(_VIBENODE_DIR))).mkdir()
    assert kanban_client.get("/api/repo-project").get_json()["registered"] is True


def _repo(folder, origin):
    (folder / ".git").mkdir(parents=True)
    (folder / ".git" / "config").write_text(
        '[core]\n\tbare = false\n[remote "origin"]\n\turl = %s\n\tfetch = +refs/heads/*\n' % origin)
    return folder


def _setup(tmp_path, monkeypatch, origin="git@example.com:acme/widget.git"):
    """A running copy with no project, and a projects folder to fill."""
    projects = tmp_path / "projects"
    projects.mkdir()
    running = _repo(tmp_path / "running", origin)
    monkeypatch.setattr(project_api, "_CLAUDE_PROJECTS", projects)
    monkeypatch.setattr("web.config._VIBENODE_DIR", running)
    monkeypatch.setattr(project_api, "_decode_project", lambda enc: decoded.get(enc, ""))
    names = {}
    monkeypatch.setattr(project_api, "_load_project_names", lambda: names)
    decoded = {}
    return projects, running, names, decoded


def _project(projects, decoded, folder, sessions=1):
    enc = _encode_cwd(str(folder))
    (projects / enc).mkdir()
    for i in range(sessions):
        (projects / enc / f"s{i}.jsonl").write_text("{}\n")
    decoded[enc] = str(folder)
    return enc


def test_a_running_copy_with_no_project_uses_the_named_copy(kanban_client, tmp_path, monkeypatch):
    """The fix session goes to the project the person already has for this
    repository, and still works on the copy that ran the check."""
    projects, running, names, decoded = _setup(tmp_path, monkeypatch)
    other = _repo(tmp_path / "Documents" / "widget", "git@example.com:acme/widget.git")
    enc = _project(projects, decoded, other, sessions=3)
    names[enc] = "Widget"
    d = kanban_client.get("/api/repo-project").get_json()
    assert d["project"] == enc and d["cwd"] == str(other)
    assert d["root"] == str(running) and d["registered"] is True


def test_a_stray_project_of_the_running_copy_loses_to_the_named_copy(kanban_client, tmp_path, monkeypatch):
    projects, running, names, decoded = _setup(tmp_path, monkeypatch)
    _project(projects, decoded, running, sessions=1)          # left by an earlier fix session
    other = _repo(tmp_path / "Documents" / "widget", "git@example.com:acme/widget.git")
    enc = _project(projects, decoded, other, sessions=1)
    names[enc] = "Widget"
    assert kanban_client.get("/api/repo-project").get_json()["project"] == enc


def test_a_named_project_of_the_running_copy_is_kept(kanban_client, tmp_path, monkeypatch):
    projects, running, names, decoded = _setup(tmp_path, monkeypatch)
    own = _project(projects, decoded, running)
    names[own] = "Widget"
    other = _repo(tmp_path / "Documents" / "widget", "git@example.com:acme/widget.git")
    names[_project(projects, decoded, other, sessions=5)] = "Widget copy"
    d = kanban_client.get("/api/repo-project").get_json()
    assert d["project"] == own and d["cwd"] == str(running)


def test_another_repository_is_never_used(kanban_client, tmp_path, monkeypatch):
    projects, running, names, decoded = _setup(tmp_path, monkeypatch)
    other = _repo(tmp_path / "Documents" / "gadget", "git@example.com:acme/gadget.git")
    names[_project(projects, decoded, other, sessions=5)] = "Gadget"
    d = kanban_client.get("/api/repo-project").get_json()
    assert d["project"] == _encode_cwd(str(running)) and d["cwd"] == str(running)


def test_the_same_folder_under_another_name_uses_its_named_project(kanban_client, tmp_path, monkeypatch):
    """A link gives the repository a second name; its project under the real name is used."""
    projects, running, names, decoded = _setup(tmp_path, monkeypatch, origin="")
    link = tmp_path / "linked"
    link_folder(link, running)
    enc = _project(projects, decoded, link, sessions=2)
    names[enc] = "Widget"
    d = kanban_client.get("/api/repo-project").get_json()
    assert d["project"] == enc and d["registered"] is True
