"""The Confirm button on a Workflow card (``kanban.js`` ``renderTaskCard`` /
``confirmKanbanComplete``, flagged by ``_unconfirmed_completes`` in
``kanban_api``).

A Complete that other tasks wait on releases them only when the person gave
it (``src/web/task_waits.py``).  A Complete a session gave, or one nobody
recorded, shows a line and a Confirm button on its card; the tap is the
person's confirmation and starts the work waiting on it.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests._browser import launch_chromium
from tests.test_task_waits import PAGE, _move, _row, _starts, _waits, world  # noqa: F401 - fixtures
from tests.test_workflow_queue import PROJECT, _mk, projects_root  # noqa: F401 - fixtures
from web import task_waits as tw

KANBAN_JS = Path(__file__).resolve().parents[1] / "src" / "web" / "static" / "js" / "kanban.js"


def _board(client) -> dict:
    r = client.get(f"/api/kanban/board?project={PROJECT}")
    assert r.status_code == 200, r.get_data(as_text=True)
    return {t["id"]: t for t in r.get_json()["tasks"]}


def _session_complete(client, task_id):
    _move(client, task_id, "validating")
    r = client.post(f"/api/kanban/tasks/{task_id}/ai-status?project={PROJECT}", json={"new_status": "complete"})
    assert r.status_code == 200, r.get_data(as_text=True)


# ── The board says which cards carry the button ────────────────────────────

def test_a_sessions_complete_that_work_waits_on_is_flagged(world):
    app, client, repo = world
    a, b = _mk(client, "Checkout page"), _mk(client, "Payment form")
    _waits(client, a["id"], [b["id"]])
    _session_complete(client, b["id"])
    tasks = _board(client)
    assert tasks[b["id"]]["unconfirmed"] == "session"
    assert "unconfirmed" not in tasks[a["id"]]


def test_a_complete_nobody_recorded_is_flagged_as_unknown(world):
    app, client, repo = world
    a, b = _mk(client, "Checkout page"), _mk(client, "Payment form")
    _waits(client, a["id"], [b["id"]])
    _move(client, b["id"], "complete")                     # the person's Complete...
    data = tw.load(PROJECT)
    data["given"].pop(b["id"])                             # ...whose record is gone
    tw._save(PROJECT, data)
    assert _board(client)[b["id"]]["unconfirmed"] == "unknown"


def test_no_button_where_it_changes_nothing(world):
    app, client, repo = world
    a, b, c = _mk(client, "Checkout page"), _mk(client, "Payment form"), _mk(client, "Logo")
    _waits(client, a["id"], [b["id"]])
    _move(client, b["id"], "complete")                     # the person gave it
    _session_complete(client, c["id"])                     # nothing waits on it
    tasks = _board(client)
    assert "unconfirmed" not in tasks[b["id"]] and "unconfirmed" not in tasks[c["id"]]


def test_confirming_starts_the_waiting_task_once_and_the_flag_goes(world):
    app, client, repo = world
    a, b = _mk(client, "Checkout page"), _mk(client, "Payment form")
    _waits(client, a["id"], [b["id"]])
    _session_complete(client, b["id"])
    assert _starts(app) == 0
    r = client.post(f"/api/queue/tasks/{b['id']}/confirm-complete?project={PROJECT}", headers=PAGE)
    assert r.status_code == 200
    assert _starts(app) == 1
    assert "unconfirmed" not in _board(client)[b["id"]]
    assert _row(client, a["id"])["wait"]["state"] == "started"


# ── The card draws it, and the tap confirms ────────────────────────────────

def _function(src: str, name: str) -> str:
    start = re.search(r"(?:async\s+)?function\s+" + name + r"\s*\(", src).start()
    depth, i = 0, src.index("{", start)
    while True:
        ch = src[i]
        depth += ch == "{"
        depth -= ch == "}"
        i += 1
        if depth == 0:
            return src[start:i]


STUBS = """
const KI = {dots: '', drag: '', bullet: '*'};
const KANBAN_STATUS_COLORS = {}; const KANBAN_STATUS_LABELS = {};
function escHtml(s) { return String(s).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])); }
function _shortDate() { return '5m'; } function resolveVerificationUrl() { return ''; }
function tagColorHash() { return '#888'; }
window.calls = []; window.heads = []; window.toasts = []; window.refreshes = 0;
window.fetch = async (url, init) => { window.calls.push([url, (init || {}).method]);
  window.heads.push((init || {}).headers || {});
  return {ok: !window.fail, json: async () => ({error: 'This task is not Complete.'})}; };
function showToast(m, bad) { window.toasts.push([m, !!bad]); }
function initKanban() { window.refreshes++; }
"""


@pytest.fixture(scope="module")
def page():
    pw = pytest.importorskip("playwright.sync_api")
    src = KANBAN_JS.read_text(encoding="utf-8")
    # The Confirm button's function reads the script's own mark of a person's
    # button (src/web/person_only.py), so that line is loaded with it.
    mark = re.search(r"^const _VN_PERSON = .*;$", src, re.M).group(0)
    code = STUBS + mark + "\n" + _function(src, "renderTaskCard") + "\n" + _function(src, "confirmKanbanComplete")
    with pw.sync_playwright() as p:
        try:
            browser = launch_chromium(p.chromium)
        except Exception as exc:  # pragma: no cover - no browser installed
            pytest.skip(f"no Chromium: {exc}")
        pg = browser.new_page()
        pg.set_content("<div id='board'></div><script>" + code + "</script>")
        yield pg
        browser.close()


def _draw(page, **task):
    t = dict({"id": "t1", "title": "Payment form", "status": "complete"}, **task)
    page.evaluate("t => { window.fail = false; window.calls = []; window.heads = []; window.toasts = [];"
                  " window.refreshes = 0;"
                  " document.getElementById('board').innerHTML = renderTaskCard(t, 0); }", t)


def test_the_card_shows_who_marked_it_and_a_confirm_button(page):
    _draw(page, unconfirmed="session")
    assert page.inner_text(".kanban-card-confirm span") == "A session marked this Complete."
    assert page.inner_text(".kanban-confirm-btn") == "Confirm"
    _draw(page, unconfirmed="unknown")
    assert page.inner_text(".kanban-card-confirm span") == "Nobody recorded who marked this Complete."


def test_no_button_without_the_flag_or_off_complete(page):
    _draw(page)
    assert page.query_selector(".kanban-confirm-btn") is None
    _draw(page, unconfirmed="session", status="remediating")
    assert page.query_selector(".kanban-confirm-btn") is None


def test_the_tap_confirms_removes_the_line_and_redraws(page):
    _draw(page, unconfirmed="session")
    page.click(".kanban-confirm-btn")
    page.wait_for_function("window.refreshes === 1")
    assert page.evaluate("window.calls") == [["/api/queue/tasks/t1/confirm-complete", "POST"]]
    assert page.evaluate("window.heads") == [{"X-VN-Human": "complete"}]      # the page's mark of a person's button
    assert page.query_selector(".kanban-card-confirm") is None
    assert page.evaluate("window.toasts")[0][1] is False


def test_a_refused_tap_keeps_the_button_and_says_why(page):
    _draw(page, unconfirmed="session")
    page.evaluate("window.fail = true")
    page.click(".kanban-confirm-btn")
    page.wait_for_function("window.toasts.length === 1")
    assert page.evaluate("window.toasts") == [["This task is not Complete.", True]]
    assert page.query_selector(".kanban-confirm-btn:not([disabled])") is not None
    assert page.evaluate("window.refreshes") == 0
