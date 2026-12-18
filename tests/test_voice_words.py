"""Voice words: the list dictation is corrected with (src/web/voice_words.py)
and its routes (src/web/routes/voice_words_api.py).

A recognizer hears a joined name as its parts ("AlphaNode" as "alpha note").
The list pairs what is heard with how it is written: seeds worked out from the
project names and a few public product names, and the person's own entries.
What the browser does with the list: tests/test_voice_words_js.py.

Every name here is made up.
"""

import json
import os

import pytest

from web import voice_words as vw

PROJECTS = ["AlphaNode", "Garden Tools", "ledger-app", "notes"]


@pytest.fixture
def store(tmp_path, monkeypatch):
    """The module with its file in tmp_path and no preferences set."""
    monkeypatch.setattr(vw, "WORDS_PATH", tmp_path / "data" / "voice_words.json")
    monkeypatch.setattr(vw, "get_kanban_config", lambda: {})
    return vw


@pytest.fixture
def words(store, monkeypatch):
    """The same, with made-up projects in place of the project list."""
    monkeypatch.setattr(vw, "_project_names", lambda: list(PROJECTS))
    return vw


def _seed(entries, write):
    found = [e for e in entries if e["write"] == write and e["source"] == "seed"]
    return found[0] if found else None


def _projects(monkeypatch, *names):
    monkeypatch.setattr(vw, "_project_names", lambda: list(names))


# ---------------------------------------------------------------- how a name splits

@pytest.mark.parametrize("name, parts", [
    ("AlphaNode", ["Alpha", "Node"]),
    ("alphaNode", ["alpha", "Node"]),
    ("HTTPServer", ["HTTP", "Server"]),
    ("MyAPIKey", ["My", "API", "Key"]),
    ("ChatGPT", ["Chat", "GPT"]),
    ("Node2", ["Node", "2"]),
    ("Area51Tools", ["Area", "51", "Tools"]),
    ("alphanode", ["alphanode"]),
    ("ALPHA", ["ALPHA"]),
    ("Alpha", ["Alpha"]),
])
def test_a_joined_name_splits_where_capitals_and_digits_show_its_parts(name, parts):
    assert vw.split_name(name) == parts


# ---------------------------------------------------------------- seeds

def test_a_joined_project_name_is_heard_as_its_words_and_their_sound_alikes(words):
    seed = _seed(words.entries(), "AlphaNode")
    assert seed["hear"][0] == "alpha node"          # its own words first
    assert {"alpha note", "alpha nod", "alpha noad"} <= set(seed["hear"])


def test_ordinary_project_names_are_never_seeded(words):
    writes = {e["write"] for e in words.entries()}
    # Two plain words, a hyphenated folder, one plain word: rewriting any of
    # them would change everyday speech.
    assert not writes & {"Garden Tools", "Garden", "Tools", "ledger-app", "ledger", "app", "notes"}


def test_no_seed_ever_rewrites_a_single_word(words, monkeypatch):
    _projects(monkeypatch, "NoteBook", "Area51", "iPhone", "K8s", "HTTPServer", "Plain", "x2")
    seeds = words.seeds()
    assert {"NoteBook", "Area51", "iPhone"} <= {s["write"] for s in seeds}
    for s in seeds:
        assert s["hear"], s
        for heard in s["hear"]:
            assert len(heard.split()) >= 2, (s["write"], heard)
            assert heard == words.clean_hear(heard), heard     # already in the stored form
    assert not {"Plain", "x2"} & {s["write"] for s in seeds}


def test_a_joined_word_inside_a_longer_project_name_is_seeded_alone(words, monkeypatch):
    _projects(monkeypatch, "BetaHub tools")
    writes = {s["write"] for s in words.seeds()}
    assert "BetaHub" in writes and "tools" not in writes and "BetaHub tools" not in writes


def test_a_digit_is_also_heard_as_its_word_and_initials_letter_by_letter(words, monkeypatch):
    _projects(monkeypatch, "Node2", "HTTPServer")
    seeds = words.seeds()
    assert {"node 2", "node two", "note two"} <= set(_seed(seeds, "Node2")["hear"])
    assert set(_seed(seeds, "HTTPServer")["hear"]) == {"http server", "h t t p server"}


def test_a_names_own_words_are_never_given_to_another_names_sound_alike(words, monkeypatch):
    _projects(monkeypatch, "AlphaNode", "AlphaNote")
    seeds = words.seeds()
    assert "alpha note" in _seed(seeds, "AlphaNote")["hear"]
    assert "alpha note" not in _seed(seeds, "AlphaNode")["hear"]
    heard = [h for s in seeds for h in s["hear"]]
    assert len(heard) == len(set(heard)), "one heard form, one way to write it"


def test_heard_forms_are_capped_with_the_names_own_words_first(words):
    forms = words.heard_forms(["Vibe", "Node", "Sync", "Base", "Git", "Site"])
    assert len(forms) == words.MAX_FORMS
    own = "vibe node sync base git site".split()
    assert forms[0] == " ".join(own)
    # Fewest parts swapped first: every one-swap form comes before any two-swap form.
    swapped = [sum(a != b for a, b in zip(form.split(), own)) for form in forms]
    assert swapped == sorted(swapped) and swapped[1] == 1 and swapped[-1] == 2


def test_every_public_name_is_seeded_with_two_or_more_words(words, monkeypatch):
    _projects(monkeypatch)
    seeds = words.seeds()
    assert [s["write"] for s in seeds] == [n.replace("|", "") for n in words.PUBLIC_NAMES]
    assert "cloud code" in _seed(seeds, "Claude Code")["hear"]
    assert _seed(seeds, "Tailscale")["hear"] == ["tail scale", "tale scale"]
    assert "git hub" in _seed(seeds, "GitHub")["hear"]
    assert "|" not in json.dumps(seeds)


def test_a_project_with_a_public_names_spelling_is_listed_once(words, monkeypatch):
    _projects(monkeypatch, "GitHub")
    assert [s["write"] for s in words.seeds()].count("GitHub") == 1


def test_seeds_are_worked_out_each_time_and_never_saved(words, monkeypatch):
    assert _seed(words.entries(), "AlphaNode")
    assert not words.WORDS_PATH.exists()
    _projects(monkeypatch, "BetaHub")
    entries = words.entries()
    assert _seed(entries, "BetaHub") and not _seed(entries, "AlphaNode")


def test_a_project_list_that_cannot_be_read_still_serves_the_rest(words, monkeypatch):
    def broken():
        raise RuntimeError("no project list")
    monkeypatch.setattr(vw, "_project_names", broken)
    words.add("beta hop", "BetaHub")
    entries = words.entries()
    assert entries[0] == {"write": "BetaHub", "hear": ["beta hop"], "source": "yours"}
    assert _seed(entries, "DevelopNode")


def test_project_names_come_from_the_project_pickers_rows(monkeypatch):
    from web.routes import project_api
    rows = [
        {"encoded": "a", "display": "/h/someone/work/AlphaNode", "custom_name": ""},
        {"encoded": "b", "display": "C:\\work\\folder-b\\", "custom_name": "BetaHub"},
        {"encoded": "c", "display": "/h/someone/work/gamma/subprojects/GammaLab", "custom_name": "  "},
        {"encoded": "d", "display": "", "custom_name": ""},
        "not a row",
    ]
    monkeypatch.setattr(project_api, "_listed_projects", lambda: rows)
    # The name the person gave wins; else the folder's own name, never its path.
    assert vw._project_names() == ["AlphaNode", "BetaHub", "GammaLab"]


# ---------------------------------------------------------------- the person's entries

def test_add_saves_the_entry_in_its_stored_form(words):
    assert words.add("  Alpha-Note  ", "  AlphaNode ") == {"hear": "alpha note", "write": "AlphaNode"}
    saved = json.loads(words.WORDS_PATH.read_text(encoding="utf-8"))
    assert saved == {"version": 1, "words": {"alpha note": "AlphaNode"}}
    assert words.user_words() == {"alpha note": "AlphaNode"}


def test_the_persons_entries_come_first_grouped_by_what_is_written(words):
    words.add("beta hop", "BetaHub")
    words.add("cooper netties", "Kubernetes")
    words.add("better hub", "BetaHub")
    assert words.entries()[:2] == [
        {"write": "BetaHub", "hear": ["beta hop", "better hub"], "source": "yours"},
        {"write": "Kubernetes", "hear": ["cooper netties"], "source": "yours"},
    ]


def test_the_same_heard_form_again_replaces_what_it_writes(words):
    words.add("beta hop", "BetaHub")
    words.add("Beta  Hop", "Beta Hub")
    assert words.user_words() == {"beta hop": "Beta Hub"}


def test_a_single_word_is_allowed_in_the_persons_own_entries(words):
    words.add("cloud", "Claude")
    assert {"write": "Claude", "hear": ["cloud"], "source": "yours"} in words.entries()


def test_remove_deletes_only_the_persons_entry(words):
    words.add("beta hop", "BetaHub")
    assert words.remove("Beta-Hop") is True
    assert words.remove("beta hop") is False
    assert words.user_words() == {}
    assert words.remove("alpha node") is False            # a seed is not theirs to delete
    assert "alpha node" in _seed(words.entries(), "AlphaNode")["hear"]


def test_a_persons_entry_beats_a_seed_with_the_same_heard_form(words):
    words.add("alpha note", "Alpha Note")
    entries = words.entries()
    assert entries[0] == {"write": "Alpha Note", "hear": ["alpha note"], "source": "yours"}
    seed = _seed(entries, "AlphaNode")
    assert "alpha note" not in seed["hear"] and "alpha node" in seed["hear"]


def test_an_entry_written_as_heard_stops_a_seed(words):
    for heard in _seed(words.entries(), "AlphaNode")["hear"]:
        words.add(heard, heard)
    entries = words.entries()
    assert _seed(entries, "AlphaNode") is None             # nothing left for the seed to fix
    assert {"write": "alpha node", "hear": ["alpha node"], "source": "yours"} in entries


@pytest.mark.parametrize("hear, write", [
    (None, "AlphaNode"), ("alpha note", None), (5, "AlphaNode"), ("alpha note", ["AlphaNode"]),
    ("", "AlphaNode"), ("   ", "AlphaNode"), ("alpha note", ""), ("alpha note", "   "),
    ("a" * 81, "AlphaNode"), ("alpha note", "A" * 81),
    ("alpha\nnote", "AlphaNode"), ("alpha note", "Alpha\nNode"), ("alpha note", "Alpha\x00Node"),
    ("alpha\tnote", "AlphaNode"), ("alpha note", "Alpha\u200bNode"), ("alpha note", "Alpha\u202eNode"),
    ("alpha/note", "AlphaNode"), ("alpha_note", "AlphaNode"), ("alpha.note", "AlphaNode"),
    ("alpha\\note", "AlphaNode"), ("(alpha|note)", "AlphaNode"), ("---", "AlphaNode"), ("''", "AlphaNode"),
])
def test_bad_input_is_refused_in_plain_words_and_nothing_is_saved(words, hear, write):
    with pytest.raises(words.WordsError) as err:
        words.add(hear, write)
    message = str(err.value)
    assert message and message[0].isupper() and "Traceback" not in message
    assert not words.WORDS_PATH.exists()


def test_each_side_may_be_exactly_eighty_characters(words):
    hear, write = ("ab " * 27).strip()[:80], "W" * 80
    assert len(hear) == 80
    assert words.add(hear, write) == {"hear": hear, "write": write}


def test_letters_of_any_language_and_apostrophes_are_heard_forms(words):
    assert words.add("\u00c9cole N\u0153ud", "\u00c9coleN\u0153ud")["hear"] == "\u00e9cole n\u0153ud"
    assert words.add("o\u2019brien node", "O'BrienNode")["hear"] == "o'brien node"


def test_the_list_holds_at_most_its_limit(words, monkeypatch):
    monkeypatch.setattr(vw, "MAX_ENTRIES", 3)
    for i in range(3):
        words.add(f"heard {i}", f"Written{i}")
    with pytest.raises(words.WordsError, match="full"):
        words.add("heard 3", "Written3")
    words.add("heard 1", "Changed")                       # replacing one is not adding one
    assert words.user_words() == {"heard 0": "Written0", "heard 1": "Changed", "heard 2": "Written2"}
    words.remove("heard 0")
    words.add("heard 3", "Written3")
    assert len(words.user_words()) == 3


def test_the_limit_is_five_hundred_entries_of_eighty_characters():
    assert (vw.MAX_ENTRIES, vw.MAX_CHARS) == (500, 80)


def test_a_save_leaves_no_temp_file_and_a_failed_save_keeps_the_old_list(words, monkeypatch):
    words.add("beta hop", "BetaHub")
    folder = words.WORDS_PATH.parent
    assert sorted(p.name for p in folder.iterdir()) == ["voice_words.json"]

    def refuse(src, dst):
        raise OSError("disk full")
    with monkeypatch.context() as during:
        during.setattr(os, "replace", refuse)
        with pytest.raises(OSError):
            words.add("gamma lap", "GammaLab")
    assert json.loads((folder / "voice_words.json").read_text(encoding="utf-8"))["words"] == {"beta hop": "BetaHub"}
    assert sorted(p.name for p in folder.iterdir()) == ["voice_words.json"]


def test_a_file_that_is_not_the_list_is_moved_aside_not_written_over(words):
    words.WORDS_PATH.parent.mkdir(parents=True)
    words.WORDS_PATH.write_text("{ half a file", encoding="utf-8")
    assert words.user_words() == {}
    assert _seed(words.entries(), "AlphaNode")             # the rest of the list still works
    words.add("beta hop", "BetaHub")
    assert words.user_words() == {"beta hop": "BetaHub"}
    kept = words.WORDS_PATH.with_name("voice_words.json.unreadable")
    assert kept.read_text(encoding="utf-8") == "{ half a file"


def test_rows_a_hand_edit_broke_are_left_out(words):
    words.WORDS_PATH.parent.mkdir(parents=True)
    words.WORDS_PATH.write_text(json.dumps({"version": 1, "words": {
        "Beta Hop": "BetaHub", "bad/heard": "X", "gamma lap": 7, "delta\nrow": "Y", "ok row": "Z\x07"}}),
        encoding="utf-8")
    assert words.user_words() == {"beta hop": "BetaHub"}


# ---------------------------------------------------------------- the preference

def test_the_fixing_is_on_unless_the_preference_is_set_false(words, monkeypatch):
    assert words.enabled() is True
    for value, on in [(False, False), (True, True), (None, True), (0, False)]:
        monkeypatch.setattr(vw, "get_kanban_config", lambda v=value: {"voice_words": v})
        assert words.enabled() is on, value

    def broken():
        raise RuntimeError("no preferences")
    monkeypatch.setattr(vw, "get_kanban_config", broken)
    assert words.enabled() is True


# ---------------------------------------------------------------- routes

@pytest.fixture
def client(store):
    from web import create_app
    from web.routes.voice_words_api import bp
    app = create_app(testing=True)
    if bp.name not in app.blueprints:       # an app that does not register the routes itself
        app.register_blueprint(bp)
    return app.test_client()


def test_get_returns_the_switch_and_the_whole_list(client, words):
    reply = client.get("/api/voice-words")
    assert reply.status_code == 200
    data = reply.get_json()
    assert data["ok"] is True and data["enabled"] is True
    assert _seed(data["entries"], "AlphaNode")["hear"][0] == "alpha node"
    assert _seed(data["entries"], "DevelopNode")
    assert all(set(e) == {"write", "hear", "source"} for e in data["entries"])


def test_post_saves_an_entry_into_the_data_file_and_returns_the_new_list(client, words, tmp_path):
    reply = client.post("/api/voice-words", json={"hear": "Beta-Hop", "write": "BetaHub"})
    assert reply.status_code == 200
    data = reply.get_json()
    assert data["ok"] is True and data["entry"] == {"hear": "beta hop", "write": "BetaHub"}
    assert data["entries"][0] == {"write": "BetaHub", "hear": ["beta hop"], "source": "yours"}
    assert words.WORDS_PATH.is_relative_to(tmp_path) and words.WORDS_PATH.is_file()
    assert client.get("/api/voice-words").get_json()["entries"][0]["write"] == "BetaHub"


@pytest.mark.parametrize("body", [
    {}, {"hear": "beta hop"}, {"write": "BetaHub"}, {"hear": "", "write": "BetaHub"},
    {"hear": "beta/hop", "write": "BetaHub"}, {"hear": "beta hop", "write": "Beta\nHub"},
    {"hear": "b" * 81, "write": "BetaHub"}, {"hear": ["beta hop"], "write": "BetaHub"},
    ["beta hop", "BetaHub"], "beta hop",
])
def test_post_refuses_bad_input_with_a_plain_error(client, words, body):
    reply = client.post("/api/voice-words", json=body)
    assert reply.status_code == 400
    data = reply.get_json()
    assert data["ok"] is False and isinstance(data["error"], str) and data["error"]
    assert not words.WORDS_PATH.exists()


def test_post_without_json_is_refused_not_an_error_page(client):
    reply = client.post("/api/voice-words", data="hear=beta", content_type="text/plain")
    assert reply.status_code == 400 and reply.get_json()["ok"] is False


def test_post_says_so_when_the_list_is_full(client, monkeypatch):
    monkeypatch.setattr(vw, "MAX_ENTRIES", 1)
    assert client.post("/api/voice-words", json={"hear": "beta hop", "write": "BetaHub"}).status_code == 200
    reply = client.post("/api/voice-words", json={"hear": "gamma lap", "write": "GammaLab"})
    assert reply.status_code == 400 and "full" in reply.get_json()["error"]


def test_delete_removes_an_entry_and_says_whether_there_was_one(client, words):
    client.post("/api/voice-words", json={"hear": "beta hop", "write": "BetaHub"})
    client.post("/api/voice-words", json={"hear": "gamma lap", "write": "GammaLab"})
    data = client.delete("/api/voice-words", json={"hear": "Beta Hop"}).get_json()
    assert data["ok"] is True and data["removed"] is True
    assert [e["write"] for e in data["entries"] if e["source"] == "yours"] == ["GammaLab"]
    again = client.delete("/api/voice-words", json={"hear": "beta hop"})
    assert again.status_code == 200 and again.get_json()["removed"] is False
    assert client.delete("/api/voice-words?hear=gamma%20lap").get_json()["removed"] is True
    assert words.user_words() == {}


@pytest.mark.parametrize("body", [{}, {"hear": ""}, {"hear": 3}, {"hear": "a/b"}, ["beta hop"]])
def test_delete_refuses_bad_input_with_a_plain_error(client, body):
    reply = client.delete("/api/voice-words", json=body)
    assert reply.status_code == 400
    assert reply.get_json()["ok"] is False and reply.get_json()["error"]


def test_a_save_that_fails_is_an_error_reply_not_a_crash(client, monkeypatch):
    def refuse(words, readable):
        raise OSError("disk full")
    monkeypatch.setattr(vw, "_save", refuse)
    reply = client.post("/api/voice-words", json={"hear": "beta hop", "write": "BetaHub"})
    assert reply.status_code == 500
    assert reply.get_json() == {"ok": False, "error": "The word list could not be saved."}


def test_with_the_preference_off_the_list_is_still_served_and_editable(client, words, monkeypatch):
    monkeypatch.setattr(vw, "get_kanban_config", lambda: {"voice_words": False})
    data = client.get("/api/voice-words").get_json()
    assert data["ok"] is True and data["enabled"] is False
    assert _seed(data["entries"], "AlphaNode")
    posted = client.post("/api/voice-words", json={"hear": "beta hop", "write": "BetaHub"}).get_json()
    assert posted["ok"] is True and posted["enabled"] is False


def test_the_routes_seed_from_the_real_project_list(client, tmp_path, monkeypatch):
    """No stand-in for the lister: the rows come from the project picker's own
    route code, reading made-up project folders."""
    from pathlib import Path
    from web.routes import project_api
    projects = tmp_path / "projects"
    home = str(Path.home()).replace("\\", "/")
    folders = {"one": home + "/work/GammaLab", "two": home + "/work/plain-folder"}
    for encoded in folders:
        (projects / encoded).mkdir(parents=True)
        (projects / encoded / "s.jsonl").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(project_api, "_CLAUDE_PROJECTS", projects)
    monkeypatch.setattr(project_api, "_decode_project", lambda name: folders[name])
    monkeypatch.setattr(project_api, "_load_project_names", lambda: {"two": "DeltaForge"})
    entries = client.get("/api/voice-words").get_json()["entries"]
    assert _seed(entries, "GammaLab")["hear"][0] == "gamma lab"
    assert _seed(entries, "DeltaForge")["hear"][0] == "delta forge"
    assert not _seed(entries, "plain-folder") and not _seed(entries, "AlphaNode")
