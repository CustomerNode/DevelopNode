"""Marking a Workflow task Complete is a button only a person presses.

Complete is the one status only a person gives, and a task that waits on
another starts when that one is marked Complete.  The board's own move, edit
and bulk routes record a Complete as the person's, so a session that called
them by hand was counted as the person.  The tool guard refuses such a call
before it runs.  A session's own status route stays open: a Complete given
there meets no wait until the person confirms it.  Ids and commands below are
made up.
"""

import pytest

from engine import tool_guards as tg

BASE = "http://localhost:5050"
TASK = BASE + "/api/kanban/tasks/t-41"
QUEUE = BASE + "/api/queue/tasks/t-41"


def _bash(cmd):
    return ("Bash", {"command": cmd})


REFUSED = [
    # the board's own move, to Complete
    _bash("curl -s -X POST " + TASK + "/move -H 'Content-Type: application/json' -d '{\"status\":\"complete\"}'"),
    _bash("curl -s -X POST " + TASK + "/move -d \"{\\\"status\\\": \\\"complete\\\", \\\"force\\\": true}\""),
    _bash("python -c \"import requests; requests.post('" + TASK + "/move', json={'status': 'complete'})\""),
    _bash("curl -s -X POST $BASE/api/kanban/tasks/$ID/move -d status=complete"),
    # an edit of the task that sets the status
    _bash("curl -s -X PATCH " + TASK + " -d '{\"status\": \"Complete\"}'"),
    _bash("curl -s -XPATCH " + TASK + " -d '{\"status\":\"complete\"}'"),
    _bash("python -c \"import requests; requests.patch('" + TASK + "', json={'status': 'complete', 'title': 'x'})\""),
    # every part of a task at once
    _bash("curl -s -X POST " + TASK + "/bulk -d '{\"action\":\"complete_all\"}'"),
    # confirming a Complete a session gave
    _bash("curl -s -X POST " + QUEUE + "/confirm-complete"),
    # any tool that can send a request, not only the shell
    ("WebFetch", {"url": QUEUE + "/confirm-complete", "prompt": "post it"}),
    ("mcp__browser__javascript_tool", {"text": "fetch('/api/kanban/tasks/' + id + '/move', {method: 'POST', "
                                               "body: JSON.stringify({status: 'complete'})})"}),
]

ALLOWED = [
    # the session's own status route: its Complete waits for the person
    _bash("curl -s -X POST " + TASK + "/ai-status -d '{\"new_status\":\"complete\"}'"),
    # the board's routes for anything but Complete
    _bash("curl -s -X POST " + TASK + "/move -d '{\"status\":\"validating\"}'"),
    _bash("curl -s -X POST " + TASK + "/move -d '{\"status\":\"working\",\"old_status\":\"complete\"}'"),
    _bash("curl -s -X PATCH " + TASK + " -d '{\"title\":\"Complete the checkout page\"}'"),
    _bash("curl -s -X POST " + TASK + "/bulk -d '{\"action\":\"reset_all\"}'"),
    # reading a task and checking what it says
    _bash("curl -s " + TASK + " | python -c \"import json,sys; print(json.load(sys.stdin)['status'] == 'complete')\""),
    _bash("curl -s " + BASE + "/api/kanban/tasks/t-41/history"),
    # "dispatch" is not the edit method
    _bash("curl -s " + TASK + " | python dispatch_check.py --expect 'status: complete'"),
    # setting what a task waits on is not marking it Complete
    _bash("curl -s -X POST " + QUEUE + "/waits -d '{\"waits_on\":[\"t-40\"]}'"),
    # words alone, with no call
    _bash("grep -rn 'confirm-complete' src tests"),
    _bash("echo the dispatch step is complete; its status: complete"),
    # the code that serves the buttons may be read and edited
    ("Read", {"file_path": "/repo/src/web/routes/kanban_api.py"}),
    ("Grep", {"pattern": "api/queue/tasks/<task_id>/confirm-complete", "path": "src"}),
    ("Edit", {"file_path": "/repo/tests/test_x.py", "old_string": "a",
              "new_string": "client.post('/api/kanban/tasks/t-41/move', json={'status': 'complete'})"}),
    ("Write", {"file_path": "/repo/tests/test_y.py",
               "content": "client.post('/api/queue/tasks/t-41/confirm-complete')"}),
]


@pytest.fixture
def none(tmp_path):
    return tmp_path / "no-guards.json"


@pytest.mark.parametrize("tool,tool_input", REFUSED)
def test_a_session_may_not_mark_a_task_complete(tool, tool_input, none):
    why = tg.decide(tool, tool_input, "", config=none) or ""
    assert "human only" in why and "Marking a Workflow task Complete" in why


@pytest.mark.parametrize("tool,tool_input", ALLOWED)
def test_everything_else_still_goes_through(tool, tool_input, none):
    assert tg.decide(tool, tool_input, "", config=none) is None


def test_the_record_of_who_gave_a_complete_is_not_a_sessions_to_change(none):
    record = (tg.ROOT / "data" / "task_waits" / "board-1.json").as_posix()
    why = tg.decide("Bash", {"command": "python fix.py " + record}, "", config=none) or ""
    assert "human only" in why and "record of who marked a task Complete" in why
    assert "human only" in (tg.decide("Write", {"file_path": record, "content": "{}"}, "", config=none) or "")
    # Reading it is fine, and so is another project's folder of the same name.
    assert tg.decide("Read", {"file_path": record}, "", config=none) is None
    assert tg.decide("Bash", {"command": "ls /somewhere/else/data/task_waits/"}, "", config=none) is None


def test_the_record_guarded_is_the_one_the_rules_write():
    from web import task_waits
    from shared.paths import DATA_DIR
    assert (tg.ROOT / "data").resolve() == DATA_DIR.resolve()
    assert task_waits._DIR.name == "task_waits"


def test_the_refusal_is_a_hook_denial(none):
    why = tg.decide(*REFUSED[0], "", config=none)
    out = tg.hook_output(why)
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "a session may not press it" in out["hookSpecificOutput"]["permissionDecisionReason"]


def test_the_routes_the_guard_names_are_the_boards_own():
    # The guard reads a call's text, so it must name the routes as the web
    # server serves them.  A renamed route fails here, not unseen in use.
    from pathlib import Path
    src = (Path(tg.__file__).resolve().parents[2] / "web" / "routes" / "kanban_api.py").read_text(encoding="utf-8")
    for route in ('"/api/kanban/tasks/<task_id>/move"', '"/api/kanban/tasks/<task_id>/bulk"',
                  '"/api/kanban/tasks/<task_id>/ai-status"', '"/api/queue/tasks/<task_id>/confirm-complete"',
                  '"/api/kanban/tasks/<task_id>", methods=["PATCH"]'):
        assert route in src, route
    assert '"complete_all"' in src and 'data.get("new_status"' in src
