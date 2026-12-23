"""System → "Download code": one zip of this app's code, built when it is asked for.

Three layers, each against the real thing:

* the builder (``src/web/code_download.py``) against a real git repository in
  tmp: the zip holds what git would publish (tracked files and new files the
  ignore rules do not cover), under one top folder, byte for byte, and nothing
  the ignore rules cover, no symlink, and no file the disk no longer has;
* the routes (``/api/code-download`` and ``/api/code-download/info``) through
  the real app: a zip sent as an attachment to the owner's devices, refused
  for everything else, and a sentence when the code cannot be listed;
* the page (``tests/_fake_app.py``, the real ``index.html`` and scripts with
  only the network faked): the entry in the System list, the pane's words, a
  download that starts inside the tap, and a button that is switched off with
  the reason when the server cannot hand the zip over;
* the same page as the home-screen app on an iPhone or iPad, where a link
  saves nothing: the zip is in hand before the tap and one tap opens the share
  sheet with it.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import threading
import zipfile
from pathlib import Path

import pytest

from tests._browser import shared_browser_scope
from tests._fake_app import FakeApp, fake_sessions, init_script

XDIST_SPLITTABLE = True

TOP = "DevelopNode/"
HINT = "One zip with every code file and test. Private and local files are left out."
LABEL = "DevelopNode's code, as it is now"

# How the owner's phone arrives: through `tailscale serve`, which connects from
# 127.0.0.1 and marks the request (the same shape tests/test_mobile_auth.py uses).
PHONE = {"X-Forwarded-For": "100.64.0.5", "Tailscale-User-Login": "someone@example.com",
         "Host": "box.tail1234.ts.net"}


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, timeout=30)


@pytest.fixture
def repo(tmp_path):
    """A real repository: tracked files, a new file, an ignored folder, a
    tracked file the disk no longer has, and a symlink that leaves the tree."""
    root = tmp_path / "repo"
    (root / "src" / "pkg").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "data").mkdir()
    (root / ".gitignore").write_text("data/\n*.log\n", encoding="utf-8")
    (root / "src" / "pkg" / "tool.py").write_text("print('tool')\n", encoding="utf-8")
    (root / "src" / "pkg" / "blob.bin").write_bytes(bytes(range(256)) * 4)
    (root / "tests" / "test_tool.py").write_text("def test_tool():\n    assert True\n", encoding="utf-8")
    (root / "gone.py").write_text("# removed before the commit\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True, timeout=30)
    _git(root, "add", "-A")
    # After the listing was staged: a new file git has never seen, private
    # state the ignore rules cover, a removed tracked file, a way out of the tree.
    (root / "src" / "pkg" / "fresh.py").write_text("FRESH = 1\n", encoding="utf-8")
    (root / "data" / "state.json").write_text('{"private": true}', encoding="utf-8")
    (root / "run.log").write_text("a log line\n", encoding="utf-8")
    (root / "gone.py").unlink()
    outside = tmp_path / "outside.txt"
    outside.write_text("not part of the code\n", encoding="utf-8")
    try:
        os.symlink(outside, root / "link.txt")
    except (OSError, NotImplementedError):
        pass                     # a platform without symlinks has nothing to skip
    return root


def _names(data: bytes) -> list[str]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        assert zf.testzip() is None
        return sorted(zf.namelist())


# ── the builder ──────────────────────────────────────────────────────────────

def test_the_zip_holds_what_would_be_published_under_one_folder(repo):
    from web.code_download import build_zip
    buf = io.BytesIO()
    result = build_zip(repo, buf)
    names = _names(buf.getvalue())
    assert names == sorted(TOP + n for n in (
        ".gitignore", "src/pkg/blob.bin", "src/pkg/fresh.py", "src/pkg/tool.py", "tests/test_tool.py"))
    assert result == {"files": 5}
    with zipfile.ZipFile(io.BytesIO(buf.getvalue())) as zf:
        assert zf.read(TOP + "src/pkg/blob.bin") == bytes(range(256)) * 4, "byte for byte"
        assert zf.read(TOP + "src/pkg/fresh.py") == b"FRESH = 1\n", "a new file not yet committed"


def test_private_state_a_way_out_and_a_removed_file_are_left_out(repo):
    from web.code_download import list_files
    files = list_files(repo)
    assert "data/state.json" not in files and "run.log" not in files, "what the ignore rules cover stays here"
    assert "link.txt" not in files, "a symlink's target can sit outside the repository"
    assert "gone.py" not in files, "git still lists it; the disk no longer has it"
    assert files == sorted(files)


def test_a_download_is_the_code_as_it_is_now(repo):
    from web.code_download import build_zip
    first = io.BytesIO()
    build_zip(repo, first)
    (repo / "src" / "pkg" / "tool.py").write_text("print('changed')\n", encoding="utf-8")
    second = io.BytesIO()
    build_zip(repo, second)
    with zipfile.ZipFile(io.BytesIO(second.getvalue())) as zf:
        assert zf.read(TOP + "src/pkg/tool.py") == b"print('changed')\n", "nothing is kept between downloads"


def test_a_folder_git_cannot_list_is_an_error_never_an_empty_zip(tmp_path, monkeypatch):
    from web import code_download
    plain = tmp_path / "not-a-repo"
    plain.mkdir()
    (plain / "file.py").write_text("x = 1\n", encoding="utf-8")
    # Ask git about this folder only: a repository further up must not answer for it.
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    with pytest.raises(code_download.CodeDownloadError):
        code_download.list_files(plain)
    buf = io.BytesIO()
    with pytest.raises(code_download.CodeDownloadError):
        code_download.build_zip(plain, buf)


def test_a_listing_that_cannot_run_is_an_error(repo, monkeypatch):
    from web import code_download

    def no_git(*args, **kwargs):
        raise FileNotFoundError("git")
    monkeypatch.setattr(code_download.subprocess, "run", no_git)
    with pytest.raises(code_download.CodeDownloadError) as e:
        code_download.list_files(repo)
    assert str(e.value) == "Could not list the code files."


def test_a_repository_with_nothing_to_send_is_an_error(tmp_path):
    from web import code_download
    empty = tmp_path / "empty"
    empty.mkdir()
    subprocess.run(["git", "init", "-q", str(empty)], check=True, capture_output=True, timeout=30)
    with pytest.raises(code_download.CodeDownloadError) as e:
        code_download.list_files(empty)
    assert str(e.value) == "No code files were found."


# ── the routes ───────────────────────────────────────────────────────────────

@pytest.fixture
def served(repo, tmp_path, monkeypatch):
    """(client, repo): the real app, serving the tmp repository as its code,
    with the access settings in tmp and no owner recorded."""
    import web.config as config_mod
    import web.git_ops as git_ops
    from web import create_app, mobile_auth

    cfg = tmp_path / "kanban_config.json"
    cfg.write_text(json.dumps({"kanban_backend": "sqlite"}), encoding="utf-8")
    monkeypatch.setattr(config_mod, "_KANBAN_CONFIG_FILE", cfg)
    config_mod._kanban_config_cache = None
    monkeypatch.setattr(mobile_auth, "PAIR_FILE", tmp_path / "data" / "mobile_pair.json")
    mobile_auth._state_cache.update(mtime=None, state={})
    monkeypatch.setattr(mobile_auth, "OWNER_FILE", tmp_path / "data" / "mobile_owner.json")
    monkeypatch.setitem(mobile_auth._owner, "login", None)
    mobile_auth._mobile_host.update(host="", checked=1e18, refreshing=False)   # never shell out
    monkeypatch.setattr(git_ops, "_VIBENODE_DIR", repo)

    application = create_app(testing=True)
    with application.test_client() as client:
        yield client, repo
    config_mod._kanban_config_cache = None


def test_the_route_sends_the_zip_as_a_download(served):
    client, _ = served
    resp = client.get("/api/code-download")
    assert resp.status_code == 200
    assert resp.mimetype == "application/zip"
    disposition = resp.headers["Content-Disposition"]
    assert disposition.startswith("attachment") and "DevelopNode-code.zip" in disposition
    assert int(resp.headers["Content-Length"]) == len(resp.data), "the browser can show the size"
    assert resp.headers["Cache-Control"] == "no-store", "every download is built fresh"
    assert TOP + "src/pkg/fresh.py" in _names(resp.data)
    assert not any("state.json" in n or n.endswith(".log") for n in _names(resp.data))


def test_the_pane_can_ask_first_whether_a_download_can_be_built(served, monkeypatch):
    client, repo = served
    assert client.get("/api/code-download/info").get_json() == {"ok": True, "files": 5}
    import web.git_ops as git_ops
    plain = repo.parent / "not-a-repo"
    plain.mkdir()
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(repo.parent))
    monkeypatch.setattr(git_ops, "_VIBENODE_DIR", plain)
    assert client.get("/api/code-download/info").get_json() == {
        "ok": False, "error": "Could not list the code files."}
    failed = client.get("/api/code-download")
    assert failed.status_code == 503 and failed.mimetype == "text/plain"
    assert failed.get_data(as_text=True) == "Could not list the code files."
    assert "Content-Disposition" not in failed.headers, "an error is never sent as the file"


def test_the_owners_phone_gets_the_zip(served):
    client, _ = served
    resp = client.get("/api/code-download", headers=PHONE)
    assert resp.status_code == 200 and resp.mimetype == "application/zip"
    assert client.get("/api/code-download/info", headers=PHONE).get_json()["ok"] is True


@pytest.mark.parametrize("who, kwargs", [
    ("a request the preview relay passes on", {"headers": {"X-Forwarded-For": "127.0.0.1"}}),
    ("another machine", {"environ_base": {"REMOTE_ADDR": "203.0.113.9"}}),
    ("a page from another site, through the phone's address",
     {"headers": dict(PHONE, Origin="https://elsewhere.example")}),
])
@pytest.mark.parametrize("path", ["/api/code-download", "/api/code-download/info"])
def test_anything_but_the_owners_devices_is_refused(served, path, who, kwargs):
    client, _ = served
    resp = client.get(path, **kwargs)
    assert resp.status_code == 403, who
    assert resp.get_json()["error"] == "local_only"
    assert "Content-Disposition" not in resp.headers


def test_both_routes_are_marked_owner_only():
    from web.routes import git_api
    assert getattr(git_api.api_code_download, "_vn_local_only", False)
    assert getattr(git_api.api_code_download_info, "_vn_local_only", False)


# ── the page ─────────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def browser():
    with shared_browser_scope() as b:
        yield b


def _routes(info):
    # The longer address first: the page helper matches by how an address starts.
    return {"/api/code-download/info": lambda req: info, "/api/code-download": lambda req: (200, {})}


READY = (200, {"ok": True, "files": 5})

# Follow the tap without leaving the page: what link did it follow, and when.
TAP = """() => {
    let link = null;
    const real = HTMLAnchorElement.prototype.click;
    HTMLAnchorElement.prototype.click = function () { link = { name: this.download, href: this.getAttribute('href') }; };
    try { document.querySelector('#pm-overlay .cdl-go').click(); }
    finally { HTMLAnchorElement.prototype.click = real; }
    return { link, left: document.querySelectorAll('body > a[download]').length,
             toast: document.getElementById('toast').textContent,
             shown: document.getElementById('toast').classList.contains('show') };
}"""


@pytest.mark.slow
def test_download_code_is_a_system_entry_after_playbooks(browser):
    app = FakeApp(browser, fake_sessions(3), extra_routes=_routes(READY))
    try:
        groups = app.eval("() => _hdrSysBuildGroups().map(g => g.map(r => r.label))")
        tools = groups[2]
        assert tools[tools.index("Playbooks") + 1] == "Download code", tools
        assert sum(g.count("Download code") for g in groups) == 1
        app.eval("() => openSettings('Download code')")
        app.page.wait_for_function("!!document.querySelector('#pm-overlay .cdl-card')", timeout=5000)
        # Its own line in the window's list, under Tools, with the download arrow.
        item = "document.querySelector('.sx-item[data-key=\"Download code\"]')"
        assert app.eval(f"() => {item}.closest('.sx-group').querySelector('.sx-group-label').textContent") == "Tools"
        arrow = ["M12 4v11", "m7.5 11 4.5 4.5 4.5-4.5", "M5 19.5h14"]
        assert app.eval(f"() => Array.from({item}.querySelectorAll('svg path')).map(p => p.getAttribute('d'))") == arrow
        assert app.eval("() => Array.from(document.querySelectorAll('#pm-overlay .cdl-ico path'))"
                        ".map(p => p.getAttribute('d'))") == arrow, "the pane's row carries the same arrow"
        assert app.eval("() => document.querySelector('#pm-overlay .pm-title').textContent") == "Download code"
        assert app.eval("() => document.querySelector('#pm-overlay .pref-row-label').textContent") == LABEL
        assert app.eval("() => document.querySelector('#pm-overlay .pref-row-hint').textContent") == HINT
        assert app.eval("() => document.querySelector('#pm-overlay .cdl-go').textContent") == "Download"
        assert app.eval("() => document.querySelectorAll('#pm-overlay .pref-row').length") == 1
        # The window has its own close button, so the pane's Close footer is not shown.
        assert app.eval("() => getComputedStyle(document.querySelector('#pm-overlay .cdl-card .pm-actions')).display") == "none"
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
def test_the_download_starts_inside_the_tap(browser):
    app = FakeApp(browser, fake_sessions(3), extra_routes=_routes(READY))
    try:
        app.eval("() => openSettings('Download code')")
        app.page.wait_for_function("!!document.querySelector('#pm-overlay .cdl-go')", timeout=5000)
        app.page.wait_for_function("window.fetch && true", timeout=5000)
        asked_before = [r for r in app.requests if r.startswith("/api/code-download")]
        assert asked_before == ["/api/code-download/info"], "asked when the pane opens, not on the tap"
        assert app.eval("() => document.querySelector('#pm-overlay .cdl-go').disabled") is False
        got = app.eval(TAP)
        # The link was followed before the click handler returned: nothing waited on the network.
        assert got["link"] == {"name": "DevelopNode-code.zip", "href": "/api/code-download"}
        assert got["left"] == 0, "the link it followed is taken out again"
        assert got["toast"] == "Preparing the code…" and got["shown"]
        assert [r for r in app.requests if r.startswith("/api/code-download")] == asked_before, \
            "the tap fetches nothing: the browser's own download asks for the zip"
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
@pytest.mark.parametrize("info, words", [
    ((200, {"ok": False, "error": "Could not list the code files."}), "Could not list the code files."),
    ((403, {"ok": False, "error": "local_only"}), "Downloading the code is only available from your own devices."),
    # A page newer than its server: the address does not exist until the server restarts.
    ((404, {}), "Available once the web server has restarted."),
    ((500, {}), "The code cannot be downloaded right now."),
])
def test_a_download_that_cannot_work_is_switched_off_with_the_reason(browser, info, words):
    app = FakeApp(browser, fake_sessions(3), extra_routes=_routes(info))
    try:
        app.eval("() => openCodeDownload()")
        app.page.wait_for_function("document.querySelector('#pm-overlay .cdl-go') && "
                                   "document.querySelector('#pm-overlay .cdl-go').disabled", timeout=5000)
        assert app.eval("() => document.querySelector('#pm-overlay .cdl-hint').textContent") == words
        got = app.eval(TAP)
        assert got["link"] is None, "an error message is never saved under the zip's name"
        assert not got["shown"]
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
def test_a_sync_status_change_leaves_the_pane_alone(browser):
    # The Sync section redraws its own rows on every status change; this pane
    # is drawn from the same row styles and must not be taken for it.
    app = FakeApp(browser, fake_sessions(3), extra_routes=_routes(READY))
    try:
        app.eval("() => openSettings('Download code')")
        app.page.wait_for_function("!!document.querySelector('#pm-overlay .cdl-go')", timeout=5000)
        app.eval("() => _gitSyncLabel()")
        assert app.eval("() => document.querySelector('#pm-overlay .pref-row-label').textContent") == LABEL
        assert app.eval("() => document.querySelectorAll('#pm-overlay .gsx-go').length") == 0
        assert app.eval("() => !document.querySelector('#pm-overlay .gsx-card, #pm-overlay .gsx-rows')")
    finally:
        app.close()


@pytest.mark.slow
def test_on_a_phone_it_is_a_line_in_the_system_sheet(browser):
    app = FakeApp(browser, fake_sessions(3), extra_routes=_routes(READY),
                  viewport={"width": 390, "height": 844}, context={"has_touch": True, "is_mobile": True})
    try:
        assert app.eval("() => _hdrSysIsMobile()") is True
        app.eval("() => _hdrSysOpenSheet()")
        lines = app.eval("() => Array.from(document.querySelectorAll('#mobile-sheet .sheet-item')).map(b => b.textContent.trim())")
        assert lines[lines.index("Playbooks") + 1] == "Download code", lines
        app.eval("""() => Array.from(document.querySelectorAll('#mobile-sheet .sheet-item'))
                          .find(b => b.textContent.trim() === 'Download code').click()""")
        app.page.wait_for_function("!!document.querySelector('#pm-overlay.show .cdl-card')", timeout=5000)
        assert app.eval("() => document.querySelector('#pm-overlay .pm-title').textContent") == "Download code"
        # No Settings window on a phone: the dialog keeps its own Close.
        assert app.eval("() => getComputedStyle(document.querySelector('#pm-overlay .cdl-card .pm-actions')).display") != "none"
        app.page.wait_for_function("document.querySelector('#pm-overlay .cdl-go') && "
                                   "!document.querySelector('#pm-overlay .cdl-go').disabled", timeout=5000)
        got = app.eval(TAP)
        assert got["link"] == {"name": "DevelopNode-code.zip", "href": "/api/code-download"}
        assert not app.errors, app.errors
    finally:
        app.close()


# ── the page, as the home-screen app on an iPhone or iPad ────────────────────
# That app saves nothing from a link: its app-wide rule takes a followed
# download link and holds the file for a second tap.  A hidden link has no way
# to ask for one, so a single tap on Download did nothing at all.  What saves
# a file there is the share sheet, which iOS opens only inside a tap.

HOME_SCREEN = """
Object.defineProperty(Navigator.prototype, 'standalone', { get: () => true, configurable: true });
localStorage.setItem('vnRebrandLater', String(Date.now()));        // the rename notice is not under test
localStorage.setItem('vnPhoneIconSwapShown', String(Date.now()));
window.__shares = []; window.__opened = []; window.__canShare = true;
Navigator.prototype.canShare = function (d) { return window.__canShare && !!(d && d.files && d.files.length); };
Navigator.prototype.share = function (d) {
  window.__shares.push((d.files || []).map(f => ({ name: f.name, type: f.type, size: f.size })));
  return Promise.resolve();
};
window.open = function (u) { window.__opened.push(u); return null; };
"""

# One tap, and everything it caused before the click handler returned.
HOME_TAP = """() => {
    let link = null;
    const real = HTMLAnchorElement.prototype.click;
    HTMLAnchorElement.prototype.click = function () { link = this.getAttribute('href'); };
    try { document.querySelector('#pm-overlay .cdl-go').click(); }
    finally { HTMLAnchorElement.prototype.click = real; }
    return { link, shares: window.__shares.slice(), opened: window.__opened.slice(),
             toast: document.getElementById('toast').classList.contains('show') };
}"""

BUTTON = """() => { const b = document.querySelector('#pm-overlay .cdl-go');
    return b ? { text: b.textContent, off: b.disabled } : null; }"""


def _home_screen_app(browser, routes):
    return FakeApp(browser, fake_sessions(3), extra_routes=routes, init=init_script(extra=HOME_SCREEN),
                   viewport={"width": 390, "height": 844}, context={"has_touch": True, "is_mobile": True})


def _zip_requests(app):
    return [r for r in app.requests if r == "/api/code-download"]


@pytest.mark.slow
def test_in_the_home_screen_app_one_tap_opens_the_share_sheet_with_the_zip(browser):
    release = threading.Event()

    def the_zip(req):
        release.wait(20)                       # the zip is still on its way
        return 200, {"stand-in": "for the zip"}
    app = _home_screen_app(browser, {"/api/code-download/info": lambda req: READY, "/api/code-download": the_zip})
    try:
        assert app.eval("() => vnHomeScreenApp()") is True
        app.eval("() => openCodeDownload()")
        # Fetched when the pane opens, so the file is in hand before any tap.
        app.page.wait_for_function("document.querySelector('#pm-overlay .cdl-go').textContent === 'Getting it ready…'",
                                   timeout=5000)
        for _ in range(100):
            if _zip_requests(app):
                break
            app.page.wait_for_timeout(50)      # the request list lives on the test side: look again shortly
        assert len(_zip_requests(app)) == 1
        assert app.eval(BUTTON) == {"text": "Getting it ready…", "off": True}, "no tap can land before the file is here"
        release.set()
        app.page.wait_for_function("!document.querySelector('#pm-overlay .cdl-go').disabled", timeout=8000)
        assert app.eval(BUTTON) == {"text": "Download", "off": False}
        got = app.eval(HOME_TAP)
        assert len(got["shares"]) == 1, "the sheet opened inside the tap itself"
        (shared,) = got["shares"][0]
        assert shared["name"] == "DevelopNode-code.zip" and shared["type"] == "application/zip" and shared["size"] > 0
        assert got["link"] is None, "no link is followed: that app would hold it for a second tap"
        assert got["opened"] == [] and not got["toast"]
        assert len(_zip_requests(app)) == 1, "the tap fetches nothing"
        assert not app.errors, app.errors
    finally:
        release.set()
        app.close()


@pytest.mark.slow
def test_in_the_home_screen_app_a_zip_that_cannot_be_fetched_switches_the_button_off(browser):
    app = _home_screen_app(browser, {"/api/code-download/info": lambda req: READY,
                                     "/api/code-download": lambda req: (503, {})})
    try:
        app.eval("() => openCodeDownload()")
        app.page.wait_for_function("document.querySelector('#pm-overlay .cdl-hint').textContent === "
                                   "'The code could not be fetched.'", timeout=8000)
        assert app.eval(BUTTON) == {"text": "Download", "off": True}
        got = app.eval(HOME_TAP)
        assert got["shares"] == [] and got["opened"] == [] and got["link"] is None
    finally:
        app.close()


@pytest.mark.slow
def test_in_the_home_screen_app_a_refused_download_is_never_fetched(browser):
    app = _home_screen_app(browser, _routes((403, {"ok": False, "error": "local_only"})))
    try:
        app.eval("() => openCodeDownload()")
        app.page.wait_for_function("document.querySelector('#pm-overlay .cdl-hint').textContent === "
                                   "'Downloading the code is only available from your own devices.'", timeout=8000)
        assert app.eval(BUTTON) == {"text": "Download", "off": True}, "not left reading Getting it ready…"
        assert _zip_requests(app) == []
    finally:
        app.close()


@pytest.mark.slow
def test_in_the_home_screen_app_without_a_share_sheet_the_zip_opens_beside_the_app(browser):
    # An older system whose sheet takes no files: a separate browser view, so
    # the app is not swapped for the file viewer.
    app = _home_screen_app(browser, _routes(READY))
    try:
        app.eval("() => { window.__canShare = false; openCodeDownload(); }")
        app.page.wait_for_function("document.querySelector('#pm-overlay .cdl-go').textContent === 'Download' && "
                                   "!document.querySelector('#pm-overlay .cdl-go').disabled", timeout=8000)
        got = app.eval(HOME_TAP)
        assert got["opened"] == ["/api/code-download"]
        assert got["shares"] == [] and got["link"] is None
    finally:
        app.close()


@pytest.mark.slow
def test_a_browser_fetches_nothing_until_the_tap(browser):
    # Outside the home-screen app the browser's own download asks for the zip:
    # opening the pane must not pull the whole archive.
    app = FakeApp(browser, fake_sessions(3), extra_routes=_routes(READY),
                  viewport={"width": 390, "height": 844}, context={"has_touch": True, "is_mobile": True})
    try:
        assert app.eval("() => vnHomeScreenApp()") is False
        app.eval("() => openCodeDownload()")
        app.page.wait_for_function("!!document.querySelector('#pm-overlay .cdl-go')", timeout=5000)
        app.page.wait_for_function("performance.getEntriesByType('resource').some(e => e.name.endsWith('/api/code-download/info'))",
                                   timeout=5000)
        assert app.eval(BUTTON) == {"text": "Download", "off": False}
        assert _zip_requests(app) == []
    finally:
        app.close()


@pytest.mark.slow
def test_a_page_framed_inside_the_home_screen_app_counts_as_that_app(browser):
    # The app frames its own pages (the viewer, the review windows).  Only the
    # top page here carries the flag; the framed copy must still take the
    # share-sheet path, or a tap in it follows a link that saves nothing.
    top_only = HOME_SCREEN.replace(
        "Object.defineProperty(Navigator.prototype, 'standalone', { get: () => true, configurable: true });",
        "if (window.top === window) Object.defineProperty(Navigator.prototype, 'standalone', "
        "{ get: () => true, configurable: true });")
    assert top_only != HOME_SCREEN
    app = FakeApp(browser, fake_sessions(3), extra_routes=_routes(READY), init=init_script(extra=top_only),
                  viewport={"width": 390, "height": 844}, context={"has_touch": True, "is_mobile": True})
    try:
        got = app.eval("""() => new Promise((resolve, reject) => {
            const f = document.createElement('iframe');
            f.srcdoc = '<!doctype html><html><body><div class="toast" id="toast"></div>'
                     + '<script src="/static/js/utils.js"></' + 'script></body></html>';
            f.onload = () => { try {
                const w = f.contentWindow;
                resolve({ own: w.navigator.standalone === true, counts: w.vnHomeScreenApp(), top: vnHomeScreenApp() });
            } catch (e) { reject(e); } };
            document.body.appendChild(f);
        })""")
        assert got == {"own": False, "counts": True, "top": True}
    finally:
        app.close()
