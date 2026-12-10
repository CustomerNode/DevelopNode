"""Records: what a project's stop add-on wrote elsewhere once a card passed
(src/engine/stop_plugins, RECORDS), shown in the card's Smart Record section.

  GET  /api/records/<sid>?key=<card key>        the records of one card (all the session's without key)
  POST /api/records/<sid>/<rid>/undo            take one record back, through the add-on that wrote it
  POST /api/records/<sid>/<rid>/redo            put it back

Undo and Redo are a person's buttons: taken only from DevelopNode's own page
(a same-site Origin and the header the page sends), never from a session.
"""

from __future__ import annotations

from urllib.parse import urlparse

from flask import Blueprint, jsonify, request

from ..mobile_auth import local_only

bp = Blueprint("records_api", __name__)

HUMAN_HEADER = "X-VN-Human"


def _from_the_page() -> bool:
    if request.headers.get(HUMAN_HEADER) != "record":
        return False
    origin = request.headers.get("Origin") or ""
    return bool(origin) and urlparse(origin).netloc == (request.host or "")


@bp.route("/api/records/<sid>")
@local_only
def records_of(sid):
    from engine import stop_plugins as sp
    key = request.args.get("key")
    return jsonify({"ok": True, "records": sp.records(sid, key)})


@bp.route("/api/records/<sid>/<rid>/<op>", methods=["POST"])
@local_only
def change(sid, rid, op):
    from engine import stop_plugins as sp
    if op not in ("undo", "redo"):
        return jsonify({"error": "op must be undo or redo"}), 404
    if not _from_the_page():
        return jsonify({"error": "Undo and Redo are buttons for a person, on DevelopNode's page."}), 403
    try:
        rec = sp.change_record(sid, rid, redo=(op == "redo"))
    except Exception as e:   # noqa: BLE001 - say why, never a bare 500
        return jsonify({"error": f"Could not {op} it: {e}"}), 502
    if rec is None:
        return jsonify({"error": "No such record in this session."}), 404
    return jsonify({"ok": True, "record": rec})
