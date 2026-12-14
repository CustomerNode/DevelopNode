"""A file sync tool's conflict copy of a transcript is never a session of its own.

When two computers change one transcript at the same time, Syncthing keeps
the losing version as ``<id>.sync-conflict-<date>-<device>.jsonl``. It repeats
the session it came from, so listing it showed the session twice.
"""

import json
from pathlib import Path

import pytest

import web.session_store as ss
import web.sessions as sessions
from shared.paths import is_sync_conflict_copy

SID = "11111111-2222-3333-4444-555555555555"
CONFLICT = f"{SID}.sync-conflict-20260101-120000-ABCDEFG.jsonl"


def _transcript(path: Path, text: str) -> None:
    lines = [
        {"type": "user", "message": {"role": "user", "content": text},
         "timestamp": "2026-01-01T10:00:00Z", "uuid": "u1", "sessionId": SID},
        {"type": "assistant", "message": {"role": "assistant",
                                          "content": [{"type": "text", "text": "ok"}]},
         "timestamp": "2026-01-01T10:00:05Z", "uuid": "a1", "sessionId": SID},
    ]
    path.write_text("".join(json.dumps(l) + "\n" for l in lines), encoding="utf-8")


@pytest.fixture
def proj(tmp_path, monkeypatch):
    d = tmp_path / "proj"
    d.mkdir()
    monkeypatch.setattr(ss, "_sessions_dir", lambda project="": d)
    monkeypatch.setattr(sessions, "_sessions_dir", lambda project="": d)
    return d


def test_names_a_conflict_copy():
    assert is_sync_conflict_copy(CONFLICT)
    assert is_sync_conflict_copy(f"{SID}.jsonl.tracked_files.sync-conflict-20260101-120000-ABCDEFG.json")
    assert not is_sync_conflict_copy(f"{SID}.jsonl")


def test_session_list_shows_the_session_once(proj):
    _transcript(proj / f"{SID}.jsonl", "Plan the trip")
    _transcript(proj / CONFLICT, "Plan the trip")
    ids = [s["id"] for s in sessions.all_sessions(summary_only=True)]
    assert ids == [SID]
    # The copy itself is left on disk untouched.
    assert (proj / CONFLICT).exists()


def test_full_listing_skips_the_copy_too(proj):
    _transcript(proj / f"{SID}.jsonl", "Plan the trip")
    _transcript(proj / CONFLICT, "Plan the trip")
    ids = [s["id"] for s in sessions.all_sessions(summary_only=False)]
    assert ids == [SID]
