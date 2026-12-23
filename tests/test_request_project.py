"""A request is answered for the project its own page names.

The server keeps one current project for every open page.  A page on one
device followed whatever another device picked last, so a save asked for on
one screen could land in the project another screen had just opened.  Each
page now names its project on every request (the ``X-VN-Project`` header, set
by the wrapper at the top of ``static/js/utils.js``) and the server answers
for it (``request_project`` in ``src/web/config.py``).  The instructions
editor also says which file it opened and the version it read, and a save
that would land elsewhere, or over a newer file, is refused.
"""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import quote

import pytest

from tests._browser import shared_browser_scope
from web import config

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def two_projects(tmp_path, monkeypatch):
    """Two projects, ``alpha`` and ``beta``, each with its own instructions."""
    projects = tmp_path / "projects"
    folders = {}
    for name in ("alpha", "beta"):
        (projects / f"enc-{name}").mkdir(parents=True)
        folders[f"enc-{name}"] = tmp_path / "code" / name
        folders[f"enc-{name}"].mkdir(parents=True)
        (folders[f"enc-{name}"] / "CLAUDE.md").write_text(f"rules of {name}\n", encoding="utf-8")
    monkeypatch.setattr(config, "_CLAUDE_PROJECTS", projects)
    from web.routes import live_api
    monkeypatch.setattr(live_api, "_decode_project", lambda enc: str(folders[enc]))
    return folders


@pytest.fixture
def client(two_projects):
    from web import create_app
    return create_app(testing=True).test_client()


def _named(project):
    return {config.PROJECT_HEADER: quote(project)}


def test_a_request_is_answered_for_the_project_it_names(client, two_projects, monkeypatch):
    # The other device opened beta: that is now the one shared project.
    monkeypatch.setattr(config, "_active_project", "enc-beta")
    got = client.get("/api/claude-md", headers=_named("enc-alpha")).get_json()
    assert got["content"] == "rules of alpha\n" and got["path"] == str(two_projects["enc-alpha"] / "CLAUDE.md")
    r = client.put("/api/claude-md", headers=_named("enc-alpha"), json={"content": "alpha, edited\n"})
    assert r.get_json()["ok"] is True
    assert (two_projects["enc-alpha"] / "CLAUDE.md").read_text(encoding="utf-8") == "alpha, edited\n"
    assert (two_projects["enc-beta"] / "CLAUDE.md").read_text(encoding="utf-8") == "rules of beta\n"
    assert config.get_shared_project() == "enc-beta", "naming a project never moves the shared one"


def test_a_request_that_names_none_keeps_the_shared_project(client, two_projects, monkeypatch):
    monkeypatch.setattr(config, "_active_project", "enc-beta")
    assert client.get("/api/claude-md").get_json()["content"] == "rules of beta\n"
    for junk in ("enc-gone", "../enc-alpha", "enc-alpha/..", "a" * 300, ""):
        got = client.get("/api/claude-md", headers={config.PROJECT_HEADER: junk}).get_json()
        assert got["content"] == "rules of beta\n", junk


def test_outside_a_request_the_shared_project_is_used(two_projects, monkeypatch):
    monkeypatch.setattr(config, "_active_project", "enc-beta")
    assert config.request_project() == "" and config.get_active_project() == "enc-beta"
    assert config._sessions_dir() == config._CLAUDE_PROJECTS / "enc-beta"


def test_the_session_folder_follows_the_named_project(client, two_projects, monkeypatch):
    monkeypatch.setattr(config, "_active_project", "enc-beta")
    from flask import Flask
    with Flask(__name__).test_request_context("/api/x", headers=_named("enc-alpha")):
        assert config.get_active_project() == "enc-alpha"
        assert config._sessions_dir() == config._CLAUDE_PROJECTS / "enc-alpha"
        assert config.get_shared_project() == "enc-beta"


def test_a_save_into_another_projects_file_is_refused(client, two_projects, monkeypatch):
    """An editor opened for alpha, on a page that names no project (an older
    page), after the shared project moved to beta: nothing is written."""
    monkeypatch.setattr(config, "_active_project", "enc-alpha")
    opened = client.get("/api/claude-md").get_json()
    monkeypatch.setattr(config, "_active_project", "enc-beta")
    r = client.put("/api/claude-md", json={"content": "alpha text\n", "path": opened["path"],
                                           "version": opened["version"]})
    assert r.status_code == 409 and r.get_json()["reason"] == "project_changed"
    assert (two_projects["enc-beta"] / "CLAUDE.md").read_text(encoding="utf-8") == "rules of beta\n"
    assert (two_projects["enc-alpha"] / "CLAUDE.md").read_text(encoding="utf-8") == "rules of alpha\n"


def test_a_save_over_a_newer_file_is_refused(client, two_projects, monkeypatch):
    monkeypatch.setattr(config, "_active_project", "enc-alpha")
    md = two_projects["enc-alpha"] / "CLAUDE.md"
    opened = client.get("/api/claude-md").get_json()
    md.write_text("rules of alpha\nadded by a session meanwhile\n", encoding="utf-8")
    body = {"content": "my edit\n", "path": opened["path"], "version": opened["version"]}
    r = client.put("/api/claude-md", json=body)
    assert r.status_code == 409 and r.get_json()["reason"] == "file_changed"
    assert "added by a session meanwhile" in md.read_text(encoding="utf-8")
    # Opened again, the same save goes through, and returns the new version.
    opened = client.get("/api/claude-md").get_json()
    saved = client.put("/api/claude-md", json={**body, "version": opened["version"]}).get_json()
    assert saved["ok"] is True and md.read_text(encoding="utf-8") == "my edit\n"
    assert saved["version"] == client.get("/api/claude-md").get_json()["version"]


def test_an_editor_that_sends_no_version_saves_as_before(client, two_projects, monkeypatch):
    monkeypatch.setattr(config, "_active_project", "enc-alpha")
    assert client.put("/api/claude-md", json={"content": "old page\n"}).get_json()["ok"] is True
    # A file that does not exist yet has the empty version.
    (two_projects["enc-alpha"] / "CLAUDE.md").unlink()
    opened = client.get("/api/claude-md").get_json()
    assert opened["exists"] is False and opened["version"] == ""
    r = client.put("/api/claude-md", json={"content": "new\n", "path": opened["path"], "version": ""})
    assert r.get_json()["ok"] is True


def test_the_editor_sends_what_it_opened_and_shows_a_refusal():
    src = (ROOT / "src" / "web" / "static" / "js" / "app.js").read_text(encoding="utf-8")
    block = src[src.index("fetch('/api/claude-md').then"):src.index("// --- Skeleton & Sessions ---")]
    assert "_memOpened = { path: projRes.path, version: projRes.version }" in block
    assert "refused.error" in block and block.index("refused") < block.index("showToast('CLAUDE.md files saved')")


# ── the page's side: every /api request carries its project ─────────────────

PAGE = """<!doctype html><html><body><script>
  window.__sent = [];
  window.fetch = function (input, init) {
    var h = new Headers((init && init.headers) || {});
    window.__sent.push([typeof input === 'string' ? input : input.url, h.get('X-VN-Project'), h.get('Content-Type')]);
    return Promise.resolve({ ok: true });
  };
</script><script>%s</script></body></html>"""


@pytest.fixture(scope="module")
def browser():
    # Imported at the top of the file: that is how the suite knows this file
    # uses the worker's browser and keeps it open between its tests.
    with shared_browser_scope() as b:
        yield b


@pytest.fixture
def page(browser):
    utils = (ROOT / "src" / "web" / "static" / "js" / "utils.js").read_text(encoding="utf-8")
    pg = browser.new_page()
    pg.route("http://vn.test/**", lambda route: route.fulfill(
        status=200, content_type="text/html", body=PAGE % utils.replace("</script>", "<\\/script>")))
    pg.goto("http://vn.test/")
    try:
        yield pg
    finally:
        pg.close()


def _sent(page, script):
    page.evaluate("() => { window.__sent = []; }")
    page.evaluate(script)
    return page.evaluate("() => window.__sent")


def test_every_api_request_names_this_pages_project(page):
    page.evaluate("() => localStorage.setItem('activeProject', 'enc-alpha')")
    sent = _sent(page, """() => { fetch('/api/claude-md');
        fetch('/api/claude-md', {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: '{}'});
        fetch(new Request('/api/sessions')); }""")
    assert [s[1] for s in sent] == ["enc-alpha"] * 3
    assert sent[1][2] == "application/json", "the request's own headers are kept"
    # Read at the moment of each request: a switch is followed at once.
    page.evaluate("() => localStorage.setItem('activeProject', 'C--Users-né-proj')")
    assert _sent(page, "() => { fetch('/api/x'); }")[0][1] == quote("C--Users-né-proj")


def test_only_this_apps_own_api_requests_are_labelled(page):
    page.evaluate("() => localStorage.setItem('activeProject', 'enc-alpha')")
    sent = _sent(page, """() => { fetch('/static/js/app.js'); fetch('https://elsewhere.example/api/x');
        fetch('/api/y', {headers: {'X-VN-Project': 'enc-beta'}}); }""")
    assert [s[1] for s in sent] == [None, None, "enc-beta"]
    page.evaluate("() => localStorage.removeItem('activeProject')")
    assert _sent(page, "() => { fetch('/api/x'); }")[0][1] is None
