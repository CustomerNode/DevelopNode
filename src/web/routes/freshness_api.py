"""Is what is running what is on disk: the web server and the page files.

Thin HTTP layer over ``src/web/web_freshness.py``.  Both routes only read: no
command runs here, and the restart itself is asked for by the web server's own
loop, never by a caller of these routes.
"""

from __future__ import annotations

from flask import Blueprint, current_app, jsonify

from .. import web_freshness

bp = Blueprint("freshness_api", __name__)


@bp.route("/api/web/status")
def api_web_status():
    """``{ok, enabled, started_at, stale, files, waiting_on, last_restart_reason}``:
    whether the web server runs the Python on disk, and what an automatic
    restart is waiting on."""
    return jsonify(web_freshness.status())


@bp.route("/api/static-versions")
def api_static_versions():
    """``{ok, boot, now, files: {"js/x.js": mtime, "style.css": mtime, ...}, page}``
    for every script and stylesheet the page loads, in one answer.
    live-assets.js compares ``files`` with the ``?v=`` each file was loaded at
    and ``page`` (templates/index.html) with the version it first saw, so an
    open tab learns of any changed page file with one request."""
    resp = jsonify(web_freshness.static_versions(current_app.static_folder,
                                                 current_app.template_folder))
    resp.headers["Cache-Control"] = "no-store"
    return resp
