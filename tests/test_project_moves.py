"""Tests for the record of sessions changing project (src/shared/project_moves.py).

A session can end up listed under two projects: moved by the Move action, or
started again in a folder outside its home project.  Each change is written to
``data/project_moves.jsonl`` with the code path that caused it.
"""

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

from shared import project_moves as pm


def _rows():
    p = Path(pm._LOG)
    if not p.exists():
        return []
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l]


class TestRecord:
    def test_writes_one_line_with_cause(self):
        assert pm.record("s1", "moved", "C--a", "C--b", reason="because")
        rows = _rows()
        assert len(rows) == 1
        r = rows[0]
        assert (r["session_id"], r["kind"], r["from"], r["to"], r["reason"]) == \
            ("s1", "moved", "C--a", "C--b", "because")
        assert r["ts"]
        assert "test_project_moves.py" in r["caller"]

    def test_same_folder_is_not_a_change(self, tmp_path):
        assert not pm.record("s1", "resumed_elsewhere", str(tmp_path),
                             str(tmp_path) + "/")
        assert _rows() == []

    def test_missing_session_or_target_skipped(self):
        assert not pm.record("", "moved", "a", "b")
        assert not pm.record("s1", "moved", "a", "")
        assert _rows() == []

    def test_history_filters_by_session(self):
        pm.record("s1", "moved", "a", "b")
        pm.record("s2", "moved", "a", "b")
        pm.record("s1", "moved", "b", "c")
        assert [r["to"] for r in pm.history("s1")] == ["b", "c"]
        assert len(pm.history()) == 3

    def test_never_raises_when_log_unwritable(self, tmp_path, monkeypatch):
        blocker = tmp_path / "file"
        blocker.write_text("x")
        monkeypatch.setattr(pm, "_LOG", blocker / "sub" / "log.jsonl")
        assert pm.record("s1", "moved", "a", "b") is False


class TestMoveSessionRecords:
    def test_move_writes_a_record(self, tmp_path):
        from web import session_store as ss
        root = tmp_path / "projects"
        (root / "C--src").mkdir(parents=True)
        (root / "C--dst").mkdir(parents=True)
        sid = "aaaa1111-bbbb-2222-cccc-333344445555"
        (root / "C--src" / f"{sid}.jsonl").write_text(
            json.dumps({"sessionId": sid, "type": "user"}) + "\n", encoding="utf-8")
        with patch("web.session_store._sessions_dir",
                   side_effect=lambda p="": root / (p or "C--src")):
            assert ss.move_session(sid, "C--src", "C--dst")["ok"] is True
        rows = _rows()
        assert len(rows) == 1
        assert (rows[0]["kind"], rows[0]["from"], rows[0]["to"]) == \
            ("moved", "C--src", "C--dst")

    def test_failed_move_writes_nothing(self, tmp_path):
        from web import session_store as ss
        root = tmp_path / "projects"
        (root / "C--src").mkdir(parents=True)
        with patch("web.session_store._sessions_dir",
                   side_effect=lambda p="": root / (p or "C--src")):
            assert ss.move_session("missing", "C--src", "C--dst")["ok"] is False
        assert _rows() == []


class TestResumeElsewhereRecords:
    def _sm(self, home):
        from engine.session_manager import SessionManager
        sm = SessionManager.__new__(SessionManager)
        sm._transcript_cwd = MagicMock(return_value=home)
        return sm

    def test_resume_outside_home_records(self, tmp_path):
        home, other = tmp_path / "home", tmp_path / "other"
        home.mkdir()
        other.mkdir()
        sm = self._sm(str(home))
        # Stop start_session right after the record step: the rest of the
        # start path needs a running engine.
        sm._reg = MagicMock()
        sm._reg.load_registry.side_effect = RuntimeError("stop here")
        sm._resolve_id = lambda s: s
        sm._lock = __import__("threading").Lock()
        sm._sessions = {}
        sm._resolve_resume_effort = MagicMock(side_effect=RuntimeError("stop"))
        try:
            sm.start_session("s9", cwd=str(other), resume=True)
        except RuntimeError:
            pass
        rows = _rows()
        assert len(rows) == 1
        assert rows[0]["kind"] == "resumed_elsewhere"
        assert Path(rows[0]["from"]) == home and Path(rows[0]["to"]) == other

    def test_resume_at_home_records_nothing(self, tmp_path):
        home = tmp_path / "home"
        home.mkdir()
        sm = self._sm(str(home))
        sm._reg = MagicMock()
        sm._resolve_id = lambda s: s
        sm._lock = __import__("threading").Lock()
        sm._sessions = {}
        sm._resolve_resume_effort = MagicMock(side_effect=RuntimeError("stop"))
        try:
            sm.start_session("s9", cwd=str(home), resume=True)
        except RuntimeError:
            pass
        assert _rows() == []
