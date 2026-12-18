"""Voice words routes: the list dictation is corrected with, and the person's
own entries in it.  The rules live in src/web/voice_words.py."""

from __future__ import annotations

from flask import Blueprint, jsonify, request

from .. import voice_words as vw

bp = Blueprint("voice_words_api", __name__)


def _body() -> dict:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _listing(**extra) -> dict:
    return {"ok": True, "enabled": vw.enabled(), "entries": vw.entries(), **extra}


def _refused(message: str, status: int = 400):
    return jsonify({"ok": False, "error": message}), status


@bp.route("/api/voice-words", methods=["GET"])
def voice_words_list():
    """The whole list: the person's entries, then the names worked out from
    the project list and the public product names.  ``enabled`` is the
    Preferences switch; the list is returned either way so it can be edited
    while the fixing is off."""
    return jsonify(_listing())


@bp.route("/api/voice-words", methods=["POST"])
def voice_words_add():
    """Save one entry of the person's own: ``{"hear": ..., "write": ...}``."""
    data = _body()
    try:
        entry = vw.add(data.get("hear"), data.get("write"))
    except vw.WordsError as exc:
        return _refused(str(exc))
    except OSError:
        return _refused("The word list could not be saved.", 500)
    return jsonify(_listing(entry=entry))


@bp.route("/api/voice-words", methods=["DELETE"])
def voice_words_remove():
    """Delete the person's entry for a heard form: ``{"hear": ...}`` (or
    ``?hear=``, for a client that cannot send a body with DELETE).
    ``removed`` is false when there was no such entry."""
    hear = _body().get("hear")
    if hear is None:
        hear = request.args.get("hear")
    try:
        removed = vw.remove(hear)
    except vw.WordsError as exc:
        return _refused(str(exc))
    except OSError:
        return _refused("The word list could not be saved.", 500)
    return jsonify(_listing(removed=removed))
