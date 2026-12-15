"""The device named in a message's "Sent from <device> at" stamp."""

import json

import pytest

from web import device_names


@pytest.fixture
def tailnet(monkeypatch, tmp_path):
    monkeypatch.setattr(device_names, "claude_home", lambda: tmp_path)
    monkeypatch.setattr(device_names, "_tailnet_hosts", lambda: {
        "100.0.0.1": "iphone42",
        "100.0.0.2": "ipad7",
        "100.0.0.3": "work-laptop-01",
        "100.0.0.4": "deskbox",
    })
    monkeypatch.setattr(device_names.socket, "gethostname", lambda: "deskbox")
    return tmp_path


def test_phones_and_tablets_read_as_people_say_them(tailnet):
    assert device_names.device_label(True, "100.0.0.1") == "iPhone"
    assert device_names.device_label(True, "100.0.0.2, 127.0.0.1") == "iPad"


def test_user_names_win_over_host_names(tailnet):
    (tailnet / "gui_device_names.json").write_text(json.dumps({"Work-Laptop-01": "Surface Pro"}))
    assert device_names.device_label(True, "100.0.0.3") == "Surface Pro"


def test_other_hosts_get_a_capital(tailnet):
    assert device_names.device_label(True, "100.0.0.3") == "Work-laptop-01"


def test_local_window_is_this_machine(tailnet):
    assert device_names.device_label(False, None) == "Deskbox"


def test_unknown_remote_gives_nothing(tailnet):
    assert device_names.device_label(True, "10.9.9.9") == ""
    assert device_names.device_label(True, None) == ""


def test_strippers_remove_a_two_word_device():
    from engine.handoff_evidence import _SENT_FROM
    text = "hello\n\nSent from Surface Pro at 2026-01-02 08:33 AM (transcribed from voice — x)"
    assert _SENT_FROM.sub("", text) == "hello"
