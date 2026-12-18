"""Behaviour tests for live_api routes that had no test calling them.

Every path a handler reads or writes is pointed into ``tmp_path``: the
workforce library (``_WORKFORCE_DIR``), the repo-relative ``data/uploads`` and
``logs`` folders (the handlers derive them from the module's ``__file__``), and
home (``Path.home()`` is already a fake per test, from ``tests/conftest.py``).
"""

from __future__ import annotations

import io
import os
from pathlib import Path

import pytest


@pytest.fixture
def env(tmp_path, monkeypatch):
    from web import create_app
    from web import session_awareness
    from web.routes import live_api

    wf = tmp_path / "workforce"
    wf.mkdir()
    monkeypatch.setattr(live_api, "_WORKFORCE_DIR", str(wf))
    # data/uploads and logs are Path(__file__).resolve().parents[3] / ...
    repo = tmp_path / "repo"
    monkeypatch.setattr(live_api, "__file__", str(repo / "src" / "web" / "routes" / "live_api.py"))
    monkeypatch.setattr(live_api, "get_active_project", lambda: None)
    monkeypatch.setattr(session_awareness, "_states_cache", None)
    monkeypatch.setattr(session_awareness, "_states_cache_time", 0.0)

    app = create_app(testing=True)
    with app.test_client() as c:
        yield {"c": c, "app": app, "wf": wf, "repo": repo, "home": Path.home(), "tmp": tmp_path}


def _md(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# GET /api/live/usage/<session_id>
# ---------------------------------------------------------------------------

def test_usage_reports_the_engine_state_for_a_managed_session(env):
    env["app"].session_manager.get_all_states.return_value = [
        {"session_id": "other", "state": "idle", "model": "m-x", "cost_usd": 9.0, "cwd": "/x"},
        {"session_id": "sess-1", "state": "working", "model": "model-a",
         "cost_usd": 0.42, "cwd": "/proj/alpha"},
    ]
    r = env["c"].get("/api/live/usage/sess-1")
    assert r.status_code == 200
    assert r.get_json() == {"managed": True, "state": "working", "model": "model-a",
                            "cost_usd": 0.42, "cwd": "/proj/alpha"}


def test_usage_for_an_unknown_session_is_unmanaged_with_no_cost(env):
    env["app"].session_manager.get_all_states.return_value = [
        {"session_id": "sess-1", "state": "working", "cost_usd": 0.42}]
    r = env["c"].get("/api/live/usage/nobody")
    assert r.get_json() == {"managed": False, "state": None, "model": "",
                            "cost_usd": None, "cwd": ""}


def test_usage_when_the_engine_fails_is_unmanaged_not_an_error(env):
    env["app"].session_manager.get_all_states.side_effect = RuntimeError("engine down")
    r = env["c"].get("/api/live/usage/sess-1")
    assert r.status_code == 200
    assert r.get_json()["managed"] is False
    assert r.get_json()["cost_usd"] is None


# ---------------------------------------------------------------------------
# GET /api/workforce/discover
# ---------------------------------------------------------------------------

def test_discover_finds_global_agents_skill_packs_and_plugins(env):
    home = env["home"]
    _md(home / ".claude" / "agents" / "code-critic.md",
        "---\nid: code-critic\nname: Code Critic\n---\nReviews code carefully.\n")
    _md(home / ".claude" / "skills" / "zebra-pack" / "drawing" / "SKILL.md",
        "---\nname: Zebra Drawing\nversion: 1\n---\nDraw zebras.\n")
    _md(home / ".claude" / "plugins" / "plug-one" / "agents" / "helper.md",
        "Plain helper with no frontmatter.\n")
    # Already in the library, by id
    _md(env["wf"] / "code-critic.md", "---\nid: code-critic\n---\nlibrary copy\n")

    r = env["c"].get("/api/workforce/discover")
    assert r.status_code == 200
    found = {d["id"]: d for d in r.get_json()["discovered"]}

    assert found["code-critic"]["source"] == "global_agent"
    assert found["code-critic"]["name"] == "Code Critic"
    assert found["code-critic"]["already_imported"] is True

    skill = found["zebra-pack-drawing"]
    assert skill["source"] == "skill_pack" and skill["pack"] == "zebra-pack"
    assert skill["name"] == "Zebra Drawing" and skill["tier"] == "skill"
    assert skill["already_imported"] is False

    plug = found["helper"]
    assert plug["source"] == "plugin" and plug["pack"] == "plug-one"
    assert plug["tier"] == "role"


def test_discover_scans_the_active_projects_agents(env, monkeypatch):
    from web.routes import live_api
    proj = env["tmp"] / "proj-alpha"
    _md(proj / ".claude" / "agents" / "local-bot.md", "Local bot instructions.\n")
    monkeypatch.setattr(live_api, "get_active_project", lambda: str(proj))
    found = {d["id"]: d for d in env["c"].get("/api/workforce/discover").get_json()["discovered"]}
    assert found["local-bot"]["source"] == "project_agent"


def test_discover_with_nothing_installed_is_empty(env):
    r = env["c"].get("/api/workforce/discover")
    assert r.get_json() == {"ok": True, "discovered": []}


def test_discover_lists_a_single_skill_pack_once(env):
    _md(env["home"] / ".claude" / "skills" / "solo-pack" / "SKILL.md",
        "---\nname: Solo\n---\nDo the solo thing.\n")
    found = env["c"].get("/api/workforce/discover").get_json()["discovered"]
    assert [d["path"] for d in found].count(
        str((env["home"] / ".claude" / "skills" / "solo-pack" / "SKILL.md").resolve())) == 1


# ---------------------------------------------------------------------------
# POST /api/workforce/delete-asset
# ---------------------------------------------------------------------------

def test_delete_asset_removes_only_the_named_file(env):
    a = _md(env["wf"] / "alpha-bot.md", "a")
    b = _md(env["wf"] / "beta-bot.md", "b")
    r = env["c"].post("/api/workforce/delete-asset", json={"id": "alpha-bot"})
    assert r.status_code == 200 and r.get_json() == {"ok": True}
    assert not a.exists() and b.exists()


def test_delete_asset_refuses_missing_id_and_unknown_file(env):
    b = _md(env["wf"] / "beta-bot.md", "b")
    assert env["c"].post("/api/workforce/delete-asset", json={}).status_code == 400
    assert env["c"].post("/api/workforce/delete-asset", json={"id": "nope"}).status_code == 404
    assert b.exists()


def test_delete_asset_cannot_escape_the_library(env):
    outside = _md(env["tmp"] / "victim.md", "keep me")
    _md(env["wf"] / "victim.md", "library copy")
    r = env["c"].post("/api/workforce/delete-asset", json={"id": "../victim"})
    # The id is sanitised to "victim": the library copy goes, never the outside file.
    assert r.status_code == 200
    assert outside.read_text() == "keep me"
    assert not (env["wf"] / "victim.md").exists()


# ---------------------------------------------------------------------------
# POST /api/workforce/uninstall-pack
# ---------------------------------------------------------------------------

def test_uninstall_pack_removes_its_assets_and_clone_only(env):
    wf, home = env["wf"], env["home"]
    mine1 = _md(wf / "zebra-drawing.md", "---\nid: zebra-drawing\nsource: zebra\n---\nx\n")
    mine2 = _md(wf / "stray.md", "---\nid: stray\nsource: zebra\n---\nx\n")
    other = _md(wf / "lion-roar.md", "---\nid: lion-roar\nsource: lion\n---\nx\n")
    clone = home / ".claude" / "skills" / "zebra"
    _md(clone / "drawing" / "SKILL.md", "x")
    other_clone = home / ".claude" / "skills" / "lion"
    _md(other_clone / "SKILL.md", "x")

    r = env["c"].post("/api/workforce/uninstall-pack", json={"pack_id": "zebra"})
    assert r.status_code == 200
    assert r.get_json() == {"ok": True, "assets_deleted": 2, "dir_deleted": True}
    assert not mine1.exists() and not mine2.exists() and not clone.exists()
    assert other.exists() and other_clone.is_dir()


def test_uninstall_pack_refuses_a_missing_pack_id(env):
    keep = _md(env["wf"] / "a.md", "---\nsource: x\n---\n")
    assert env["c"].post("/api/workforce/uninstall-pack", json={}).status_code == 400
    assert keep.exists()


def test_uninstall_pack_with_an_unusable_id_deletes_nothing(env):
    # "../.." sanitised to an empty id, which matched every asset and made the
    # clone folder ~/.claude/skills itself: every pack was uninstalled.
    asset = _md(env["wf"] / "lion-roar.md", "---\nid: lion-roar\nsource: lion\n---\nx\n")
    skills = env["home"] / ".claude" / "skills"
    _md(skills / "lion" / "SKILL.md", "x")
    for bad in ("../..", "lion/..", "  "):
        assert env["c"].post("/api/workforce/uninstall-pack", json={"pack_id": bad}).status_code == 400
    assert asset.exists() and (skills / "lion" / "SKILL.md").exists()


def test_uninstall_pack_leaves_a_pack_with_a_longer_name(env):
    # Matching was by substring and file-name prefix, so "zebra" took "zebra-extra".
    other = _md(env["wf"] / "zebra-extra-tool.md",
                "---\nid: zebra-extra-tool\nsource: zebra-extra\n---\nx\n")
    env["c"].post("/api/workforce/uninstall-pack", json={"pack_id": "zebra"})
    assert other.exists()


# ---------------------------------------------------------------------------
# POST /api/workforce/uninstall-builtin
# ---------------------------------------------------------------------------

def test_uninstall_builtin_deletes_only_md_files_in_the_library(env):
    wf = env["wf"]
    _md(wf / "one.md", "1")
    _md(wf / "two.md", "2")
    keep_txt = _md(wf / "notes.txt", "keep")
    keep_sub = _md(wf / "sub" / "deep.md", "keep")
    outside = _md(env["tmp"] / "outside.md", "keep")
    r = env["c"].post("/api/workforce/uninstall-builtin")
    assert r.get_json() == {"ok": True, "deleted": 2}
    assert sorted(os.listdir(wf)) == ["notes.txt", "sub"]
    assert keep_txt.exists() and keep_sub.exists() and outside.exists()


def test_uninstall_builtin_without_a_library_is_a_no_op(env, monkeypatch):
    from web.routes import live_api
    monkeypatch.setattr(live_api, "_WORKFORCE_DIR", str(env["tmp"] / "missing"))
    r = env["c"].post("/api/workforce/uninstall-builtin")
    assert r.get_json() == {"ok": True, "deleted": 0}


# ---------------------------------------------------------------------------
# POST /api/copy-file-to
# ---------------------------------------------------------------------------

def test_copy_file_to_copies_and_dedups(env):
    home = env["home"]
    src = _md(home / "work" / "report.txt", "hello report")
    dest_dir = home / "out"
    dest_dir.mkdir()
    r1 = env["c"].post("/api/copy-file-to", json={"source": str(src), "target_dir": str(dest_dir)})
    assert r1.status_code == 200 and r1.get_json()["filename"] == "report.txt"
    r2 = env["c"].post("/api/copy-file-to", json={"source": str(src), "target_dir": str(dest_dir)})
    assert r2.get_json()["filename"] == "report (1).txt"
    assert (dest_dir / "report.txt").read_text() == "hello report"
    assert (dest_dir / "report (1).txt").read_text() == "hello report"
    assert src.read_text() == "hello report"


def test_copy_file_to_refuses_paths_outside_home(env):
    home = env["home"]
    inside = _md(home / "doc.txt", "x")
    outside_dir = env["tmp"] / "elsewhere"
    outside_dir.mkdir()
    outside_file = _md(outside_dir / "secret.txt", "s")
    (home / "out").mkdir()

    r = env["c"].post("/api/copy-file-to", json={"source": str(outside_file), "target_dir": str(home / "out")})
    assert r.status_code == 403
    r = env["c"].post("/api/copy-file-to", json={"source": str(inside), "target_dir": str(outside_dir)})
    assert r.status_code == 403
    r = env["c"].post("/api/copy-file-to",
                      json={"source": str(home / "out" / ".." / ".." / outside_dir.name / "secret.txt"),
                            "target_dir": str(home / "out")})
    assert r.status_code in (403, 404)
    assert sorted(os.listdir(outside_dir)) == ["secret.txt"]
    assert os.listdir(home / "out") == []


def test_copy_file_to_refuses_missing_input(env):
    home = env["home"]
    (home / "out").mkdir()
    c = env["c"]
    assert c.post("/api/copy-file-to", json={"source": "", "target_dir": str(home)}).status_code == 400
    assert c.post("/api/copy-file-to", json={"source": str(home / "nope.txt"),
                                             "target_dir": str(home / "out")}).status_code == 404
    f = _md(home / "a.txt", "a")
    assert c.post("/api/copy-file-to", json={"source": str(f),
                                             "target_dir": str(home / "no-dir")}).status_code == 404


# ---------------------------------------------------------------------------
# POST /api/attach-image
# ---------------------------------------------------------------------------

def _upload(c, name, data=b"\x89PNG fake"):
    return c.post("/api/attach-image", data={"file": (io.BytesIO(data), name)},
                  content_type="multipart/form-data")


def test_attach_image_saves_into_data_uploads(env):
    r = _upload(env["c"], "holiday photo.png", b"PNGBYTES")
    assert r.status_code == 200
    body = r.get_json()
    uploads = env["repo"] / "data" / "uploads"
    saved = Path(body["path"])
    assert saved.parent == uploads.resolve()
    assert saved.read_bytes() == b"PNGBYTES"
    assert body["filename"].endswith("-holiday_photo.png")


def test_attach_image_refuses_non_images_and_missing_file(env):
    c = env["c"]
    assert _upload(c, "script.sh").status_code == 400
    assert _upload(c, "noext").status_code == 400
    assert c.post("/api/attach-image", data={}, content_type="multipart/form-data").status_code == 400
    uploads = env["repo"] / "data" / "uploads"
    assert not uploads.exists() or os.listdir(uploads) == []


def test_attach_image_name_cannot_escape_the_uploads_folder(env):
    r = _upload(env["c"], "../../../evil.png", b"x")
    assert r.status_code == 200
    saved = Path(r.get_json()["path"])
    assert saved.parent == (env["repo"] / "data" / "uploads").resolve()
    assert not (env["tmp"] / "evil.png").exists()


# ---------------------------------------------------------------------------
# GET /attach
# ---------------------------------------------------------------------------

def test_attach_page_is_uncached_html_that_uploads_to_attach_image(env):
    r = env["c"].get("/attach")
    assert r.status_code == 200
    assert r.mimetype == "text/html"
    # The handler sets no-store; the app-wide after_request for text/html
    # replaces it with no-cache, which still revalidates every visit.
    assert "no-cache" in r.headers["Cache-Control"]
    html = r.get_data(as_text=True)
    assert "/api/attach-image" in html and "/api/client-log" in html
    assert 'type="file"' in html and 'accept="image/*"' in html


# ---------------------------------------------------------------------------
# POST /api/client-log
# ---------------------------------------------------------------------------

def test_client_log_appends_a_truncated_line(env):
    c = env["c"]
    log = env["repo"] / "logs" / "client_diag.log"
    assert c.post("/api/client-log", json={"tag": "attach-page", "msg": "first"}).get_json() == {"ok": True}
    c.post("/api/client-log", json={"tag": "T" * 100, "msg": "M" * 2000})
    lines = log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert lines[0].endswith("[attach-page] first")
    assert "[" + "T" * 40 + "] " + "M" * 500 in lines[1]
    assert "T" * 41 not in lines[1] and "M" * 501 not in lines[1]


def test_client_log_caps_the_file_size(env):
    log = env["repo"] / "logs" / "client_diag.log"
    log.parent.mkdir(parents=True)
    log.write_text("x" * (300 * 1024), encoding="utf-8")
    env["c"].post("/api/client-log", json={"tag": "t", "msg": "after cap"})
    text = log.read_text(encoding="utf-8")
    assert len(text) < 1024 and text.rstrip().endswith("[t] after cap")


def test_client_log_tolerates_no_body(env):
    r = env["c"].post("/api/client-log", data="not json")
    assert r.status_code == 200 and r.get_json() == {"ok": True}


# ---------------------------------------------------------------------------
# GET /api/default-save-dir
# ---------------------------------------------------------------------------

def test_default_save_dir_is_downloads_when_it_exists(env):
    (env["home"] / "Downloads").mkdir(exist_ok=True)
    r = env["c"].get("/api/default-save-dir")
    assert r.get_json() == {"path": str(env["home"] / "Downloads")}


def test_default_save_dir_falls_back_to_home(env):
    d = env["home"] / "Downloads"
    if d.exists():
        d.rmdir()
    r = env["c"].get("/api/default-save-dir")
    assert r.get_json() == {"path": str(env["home"])}
