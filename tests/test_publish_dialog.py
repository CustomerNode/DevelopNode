"""The Publish dialog records what changed and how the gate went
(src/web/static/js/git-sync.js), in a real browser.

Only the network and the test-run stream are faked; the dialog markup is the
one from index.html and the script is the real file.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

import web.routes.test_api as test_api
from tests._browser import shared_browser_scope

XDIST_SPLITTABLE = True

ROOT = Path(__file__).resolve().parents[1]

MODES = {"fast": {"label": "Fast: unit + browser tests, 60s timeout"},
         "full": {"label": "Full: unit + browser tests, 120s timeout (Code Pipeline tests not included)"}}


def _page_html() -> str:
    src = (ROOT / "src" / "web" / "static" / "js" / "git-sync.js").read_text(encoding="utf-8")
    return f"""<!doctype html><html><head><meta charset="utf-8"></head><body>
<button id="btn-git-update"><span id="git-badge-pull"></span></button>
<button id="btn-git-publish"><span id="git-badge-push"></span></button>
<button id="btn-git-sync"><span id="git-badge-sync"></span></button>
<div class="overlay" id="git-sync-overlay">
  <div id="git-sync-title"></div>
  <button id="git-sync-minimize-btn"></button>
  <button id="git-sync-close-btn" style="display:none" onclick="closeGitSyncModal()">&times;</button>
  <div id="git-sync-body"></div>
  <div class="modal-actions" id="git-sync-actions"></div>
</div>
<div id="git-sync-mini"><span id="git-sync-mini-label"></span><span id="git-sync-mini-spinner"></span>
  <button id="git-sync-mini-close"></button></div>
<script>
  window.__posts = [];
  window.__toasts = [];
  window.__syncResult = {{ok: true, messages: ['Pushed.'], git_status: {{ahead: 0, behind: 0, uncommitted: false}}}};
  window.__testDone = null;      // set by a test: the summary the fake run ends with
  function escHtml(s) {{ return String(s).replace(/[&<>"]/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}})[c]); }}
  function showToast(m) {{ window.__toasts.push(m); }}
  window.__stream = null;        // set by a test: a ReadableStream of step lines
  window.fetch = function (url, opts) {{
    var body = {{}};
    if (url === '/api/git-sync-stream' && window.__stream) {{
      window.__posts.push(JSON.parse(opts.body));
      return Promise.resolve(new Response(window.__stream, {{headers: {{'Content-Type': 'application/x-ndjson'}}}}));
    }}
    if (url === '/api/test-modes') body = {{modes: {json.dumps(MODES)}}};
    else if (url === '/api/git-sync') {{ window.__posts.push(JSON.parse(opts.body)); body = window.__syncResult; }}
    else if (url === '/api/git-status') body = {{ahead: 1, behind: 0, uncommitted: true, on_default: true}};
    return Promise.resolve({{ok: true, json: () => Promise.resolve(body)}});
  }};
  // The test run: ends at once with window.__testDone.
  function _streamTestRun(mode, h) {{ setTimeout(() => h.onDone(Object.assign({{mode: mode}}, window.__testDone), ['..F.']), 0); }}
</script>
<script>{src}</script>
<script>
  // Push path pieces that need a server: the streaming scan and the delays.
  _runStreamingScan = () => Promise.resolve({{ok: true, files_scanned: 3}});
  _applyGitStatus({{ahead: 1, behind: 0, uncommitted: true, on_default: true}});
</script>
</body></html>"""


@pytest.fixture(scope="module")
def browser():
    with shared_browser_scope() as b:
        yield b


@pytest.fixture
def page(browser):
    pg = browser.new_page(viewport={"width": 1100, "height": 700})
    pg.clock.install()   # the publish path's own pauses (300-400ms) run on _until
    pg.set_content(_page_html())
    yield pg
    pg.close()


def _until(page, expr, seconds=10):
    """Wait for ``expr``, firing the page's timers as they come due."""
    end = time.time() + seconds
    while not page.evaluate(expr):
        assert time.time() < end, f"never became true: {expr}"
        page.clock.run_for(100)


def _click(page, label):
    page.locator("#git-sync-actions button", has_text=label).first.click()


def _gate(page, mode):
    page.click(f"#gs-gate [data-gate={mode}]")


def test_the_dialog_has_the_summary_field_and_honest_mode_labels(page):
    """One Publish button; the test choice is Fast / Full / Skip, and the line
    under it states exactly what the picked mode runs."""
    page.evaluate("() => openGitPublish()")
    page.wait_for_selector("#git-publish-summary")
    assert "What changed?" in page.get_attribute("#git-publish-summary", "aria-label")
    hint = lambda: page.locator("#gs-gate-hint").text_content()
    assert hint() == MODES["fast"]["label"]
    _gate(page, "full")
    assert hint() == MODES["full"]["label"]
    _gate(page, "skip")
    assert hint() == "Skip: no tests run; the commit message says so."
    assert page.locator('#gs-gate [aria-checked="true"]').get_attribute("data-gate") == "skip"
    # The picked option is the grey raised segment, never the purple main button.
    assert page.locator("#gs-gate .pm-btn-primary").count() == 0
    assert page.locator("#gs-gate .on").get_attribute("data-gate") == "skip"
    assert [b.strip() for b in page.locator("#gs-gate button b").all_text_contents()] == ["Fast", "Full", "Skip"]
    # Each choice says what it runs, from the same honest label.
    assert page.locator("#gs-gate [data-gate=fast] small").text_content() == "unit + browser tests, 60s timeout"
    assert page.locator("#gs-gate [data-gate=full] small").text_content() == "unit + browser tests, 120s timeout"
    labels = [b.strip() for b in page.locator("#git-sync-actions button").all_text_contents()]
    assert labels == ["Later", "Publish"]


def test_skip_and_publish_sends_the_summary_and_a_skipped_gate(page):
    page.evaluate("() => openGitPublish()")
    page.wait_for_selector("#git-publish-summary")
    page.fill("#git-publish-summary", "  Fix the Sleep button  ")
    _gate(page, "skip")
    _click(page, "Publish")
    _until(page, "() => window.__posts.length === 1")
    post = page.evaluate("() => window.__posts[0]")
    assert post == {"action": "both", "confirm_branch": False,
                    "summary": "Fix the Sleep button", "gate": {"mode": "skipped"}}
    # The dialog shows the server's messages and the field state is reset.
    _until(page, "() => /Pushed\\./.test(document.getElementById('git-sync-body').textContent)")
    assert page.evaluate("() => [_publishSummary, _publishGate]") == ["", None]


def test_a_passing_run_records_its_counts_in_the_gate(page):
    page.evaluate("() => { window.__testDone = {ok: true, passed: 412, failed: 0, errors: 0, skipped: 3, seconds: 87, exit_code: 0}; }")
    page.evaluate("() => openGitPublish()")
    page.wait_for_selector("#git-publish-summary")
    _click(page, "Publish")   # Fast is the default
    _until(page, "() => window.__posts.length === 1")
    post = page.evaluate("() => window.__posts[0]")
    assert post["summary"] == ""
    assert post["gate"] == {"mode": "fast", "passed": 412, "skipped": 3, "failed": 0,
                            "seconds": 87, "anyway": False}


def test_publish_anyway_after_failures_marks_the_gate(page):
    page.evaluate("() => { window.__testDone = {ok: false, passed: 400, failed: 1, errors: 1, skipped: 0, seconds: 90, exit_code: 1}; }")
    page.evaluate("() => openGitPublish()")
    page.wait_for_selector("#git-publish-summary")
    page.fill("#git-publish-summary", "Risky")
    _gate(page, "full")
    _click(page, "Publish")
    _until(page, "() => /Not published/.test(document.getElementById('git-sync-title').textContent)")
    assert page.evaluate("() => window.__posts.length") == 0, "a failed gate must not publish by itself"
    _click(page, "Publish anyway")
    _until(page, "() => window.__posts.length === 1")
    post = page.evaluate("() => window.__posts[0]")
    assert post["summary"] == "Risky"
    assert post["gate"] == {"mode": "full", "passed": 400, "skipped": 0, "failed": 2,
                            "seconds": 90, "anyway": True}


def _hold_the_run(page):
    """A test run that waits; /api/cancel-tests ends it as the server does,
    with a done event marked cancelled."""
    page.evaluate("""() => {
      window.__cancels = 0;
      _streamTestRun = (mode, h) => { window.__run = h; window.__mode = mode; };
      const inner = window.fetch;
      window.fetch = (url, opts) => {
        if (url === '/api/cancel-tests') {
          window.__cancels++;
          setTimeout(() => window.__run.onDone({mode: window.__mode, ok: false, cancelled: true,
            passed: 120, failed: 3, errors: 0, skipped: 0, seconds: 40, exit_code: -15}, ['...F']), 0);
          return Promise.resolve({ok: true, json: () => Promise.resolve({ok: true})});
        }
        return inner(url, opts);
      };
    }""")
    page.evaluate("() => openGitPublish()")
    page.wait_for_selector("#git-publish-summary")
    _gate(page, "full")
    _click(page, "Publish")
    _until(page, "() => !!window.__run")


def test_skip_tests_while_running_publishes_with_a_stopped_gate(page):
    _hold_the_run(page)
    _click(page, "Skip tests, publish now")
    _until(page, "() => window.__posts.length === 1")
    assert page.evaluate("() => window.__cancels") == 1
    assert page.evaluate("() => window.__posts[0].gate") == {
        "mode": "full", "passed": 120, "skipped": 0, "failed": 3, "seconds": 40,
        "anyway": True, "stopped": True}


def test_stop_while_running_uploads_nothing_and_offers_a_way_on(page):
    _hold_the_run(page)
    _click(page, "Stop")
    _until(page, "() => document.getElementById('git-sync-title').textContent === 'Stopped'")
    page.clock.run_for(2000)
    assert page.evaluate("() => window.__posts.length") == 0, "Stop must not publish"
    labels = [b.strip() for b in page.locator("#git-sync-actions button").all_text_contents()]
    assert labels == ["Close", "Publish anyway", "Run again"]
    _click(page, "Publish anyway")
    _until(page, "() => window.__posts.length === 1")
    gate = page.evaluate("() => window.__posts[0].gate")
    assert gate["stopped"] is True and gate["anyway"] is True


def test_minimized_during_the_tests_stays_minimized_through_the_upload(page):
    """A publish is one job: Minimize pressed while the tests run must hold
    through the scan and upload, not pop the dialog back up for phase two."""
    page.evaluate("""() => {
      window.__finishTests = null;
      _streamTestRun = (mode, h) => { window.__finishTests = () => h.onDone(
        {mode, ok: true, passed: 12, failed: 0, errors: 0, skipped: 0, seconds: 5, exit_code: 0}, ['....']); };
    }""")
    page.evaluate("() => openGitPublish()")
    page.wait_for_selector("#git-publish-summary")
    _click(page, "Publish")
    _until(page, "() => !!window.__finishTests")
    assert [b.strip() for b in page.locator("#git-sync-actions button").all_text_contents()] == [
        "Stop", "Skip tests, publish now", "Minimize"]
    _click(page, "Minimize")
    page.evaluate("() => window.__finishTests()")
    shown = "() => document.getElementById('git-sync-overlay').classList.contains('show')"
    _until(page, "() => window.__posts.length === 1")   # phase two ran
    assert not page.evaluate(shown), "the dialog popped back up for the upload"
    _until(page, "() => /Published/.test(document.getElementById('git-sync-mini-label').textContent)")
    assert not page.evaluate(shown)


@pytest.mark.parametrize("opener", ["openGitPublish", "openGitSyncBoth", "openGitUpdate"])
def test_a_button_pressed_while_minimized_opens_the_dialog(page, opener):
    """With a run minimized in the pill, Update / Publish / Sync open its
    dialog, running or finished. They used to draw their own dialog into the
    hidden one (overwriting the run) and only flash the pill."""
    shown = "() => document.getElementById('git-sync-overlay').classList.contains('show')"
    title = "() => document.getElementById('git-sync-title').textContent"
    page.evaluate("""() => {
      window.__finishTests = null;
      _streamTestRun = (mode, h) => { window.__finishTests = () => h.onDone(
        {mode, ok: true, passed: 12, failed: 0, errors: 0, skipped: 0, seconds: 5, exit_code: 0}, ['....']); };
    }""")
    page.evaluate("() => openGitPublish()")
    page.wait_for_selector("#git-publish-summary")
    _click(page, "Publish")
    _until(page, "() => !!window.__finishTests")
    running_title = page.evaluate(title)
    _click(page, "Minimize")
    assert not page.evaluate(shown)
    # Running: the button brings the run back, untouched.
    page.evaluate(f"() => {opener}()")
    _until(page, shown)
    assert page.evaluate(title) == running_title
    assert not page.evaluate("() => document.getElementById('git-sync-mini').classList.contains('flash')")
    assert not page.evaluate("() => document.getElementById('git-sync-mini').classList.contains('show')")
    # Finished while minimized: the button opens the result.
    _click(page, "Minimize")
    page.evaluate("() => window.__finishTests()")
    _until(page, "() => /Published/.test(document.getElementById('git-sync-mini-label').textContent)")
    page.evaluate(f"() => {opener}()")
    _until(page, shown)
    assert "Published" in page.evaluate(title)


@pytest.mark.parametrize("opener", ["openGitPublish", "openGitSyncBoth", "openGitUpdate"])
def test_a_run_whose_dialog_was_hidden_comes_back_instead_of_already_running(page, opener):
    """A run in progress whose dialog left the screen without the pill (the
    old pill was dismissed, or a stray hide) is brought back by the buttons,
    never the "Tests already running" dead end."""
    shown = "() => document.getElementById('git-sync-overlay').classList.contains('show')"
    title = "() => document.getElementById('git-sync-title').textContent"
    _hold_the_run(page)
    running_title = page.evaluate(title)
    page.evaluate("() => document.getElementById('git-sync-overlay').classList.remove('show')")
    page.evaluate(f"() => {opener}()")
    _until(page, shown)
    assert page.evaluate(title) == running_title
    assert "already running" not in page.evaluate(title)
    assert [b.strip() for b in page.locator("#git-sync-actions button").all_text_contents()][-1] in (
        "Minimize", "Keep working, notify when done")


def test_a_closed_dialog_is_not_brought_back_by_the_buttons(page):
    """After a run is closed (stopped and dismissed), Publish starts fresh."""
    _hold_the_run(page)
    _click(page, "Stop")
    _until(page, "() => document.getElementById('git-sync-title').textContent === 'Stopped'")
    _click(page, "Close")
    page.evaluate("() => openGitPublish()")
    page.wait_for_selector("#git-publish-summary")


def test_a_pull_that_installed_dependencies_says_so(page):
    page.evaluate("() => { window.__syncResult = {ok: true, messages: ['Pulled latest VibeNode updates from remote.', 'Installed 2 new or updated dependencies.'], pip_ran: true, pip_ok: true, pip_installed: 2, git_status: {ahead: 0, behind: 0}}; }")
    page.evaluate("() => executeGitAction('pull', 'btn-git-update', 'Update App')")
    _until(page, "() => window.__toasts.length === 1")
    assert page.evaluate("() => window.__toasts") == ["Installed 2 new dependencies"]
    assert "Installed 2 new or updated dependencies." in page.locator("#git-sync-body").text_content()


def test_a_failed_dependency_install_shows_pips_output(page):
    page.evaluate("() => { window.__syncResult = {ok: true, messages: ['Pulled latest VibeNode updates from remote.', 'Dependency install failed; see the pip output below.'], pip_ran: true, pip_ok: false, pip_installed: 0, pip_output_tail: 'ERROR: No matching distribution found for nope', git_status: {ahead: 0, behind: 0}}; }")
    page.evaluate("() => executeGitAction('pull', 'btn-git-update', 'Update App')")
    _until(page, "() => window.__toasts.length === 1")
    assert "Dependency install failed" in page.evaluate("() => window.__toasts[0]")
    _until(page, "() => /No matching distribution/.test(document.getElementById('git-sync-body').textContent)")


def test_a_clash_is_not_a_security_issue_and_offers_fix_with_ai(page):
    """An Update whose pull clashed with local changes must offer a way to
    get it fixed: the same Fix with AI as a scan finding, and the session it
    opens names the clashed files."""
    page.evaluate("""() => {
      window.__syncResult = {ok: false, conflicts: ['tests/test_card_answered.py'],
        messages: ['Pulled the update, but your local changes clashed with it in: tests/test_card_answered.py.',
                   'Nothing was published.']};
      window.__fix = null;
      _startFixSession = (title, preview, prompt) => { window.__fix = {title, prompt}; };
    }""")
    page.evaluate("() => executeGitAction('both', 'btn-git-publish', 'Publish App Update')")
    _until(page, "() => /changes clash/i.test(document.getElementById('git-sync-title').textContent)")
    assert "Security" not in page.locator("#git-sync-title").text_content()
    _click(page, "Fix with AI")
    fix = page.evaluate("() => window.__fix")
    assert fix["title"] == "Resolve Update Clash"
    assert "tests/test_card_answered.py" in fix["prompt"]
    assert "Do NOT make new commits or push" in fix["prompt"]
    assert "git pull --rebase" not in fix["prompt"]   # a stash clash: markers are on disk


def test_a_clash_in_the_pull_itself_tells_the_session_to_redo_the_pull(page):
    """The pull was undone (src/web/git_ops.py `pull_clash`), so there are no
    markers yet: the session must redo the pull, and never with -X theirs."""
    page.evaluate("""() => {
      window.__syncResult = {ok: false, conflicts: ['src/web/static/js/last-card.js'], pull_clash: true,
        messages: ['The update clashes with your saved changes in: static/js/last-card.js.']};
      window.__fix = null;
      _startFixSession = (title, preview, prompt) => { window.__fix = {title, prompt}; };
    }""")
    page.evaluate("() => executeGitAction('both', 'btn-git-publish', 'Publish App Update')")
    _until(page, "() => /changes clash/i.test(document.getElementById('git-sync-title').textContent)")
    _click(page, "Fix with AI")
    prompt = page.evaluate("() => window.__fix.prompt")
    assert "git pull --rebase" in prompt and "never with -X theirs" in prompt


def test_publishing_shows_the_work_as_it_happens(page):
    """The server names its steps, says when each starts and what it is doing
    inside it (/api/git-sync-stream).  The dialog shows the step, git's own
    live line, a checklist with times, and a ring and percentage that follow
    the reported counts; it never sits on a spinner."""
    page.evaluate("""() => {
      const enc = new TextEncoder();
      window.__push = null;
      window.__stream = new ReadableStream({start(c) { window.__push = l => c.enqueue(enc.encode(JSON.stringify(l) + String.fromCharCode(10))); window.__end = () => c.close(); }});
    }""")
    page.evaluate("() => { executeGitAction('push', 'btn-git-publish', 'Publish App Update'); }")   # not awaited: it ends when the stream does
    _until(page, "() => window.__push && window.__posts.length === 1")
    page.evaluate("""() => {
      __push({type: 'steps', steps: [{key: 'scan', label: 'Checking files for keys'},
        {key: 'save', label: 'Saving a new version'}, {key: 'upload', label: 'Uploading'}]});
      __push({type: 'step', key: 'scan'});
      __push({type: 'detail', key: 'scan', text: 'Checked 270 of 540 files · src/web/app.py', pct: 50});
    }""")
    _until(page, "() => /Checked 270 of 540 files/.test(document.getElementById('scan-progress-text').textContent)")
    assert page.locator("#gs-big").text_content() == "16%"            # half of the first of three steps
    page.clock.run_for(2000)
    assert page.locator("#gs-big").text_content() == "16%", "a reported count is shown as it is, not eased"
    page.evaluate("""() => { __push({type: 'step', key: 'upload'});
      __push({type: 'detail', key: 'upload', text: 'Uploading 9 of 20 · 1.20 MiB · 300.00 KiB/s', pct: 45}); }""")
    _until(page, "() => /Uploading 9 of 20/.test(document.getElementById('scan-progress-text').textContent)")
    assert page.locator("#sync-step-label").text_content() == "Uploading"
    assert page.locator("#gs-big").text_content() == "81%"            # two steps done, 45% of the third
    steps = page.locator("#gs-steps li")
    assert [steps.nth(i).get_attribute("class") for i in range(3)] == ["gs-st done", "gs-st done", "gs-st cur"]
    clock = page.locator("#gs-step-clock").text_content()
    page.clock.run_for(2000)
    assert page.locator("#gs-step-clock").text_content() != clock, "the running step's clock ticks"
    assert "so far" in page.locator("#gs-total-clock").text_content()
    full = 2 * 3.141592653589793 * 52
    off = float(page.get_attribute("#gs-ring", "stroke-dashoffset"))
    assert abs((1 - off / full) - 0.8166) < 0.01
    assert page.evaluate("() => document.querySelectorAll('.gs-spin').length") == 0
    # Minimized, the pill shows the same progress: a filled ring and a percentage, no spinner.
    # While it runs, the dialog's one bottom action is a primary Minimize button.
    labels = [b.strip() for b in page.locator("#git-sync-actions button").all_text_contents()]
    assert labels == ["Minimize"]
    assert page.locator("#git-sync-actions .pm-btn-primary").count() == 1
    _click(page, "Minimize")
    page.clock.run_for(600)
    assert page.locator("#git-sync-mini-pct").text_content() == "81%"
    assert page.locator("#git-sync-mini-spinner.working").count() == 0
    assert page.evaluate("() => document.getElementById('git-sync-mini-bar-fill').style.width").startswith("81")
    assert page.locator(".git-sync-mini-bar.run").count() == 1
    page.evaluate("""() => { __push({type: 'done', result: {ok: true, messages: ['Pushed.'],
      git_status: {ahead: 0, behind: 0, uncommitted: false}}}); __end(); }""")
    _until(page, "() => /Published/.test(document.getElementById('git-sync-mini-label').textContent)")
    assert page.locator("#git-sync-mini-spinner.done").count() == 1
    assert page.locator(".git-sync-mini-bar.ok").count() == 1


def test_the_publish_dialog_code_refreshes_in_an_open_tab():
    src = (ROOT / "src" / "web" / "static" / "js" / "live-assets.js").read_text(encoding="utf-8")
    assert "'js/git-sync.js'" in src


# ── The release notes sheet (the real card markup from index.html) ──

CHANGES = {"incoming": {"files": 6, "notes": [], "areas": [
               {"name": "Session list", "what": "the sidebar and its statuses", "files": 4},
               {"name": "Tests", "what": "checks that guard the app", "files": 2}]},
           "outgoing": {"files": 9, "notes": ["Make the Sleep button stick"], "areas": [
               {"name": "Chat", "what": "the conversation and the text box", "files": 5},
               {"name": "Web server", "what": "the services behind the app", "files": 2},
               {"name": "Start and stop", "what": "launching, starting at sign-in and recovery", "files": 1},
               {"name": "Tests", "what": "checks that guard the app", "files": 1}]}}


def _sheet_html() -> str:
    """The test page with the dialog's real card from index.html and /api/git-changes answered."""
    html = _page_html()
    tpl = (ROOT / "src" / "web" / "templates" / "index.html").read_text(encoding="utf-8")
    a = tpl.index('<div class="overlay" id="git-sync-overlay">')
    b = tpl.index("<!-- Minimized git sync floating indicator -->")
    start = html.index('<div class="overlay" id="git-sync-overlay">')
    end = html.index('<div id="git-sync-mini">')
    html = html[:start] + tpl[a:b] + html[end:]
    return html.replace("else if (url === '/api/git-status')",
                        "else if (url === '/api/git-changes') body = " + json.dumps(CHANGES) + ";\n    else if (url === '/api/git-status')")


@pytest.fixture
def sheet(browser):
    pg = browser.new_page(viewport={"width": 1100, "height": 800})
    pg.clock.install()
    pg.set_content(_sheet_html())
    yield pg
    pg.close()


def test_publish_draws_as_a_sheet_with_what_goes_out(sheet):
    sheet.evaluate("() => openGitPublish()")
    _until(sheet, "() => document.querySelector('#gs-notes-box .gs-notes')")
    assert sheet.locator("#git-sync-card.gs-sheet").count() == 1
    notes = [t.strip() for t in sheet.locator("#gs-notes-box .gs-notes li > span:last-child").all_inner_texts()]
    # A title someone wrote comes first, then the biggest areas; the rest fold into one row.
    assert notes[0] == "Make the Sleep button stick"
    assert notes[1].startswith("Chat") and "5 files" in notes[1]
    assert notes[-1].startswith("2 more areas")
    assert len(notes) == 4
    assert sheet.locator("#git-sync-side .gs-side-num").first.text_content() == "9"
    assert sheet.locator("#git-sync-side .gs-side-lbl").first.text_content() == "files"
    assert "gs-bar run" not in (sheet.get_attribute("#git-sync-bar", "class") or "")


def test_the_sheets_number_and_bar_follow_the_run(sheet):
    sheet.evaluate("""() => { const enc = new TextEncoder();
      window.__stream = new ReadableStream({start(c) { window.__push = l => c.enqueue(enc.encode(JSON.stringify(l) + String.fromCharCode(10))); window.__end = () => c.close(); }}); }""")
    sheet.evaluate("() => { executeGitAction('push', 'btn-git-publish', 'Publish App Update'); }")
    _until(sheet, "() => window.__push && window.__posts.length === 1")
    sheet.evaluate("""() => { __push({type: 'steps', steps: [{key: 'scan', label: 'Checking'}, {key: 'up', label: 'Uploading'}]});
      __push({type: 'step', key: 'up'}); __push({type: 'detail', key: 'up', text: 'Uploading', pct: 50}); }""")
    # Each stage counts from 0 again, so the side shows the run as a timeline: the security
    # check done, the server's two steps in place of their placeholder, the running one at 50%.
    rows = "() => [...document.querySelectorAll('#git-sync-side .gs-tl-row')].map(r => r.className.split(' ')[1] + ':' + r.querySelector('.gs-tl-name').textContent)"
    _until(sheet, "() => /50%/.test((document.querySelector('#git-sync-side .gs-tl-row.cur .gs-tl-tm') || {}).textContent || '')")
    assert sheet.evaluate(rows) == ["done:Security check", "done:Checking", "cur:Uploading"]
    assert sheet.evaluate("() => document.querySelector('#git-sync-side .gs-tl-row.cur .gs-tl-bar b').style.width") == "50%"
    assert sheet.locator("#git-sync-card.gs-tl-on").count() == 1     # the right side's step list is not repeated
    assert sheet.get_attribute("#git-sync-bar", "class") == "gs-bar run"
    width = sheet.evaluate("() => document.querySelector('#git-sync-bar > i').style.width")
    assert width == "75%"
    labels = [b.strip() for b in sheet.locator("#git-sync-actions button").all_text_contents()]
    assert labels == ["Keep working, notify when done"]
    sheet.evaluate("""() => { __push({type: 'done', result: {ok: true, messages: ['Pushed.'],
      git_status: {ahead: 0, behind: 0, uncommitted: false}}}); __end(); }""")
    _until(sheet, "() => document.getElementById('git-sync-title').textContent === 'Published'")
    assert sheet.get_attribute("#git-sync-side", "class") == "gs-side ok gs-side-tl"
    assert sheet.evaluate(rows) == ["done:Security check", "done:Checking", "done:Uploading"]
    assert sheet.get_attribute("#git-sync-bar", "class") == "gs-bar ok"


def test_the_timeline_marks_the_stage_that_stopped_the_run(sheet):
    sheet.evaluate("""() => { _gsKind = 'publish'; _gsTlBegin(true, true, 'Publishing'); _gsTlEnter('tests');
      showGitSyncModal('Publishing', '<p>x</p>', [], {center: true});
      showGitSyncModal('Not published', '<p>2 failed</p>', [{label: 'Close', onclick: closeGitSyncModal}], {center: true, tone: 'bad'}); }""")
    states = sheet.evaluate("() => [...document.querySelectorAll('#git-sync-side .gs-tl-row')].map(r => r.className.split(' ')[1])")
    assert states == ["bad", "todo", "todo"]
    sheet.evaluate("() => closeGitSyncModal()")
    assert sheet.evaluate("() => _gsTl") is None


def test_the_sheets_main_button_is_ink_not_amber(sheet):
    sheet.add_style_tag(path=str(ROOT / "src" / "web" / "static" / "style.css"))
    sheet.add_style_tag(content="* { transition: none !important; }")   # read the colour, not a frame of its fade
    sheet.evaluate("() => openGitPublish()")
    _until(sheet, "() => document.querySelector('#git-sync-actions .pm-btn-primary')")
    for theme, bg in (("dark", "rgb(255, 255, 255)"), ("light", "rgb(17, 17, 17)")):
        sheet.evaluate(f"() => document.documentElement.setAttribute('data-theme', '{theme}')")
        assert sheet.evaluate("() => getComputedStyle(document.querySelector('#git-sync-actions .pm-btn-primary')).backgroundColor") == bg


def test_other_users_of_the_dialog_keep_the_plain_card(sheet):
    sheet.evaluate("() => { openGitUpdate(); closeGitSyncModal(); showGitSyncModal('Security scan', '<p>x</p>', [{label: 'OK', onclick: closeGitSyncModal}]); }")
    assert sheet.locator("#git-sync-card.gs-sheet").count() == 0



# ── A reload mid-run brings the pill back (the run lives on the server) ──

_ORIGIN = "http://publish.test/"


def _served_page(browser, html):
    """The page from a real origin, so localStorage survives a reload."""
    pg = browser.new_page(viewport={"width": 1100, "height": 700})
    pg.route(_ORIGIN, lambda route: route.fulfill(status=200, content_type="text/html", body=html))
    pg.clock.install()
    pg.goto(_ORIGIN)
    return pg


def _job_html() -> str:
    """The test page, with /api/git-sync-job answered from window.__jobReply
    (kept in sessionStorage so a test can set it for the next load) and the
    test stream recording the run id it reattaches to."""
    html = _page_html()
    html = html.replace("if (url === '/api/test-modes')",
        "if (String(url).indexOf('/api/git-sync-job') === 0) { var j = sessionStorage.getItem('jobReply');"
        " if (!j) return Promise.resolve({ok: false, json: () => Promise.resolve({})});"
        " body = JSON.parse(j); }\n    else if (url === '/api/test-modes')")
    return html.replace("function _streamTestRun(mode, h) {",
        "function _streamTestRun(mode, h) { window.__reattached = h.runId || null; if (h.runId) return;")


def test_a_minimized_upload_comes_back_as_the_pill_after_a_reload(browser):
    pg = _served_page(browser, _job_html())
    try:
        pg.evaluate("""() => { localStorage.clear(); const enc = new TextEncoder();
          window.__stream = new ReadableStream({start(c) { window.__push = l => c.enqueue(enc.encode(JSON.stringify(l) + String.fromCharCode(10))); }});
          executeGitAction('push', 'btn-git-publish', 'Publish App Update'); }""")
        _until(pg, "() => window.__push && window.__posts.length === 1")
        pg.evaluate("""() => { __push({type: 'steps', job: 'job1', steps: [{key: 'scan', label: 'Checking'}, {key: 'up', label: 'Uploading'}]});
          __push({type: 'step', key: 'up'}); }""")
        _until(pg, "() => (JSON.parse(localStorage.getItem('vnGitSyncJob') || '{}')).jobId === 'job1'")
        pg.evaluate("() => minimizeGitSyncModal()")
        assert pg.evaluate("() => JSON.parse(localStorage.getItem('vnGitSyncJob')).phase") == "sync"
        # The server is still uploading when the page comes back.
        pg.evaluate("""() => sessionStorage.setItem('jobReply', JSON.stringify({job: 'job1', count: 2, done: false, result: null,
          steps: [{key: 'scan', label: 'Checking'}, {key: 'up', label: 'Uploading'}],
          events: [{type: 'step', key: 'up'}, {type: 'detail', key: 'up', text: 'Uploading', pct: 40}]}))""")
        pg.reload()
        _until(pg, "() => document.getElementById('git-sync-mini').classList.contains('show')")
        assert pg.locator("#git-sync-overlay.show").count() == 0
        _until(pg, "() => document.getElementById('git-sync-mini-label').textContent === 'Uploading'")
        # It finishes: the pill says so, and a further reload still shows it until dismissed.
        pg.evaluate("""() => sessionStorage.setItem('jobReply', JSON.stringify({job: 'job1', count: 3, done: true,
          steps: [], events: [], result: {ok: true, messages: ['Pushed.'], git_status: {ahead: 0, behind: 0, uncommitted: false}}}))""")
        _until(pg, "() => /Published/.test(document.getElementById('git-sync-mini-label').textContent)")
        assert pg.locator("#git-sync-mini-spinner.done").count() == 1
        pg.reload()
        _until(pg, "() => /Published/.test(document.getElementById('git-sync-mini-label').textContent)")
        pg.evaluate("() => dismissGitSyncMini()")
        assert pg.evaluate("() => localStorage.getItem('vnGitSyncJob')") is None
    finally:
        pg.close()


def test_a_reload_during_the_tests_reattaches_to_the_same_run(browser):
    pg = _served_page(browser, _job_html())
    try:
        pg.evaluate("""() => { localStorage.clear(); localStorage.setItem('vnGitSyncJob', JSON.stringify({phase: 'tests', mode: 'fast',
          actionType: 'publish', actionLabel: 'Publish App Update', btnId: 'btn-git-publish', runId: 'run42', at: Date.now()})); }""")
        pg.reload()
        _until(pg, "() => window.__reattached === 'run42'")
        assert pg.evaluate("() => document.getElementById('git-sync-mini').classList.contains('show')")
    finally:
        pg.close()


def test_an_old_finished_or_stale_run_is_not_brought_back(browser):
    pg = _served_page(browser, _job_html())
    try:
        pg.evaluate("""() => localStorage.setItem('vnGitSyncJob', JSON.stringify({phase: 'sync', at: Date.now() - 4 * 3600 * 1000}))""")
        pg.reload()
        pg.clock.run_for(500)
        assert not pg.evaluate("() => document.getElementById('git-sync-mini').classList.contains('show')")
        assert pg.evaluate("() => localStorage.getItem('vnGitSyncJob')") is None
    finally:
        pg.close()



SHOWN = "() => document.getElementById('git-sync-overlay').classList.contains('show')"
TITLE = "() => document.getElementById('git-sync-title').textContent"


def _route(page, js):
    """Answer some requests in the test: ``js`` is a function body given url and
    opts that returns a Response-like object, or undefined to fall through."""
    page.evaluate("""(body) => {
      const inner = window.fetch;
      const route = new Function('url', 'opts', body);
      window.fetch = (url, opts) => { const r = route(url, opts); return r !== undefined ? r : inner(url, opts); };
    }""", js)


def _reply(status, body):
    return ("return Promise.resolve({ok: %s, status: %d, json: () => Promise.resolve(%s)});"
            % ("true" if status < 400 else "false", status, json.dumps(body)))


def test_a_dropped_connection_mid_upload_follows_the_run_instead_of_failing(page):
    """The upload's connection drops after the server named its run: the
    dialog follows that run to its real result, never "Something went wrong"
    (which invited a second upload while the first went on)."""
    page.evaluate("""() => {
      const enc = new TextEncoder();
      window.__stream = new ReadableStream({start(c) {
        c.enqueue(enc.encode(JSON.stringify({type: 'steps', job: 'j1', steps: [{key: 'push', label: 'Uploading'}]}) + '\\n'));
        setTimeout(() => c.error(new TypeError('network error')), 2000);   // after the steps line is read
      }});
    }""")
    _route(page, "if (String(url).startsWith('/api/git-sync-job')) { " + _reply(200, {
        "job": "j1", "action": "both", "steps": [{"key": "push", "label": "Uploading"}], "events": [], "count": 0,
        "done": True, "result": {"ok": True, "messages": ["Published from the followed run."]}}) + " }")
    page.evaluate("() => openGitPublish()")
    page.wait_for_selector("#git-publish-summary")
    _gate(page, "skip")
    _click(page, "Publish")
    _until(page, "() => /Published from the followed run/.test(document.getElementById('git-sync-body').textContent)")
    assert "went wrong" not in page.evaluate(TITLE)
    assert len(page.evaluate("() => window.__posts")) == 1, "only one upload was started"


def test_a_sync_already_running_elsewhere_is_followed_not_started_twice(page):
    """Another tab is uploading: the server says so (409) and this tab follows
    that run to its result instead of starting a second commit and push."""
    _route(page, "if (url === '/api/git-sync-stream') { " + _reply(409, {"ok": False, "busy": True, "job": "other"}) + " }"
           " if (String(url).startsWith('/api/git-sync-job')) { " + _reply(200, {
               "job": "other", "action": "both", "steps": [], "events": [], "count": 0,
               "done": True, "result": {"ok": True, "messages": ["Published by the other tab."]}}) + " }")
    page.evaluate("() => openGitPublish()")
    page.wait_for_selector("#git-publish-summary")
    _gate(page, "skip")
    _click(page, "Publish")
    _until(page, "() => /Published by the other tab/.test(document.getElementById('git-sync-body').textContent)")


def test_escape_sends_a_running_publish_to_the_pill_and_never_reaches_the_page(page):
    page.evaluate("() => { window.__keys = 0; document.addEventListener('keydown', () => window.__keys++); }")
    _hold_the_run(page)
    page.keyboard.press("Escape")
    assert not page.evaluate(SHOWN)
    assert page.evaluate("() => document.getElementById('git-sync-mini').classList.contains('show')")
    assert page.evaluate("() => window.__keys") == 0, "Escape went through to the page under the dialog"
    page.evaluate("() => openGitPublish()")
    _until(page, SHOWN)


def test_escape_on_a_failure_closes_it_like_its_close_mark_and_a_stray_click_does_not(page):
    page.evaluate("() => showGitSyncModal('Not published', '<p>x</p>', [{label: 'Close', onclick: closeGitSyncModal}], {tone: 'bad'})")
    assert page.evaluate("() => document.getElementById('git-sync-overlay').dataset.sticky") == "1"
    page.keyboard.press("Escape")
    assert not page.evaluate(SHOWN)


def test_closing_the_ai_fix_result_tells_the_server_so_a_reload_does_not_reopen_it(page):
    """The AI fixed the tests and asks to release; closing that with the corner
    mark counts as an answer, or every reload would bring it back."""
    page.evaluate("() => { window.__dismissed = 0; }")
    _route(page, "if (url === '/api/release-fix/dismiss') { window.__dismissed++; " + _reply(200, {"ok": True}) + " }")
    page.evaluate("""() => { _rfJob = {id: 'r1', stage: 'ready', fresh: true, failed: ['FAILED t::a'], fixes: [],
      verify: {passed: 5}, context: {actionType: 'publish', actionLabel: 'Publish App Update', btnId: 'btn-git-publish'}};
      _rfShownStage = ''; _rfDraw(); }""")
    assert page.evaluate(TITLE).startswith("Fixed")
    page.click("#git-sync-close-btn")
    _until(page, "() => window.__dismissed === 1")
    assert not page.evaluate(SHOWN)


def test_an_ai_fix_stopped_in_another_tab_leaves_this_tab_too(page):
    page.evaluate("""() => { _rfJob = {id: 'r2', stage: 'fixing', failed: ['FAILED t::a'], started_at: Date.now() / 1000,
      context: {actionType: 'publish', actionLabel: 'Publish App Update', btnId: 'btn-git-publish'}};
      _rfShownStage = ''; _rfDraw(); }""")
    assert page.evaluate(SHOWN) and page.evaluate(TITLE) == "AI fixing tests"
    page.evaluate("() => _rfDraw(Object.assign({}, _rfJob, {stage: 'cancelled'}))")
    assert not page.evaluate(SHOWN)
    page.evaluate("() => openGitPublish()")
    page.wait_for_selector("#git-publish-summary")   # not the dead fix screen


def test_diagnostics_tests_can_be_stopped_and_a_stop_is_not_reported_as_failed(browser):
    """System > Diagnostics > Run Tests: the running screen has Stop, and the
    stopped run does not come back as "Tests failed"; a minimized publish is
    brought back instead of being drawn over."""
    runner = (ROOT / "src" / "web" / "static" / "js" / "test-runner.js").read_text(encoding="utf-8")
    html = _page_html().replace("<script>\n  // Push path pieces", "<script>" + runner + "</script>\n<script>\n  // Push path pieces", 1)
    pg = browser.new_page(viewport={"width": 1100, "height": 700})
    try:
        pg.set_content(html)
        pg.evaluate("""() => { window.__cancels = 0;
          _streamTestRun = (mode, h) => { window.__run = h; window.__mode = mode; };
          const inner = window.fetch;
          window.fetch = (url, opts) => {
            if (url === '/api/cancel-tests') { window.__cancels++;
              setTimeout(() => window.__run.onDone({mode: window.__mode, ok: false, cancelled: true, passed: 3, failed: 0, errors: 0}, []), 0);
              return Promise.resolve({ok: true, json: () => Promise.resolve({ok: true})}); }
            return inner(url, opts); }; }""")
        pg.evaluate("() => runTests('fast')")
        assert pg.evaluate(SHOWN)
        pg.locator("#git-sync-actions button", has_text="Stop").first.click()
        pg.wait_for_function("() => window.__cancels === 1")
        pg.wait_for_timeout(200)
        assert not pg.evaluate(SHOWN), "the stopped run came back as a result screen"
        # A publish minimized in the pill: Run Tests brings it back, never draws over it.
        pg.evaluate("() => { window.__run = null; }")
        pg.evaluate("() => openGitPublish()")
        pg.wait_for_selector("#git-publish-summary")
        pg.locator("#git-sync-actions button", has_text="Publish").first.click()
        pg.wait_for_function("() => !!window.__run")
        title = pg.evaluate(TITLE)
        pg.evaluate("() => minimizeGitSyncModal()")
        pg.evaluate("() => runTests('full')")
        assert pg.evaluate(SHOWN) and pg.evaluate(TITLE) == title
    finally:
        pg.close()


# ── A passing result the gate refused: why comes first ──
# The tests passed and the server still refused the result.  The screen opens
# on why, names the effect of its main button, and keeps the raw output folded.

SAID = "() => document.getElementById('git-sync-body').innerText"
LEAD = "() => document.querySelector('#git-sync-body .trun-desc').innerText"
LABELS = "() => [...document.querySelectorAll('#git-sync-actions button')].map(b => b.textContent.trim())"
RUN_LOG = "logs/last_test_run.log"


def _refused(monkeypatch, *, browser=0, node=0, report=False, files=False):
    """What the server says about a refused run, from its own code: the output
    lines and the count of tests per part that did not run."""
    monkeypatch.setattr(test_api, "_tree_now", lambda: "after")
    run = {"tree": "before"} if files else {}
    cases = None if report else (
        [("tests/test_page.py::test_%d" % i, "skipped", "no browser could be launched") for i in range(browser)]
        + [("tests/test_script.py::test_%d" % i, "skipped", "Node was not found") for i in range(node)])
    return test_api._refusals(run, cases)


def _refuse(page, lines, missing, action="Publish", passed=7794, skipped=816, output=3):
    """Press Publish (or Sync) with a full run that passes and is refused."""
    done = {"ok": False, "passed": passed, "failed": 0, "errors": 0, "skipped": skipped, "seconds": 71,
            "exit_code": 0, "refused": lines, "missing": missing, "log_path": RUN_LOG}
    out = ["." * 72 + " [%3d%%]" % n for n in range(100 - output, 100)]
    out += ["%d passed, %d skipped in 71.42s" % (passed, skipped)] + list(lines)
    page.evaluate("""([done, out]) => { window.__runs = 0;
      _streamTestRun = (mode, h) => { window.__runs++;
        setTimeout(() => h.onDone(Object.assign({mode: mode}, done), out), 0); }; }""", [done, out])
    page.evaluate("() => openGitPublish()" if action == "Publish" else "() => openGitSyncBoth()")
    page.wait_for_selector("#gs-gate")
    _gate(page, "full")
    _click(page, action)
    _until(page, "() => /^Not /.test(document.getElementById('git-sync-title').textContent)")


def test_a_refused_result_opens_on_why_it_was_refused(page, monkeypatch):
    lines, missing = _refused(monkeypatch, browser=794)
    _refuse(page, lines, missing)
    assert page.evaluate(TITLE) == "Not published"
    assert page.evaluate(LEAD) == "794 browser tests did not run on this computer."
    said = page.evaluate(SAID)
    assert ("The test browser is not installed, so this result does not count as a full pass. "
            "Nothing was uploaded.") in said
    assert "Fix with AI starts a session that installs it." in said     # the main button's effect
    assert "did not finish cleanly" not in said and "[tests]" not in said
    assert page.evaluate(LABELS) == ["Publish anyway", "Copy details", "Fix with AI"]
    assert page.evaluate("() => window.__posts.length") == 0, "a refused result must not publish by itself"


def test_one_test_that_did_not_run_is_one_test(page, monkeypatch):
    lines, missing = _refused(monkeypatch, node=1)
    _refuse(page, lines, missing)
    assert page.evaluate(LEAD) == "1 Node test did not run on this computer."
    said = page.evaluate(SAID)
    assert "Node was not found, so this result does not count as a full pass. Nothing was uploaded." in said
    assert "Fix with AI starts a session that sets it up." in said
    assert page.evaluate(LABELS)[-1] == "Fix with AI"


def test_the_raw_output_sits_behind_one_line(page, monkeypatch):
    lines, missing = _refused(monkeypatch, browser=794)
    _refuse(page, lines, missing)
    out = page.locator("#test-fail-pre")
    fold = page.locator("#git-sync-body .gs-outfold")
    assert not out.is_visible()
    assert fold.inner_text() == "Show the test output" and fold.get_attribute("aria-expanded") == "false"
    fold.click()
    assert out.is_visible() and lines[0] in out.inner_text()
    assert "Full output saved to " + RUN_LOG in page.evaluate(SAID)
    assert fold.inner_text() == "Hide the test output" and fold.get_attribute("aria-expanded") == "true"
    fold.click()
    assert not out.is_visible() and fold.inner_text() == "Show the test output"


def test_files_that_changed_under_the_run_offer_to_run_again(page, monkeypatch):
    lines, missing = _refused(monkeypatch, files=True)
    _refuse(page, lines, missing, passed=8588, skipped=22)
    assert page.evaluate(LEAD) == "Files changed while the tests were running."
    said = page.evaluate(SAID)
    assert "The result is for the files as they were, not as they are now. Nothing was uploaded." in said
    assert "Run the tests again once the edits have stopped." in said
    # Nothing is there for a session to fix: the main button runs the tests again.
    assert page.evaluate(LABELS) == ["Publish anyway", "Copy details", "Run again"]
    _click(page, "Run again")
    _until(page, "() => window.__runs === 2")
    assert page.evaluate("() => window.__posts.length") == 0


def test_a_run_that_left_no_report_offers_to_run_again(page, monkeypatch):
    lines, missing = _refused(monkeypatch, report=True)
    _refuse(page, lines, missing, passed=8588, skipped=22)
    assert page.evaluate(LEAD) == "The tests left no record of what ran."
    said = page.evaluate(SAID)
    assert "Without it there is no proof the whole set ran. Nothing was uploaded." in said
    assert "Run the tests again." in said
    assert page.evaluate(LABELS) == ["Publish anyway", "Copy details", "Run again"]


def test_several_reasons_are_each_named(page, monkeypatch):
    lines, missing = _refused(monkeypatch, browser=794, files=True)
    _refuse(page, lines, missing)
    assert page.evaluate(LEAD) == "Two things stopped this publish."
    named = page.evaluate("() => [...document.querySelectorAll('#git-sync-body .gs-why b')].map(b => b.innerText)")
    assert named == ["794 browser tests did not run on this computer.", "Files changed while the tests were running."]
    said = page.evaluate(SAID)
    assert "The test browser is not installed, so this result does not count as a full pass." in said
    assert "The result is for the files as they were, not as they are now." in said
    assert said.count("Nothing was uploaded.") == 1
    assert "Fix with AI starts a session on both." in said
    assert page.evaluate(LABELS) == ["Publish anyway", "Copy details", "Fix with AI"]


def test_three_reasons_and_reasons_a_session_cannot_fix(page, monkeypatch):
    lines, missing = _refused(monkeypatch, browser=2, node=3, files=True)
    _refuse(page, lines, missing)
    assert page.evaluate(LEAD) == "Three things stopped this publish."
    assert "Fix with AI starts a session on all of them." in page.evaluate(SAID)
    page.evaluate("() => closeGitSyncModal()")
    # No report and changed files: two reasons, and running again is the way on.
    lines, missing = _refused(monkeypatch, report=True, files=True)
    _refuse(page, lines, missing)
    assert page.evaluate(LEAD) == "Two things stopped this publish."
    assert "Run the tests again once the edits have stopped." in page.evaluate(SAID)
    assert page.evaluate(LABELS)[-1] == "Run again"


def test_a_reason_the_dialog_does_not_know_keeps_the_servers_wording(page):
    line = "[tests] Not accepted: what this run covered could not be checked (<i>no reply</i>)."
    _refuse(page, [line], {})
    assert page.evaluate(LEAD) == "The test result was not accepted."
    assert "What this run covered could not be checked (<i>no reply</i>). Nothing was uploaded." in page.evaluate(SAID)
    assert page.locator("#git-sync-body i").count() == 0, "the server's line is text, never markup"
    assert page.evaluate(LABELS) == ["Publish anyway", "Copy details", "Run again"]


def test_the_dialog_knows_every_reason_the_server_can_give(page, monkeypatch):
    """The server's lines are read by their wording: a reworded line must be
    taught to the dialog, or it falls back to showing the line itself."""
    kinds = "([lines, missing]) => _refusalReasons({refused: lines, missing: missing}).map(r => r.kind)"
    assert page.evaluate(kinds, list(_refused(monkeypatch, browser=2, node=1))) == ["browser", "node"]
    assert page.evaluate(kinds, list(_refused(monkeypatch, report=True, files=True))) == ["report", "files"]
    # The counts come from the event; an event without them is read from the lines.
    lines, _missing = _refused(monkeypatch, browser=2, node=1)
    assert page.evaluate("lines => _refusalReasons({refused: lines}).map(r => r.lead)", lines) == [
        "2 browser tests did not run on this computer.", "1 Node test did not run on this computer."]
    assert page.evaluate("() => _refusalReasons({ok: false, refused: [], missing: {}})") == []


def test_copy_details_copies_the_reason_and_the_servers_lines(page, monkeypatch):
    lines, missing = _refused(monkeypatch, browser=794)
    _refuse(page, lines, missing)
    page.evaluate("""() => { window.__copied = null;
      Object.defineProperty(navigator, 'clipboard', {configurable: true,
        value: {writeText: t => { window.__copied = t; return Promise.resolve(); }}}); }""")
    _click(page, "Copy details")
    _until(page, "() => window.__copied !== null")
    assert page.evaluate("() => window.__copied") == (
        "794 browser tests did not run on this computer. The test browser is not installed, "
        "so this result does not count as a full pass.\n\n" + lines[0] + "\n\nFull output: " + RUN_LOG)


def test_fix_with_ai_tells_the_session_what_was_refused(page, monkeypatch):
    lines, missing = _refused(monkeypatch, browser=794)
    _refuse(page, lines, missing)
    page.evaluate("""() => { window.__fix = null;
      _startFixSession = (title, preview, prompt) => { window.__fix = {title: title, prompt: prompt}; }; }""")
    _click(page, "Fix with AI")
    fix = page.evaluate("() => window.__fix")
    assert fix["title"] == "Fix Refused Test Run"
    assert lines[0] in fix["prompt"] and "No test failed" in fix["prompt"]
    assert "TEST FAILURES" not in fix["prompt"] and "Failing tests" not in fix["prompt"]
    assert "passed 7794, failed 0, errors 0, skipped 816" in fix["prompt"]
    assert "--timeout=120 tests/" in fix["prompt"] and RUN_LOG in fix["prompt"]
    assert not page.evaluate(SHOWN)
    assert page.evaluate("() => window.__posts.length") == 0


def test_publish_anyway_on_a_refused_result_marks_the_gate(page, monkeypatch):
    lines, missing = _refused(monkeypatch, browser=794)
    _refuse(page, lines, missing)
    _click(page, "Publish anyway")
    _until(page, "() => window.__posts.length === 1")
    assert page.evaluate("() => window.__posts[0].gate") == {
        "mode": "full", "passed": 7794, "skipped": 816, "failed": 0, "seconds": 71, "anyway": True}


def test_a_refused_sync_says_sync(page, monkeypatch):
    lines, missing = _refused(monkeypatch, report=True, files=True)
    _refuse(page, lines, missing, action="Sync")
    assert page.evaluate(TITLE) == "Not synced"
    assert page.evaluate(LEAD) == "Two things stopped this sync."
    assert page.evaluate(SAID).count("Nothing was synced.") == 1
    assert page.evaluate(LABELS) == ["Sync anyway", "Copy details", "Run again"]


def test_a_run_that_broke_off_or_failed_keeps_its_own_screen(page):
    """Only a passing result that was refused gets the screen that opens on why."""
    for done in ({"exit_code": 2, "failed": 0, "refused": []},
                 {"exit_code": 1, "failed": 1, "refused": ["[tests] Not accepted: files changed while the tests ran."]}):
        page.evaluate("""d => { window.__testDone = Object.assign({ok: false, passed: 10, errors: 0, skipped: 0,
          seconds: 5, missing: {}}, d); }""", done)
        page.evaluate("() => openGitPublish()")
        page.wait_for_selector("#gs-gate")
        _gate(page, "full")
        _click(page, "Publish")
        _until(page, "() => /^Not /.test(document.getElementById('git-sync-title').textContent)")
        assert "did not finish cleanly (exit %d)" % done["exit_code"] in page.evaluate(SAID)
        assert page.evaluate(LABELS) == ["Publish anyway", "Copy errors", "Fix errors"]
        assert page.locator("#test-fail-pre").is_visible()
        page.evaluate("() => closeGitSyncModal()")


def test_the_refused_screen_in_the_sheet_with_the_apps_own_styles(sheet, monkeypatch):
    """With the real card and stylesheet: the output stays folded, the reason's
    sentences keep their own spacing, and the opened output shows its last
    lines, where the server's reason is."""
    sheet.add_style_tag(path=str(ROOT / "src" / "web" / "static" / "style.css"))
    sheet.add_style_tag(content="* { transition: none !important; }")
    lines, missing = _refused(monkeypatch, browser=794)
    _refuse(sheet, lines, missing, output=60)
    assert sheet.locator("#git-sync-card.gs-sheet").count() == 1
    out = sheet.locator("#test-fail-pre")
    assert not out.is_visible()
    gaps = sheet.evaluate("""() => ['.gs-why', '.gs-then'].map(s => { const c = getComputedStyle(document.querySelector('#git-sync-body ' + s));
      return [c.marginTop, c.marginBottom, c.textAlign]; })""")
    assert gaps == [["8px", "0px", "left"], ["8px", "0px", "left"]]
    sheet.locator("#git-sync-body .gs-outfold").click()
    assert out.is_visible()
    assert sheet.evaluate("""() => { const p = document.getElementById('test-fail-pre');
      return p.scrollHeight > p.clientHeight && p.scrollTop + p.clientHeight >= p.scrollHeight - 1; }""")
    assert sheet.evaluate("() => { const b = document.getElementById('git-sync-body'); return b.scrollWidth <= b.clientWidth; }")


def test_at_phone_width_the_dialog_opens_above_the_session_list(browser, monkeypatch):
    """At phone width the session list is a full-screen layer, and Sync is
    opened from it: the dialog has to sit above that layer to be read."""
    pg = browser.new_page(viewport={"width": 390, "height": 844})
    try:
        pg.clock.install()
        pg.set_content(_sheet_html())
        for sheet_css in ("style.css", "css/mobile.css"):
            pg.add_style_tag(path=str(ROOT / "src" / "web" / "static" / sheet_css))
        pg.add_style_tag(content="* { transition: none !important; }")
        pg.evaluate("() => document.body.insertAdjacentHTML('afterbegin', '<div class=\"sidebar\"><p>sessions</p></div>')")
        on_top = """() => { const card = document.getElementById('git-sync-card'), r = card.getBoundingClientRect();
          const el = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
          return !!el && card.contains(el); }"""
        pg.evaluate("() => openGitSyncBoth()")
        pg.wait_for_selector("#gs-gate")
        assert pg.evaluate(on_top), "the session list covers the dialog"
        pg.evaluate("() => closeGitSyncModal()")
        lines, missing = _refused(monkeypatch, report=True)
        _refuse(pg, lines, missing, action="Sync")
        assert pg.evaluate(on_top)
        # The whole screen fits the phone: its sentences and its three buttons, none off the side.
        assert pg.evaluate(LEAD) == "The tests left no record of what ran."
        box = pg.locator("#git-sync-card").bounding_box()
        assert box["x"] >= 0 and box["x"] + box["width"] <= 390
        for b in pg.locator("#git-sync-actions button").all():
            edge = b.bounding_box()
            assert edge["x"] >= box["x"] and edge["x"] + edge["width"] <= box["x"] + box["width"]
    finally:
        pg.close()
