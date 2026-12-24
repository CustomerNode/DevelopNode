"""Durable Jobs: the needs-person push and the two buttons.

Only ``needs_person`` and ``failed`` surface, and they surface the way a
stalled session does: a push to every open tab, a card with the reason and
two buttons, Relaunch and Leave it (src/web/static/js/jobs.js, wired in socket.js).
Acceptance test 3's client half (the push arrives and shows), and test 7's
card half (a percentage on the card).

The page is the real stylesheet, the real ``utils.js`` (the float stack),
``notify.js`` and ``jobs.js``; the ``job_needs_person`` handler is cut from
the real ``socket.js`` and run against a fake socket; ``fetch`` is stubbed.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tests._browser import shared_browser_scope

# Every test builds its own page, so a parallel run may split this file
# across workers (see tests/_xdist_schedule.py).
XDIST_SPLITTABLE = True

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "src" / "web" / "static"

PAYLOAD = {
    "job_id": "final-rebuild-waiter", "name": "final rebuild waiter", "state": "needs_person",
    "reason": "stopped past an irreversible step ('rebuild launched on builder' matched); not relaunched",
    "progress": {"n": 90000, "m": 143719, "pct": 62.6, "text": "cells 90000/143719"},
    "session_id": "sess-1", "project": "AcmeBoard",
}


def _socket_handlers() -> str:
    src = (STATIC / "js" / "socket.js").read_text(encoding="utf-8")
    m = re.search(r"socket\.on\('job_needs_person'.*?\n\}\);\nsocket\.on\('job_registry_error'.*?\n\}\);\n", src, re.S)
    assert m, "the job handlers are gone from socket.js"
    return m.group(0)


def _page_html() -> str:
    style = (STATIC / "style.css").read_text(encoding="utf-8")
    utils = (STATIC / "js" / "utils.js").read_text(encoding="utf-8")
    notify = (STATIC / "js" / "notify.js").read_text(encoding="utf-8")
    jobs = (STATIC / "js" / "jobs.js").read_text(encoding="utf-8")
    return f"""<!doctype html>
<html data-theme="dark"><head><meta charset="utf-8"><style>{style}</style></head><body>
<div class="layout"><div class="main"><div class="live-panel" id="live-panel">
  <div class="conversation live-log" id="live-log" style="height:300px"></div>
  <div class="live-input-bar" id="live-input-bar">
    <textarea id="live-input-ta" class="live-textarea" rows="2"></textarea>
    <div class="live-bar-row"><button class="live-send-btn" id="live-send-btn">Send</button></div>
  </div>
</div></div></div>
<div class="toast" id="toast"></div>
<div id="pm-overlay"></div>
<script>
  window.__posts = [];
  window.__gets = [];
  window.__session = {{ ok: true, project_name: 'AcmeBoard',
                        session: {{ session_id: 'sess-1', project: '-home-dev-AcmeBoard', title: 'Board import' }} }};
  window.__opened = [];
  function setProject(p) {{ window.__opened.push(['project', p]); window.__active = p; return Promise.resolve(); }}
  function setViewMode(v) {{ window.__opened.push(['view', v]); }}
  function openInGUI(id) {{ window.__opened.push(['open', id]); }}
  window.fetch = function (url, opts) {{
    var method = (opts && opts.method) || 'GET';
    (method === 'GET' ? window.__gets : window.__posts).push([url, method]);
    var body = url.slice(-8) === '/session' ? window.__session
      : {{ ok: true, job: window.__job || {{ id: 'x' }}, jobs: window.__jobs || [], tail: 'line one\\nline two', path: 'C:/log' }};
    return Promise.resolve({{ status: 200, ok: true, json: function () {{ return Promise.resolve(body); }} }});
  }};
  var handlers = {{}};
  var socket = {{ on: function (ev, fn) {{ handlers[ev] = fn; }} }};
  function _closePm() {{ document.getElementById('pm-overlay').classList.remove('show'); }}
</script>
<script>{utils}</script>
<script>{notify}</script>
<script>{jobs}</script>
<script>{_socket_handlers()}</script>
</body></html>"""


@pytest.fixture(scope="module")
def browser():
    # This worker's shared browser (tests/_browser.py); contexts this file
    # opens are closed when it is done.
    with shared_browser_scope() as b:
        yield b


@pytest.fixture
def page(browser):
    pg = browser.new_page(viewport={"width": 1100, "height": 800})
    pg.set_content(_page_html())
    yield pg
    pg.close()


def test_the_push_shows_a_card_with_reason_progress_and_two_buttons(page):
    page.evaluate("(d) => handlers['job_needs_person'](d)", PAYLOAD)
    page.wait_for_selector(".vn-job-toast.show")
    card = page.locator(".vn-job-toast")
    assert card.count() == 1
    assert "final rebuild waiter" in card.locator(".vn-job-toast-title").text_content()
    assert "rebuild launched on builder" in card.locator(".vn-job-toast-reason").text_content()
    assert card.locator(".vn-job-toast-pct").text_content() == "63%"
    # Where it came from: the project and the session that launched it.
    page.wait_for_selector(".vn-job-open:not([hidden])")
    assert card.locator(".vn-job-toast-where").text_content() == "AcmeBoard · Board import"
    buttons = [b.strip() for b in card.locator("button").all_text_contents()]
    assert buttons == ["Open session", "Relaunch", "Leave it"]
    # It asks for attention the way a stalled session does (chime + flash).
    assert "attention:job:final-rebuild-waiter" in page.evaluate("() => VNNotify.state().attention")
    # It sits in the float stack above the composer, not over it.
    bar_top = page.evaluate("() => document.getElementById('live-input-bar').getBoundingClientRect().top")
    card_bottom = page.evaluate("() => document.querySelector('.vn-job-toast').getBoundingClientRect().bottom")
    assert card_bottom <= bar_top


def test_relaunch_posts_relaunch_and_leave_posts_leave(page):
    page.evaluate("(d) => handlers['job_needs_person'](d)", PAYLOAD)
    page.wait_for_selector(".vn-job-toast.show")
    page.click(".vn-job-relaunch")
    page.wait_for_function("() => !document.querySelector('.vn-job-toast')")
    assert page.evaluate("() => window.__posts") == [["/api/jobs/final-rebuild-waiter/relaunch", "POST"]]
    assert "Relaunched" in page.evaluate("() => document.getElementById('toast').textContent")

    page.evaluate("() => { window.__posts = []; }")
    page.evaluate("(d) => handlers['job_needs_person'](d)", dict(PAYLOAD, job_id="auth", name="indexing read",
                                                                  state="failed", reason="launch failed: no python",
                                                                  progress=None))
    page.wait_for_selector(".vn-job-toast.show")
    assert page.locator(".vn-job-toast-title").text_content().startswith("Job failed:")
    assert page.locator(".vn-job-toast-pct").count() == 0
    page.click(".vn-job-leave")
    page.wait_for_function("() => !document.querySelector('.vn-job-toast')")
    assert page.evaluate("() => window.__posts") == [["/api/jobs/auth/leave", "POST"]]


def test_open_session_switches_to_its_project_and_opens_it(page):
    page.evaluate("(d) => handlers['job_needs_person'](d)", PAYLOAD)
    page.wait_for_selector(".vn-job-open:not([hidden])")
    page.click(".vn-job-open")
    page.wait_for_function("() => window.__opened.length === 3")
    assert page.evaluate("() => window.__opened") == [
        ["project", "-home-dev-AcmeBoard"], ["view", "sessions"], ["open", "sess-1"]]
    assert ["/api/jobs/final-rebuild-waiter/session", "GET"] in page.evaluate("() => window.__gets")
    # Opening it does not answer the job: Relaunch and Leave it stay.
    assert page.locator(".vn-job-toast").count() == 1


def test_a_notice_that_carries_its_session_needs_no_lookup(page):
    page.evaluate("(d) => handlers['job_needs_person'](d)", dict(PAYLOAD, session={
        "session_id": "sess-7", "project": "-home-dev-AcmeBoard", "title": "Pushed import"}))
    page.wait_for_selector(".vn-job-open:not([hidden])")
    assert page.locator(".vn-job-toast-where").text_content() == "AcmeBoard · Pushed import"
    assert page.evaluate("() => window.__gets") == []


def test_a_job_whose_session_is_unknown_shows_no_open_button(page):
    page.evaluate("() => { window.__session = { ok: true, session: null, project_name: 'AcmeBoard' }; }")
    page.evaluate("(d) => handlers['job_needs_person'](d)", PAYLOAD)
    page.wait_for_selector(".vn-job-toast.show")
    page.wait_for_function("() => window.__gets.length >= 1")
    page.wait_for_timeout(50)
    assert page.locator(".vn-job-open").is_hidden()
    assert page.locator(".vn-job-toast-where").text_content() == "AcmeBoard"


def test_a_notice_an_older_copy_drew_is_drawn_again_with_project_and_session(page):
    # A tab open across an update: the notice on screen came from the old
    # file, with no project or session line.  Loading the new file redraws it.
    page.evaluate("""() => {
      window.__job = { id: 'final-rebuild-waiter', name: 'final rebuild waiter', state: 'failed',
                       reason: 'stopped and marked non-resumable', project: 'AcmeBoard', acknowledged: false };
      var old = document.createElement('div');
      old.className = 'vn-job-toast show';
      old.setAttribute('data-job-id', 'final-rebuild-waiter');
      old.textContent = 'Job failed: final rebuild waiter';
      document.body.appendChild(old);
      VNJobs.upgradeCards();
    }""")
    page.wait_for_selector(".vn-job-open:not([hidden])")
    assert page.locator(".vn-job-toast").count() == 1
    assert page.locator(".vn-job-toast-where").text_content() == "AcmeBoard · Board import"


def test_an_answered_job_s_old_notice_just_goes(page):
    page.evaluate("""() => {
      window.__job = { id: 'gone', name: 'gone', state: 'failed', acknowledged: true };
      var old = document.createElement('div');
      old.className = 'vn-job-toast show'; old.setAttribute('data-job-id', 'gone');
      document.body.appendChild(old);
      VNJobs.upgradeCards();
    }""")
    page.wait_for_function("() => !document.querySelector('.vn-job-toast')")


def test_open_tabs_pick_up_a_new_notice_file():
    src = (STATIC / "js" / "live-assets.js").read_text(encoding="utf-8")
    assert "watch('js/jobs.js', 'js', null)" in src


def test_two_cards_stack_and_a_repeat_push_replaces_its_card(page):
    page.evaluate("(d) => handlers['job_needs_person'](d)", PAYLOAD)
    page.evaluate("(d) => handlers['job_needs_person'](d)", dict(PAYLOAD, job_id="b", name="second"))
    page.wait_for_function("() => document.querySelectorAll('.vn-job-toast.show').length === 2")
    bottoms = page.evaluate("() => [...document.querySelectorAll('.vn-job-toast')].map(e => e.getBoundingClientRect().bottom)")
    assert len(set(round(b) for b in bottoms)) == 2, "the two cards must not overlap"
    page.evaluate("(d) => handlers['job_needs_person'](d)", dict(PAYLOAD, reason="again"))
    page.wait_for_function("() => document.querySelectorAll('.vn-job-toast[data-job-id=\"final-rebuild-waiter\"]').length === 1 && document.querySelector('.vn-job-toast[data-job-id=\"final-rebuild-waiter\"] .vn-job-toast-reason').textContent === 'again'")


def test_the_registry_error_is_a_plain_toast(page):
    page.evaluate("() => handlers['job_registry_error']({path: 'C:/x/jobs.json', error: 'not valid JSON'})")
    toast = page.locator("#toast")
    assert "not valid JSON" in toast.text_content()
    assert "error" in toast.get_attribute("class")
    assert page.locator(".vn-job-toast").count() == 0


def test_the_system_list_shows_progress_as_a_percentage(page):
    """Acceptance test 7, card side: "cells 90000/143719" reads 63% on the card."""
    jobs = [{"id": "auth", "name": "indexing read", "state": "running", "command": "python indexing.py",
             "project": "AcmeBoard", "last_seen_alive": 1, "relaunch_count": 1, "reason": "",
             "progress_value": {"n": 90000, "m": 143719, "pct": 62.6, "text": "cells 90000/143719"}},
            {"id": "w", "name": "waiter", "state": "finished", "command": "python w.py", "progress_value": None}]
    page.evaluate("(j) => { window.__jobs = j; }", jobs)
    page.evaluate("() => openDurableJobs()")
    page.wait_for_selector(".vn-job-row")
    rows = page.locator(".vn-job-row")
    assert rows.count() == 2
    first = rows.nth(0)
    assert first.locator(".vn-job-pct").text_content() == "63%"
    assert "cells 90000/143719" in first.locator(".vn-job-ptext").text_content()
    assert first.locator(".vn-job-bar-fill").get_attribute("style") == "width:63%"
    assert first.locator(".vn-job-state").text_content() == "running"
    assert rows.nth(1).locator(".vn-job-relaunch-btn").count() == 0, "a finished job offers no relaunch"
    first.locator(".vn-job-log-btn").click()
    page.wait_for_function("() => document.querySelector('.vn-job-log').textContent.includes('line two')")
    assert ["/api/jobs", "/api/jobs/auth/log"] == [u for u, m in page.evaluate("() => window.__gets")]


def test_the_system_list_shows_what_a_job_reported_and_how_long_it_ran(page):
    jobs = [{"id": "src", "name": "free sources", "state": "finished", "command": "python sources.py",
             "reason": "", "progress_value": None, "run_seconds": 1500,
             "result": {"state": "ok", "relaunch": False, "requested": 1200, "processed": 1200,
                        "errors": 3, "remaining": 0, "cost_usd": 0.4, "calls": 1, "tokens": 52000}},
            {"id": "w", "name": "waiter", "state": "finished", "command": "python w.py", "progress_value": None}]
    page.evaluate("(j) => { window.__jobs = j; }", jobs)
    page.evaluate("() => openDurableJobs()")
    page.wait_for_selector(".vn-job-row")
    rows = page.locator(".vn-job-row")
    meta = rows.nth(0).locator(".vn-job-meta").text_content()
    for part in ("1,200 of 1,200 processed", "3 errors", "0 remaining", "$0.40", "1 call",
                 "52,000 tokens", "ran 25 min"):
        assert part in meta, (part, meta)
    assert rows.nth(1).locator(".vn-job-meta").text_content() == "", "a job that reported nothing adds nothing"


@pytest.mark.parametrize("state", ["running", "relaunched"])
def test_a_job_still_running_shows_no_counts_from_the_launch_before(page, state):
    """The record keeps the last result so the next one can be set against it.
    On screen those counts would read as this launch's, so a job with no
    ending yet shows none."""
    jobs = [{"id": "src", "name": "free sources", "state": state, "command": "python sources.py",
             "reason": "", "progress_value": None, "run_seconds": 900, "relaunch_count": 2,
             "result": {"state": "partial", "relaunch": True, "requested": 100, "processed": 40,
                        "errors": 3, "remaining": 60, "cost_usd": 0.4}}]
    page.evaluate("(j) => { window.__jobs = j; }", jobs)
    page.evaluate("() => openDurableJobs()")
    page.wait_for_selector(".vn-job-row")
    meta = page.locator(".vn-job-row").nth(0).locator(".vn-job-meta").text_content()
    for part in ("processed", "remaining", "errors", "$0.40", "ran "):
        assert part not in meta, (part, meta)
    assert "relaunched 2" in meta, "what is true of the job now is still shown"


def test_the_system_menu_and_page_wire_it_in():
    html = (ROOT / "src" / "web" / "templates" / "index.html").read_text(encoding="utf-8")
    assert 'onclick="openDurableJobs();closeHdrSys()"' in html
    assert "js/jobs.js" in html
    utils = (STATIC / "js" / "utils.js").read_text(encoding="utf-8")
    assert ".vn-job-toast" in utils, "the card must be in the float stack (_floatEls)"


# ── Relaunch past a step that cannot be undone: asked once more ──────────

STEP = "rebuild launched on builder"
ASKS = {"status": 409, "body": {"ok": False, "needs_confirm": True, "step": STEP, "step_seen": True,
                                "error": "job passed a step that cannot be undone"}}
RELAUNCHED = {"status": 200, "body": {"ok": True, "job": {"id": "final-rebuild-waiter"}}}


def _relaunch_answers(page, answers):
    """The page's relaunch posts are answered with ``answers``, in order, and
    the body of each is kept in ``window.__bodies``."""
    page.evaluate("""(answers) => {
      var plain = window.fetch;
      window.__bodies = [];
      window.fetch = function (url, opts) {
        var post = opts && opts.method === 'POST';
        if (!post || url.slice(-9) !== '/relaunch') return plain(url, opts);
        window.__bodies.push(JSON.parse(opts.body || '{}'));
        var a = answers.shift() || { status: 200, body: { ok: true } };
        return Promise.resolve({ status: a.status, ok: a.status < 400,
                                 json: function () { return Promise.resolve(a.body); } });
      };
    }""", answers)


def test_a_relaunch_past_the_step_asks_once_more_and_names_the_step(page):
    _relaunch_answers(page, [ASKS, RELAUNCHED])
    page.evaluate("(d) => handlers['job_needs_person'](d)", PAYLOAD)
    page.wait_for_selector(".vn-job-toast.show")
    page.click(".vn-job-relaunch")
    page.wait_for_selector("#pm-overlay.show #pm-confirm")
    asked = page.locator("#pm-overlay .pm-card").text_content()
    assert STEP in asked and "final rebuild waiter" in asked and "cannot be undone" in asked
    assert page.locator("#pm-confirm").text_content() == "Relaunch anyway"
    # Nothing was relaunched by the first press, and the card is still there.
    assert page.evaluate("() => window.__bodies") == [{}]
    assert page.locator(".vn-job-toast").count() == 1
    page.click("#pm-confirm")
    page.wait_for_function("() => !document.querySelector('.vn-job-toast')")
    assert page.evaluate("() => window.__bodies") == [{}, {"past_step": STEP}]
    assert "Relaunched" in page.evaluate("() => document.getElementById('toast').textContent")


def test_saying_no_relaunches_nothing_and_keeps_the_card(page):
    _relaunch_answers(page, [ASKS, RELAUNCHED])
    page.evaluate("(d) => handlers['job_needs_person'](d)", PAYLOAD)
    page.wait_for_selector(".vn-job-toast.show")
    page.click(".vn-job-relaunch")
    page.wait_for_selector("#pm-overlay.show #pm-cancel")
    page.click("#pm-cancel")
    page.wait_for_function("() => !document.querySelector('.vn-job-relaunch').disabled")
    assert page.evaluate("() => window.__bodies") == [{}], "no second post"
    assert page.locator(".vn-job-toast").count() == 1 and not page.locator(".vn-job-leave").is_disabled()
    assert "Relaunched" not in page.evaluate("() => document.getElementById('toast').textContent")


def test_a_step_that_could_not_be_looked_for_is_asked_about_in_those_words(page):
    unknown = {"status": 409, "body": dict(ASKS["body"], step_seen=False)}
    _relaunch_answers(page, [unknown])
    page.evaluate("(d) => handlers['job_needs_person'](d)", PAYLOAD)
    page.wait_for_selector(".vn-job-toast.show")
    page.click(".vn-job-relaunch")
    page.wait_for_selector("#pm-overlay.show #pm-confirm")
    asked = page.locator("#pm-overlay .pm-card").text_content()
    assert "may have passed" in asked and "cannot be read" in asked and STEP in asked


def test_the_step_s_name_is_shown_as_text_never_run_as_markup(page):
    step = '<img src=x onerror="window.__ran = 1">'
    _relaunch_answers(page, [{"status": 409, "body": dict(ASKS["body"], step=step)}])
    page.evaluate("(d) => handlers['job_needs_person'](d)", dict(PAYLOAD, name="<b>waiter</b>"))
    page.wait_for_selector(".vn-job-toast.show")
    page.click(".vn-job-relaunch")
    page.wait_for_selector("#pm-overlay.show #pm-confirm")
    card = page.locator("#pm-overlay .pm-card")
    assert step in card.text_content() and "<b>waiter</b>" in card.text_content()
    assert card.locator("img").count() == 0 and page.evaluate("() => window.__ran") is None


def test_the_system_list_asks_the_same_question_and_comes_back(page):
    jobs = [{"id": "final-rebuild-waiter", "name": "final rebuild waiter", "state": "needs_person",
             "command": "python waiter.py", "reason": "stopped past an irreversible step",
             "progress_value": None}]
    page.evaluate("(j) => { window.__jobs = j; }", jobs)
    _relaunch_answers(page, [ASKS, RELAUNCHED])
    page.evaluate("() => openDurableJobs()")
    page.wait_for_selector(".vn-job-row")
    page.click(".vn-job-relaunch-btn")
    page.wait_for_selector("#pm-overlay.show #pm-confirm")
    assert STEP in page.locator("#pm-overlay .pm-card").text_content()
    assert page.evaluate("() => window.__bodies") == [{}]
    page.click("#pm-confirm")
    # The list is on screen again once the question is answered.
    page.wait_for_selector("#pm-overlay.show .vn-job-row")
    assert page.evaluate("() => window.__bodies") == [{}, {"past_step": STEP}]
    page.wait_for_timeout(250)      # past the closed dialog's own clean-up, which must not empty the list
    assert page.locator("#pm-overlay.show .vn-job-row").count() == 1


def test_saying_no_in_the_system_list_brings_the_list_back_unchanged(page):
    jobs = [{"id": "final-rebuild-waiter", "name": "final rebuild waiter", "state": "needs_person",
             "command": "python waiter.py", "reason": "stopped past an irreversible step",
             "progress_value": None}]
    page.evaluate("(j) => { window.__jobs = j; }", jobs)
    _relaunch_answers(page, [ASKS, RELAUNCHED])
    page.evaluate("() => openDurableJobs()")
    page.wait_for_selector(".vn-job-row")
    page.click(".vn-job-relaunch-btn")
    page.wait_for_selector("#pm-overlay.show #pm-cancel")
    page.click("#pm-cancel")
    page.wait_for_selector("#pm-overlay.show .vn-job-row")
    assert page.evaluate("() => window.__bodies") == [{}]
    assert not page.locator(".vn-job-relaunch-btn").is_disabled()


def test_a_notice_drawn_by_the_copy_before_this_one_gets_the_button_that_asks(page):
    """A tab open across the update still shows a notice whose Relaunch posts
    once and never asks.  Loading this file draws it again."""
    page.evaluate("""() => {
      window.__job = { id: 'final-rebuild-waiter', name: 'final rebuild waiter', state: 'needs_person',
                       reason: 'stopped past an irreversible step', project: 'AcmeBoard', acknowledged: false };
      var old = document.createElement('div');
      old.className = 'vn-job-toast show';
      old.setAttribute('data-job-id', 'final-rebuild-waiter');
      old.setAttribute('data-vn-where', '1');          // the copy before this one drew it
      old.innerHTML = '<button class="vn-job-relaunch" id="old-relaunch">Relaunch</button>';
      document.body.appendChild(old);
      VNJobs.upgradeCards();
    }""")
    page.wait_for_function("() => !document.getElementById('old-relaunch')")
    page.wait_for_selector(".vn-job-toast[data-vn-ask] .vn-job-relaunch")
    assert page.locator(".vn-job-toast").count() == 1
    _relaunch_answers(page, [ASKS])
    page.click(".vn-job-relaunch")
    page.wait_for_selector("#pm-overlay.show #pm-confirm")
    assert STEP in page.locator("#pm-overlay .pm-card").text_content()
