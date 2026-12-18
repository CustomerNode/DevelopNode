"""
ChatGPT bridge routes — a standalone page + API that relays a prompt you type
in VibeNode to your logged-in ChatGPT (via Playwright) and returns the reply.

Endpoints:
    GET  /chatgpt              -> the standalone bridge page
    GET  /api/chatgpt/status   -> {logged_in, busy}
    POST /api/chatgpt/login    -> opens a visible window for manual ChatGPT login
    GET  /api/chatgpt/login/view   -> a picture of that window (owner only)
    POST /api/chatgpt/login/input  -> a tap, typing or a key for it (owner only)
    POST /api/chatgpt/ask      -> {prompt, headless?} -> {result}

All browser work runs in the request thread (Flask is in async_mode='threading',
so Playwright's sync API is safe here) and is serialized by a lock in
``app.chatgpt_bridge``.
"""

import logging

from flask import Blueprint, Response, jsonify, render_template, request

from .. import chatgpt_bridge
from ..mobile_auth import local_only   # the login window takes a password

logger = logging.getLogger(__name__)

bp = Blueprint("chatgpt", __name__)


@bp.route("/chatgpt")
def chatgpt_page():
    return render_template("chatgpt.html")


@bp.route("/api/chatgpt/status")
def chatgpt_status():
    return jsonify(chatgpt_bridge.status())


@bp.route("/api/chatgpt/login", methods=["POST"])
def chatgpt_login():
    return jsonify(chatgpt_bridge.open_login())


@bp.route("/api/chatgpt/login/view")
@local_only
def chatgpt_login_view():
    """A picture of the open login window, so its owner can sign in from
    another device.  204 while the window has nothing drawn yet, 410 once it
    is closed."""
    view = chatgpt_bridge.login_view()
    if not view["open"]:
        return jsonify({"ok": False, "open": False}), 410
    if not view["jpeg"]:
        return Response(status=204)
    resp = Response(view["jpeg"], mimetype="image/jpeg")
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-View-Size"] = f'{view["w"]}x{view["h"]}'
    return resp


@bp.route("/api/chatgpt/login/input", methods=["POST"])
@local_only
def chatgpt_login_input():
    """One tap, some typing or one key for the open login window.  The body
    can hold a password: it is passed on and never logged."""
    data = request.get_json(silent=True) or {}
    result = chatgpt_bridge.login_input(
        data.get("type", ""), x=data.get("x", 0), y=data.get("y", 0),
        text=data.get("text", ""), key=data.get("key", ""))
    return jsonify(result), (200 if result.get("ok") else 400)


@bp.route("/api/chatgpt/ask", methods=["POST"])
def chatgpt_ask():
    data = request.get_json(silent=True) or {}
    prompt = data.get("prompt", "")
    files = data.get("files") or []
    chat_url = data.get("chat_url") or ""
    if not isinstance(files, list):
        return jsonify({"ok": False, "result": None, "chat_url": "",
                        "error": "'files' must be a list of file paths."}), 400
    if chat_url and not isinstance(chat_url, str):
        return jsonify({"ok": False, "result": None, "chat_url": "",
                        "error": "'chat_url' must be a string."}), 400
    result = chatgpt_bridge.ask(prompt, files=files, chat_url=chat_url)
    status_code = 200 if result.get("ok") else 502
    return jsonify(result), status_code
