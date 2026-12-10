"""Continue and Branch: a new session that carries an earlier one's background.

``POST /api/continue/<id>``: the same task in a fresh session; it starts
working at once.  ``POST /api/branch/<id>``: the same background, a new
direction; it waits for the first message.  Both leave the source session
exactly as it was, and nothing written names it.
"""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from shared.transcripts import CARRIED_BACKGROUND_OPEN
from web import session_carry

SRC = "aaaaaaaa-0000-4000-8000-000000000001"


def _line(kind, text, cwd, model="model-x"):
    msg = {"role": kind, "content": text}
    if kind == "assistant":
        msg = {"role": kind, "model": model, "content": [{"type": "text", "text": text}]}
    return json.dumps({"type": kind, "cwd": cwd, "version": "9.9.9", "gitBranch": "main",
                       "sessionId": SRC, "message": msg, "timestamp": "2030-01-01T10:00:00Z"})


@pytest.fixture()
def world(short_tmp):
    """A project folder, its transcript directory and one source session."""
    tmp_path = short_tmp
    from web.config import _encode_cwd
    work = tmp_path / "work" / "app"
    work.mkdir(parents=True)
    project = _encode_cwd(str(work))
    sessions = tmp_path / "projects" / project
    sessions.mkdir(parents=True)
    lines = []
    for i in range(1, 5):
        lines += [_line("user", "ask-%d" % i, str(work)), _line("assistant", "reply-%d" % i, str(work))]
    (sessions / (SRC + ".jsonl")).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"work": work, "project": project, "sessions": sessions}


@pytest.fixture()
def client(world):
    from web import create_app
    app = create_app(testing=True)
    app.session_manager.start_session.return_value = {"ok": True}
    api = "web.routes.sessions_api."
    with patch(api + "_sessions_dir", return_value=world["sessions"]), \
         patch(api + "_resolve_remapped_id", return_value=None), \
         patch(api + "_load_names", return_value={SRC: "Report work"}), \
         patch(api + "_save_auto_name") as save_name, \
         patch(api + "_record_session_access"), \
         patch("shared.freeform.capture", return_value=True) as capture, \
         patch("shared.freeform.config_default", return_value=True), \
         patch("shared.freeform.emergency_disabled", return_value=False):
        c = app.test_client()
        c.sm = app.session_manager
        c.save_name = save_name
        c.capture = capture
        yield c


def _post(client, world, mode, sid=SRC):
    return client.post("/api/%s/%s?project=%s" % (mode, sid, world["project"]))


def _seed(world, new_id):
    lines = (world["sessions"] / (new_id + ".jsonl")).read_text(encoding="utf-8").splitlines()
    return [json.loads(x) for x in lines if x.strip()]


@pytest.mark.parametrize("mode", ["continue", "branch"])
def test_the_new_session_opens_with_the_carried_background(client, world, mode):
    resp = _post(client, world, mode)
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["ok"] is True and data["new_id"] != SRC
    seed = _seed(world, data["new_id"])
    assert len(seed) == 1
    entry = seed[0]
    assert entry["type"] == "user" and entry["sessionId"] == data["new_id"]
    assert entry["cwd"] == str(world["work"])
    text = entry["message"]["content"]
    assert text.startswith(CARRIED_BACKGROUND_OPEN)
    # The last three exchanges, and the first request because there is no summary.
    for part in ("ask-2", "reply-2", "ask-3", "ask-4", "reply-4", "ask-1"):
        assert part in text
    assert "reply-1" not in text


@pytest.mark.parametrize("mode", ["continue", "branch"])
def test_the_source_session_is_untouched_and_never_named(client, world, mode):
    src = world["sessions"] / (SRC + ".jsonl")
    before = src.read_bytes()
    stat = src.stat().st_mtime_ns
    data = _post(client, world, mode).get_json()
    assert src.read_bytes() == before and src.stat().st_mtime_ns == stat
    assert SRC not in (world["sessions"] / (data["new_id"] + ".jsonl")).read_text(encoding="utf-8")
    assert SRC not in json.dumps(data)
    # Only the source and the new transcript: no link or side file is written.
    assert sorted(p.name for p in world["sessions"].iterdir()) == sorted(
        [SRC + ".jsonl", data["new_id"] + ".jsonl"])


def test_continue_starts_working_at_once_in_the_same_folder(client, world):
    data = _post(client, world, "continue").get_json()
    assert data["started"] is True
    client.sm.start_session.assert_called_once()
    kw = client.sm.start_session.call_args.kwargs
    assert kw["session_id"] == data["new_id"]
    assert kw["resume"] is True                       # the CLI replays the background
    assert kw["prompt"] == session_carry.CONTINUE_PROMPT
    assert kw["cwd"] == str(world["work"])
    assert kw["model"] == "model-x"                   # the model the source last ran on


def test_continue_keeps_the_name_as_an_automatic_one(client, world):
    data = _post(client, world, "continue").get_json()
    assert data["title"] == "Report work (continued)"
    client.save_name.assert_called_once_with(data["new_id"], "Report work (continued)",
                                             project=world["project"])


def test_continuing_a_continued_session_does_not_stack_the_suffix(client, world):
    with patch("web.routes.sessions_api._load_names", return_value={SRC: "Report work (continued)"}):
        data = _post(client, world, "continue").get_json()
    assert data["title"] == "Report work (continued)"


def test_branch_waits_for_the_first_message(client, world):
    data = _post(client, world, "branch").get_json()
    assert data["started"] is False and data["title"] == ""
    client.sm.start_session.assert_not_called()
    client.save_name.assert_not_called()             # named from its own first message
    text = _seed(world, data["new_id"])[0]["message"]["content"]
    assert "wait for it" in text


@pytest.mark.parametrize("mode", ["continue", "branch"])
def test_the_new_session_takes_the_freeform_default(client, world, mode):
    data = _post(client, world, mode).get_json()
    client.capture.assert_called_once_with(data["new_id"], True, "default")


def test_a_continue_that_cannot_start_still_leaves_a_usable_session(client, world):
    client.sm.start_session.return_value = {"ok": False, "error": "engine away"}
    data = _post(client, world, "continue").get_json()
    assert data["ok"] is True and data["started"] is False
    assert data["start_error"] == "engine away"
    assert (world["sessions"] / (data["new_id"] + ".jsonl")).exists()


@pytest.mark.parametrize("mode", ["continue", "branch"])
def test_a_missing_session_is_404(client, world, mode):
    assert _post(client, world, mode, sid="ghost").status_code == 404


@pytest.mark.parametrize("mode", ["continue", "branch"])
def test_a_session_with_nothing_typed_is_refused_and_writes_nothing(client, world, mode):
    (world["sessions"] / (SRC + ".jsonl")).write_text(
        _line("assistant", "hello", str(world["work"])) + "\n", encoding="utf-8")
    resp = _post(client, world, mode)
    assert resp.status_code == 409
    assert len(list(world["sessions"].iterdir())) == 1
    client.sm.start_session.assert_not_called()


@pytest.mark.parametrize("mode", ["continue", "branch"])
def test_a_project_whose_folder_is_gone_is_refused(client, world, mode):
    with patch("web.session_carry.home_folder", return_value=""):
        resp = _post(client, world, mode)
    assert resp.status_code == 409
    assert len(list(world["sessions"].iterdir())) == 1


def test_the_listing_never_shows_the_background_as_a_preview_or_title(client, world):
    from web.sessions import load_session, load_session_summary
    data = _post(client, world, "branch").get_json()
    path = world["sessions"] / (data["new_id"] + ".jsonl")
    with patch("web.sessions._load_names", return_value={}), \
         patch("web.sessions._load_names_cached", return_value={}):
        summary = load_session_summary(path)
        full = load_session(path)
    for row in (summary, full):
        assert row["display_title"] == "New Session"
        assert "Background carried" not in row["preview"]
    assert full["messages"] == []


def test_the_namer_is_not_offered_the_background(client, world):
    from web.titling import collect_title_messages
    data = _post(client, world, "branch").get_json()
    path = world["sessions"] / (data["new_id"] + ".jsonl")
    with open(path, "a", encoding="utf-8") as f:
        f.write(_line("user", "draw the chart in green", str(world["work"])) + "\n")
    offered = json.dumps(collect_title_messages(path))
    assert "draw the chart in green" in offered
    assert "Background carried" not in offered and "ask-4" not in offered


def test_every_timeline_reader_keeps_the_background_out_of_the_chat(client, world):
    from web.routes.ws_events import _parse_raw_line
    data = _post(client, world, "continue").get_json()
    raw = (world["sessions"] / (data["new_id"] + ".jsonl")).read_text(encoding="utf-8").splitlines()[0]
    rows = _parse_raw_line(raw) or []
    rows = rows if isinstance(rows, list) else [rows]
    assert rows, "the entry is read, as a system row"
    for row in rows:
        assert row.get("kind") != "user"
        assert "ask-4" not in json.dumps(row)
