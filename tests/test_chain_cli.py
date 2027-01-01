"""A plan run as a chain of Workflow tasks (scripts/chain.py), driven against
the app's own routes.

A chain is one task per step of a plan, each waiting on the step before it.
The command makes one from a plan file and reports on it; the board's own
rules do the rest.  So the tests hold it to four things: a plan that cannot
make a chain creates nothing, a chain is read off the board and not off a
record of its own, a link is released only by the person's Complete, and the
command never marks a task or starts a session.
"""
import importlib.util
from pathlib import Path

import pytest

from tests.test_task_waits import _move, _starts, world  # noqa: F401 - fixture
from tests.test_workflow_queue import (PROJECT, _card, _iso, _link, _mk, _msg, _with_card, _write,  # noqa: F401 - fixtures
                                       projects_root)
from web import task_waits as tw
from web.kanban import context_builder

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("vn_chain_cli", REPO / "scripts" / "chain.py")
cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cli)

PLAN = """# Order cleanup

Some words about the plan that belong to no link.

## Import the orders
Read the new file layout and load every order.

## Build the report
Total the orders by week.

```
## not a link: a heading inside a code block
```

## Send the digest
Mail the weekly totals to the team.
"""
NAMES = ["Import the orders", "Build the report", "Send the digest"]


def _transport(client, seen=None):
    def call(method, path, body):
        if seen is not None:
            seen.append((method, path, body))
        r = client.open(path, method=method, json=body) if body is not None else client.open(path, method=method)
        return r.status_code, r.get_json(silent=True)
    return call


def run(client, *argv, seen=None):
    lines = []
    code = cli.main(["--board", PROJECT, *argv], call=_transport(client, seen), out=lambda s="": lines.append(str(s)))
    return code, "\n".join(lines)


@pytest.fixture()
def plan(tmp_path):
    path = tmp_path / "plan.md"
    path.write_text(PLAN, encoding="utf-8")
    return str(path)


def _tasks(client):
    rows = client.get(f"/api/queue?project={PROJECT}").get_json()["tasks"]
    return {r["title"]: r for r in rows}


@pytest.fixture()
def made(world, plan):
    app, client, repo = world
    code, said = run(client, "make", plan)
    assert code == 0, said
    return app, client, repo, {t: r["id"] for t, r in _tasks(client).items()}, said


# ── The plan file ──────────────────────────────────────────────────────────

class TestThePlan:
    def test_links_are_the_second_level_headings_in_order(self):
        got = cli.read_plan(PLAN)
        assert got["name"] == "Order cleanup"
        assert [link["title"] for link in got["links"]] == NAMES
        assert got["links"][0]["brief"] == "Read the new file layout and load every order."
        # A heading inside a code block belongs to the brief it sits in.
        assert "## not a link" in got["links"][1]["brief"]

    def test_a_name_given_on_the_command_line_wins(self):
        assert cli.read_plan(PLAN, name="Spring orders")["name"] == "Spring orders"

    @pytest.mark.parametrize("text, fault", [
        ("# Plan\n\n## Only one\nDo it.\n", "a chain needs at least 2"),
        ("## First\nDo it.\n\n## Second\nThen that.\n", "It has no name"),
        ("# Plan\n\n## First\nDo it.\n\n## first\nAgain.\n", "have the same title"),
        ("# Plan\n\n## First\n\n## Second\nThen that.\n", "has no brief under its heading"),
        ("# Plan\n\n## " + "A long title " * 8 + "\nDo it.\n\n## Second\nThen that.\n", "and the limit is 80"),
        ("# Plan\n\n" + "".join("## Step %d\nDo it.\n\n" % i for i in range(13)), "holds at most 12"),
        ("# Plan\n\n## First\n" + "word " * 1700 + "\n\n## Second\nThen that.\n", "and the limit is 8000"),
    ])
    def test_a_plan_that_cannot_make_a_chain_is_refused_with_the_reason(self, text, fault):
        with pytest.raises(cli.Stop) as e:
            cli.read_plan(text)
        assert e.value.status == 2 and fault in str(e.value) and "Nothing was created." in str(e.value)

    def test_every_fault_is_said_at_once(self):
        with pytest.raises(cli.Stop) as e:
            cli.read_plan("## Only\n")
        said = str(e.value)
        assert "It has no name" in said and "at least 2" in said and "has no brief" in said


# ── What a link's session is told ──────────────────────────────────────────

class TestTheDescription:
    def test_it_opens_with_where_to_read_all_of_it_inside_what_a_session_is_given(self):
        """A session is given only the opening of its task's description, so
        the line that says where the rest is must fit in that opening, at
        the longest it can be."""
        p = {"name": "N", "links": [{"title": "T%d" % i, "brief": "b"} for i in range(cli.MAX_LINKS)]}
        first = cli.description(p, cli.MAX_LINKS, "http://127.0.0.1:65535").splitlines()[0]
        assert first.startswith("Link 12 of 12 in a chain.")
        assert "GET http://127.0.0.1:65535/api/kanban/tasks/<your task id>" in first
        assert len(first) <= context_builder._MAX_DESCRIPTION_CHARS

    def test_a_later_link_is_told_what_releases_it_and_how_to_read_the_link_before(self):
        text = cli.description(cli.read_plan(PLAN), 2, "http://127.0.0.1:5050")
        assert 'Chain: "Order cleanup".' in text
        assert 'starts by itself after the person marks "Import the orders" Complete. Nothing else releases it.' in text
        assert cli.reader_command() + ' show "Import the orders"' in text
        assert 'Marking this task Complete is the person\'s, and it releases the next link, "Send the digest".' in text
        assert text.endswith("What to do:\nTotal the orders by week.\n\n```\n## not a link: a heading inside a code block\n```")

    def test_the_first_and_the_last_link_say_so(self):
        p = cli.read_plan(PLAN)
        assert "This is the first link: it waits on nothing, and the person starts it." in cli.description(p, 1, "b")
        assert "session_read" not in cli.description(p, 1, "b")
        last = cli.description(p, 3, "b")
        assert "This is the last link, so your summary is the whole chain's report." in last
        assert cli.chain_command() + ' report "Send the digest"' in last
        assert "report" not in cli.description(p, 2, "b").split("What to do:")[0]

    def test_the_chain_command_it_names_is_this_one(self):
        exe, script = [part.strip('"') for part in cli.chain_command().split('" "')]
        assert Path(script) == cli.project_folder(str(REPO)) / "scripts" / "chain.py" and Path(script).is_file()

    def test_the_reader_it_names_is_the_real_command(self):
        exe, script = [part.strip('"') for part in cli.reader_command().split('" "')]
        assert Path(script) == cli.project_folder(str(REPO)) / "scripts" / "session_read.py" and Path(script).is_file()
        assert Path(exe).is_file()

    def test_run_from_a_private_copy_it_names_the_projects_own_reader(self, tmp_path, monkeypatch):
        """A description outlives the session that wrote it, and a private
        working copy does not: the path written down is the project's."""
        from shared import working_copy
        monkeypatch.setattr(working_copy, "find", lambda path: {"repo": str(tmp_path / "project")})
        assert '"%s"' % (tmp_path / "project" / "scripts" / "session_read.py").as_posix() in cli.reader_command()


# ── Making a chain ─────────────────────────────────────────────────────────

class TestMaking:
    def test_check_says_what_it_would_make_and_creates_nothing(self, world, plan):
        app, client, repo = world
        seen = []
        code, said = run(client, "check", plan, seen=seen)
        assert code == 0, said
        assert 'The plan "Order cleanup" would make a chain of 3 links. Nothing was created.' in said
        assert '2. "Build the report"   waits on "Import the orders"' in said
        assert _tasks(client) == {} and all(c[0] == "GET" for c in seen)

    def test_make_puts_one_task_per_link_each_waiting_on_the_one_before(self, made):
        app, client, repo, ids, said = made
        assert sorted(ids) == sorted(NAMES)
        assert tw.load(PROJECT)["waits"] == {ids["Build the report"]: [ids["Import the orders"]],
                                             ids["Send the digest"]: [ids["Build the report"]]}
        assert 'Made the chain "Order cleanup": 3 links on this board.' in said
        assert 'the person starts "Import the orders" on the board' in said
        assert "Nothing else releases a link, and this command never marks one." in said
        for name in NAMES:
            task = repo.get_task(ids[name])
            assert task.status.value == "not_started" and task.parent_id is None
            assert task.description.startswith("Link %d of 3 in a chain." % (NAMES.index(name) + 1))
            assert task.description.rstrip().endswith(cli.read_plan(PLAN)["links"][NAMES.index(name)]["brief"])

    def test_making_starts_nothing_and_marks_nothing(self, world, plan):
        app, client, repo = world
        seen = []
        assert run(client, "make", plan, seen=seen)[0] == 0
        assert _starts(app) == 0
        # All it ever writes: new tasks, and lists of waits.
        writes = [(c[0], c[1].split("?")[0]) for c in seen if c[0] != "GET"]
        assert {m for m, _ in writes} == {"POST"}
        assert {p.rsplit("/", 1)[-1] for _, p in writes} == {"tasks", "waits"}
        assert all(c[2].get("status") == "not_started" for c in seen if c[1].split("?")[0] == "/api/kanban/tasks")

    def test_a_title_the_board_already_has_is_refused_before_anything_is_created(self, world, plan):
        app, client, repo = world
        _mk(client, "build the REPORT")
        for cmd in ("check", "make"):
            code, said = run(client, cmd, plan)
            assert code == 1 and 'already has a task called "Build the report"' in said and "Nothing was created." in said
        assert list(_tasks(client)) == ["build the REPORT"] and tw.load(PROJECT)["waits"] == {}

    def test_a_plan_with_a_fault_creates_nothing(self, world, tmp_path):
        app, client, repo = world
        bad = tmp_path / "bad.md"
        bad.write_text("# Plan\n\n## Only one\nDo it.\n", encoding="utf-8")
        code, said = run(client, "make", str(bad))
        assert code == 2 and "a chain needs at least 2" in said and _tasks(client) == {}
        code, said = run(client, "make", str(tmp_path / "missing.md"))
        assert code == 2 and "could not be read" in said and _tasks(client) == {}

    def test_a_task_the_app_refuses_ends_the_run_and_says_what_exists(self, world, plan):
        app, client, repo = world
        inner, n = _transport(client), []

        def call(method, path, body):
            if method == "POST" and path.split("?")[0] == "/api/kanban/tasks":
                n.append(1)
                if len(n) == 2:
                    return 500, {"error": "the board is full"}
            return inner(method, path, body)
        lines = []
        code = cli.main(["--board", PROJECT, "make", plan], call=call, out=lambda s="": lines.append(str(s)))
        said = "\n".join(lines)
        assert code == 3 and 'did not create link 2, "Build the report" (the board is full)' in said
        assert "Nothing waits on anything." in said and '"Import the orders"' in said
        assert list(_tasks(client)) == ["Import the orders"] and tw.load(PROJECT)["waits"] == {}

    def test_a_wait_the_app_refuses_says_which_waits_are_still_to_set(self, world, plan):
        app, client, repo = world
        inner, n = _transport(client), []

        def call(method, path, body):
            if method == "POST" and path.split("?")[0].endswith("/waits"):
                n.append(1)
                if len(n) == 2:
                    return 409, {"error": "that would be a circle"}
            return inner(method, path, body)
        lines = []
        code = cli.main(["--board", PROJECT, "make", plan], call=call, out=lambda s="": lines.append(str(s)))
        said = "\n".join(lines)
        assert code == 1 and "All 3 tasks were created, but link 3 could not be made to wait on link 2" in said
        assert 'task_waits.py add "Send the digest" --on "Build the report"' in said
        assert 'add "Build the report"' not in said        # that wait was saved


# ── Reading a chain off the board ──────────────────────────────────────────

def _row(tid, waits_on=(), **over):
    row = {"id": tid, "title": tid.upper(), "old_status": "not_started", "sessions": [], "has_session": False,
           "wait": {"waits_on": [{"id": u, "title": u.upper(), "state": "waiting"} for u in waits_on], "state": ""}}
    row.update(over)
    return row


class TestWhatCountsAsAChain:
    def test_a_run_of_tasks_each_waiting_on_the_one_before_alone(self):
        rows = [_row("c", ["b"]), _row("a"), _row("b", ["a"]), _row("loose")]
        assert [[r["id"] for r in run] for run in cli.chains_of(rows)] == [["a", "b", "c"]]

    def test_a_task_waiting_on_two_is_not_a_link(self):
        rows = [_row("a"), _row("x"), _row("b", ["a", "x"]), _row("c", ["b"])]
        assert [[r["id"] for r in run] for run in cli.chains_of(rows)] == [["b", "c"]]

    def test_a_task_two_tasks_wait_on_ends_the_chain_before_it(self):
        rows = [_row("a"), _row("b", ["a"]), _row("c", ["b"]), _row("d", ["b"])]
        assert [[r["id"] for r in run] for run in cli.chains_of(rows)] == [["a", "b"]]

    def test_a_wait_on_a_task_that_is_gone_is_not_a_link(self):
        rows = [_row("b", ["gone"]), _row("c", ["b"])]
        assert [[r["id"] for r in run] for run in cli.chains_of(rows)] == [["b", "c"]]
        assert cli.chains_of([_row("b", ["gone"])]) == []

    def test_a_board_with_no_waits_has_no_chains(self):
        assert cli.chains_of([_row("a"), _row("b")]) == []
        assert cli.chains_of([{"id": "a", "title": "A"}]) == []      # rows carry no wait view when nothing waits

    def test_a_chain_made_by_hand_counts(self, world):
        app, client, repo = world
        a, b = _mk(client, "First by hand")["id"], _mk(client, "Second by hand")["id"]
        assert client.post(f"/api/queue/tasks/{b}/waits?project={PROJECT}", json={"waits_on": [a]}).status_code == 200
        code, said = run(client, "list")
        assert code == 0 and 'Chain of 2 links, from "First by hand" to "Second by hand".' in said


class TestWhereItStands:
    def test_a_new_chain_waits_for_the_person_to_start_it(self, made):
        app, client, repo, ids, _ = made
        code, said = run(client, "show", "report")
        assert code == 0, said
        assert 'Chain of 3 links, from "Import the orders" to "Send the digest".' in said
        assert "0 of 3 links Complete. Not started." in said
        assert 'Needs the person: The first link waits on nothing: the person starts "Import the orders" on the board.' in said
        assert '1. "Import the orders"   not started: it waits on nothing, so the person starts it' in said
        assert '2. "Build the report"   waiting on "Import the orders"' in said
        assert 'waits on "Import the orders": not Complete yet' in said

    def test_the_persons_complete_releases_the_next_link_and_only_that_one(self, made):
        app, client, repo, ids, _ = made
        _move(client, ids["Import the orders"], "complete")
        assert _starts(app) == 1
        assert app.session_manager.start_session.call_args.kwargs["name"] == "Build the report"
        code, said = run(client, "show", "import")
        assert "1 of 3 links Complete." in said and '1. "Import the orders"   Complete' in said
        assert '3. "Send the digest"   waiting on "Build the report"' in said

    def test_a_complete_a_session_gave_releases_nothing_and_the_chain_says_so(self, made):
        app, client, repo, ids, _ = made
        r = client.post(f"/api/kanban/tasks/{ids['Import the orders']}/move?project={PROJECT}",
                        json={"status": "complete", "force": True})          # no mark of the page: a session's
        assert r.status_code == 200 and _starts(app) == 0
        code, said = run(client, "show", "digest")
        assert code == 0, said
        assert 'Link 1, "Import the orders", is Complete, but not by the person.' in said
        assert ('Needs the person: Confirm "Import the orders" Complete on the board: that releases link 2, '
                '"Build the report".') in said
        assert "Complete, but not by the person: it releases nothing until the person confirms it" in said

    def test_a_held_start_is_said_with_its_reason(self, made, monkeypatch):
        app, client, repo, ids, _ = made
        import web.task_autostart as ta
        monkeypatch.setattr(ta, "_usage_warning", lambda: True)
        _move(client, ids["Import the orders"], "complete")
        assert _starts(app) == 0
        code, said = run(client, "show", "report")
        assert 'Link 2, "Build the report", is released and has not started: Holding while the weekly usage warning stands.' in said
        assert 'Needs the person: Start "Build the report" on the board, or lift what holds it.' in said

    def test_a_finished_chain(self, made):
        app, client, repo, ids, _ = made
        for name in NAMES:
            _move(client, ids[name], "complete")
        code, said = run(client, "list")
        assert code == 0 and "Finished: all 3 links are Complete." in said and "Needs the person" not in said

    def test_a_link_back_in_rework(self):
        rows = [_row("a", old_status="remediating"), _row("b", ["a"])]
        assert cli.standing(rows) == ('0 of 2 links Complete. Link 1, "A", is back in rework.', "")
        assert cli.link_words(rows, 0) == "back in rework"

    def test_a_link_whose_session_waits_on_the_person(self):
        rows = [_row("a", old_status="working", sessions=[{"session_id": "s"}], has_session=True, label="Needs you",
                     group="needs"), _row("b", ["a"])]
        where, needs = cli.standing(rows)
        assert where == '0 of 2 links Complete. Link 1, "A": Needs you.'
        assert needs == ('Link 1\'s session waits on the person. If its part is finished, marking "A" Complete on the '
                         'board is the person\'s. That releases link 2.')

    def test_a_task_that_is_no_link_is_said_plainly(self, made):
        app, client, repo, ids, _ = made
        _mk(client, "A loose end")
        code, said = run(client, "show", "loose")
        assert code == 2 and '"A loose end" is not a link of a chain' in said
        code, said = run(client, "show", "no such task")
        assert code == 2 and "No task is called" in said

    def test_a_board_without_chains(self, world):
        app, client, repo = world
        code, said = run(client, "list")
        assert code == 0 and said.startswith("This board has no chains.")


# ── The one report ─────────────────────────────────────────────────────────

class TestTheReport:
    def test_each_links_latest_summary_in_one_report(self, made, projects_root):
        app, client, repo, ids, _ = made
        proj = projects_root / PROJECT
        done = _card(title="Orders imported", headline="Every order is loaded from the new layout.",
                     you_asked="import the orders", stands="applied",
                     status={"done": ["Reads the new layout"], "remaining": [], "broken": []},
                     freeform="A private aside that is not on the list of what is read.")
        _write(proj, "s-import", [_msg("user", "import the orders", _iso(30), "s-import"),
                                  _msg("assistant", _with_card("Done.", done), _iso(20), "s-import")])
        _link(client, ids["Import the orders"], "s-import")
        seen = []
        code, said = run(client, "report", "digest", seen=seen)
        assert code == 0, said
        assert 'Chain of 3 links, from "Import the orders" to "Send the digest".' in said
        assert "Its latest summary:" in said and "Orders imported. Every order is loaded from the new layout." in said
        assert "It was asked: import the orders" in said and "- Reads the new layout" in said
        assert "A private aside" not in said
        assert said.count("No session has worked on it yet.") == 2
        assert said.rstrip().endswith("Read only: nothing was sent to any session, and it was not told.")
        assert all(c[0] == "GET" for c in seen)

    def test_reading_a_chain_changes_nothing(self, made):
        app, client, repo, ids, _ = made
        before = ({n: repo.get_task(i).status.value for n, i in ids.items()}, tw.load(PROJECT))
        seen = []
        for argv in (("list",), ("show", "report"), ("report", "import")):
            assert run(client, *argv, seen=seen)[0] == 0
        assert ({n: repo.get_task(i).status.value for n, i in ids.items()}, tw.load(PROJECT)) == before
        assert _starts(app) == 0 and all(c[0] == "GET" for c in seen)


# ── The command has no way to release a link ───────────────────────────────

class TestItNeverReleasesALink:
    def test_the_file_names_no_route_that_marks_moves_or_starts(self):
        src = (REPO / "scripts" / "chain.py").read_text(encoding="utf-8")
        for word in ("/move", "ai-status", "confirm-complete", "new-session", "/sessions\"", "PATCH", "DELETE",
                     "start_session", "X-VN-Human"):
            assert word not in src, word

    def test_its_commands_are_the_five_and_none_of_them_acts_on_a_session(self):
        sub = next(a for a in cli.parser()._actions if getattr(a, "choices", None))
        assert sorted(sub.choices) == ["check", "list", "make", "report", "show"]

    def test_help_is_an_answer(self, capsys):
        assert cli.main(["--help"]) == 0
        assert "The release of a link is the person's." in capsys.readouterr().out
