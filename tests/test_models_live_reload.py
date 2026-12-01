"""The model picker's list updates without restarting VibeNode.

Three ways a model reaches /api/models, none of which may need a restart:
the Session Engine records every model a session's CLI reports, a session
confirms the model it ran, or someone adds a line to
``src/shared/model_list.json``.  The web server rebuilds its cached list the
moment one of those files changes.
"""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from shared import models


@pytest.fixture()
def model_files(tmp_path, monkeypatch):
    confirmed = tmp_path / "confirmed_models.json"
    listed = tmp_path / "model_list.json"
    listed.write_text(json.dumps({
        "always_offer": [{"id": "claude-opus-9", "name": "Opus 9"}],
        "fallback": [{"id": "claude-haiku-9", "name": "Haiku 9"}],
    }))
    monkeypatch.setattr(models, "CONFIRMED_MODELS_FILE", confirmed)
    monkeypatch.setattr(models, "MODEL_LIST_FILE", listed)
    monkeypatch.setitem(models._list_cache, "stamp", None)
    return SimpleNamespace(confirmed=confirmed, listed=listed)


@pytest.fixture()
def client(model_files):
    from web import create_app
    from web.routes import live_api
    live_api._invalidate_models_cache()
    app = create_app(testing=True)
    with patch("web.routes.live_api._fetch_models_from_anthropic_api", return_value=[]), \
         patch("web.routes.live_api._fetch_current_model_from_cli", return_value=""), \
         patch("web.routes.live_api._MODELS_CACHE_TTL", 10 ** 9):
        live_api._models_cache["ts"] = 10 ** 12   # no background refresh
        yield app.test_client()
    live_api._invalidate_models_cache()


def _ids(client):
    return [m["id"] for m in client.get("/api/models").get_json()]


def _touch_later(path, text):
    """Write and make sure the stamp differs even on a coarse clock."""
    import os
    before = path.stat().st_mtime_ns if path.exists() else 0
    path.write_text(text)
    os.utime(path, ns=(before + 10 ** 9, before + 10 ** 9))


def test_a_model_the_engine_records_appears_on_the_next_request(client, model_files):
    assert "claude-sonnet-9" not in _ids(client)
    # The Session Engine is another process: it writes the file and never
    # touches the web server's cache.
    assert models.record_confirmed_models(["claude-sonnet-9[1m]"])
    assert "claude-sonnet-9" in _ids(client)


def test_an_edit_to_the_model_list_appears_without_a_restart(client, model_files):
    assert "claude-fable-9" not in _ids(client)
    _touch_later(model_files.listed, json.dumps({
        "always_offer": [{"id": "claude-fable-9", "name": "Fable 9"}],
        "fallback": [],
    }))
    assert "claude-fable-9" in _ids(client)


def test_a_broken_edit_keeps_the_last_good_list(client, model_files):
    assert "claude-opus-9" in _ids(client)
    _touch_later(model_files.listed, "{ not json")
    assert "claude-opus-9" in _ids(client)


def test_old_bracketed_entries_are_never_offered(model_files):
    model_files.confirmed.write_text(json.dumps({
        "claude-opus-4-7": "Opus 4.7", "claude-opus-4-7[1m]": "Opus 4.7[1m]"}))
    assert list(models.load_confirmed_models()) == ["claude-opus-4-7"]


def test_the_engine_records_every_model_its_cli_lists(model_files):
    from engine.session_manager import SessionManager
    sm = SessionManager.__new__(SessionManager)
    client = object()
    sm._sdk = MagicMock()
    sm._sdk.supported_models.return_value = [
        {"value": "default", "displayName": "Default"},
        {"value": "opus", "resolvedModel": "claude-opus-10"},
        {"value": "opus[1m]", "resolvedModel": "claude-opus-10[1m]"},
        {"value": "claude-sonnet-10"},
    ]
    info = SimpleNamespace(client=client)
    sm._record_cli_models(info)
    assert set(models.load_confirmed_models()) == {"claude-opus-10", "claude-sonnet-10"}
    # Once per CLI process.
    sm._record_cli_models(info)
    assert sm._sdk.supported_models.call_count == 1
