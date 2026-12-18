"""Behaviour tests for routes no other test called.

  GET  /api/export-project/<id>      (analysis_api)
  POST /api/disk/cap                 (disk_api)
  POST /api/disk/empty-trash         (disk_api)
  POST /api/rebrand/apply            (project_api, owner only)
  POST /api/project-chat             (project_api)
  GET  /api/resolve-session/<id>     (sessions_api)
  POST /api/remap-name               (sessions_api)

Every test works in its own tmp_path: a made-up projects folder, a made-up
home and install folder.  Nothing in the repo's data/ or the real ~/.claude
is read or written; no session starts and no shortcut on this machine moves.
"""

import io
import json
import zipfile
from pathlib import Path

import pytest

GIB = 1 << 30


# ---------------------------------------------------------------------------
# Shared fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def projects(tmp_path, monkeypatch):
    """A made-up ~/.claude/projects that every module resolves through."""
    from web import config
    from web.routes import disk_api, project_api
    root = tmp_path / "projects"
    root.mkdir()
    monkeypatch.setattr(config, "_CLAUDE_PROJECTS", root)
    monkeypatch.setattr(config, "_PROJECT_NAMES_FILE", root / "_project_names.json")
    monkeypatch.setattr(disk_api, "_CLAUDE_PROJECTS", root)
    monkeypatch.setattr(project_api, "_CLAUDE_PROJECTS", root)
    return root


@pytest.fixture
def app(projects):
    from web import create_app
    application = create_app(testing=True)
    application.session_manager.has_session.return_value = False
    return application


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def emitted(monkeypatch):
    import web
    sent = []
    monkeypatch.setattr(web.socketio, "emit", lambda ev, data=None, *a, **k: sent.append((ev, data)))
    return sent


def _project(root, name):
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    return d


def _line(kind, text, sid="s"):
    return json.dumps({"type": kind, "message": {"role": kind, "content": text},
                       "timestamp": "2026-01-02T03:04:05Z", "sessionId": sid})


# ---------------------------------------------------------------------------
# GET /api/export-project/<session_id>
# ---------------------------------------------------------------------------

PY_CODE = "def greet(name):\n    return 'hello ' + name\n"
JS_CODE = "function add(a, b) {\n  return a + b;\n}\n"
UNKNOWN_CODE = "frobnicate --all --twice\n"


def _export(client, projects, lines, sid="exp-1"):
    d = _project(projects, "-home-x-zipper")
    (d / f"{sid}.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return client.get(f"/api/export-project/{sid}?project=-home-x-zipper")


def test_export_unknown_session_is_404(client, projects):
    _project(projects, "-home-x-zipper")
    r = client.get("/api/export-project/nope?project=-home-x-zipper")
    assert r.status_code == 404 and r.get_json() == {"error": "Not found"}


def test_export_session_without_code_says_so(client, projects):
    r = _export(client, projects, [_line("user", "just chatting"), _line("assistant", "no code here")])
    assert r.status_code == 200
    assert r.get_json() == {"error": "No code blocks found"}


def test_export_zips_each_block_once_with_a_readme(client, projects):
    lines = [
        _line("user", "write it"),
        _line("assistant", f"Save as `greeter.py`:\n```python\n{PY_CODE}```"),
        # the same code again: a duplicate, left out of the zip
        _line("assistant", f"Again:\n```python\n{PY_CODE}```"),
        _line("assistant", f"```js\n{JS_CODE}```"),
        _line("assistant", f"```\n{UNKNOWN_CODE}```"),
    ]
    r = _export(client, projects, lines)
    assert r.status_code == 200
    assert r.mimetype == "application/zip"
    assert "session_export.zip" in r.headers["Content-Disposition"]
    zf = zipfile.ZipFile(io.BytesIO(r.data))
    names = zf.namelist()
    assert sorted(names) == ["README.md", "block_3.txt", "greeter.py", "script.js"]
    assert zf.read("greeter.py").decode() == PY_CODE
    assert zf.read("script.js").decode() == JS_CODE
    assert zf.read("block_3.txt").decode() == UNKNOWN_CODE
    readme = zf.read("README.md").decode()
    assert readme.startswith("# Claude Session Export")
    # message numbers are 1-based positions among the session's messages
    assert "- greeter.py — python (message 2)" in readme
    assert "- script.js — js (message 4)" in readme
    assert "- block_3.txt — code (message 5)" in readme


def test_export_blocks_sharing_a_name_get_numbered(client, projects):
    other = "import os\nprint(os.getcwd())\n"
    lines = [_line("assistant", f"```python\n{PY_CODE}```"),
             _line("assistant", f"```python\n{other}```")]
    zf = zipfile.ZipFile(io.BytesIO(_export(client, projects, lines).data))
    assert sorted(zf.namelist()) == ["README.md", "script.py", "script_2.py"]
    assert zf.read("script_2.py").decode() == other


def test_export_a_markdown_block_does_not_collide_with_the_readme(client, projects):
    lines = [_line("assistant", "```markdown\n# Widget notes\nSome text.\n```")]
    zf = zipfile.ZipFile(io.BytesIO(_export(client, projects, lines).data))
    names = zf.namelist()
    assert len(names) == len(set(names)), names


# ---------------------------------------------------------------------------
# POST /api/disk/cap
# ---------------------------------------------------------------------------

@pytest.fixture
def cap_env(monkeypatch, projects):
    """The kanban config lives in a dict; the drive reads 100 GiB."""
    import shared.config as sc
    from web import disk_cleanup as dc
    store = {"cfg": {"theme": "dark"}, "saves": 0, "fail": False}

    def save(cfg):
        if store["fail"]:
            raise OSError(28, "No space left on device")
        store["saves"] += 1
        store["cfg"] = dict(cfg)

    monkeypatch.setattr(sc, "get_kanban_config", lambda: dict(store["cfg"]))
    monkeypatch.setattr(sc, "save_kanban_config", save)
    monkeypatch.setattr(dc, "disk_reading", lambda root: {"total": 100 * GIB, "free": 50 * GIB})
    return store


def test_cap_sets_the_allotment_and_keeps_other_settings(client, cap_env):
    from web import disk_cleanup as dc
    r = client.post("/api/disk/cap", json={"bytes": 10 * GIB})
    assert r.status_code == 200 and r.get_json() == {"ok": True, "cap": 10 * GIB}
    assert cap_env["cfg"] == {"theme": "dark", dc.CAP_KEY: 10 * GIB}


def test_cap_below_the_minimum_is_raised_to_it(client, cap_env):
    from web import disk_cleanup as dc
    r = client.post("/api/disk/cap", json={"bytes": 1000})
    assert r.get_json() == {"ok": True, "cap": dc.CAP_MIN}
    assert cap_env["cfg"][dc.CAP_KEY] == dc.CAP_MIN


@pytest.mark.parametrize("want", [0, -5, 100 * GIB, 200 * GIB, None])
def test_cap_of_zero_or_the_whole_drive_removes_the_cap(client, cap_env, want):
    from web import disk_cleanup as dc
    cap_env["cfg"][dc.CAP_KEY] = 20 * GIB
    r = client.post("/api/disk/cap", json={"bytes": want})
    assert r.status_code == 200 and r.get_json() == {"ok": True, "cap": 0}
    assert dc.CAP_KEY not in cap_env["cfg"] and cap_env["cfg"]["theme"] == "dark"


def test_cap_that_is_not_a_number_is_refused_and_nothing_saved(client, cap_env):
    r = client.post("/api/disk/cap", json={"bytes": "lots"})
    assert r.status_code == 400 and r.get_json() == {"error": "bytes must be a number"}
    assert cap_env["saves"] == 0


def test_cap_reports_a_full_disk_when_the_save_fails(client, cap_env):
    cap_env["fail"] = True
    r = client.post("/api/disk/cap", json={"bytes": 10 * GIB})
    assert r.status_code == 507 and "disk may be full" in r.get_json()["error"]


def test_cap_is_read_back_by_the_disk_reading(client, cap_env):
    client.post("/api/disk/cap", json={"bytes": 12 * GIB})
    r = client.get("/api/disk?light=1").get_json()
    assert r["cap"] == 12 * GIB


# ---------------------------------------------------------------------------
# POST /api/disk/empty-trash
# ---------------------------------------------------------------------------

def test_empty_trash_removes_only_what_is_in_the_trash(client, projects, tmp_path):
    import time
    from web import disk_cleanup as dc
    alpha = _project(projects, "-home-x-alpha")
    beta = _project(projects, "-home-x-beta")
    gamma = _project(projects, "-home-x-gamma")          # no Trash at all
    (alpha / "live-1.jsonl").write_text("x" * 50)
    (gamma / "live-2.jsonl").write_text("y" * 40)
    ta, tb = alpha / "_trash", beta / "_trash"
    ta.mkdir()
    tb.mkdir()
    (ta / "gone-1.jsonl").write_text("a" * 100)
    (ta / "gone-1").mkdir()                              # the session's own folder
    (ta / "gone-1" / "tool.txt").write_text("b" * 30)
    (tb / "gone-2.jsonl").write_text("c" * 70)
    (ta / "notes.txt").write_text("not a session")       # not a session: left alone
    now = time.time()
    (ta / "_trash_index.json").write_text(json.dumps(
        {"gone-1": {"deleted_at": now - 10}}))           # deleted seconds ago
    (tb / "_trash_index.json").write_text(json.dumps(
        {"gone-2": {"deleted_at": now - 90 * 86400}}))
    outside = tmp_path / "elsewhere" / "_trash"
    outside.mkdir(parents=True)
    (outside / "keep.jsonl").write_text("z")
    dc._share_cache.clear()

    r = client.post("/api/disk/empty-trash")
    assert r.status_code == 200
    assert r.get_json() == {"ok": True, "freed": 100 + 30 + 70}
    # the route empties everything: a session deleted seconds ago goes too
    assert sorted(p.name for p in ta.iterdir()) == ["_trash_index.json", "notes.txt"]
    assert sorted(p.name for p in tb.iterdir()) == ["_trash_index.json"]
    assert json.loads((ta / "_trash_index.json").read_text()) == {}
    assert json.loads((tb / "_trash_index.json").read_text()) == {}
    assert (alpha / "live-1.jsonl").read_text() == "x" * 50
    assert (gamma / "live-2.jsonl").read_text() == "y" * 40
    assert not (gamma / "_trash").exists()
    assert (outside / "keep.jsonl").exists()

    # nothing left: a second press frees nothing
    assert client.post("/api/disk/empty-trash").get_json() == {"ok": True, "freed": 0}


def test_empty_trash_with_no_projects_frees_nothing(client, projects):
    assert client.post("/api/disk/empty-trash").get_json() == {"ok": True, "freed": 0}


# ---------------------------------------------------------------------------
# POST /api/rebrand/apply
# ---------------------------------------------------------------------------

@pytest.fixture
def rebrand_box(tmp_path, monkeypatch, projects):
    from web import rebrand
    root = tmp_path / "apps" / "VibeNode"
    root.mkdir(parents=True)
    home = tmp_path / "home"
    apps = home / ".local" / "share" / "applications"
    apps.mkdir(parents=True)
    (home / "Desktop").mkdir()
    state = tmp_path / "rebrand.json"
    ran = []
    monkeypatch.setattr(rebrand, "ROOT", root)
    monkeypatch.setattr(rebrand, "STATE_FILE", state)
    monkeypatch.setattr(Path, "home", lambda: home)
    # rebrand.subprocess is the subprocess module: record every call, run none
    monkeypatch.setattr(rebrand.subprocess, "run", lambda *a, **k: ran.append(a))
    real_scan = rebrand.scan
    monkeypatch.setattr(rebrand, "scan",
                        lambda root=None, home=None, platform=None: real_scan(root, home, platform or "linux"))
    menu = apps / "vibenode.desktop"
    menu.write_text(f"[Desktop Entry]\nType=Application\nName=VibeNode\nComment=Start VibeNode\n"
                    f"Exec=bash -c 'cd {root} && ./src/launcher/launch.sh'\nIcon={root}/old.png\n")
    desk = home / "Desktop" / "VibeNode.desktop"
    desk.write_text(menu.read_text())
    real_state = Path(__file__).resolve().parents[1] / "data" / "rebrand.json"
    before = real_state.stat().st_mtime_ns if real_state.exists() else None
    yield {"root": root, "home": home, "state": state, "menu": menu, "desk": desk,
           "ran": ran, "projects": projects}
    after = real_state.stat().st_mtime_ns if real_state.exists() else None
    assert after == before, "the real data/rebrand.json was written"


def test_rebrand_apply_renames_launchers_and_the_project(client, rebrand_box):
    from web import rebrand
    from web.config import _encode_cwd
    b = rebrand_box
    r = client.post("/api/rebrand/apply")
    assert r.status_code == 200
    out = r.get_json()
    assert out["ok"] is True
    assert {x["becomes"] for x in out["results"]} == {"DevelopNode"}
    assert len(out["results"]) == 3 and all(x["ok"] for x in out["results"])
    text = b["menu"].read_text()
    assert "Name=DevelopNode" in text and "Comment=Start DevelopNode" in text
    assert f"Icon={rebrand.ICON_PNG}" in text
    assert f"cd {b['root']} &&" in text                      # what it starts is untouched
    assert not b["desk"].exists()
    assert (b["home"] / "Desktop" / "DevelopNode.desktop").exists()
    names = json.loads((b["projects"] / "_project_names.json").read_text())
    assert names == {_encode_cwd(str(b["root"])): "DevelopNode"}
    st = json.loads(b["state"].read_text())
    assert st["state"] == "done" and st["failed"] == []
    # the desktop launcher is trusted again through gio, nothing else ran
    assert [a[0][0] for a in b["ran"] if a[0][0] in ("gio", "systemctl")] == ["gio"]
    # done: the notice no longer shows and a second apply has nothing to do
    assert client.get("/api/rebrand").get_json()["show"] is False
    again = client.post("/api/rebrand/apply").get_json()
    assert again == {"ok": True, "results": []}


def test_rebrand_apply_reports_a_launcher_it_could_not_rename(client, rebrand_box, monkeypatch):
    from web import rebrand
    b = rebrand_box

    def boom(item):
        raise PermissionError("read-only launcher")
    monkeypatch.setitem(rebrand._APPLY, "linux_desktop", boom)
    out = client.post("/api/rebrand/apply").get_json()
    assert out["ok"] is False
    failed = [x for x in out["results"] if not x["ok"]]
    assert len(failed) == 2 and all("read-only launcher" in x["error"] for x in failed)
    assert json.loads(b["state"].read_text())["failed"] == [x["label"] for x in failed]
    assert "Name=VibeNode" in b["menu"].read_text()


PHONE = {"X-Forwarded-For": "100.64.0.5", "Tailscale-User-Login": "someone@example.com",
         "Host": "box.tail1234.ts.net"}


@pytest.mark.parametrize("headers", [
    {"X-Forwarded-For": "127.0.0.1"},                   # relayed by the preview proxy
    dict(PHONE, Origin="https://evil.example"),          # a page from another site
    {"Origin": "https://evil.example"},                  # same, in the local browser
])
def test_rebrand_apply_is_refused_to_anyone_but_the_owner(client, rebrand_box, headers):
    b = rebrand_box
    menu_before = b["menu"].read_text()
    r = client.post("/api/rebrand/apply", headers=headers)
    assert r.status_code == 403 and r.get_json()["error"] == "local_only"
    assert b["menu"].read_text() == menu_before and b["desk"].exists()
    assert not b["state"].exists()
    assert not (b["projects"] / "_project_names.json").exists()
    assert [a for a in b["ran"] if a[0][0] in ("gio", "systemctl")] == []


# ---------------------------------------------------------------------------
# POST /api/project-chat
# ---------------------------------------------------------------------------

@pytest.fixture
def chat_home(tmp_path, monkeypatch, projects):
    home = tmp_path / "home"
    docs = home / "Documents"
    (docs / "widgetforge").mkdir(parents=True)
    (docs / "widgetforge" / "package.json").write_text("{}")
    (docs / "rustybolt").mkdir()
    (docs / "rustybolt" / "Cargo.toml").write_text("")
    (docs / "rustybolt" / ".git").mkdir()
    (docs / "plainnotes").mkdir()                       # no indicator, no keyword
    (docs / "node_modules" / "widgetdep").mkdir(parents=True)
    (docs / "node_modules" / "widgetdep" / "package.json").write_text("{}")
    deep = docs / "a" / "b" / "c" / "widgetdeep"          # deeper than the scan goes
    deep.mkdir(parents=True)
    (deep / "package.json").write_text("{}")
    monkeypatch.setattr(Path, "home", lambda: home)
    return home


def test_project_chat_with_no_message_asks_what_to_find(client, chat_home):
    r = client.post("/api/project-chat", json={"message": "   "})
    assert r.get_json() == {"content": "Tell me what kind of project you're looking for.",
                            "suggestions": []}


def test_project_chat_ranks_a_name_match_first_and_skips_the_rest(client, chat_home):
    out = client.post("/api/project-chat", json={"message": "my WidgetForge app"}).get_json()
    paths = [m["path"] for m in out["matches"]]
    first = out["matches"][0]
    assert first["name"] == "widgetforge" and first["type"] == "Node.js"
    assert first["score"] == 3                          # name match (2) + one indicator
    assert any(m["name"] == "rustybolt" and m["type"] == "Git, Rust" for m in out["matches"])
    assert not any("node_modules" in p for p in paths)
    assert not any("widgetdeep" in p for p in paths)
    assert not any(p.endswith("plainnotes") for p in paths)
    assert out["suggestions"][0] == "widgetforge — Add"
    assert "**widgetforge** (Node.js)" in out["content"]
    assert all(m["path"].startswith(str(chat_home)) for m in out["matches"])


def test_project_chat_leaves_out_projects_already_added(client, chat_home, projects):
    from web.config import _encode_cwd
    (projects / _encode_cwd(str(chat_home / "Documents" / "widgetforge"))).mkdir()
    out = client.post("/api/project-chat", json={"message": "widgetforge"}).get_json()
    assert not any(m["name"] == "widgetforge" for m in out["matches"])


def test_project_chat_with_nothing_found_offers_browse(client, tmp_path, monkeypatch, projects):
    empty = tmp_path / "emptyhome"
    empty.mkdir()
    monkeypatch.setattr(Path, "home", lambda: empty)
    out = client.post("/api/project-chat", json={"message": "anything"}).get_json()
    assert out["matches"] == [] and out["suggestions"] == ["Browse for folder"]
    assert "couldn't find any projects" in out["content"]


def test_project_chat_lists_each_project_once(client, chat_home):
    out = client.post("/api/project-chat", json={"message": "widgetforge"}).get_json()
    paths = [m["path"] for m in out["matches"]]
    assert len(paths) == len(set(paths)), paths


# ---------------------------------------------------------------------------
# GET /api/resolve-session/<session_id>
# ---------------------------------------------------------------------------

def _write_remaps(projects, project, data):
    d = _project(projects, project)
    (d / "_remapped_sessions.json").write_text(json.dumps(data), encoding="utf-8")


def test_resolve_follows_the_engines_alias(client, app, projects):
    _project(projects, "-home-x-alpha")
    app.session_manager._resolve_id.side_effect = lambda s: {"temp-1": "real-1"}.get(s, s)
    r = client.get("/api/resolve-session/temp-1?project=-home-x-alpha")
    assert r.get_json() == {"id": "real-1", "remapped": True}
    app.session_manager._resolve_id.assert_called_with("temp-1")


def test_resolve_falls_back_to_the_remap_saved_on_disk(client, app, projects):
    app.session_manager._resolve_id.side_effect = lambda s: s
    _write_remaps(projects, "-home-x-alpha", {"temp-2": {"new_id": "real-2", "ts": 1.0}})
    r = client.get("/api/resolve-session/temp-2?project=-home-x-alpha")
    assert r.get_json() == {"id": "real-2", "remapped": True}


def test_resolve_prefers_the_engine_over_the_disk(client, app, projects):
    app.session_manager._resolve_id.side_effect = lambda s: "from-engine"
    _write_remaps(projects, "-home-x-alpha", {"temp-3": {"new_id": "from-disk", "ts": 1.0}})
    r = client.get("/api/resolve-session/temp-3?project=-home-x-alpha")
    assert r.get_json() == {"id": "from-engine", "remapped": True}


def test_resolve_an_unknown_id_returns_it_unchanged(client, app, projects):
    app.session_manager._resolve_id.side_effect = lambda s: s
    _write_remaps(projects, "-home-x-alpha", {"other": {"new_id": "x", "ts": 1.0}})
    r = client.get("/api/resolve-session/plain-4?project=-home-x-alpha")
    assert r.get_json() == {"id": "plain-4", "remapped": False}


def test_resolve_reads_only_the_named_projects_remaps(client, app, projects):
    app.session_manager._resolve_id.side_effect = lambda s: s
    _write_remaps(projects, "-home-x-alpha", {"temp-5": {"new_id": "real-5", "ts": 1.0}})
    _project(projects, "-home-x-beta")
    r = client.get("/api/resolve-session/temp-5?project=-home-x-beta")
    assert r.get_json() == {"id": "temp-5", "remapped": False}


# ---------------------------------------------------------------------------
# POST /api/remap-name
# ---------------------------------------------------------------------------

def _names(d):
    p = d / "_session_names.json"
    return json.loads(p.read_text()) if p.exists() else {}


def _titles(path):
    out = []
    for line in path.read_text().splitlines():
        if line.strip():
            obj = json.loads(line)
            if obj.get("type") == "custom-title":
                out.append((obj["customTitle"], obj["sessionId"]))
    return out


def test_remap_name_needs_both_ids(client, projects, emitted):
    for body in ({}, {"old_id": "a"}, {"new_id": "b"}, {"old_id": "  ", "new_id": "b"}):
        r = client.post("/api/remap-name", json=body)
        assert r.status_code == 400 and r.get_json() == {"error": "old_id and new_id required"}
    assert emitted == []


def test_remap_name_without_a_saved_name_skips(client, projects, emitted):
    d = _project(projects, "-home-x-alpha")
    (d / "_session_names.json").write_text(json.dumps({"someone-else": "Other"}))
    r = client.post("/api/remap-name", json={"old_id": "temp-a", "new_id": "real-a",
                                             "project": "-home-x-alpha"})
    assert r.get_json() == {"ok": True, "skipped": True}
    assert _names(d) == {"someone-else": "Other"}
    assert emitted == []


def test_remap_name_moves_the_name_writes_it_once_and_broadcasts(client, projects, emitted):
    d = _project(projects, "-home-x-alpha")
    (d / "_session_names.json").write_text(json.dumps({"temp-a": "Quarterly Widget Plan", "keep": "K"}))
    transcript = d / "real-a.jsonl"
    transcript.write_text(_line("user", "hi", "real-a") + "\n")
    body = {"old_id": "temp-a", "new_id": "real-a", "project": "-home-x-alpha"}

    r = client.post("/api/remap-name", json=body)
    assert r.get_json() == {"ok": True, "title": "Quarterly Widget Plan"}
    assert _names(d) == {"real-a": "Quarterly Widget Plan", "keep": "K"}
    assert _titles(transcript) == [("Quarterly Widget Plan", "real-a")]
    assert ("session_renamed", {"session_id": "real-a", "title": "Quarterly Widget Plan",
                                "project": "-home-x-alpha"}) in emitted

    # A repeat (the name is back under the old id, as a second client would
    # send it) must not pile a second identical title line onto the transcript.
    (d / "_session_names.json").write_text(json.dumps({"temp-a": "Quarterly Widget Plan"}))
    assert client.post("/api/remap-name", json=body).get_json()["title"] == "Quarterly Widget Plan"
    assert _titles(transcript) == [("Quarterly Widget Plan", "real-a")]


def test_remap_name_without_a_transcript_still_moves_the_name(client, projects, emitted):
    d = _project(projects, "-home-x-alpha")
    (d / "_session_names.json").write_text(json.dumps({"temp-b": "Garden Robot"}))
    r = client.post("/api/remap-name", json={"old_id": "temp-b", "new_id": "real-b",
                                             "project": "-home-x-alpha"})
    assert r.get_json() == {"ok": True, "title": "Garden Robot"}
    assert _names(d) == {"real-b": "Garden Robot"}
    assert not (d / "real-b.jsonl").exists()
