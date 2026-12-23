"""
Mobile Visual Channel — capture + serving backend.

Turns a URL into something a phone on the tailnet can actually see:

  POST /api/preview/render      {url,name,width,height,wait_ms} -> PNG via
                                 Playwright device emulation (phone widths lay
                                 out as a phone), falling back to the Chrome
                                 CLI (min 500px wide, says so in "note");
                                 returns {ok,id,src,name,type:"image",renderer,
                                 viewport[,note]}
  GET  /api/preview/asset/<id>  serve a rendered PNG (opaque id, dir-scoped)
  GET  /api/preview/thumb/<id>  downscaled JPEG of a render, for gallery tiles
                                 (falls back to the full PNG without Pillow)
  GET  /api/preview/proxy?u=..  best-effort reverse proxy so a live iframe can
                                 load a localhost dev server through the tailnet
                                 origin (its own asset URLs rewritten back
                                 through the proxy).  Only pages this machine
                                 serves: see _is_this_machine.

WHY A CAPTURE BACKEND
---------------------
The agent runs on the dev machine; the phone is remote over Tailscale. The phone
cannot reach the machine's localhost, and the agent has no other way to "show" a
screen. Server-side headless render solves the image case reliably (the phone
just fetches a PNG); the proxy is the best-effort convenience for live pages.

SELF-CONTAINED CHROME DISCOVERY
-------------------------------
This module deliberately does NOT import run.py: importing run.py executes its
module-level boot (it starts servers). We duplicate the small finder logic here
so importing this blueprint has zero side effects.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

from flask import Blueprint, Response, abort, jsonify, redirect, request, send_file

bp = Blueprint("preview_api", __name__)
_log = logging.getLogger("app")

_ROOT = Path(__file__).resolve().parents[3]
_PREVIEW_DIR = _ROOT / "data" / "previews"
_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


# ---------------------------------------------------------------------------
# Chrome discovery (self-contained — see module docstring)
# ---------------------------------------------------------------------------

def _find_chrome() -> str | None:
    if sys.platform == "win32":
        try:
            import winreg
            for hive, key in [
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe"),
                (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe"),
            ]:
                try:
                    with winreg.OpenKey(hive, key) as k:
                        p = winreg.QueryValue(k, None)
                        if p and os.path.isfile(p):
                            return p
                except OSError:
                    pass
        except Exception:  # noqa: BLE001
            pass
        for base in (os.environ.get("PROGRAMFILES", ""), os.environ.get("PROGRAMFILES(X86)", ""),
                     os.path.expandvars(r"%LOCALAPPDATA%")):
            if base:
                p = os.path.join(base, "Google", "Chrome", "Application", "chrome.exe")
                if os.path.isfile(p):
                    return p
        return None
    if sys.platform == "darwin":
        for p in ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                  "/Applications/Chromium.app/Contents/MacOS/Chromium"):
            if os.path.isfile(p):
                return p
        return shutil.which("google-chrome") or shutil.which("chromium")
    # Linux
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        p = shutil.which(name)
        if p:
            return p
    for p in ("/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser",
              "/snap/bin/chromium", "/opt/google/chrome/google-chrome"):
        if os.path.isfile(p):
            return p
    return None


# ---------------------------------------------------------------------------
# Render
# ---------------------------------------------------------------------------

def _clamp(v, lo, hi, default):
    try:
        return max(lo, min(int(v), hi))
    except (TypeError, ValueError):
        return default


# Headless Chrome's `--window-size` has a hard floor of 500px wide: a request
# for 390x844 is laid out at 500px and the PNG is cropped, so every "phone"
# screenshot would be a desktop layout with its right edge cut off.

# Playwright emulates a device instead (viewport, scale factor, touch, mobile
# UA), so the page lays out at the requested width. The Chrome CLI path stays
# as the fallback for machines without Playwright, clamped and labelled.
_CHROME_MIN_WIDTH = 500
_MOBILE_MAX_WIDTH = 600   # at or below this, emulate a phone (touch + mobile UA)
_MOBILE_DEVICE = "iPhone 13"


# A render whose browser was killed from outside (another project's test
# runner sweeping "orphaned" Playwright browsers by their shared profile name
# sends SIGTERM to this one too) or whose load Chromium aborted on a network
# interface change never looked at the page: it is tried once more.
_RETRYABLE = ("has been closed", "ERR_NETWORK_CHANGED")


def _render_with_playwright(url: str, out: Path, width: int, height: int, wait_ms: int):
    """``_render_once``, tried a second time when the first attempt died for a
    reason outside the page (see ``_RETRYABLE``)."""
    try:
        return _render_once(url, out, width, height, wait_ms)
    except RuntimeError as e:
        if not any(m in str(e) for m in _RETRYABLE):
            raise
        _log.info("preview: render interrupted (%s); trying once more", e)
        return _render_once(url, out, width, height, wait_ms)


def _render_once(url: str, out: Path, width: int, height: int, wait_ms: int):
    """Render with Playwright device emulation. Returns a dict describing the
    render, or None when Playwright (or its browser) is unavailable so the
    caller falls back to the Chrome CLI. Exceptions from a page that will not
    load are re-raised with a short message."""
    try:
        from playwright.sync_api import sync_playwright
    except Exception:  # noqa: BLE001 — optional dependency
        return None
    mobile = width <= _MOBILE_MAX_WIDTH
    try:
        with sync_playwright() as p:
            try:
                browser = p.chromium.launch(headless=True)
            except Exception as e:  # noqa: BLE001 — browser not installed: fall back
                _log.info("preview: playwright chromium unavailable (%s); using Chrome CLI", e)
                return None
            try:
                ctx_opts = {}
                if mobile:
                    ctx_opts.update(p.devices.get(_MOBILE_DEVICE, {}))
                ctx_opts["viewport"] = {"width": width, "height": height}
                ctx_opts.setdefault("device_scale_factor", 2 if mobile else 1)
                ctx = browser.new_context(**ctx_opts)
                page = ctx.new_page()
                page.goto(url, wait_until="load", timeout=30000)
                if wait_ms:
                    page.wait_for_timeout(wait_ms)
                page.screenshot(path=str(out), full_page=False)
                return {"renderer": "playwright", "mobile": mobile,
                        "viewport": {"width": width, "height": height},
                        "device_scale_factor": ctx_opts["device_scale_factor"]}
            finally:
                browser.close()
    except Exception as e:  # noqa: BLE001 — surfaced to the caller as a 500
        raise RuntimeError(str(e).splitlines()[0][:300] if str(e) else "playwright render failed")


@bp.route("/api/preview/render", methods=["POST"])
def render():
    """Headless-render a URL to a PNG the phone can fetch."""
    data = request.get_json(silent=True) or {}
    url = (data.get("url") or "").strip()
    name = (data.get("name") or "Preview").strip()[:80] or "Preview"
    if not (url.startswith("http://") or url.startswith("https://") or url.startswith("data:")):
        return jsonify({"ok": False, "error": "an http(s) or data: URL is required"}), 400
    width = _clamp(data.get("width"), 200, 2000, 1024)
    height = _clamp(data.get("height"), 200, 4000, 1400)
    # How long to let the page's JS/network/animations settle BEFORE capturing.
    # Without this, headless Chrome shoots at the load event and misses anything
    # a single-page app paints afterward (the "VibeNode chrome but empty inside"
    # bug). Caller can raise it for slow/heavy pages. Default 3s; capped at 20s.
    wait_ms = _clamp(data.get("wait_ms"), 0, 20000, 3000)

    _PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
    pid = uuid.uuid4().hex
    out = _PREVIEW_DIR / (pid + ".png")

    try:
        meta = _render_with_playwright(url, out, width, height, wait_ms)
    except RuntimeError as e:
        return jsonify({"ok": False, "error": str(e)}), 500
    if meta is not None:
        if not out.exists() or out.stat().st_size == 0:
            return jsonify({"ok": False, "error": "render produced no image"}), 500
        resp = {"ok": True, "id": pid, "src": "/api/preview/asset/" + pid,
                "file": str(out), "bytes": out.stat().st_size,
                "name": name, "type": "image"}
        resp.update(meta)
        return jsonify(resp)

    chrome = _find_chrome()
    if not chrome:
        return jsonify({"ok": False, "error": "Chrome/Chromium not found on this machine"}), 500
    note = ""
    if width < _CHROME_MIN_WIDTH:
        note = ("width %d clamped to %d: the Chrome CLI cannot lay out narrower windows; "
                "install Playwright (pip install playwright && playwright install chromium) "
                "for real phone-width renders" % (width, _CHROME_MIN_WIDTH))
        width = _CHROME_MIN_WIDTH
    cmd = [
        chrome, "--headless=new", "--disable-gpu", "--hide-scrollbars",
        "--no-first-run", "--no-default-browser-check",
        # Let the SPA actually render before the shot: advance virtual time so
        # timers/fetches/frameworks run, and force a full compositor paint.
        "--virtual-time-budget=%d" % wait_ms,
        "--run-all-compositor-stages-before-draw",
        "--force-device-scale-factor=1",
        # Opaque white base so a transparent/late-painting body isn't a blank frame.
        "--default-background-color=FFFFFFFF",
        "--screenshot=" + str(out), "--window-size=%d,%d" % (width, height), url,
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=45,
                           creationflags=_NO_WINDOW)
    except subprocess.TimeoutExpired:
        return jsonify({"ok": False, "error": "render timed out (45s)"}), 504
    except Exception as e:  # noqa: BLE001
        return jsonify({"ok": False, "error": str(e)[:300]}), 500
    if r.returncode != 0 or not out.exists() or out.stat().st_size == 0:
        return jsonify({"ok": False, "error": (r.stderr or "render failed")[:300]}), 500
    # `file` is the absolute path so the agent can OPEN the PNG and visually verify
    # it captured real content before emitting a preview marker (see mobile preamble).
    resp = {"ok": True, "id": pid, "src": "/api/preview/asset/" + pid,
            "file": str(out), "bytes": out.stat().st_size,
            "name": name, "type": "image", "renderer": "chrome",
            "viewport": {"width": width, "height": height}}
    if note:
        resp["note"] = note
    return jsonify(resp)


@bp.route("/api/preview/asset/<pid>")
def asset(pid):
    """Serve a rendered PNG. Opaque hex id, resolved only inside the previews dir."""
    if not _ID_RE.match(pid or ""):
        abort(404)
    f = _PREVIEW_DIR / (pid + ".png")
    if not f.exists():
        abort(404)
    return send_file(str(f), mimetype="image/png", max_age=0)


# ---------------------------------------------------------------------------
# Thumbnails
# ---------------------------------------------------------------------------

_THUMB_SUFFIX = ".thumb.jpg"
_THUMB_W = 480          # ~2x the widest gallery tile, so it stays sharp on a phone
_THUMB_MAX_ASPECT = 1.4  # crop taller-than-this captures (see _make_thumb)


def _make_thumb(src: Path, dst: Path) -> bool:
    """Write a downscaled JPEG of `src` to `dst`. False if we can't (caller falls back).

    Pillow is NOT in requirements.txt — it's only ever present transitively, so
    this must degrade rather than 500 when the import fails.
    """
    try:
        from PIL import Image
    except Exception:  # noqa: BLE001 — Pillow absent is an expected, handled state
        return False
    try:
        with Image.open(src) as im:
            im = im.convert("RGB")   # renders are opaque; drops any alpha for JPEG
            # A page capture is tall (up to 4000px). Squeezing a whole scroll into
            # a 110px tile is unreadable mush, so keep the top — that's the part
            # that identifies the page. The CSS crops the same way (object-fit:
            # cover + top), this just avoids shipping pixels nobody will see.
            w, h = im.size
            max_h = int(w * _THUMB_MAX_ASPECT)
            if h > max_h:
                im = im.crop((0, 0, w, max_h))
            im.thumbnail((_THUMB_W, int(_THUMB_W * _THUMB_MAX_ASPECT)), Image.LANCZOS)
            im.save(dst, "JPEG", quality=78, optimize=True)
        return True
    except Exception as e:  # noqa: BLE001
        _log.debug("preview thumb failed for %s: %s", src.name, e)
        return False


@bp.route("/api/preview/thumb/<pid>")
def thumb(pid):
    """Serve a small copy of a render, for gallery tiles and in-chat cards.

    WHY THIS EXISTS: the gallery shows real screenshots rather than a synthetic
    placeholder, and the client is a phone on a cellular tailnet. A dozen
    full-size renders (each up to 2000x4000) to paint 110px tiles is the one
    genuine cost of showing real pixels — so downscale once and cache on disk.
    Falls back to the full-size asset if we can't thumbnail: a heavy thumbnail is
    still infinitely more useful than a generic mockup.
    """
    if not _ID_RE.match(pid or ""):
        abort(404)
    src = _PREVIEW_DIR / (pid + ".png")
    if not src.exists():
        abort(404)
    dst = _PREVIEW_DIR / (pid + _THUMB_SUFFIX)
    # Re-render if missing or older than the source (↻ can overwrite a render).
    if not dst.exists() or dst.stat().st_mtime < src.stat().st_mtime:
        if not _make_thumb(src, dst):
            return send_file(str(src), mimetype="image/png", max_age=0)
    # Content is immutable per id, so let the phone cache it.
    return send_file(str(dst), mimetype="image/jpeg", max_age=3600)


# ---------------------------------------------------------------------------
# Proxy — best-effort live-iframe reachability for localhost dev servers
# ---------------------------------------------------------------------------

_ATTR_RE = re.compile(r"""(\b(?:src|href|action|poster)\s*=\s*)(["'])(.*?)\2""", re.IGNORECASE)


def _proxy_url(target: str) -> str:
    return "/api/preview/proxy?u=" + urllib.parse.quote(target, safe="")


def _is_this_machine(url: str) -> bool:
    """True for an http(s) address served by this machine itself.

    What the proxy relays is drawn under this app's own address, so its scripts
    can call this app's routes exactly as the app's own pages do.  That is the
    point for a page this machine serves, which the phone cannot reach any other
    way; a page from anywhere else must never be given that standing, so it is
    not relayed at all.  The host is read the way the request will use it
    (``urlsplit``), so ``http://127.0.0.1@elsewhere.example/`` is elsewhere.  A
    name other than ``localhost`` is refused even when it resolves here: what a
    name resolves to can change between this check and the request."""
    try:
        parts = urllib.parse.urlsplit(url)
        host = (parts.hostname or "").lower()
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not host:
        return False
    if host == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_unspecified      # 0.0.0.0: how dev servers print "every address"


class _LeavesThisMachine(Exception):
    """A page this machine serves redirected to an address somewhere else."""

    def __init__(self, url: str):
        super().__init__(url)
        self.url = url


class _StayOnThisMachine(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only to another page of this machine.  Followed
    anywhere, a local page that redirects would have an outside page relayed
    after all."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _is_this_machine(newurl):
            fp.close()
            raise _LeavesThisMachine(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_StayOnThisMachine)


def _fetch(req, timeout: float = 15):
    return _opener.open(req, timeout=timeout)  # noqa: S310 (this machine's own pages only)


def _rewrite_html(body: str, base: str) -> str:
    """Rewrite the page's own resource URLs so the phone fetches them back
    through the proxy (it cannot reach the machine's localhost directly).
    An address somewhere else is left as written: the phone reaches it without
    help, and the proxy does not relay it (_is_this_machine).  Best-effort:
    handles static markup; JS-injected URLs are out of scope (use
    render/screenshot)."""
    def repl(m):
        pre, q, val = m.group(1), m.group(2), m.group(3)
        if not val or val.startswith(("data:", "mailto:", "#", "javascript:")):
            return m.group(0)
        absolute = urllib.parse.urljoin(base, val)
        if not _is_this_machine(absolute):
            return m.group(0)
        return pre + q + _proxy_url(absolute) + q
    return _ATTR_RE.sub(repl, body)


@bp.route("/api/preview/proxy", methods=["GET", "POST"])
def proxy():
    u = (request.args.get("u") or "").strip()
    if not (u.startswith("http://") or u.startswith("https://")):
        abort(400)
    if not _is_this_machine(u):
        return Response("This preview only opens pages served by this machine.",
                        status=403, mimetype="text/plain")
    try:
        # Forward POSTs (method + body + content type) so proxied pages can
        # submit forms — e.g. an agent-served localhost form the phone fills
        # in.  GET-only here used to 405 any proxied <form method="post">.
        body = request.get_data() if request.method == "POST" else None
        # Say that this is a proxy. The forwarded request leaves from this
        # machine with no trace of who asked for it, so VibeNode's own
        # local-only endpoints (/api/hook/message, /api/notify/approval) took
        # a phone on the tailnet for a script on this machine: `u` only had to
        # point back at them. They refuse a request that carries this header.
        fwd_headers = {
            "User-Agent": "VibeNode-Preview",
            "X-Forwarded-For": (request.headers.get("X-Forwarded-For")
                                or request.remote_addr or "unknown"),
        }
        if body is not None and request.content_type:
            fwd_headers["Content-Type"] = request.content_type
        req = urllib.request.Request(u, data=body, headers=fwd_headers,
                                     method=request.method)
        with _fetch(req) as resp:
            status = resp.status
            ctype = resp.headers.get("Content-Type", "application/octet-stream")
            raw = resp.read()
    except _LeavesThisMachine as e:
        # The browser goes there itself, as that site and nothing more.
        if not e.url.startswith(("http://", "https://")):
            abort(502)
        return redirect(e.url, code=302)
    except urllib.error.HTTPError as e:
        # A non-2xx reply IS the target's response (e.g. a form validation
        # error page) — relay it instead of masking it as a proxy failure.
        status = e.code
        ctype = e.headers.get("Content-Type", "application/octet-stream")
        raw = e.read()
    except Exception as e:  # noqa: BLE001
        # Nothing answers.  Most often a dev server restarting itself after a
        # session edited code (Django, Vite): down for a few seconds.  So the
        # page says it is waiting, asks again every 1.5 s and loads the real
        # page the moment the server answers; it never declares the server
        # gone after one try.  The poll asks this same address and looks for
        # the X-VN-Proxy-Down mark, so a real 5xx from the target still loads.
        import html as _html
        page = ("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
                "<body style='font:15px system-ui,sans-serif;margin:0;display:flex;min-height:100vh;"
                "align-items:center;justify-content:center;background:#141418;color:#ddd'>"
                "<div style='max-width:420px;padding:24px'><b style='font-size:17px'>Waiting for %s</b>"
                "<p style='color:#999;line-height:1.5'>It is not answering right now, usually because it is "
                "restarting after a code change. The page opens by itself as soon as it is back.</p>"
                "<button id=r style='padding:7px 16px;border-radius:8px;border:1px solid #555;background:none;"
                "color:#ddd;font:inherit;cursor:pointer'>Try again</button>"
                "<p style='color:#666;font-size:12px'>%s</p></div>"
                "<script>(function(){var busy=0;function t(){if(busy)return;busy=1;"
                "fetch(location.href,{cache:'no-store'}).then(function(r){busy=0;"
                "if(!r.headers.get('X-VN-Proxy-Down'))location.reload();},function(){busy=0;});}"
                "setInterval(t,1500);document.getElementById('r').onclick=t;})();</script>"
                % (_html.escape(urllib.parse.urlsplit(u).netloc or u), _html.escape(str(e)[:160])))
        resp = Response(page, status=502, mimetype="text/html")
        resp.headers["X-VN-Proxy-Down"] = "1"
        resp.headers["Cache-Control"] = "no-store"
        return resp
    if "text/html" in ctype.lower():
        try:
            html = raw.decode("utf-8", "replace")
            html = _rewrite_html(html, u)
            raw = html.encode("utf-8")
        except Exception:  # noqa: BLE001
            pass
    return Response(raw, status=status, mimetype=ctype.split(";")[0].strip() or "text/html")
