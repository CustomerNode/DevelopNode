"""The one-line description shown when the pointer rests on a project.

Server: ``src/web/project_descriptions.py`` (what it reads, when it writes,
never over the person's own line) and its routes.  Browser: the hover text
and the "Edit description" menu item in the Projects window and on the Home
screen (``_projectHoverText`` / ``describeProjectOverlay`` in ``app.js``,
``_hpSideHtml`` in ``toolbar.js``), in the real page with only the network
faked.  The model is never called: every test hands in its own answer.
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests._browser import shared_browser_scope  # noqa: E402  (module level: the harness keeps the browser open across this file)
from web import config as _cfg  # noqa: E402
from web import project_descriptions as pd  # noqa: E402


@pytest.fixture
def store(short_tmp, monkeypatch):
    root = short_tmp / "projects"
    root.mkdir()
    monkeypatch.setattr(_cfg, "_CLAUDE_PROJECTS", root)
    return root


def _rows(n, start=1000.0, msgs=5):
    return [{"id": f"s{i}", "custom_title": f"Topic {i}", "preview": f"opening {i}",
             "message_count": msgs, "sort_ts": start + i} for i in range(n)]


@pytest.fixture
def project(store, monkeypatch):
    """A project of 20 sessions; ``state["rows"]`` and ``state["count"]`` can grow."""
    state = {"rows": _rows(20), "count": 20}
    monkeypatch.setattr(pd, "_sessions", lambda p: list(state["rows"]))
    monkeypatch.setattr(pd, "_opening", lambda p, sid: "how " + sid + " opened")
    monkeypatch.setattr(pd, "_readme", lambda p: "A shop for bikes")
    monkeypatch.setattr(pd, "_session_count", lambda p: state["count"])
    return state


# ── The line itself ──

@pytest.mark.parametrize("raw,want", [
    ("Bike shop orders, invoices and the supplier price import\n", "Bike shop orders, invoices and the supplier price import"),
    ('Description: "Funnel workbook and migration analysis."', "Funnel workbook and migration analysis"),
    ("**Release pipeline and tenant import tools**", "Release pipeline and tenant import tools"),
])
def test_a_reply_is_cleaned_to_one_line(raw, want):
    assert pd.clean_line(raw) == want


@pytest.mark.parametrize("raw", [
    "", "Project", "A software project", "Sure, here is the line: bikes",
    "I cannot tell what this is about from the sessions",
    " ".join(["word"] * (pd.MAX_WORDS + 1)),
])
def test_a_reply_that_says_nothing_or_too_much_is_refused(raw):
    assert pd.clean_line(raw) is None


# ── What it reads ──

def test_openers_come_from_every_era_and_favour_the_long_sessions():
    rows = _rows(24)
    for r in rows:
        r["message_count"] = 4
    rows[1]["message_count"] = 90     # the long one of the first slice
    got = [r["id"] for r in pd.pick_openers(rows, slices=4)]
    assert got[0] == "s1"
    # One from each quarter of the history.
    assert [int(g[1:]) // 6 for g in got] == [0, 1, 2, 3]
    # A probe of fewer than 3 messages is never read.
    probe = _rows(3, msgs=2)
    assert pd.pick_openers(probe) == []


def test_a_full_read_sends_every_session_name_and_the_openings(project):
    seen = {}

    def ask(system, prompt):
        seen["system"], seen["prompt"] = system, prompt
        return "Bike shop orders and supplier price imports"

    assert pd.describe("bikes", "full", ask=ask, now=5000) == "Bike shop orders and supplier price imports"
    assert seen["system"] == pd.FULL_SYSTEM
    assert all(f"- Topic {i}" in seen["prompt"] for i in range(20))
    assert "how s" in seen["prompt"] and "A shop for bikes" in seen["prompt"]
    rec = pd.load()["bikes"]
    assert rec == {"text": "Bike shop orders and supplier price imports", "by": "auto",
                   "sessions": 20, "at": 5000, "full_at": 5000}


def test_an_unnamed_session_gives_its_first_message():
    row = {"custom_title": "", "preview": "fix the <b>invoice</b> totals please"}
    assert pd._name_of(row).startswith("fix the")


# ── When it writes ──

def test_when_a_line_is_due():
    day = 86400
    assert pd.due(None, 1, 0) is None                     # nothing to describe yet
    assert pd.due(None, 2, 0) == "full"
    fresh = {"by": "auto", "sessions": 20, "full_at": 0}
    assert pd.due(fresh, 29, day) is None
    assert pd.due(fresh, 30, day) == "update"
    assert pd.due(fresh, 20, 91 * day) == "full"          # a fresh full read now and then
    assert pd.due({"by": "you", "sessions": 0, "full_at": 0}, 500, 400 * day) is None


def test_an_update_reads_only_the_new_sessions_and_may_keep_the_line(project):
    pd.describe("bikes", "full", ask=lambda s, p: "Bike shop orders and supplier price imports", now=5000)
    project["rows"] += [dict(r, sort_ts=6000 + i, id=f"n{i}", custom_title=f"New {i}") for i, r in enumerate(_rows(10))]
    project["count"] = 30
    seen = {}

    def ask(system, prompt):
        seen["system"], seen["prompt"] = system, prompt
        return "Bike shop orders and supplier price imports"

    assert pd.describe("bikes", "update", ask=ask, now=7000) == "Bike shop orders and supplier price imports"
    assert seen["system"] == pd.UPDATE_SYSTEM
    assert "Current line: Bike shop orders and supplier price imports" in seen["prompt"]
    assert "- New 0" in seen["prompt"] and "- Topic 0" not in seen["prompt"]
    rec = pd.load()["bikes"]
    assert rec["sessions"] == 30 and rec["at"] == 7000 and rec["full_at"] == 5000


def test_the_persons_own_line_is_never_replaced(project):
    pd.set_by_person("bikes", "  My bike shop   things ")
    assert pd.load()["bikes"]["text"] == "My bike shop things"
    calls = []
    assert pd.describe("bikes", "full", ask=lambda s, p: calls.append(1) or "Other words for it all", now=1) == "My bike shop things"
    assert calls == []
    # Cleared: the writer takes it back.
    pd.set_by_person("bikes", "")
    assert "bikes" not in pd.load()


def test_a_line_the_person_writes_while_the_model_is_busy_wins(project):
    def ask(system, prompt):
        pd.set_by_person("bikes", "Written by hand meanwhile")
        return "Bike shop orders and supplier price imports"
    pd.describe("bikes", "full", ask=ask, now=1)
    assert pd.load()["bikes"] == {"text": "Written by hand meanwhile", "by": "you", "at": pytest.approx(pd.load()["bikes"]["at"])}


def test_the_writer_picks_a_new_project_first_and_backs_off_a_failure(store, monkeypatch):
    for name in ("old", "fresh", "tiny"):
        (store / name).mkdir()
    counts = {"old": 40, "fresh": 3, "tiny": 1}
    monkeypatch.setattr(pd, "_session_count", lambda p: counts[p])
    pd._save({"old": {"text": "Old line about the old things", "by": "auto", "sessions": 20,
                      "at": 1, "full_at": 900}})
    w = pd.Describer(ask=lambda s, p: None, clock=lambda: 1000)
    assert w.next_project() == ("fresh", "full")
    monkeypatch.setattr(pd, "describe", lambda *a, **k: None)
    assert w.tick() == ("fresh", "full", None)
    # A failed project waits; the next one due is taken instead.
    assert w.next_project() == ("old", "update")


def test_help_me_write_it_follows_the_request_and_saves_nothing(project):
    seen = {}

    def ask(system, prompt):
        seen["system"], seen["prompt"] = system, prompt
        return "Bike shop orders, with the supplier imports up front"

    line = pd.suggest("bikes", "put the supplier imports first", current="Bike shop orders",
                      previous="Orders for the bike shop", ask_model_fn=ask)
    assert line == "Bike shop orders, with the supplier imports up front"
    assert seen["system"] == pd.SUGGEST_SYSTEM
    for part in ("What the person wants now: put the supplier imports first", "Your last suggestion: Orders for the bike shop",
                 "The line it shows now: Bike shop orders", "- Topic 0"):
        assert part in seen["prompt"]
    assert pd.load() == {}


def _line(role, text):
    return json.dumps({"type": role, "message": {"role": role, "content": [{"type": "text", "text": text}]}}) + "\n"


def test_help_reads_the_readme_searches_the_sessions_and_keeps_the_conversation(project, monkeypatch, tmp_path):
    folder = tmp_path / "bikes-src"
    folder.mkdir()
    (folder / "README.md").write_text("# Spokes\n\nSpokes is a shop system for small bike stores.")
    monkeypatch.setattr(pd._cfg, "_decode_project", lambda n: str(folder))
    sessions = pd._cfg._sessions_dir("bikes")
    sessions.mkdir(parents=True, exist_ok=True)
    (sessions / "explain.jsonl").write_text(
        _line("user", "explain what Spokes is to a new shop owner please")
        + _line("assistant", "Spokes is a shop system for small bike stores: it takes repair bookings, "
                             "tracks every bike on the bench and orders parts from suppliers automatically.")
        + _line("user", "<command-name>/compact</command-name> Spokes is a hidden marker line that must never be read"))
    seen = {}

    def ask(system, prompt):
        seen["prompt"] = prompt
        return "Spokes, the repair bookings and parts ordering system for small bike stores"

    turns = [{"ask": "say what it is", "suggestion": "Bike shop orders and imports"}]
    line = pd.suggest("bikes", "too shallow, look in the sessions for what Spokes is", shown_name="Spokes",
                      turns=turns, ask_model_fn=ask)
    assert line.startswith("Spokes")
    prompt = seen["prompt"]
    assert "The name the person sees for it: Spokes" in prompt
    assert "Spokes is a shop system for small bike stores." in prompt          # the README
    assert "tracks every bike on the bench" in prompt                          # the session passage
    assert "hidden marker line" not in prompt                                  # not the person's words
    assert "Person: say what it is\nYou: Bike shop orders and imports" in prompt
    assert "What the person wants now: too shallow" in prompt


def test_three_takes_come_back_clean_and_a_broken_reply_is_asked_again(project):
    replies = iter(["Sure! Here you go:", "1. Spokes runs repair bookings for small bike shops\n"
                    "- Spokes orders parts so the bench never waits\n"
                    "Take 3: Spokes is the back office a two-person bike shop never had\n"
                    "Spokes runs repair bookings for small bike shops"])
    prompts = []

    def ask(system, prompt):
        prompts.append(prompt)
        return next(replies)

    lines = pd.suggest_lines("bikes", "say what it is", ask_model_fn=ask)
    assert lines == ["Spokes runs repair bookings for small bike shops", "Spokes orders parts so the bench never waits",
                     "Spokes is the back office a two-person bike shop never had"]
    assert len(prompts) == 2       # the first reply had no line in it: asked once more


def test_pushing_back_sends_every_take_offered_so_far(project):
    seen = {}

    def ask(system, prompt):
        seen["system"], seen["prompt"] = system, prompt
        return "A new line about the bike shop"

    turns = [{"ask": "say what it is", "suggestions": ["Orders for bikes", "Parts for bikes", "Repairs for bikes"]}]
    pd.suggest_lines("bikes", "weak, go deeper", turns=turns, ask_model_fn=ask)
    assert "You: Orders for bikes\nYou: Parts for bikes\nYou: Repairs for bikes" in seen["prompt"]
    assert "push back" in seen["system"] and "three" in seen["system"]


def test_the_session_search_ranks_what_says_what_it_is_first(project, tmp_path):
    sessions = pd._cfg._sessions_dir("bikes")
    sessions.mkdir(parents=True, exist_ok=True)
    (sessions / "a.jsonl").write_text(_line("assistant", "We fixed the Spokes login page today and the "
                                                         "button colour on the bookings screen as well."))
    (sessions / "b.jsonl").write_text(_line("assistant", "Spokes is a shop system for small bike stores that "
                                                         "books repairs and orders parts for the bench."))
    found = pd.find_passages("bikes", ["Spokes"], [])
    assert found and found[0]["session"] == "b"


# ── Routes ──

@pytest.fixture
def client(store, short_tmp, monkeypatch):
    from web import create_app, project_order
    from web.routes import project_api
    tmp_path = short_tmp   # the folder path is written twice: once encoded
    home = tmp_path / "home"
    folder = home / "Documents" / "bikes"
    folder.mkdir(parents=True)
    enc = project_api._encode_cwd(str(folder))
    (store / enc).mkdir()
    (store / enc / project_api.ADDED_MARK).write_text("{}")
    monkeypatch.setattr(project_order, "_ORDER_FILE", tmp_path / "_project_order.json")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(project_api, "_CLAUDE_PROJECTS", store)
    monkeypatch.setattr(project_api, "_temp_dir", lambda: str(tmp_path / "elsewhere"))
    monkeypatch.setattr(project_api, "_decode_project", lambda n: str(folder) if n == enc else n)
    monkeypatch.setattr(project_api, "_load_project_names", lambda: {})
    c = create_app(testing=True).test_client()
    c.enc = enc
    return c


def test_the_project_list_carries_the_line_and_the_person_can_set_it(client):
    row = client.get("/api/projects").get_json()[0]
    assert "description" not in row
    r = client.post("/api/project-description", json={"encoded": client.enc, "text": "Bike shop orders"})
    assert r.status_code == 200 and r.get_json()["by"] == "you"
    row = client.get("/api/projects").get_json()[0]
    assert row["description"] == "Bike shop orders" and row["description_by"] == "you"
    assert client.post("/api/project-description", json={"encoded": "../x", "text": "a"}).status_code == 404
    assert client.post("/api/project-description", json={"text": "a"}).status_code == 400


def test_the_suggest_route_answers_with_a_line_or_says_none_came(client, monkeypatch):
    got = {}
    monkeypatch.setattr(pd, "suggest_lines", lambda enc, ask, **k: got.update(k) or (
        ["Bike shop orders and imports", "Repairs and parts for bike shops"] if ask else []))
    r = client.post("/api/project-description/suggest", json={"encoded": client.enc, "ask": "short", "name": "Spokes",
                                                              "turns": [{"ask": "a", "suggestion": "b"}]})
    assert r.get_json() == {"ok": True, "suggestion": "Bike shop orders and imports",
                            "suggestions": ["Bike shop orders and imports", "Repairs and parts for bike shops"]}
    assert got["shown_name"] == "Spokes" and got["turns"] == [{"ask": "a", "suggestion": "b"}]
    r = client.post("/api/project-description/suggest", json={"encoded": client.enc, "ask": ""})
    assert r.status_code == 502 and not r.get_json()["ok"]
    assert client.post("/api/project-description/suggest", json={"encoded": "nope"}).status_code == 404


# ── Browser ──

@pytest.fixture(scope="module")
def browser():
    with shared_browser_scope() as b:
        yield b


def test_the_hover_says_what_the_project_is_and_the_menu_edits_it(browser):
    from tests._fake_app import FakeApp, fake_sessions, PROJECT, CWD
    projects = [
        {"encoded": "proj-bikes", "display": "C:/test/bikes", "custom_name": "Bikes", "session_count": 3,
         "description": "Bike shop orders and supplier price imports", "description_by": "auto"},
        {"encoded": PROJECT, "display": CWD, "custom_name": "Gamma", "session_count": 2},
    ]
    posted = []

    def describe(req):
        body = json.loads(req.post_data or "{}")
        posted.append(body)
        projects[0]["description"], projects[0]["description_by"] = body["text"], "you"
        return 200, {"ok": True, "description": body["text"], "by": "you"}

    app = FakeApp(browser, fake_sessions(2), extra_routes={
        "/api/projects": lambda req: (200, [dict(p) for p in projects]),
        "/api/project-description": describe})
    try:
        app.page.evaluate("() => { window.selectProjectFromOverlay = () => {}; openProjectOverlay(); }")
        row = '#project-list .project-item[data-encoded="proj-bikes"]'
        app.page.wait_for_selector(row)
        assert app.page.get_attribute(row, "title") == "Bike shop orders and supplier price imports\nC:/test/bikes"
        # A project with no line yet keeps its folder.
        assert app.page.get_attribute(f'#project-list .project-item[data-encoded="{PROJECT}"]', "title") == CWD

        app.page.locator(row).click(button="right", position={"x": 60, "y": 12})
        app.page.click(".project-ctx-menu [data-action='describe']")
        box = app.page.locator("#pd-input")
        box.wait_for()
        assert box.input_value() == "Bike shop orders and supplier price imports"
        box.fill("My bike shop")
        box.press("Enter")
        for _ in range(60):
            if posted:
                break
            app.page.wait_for_timeout(50)
        assert posted == [{"encoded": "proj-bikes", "text": "My bike shop"}]

        app.page.evaluate("() => setViewMode('homepage')")
        home = ".hd-proj[data-enc='proj-bikes']"
        app.page.wait_for_selector(home)
        for _ in range(60):
            if (app.page.get_attribute(home, "title") or "").startswith("My bike shop"):
                break
            app.page.wait_for_timeout(50)
        assert app.page.get_attribute(home, "title") == "My bike shop\nC:/test/bikes"
        assert not app.errors, app.errors
    finally:
        app.close()


def test_help_me_write_it_suggests_changes_and_fills_the_box(browser):
    from tests._fake_app import FakeApp, fake_sessions, PROJECT, CWD
    projects = [
        {"encoded": "proj-bikes", "display": "C:/test/bikes", "custom_name": "Bikes", "session_count": 3,
         "description": "Bike shop orders", "description_by": "auto"},
        {"encoded": PROJECT, "display": CWD, "custom_name": "Gamma", "session_count": 2},
    ]
    asked, saved = [], []

    def suggest(req):
        body = json.loads(req.post_data or "{}")
        asked.append(body)
        n = len(asked)
        return 200, {"ok": True, "suggestion": "Suggestion %d" % n,
                     "suggestions": ["Suggestion %d" % n, "Second take %d" % n, "Third take %d" % n]}

    def save(req):
        saved.append(json.loads(req.post_data or "{}"))
        return 200, {"ok": True, "description": saved[-1]["text"], "by": "you"}

    app = FakeApp(browser, fake_sessions(2), extra_routes={
        "/api/projects": lambda req: (200, [dict(p) for p in projects]),
        "/api/project-description/suggest": suggest, "/api/project-description": save})
    try:
        app.page.evaluate("() => describeProjectOverlay('proj-bikes', 'Bikes')")
        app.page.wait_for_selector("#pd-input")
        assert app.page.is_hidden("#pd-panel")
        app.page.click("#pd-help")
        # Empty, the mic leads; with words, the chat box's send arrow asks for the suggestion.
        assert app.page.get_attribute("#pd-voice", "class").split().count("vn-primary") == 1
        # The chat box's More (+) button stays in the chat box.
        assert app.page.locator(".pd-bar .live-image-btn").count() == 0
        app.page.fill("#pd-ask", "mention the supplier imports")
        app.page.click(".pd-bar .live-send-btn-send")
        app.page.wait_for_selector("#pd-thread .pd-line")
        # The request shows as his message, three takes under it; the box empties.
        assert app.page.text_content("#pd-thread .pd-me") == "mention the supplier imports"
        assert app.page.locator("#pd-thread .pd-line-text").all_text_contents() == [
            "Suggestion 1", "Second take 1", "Third take 1"]
        assert app.page.input_value("#pd-ask") == ""
        assert asked[0] == {"encoded": "proj-bikes", "name": "Bikes", "ask": "mention the supplier imports",
                            "current": "Bike shop orders", "turns": []}
        # Telling it what to change: the conversation so far goes along, and the thread grows.
        for i, words in enumerate(["shorter", "no, deeper", "mention repairs", "and the bench"], start=2):
            app.page.fill("#pd-ask", words)
            app.page.press("#pd-ask", "Enter")
            app.page.wait_for_function("n => document.querySelectorAll('#pd-thread .pd-takes').length === n", arg=i)
        assert asked[1]["turns"] == [{"ask": "mention the supplier imports",
                                      "suggestions": ["Suggestion 1", "Second take 1", "Third take 1"]}]
        assert len(asked[4]["turns"]) == 4
        # It scrolls: the newest suggestion is at the bottom, in view.
        app.page.wait_for_function("""() => { const t = document.getElementById('pd-thread');
            const last = [...t.querySelectorAll('.pd-line')].pop().getBoundingClientRect(), box = t.getBoundingClientRect();
            return t.scrollHeight > t.clientHeight && last.bottom <= box.bottom + 1 && last.top >= box.top - 1; }""",
                                   timeout=3000)
        # Choose this on an earlier take: saved as the description at once, and the dialog closes.
        assert app.page.locator("#pd-thread .pd-use").first.text_content() == "Choose this"
        assert saved == []
        app.page.locator("#pd-thread .pd-line .pd-use").nth(4).click()
        app.page.wait_for_function("() => !document.getElementById('pm-overlay').classList.contains('show')")
        for _ in range(60):
            if saved:
                break
            app.page.wait_for_timeout(50)
        assert saved == [{"encoded": "proj-bikes", "text": "Second take 2"}]
        # Saved: the work in progress is let go.
        assert app.eval("() => localStorage.getItem('vnDescDraft:proj-bikes')") is None
        assert not app.errors, app.errors
    finally:
        app.close()


def test_clicking_away_asks_first_and_the_work_is_there_when_you_come_back(browser):
    from tests._fake_app import FakeApp, fake_sessions, PROJECT, CWD
    projects = [{"encoded": "proj-bikes", "display": "C:/test/bikes", "custom_name": "Bikes", "session_count": 3,
                 "description": "Bike shop orders", "description_by": "auto"},
                {"encoded": PROJECT, "display": CWD, "custom_name": "Gamma", "session_count": 2}]

    def suggest(req):
        return 200, {"ok": True, "suggestions": ["Repairs and parts for bike shops", "The bike shop back office"]}

    app = FakeApp(browser, fake_sessions(2), extra_routes={
        "/api/projects": lambda req: (200, [dict(p) for p in projects]),
        "/api/project-description/suggest": suggest})
    try:
        app.page.evaluate("() => { localStorage.removeItem('vnDescDraft:proj-bikes'); describeProjectOverlay('proj-bikes', 'Bikes'); }")
        app.page.click("#pd-help")
        # Nothing done yet: a click outside just closes.
        app.page.mouse.click(5, 5)
        app.page.wait_for_function("() => !document.getElementById('pm-overlay').classList.contains('show')")
        app.page.evaluate("() => describeProjectOverlay('proj-bikes', 'Bikes')")
        app.page.click("#pd-help")
        app.page.fill("#pd-ask", "say what it is")
        app.page.press("#pd-ask", "Enter")
        app.page.wait_for_selector("#pd-thread .pd-line")
        app.page.fill("#pd-input", "The bike shop back office")
        app.page.fill("#pd-ask", "half a thought")
        # With work in it, a click outside asks first and Keep editing stays.
        app.page.mouse.click(5, 5)
        app.page.wait_for_selector("#pd-confirm:not([hidden])")
        assert app.eval("() => document.getElementById('pm-overlay').classList.contains('show')")
        app.page.click("#pd-keep")
        assert app.page.is_hidden("#pd-confirm") and app.page.input_value("#pd-ask") == "half a thought"
        # Escape asks too; Close goes.
        app.page.keyboard.press("Escape")
        app.page.wait_for_selector("#pd-confirm:not([hidden])")
        app.page.click("#pd-close")
        app.page.wait_for_function("() => !document.getElementById('pm-overlay').classList.contains('show')")
        # Coming back: the line, the chat and the half-typed request are as they were.
        app.page.evaluate("() => describeProjectOverlay('proj-bikes', 'Bikes')")
        app.page.wait_for_selector("#pd-thread .pd-line")
        assert app.page.is_visible("#pd-panel")
        assert app.page.input_value("#pd-input") == "The bike shop back office"
        assert app.page.text_content("#pd-thread .pd-me") == "say what it is"
        assert app.page.locator("#pd-thread .pd-line-text").count() == 2
        assert app.page.input_value("#pd-ask") == "half a thought"
        # Start over lets it go.
        app.page.click("#pd-restart")
        assert app.page.locator("#pd-thread .pd-line").count() == 0
        assert app.page.input_value("#pd-input") == "Bike shop orders"
        assert app.eval("() => localStorage.getItem('vnDescDraft:proj-bikes')") is None
        app.page.mouse.click(5, 5)
        app.page.wait_for_function("() => !document.getElementById('pm-overlay').classList.contains('show')")
        assert not app.errors, app.errors
    finally:
        app.close()


FAKE_MIC = """
window.__recs = [];
class FakeRecognition {
  constructor() { window.__recs.push(this); }
  start() { setTimeout(() => this.onstart && this.onstart(), 0); }
  stop() { setTimeout(() => this.onend && this.onend(), 0); }
  say(text) {
    const r = [{ transcript: text }]; r.isFinal = true;
    this.onresult && this.onresult({ resultIndex: 0, results: [r] });
  }
}
window.SpeechRecognition = window.webkitSpeechRecognition = FakeRecognition;
try { localStorage.setItem('vnVoiceLocal', 'off'); } catch (e) {}
"""


def test_the_request_can_be_spoken_and_stopping_asks_for_the_suggestion(browser):
    from tests._fake_app import FakeApp, fake_sessions, PROJECT, CWD
    projects = [{"encoded": "proj-bikes", "display": "C:/test/bikes", "custom_name": "Bikes", "session_count": 3,
                 "description": "Bike shop orders", "description_by": "auto"},
                {"encoded": PROJECT, "display": CWD, "custom_name": "Gamma", "session_count": 2}]
    asked = []

    def suggest(req):
        asked.append(json.loads(req.post_data or "{}"))
        return 200, {"ok": True, "suggestion": "Spoken suggestion", "suggestions": ["Spoken suggestion"]}

    app = FakeApp(browser, fake_sessions(2), init=FAKE_MIC, extra_routes={
        "/api/projects": lambda req: (200, [dict(p) for p in projects]),
        "/api/project-description/suggest": suggest})
    try:
        if app.eval("() => _voiceMode()") != "webspeech":
            pytest.skip("this page picks another voice engine")
        app.page.evaluate("() => describeProjectOverlay('proj-bikes', 'Bikes')")
        app.page.click("#pd-help")
        assert app.page.get_attribute("#pd-voice", "title") == "Voice input"
        app.page.click("#pd-voice")
        app.page.wait_for_function("() => window.__recs.length === 1 && document.getElementById('pd-voice').classList.contains('recording')")
        app.page.evaluate("() => window.__recs[0].say('lead with the supplier imports')")
        assert app.page.input_value("#pd-ask") == "lead with the supplier imports"
        app.page.click("#pd-voice")          # stop: asks for the suggestion
        app.page.wait_for_selector("#pd-thread .pd-line")
        assert asked and asked[0]["ask"] == "lead with the supplier imports"
        assert app.page.text_content("#pd-thread .pd-line-text") == "Spoken suggestion"
        # Closing the dialog while listening stops the microphone.
        app.page.click("#pd-voice")
        app.page.wait_for_function("() => window.__recs.length === 2")
        app.page.click("#pd-cancel")
        assert app.eval("() => !_activeRecognition")
        assert not app.errors, app.errors
    finally:
        app.close()


def test_the_written_line_uses_the_name_the_person_gave_the_project(project, monkeypatch):
    monkeypatch.setattr(pd._cfg, "_load_project_names", lambda: {"bikes": "Spokes"})
    seen = {}
    pd.describe("bikes", "full", ask=lambda s, p: seen.update(prompt=p) or "Spokes repair bookings and parts ordering", now=1)
    assert "The project is called Spokes; use that name" in seen["prompt"]
