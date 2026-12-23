"""The command a session runs to set what a Workflow task waits on
(scripts/task_waits.py), driven against the app's own routes.

The command is the one way a session records a wait, so it must find tasks
by the names a person uses, change nothing when a name is not clear, leave
every rule to the app, and never move a task."""
import importlib.util
import socket
from pathlib import Path

import pytest

from tests.test_task_waits import _move, _starts, world  # noqa: F401 - fixture
from tests.test_workflow_queue import PROJECT, _mk, projects_root  # noqa: F401 - fixtures
from web import task_waits as tw

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("vn_task_waits_cli", REPO / "scripts" / "task_waits.py")
cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cli)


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
def board(world):
    app, client, repo = world
    ids = {name: _mk(client, name)["id"] for name in ("Import the orders", "Build the report", "Send the digest")}
    return app, client, repo, ids


def _statuses(repo, ids):
    return {i: repo.get_task(i).status.value for i in ids.values()}


class TestReading:
    def test_a_board_where_nothing_waits_says_so(self, board):
        app, client, repo, ids = board
        code, said = run(client, "list")
        assert code == 0
        for name, tid in ids.items():
            assert f'"{name}"' in said and tid in said
        assert "Nothing on this board waits on anything." in said

    def test_the_list_says_what_waits_on_what(self, board):
        app, client, repo, ids = board
        assert run(client, "add", "report", "--on", "import")[0] == 0
        code, said = run(client, "list")
        assert code == 0
        assert 'waits on "Import the orders": not Complete yet' in said
        assert 'waited on by "Build the report"' in said
        assert "Nothing on this board waits" not in said

    def test_one_task(self, board):
        app, client, repo, ids = board
        code, said = run(client, "show", "digest")
        assert code == 0 and "waits on nothing, and nothing waits on it" in said

    def test_help_is_an_answer(self, capsys):
        assert cli.main(["--help"]) == 0
        assert "A task is named by its id" in capsys.readouterr().out


class TestSetting:
    def test_a_wait_is_saved_by_part_of_each_name(self, board):
        app, client, repo, ids = board
        code, said = run(client, "add", "REPORT", "--on", "import")
        assert code == 0, said
        assert tw.load(PROJECT)["waits"] == {ids["Build the report"]: [ids["Import the orders"]]}
        assert 'Saved. "Build the report" now:' in said
        assert "It starts by itself after the person marks every task it waits on Complete." in said

    def test_adding_keeps_what_it_already_waits_on(self, board):
        app, client, repo, ids = board
        run(client, "add", "report", "--on", "import")
        code, said = run(client, "add", "report", "--on", "digest", "--on", "import")
        assert code == 0, said
        assert tw.load(PROJECT)["waits"][ids["Build the report"]] == [ids["Import the orders"], ids["Send the digest"]]

    def test_a_task_is_also_named_by_its_id(self, board):
        app, client, repo, ids = board
        assert run(client, "add", ids["Send the digest"], "--on", ids["Build the report"])[0] == 0
        assert tw.load(PROJECT)["waits"] == {ids["Send the digest"]: [ids["Build the report"]]}

    def test_a_whole_title_wins_over_a_part(self, board):
        app, client, repo, ids = board
        longer = _mk(client, "Import the orders again")["id"]
        assert run(client, "add", "digest", "--on", "import the orders")[0] == 0
        assert tw.load(PROJECT)["waits"][ids["Send the digest"]] == [ids["Import the orders"]]
        assert longer not in tw.load(PROJECT)["waits"][ids["Send the digest"]]

    def test_removing_one_and_clearing_all(self, board):
        app, client, repo, ids = board
        run(client, "add", "digest", "--on", "import", "--on", "report")
        code, said = run(client, "remove", "digest", "--on", "import")
        assert code == 0 and tw.load(PROJECT)["waits"][ids["Send the digest"]] == [ids["Build the report"]]
        code, said = run(client, "clear", "digest")
        assert code == 0 and "waits on nothing now" in said
        assert ids["Send the digest"] not in tw.load(PROJECT)["waits"]

    def test_removing_or_clearing_what_is_not_there_writes_nothing(self, board):
        app, client, repo, ids = board
        seen = []
        code, said = run(client, "remove", "digest", "--on", "import", seen=seen)
        assert code == 0 and "Nothing was changed." in said
        code, said = run(client, "clear", "digest", seen=seen)
        assert code == 0 and "Nothing was changed." in said
        assert not [c for c in seen if c[0] != "GET"]


class TestRefusals:
    def test_a_name_that_fits_several_tasks_changes_nothing(self, board):
        app, client, repo, ids = board
        seen = []
        code, said = run(client, "add", "the", "--on", "import", seen=seen)
        assert code == 2
        assert '"the" fits 3 tasks. Nothing was changed.' in said
        assert all(tid in said for tid in ids.values())
        assert not [c for c in seen if c[0] != "GET"] and tw.load(PROJECT)["waits"] == {}

    def test_a_name_no_task_has_changes_nothing_and_lists_the_board(self, board):
        app, client, repo, ids = board
        code, said = run(client, "add", "report", "--on", "the invoices")
        assert code == 2 and 'No task is called "the invoices". Nothing was changed.' in said
        assert '"Send the digest"' in said and tw.load(PROJECT)["waits"] == {}

    def test_a_circular_wait_is_refused_in_the_tasks_names(self, board):
        app, client, repo, ids = board
        assert run(client, "add", "report", "--on", "import")[0] == 0
        code, said = run(client, "add", "import", "--on", "report")
        assert code == 1
        assert said.startswith("Refused, nothing was changed: That would be a circle")
        assert '"Import the orders"' in said and '"Build the report"' in said
        assert tw.load(PROJECT)["waits"] == {ids["Build the report"]: [ids["Import the orders"]]}

    def test_a_part_of_a_task_is_not_a_task_that_can_wait(self, board):
        app, client, repo, ids = board
        part = _mk(client, "Check the totals", parent_id=ids["Build the report"])["id"]
        code, said = run(client, "add", "totals", "--on", "import")
        assert code == 2 and 'No task is called "totals"' in said
        code, said = run(client, "add", part, "--on", "import")
        assert code == 2 and tw.load(PROJECT)["waits"] == {}


class TestItNeverMovesATask:
    def test_no_command_changes_a_status_or_starts_a_session(self, board):
        app, client, repo, ids = board
        before = _statuses(repo, ids)
        seen = []
        for argv in (("list",), ("add", "report", "--on", "import"), ("show", "report"),
                     ("remove", "report", "--on", "import"), ("add", "digest", "--on", "report"), ("clear", "digest")):
            assert run(client, *argv, seen=seen)[0] == 0
        assert _statuses(repo, ids) == before
        assert _starts(app) == 0
        # The only thing it ever writes is a list of waits.
        assert {c[1].split("?")[0].rsplit("/", 1)[-1] for c in seen if c[0] != "GET"} == {"waits"}

    def test_the_wait_it_saved_is_released_only_by_the_persons_complete(self, board):
        app, client, repo, ids = board
        assert run(client, "add", "report", "--on", "import")[0] == 0
        assert _starts(app) == 0
        _move(client, ids["Import the orders"], "complete")
        assert _starts(app) == 1
        assert app.session_manager.start_session.call_args.kwargs["name"] == "Build the report"


class TestTheAppNotThere:
    def test_a_server_older_than_the_command_is_said_plainly(self, board):
        app, client, repo, ids = board
        inner = _transport(client)

        def old(method, path, body):
            if "/waits" in path:
                return 404, None          # a server without the route answers with its not-found page
            return inner(method, path, body)
        lines = []
        code = cli.main(["--board", PROJECT, "add", "report", "--on", "import"], call=old, out=lines.append)
        assert code == 3 and "older than this command" in lines[0] and "Nothing was changed." in lines[0]

    def test_an_app_that_does_not_answer(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        lines = []
        code = cli.main(["--board", PROJECT, "--server", f"http://127.0.0.1:{port}", "list"], out=lines.append)
        assert code == 3 and "did not answer" in lines[0] and "Nothing was changed." in lines[0]


class TestWhichBoard:
    def test_a_folder_is_its_own_project(self, tmp_path):
        from shared.paths import encode_cwd
        assert cli.board_of(str(tmp_path)) == encode_cwd(str(tmp_path.resolve()))

    def test_a_private_copy_is_read_as_its_project(self, tmp_path, monkeypatch):
        from shared import working_copy
        from shared.paths import encode_cwd
        project, copy = tmp_path / "project", tmp_path / "copies" / "mine"
        project.mkdir()
        copy.mkdir(parents=True)
        monkeypatch.setattr(working_copy, "find", lambda p: {"repo": str(project), "name": "mine"} if Path(p) == copy.resolve() else None)
        assert cli.board_of(str(copy)) == encode_cwd(str(project.resolve()))

    def test_the_address_follows_the_apps_port(self, monkeypatch):
        monkeypatch.delenv("VIBENODE_WEB_PORT", raising=False)
        assert cli.server_url() == "http://127.0.0.1:5050"
        monkeypatch.setenv("VIBENODE_WEB_PORT", "6123")
        assert cli.server_url() == "http://127.0.0.1:6123"
        assert cli.server_url("http://127.0.0.1:7000/") == "http://127.0.0.1:7000"


class TestWhereNothingStartsByItself:
    """A session saving a wait must not promise a start that will not come."""

    def _add(self, client, folder):
        lines = []
        code = cli.main(["--board", PROJECT, "--project", str(folder), "add", "report", "--on", "import"],
                        call=_transport(client), out=lambda s="": lines.append(str(s)))
        return code, "\n".join(lines)

    def test_a_project_without_private_copies_is_told_so(self, board, tmp_path, monkeypatch):
        app, client, repo, ids = board
        from shared import working_copy
        monkeypatch.setattr(working_copy, "on_for", lambda folder: None)
        code, said = self._add(client, tmp_path)
        assert code == 0, said
        assert "It will not start by itself: Nothing starts by itself here: private working copies are off for this project." in said
        assert "Start it yourself once everything it waits on is Complete." in said
        assert "It starts by itself after" not in said
        assert tw.load(PROJECT)["waits"] == {ids["Build the report"]: [ids["Import the orders"]]}

    def test_a_project_with_private_copies_is_promised_the_start(self, board, tmp_path, monkeypatch):
        app, client, repo, ids = board
        from shared import working_copy
        monkeypatch.setattr(working_copy, "on_for", lambda folder: Path(folder))
        code, said = self._add(client, tmp_path)
        assert code == 0 and "It starts by itself after the person marks every task it waits on Complete." in said
        assert "will not start by itself" not in said

    def test_switched_off_is_said_too(self, board, tmp_path, monkeypatch):
        app, client, repo, ids = board
        import shared.config as cfg
        from shared import working_copy
        monkeypatch.setattr(working_copy, "on_for", lambda folder: Path(folder))
        monkeypatch.setattr(cfg, "get_kanban_config", lambda: {"task_auto_start": False})
        code, said = self._add(client, tmp_path)
        assert code == 0 and "It will not start by itself: Automatic starts are switched off." in said

    def test_the_reasons_are_the_apps_own_words(self, tmp_path, monkeypatch):
        from unittest.mock import MagicMock
        import shared.config as cfg
        from shared import working_copy
        from web import task_autostart as ta
        sm = MagicMock()
        sm.get_all_states.return_value = []
        monkeypatch.setattr(ta, "_usage_warning", lambda: False)
        monkeypatch.setattr(working_copy, "on_for", lambda folder: None)
        assert cli.standing_hold(tmp_path) == ta.hold_reason(sm, str(tmp_path))
        monkeypatch.setattr(ta, "_pref", lambda key, default: False if key == ta.PREF_ON else default)
        monkeypatch.setattr(cfg, "get_kanban_config", lambda: {ta.PREF_ON: False})
        assert cli.standing_hold(tmp_path) == ta.hold_reason(sm, str(tmp_path)) == "Automatic starts are switched off."

    def test_a_board_named_outright_is_promised_nothing_it_cannot_check(self, board, monkeypatch):
        app, client, repo, ids = board
        from shared import working_copy
        monkeypatch.setattr(working_copy, "on_for", lambda folder: None)
        code, said = run(client, "add", "report", "--on", "import")
        assert code == 0 and "will not start by itself" not in said

    def test_only_a_task_still_waiting_is_told_it_will_not_start(self):
        """A task that has started, or whose waits are all met, keeps its own
        sentence: the standing reason is about a start still to come."""
        hold = "Automatic starts are switched off."
        for state in ("started", "flagged", "ready", "starting"):
            view = {"waits_on": [{"id": "a", "title": "Import the orders", "state": "met"}], "state": state}
            lines = cli._wait_lines(view, hold)
            assert "    " + cli.STATE_WORDS[state] in lines and not any("will not start by itself" in s for s in lines)
        waiting = cli._wait_lines({"waits_on": [{"id": "a", "title": "Import the orders", "state": "waiting"}],
                                   "state": "waiting"}, hold)
        assert any("will not start by itself: " + hold in s for s in waiting)
