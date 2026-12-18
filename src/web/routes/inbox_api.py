"""The cross-project "Needs you" queue and the brief, as data.

``GET /api/needs-you``    every session waiting on the person, in every project
``GET /api/brief``        what finished, what needs the person, what is working
``POST /api/brief/seen``  remember that this device opened the brief

The rules live in src/web/needs_you.py and src/web/morning_brief.py.  The
routes only read, except ``/api/brief/seen``, which writes one time per
device into ``data/brief_seen.json``.
"""

from __future__ import annotations

import logging

from flask import Blueprint, current_app, jsonify, request

from .. import morning_brief, needs_you

bp = Blueprint("inbox_api", __name__)
log = logging.getLogger(__name__)

_LIMIT_MAX = 500


def _session_manager():
    return getattr(current_app, "session_manager", None)


def _bad(message: str):
    return jsonify({"ok": False, "error": message}), 400


def _device() -> str:
    """The device a request comes from, named the way the "Sent from" stamp
    names it (src/web/device_names.py through the chat's own helper), unless
    the caller names itself with ``device`` (query or JSON body)."""
    given = request.args.get("device")
    if given is None and request.method == "POST":
        given = (request.get_json(silent=True) or {}).get("device")
    key = morning_brief.device_key(given)
    if key:
        return key
    try:
        from .ws_events import _sender_device
        return morning_brief.device_key(_sender_device({})) or "PC"
    except Exception:
        return "PC"


@bp.route("/api/needs-you")
def api_needs_you():
    """Every session waiting on the person, in every project, longest wait
    first.

    ``?project=<encoded id>`` keeps one project's items; ``?limit=<n>`` keeps
    the first *n*.  ``total`` counts the items that matched before the limit;
    ``by_project`` (by name) and ``by_project_id`` (by encoded id, since two
    projects can share a name) always count the whole queue."""
    project = request.args.get("project", "")
    if "/" in project or "\\" in project or ".." in project:
        return _bad("Invalid project")
    limit = None
    raw = request.args.get("limit")
    if raw not in (None, ""):
        try:
            limit = int(raw)
        except ValueError:
            return _bad("limit must be a whole number")
        if limit < 0:
            return _bad("limit must be 0 or more")
        limit = min(limit, _LIMIT_MAX)

    items = needs_you.queue(_session_manager())
    by_id: dict = {}
    for it in items:
        by_id[it["project"]] = by_id.get(it["project"], 0) + 1
    by_name = needs_you.by_project(items)
    if project:
        items = [it for it in items if it["project"] == project]
    total = len(items)
    if limit is not None:
        items = items[:limit]
    return jsonify({"ok": True, "items": items, "total": total,
                    "by_project": by_name, "by_project_id": by_id})


@bp.route("/api/brief")
def api_brief():
    """The brief for a window of time ending now.

    The window starts at ``?since=<epoch seconds>``, else ``?hours=<n>`` ago,
    else when this device last opened the brief (``POST /api/brief/seen``),
    else 16 hours ago.  It never reaches back more than 14 days.  Reading the
    brief records nothing.  ``last_seen`` and ``previous_seen`` are this
    device's last two recorded opens, when known."""
    since = None
    hours = morning_brief.DEFAULT_HOURS
    raw_since = request.args.get("since")
    raw_hours = request.args.get("hours")
    device = _device()
    seen = morning_brief.last_seen(device)
    if raw_since not in (None, ""):
        try:
            since = float(raw_since)
        except ValueError:
            return _bad("since must be a time in epoch seconds")
        if since != since or since in (float("inf"), float("-inf")):
            return _bad("since must be a time in epoch seconds")
    elif raw_hours not in (None, ""):
        try:
            hours = float(raw_hours)
        except ValueError:
            return _bad("hours must be a number")
        if not (0 < hours < float("inf")):
            return _bad("hours must be more than 0")
    elif seen.get("seen"):
        since = seen["seen"]

    brief = morning_brief.build(since=since, hours=hours, session_manager=_session_manager())
    out = {"ok": True, "device": device}
    if seen.get("seen"):
        out["last_seen"] = seen["seen"]
    if seen.get("previous"):
        out["previous_seen"] = seen["previous"]
    out.update(brief)
    return jsonify(out)


@bp.route("/api/brief/seen", methods=["POST"])
def api_brief_seen():
    """Record that this device opened the brief now, so its next brief can
    start here.  Returns the time recorded and the one before it."""
    device = _device()
    entry = morning_brief.mark_seen(device)
    if not entry:
        return jsonify({"ok": False, "error": "The open could not be recorded"}), 500
    out = {"ok": True, "device": device, "seen": entry["seen"]}
    if entry.get("previous"):
        out["previous"] = entry["previous"]
    return jsonify(out)
