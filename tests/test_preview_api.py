"""Tests for the Mobile Visual Channel capture/serve backend (src/web/routes/preview_api.py).

Chrome rendering itself is not exercised here (it needs a real browser + is slow);
we cover the pure logic (validation, id-scoping, proxy URL rewriting) and the
asset-serving contract with a rendered PNG faked on disk.
"""

import uuid

import pytest

from web.routes import preview_api as P


# ---- pure helpers ---------------------------------------------------------

def test_clamp_bounds_and_defaults():
    assert P._clamp("999999", 200, 2000, 1024) == 2000      # over max
    assert P._clamp("1", 200, 2000, 1024) == 200            # under min
    assert P._clamp(None, 200, 2000, 1024) == 1024          # missing -> default
    assert P._clamp("bad", 200, 4000, 1400) == 1400         # non-numeric -> default
    assert P._clamp("512", 200, 2000, 1024) == 512          # in range


def test_proxy_rewrite_routes_localhost_and_relative_but_not_data():
    html = (
        '<img src="/static/logo.png">'
        '<a href="http://localhost:5173/page">x</a>'
        '<img src="data:image/png;base64,AAAA">'
        '<script src="app.js"></script>'
        '<a href="#anchor">y</a>'
    )
    out = P._rewrite_html(html, "http://localhost:5173/index.html")
    # relative + absolute resources are proxied
    assert "/api/preview/proxy?u=" in out
    assert out.count("/api/preview/proxy") >= 3
    # data: and #fragment are left alone
    assert 'src="data:image/png;base64,AAAA"' in out
    assert 'href="#anchor"' in out


# ---- render input validation ---------------------------------------------

@pytest.fixture
def client():
    from web import create_app
    # testing=True, not create_app() with the flag set afterwards: that built a
    # real app in the test process (a client connected to the live session
    # daemon, the git fetch, the compose watcher, the voice model loading on a
    # background thread). See tests/test_app_testing_mode.py.
    return create_app(testing=True).test_client()


def test_render_rejects_non_http_url(client):
    r = client.post("/api/preview/render", json={"url": "ftp://nope"})
    assert r.status_code == 400
    assert r.get_json()["ok"] is False


def test_render_requires_url(client):
    r = client.post("/api/preview/render", json={"name": "x"})
    assert r.status_code == 400


# ---- asset serving contract ----------------------------------------------

def test_asset_rejects_bad_id(client):
    # path traversal / non-hex ids never resolve to a file
    assert client.get("/api/preview/asset/..%2f..%2fsecret").status_code == 404
    assert client.get("/api/preview/asset/not-hex").status_code == 404


def test_asset_serves_rendered_png(client):
    P._PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
    pid = uuid.uuid4().hex
    f = P._PREVIEW_DIR / (pid + ".png")
    # minimal valid PNG header bytes are enough for the serve path
    f.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)
    try:
        r = client.get("/api/preview/asset/" + pid)
        assert r.status_code == 200
        assert r.mimetype == "image/png"
        r.close()  # release the send_file handle (Windows locks the file otherwise)
    finally:
        try:
            f.unlink()
        except OSError:
            pass  # best-effort; a lingering handle is a test artifact, not a bug


def test_proxy_rejects_non_http(client):
    assert client.get("/api/preview/proxy?u=file:///etc/passwd").status_code == 400


def test_proxy_waits_for_a_server_that_is_down_instead_of_calling_it_stopped(client):
    """A dev server restarting after a code edit refuses for a moment.  The
    page the phone sees then must wait and reload itself, marked so its own
    poll can tell the proxy's page from a real error of the target."""
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    r = client.get("/api/preview/proxy?u=http%3A%2F%2F127.0.0.1%3A" + str(port) + "%2F")
    page = r.get_data(as_text=True)
    assert r.status_code == 502 and r.headers.get("X-VN-Proxy-Down") == "1"
    assert "Waiting for 127.0.0.1:%d" % port in page and "location.reload()" in page and "Try again" in page
    assert "stopped" not in page.split("<p style='color:#666")[0]


@pytest.mark.parametrize("method", ["GET", "POST"])
@pytest.mark.parametrize("incoming,expected", [
    ({}, "127.0.0.1"),                                          # the test client's own address
    ({"X-Forwarded-For": "100.64.0.5"}, "100.64.0.5"),          # already through the tailnet proxy
])
def test_what_the_proxy_forwards_says_it_was_forwarded(method, incoming, expected, monkeypatch):
    """The forwarded request leaves from this machine. Without a mark on it,
    VibeNode's own local-only endpoints took a phone on the tailnet for a local
    script: ``u`` only had to point back at them."""
    from web import create_app

    sent = []

    class Reply:
        status = 200
        headers = {"Content-Type": "text/plain"}

        def read(self):
            return b"ok"

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(P, "_fetch", lambda req, timeout=None: sent.append(req) or Reply())
    client = create_app(testing=True).test_client()
    resp = client.open("/api/preview/proxy?u=http://127.0.0.1:5050/api/hook/message", method=method,
                       headers=incoming, json={"x": 1} if method == "POST" else None)
    assert resp.status_code == 200 and len(sent) == 1
    assert sent[0].get_header("X-forwarded-for") == expected
    assert sent[0].get_method() == method


# ---- only this machine's own pages are relayed ------------------------------
# What the proxy relays is drawn under this app's address, so its scripts can
# call this app's routes as the app's own pages do.  A page from anywhere else
# must never get that standing.

@pytest.mark.parametrize("url,ours", [
    ("http://localhost:5173/page", True),
    ("https://LOCALHOST/", True),
    ("http://127.0.0.1:8000/", True),
    ("http://127.8.9.10/", True),
    ("http://[::1]:3000/x", True),
    ("http://0.0.0.0:5173/", True),                       # how dev servers print "every address"
    ("https://elsewhere.example/", False),
    ("http://127.0.0.1@elsewhere.example/", False),       # the part before @ is a user name
    ("http://localhost.elsewhere.example/", False),
    ("http://127.0.0.1.elsewhere.example/", False),
    ("http://203.0.113.5/", False),                       # another machine
    ("http://2130706433/", False),                        # 127.0.0.1 written as one number
    ("ftp://localhost/", False),
    ("http:///nothing", False),
])
def test_which_addresses_are_this_machine(url, ours):
    assert P._is_this_machine(url) is ours


@pytest.mark.parametrize("target", [
    "https://elsewhere.example/",
    "http://127.0.0.1@elsewhere.example/",
    "http://203.0.113.5:8080/",
])
def test_a_page_from_elsewhere_is_never_relayed(client, monkeypatch, target):
    fetched = []
    monkeypatch.setattr(P, "_fetch", lambda req, timeout=None: fetched.append(req.full_url))
    from urllib.parse import quote
    r = client.get("/api/preview/proxy?u=" + quote(target, safe=""))
    assert r.status_code == 403 and not fetched
    assert b"<" not in r.data and r.mimetype == "text/plain"


def test_an_outside_address_in_a_page_is_left_as_written():
    html = ('<script src="https://cdn.elsewhere.example/a.js"></script>'
            '<img src="//cdn.elsewhere.example/b.png">'
            '<a href="/next">n</a><form action="http://127.0.0.1:5173/send"></form>')
    out = P._rewrite_html(html, "http://localhost:5173/")
    assert 'src="https://cdn.elsewhere.example/a.js"' in out
    assert 'src="//cdn.elsewhere.example/b.png"' in out
    assert out.count("/api/preview/proxy?u=") == 2, "the page's own two addresses still come through"


@pytest.fixture
def local_site():
    """A page server on this machine: /in redirects to /page, /out to elsewhere."""
    import http.server
    import threading

    class Site(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.path in ("/in", "/out"):
                self.send_response(302)
                self.send_header("Location", "/page" if self.path == "/in" else "https://elsewhere.example/landing?x=1")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body = b"<p>local page</p>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    try:
        yield "http://127.0.0.1:%d" % srv.server_address[1]
    finally:
        srv.shutdown()
        srv.server_close()


def test_a_redirect_inside_this_machine_is_followed(client, local_site):
    r = client.get("/api/preview/proxy?u=" + local_site + "/in")
    assert r.status_code == 200 and b"local page" in r.data


def test_a_redirect_to_elsewhere_is_left_to_the_browser(client, local_site):
    """Followed here, the outside page would be relayed after all.  Handed to
    the browser it opens as that site, with no standing in this app."""
    r = client.get("/api/preview/proxy?u=" + local_site + "/out")
    assert r.status_code == 302
    assert r.headers["Location"] == "https://elsewhere.example/landing?x=1"
    assert b"local page" not in r.data


# ---- thumbnails -----------------------------------------------------------
# The gallery paints real screenshots, so it asks for a downscaled copy rather
# than shipping full-size renders to a phone. Pillow is only ever present
# transitively (it is NOT in requirements.txt), so the fallback path matters as
# much as the happy path.

def test_thumb_rejects_bad_id(client):
    assert client.get("/api/preview/thumb/..%2f..%2fsecret").status_code == 404
    assert client.get("/api/preview/thumb/not-hex").status_code == 404


def test_thumb_404s_when_render_missing(client):
    assert client.get("/api/preview/thumb/" + uuid.uuid4().hex).status_code == 404


@pytest.fixture
def rendered_png():
    """A real (tiny) PNG on disk at a valid preview id, cleaned up after."""
    pytest.importorskip("PIL", reason="Pillow is an optional/transitive dep")
    from PIL import Image
    P._PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
    pid = uuid.uuid4().hex
    f = P._PREVIEW_DIR / (pid + ".png")
    # Tall like a real page capture, so the aspect-crop path is exercised.
    Image.new("RGB", (800, 2400), "white").save(f)
    yield pid, f
    for p in (f, P._PREVIEW_DIR / (pid + P._THUMB_SUFFIX)):
        try:
            p.unlink()
        except OSError:
            pass


def test_thumb_downscales_and_caches(client, rendered_png):
    pid, src = rendered_png
    cached = P._PREVIEW_DIR / (pid + P._THUMB_SUFFIX)
    assert not cached.exists()

    r = client.get("/api/preview/thumb/" + pid)
    assert r.status_code == 200
    assert r.mimetype == "image/jpeg"
    r.close()

    # Cached to disk, materially smaller than the source, and within the cap.
    assert cached.exists()
    assert cached.stat().st_size < src.stat().st_size
    from PIL import Image
    with Image.open(cached) as im:
        assert im.width <= P._THUMB_W
        # The 800x2400 source is cropped to the top rather than squeezed whole.
        assert im.height <= int(im.width * P._THUMB_MAX_ASPECT) + 1


def test_thumb_falls_back_to_full_png_without_pillow(client, rendered_png, monkeypatch):
    """No Pillow -> serve the full render. A heavy thumbnail still beats none."""
    pid, _ = rendered_png
    monkeypatch.setattr(P, "_make_thumb", lambda src, dst: False)
    r = client.get("/api/preview/thumb/" + pid)
    assert r.status_code == 200
    assert r.mimetype == "image/png"      # fell back to the source, not a 500
    r.close()


def test_make_thumb_returns_false_on_undecodable_source(tmp_path):
    """A corrupt/partial render must degrade, never raise."""
    bad = tmp_path / "bad.png"
    bad.write_bytes(b"\x89PNG\r\n\x1a\n" + b"garbage")
    assert P._make_thumb(bad, tmp_path / "out.jpg") is False
