"""Open tabs pick up any changed page file by themselves.

``GET /api/static-versions`` answers the version of every script and
stylesheet in one request, and ``live-assets.js`` compares it with the ``?v=``
each file was loaded at.  A changed file outside the named list, or a changed
page template, makes the tab reload through the existing safe path: only out
of view or idle, never over unsent text.

The browser half drives real headless Chrome over the DevTools protocol, as
tests/test_live_assets.py does; it is skipped when Chrome or ``websockets``
is missing.
"""

from __future__ import annotations

import asyncio
import http.server
import json
import os
import shutil
import subprocess
import tempfile
import threading
import urllib.request
from pathlib import Path

import pytest
from flask import Flask

from web import web_freshness as wf
from web.routes import freshness_api

REPO = Path(__file__).resolve().parents[1]
CHROME = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")


# ── the route ─────────────────────────────────────────────────────────────

def _file(root, rel, mtime):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("/* x */", "utf-8")
    os.utime(p, (mtime, mtime))


@pytest.fixture
def folders(tmp_path, monkeypatch):
    static, templates = tmp_path / "static", tmp_path / "templates"
    _file(static, "js/app.js", 1_700_000_001.7)
    _file(static, "js/sub/deep.js", 1_700_000_002)
    _file(static, "css/last-card.css", 1_700_000_003)
    _file(static, "style.css", 1_700_000_004)
    _file(static, "developnode.png", 1_700_000_005)       # not a script or stylesheet
    _file(templates, "index.html", 1_700_000_006)
    monkeypatch.setattr(wf, "_versions", {"key": None, "at": 0.0, "value": None})
    app = Flask(__name__, static_folder=str(static), template_folder=str(templates))
    app.register_blueprint(freshness_api.bp)
    return app, static, templates


def test_one_answer_carries_every_page_file_at_the_version_the_page_stamps(folders):
    app, static, _ = folders
    r = app.test_client().get("/api/static-versions")
    body = r.get_json()
    assert r.status_code == 200 and r.headers["Cache-Control"] == "no-store"
    assert body["ok"] is True and body["boot"] == wf.boot_id()
    assert body["files"] == {"js/app.js": 1_700_000_001, "js/sub/deep.js": 1_700_000_002,
                             "css/last-card.css": 1_700_000_003, "style.css": 1_700_000_004}
    assert body["page"] == 1_700_000_006
    # The same integer versioned_static puts into ?v=.
    assert body["files"]["js/app.js"] == int(os.path.getmtime(static / "js/app.js"))


def test_the_folders_are_read_at_most_once_every_few_seconds(folders, monkeypatch):
    app, static, _ = folders
    now = [1000.0]
    monkeypatch.setattr(wf, "_mono", lambda: now[0])
    client = app.test_client()
    assert client.get("/api/static-versions").get_json()["files"]["js/app.js"] == 1_700_000_001
    _file(static, "js/app.js", 1_700_000_100)
    now[0] += wf.VERSIONS_CACHE_SECONDS - 1
    assert client.get("/api/static-versions").get_json()["files"]["js/app.js"] == 1_700_000_001
    now[0] += 2
    assert client.get("/api/static-versions").get_json()["files"]["js/app.js"] == 1_700_000_100


def test_a_missing_template_is_page_zero(folders):
    app, _, templates = folders
    (templates / "index.html").unlink()
    assert app.test_client().get("/api/static-versions").get_json()["page"] == 0


def test_the_real_app_folders_answer():
    body = wf.static_versions(REPO / "src/web/static", REPO / "src/web/templates")
    for rel in ("js/live-assets.js", "js/app.js", "css/last-card.css", "style.css"):
        assert body["files"][rel] == int(os.path.getmtime(REPO / "src/web/static" / rel))
    assert not any(k.startswith("scratch/") for k in body["files"])


# ── the browser ───────────────────────────────────────────────────────────

PAGE = """<!doctype html><meta charset=utf-8>
<link rel="stylesheet" href="/static/css/other.css?v=100">
<body>
<textarea id="live-input-ta"></textarea>
<script src="/static/js/other.js?v=100"></script>
<script src="/static/js/live-assets.js"></script>
"""


class _Site:
    """A page, the real live-assets.js, and a versions route the test steers."""

    def __init__(self, root):
        self.root = root
        self.versions = {"files": {}, "page": 0}
        self.missing = False           # True: the route answers 404 (an older server)
        self.version_calls = 0
        site = self

        class Handler(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *a, **k):
                super().__init__(*a, directory=str(site.root), **k)

            def log_message(self, *a, **k):
                pass

            def do_GET(self):
                if self.path.startswith("/api/static-versions"):
                    site.version_calls += 1
                    if site.missing:
                        self.send_error(404)
                        return
                    body = json.dumps(dict(ok=True, boot="b", **site.versions)).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.path = self.path.split("?", 1)[0]
                super().do_GET()

            def do_HEAD(self):
                self.path = self.path.split("?", 1)[0]
                super().do_HEAD()

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.url = "http://127.0.0.1:%d/page.html" % self.srv.server_address[1]


@pytest.fixture
def site(tmp_path):
    if not CHROME:
        pytest.skip("needs Chrome or Chromium")
    pytest.importorskip("websockets")
    root = tmp_path / "site"
    (root / "static/js").mkdir(parents=True)
    (root / "static/css").mkdir(parents=True)
    shutil.copy(REPO / "src/web/static/js/live-assets.js", root / "static/js/live-assets.js")
    (root / "static/js/other.js").write_text("window.__otherLoaded = (window.__otherLoaded || 0) + 1;", "utf-8")
    (root / "static/css/other.css").write_text("body { color: black; }", "utf-8")
    (root / "page.html").write_text(PAGE, "utf-8")
    s = _Site(root)
    yield s
    s.srv.shutdown()


async def _in_chrome(url, steps):
    import websockets
    prof = tempfile.mkdtemp()
    proc = subprocess.Popen([CHROME, "--headless=new", "--no-sandbox", "--disable-gpu", "--remote-debugging-port=0",
                             "--user-data-dir=" + prof, "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        from tests._browser import devtools_port
        port = devtools_port(prof)
        tabs = json.load(urllib.request.urlopen("http://127.0.0.1:%s/json" % port))
        ws_url = [t for t in tabs if t["type"] == "page"][0]["webSocketDebuggerUrl"]
        async with websockets.connect(ws_url, max_size=2 ** 24) as ws:
            seq = 0

            async def call(method, **params):
                nonlocal seq
                seq += 1
                me = seq
                await ws.send(json.dumps({"id": me, "method": method, "params": params}))
                while True:
                    r = json.loads(await ws.recv())
                    if r.get("id") == me:
                        return r.get("result", {})

            async def ev(expr):
                r = await call("Runtime.evaluate", expression=expr, awaitPromise=True, returnByValue=True)
                return r.get("result", {}).get("value")

            async def until(expr, tries=500):
                for _ in range(tries):
                    if await ev(expr):
                        return True
                    await asyncio.sleep(0.01)
                return False

            await call("Page.navigate", url=url)
            assert await until("!!window.VNLiveAssets && window.__otherLoaded === 1")
            await ev("window.__mark = 1")
            return await steps(ev, until)
    finally:
        from tests._browser import stop_throwaway_chrome
        stop_throwaway_chrome(proc)
        shutil.rmtree(prof, ignore_errors=True)


# Out of view: what makes a stale tab reload through live-assets.js's own path.
GO_AWAY = ("Object.defineProperty(document, 'visibilityState', {configurable: true, get: () => 'hidden'}),"
           "document.dispatchEvent(new Event('visibilitychange')), 1")
RELOADED = "window.__mark === undefined && !!window.VNLiveAssets && window.__otherLoaded === 1"


def test_a_changed_file_outside_the_named_list_reloads_the_tab_out_of_view(site):
    site.versions = {"files": {"js/other.js": 100, "css/other.css": 100}, "page": 5}

    async def steps(ev, until):
        await ev("VNLiveAssets.check()")
        out = {"stale_before": await ev("VNLiveAssets.stale()")}
        site.versions = {"files": {"js/other.js": 200, "css/other.css": 100}, "page": 5}
        await ev("VNLiveAssets.check()")
        out["stale"] = await ev("VNLiveAssets.stale()")
        out["still_here"] = await ev("window.__mark === 1")      # never while in view and in use
        await ev(GO_AWAY)
        out["reloaded"] = await until(RELOADED)
        return out
    r = asyncio.run(_in_chrome(site.url, steps))
    assert r == {"stale_before": False, "stale": True, "still_here": True, "reloaded": True}


def test_never_reloads_over_unsent_text(site):
    site.versions = {"files": {"js/other.js": 200, "css/other.css": 100}, "page": 5}

    async def steps(ev, until):
        await ev("document.getElementById('live-input-ta').value = 'half a message', 1")
        await ev("VNLiveAssets.check()")
        stale = await ev("VNLiveAssets.stale()")
        await ev(GO_AWAY)
        reloaded = await until(RELOADED, tries=30)
        return {"stale": stale, "reloaded": reloaded, "text": await ev("document.getElementById('live-input-ta').value")}
    r = asyncio.run(_in_chrome(site.url, steps))
    assert r == {"stale": True, "reloaded": False, "text": "half a message"}


def test_a_changed_page_template_reloads_the_tab_the_same_way(site):
    site.versions = {"files": {"js/other.js": 100, "css/other.css": 100}, "page": 5}

    async def steps(ev, until):
        await ev("VNLiveAssets.check()")
        first = await ev("VNLiveAssets.stale()")          # the first answer is the baseline
        site.versions = {"files": {"js/other.js": 100, "css/other.css": 100}, "page": 9}
        await ev("VNLiveAssets.check()")
        stale = await ev("VNLiveAssets.stale()")
        await ev(GO_AWAY)
        return {"first": first, "stale": stale, "reloaded": await until(RELOADED)}
    r = asyncio.run(_in_chrome(site.url, steps))
    assert r == {"first": False, "stale": True, "reloaded": True}


def test_a_changed_stylesheet_swaps_in_place_without_a_reload(site):
    site.versions = {"files": {"js/other.js": 100, "css/other.css": 300}, "page": 5}

    async def steps(ev, until):
        await ev("VNLiveAssets.check()")
        return {"stale": await ev("VNLiveAssets.stale()"),
                "href": await ev("document.querySelector('link[href*=\"other.css\"]').getAttribute('href')"),
                "still_here": await ev("window.__mark === 1")}
    r = asyncio.run(_in_chrome(site.url, steps))
    assert r == {"stale": False, "href": "/static/css/other.css?v=300", "still_here": True}


def test_an_older_server_without_the_route_changes_nothing(site):
    site.missing = True

    async def steps(ev, until):
        errors = await ev("""(async () => {
            const seen = [];
            const orig = console.warn;
            console.warn = (...a) => { seen.push(a.join(' ')); };
            await VNLiveAssets.check(); await VNLiveAssets.check();
            console.warn = orig;
            return seen;
        })()""")
        return {"errors": errors, "stale": await ev("VNLiveAssets.stale()")}
    r = asyncio.run(_in_chrome(site.url, steps))
    assert r == {"errors": [], "stale": False}
    assert site.version_calls >= 2       # asked on the normal schedule, nothing more
