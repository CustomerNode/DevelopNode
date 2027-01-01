"""One session reads another's status and latest summary, and nothing more.

``src/web/session_read.py`` holds what is read (an allow-list of the
summary's fields), ``GET /api/session-read`` serves it, and
``scripts/session_read.py`` is the command a session runs.  Reading is the
only permission here: nothing in any of the three sends a message, passes
work or starts a session, and a read changes nothing.
"""

import importlib.util
import json
import re
from pathlib import Path

import pytest

from tests.test_feed_api import (DECIDE, WORKING, _card, _iso, _msg, _with_card, _write,  # noqa: F401 - fixtures
                                 app, project, projects_root)
from web import session_read as sr

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("vn_session_read_cli", REPO / "scripts" / "session_read.py")
cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cli)

# A summary carrying everything a summary can: what may be read, and what may not.
RICH = _card(
    type="done", stands="applied", title="Import the orders", headline="The order import reads the new file layout.",
    you_asked="make the import read the new layout", answer="The import reads both layouts.",
    status={"done": ["Reads the new layout", "Keeps the old one"], "remaining": ["The refund column"], "broken": []},
    needs={"kind": "none", "why": "Finished.", "next": "Nothing planned.",
           "replies": [{"key": "A", "label": "Ship it", "reply": "Ship the import now"}],
           "look": [{"label": "The page", "kind": "link", "url": "/static/scratch/import.html"}]},
    links=[{"label": "The import page", "kind": "link", "url": "/static/scratch/import.html"}],
    freeform="A long free reply about the import.", explained="## What\n\n" + "Plain words. " * 30,
    full_answer="## Detail\n\nThe long version of the import's summary.",
    deliverable={"kind": "notes", "title": "Notes", "body": "The private notes of the import."},
    approval={"id": "sg-1", "what": "a safeguard"}, zoom={"big": "Orders", "task": "Import", "now": "Done"},
    a_field_added_later="not on the list, so not read",
)


@pytest.fixture()
def seeded(projects_root, project):
    proj = projects_root / project
    _write(proj, "aaaa1111-import", [_msg("user", "make the import read the new layout", _iso(30), "aaaa1111-import"),
                                     _msg("assistant", _with_card("Done.", RICH), _iso(20), "aaaa1111-import")])
    _write(proj, "bbbb2222-form", [_msg("user", "build the payment form", _iso(40), "bbbb2222-form"),
                                   _msg("assistant", _with_card("Three fields.", DECIDE), _iso(10), "bbbb2222-form")])
    _write(proj, "cccc3333-night", [_msg("user", "rebuild the report", _iso(70), "cccc3333-night"),
                                    _msg("assistant", _with_card("Running.", WORKING), _iso(65), "cccc3333-night")])
    # No summary at all: not in the feed, still a session that can be named.
    _write(proj, "dddd4444-plain", [_msg("user", "hello", _iso(5), "dddd4444-plain"),
                                    _msg("assistant", "hi there", _iso(4), "dddd4444-plain")])
    return proj


def _get(app, project, **args):
    q = "&".join(f"{k}={v}" for k, v in dict(project=project, **args).items())
    return app.test_client().get("/api/session-read?" + q)


def _one(app, project, who, **args):
    r = _get(app, project, who=who, **args)
    assert r.status_code == 200, r.get_data(as_text=True)
    return r.get_json()["session"]


# ── What is read: the list, and nothing off it ─────────────────────────────

class TestWhatIsRead:
    def test_the_readable_part_of_a_summary(self):
        s = sr.summary_of(RICH)
        assert s == {
            "type": "done", "stands": "applied", "you_asked": "make the import read the new layout",
            "title": "Import the orders", "headline": "The order import reads the new file layout.",
            "answer": "The import reads both layouts.", "what_was_done": "Added Archive.", "checked": "Ran the tests.",
            "status": {"done": ["Reads the new layout", "Keeps the old one"], "remaining": ["The refund column"]},
            "needs": {"kind": "none", "why": "Finished.", "next": "Nothing planned."},
        }

    def test_the_list_of_what_is_read(self):
        """Widening what one session reads of another is a change to this
        list, made on purpose, here as well as in the module."""
        assert sr.SUMMARY_TEXT == ("type", "stands", "you_asked", "title", "headline", "answer", "what_was_done", "checked")
        assert sr.FULL_TEXT == ("full_answer",)
        assert sr.STATUS_LISTS == ("done", "remaining", "broken")
        assert sr.NEEDS_TEXT == ("kind", "ask", "why", "next")

    def test_nothing_off_the_list_is_read(self):
        text = json.dumps(sr.summary_of(RICH, full=True))
        for never in ("Ship the import now", "Ship it", "/static/scratch", "free reply", "Plain words", "private notes",
                      "sg-1", "not on the list", "replies", "links", "look", "deliverable", "freeform", "explained",
                      "approval", "zoom"):
            assert never not in text, never

    def test_the_long_version_only_when_asked(self):
        assert "full_answer" not in sr.summary_of(RICH)
        assert sr.summary_of(RICH, full=True)["full_answer"].startswith("## Detail")

    def test_every_key_of_a_record_is_named_here(self):
        rec = sr.record({"session_id": "s1", "name": "Order import", "label": "Review", "group": "needs", "ts": 5.0,
                         "card": RICH, "state": "idle", "hold": None, "verb": "review", "line": "x", "headline": "y"})
        assert set(rec) == {"id", "name", "status", "group", "last_active", "summary"}
        assert set(rec["summary"]) <= set(sr.SUMMARY_TEXT) | {"status", "needs"}
        assert set(rec["summary"]["status"]) <= set(sr.STATUS_LISTS)
        assert set(rec["summary"]["needs"]) <= set(sr.NEEDS_TEXT)

    def test_long_text_and_long_lists_are_cut(self):
        s = sr.summary_of(_card(answer="x" * 9000, status={"done": ["item %d" % i for i in range(40)]},
                                full_answer="y" * 50000), full=True)
        assert len(s["answer"]) == sr.TEXT_MAX and len(s["status"]["done"]) == sr.LIST_MAX
        assert len(s["full_answer"]) == sr.FULL_MAX

    @pytest.mark.parametrize("card", [None, "text", [], {}, {"links": [{"url": "/x"}]},
                                      {"title": 5, "status": "done", "needs": ["a"]}])
    def test_what_is_not_a_summary_reads_as_none(self, card):
        assert sr.summary_of(card) is None

    def test_the_module_holds_nothing_to_act_with(self):
        """Reading only: no write, no request, no way to reach a session."""
        src = (REPO / "src" / "web" / "session_read.py").read_text(encoding="utf-8")
        code = re.sub(r'""".*?"""', "", src, flags=re.S)
        for word in ("import os", "import subprocess", "open(", "write", "request", "urllib", "socket", "session_manager",
                     "start_session", "send_message", "emit("):
            assert word not in code, word


# ── Naming a session ───────────────────────────────────────────────────────

class TestNaming:
    RECS = [{"id": "aaaa1111-import", "name": "Order import"}, {"id": "bbbb2222-form", "name": "Payment form"},
            {"id": "dddd4444-plain", "name": "Order notes"}, {"id": "aaaa9999-other", "name": "Refunds"}]

    @pytest.mark.parametrize("who,want", [
        ("bbbb2222-form", "bbbb2222-form"),          # its id
        ("BBBB2222", "bbbb2222-form"),               # a leading part of its id
        ("payment form", "bbbb2222-form"),           # its whole name, any capitals
        ("paym", "bbbb2222-form"),                   # a part only one session has
        ("Order import", "aaaa1111-import"),         # a whole name wins over a part shared with another
        ("refunds", "aaaa9999-other"),
    ])
    def test_one_session(self, who, want):
        one, could_be = sr.pick(self.RECS, who)
        assert one["id"] == want and could_be == []

    def test_a_name_that_fits_several_names_them_all(self):
        one, could_be = sr.pick(self.RECS, "order")
        assert one is None and [r["id"] for r in could_be] == ["aaaa1111-import", "dddd4444-plain"]
        one, could_be = sr.pick(self.RECS, "aaaa11")
        assert one["id"] == "aaaa1111-import"
        one, could_be = sr.pick(self.RECS, "aaaa")             # too short to be a part of an id
        assert one is None and could_be == []

    @pytest.mark.parametrize("who", ["", "   ", "nothing like it"])
    def test_no_session(self, who):
        assert sr.pick(self.RECS, who) == (None, [])


# ── The route ──────────────────────────────────────────────────────────────

class TestTheRoute:
    def test_every_session_of_the_project_with_its_status(self, app, project, seeded):
        r = _get(app, project)
        assert r.status_code == 200
        got = {s["id"]: s for s in r.get_json()["sessions"]}
        assert set(got) == {"aaaa1111-import", "bbbb2222-form", "cccc3333-night", "dddd4444-plain"}
        assert got["aaaa1111-import"]["status"] == "Review" and got["aaaa1111-import"]["group"] == "needs"
        assert got["bbbb2222-form"]["status"] == "Decide"
        assert got["cccc3333-night"]["status"] == "Waiting" and got["cccc3333-night"]["group"] == "working"
        assert got["dddd4444-plain"]["status"] == "No summary yet" and got["dddd4444-plain"]["summary"] is None
        assert got["bbbb2222-form"]["summary"]["needs"] == {
            "kind": "decision", "ask": "Which card-number field goes on the form?", "why": "w", "next": "n"}
        assert all("full_answer" not in (s["summary"] or {}) for s in got.values())      # a list never carries the long text

    def test_one_session_by_its_id_and_the_long_version_on_request(self, app, project, seeded):
        one = _one(app, project, "aaaa1111-import")
        assert one["summary"]["headline"] == "The order import reads the new file layout."
        assert "full_answer" not in one["summary"]
        assert _one(app, project, "aaaa1111", full="1")["summary"]["full_answer"].startswith("## Detail")

    def test_the_answer_carries_nothing_off_the_list(self, app, project, seeded):
        text = _get(app, project, who="aaaa1111-import", full="1").get_data(as_text=True)
        for never in ("Ship the import now", "/static/scratch", "free reply", "private notes", "sg-1", "not on the list"):
            assert never not in text, never

    def test_live_work_reads_as_working_the_way_the_person_sees_it(self, app, project, seeded):
        app.session_manager.get_all_states.return_value = [
            {"session_id": "aaaa1111-import", "state": "working", "cwd": ""},
            {"session_id": "bbbb2222-form", "state": "waiting", "cwd": ""}]
        assert _one(app, project, "aaaa1111-import")["status"] == "Working"
        assert _one(app, project, "bbbb2222-form")["status"] == "Approve"

    def test_the_askers_own_row_is_marked(self, app, project, seeded):
        rows = _get(app, project, asker="bbbb2222-form").get_json()["sessions"]
        assert [r["id"] for r in rows if r.get("you")] == ["bbbb2222-form"]

    def test_a_name_that_is_not_clear_changes_nothing_and_lists_the_sessions(self, app, project, seeded):
        r = _get(app, project, who="zzzz-nobody")
        assert r.status_code == 404 and r.get_json()["code"] == "none" and len(r.get_json()["sessions"]) == 4
        assert all(set(s) == {"id", "name", "status"} for s in r.get_json()["sessions"])

    @pytest.mark.parametrize("given", ["", "C--Users-test-Documents-nowhere"])
    def test_the_project_has_to_be_named_and_real(self, app, project, seeded, given):
        r = app.test_client().get("/api/session-read?project=" + given)
        assert r.status_code == 404 and r.get_json()["code"] == "unknown_project"

    def test_a_project_that_is_a_path_is_refused_by_the_app_itself(self, app, project, seeded):
        r = app.test_client().get("/api/session-read?project=../elsewhere")
        assert r.status_code == 400 and "sessions" not in (r.get_json(silent=True) or {})

    def test_it_is_a_read_and_only_a_read(self, app, project, seeded):
        before = {p.name: (p.stat().st_mtime_ns, p.stat().st_size) for p in seeded.iterdir()}
        for method in ("post", "put", "patch", "delete"):
            assert getattr(app.test_client(), method)(f"/api/session-read?project={project}").status_code == 405
        _get(app, project)
        _one(app, project, "aaaa1111-import", full="1")
        assert {p.name: (p.stat().st_mtime_ns, p.stat().st_size) for p in seeded.iterdir()} == before
        sm = app.session_manager
        for name in ("start_session", "send_message", "close_session", "interrupt_session"):
            assert not getattr(sm, name).called, name


# ── The command ────────────────────────────────────────────────────────────

def _transport(client, seen=None, older=False):
    def call(method, path, body):
        if seen is not None:
            seen.append((method, path, body))
        if older and path.startswith("/api/session-read"):
            return 404, None                                  # a web server that predates the route
        r = client.open(path, method=method)
        return r.status_code, r.get_json(silent=True)
    return call


def run(app, project, *argv, seen=None, older=False, asker=""):
    lines = []
    code = cli.main(["--encoded", project, *argv], call=_transport(app.test_client(), seen, older),
                    out=lambda s="": lines.append(str(s)), asker=asker)
    return code, "\n".join(lines)


class TestTheCommand:
    def test_the_list(self, app, project, seeded):
        code, said = run(app, project, "list", asker="bbbb2222-form")
        assert code == 0 and "Sessions of this project (4):" in said
        # A session nobody named reads by what it was first asked.
        assert re.search(r'Review\s+"make the import read the new layout"', said)
        assert re.search(r'Decide\s+"build the payment form"  \(this session\)', said)
        assert "asks: Which card-number field goes on the form?" in said
        assert "(this session)" in said and said.count("(this session)") == 1
        assert "Read only: nothing was sent to any session, and it was not told." in said

    def test_a_long_list_leads_with_the_sessions_in_play(self, app, project, seeded, monkeypatch):
        monkeypatch.setattr(cli, "LIST_SHOWN", 2)
        code, said = run(app, project, "list")
        assert code == 0 and "Sessions of this project (4):" in said
        assert "... and 2 more, longer idle.  list --all shows every one." in said
        assert "build the payment form" in said and "hello" not in said          # what needs the person comes first
        code, said = run(app, project, "list", "--all")
        assert code == 0 and "more, longer idle" not in said and '"hello"' in said

    def test_one_session_reads_as_a_person_would_say_it(self, app, project, seeded):
        code, said = run(app, project, "show", "aaaa1111-import")
        assert code == 0
        for line in ("Its latest summary:", "  It was asked: make the import read the new layout",
                     "  Import the orders. The order import reads the new file layout.",
                     "  Where it stands: finished and checked; what was asked for is in place.",
                     "  In short: The import reads both layouts.", "  Done:", "    - Reads the new layout",
                     "  Remaining:", "    - The refund column", "  Next, by its own account: Nothing planned.",
                     "  What it did: Added Archive.", "  What it checked: Ran the tests.",
                     "Read only: nothing was sent to that session, and it was not told."):
            assert line in said, line
        assert "Broken" not in said and "The long version" not in said and "Ship" not in said

    def test_what_it_waits_on_the_person_for(self, app, project, seeded):
        code, said = run(app, project, "show", "bbbb2222")
        assert code == 0 and "  It waits on the person (decision): Which card-number field goes on the form?" in said

    def test_the_long_version_on_request(self, app, project, seeded):
        code, said = run(app, project, "show", "aaaa1111-import", "--full")
        assert code == 0 and "  The long version:" in said and "    The long version of the import's summary." in said

    def test_a_working_session_says_its_summary_is_from_before(self, app, project, seeded):
        app.session_manager.get_all_states.return_value = [{"session_id": "aaaa1111-import", "state": "working", "cwd": ""},
                                                           {"session_id": "eeee5555-new", "state": "working", "cwd": ""}]
        code, said = run(app, project, "show", "aaaa1111-import")
        assert code == 0 and "It is working now, so this summary is from before its current work." in said
        code, said = run(app, project, "show", "eeee5555-new")
        assert code == 0 and "It is working on a request now and has written no summary of it yet." in said

    def test_a_session_with_no_summary(self, app, project, seeded):
        code, said = run(app, project, "show", "dddd4444-plain")
        assert code == 0 and "No summary yet" in said and "It has written no summary yet." in said

    def test_a_name_that_is_not_clear_lists_what_it_could_mean(self, app, project, seeded):
        code, said = run(app, project, "show", "nobody at all")
        assert code == 2 and 'No session is called "nobody at all".' in said and "bbbb2222-form" in said

    def test_json(self, app, project, seeded):
        code, said = run(app, project, "--json", "show", "aaaa1111-import")
        assert code == 0 and json.loads(said)["summary"]["title"] == "Import the orders"
        code, said = run(app, project, "--json", "list")
        assert code == 0 and len(json.loads(said)) == 4

    def test_an_older_web_server_gives_the_same_answer(self, app, project, seeded):
        """A web server that predates the route still has the two listings;
        the command reduces them with the same rule."""
        for argv in (("list",), ("show", "aaaa1111-import"), ("show", "aaaa1111-import", "--full"), ("show", "bbbb2222"),
                     ("show", "dddd4444-plain"), ("show", "nobody at all")):
            new, old = run(app, project, *argv, asker="bbbb2222-form"), run(app, project, *argv, older=True, asker="bbbb2222-form")
            assert new == old, argv
        code, said = run(app, project, "show", "aaaa1111-import", "--full", older=True)
        assert "Ship" not in said and "/static/scratch" not in said and "private notes" not in said

    def test_every_request_it_makes_is_a_read(self, app, project, seeded):
        seen = []
        for argv in (("list",), ("show", "aaaa1111-import", "--full"), ("show", "nobody at all")):
            run(app, project, *argv, seen=seen)
            run(app, project, *argv, seen=seen, older=True)
        assert seen and {m for m, _, _ in seen} == {"GET"} and all(body is None for _, _, body in seen)
        assert {p.split("?")[0] for _, p, _ in seen} == {"/api/session-read", "/api/feed", "/api/sessions"}

    def test_it_has_no_command_that_acts(self):
        """list and show: nothing that sends, passes work or starts a session."""
        assert set(cli.COMMANDS) == {"list", "show"}
        src = (REPO / "scripts" / "session_read.py").read_text(encoding="utf-8")
        assert src.count('self.call("GET"') == 3 and "self.call(" in src
        assert len(re.findall(r"self\.call\(", src)) == 3
        for word in ('"POST"', '"PUT"', '"PATCH"', '"DELETE"', "new-session", "send_message", "start_session", "subsession"):
            assert word not in src, word

    def test_the_app_not_answering_is_said(self, project):
        def down(method, path, body):
            raise cli.Stop("The app did not answer at http://127.0.0.1:1 (refused). Nothing was changed.", 3)
        lines = []
        assert cli.main(["--encoded", project, "list"], call=down, out=lines.append, asker="") == 3
        assert "did not answer" in lines[0]

    def test_help_is_an_answer(self, capsys):
        assert cli.main(["--help"]) == 0
        assert cli.main(["show"]) == 2
        capsys.readouterr()

    def test_last_active_in_plain_words(self):
        now = 1_000_000.0
        assert cli.ago(0, now) == "no activity recorded"
        assert cli.ago(now - 30, now) == "active just now"
        assert cli.ago(now - 600, now) == "last active 10 min ago"
        assert cli.ago(now - 7200, now) == "last active 2 h ago"
        assert cli.ago(now - 4 * 86400, now) == "last active 4 days ago"
