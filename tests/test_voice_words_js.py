"""Voice words in the browser: the real src/web/static/js/voice-words.js, run in
headless Chromium with the network faked, fixing final dictated text.

The list itself (seeds, the person's entries, the routes) is tested in
tests/test_voice_words.py. Every name here is made up.
"""

import json
import re
from pathlib import Path

import pytest

from tests._browser import shared_browser_scope

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "src" / "web" / "static" / "js"
WORDS_JS = (JS / "voice-words.js").read_text(encoding="utf-8")

ENTRIES = [
    {"write": "AlphaNode", "hear": ["alpha node", "alpha note", "alpha nod"], "source": "seed"},
    {"write": "BetaHub", "hear": ["beta hub"], "source": "seed"},
    {"write": "BetaHubTools", "hear": ["beta hub tools"], "source": "seed"},
    {"write": "Claude Code", "hear": ["claude code", "cloud code"], "source": "seed"},
    {"write": "GitHub", "hear": ["git hub"], "source": "seed"},
]


def _page(reply, status=200, opted_out=False, fail=False):
    """A blank page with a fake fetch answering the list route, a stand-in
    localStorage, and the real voice-words.js."""
    return f"""<!doctype html><html><head><meta charset="utf-8"></head><body>
<script>
  window.__calls = [];
  window.__events = [];
  window.addEventListener('vn:voice-fixed', (e) => window.__events.push(e.detail));
  const store = {{ vnVoiceWords: {json.dumps('off' if opted_out else '')} }};
  Object.defineProperty(window, 'localStorage', {{ configurable: true, value: {{
    getItem: (k) => (k in store && store[k] !== '' ? store[k] : null),
    setItem: (k, v) => {{ store[k] = String(v); }},
  }} }});
  window.fetch = (url, opts) => {{
    window.__calls.push({{ url, method: (opts && opts.method) || 'GET', body: opts && opts.body }});
    if ({json.dumps(fail)}) return Promise.reject(new TypeError('Failed to fetch'));
    return Promise.resolve({{ status: {status}, ok: {status} >= 200 && {status} < 300,
                             json: () => Promise.resolve({json.dumps(reply)}) }});
  }};
</script>
<script>{WORDS_JS}</script>
</body></html>"""


@pytest.fixture(scope="module")
def browser():
    with shared_browser_scope() as b:
        yield b


def _open(browser, entries=ENTRIES, enabled=True, **kw):
    pg = browser.new_page()
    pg.set_content(_page({"ok": True, "enabled": enabled, "entries": entries}, **kw))
    pg.evaluate("() => window.VNVoiceWords.load()")
    return pg


def _fix(pg, text):
    return pg.evaluate("(t) => window.VNVoiceWords.fix(t)", text)


def _text(pg, text):
    return _fix(pg, text)["text"]


@pytest.fixture
def pg(browser):
    page = _open(browser)
    yield page
    page.close()


# ---------------------------------------------------------------- what is fixed

def test_a_heard_phrase_is_written_the_way_the_name_is_spelled(pg):
    out = _fix(pg, "open alpha note please")
    assert out == {"text": "open AlphaNode please",
                   "fixes": [{"from": "alpha note", "to": "AlphaNode", "index": 5}]}
    assert _text(pg, "push it to git hub") == "push it to GitHub"
    assert _text(pg, "alpha nod and cloud code") == "AlphaNode and Claude Code"


def test_any_letter_case_is_heard_and_nothing_else_is_recapitalised(pg):
    assert _text(pg, "Alpha Node is up") == "AlphaNode is up"
    assert _text(pg, "ALPHA NOTE") == "AlphaNode"
    assert _text(pg, "hello. alpha node rocks, ok") == "hello. AlphaNode rocks, ok"


def test_punctuation_around_a_phrase_stays(pg):
    assert _text(pg, "(alpha node), then 'alpha note'.") == "(AlphaNode), then 'AlphaNode'."
    assert _text(pg, "is it git hub? yes: git hub!") == "is it GitHub? yes: GitHub!"
    assert _text(pg, "\u201calpha note\u201d") == "\u201cAlphaNode\u201d"


def test_a_hyphen_or_several_spaces_between_the_words(pg):
    for heard in ["alpha-node", "alpha   node", "alpha - node", "alpha\u2011note"]:
        assert _text(pg, f"see {heard} now") == "see AlphaNode now", heard
    assert _text(pg, "alpha\nnode") == "alpha\nnode"            # a line break is not a gap


def test_whole_words_only(pg):
    for text in ["alpha nodes", "betaalpha node", "alpha node2", "\u00e9alpha node", "xgit hub"]:
        assert _fix(pg, text) == {"text": text, "fixes": []}, text


def test_links_paths_and_identifiers_are_left_alone(pg):
    for text in [
        "open https://example.test/alpha node",
        "see /tmp/alpha note",
        "C:\\work\\alpha node",
        "the alpha node/readme file",
        "my_alpha node",
        "alpha node_v2",
        "file alpha.note here",
        "run alpha note.js",
    ]:
        assert _fix(pg, text) == {"text": text, "fixes": []}, text
    # A link elsewhere in the sentence does not stop a fix in plain words.
    assert _text(pg, "alpha node is at https://example.test") == "AlphaNode is at https://example.test"


def test_the_longest_heard_phrase_wins(pg):
    assert _text(pg, "open beta hub tools now") == "open BetaHubTools now"
    assert _text(pg, "open beta hub now") == "open BetaHub now"


def test_fixing_fixed_text_changes_nothing(pg):
    for text in ["open alpha note", "cloud code on git hub", "Claude Code", "beta hub tools"]:
        once = _fix(pg, text)["text"]
        assert _fix(pg, once) == {"text": once, "fixes": []}, text


def test_several_fixes_report_where_each_written_form_starts(pg):
    out = _fix(pg, "alpha note, git hub and beta hub")
    assert out["text"] == "AlphaNode, GitHub and BetaHub"
    for f in out["fixes"]:
        assert out["text"][f["index"]:f["index"] + len(f["to"])] == f["to"]
    assert [f["from"] for f in out["fixes"]] == ["alpha note", "git hub", "beta hub"]


def test_written_forms_are_written_literally(browser):
    # A written form with replacement patterns in it is text, never a pattern.
    pg = _open(browser, [{"write": "Cost$&Co$'", "hear": ["cost co"], "source": "yours"}])
    assert _text(pg, "ask cost co today") == "ask Cost$&Co$' today"
    pg.close()


def test_a_persons_entry_beats_a_seed_with_the_same_heard_form(browser):
    pg = _open(browser, [{"write": "AlphaNote", "hear": ["alpha note"], "source": "yours"}] + ENTRIES)
    assert _text(pg, "alpha note and alpha node") == "AlphaNote and AlphaNode"
    pg.close()


def test_the_list_the_server_builds_is_applied(browser, tmp_path, monkeypatch):
    """The entries the Python module serves for made-up projects, end to end."""
    from web import voice_words as vw
    monkeypatch.setattr(vw, "WORDS_PATH", tmp_path / "voice_words.json")
    monkeypatch.setattr(vw, "_project_names", lambda: ["GammaLab", "DeltaNode", "plain-folder"])
    vw.add("cooper netties", "Kubernetes")
    pg = _open(browser, vw.entries())
    assert _text(pg, "open delta note in gamma lab") == "open DeltaNode in GammaLab"
    assert _text(pg, "cooper netties on git hub") == "Kubernetes on GitHub"
    assert _text(pg, "a plain folder") == "a plain folder"
    pg.close()


# ---------------------------------------------------------------- the record and the event

def test_a_fix_is_recorded_and_announced(pg):
    assert pg.evaluate("() => window.VNVoiceWords.last") is None
    _fix(pg, "nothing to fix here")
    assert pg.evaluate("() => window.__events.length") == 0
    _fix(pg, "open alpha note")
    last = pg.evaluate("() => window.VNVoiceWords.last")
    assert last["before"] == "open alpha note" and last["after"] == "open AlphaNode"
    assert last["fixes"] == [{"from": "alpha note", "to": "AlphaNode", "index": 5}]
    assert isinstance(last["at"], (int, float)) and last["at"] > 0
    assert pg.evaluate("() => window.__events") == [last]


# ---------------------------------------------------------------- off and absent

def test_this_device_can_opt_out(browser):
    pg = _open(browser, opted_out=True)
    assert pg.evaluate("() => window.VNVoiceWords.enabled()") is False
    assert _fix(pg, "open alpha note") == {"text": "open alpha note", "fixes": []}
    assert pg.evaluate("() => window.__events.length") == 0
    pg.close()


def test_the_preference_off_fixes_nothing(browser):
    pg = _open(browser, enabled=False)
    assert pg.evaluate("() => window.VNVoiceWords.enabled()") is False
    assert _text(pg, "open alpha note") == "open alpha note"
    pg.close()


@pytest.mark.parametrize("kw", [{"status": 404}, {"status": 500}, {"fail": True}])
def test_an_older_or_unreachable_server_means_no_fixes_and_no_error(browser, kw):
    pg = browser.new_page()
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.set_content(_page({"ok": True, "enabled": True, "entries": ENTRIES}, **kw))
    assert pg.evaluate("() => window.VNVoiceWords.load()") == []
    assert _fix(pg, "open alpha note") == {"text": "open alpha note", "fixes": []}
    assert errors == []
    pg.close()


def test_anything_but_text_comes_back_unchanged(pg):
    for value in ["", None, 5]:
        assert pg.evaluate("(v) => window.VNVoiceWords.fix(v).text === v", value) is True


# ---------------------------------------------------------------- loading and editing

def test_the_list_is_loaded_once_on_start_and_again_on_focus_at_most_once_a_minute(pg):
    gets = "() => window.__calls.filter((c) => c.method === 'GET').length"
    loaded = pg.evaluate(gets)
    assert loaded >= 1                                    # on start (the test helper may load once more)
    pg.evaluate("() => window.dispatchEvent(new Event('focus'))")
    assert pg.evaluate(gets) == loaded
    pg.evaluate("() => { const real = Date.now; Date.now = () => real() + 61000;"
                " window.dispatchEvent(new Event('focus')); Date.now = real; }")
    assert pg.evaluate(gets) == loaded + 1


def test_add_and_remove_send_the_entry_and_take_the_new_list(pg):
    pg.evaluate("() => window.VNVoiceWords.add('beta hop', 'BetaHub')")
    pg.evaluate("() => window.VNVoiceWords.remove('beta hop')")
    calls = pg.evaluate("() => window.__calls.filter((c) => c.method !== 'GET')")
    assert [(c["url"], c["method"], json.loads(c["body"])) for c in calls] == [
        ("/api/voice-words", "POST", {"hear": "beta hop", "write": "BetaHub"}),
        ("/api/voice-words", "DELETE", {"hear": "beta hop"}),
    ]


def test_a_refused_add_returns_the_servers_plain_error(browser):
    pg = browser.new_page()
    pg.set_content(_page({"ok": False, "error": "The heard words are too long."}, status=400))
    out = pg.evaluate("() => window.VNVoiceWords.add('x', 'y')")
    assert out == {"ok": False, "error": "The heard words are too long."}
    pg.close()


# ---------------------------------------------------------------- where voice.js uses it

def test_voice_js_fixes_final_text_only():
    """Every engine's final text passes through the fix; live captions never do."""
    src = (JS / "voice.js").read_text(encoding="utf-8")
    assert len(re.findall(r"_voiceWordsFix\(", src)) == 3       # the helper + two commit points
    # The browser recognizer: in commitTranscript, before the box is written and sent.
    commit = src[src.index("const commitTranscript = (text) => {"):]
    commit = commit[:commit.index("textarea.value = text;")]
    assert "_voiceWordsFix(" in commit
    # SpeechNode capture (and the on-device engine, which shares it): in commitSend.
    send = src[src.index("const commitSend = (text) => {"):]
    send = send[:send.index("const joined =")]
    assert "_voiceWordsFix(t)" in send
    # The live caption handler writes raw words.
    onresult = src[src.index("recognition.onresult"):src.index("recognition.onend")]
    assert "_voiceWordsFix" not in onresult and "VNVoiceWords" not in onresult


def test_voice_words_js_uses_no_computed_string_replacement():
    for m in re.finditer(r"\.replace\(([^;]*)", WORDS_JS):
        args = m.group(1)
        second = args.split(",", 1)[1].strip() if "," in args else ""
        assert second.startswith(("'", '"', "(")) or second.startswith("() =>"), m.group(0)
