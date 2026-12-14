"""A live session whose conversation was moved to another project belongs to
that project everywhere live sessions are filed: the session list, the project
counts, the socket snapshots and the cross-session note all use
``config.state_in_project``."""

import pytest

from web import config

PARENT = "C--Users-test-Documents-Garden"
CHILD = PARENT + "-subprojects-Ledger"
CWD = "C:/Users/test/Documents/Garden"


@pytest.fixture
def root(tmp_path, monkeypatch):
    r = tmp_path / "projects"
    for p in (PARENT, CHILD):
        (r / p).mkdir(parents=True)
    (r / CHILD / "moved.jsonl").write_text('{"type":"user"}\n', encoding="utf-8")
    (r / PARENT / "stays.jsonl").write_text('{"type":"user"}\n', encoding="utf-8")
    monkeypatch.setattr(config, "_CLAUDE_PROJECTS", r)
    return r


def _st(sid):
    return {"session_id": sid, "cwd": CWD, "state": "working"}


def test_rule(root):
    assert not config.state_in_project(_st("moved"), PARENT)
    assert config.state_in_project(_st("stays"), PARENT)
    assert config.state_in_project(_st("brand-new"), PARENT)   # no transcript yet
    assert not config.state_in_project(_st("stays"), CHILD)   # folder is not the child's
    assert config.transcript_elsewhere("moved", PARENT)
    assert not config.transcript_elsewhere("moved", CHILD)


def test_project_counts_leave_out_a_moved_session(root, monkeypatch):
    from web import create_app
    import web.routes.project_api as pa
    monkeypatch.setattr(pa, "_CLAUDE_PROJECTS", root)
    seen = {}
    import web.project_status as ps
    monkeypatch.setattr(ps, "project_counts",
                        lambda enc, mine, d, detail=False: seen.setdefault(enc, [s["session_id"] for s in mine]) and {})
    app = create_app(testing=True)
    app.session_manager.get_all_states.return_value = [_st("moved"), _st("stays")]
    with app.test_client() as c:
        c.get(f"/api/project-status?projects={PARENT}")
    assert seen.get(PARENT) == ["stays"]


def test_cross_session_note_leaves_out_a_moved_session(root, monkeypatch):
    from unittest.mock import MagicMock
    from web import session_awareness as sa
    monkeypatch.setattr(sa, "_get_all_states_cached",
                        lambda dc: [dict(_st("moved"), name="Moved one"), dict(_st("stays"), name="Stays here")])
    note = sa.build_cross_session_context(MagicMock(), PARENT, "someone-else") or ""
    assert "Stays here" in note and "Moved one" not in note
