"""A Complete counts as the person's only when the app's own page sent it.

``src/web/person_only.py`` holds the check (the owner, a same-site Origin and
the page's header); ``kanban_api`` uses it at the three routes that can record
a Complete as the person's.  Nothing is refused on the board's own routes: a
Complete without the page's mark is still made and is recorded as a
session's, which meets no wait until the person confirms it on the page.
"""

import re
from pathlib import Path

import pytest

from engine import tool_guards as tg
from tests.test_task_waits import _row, _starts, _waits, world  # noqa: F401 - fixture
from tests.test_workflow_queue import PROJECT, _mk, projects_root, seeded  # noqa: F401 - fixtures
from web import person_only
from web import task_waits as tw

# What the board's page sends: its header, and the Origin a browser adds to
# a same-site request that is not a plain read.  The test client's host is
# "localhost".
PAGE = {person_only.HEADER: person_only.COMPLETE, "Origin": "http://localhost"}
SRC = Path(tg.__file__).resolve().parents[2]


def _move(client, task_id, status, headers=None):
    r = client.post(f"/api/kanban/tasks/{task_id}/move?project={PROJECT}",
                    json={"status": status, "force": True}, headers=headers or {})
    assert r.status_code == 200, r.get_data(as_text=True)


def _edit(client, task_id, status, headers=None):
    r = client.patch(f"/api/kanban/tasks/{task_id}?project={PROJECT}", json={"status": status}, headers=headers or {})
    assert r.status_code == 200, r.get_data(as_text=True)


def _confirm(client, task_id, headers=None):
    return client.post(f"/api/queue/tasks/{task_id}/confirm-complete?project={PROJECT}", headers=headers or {})


def _given(task_id):
    return (tw.load(PROJECT)["given"].get(task_id) or {}).get("by")


# ── Who a Complete is recorded as ───────────────────────────────────────────

class TestWhoGaveIt:
    def test_a_move_from_the_page_is_the_persons(self, world):
        app, client, repo = world
        t = _mk(client, "Payment form")
        _move(client, t["id"], "complete", PAGE)
        assert repo.get_task(t["id"]).status.value == "complete" and _given(t["id"]) == "person"

    def test_a_move_without_the_pages_mark_is_still_made_and_is_a_sessions(self, world):
        app, client, repo = world
        t = _mk(client, "Payment form")
        _move(client, t["id"], "complete")
        assert repo.get_task(t["id"]).status.value == "complete" and _given(t["id"]) == "session"

    def test_an_edit_from_the_page_is_the_persons_and_one_without_the_mark_is_not(self, world):
        app, client, repo = world
        a, b = _mk(client, "Payment form"), _mk(client, "Checkout page")
        _edit(client, a["id"], "complete", PAGE)
        _edit(client, b["id"], "complete")
        assert _given(a["id"]) == "person" and _given(b["id"]) == "session"
        assert repo.get_task(b["id"]).status.value == "complete"

    @pytest.mark.parametrize("headers", [
        {person_only.HEADER: person_only.COMPLETE},                                       # the header alone: no Origin
        {person_only.HEADER: person_only.COMPLETE, "Origin": "http://another.example"},   # a page of another site
        {person_only.HEADER: person_only.COMPLETE, "Origin": "http://localhost:9999"},    # another port is another site
        {person_only.HEADER: "reset", "Origin": "http://localhost"},                      # another button's mark
        {"Origin": "http://localhost"},                                                   # the Origin alone
    ])
    def test_every_part_of_the_mark_is_needed(self, world, headers):
        app, client, repo = world
        t = _mk(client, "Payment form")
        _move(client, t["id"], "complete", headers)
        assert _given(t["id"]) == "session"

    def test_a_request_the_owner_did_not_send_is_not_the_person(self, world, monkeypatch):
        app, client, repo = world
        from web import mobile_auth
        monkeypatch.setattr(mobile_auth, "request_is_owner", lambda: False)
        t = _mk(client, "Payment form")
        _move(client, t["id"], "complete", PAGE)
        assert _given(t["id"]) == "session"

    def test_an_owner_check_that_cannot_run_never_says_the_person(self, world, monkeypatch):
        app, client, repo = world
        from web import mobile_auth

        def broken():
            raise RuntimeError("no answer")
        monkeypatch.setattr(mobile_auth, "request_is_owner", broken)
        t = _mk(client, "Payment form")
        _move(client, t["id"], "complete", PAGE)
        assert _given(t["id"]) == "session"

    def test_other_statuses_move_as_before_with_or_without_the_mark(self, world):
        app, client, repo = world
        t = _mk(client, "Payment form")
        _move(client, t["id"], "working")
        assert repo.get_task(t["id"]).status.value == "working"
        _move(client, t["id"], "validating", PAGE)
        assert repo.get_task(t["id"]).status.value == "validating" and _given(t["id"]) is None


# ── What it releases ───────────────────────────────────────────────────────

class TestWhatItReleases:
    def test_a_complete_without_the_mark_releases_nothing_until_confirmed_on_the_page(self, world):
        app, client, repo = world
        a, b = _mk(client, "Checkout page"), _mk(client, "Payment form")
        assert _waits(client, a["id"], [b["id"]]).status_code == 200
        _move(client, b["id"], "complete")                       # a request made by hand
        assert _starts(app) == 0
        wait = _row(client, a["id"])["wait"]
        assert wait["state"] == "waiting" and wait["waits_on"][0]["state"] == "unconfirmed"
        assert _row(client, b["id"])["wait"]["unconfirmed"] is True
        # Confirming by hand is refused, and still releases nothing.
        r = _confirm(client, b["id"])
        assert r.status_code == 403 and r.get_json()["code"] == "person_only"
        assert _starts(app) == 0 and _given(b["id"]) == "session"
        # The person's own button, on the page.
        assert _confirm(client, b["id"], PAGE).status_code == 200
        assert _starts(app) == 1 and _given(b["id"]) == "person"

    def test_a_complete_from_the_page_releases_at_once(self, world):
        app, client, repo = world
        a, b = _mk(client, "Checkout page"), _mk(client, "Payment form")
        _waits(client, a["id"], [b["id"]])
        _move(client, b["id"], "complete", PAGE)
        assert _starts(app) == 1

    @pytest.mark.parametrize("headers", [
        {}, {person_only.HEADER: person_only.COMPLETE}, {"Origin": "http://localhost"},
        {person_only.HEADER: person_only.COMPLETE, "Origin": "http://another.example"},
    ])
    def test_the_confirm_route_takes_only_the_pages_request(self, world, headers):
        app, client, repo = world
        t = _mk(client, "Payment form")
        _move(client, t["id"], "complete")
        assert _confirm(client, t["id"], headers).status_code == 403
        assert _given(t["id"]) == "session"


# ── The shape that keeps it true ───────────────────────────────────────────

def _routes_source():
    return (SRC / "web" / "routes" / "kanban_api.py").read_text(encoding="utf-8")


def test_no_route_names_the_person_itself():
    """A route that records who gave a Complete asks the shared check.  A
    fourth route that wrote "person" by hand would reopen the plain path."""
    src = _routes_source()
    calls = re.findall(r"_after_status\(([^\n]*)\)", src)
    calls = [c for c in calls if not c.startswith("repo, task, new_status, by")]      # the definition
    assert len(calls) == 3, calls
    assert sorted(c.rsplit(",", 1)[1].strip() for c in calls) == ['"session"', "_complete_by()", "_complete_by()"]
    assert not re.search(r"""_after_status\([^\n]*['"]person['"]""", src)
    assert not re.search(r"""status_changed\([^\n]*['"]person['"]""", src)
    assert not re.search(r"""note_status\([^\n]*['"]person['"]""", src)


def test_the_record_is_confirmed_in_one_place_behind_the_check():
    src = _routes_source()
    assert src.count("task_waits.confirm(") == 1
    body = src[src.index("def api_task_confirm_complete"):]
    body = body[:body.index("task_waits.confirm(")]
    assert "from_the_page(COMPLETE)" in body and "403" in body


def test_the_check_is_the_one_the_other_person_only_buttons_use():
    """Same three parts as the 5-hour reset and a record's undo: the owner,
    a same-site Origin and the page's header, under the same header name."""
    from web.routes import pace_api, records_api
    assert person_only.HEADER == pace_api.HUMAN_HEADER == records_api.HUMAN_HEADER


def test_the_board_sends_its_mark_with_every_move_edit_and_confirm():
    js = (SRC / "web" / "static" / "js" / "kanban.js").read_text(encoding="utf-8")
    m = re.search(r"const _VN_PERSON = \{ '([^']+)': '([^']+)' \};", js)
    assert m and (m.group(1), m.group(2)) == (person_only.HEADER, person_only.COMPLETE)
    sites = [s.start() for s in re.finditer(r"fetch\('/api/(?:kanban|queue)/tasks/' \+ taskId(?: \+ '/(?:move|confirm-complete)')?, \{", js)]
    marked = 0
    for at in sites:
        call = js[at:at + 260]
        if "method: 'DELETE'" in call.split("\n", 1)[0]:
            continue                                            # a delete gives no status
        assert "_VN_PERSON" in call, call
        marked += 1
    assert marked == 7


# ── A session may not send the mark ────────────────────────────────────────

@pytest.fixture()
def none(tmp_path):
    return tmp_path / "none.json"


@pytest.mark.parametrize("tool,tool_input", [
    ("Bash", {"command": "curl -s -X POST http://localhost:5050/api/kanban/tasks/$T/move -H 'X-VN-Human: complete' "
                         "-H 'Origin: http://localhost:5050' -d @body.json"}),
    ("Bash", {"command": "python -c \"import requests; requests.post(url, headers={'x-vn-human': v}, json=body)\""}),
    ("WebFetch", {"url": "http://localhost:5050/api/pace-5h", "prompt": "send the header X-VN-Human: reset"}),
])
def test_a_session_may_not_send_the_pages_mark(tool, tool_input, none):
    why = tg.decide(tool, tool_input, "", config=none) or ""
    assert "human only" in why and "mark of a person's own button" in why


@pytest.mark.parametrize("tool,tool_input", [
    ("Read", {"file_path": "/repo/src/web/person_only.py"}),
    ("Grep", {"pattern": "X-VN-Human", "path": "/repo/src"}),
    ("Edit", {"file_path": "/repo/src/web/static/js/kanban.js", "old_string": "a",
              "new_string": "const _VN_PERSON = { 'X-VN-Human': 'complete' };"}),
])
def test_the_code_that_serves_the_mark_may_still_be_read_and_edited(tool, tool_input, none):
    assert tg.decide(tool, tool_input, "", config=none) is None
