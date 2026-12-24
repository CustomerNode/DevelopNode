"""
ChatGPT bridge routes — a standalone page + API that relays a prompt you type
in VibeNode to your logged-in ChatGPT (via Playwright) and returns the reply.

Endpoints:
    GET  /chatgpt              -> the standalone bridge page
    GET  /api/chatgpt/status   -> {logged_in, busy}
    POST /api/chatgpt/login    -> opens a visible window for manual ChatGPT login (owner only)
    GET  /api/chatgpt/login/view   -> a picture of that window (owner only)
    POST /api/chatgpt/login/input  -> a tap, scroll, typing or a key for it (owner only)
    POST /api/chatgpt/ask      -> {prompt, files?, chat_url?, done_mark?} -> {result} (owner only)
    POST /api/chatgpt/latest   -> {chat_url?, prompt?, done_mark?} -> {result}: reads the
                                  newest answer of a chat, sends nothing (owner only);
                                  with done_mark alone, the chat is the one that message
                                  was sent to

An optional text value sent as null is read as left out.  A closing mark
names one message: a second message with a mark whose first was sent, or may
have been, is refused and the answer says where the first stands.  The record
of sends is kept in a file, so a read by mark alone still finds its chat after
the web server restarts.  It holds the newest 200 sends (an older mark is no
longer known) and is written before a marked message goes: a marked message
is not sent when the record cannot be written or cannot be read, and a read
by mark alone then needs the chat's address.  Both routes refuse when the
page is not on chatgpt.com or shows another chat than the one given, and a
send looks again after the message went: no answer is read from a page that
has left the message's chat.  A send also refuses, before anything is typed,
when the page does not show an account as signed in: a visitor's page has a
message box of its own.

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


def _no_store(resp):
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _bad(error, **extra):
    return _no_store(jsonify({"ok": False, "error": error, **extra})), 400


def _body():
    """The JSON object a request carries, or None when it carries anything
    else (a list, a string, broken JSON), so a wrong body is a 400, never
    a crash."""
    data = request.get_json(silent=True)
    if data is None and not request.get_data():
        return {}
    return data if isinstance(data, dict) else None


def _text(data, key):
    """An optional text value of a request: "" when it is left out or null,
    None when it is anything but text.  A value that is there and is not
    text (false, 0, a list) is a wrong request, never a value left out: read
    as left out, it would switch off the check it was sent for."""
    value = data.get(key)
    if value is None:
        return ""
    return value if isinstance(value, str) else None


@bp.route("/api/chatgpt/status")
@local_only     # it reads the browser profile, starting a browser to do so
def chatgpt_status():
    return _no_store(jsonify(chatgpt_bridge.status()))


@bp.route("/api/chatgpt/login", methods=["POST"])
@local_only     # it opens a browser on this computer
def chatgpt_login():
    return _no_store(jsonify(chatgpt_bridge.open_login()))


@bp.route("/api/chatgpt/login/view")
@local_only
def chatgpt_login_view():
    """A picture of the open login window, so its owner can sign in from
    another device.  204 while the window has nothing drawn yet, 410 once it
    is closed."""
    view = chatgpt_bridge.login_view()
    if not view["open"]:
        return _no_store(jsonify({"ok": False, "open": False})), 410
    # Every action names the window and the picture it was made on.
    resp = Response(view["jpeg"], mimetype="image/jpeg") if view["jpeg"] else Response(status=204)
    resp.headers["X-View-Session"] = view["session"]
    resp.headers["X-View-Id"] = str(view["view"])
    if view["jpeg"]:
        resp.headers["X-View-Size"] = f'{view["w"]}x{view["h"]}'
    return _no_store(resp)


@bp.route("/api/chatgpt/login/input", methods=["POST"])
@local_only
def chatgpt_login_input():
    """One tap, scroll, piece of typing or key for the open login window,
    answered once it was carried out.  The body can hold a password: it is
    passed on and never logged, and the answer is never cached."""
    data = _body()
    if data is None:
        return _bad("The request must be a JSON object.")
    kind, session, view = data.get("type", ""), data.get("session", ""), data.get("view", 0)
    if not isinstance(kind, str) or not isinstance(session, str):
        return _bad("'type' and 'session' must be text.")
    result = chatgpt_bridge.login_input(
        kind, session=session, view=view, x=data.get("x", 0), y=data.get("y", 0),
        dy=data.get("dy", 0), text=data.get("text", ""), key=data.get("key", ""))
    return _no_store(jsonify(result)), (200 if result.get("ok") else 400)


@bp.route("/api/chatgpt/ask", methods=["POST"])
@local_only     # it drives a browser on this computer and attaches its files
def chatgpt_ask():
    data = _body()
    if data is None:
        return _bad("The request must be a JSON object.", result=None, chat_url="")
    prompt = data.get("prompt", "")
    files = data.get("files", [])
    files = [] if files is None else files
    chat_url, done_mark = _text(data, "chat_url"), _text(data, "done_mark")
    if not isinstance(prompt, str):
        return _bad("'prompt' must be a string.", result=None, chat_url="")
    if not isinstance(files, list) or not all(isinstance(f, str) for f in files):
        return _bad("'files' must be a list of file paths.", result=None, chat_url="")
    if chat_url is None:
        return _bad("'chat_url' must be a string.", result=None, chat_url="")
    if done_mark is None:
        return _bad("'done_mark' must be a string.", result=None, chat_url="")
    result = chatgpt_bridge.ask(prompt, files=files, chat_url=chat_url, done_mark=done_mark)
    status_code = 200 if result.get("ok") else 502
    return _no_store(jsonify(result)), status_code


@bp.route("/api/chatgpt/latest", methods=["POST"])
@local_only     # it drives a browser on this computer and returns a chat's text
def chatgpt_latest():
    """The newest answer of one chat, read without sending anything: for an
    answer that was written after the wait for it ran out."""
    data = _body()
    if data is None:
        return _bad("The request must be a JSON object.", result=None, chat_url="")
    chat_url, prompt, done_mark = (_text(data, key) for key in ("chat_url", "prompt", "done_mark"))
    if chat_url is None or prompt is None or done_mark is None:
        return _bad("'chat_url', 'prompt' and 'done_mark' must be strings.",
                    result=None, chat_url="")
    result = chatgpt_bridge.latest(chat_url, prompt=prompt, done_mark=done_mark)
    return _no_store(jsonify(result)), (200 if result.get("ok") else 502)
