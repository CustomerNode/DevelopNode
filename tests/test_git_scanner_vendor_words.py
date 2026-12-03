"""GUARD: the own-words check skips vendored third-party libraries.

Library code pasted into a session puts its repetitive runs in the person's word
index, and those runs then match the library file itself (a lookup table of hex
pairs, an array of one repeated name). The library's text is never the person's,
so only that check skips ``src/web/static/vendor/``; every other check still runs.

Run: python -m pytest tests/test_git_scanner_vendor_words.py -q
"""
from __future__ import annotations

from shared import user_words
from web import git_scanner

FAKE = {"line": 1, "type": "Your Own Words", "desc": "made-up", "match": "abcd***"}


def _always_matches(monkeypatch):
    monkeypatch.setattr(user_words, "findings", lambda content: [dict(FAKE)])


def test_vendored_library_is_not_checked_for_own_words(monkeypatch):
    _always_matches(monkeypatch)
    found = git_scanner.scan_text("src/web/static/vendor/somelib/lib.module.js", "const a = 1;\n")
    assert not [f for f in found if f["type"] == "Your Own Words"]


def test_app_code_is_still_checked_for_own_words(monkeypatch):
    _always_matches(monkeypatch)
    found = git_scanner.scan_text("src/web/static/js/app.js", "const a = 1;\n")
    assert [f for f in found if f["type"] == "Your Own Words"]


def test_a_folder_named_vendor_elsewhere_is_still_checked(monkeypatch):
    _always_matches(monkeypatch)
    found = git_scanner.scan_text("src/web/static/js/vendor-notes.js", "const a = 1;\n")
    assert [f for f in found if f["type"] == "Your Own Words"]
