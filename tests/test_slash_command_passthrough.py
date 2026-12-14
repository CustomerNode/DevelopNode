"""A bare CLI command typed into a session reaches the engine untouched.

The CLI runs ``/compact`` (or ``/clear``, ``/cost``...) only when the whole
message is the command.  The send path wraps messages with a tone note, the
phone's instructions block and a summary template; any of those around a
command turned it into plain text the model had to answer, so ``/compact``
from the phone never compacted anything.
"""

from unittest.mock import MagicMock, patch

import pytest

from web.routes.ws_events import _is_slash_command


@pytest.mark.parametrize("text", ["/compact", "  /compact  ", "/clear", "/cost"])
def test_bare_commands_are_recognised(text):
    assert _is_slash_command(text)


@pytest.mark.parametrize("text", ["", "compact", "/compact now please",
                                  "/compact\nand more", "path /compact"])
def test_other_text_is_not_a_command(text):
    assert not _is_slash_command(text)


def _sent_text(text, tailnet=True):
    from flask import Flask
    from flask_socketio import SocketIO
    from web.routes import ws_events
    from web.routes.ws_events import register_ws_events

    app = Flask(__name__)
    app.config["TESTING"] = True
    socketio = SocketIO(app, async_mode="threading")
    sm = MagicMock()
    sm.get_all_states.return_value = []
    sm.send_message.return_value = {"ok": True}
    app.session_manager = sm
    with patch.object(ws_events, "_is_tailnet_turn", return_value=tailnet), \
         patch("web.pace_5h.is_hit", return_value=None), \
         patch.object(ws_events, "_phoned_session_reply", return_value=False), \
         patch.object(ws_events, "_with_card_template",
                      side_effect=lambda t, *a, **k: t + "\n\nCARD TEMPLATE"):
        register_ws_events(socketio, app)
        client = socketio.test_client(app)
        client.emit("send_message", {"session_id": "s1", "text": text})
        client.disconnect()
    assert sm.send_message.called
    return sm.send_message.call_args[0][1]


def test_phone_compact_is_sent_bare():
    assert _sent_text("/compact") == "/compact"


def test_phone_message_still_gets_the_instructions_block():
    sent = _sent_text("what parts are missing")
    assert sent.startswith("⟦VN-MOBILE⟧")
    assert sent.endswith("CARD TEMPLATE")
    assert "what parts are missing" in sent
