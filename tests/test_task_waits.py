"""Tasks that wait on tasks: the rules (``src/web/task_waits.py``), the
automatic start (``src/web/task_autostart.py``) and their routes in
``kanban_api``.

Tasks live in the kanban fixture's SQLite file; the record of waits lives in
a test folder (``_task_waits_per_test`` in conftest).  The engine is the
fixture's mock: ``start_session`` says whether a session started and
``get_all_states`` says how many are working.
"""

import threading

import pytest

from tests.test_workflow_queue import PROJECT, _mk, _queue, projects_root, seeded  # noqa: F401 - fixtures
from web import task_autostart as ta
from web import task_waits as tw


# ── The pure rules ──────────────────────────────────────────────────────────

class TestCircle:
    def test_a_task_cannot_wait_on_itself(self):
        assert tw.circle({}, "a", ["a"]) == ["a"]

    def test_two_tasks_cannot_wait_on_each_other(self):
        assert tw.circle({"a": ["b"]}, "b", ["a"]) == ["b", "a"]

    def test_a_long_circle_is_named_in_order(self):
        waits = {"a": ["b"], "b": ["c"]}
        assert tw.circle(waits, "c", ["a"]) == ["c", "a", "b"]

    def test_a_diamond_is_not_a_circle(self):
        waits = {"b": ["a"], "c": ["a"]}
        assert tw.circle(waits, "d", ["b", "c"]) == []

    def test_replacing_a_list_is_judged_on_the_new_list(self):
        # b waited on a; saving a -> b is fine once b's own list no longer names a.
        waits = {"b": ["a"]}
        assert tw.circle(waits, "a", ["b"]) == ["a", "b"]
        assert tw.circle(waits, "b", ["c"]) == []


class TestUnblocks:
    def test_direct_and_through_others(self):
        waits = {"b": ["a"], "c": ["b"], "d": ["b", "a"]}
        assert tw.unblocks(waits)["a"] == ["b", "d"]
        assert sorted(tw.unblocks_all(waits, "a")) == ["b", "c", "d"]
        assert tw.unblocks_all(waits, "c") == []

    def test_a_task_reached_two_ways_counts_once(self):
        waits = {"b": ["a"], "c": ["a"], "d": ["b", "c"]}
        assert sorted(tw.unblocks_all(waits, "a")) == ["b", "c", "d"]


class TestWaitState:
    def test_only_the_persons_complete_meets_a_wait(self):
        st = {"a": "complete", "b": "working", "c": "remediating"}
        assert tw.wait_state("a", st, {"a": {"by": "person", "at": 1}}) == "met"
        assert tw.wait_state("a", st, {"a": {"by": "session", "at": 1}}) == "unconfirmed"
        assert tw.wait_state("b", st, {}) == "waiting"
        assert tw.wait_state("c", st, {}) == "rework"
        assert tw.wait_state("gone", st, {}) == "missing"

    def test_a_complete_with_no_record_meets_nothing(self):
        # Missing evidence of who gave a Complete is never the person's word.
        assert tw.wait_state("a", {"a": "complete"}, {}) == "unconfirmed"


class TestReleased:
    def _data(self, saved, given):
        d = tw.empty()
        d["waits"] = {"a": ["b", "c"]}
        d["saved"] = {"a": saved}
        d["given"] = given
        return d

    def test_a_complete_after_the_list_was_saved_releases(self):
        st = {"a": "not_started", "b": "complete", "c": "complete"}
        d = self._data(100, {"b": {"by": "person", "at": 50}, "c": {"by": "person", "at": 150}})
        assert tw.released(d, "a", st)

    def test_a_list_saved_over_tasks_already_complete_releases_nothing(self):
        st = {"a": "not_started", "b": "complete", "c": "complete"}
        both = {"b": {"by": "person", "at": 50}, "c": {"by": "person", "at": 60}}
        assert not tw.released(self._data(100, both), "a", st)
        assert tw.all_met(self._data(100, both), "a", st)

    def test_a_complete_nobody_recorded_holds_the_release(self):
        # The person's Complete of one task cannot carry another task whose
        # Complete has no record of who gave it.
        st = {"a": "not_started", "b": "complete", "c": "complete"}
        d = self._data(100, {"b": {"by": "person", "at": 150}})
        assert not tw.all_met(d, "a", st) and not tw.released(d, "a", st)
        assert tw.to_start(d, st, lambda t: False) == []
        d["given"]["c"] = {"by": "person", "at": 160}                  # the person confirms it
        assert tw.released(d, "a", st) and tw.to_start(d, st, lambda t: False) == ["a"]

    def test_one_wait_not_met_holds_it(self):
        st = {"a": "not_started", "b": "complete", "c": "validating"}
        assert not tw.released(self._data(100, {"b": {"by": "person", "at": 150}}), "a", st)

    def test_a_sessions_complete_releases_nothing(self):
        st = {"a": "not_started", "b": "complete", "c": "complete"}
        d = self._data(100, {"b": {"by": "person", "at": 150}, "c": {"by": "session", "at": 160}})
        assert not tw.released(d, "a", st)

    def test_what_is_owed_a_start(self):
        st = {"a": "not_started", "b": "complete", "c": "complete"}
        d = self._data(100, {"b": {"by": "person", "at": 150}, "c": {"by": "person", "at": 50}})
        assert tw.to_start(d, st, lambda t: False) == ["a"]
        assert tw.to_start(d, st, lambda t: True) == []                      # it has a session
        assert tw.to_start(d, dict(st, a="working"), lambda t: False) == []   # it has started
        d["started"] = {"a": {"session_id": "s"}}
        assert tw.to_start(d, st, lambda t: False) == []                      # claimed already
        d["started"] = {}
        d["failed"] = {"a": {"tries": tw.MAX_TRIES}}
        assert tw.to_start(d, st, lambda t: False) == []                      # given up on


class TestCheck:
    TOPS = {"a": "Alpha", "b": "Beta", "c": "Gamma"}

    def test_a_good_list_is_cleaned(self):
        ids, err = tw.check(tw.empty(), "a", ["b", "b", " c ", ""], self.TOPS)
        assert err is None and ids == ["b", "c"]

    def test_what_is_refused(self):
        d = tw.empty()
        assert tw.check(d, "part", ["a"], self.TOPS)[1]["code"] == "not_top_level"
        assert tw.check(d, "a", ["part"], self.TOPS)[1]["code"] == "unknown_task"
        assert tw.check(d, "a", "b", self.TOPS)[1]["code"] == "bad_list"
        many = {str(i): str(i) for i in range(tw.MAX_WAITS + 2)}
        assert tw.check(d, "0", list(many)[1:], many)[1]["code"] == "too_many"

    def test_a_circle_is_said_in_the_tasks_names(self):
        d = tw.empty()
        d["waits"] = {"a": ["b"]}
        err = tw.check(d, "b", ["a"], self.TOPS)[1]
        assert err["code"] == "circle" and err["circle"] == ["b", "a"]
        assert "Beta" in err["error"] and "Alpha" in err["error"]
        assert "cannot wait on itself" in tw.check(d, "c", ["c"], self.TOPS)[1]["error"]


class TestStore:
    def test_a_bad_board_name_saves_nothing(self):
        assert tw.set_waits("../x", "a", ["b"], {"a": "A", "b": "B"})[1]["code"] == "no_board"
        assert tw.load("../x") == tw.empty()

    def test_a_refused_list_writes_nothing(self):
        tops = {"a": "A", "b": "B"}
        assert tw.set_waits("board", "a", ["b"], tops)[0] == ["b"]
        assert tw.set_waits("board", "b", ["a"], tops)[1]["code"] == "circle"
        assert tw.load("board")["waits"] == {"a": ["b"]}

    def test_an_empty_list_clears_it(self):
        tops = {"a": "A", "b": "B"}
        tw.set_waits("board", "a", ["b"], tops)
        assert tw.set_waits("board", "a", [], tops) == ([], None)
        d = tw.load("board")
        assert d["waits"] == {} and d["saved"] == {}

    def test_who_gave_a_complete_is_kept_and_dropped_when_it_leaves(self):
        tw.note_status("board", "b", "complete", "person", now=5)
        assert tw.load("board")["given"]["b"] == {"by": "person", "at": 5}
        tw.note_status("board", "b", "complete", "anything else", now=6)
        assert tw.load("board")["given"]["b"]["by"] == "session"
        tw.note_status("board", "b", "remediating", "person")
        assert tw.load("board")["given"] == {}

    def test_one_claim_wins_among_many_at_once(self):
        won = []
        go = threading.Barrier(16)

        def one(i):
            go.wait()
            if tw.claim("board", "a", f"s{i}", ["b"]):
                won.append(i)

        threads = [threading.Thread(target=one, args=(i,)) for i in range(16)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert len(won) == 1
        assert tw.load("board")["started"]["a"]["session_id"] == f"s{won[0]}"

    def test_a_failed_start_frees_the_claim_and_counts_the_try(self):
        assert tw.claim("board", "a", "s1", ["b"])
        tw.unclaim("board", "a", "engine down")
        d = tw.load("board")
        assert "a" not in d["started"] and d["failed"]["a"]["tries"] == 1
        assert tw.claim("board", "a", "s2", ["b"])

    def test_a_damaged_file_reads_as_empty(self):
        tw.set_waits("board", "a", ["b"], {"a": "A", "b": "B"})
        (tw._DIR / "board.json").write_text("{not json", encoding="utf-8")
        assert tw.load("board") == tw.empty()


# ── The routes and the automatic start ─────────────────────────────────────

@pytest.fixture()
def world(kanban_app, projects_root, monkeypatch):
    """A board with the engine saying nobody is working, working copies on
    and no usage warning: nothing holds a start unless the test says so."""
    app, client, repo = kanban_app
    app.session_manager.start_session.return_value = {"ok": True}
    app.session_manager.get_all_states.return_value = []
    monkeypatch.setattr(ta, "_copies_on", lambda cwd: True)
    monkeypatch.setattr(ta, "_usage_warning", lambda: False)
    monkeypatch.setattr(ta, "cap", lambda: 3)
    return app, client, repo


def _waits(client, task_id, ids):
    return client.post(f"/api/queue/tasks/{task_id}/waits?project={PROJECT}", json={"waits_on": ids})


# What the board's own page sends with a move, an edit and the Confirm button
# (src/web/person_only.py): its header, and the Origin a browser adds to a
# same-site request.  The test client's host is "localhost".  A request
# without them is still made; tests/test_complete_from_the_page.py covers it.
PAGE = {"X-VN-Human": "complete", "Origin": "http://localhost"}


def _move(client, task_id, status):
    """Move a task the way the person does, on the board's page."""
    r = client.post(f"/api/kanban/tasks/{task_id}/move?project={PROJECT}", json={"status": status, "force": True},
                    headers=PAGE)
    assert r.status_code == 200, r.get_data(as_text=True)


def _row(client, task_id):
    return next(t for t in _queue(client)["tasks"] if t["id"] == task_id)


def _starts(app):
    return app.session_manager.start_session.call_count


class TestDoneWhen:
    """The plan's four cases."""

    def test_you_mark_b_complete_and_a_starts_exactly_once(self, world):
        app, client, repo = world
        a, b = _mk(client, "Checkout page"), _mk(client, "Payment form")
        assert _waits(client, a["id"], [b["id"]]).status_code == 200
        assert _row(client, a["id"])["wait"]["state"] == "waiting"
        _move(client, b["id"], "working")
        assert _starts(app) == 0
        _move(client, b["id"], "complete")
        assert _starts(app) == 1
        kw = app.session_manager.start_session.call_args.kwargs
        assert kw["prompt"].startswith("Started automatically: every task this one waited on is Complete (Payment form).")
        assert "Run this task as its orchestrator" in kw["prompt"]
        assert f"/api/queue/tasks/{a['id']}/subsessions" in kw["system_prompt"]
        assert "started automatically" in kw["system_prompt"] and "Payment form" in kw["system_prompt"]
        assert kw["name"] == "Checkout page"
        # The session is the task's, and the task is under way.
        assert [ts.session_id for ts in repo.get_task_sessions(a["id"])] == [kw["session_id"]]
        assert repo.get_task(a["id"]).status.value == "working"
        row = _row(client, a["id"])["wait"]
        assert row["auto_started"] and row["state"] == "started" and row["started_after"] == ["Payment form"]
        # Nothing starts it a second time: another pass, or B completed again.
        assert ta._pass(app, PROJECT, PROJECT) == []
        _move(client, b["id"], "remediating")
        _move(client, b["id"], "complete")
        assert _starts(app) == 1

    def test_bs_session_says_done_without_your_complete_and_a_does_not_start(self, world, seeded):
        app, client, repo = world
        a, b = _mk(client, "Checkout page"), _mk(client, "Payment form")
        _waits(client, a["id"], [b["id"]])
        # B's session ended on a summary that says done.
        client.post(f"/api/kanban/tasks/{b['id']}/sessions?project={PROJECT}", json={"session_id": "s-done"})
        assert _row(client, b["id"])["sessions"][0]["verb"] in ("review", "done")
        ta._pass(app, PROJECT, PROJECT)
        assert _starts(app) == 0 and _row(client, a["id"])["wait"]["state"] == "waiting"
        # Even a Complete the session gives itself releases nothing.
        _move(client, b["id"], "validating")
        r = client.post(f"/api/kanban/tasks/{b['id']}/ai-status?project={PROJECT}", json={"new_status": "complete"})
        assert r.status_code == 200 and repo.get_task(b["id"]).status.value == "complete"
        ta._pass(app, PROJECT, PROJECT)
        assert _starts(app) == 0
        wait = _row(client, a["id"])["wait"]
        assert wait["state"] == "waiting" and wait["waits_on"][0]["state"] == "unconfirmed"
        assert _row(client, b["id"])["wait"]["unconfirmed"] is True
        # The person confirms it: now it counts, and A starts once.
        assert client.post(f"/api/queue/tasks/{b['id']}/confirm-complete?project={PROJECT}", headers=PAGE).status_code == 200
        assert _starts(app) == 1
        assert _row(client, b["id"])["wait"]["unconfirmed"] is False

    def test_a_circular_link_is_refused(self, world):
        app, client, repo = world
        a, b, c = _mk(client, "Alpha"), _mk(client, "Beta"), _mk(client, "Gamma")
        assert _waits(client, a["id"], [b["id"]]).status_code == 200
        assert _waits(client, b["id"], [c["id"]]).status_code == 200
        r = _waits(client, c["id"], [a["id"]])
        assert r.status_code == 409
        d = r.get_json()
        assert d["code"] == "circle" and d["circle"] == [c["id"], a["id"], b["id"]]
        assert all(name in d["error"] for name in ("Alpha", "Beta", "Gamma"))
        assert _waits(client, a["id"], [a["id"]]).status_code == 409
        assert tw.load(PROJECT)["waits"] == {a["id"]: [b["id"]], b["id"]: [c["id"]]}

    def test_the_cap_holds(self, world, monkeypatch):
        app, client, repo = world
        monkeypatch.setattr(ta, "cap", lambda: 2)
        app.session_manager.get_all_states.return_value = [
            {"session_id": "w1", "state": "working"}, {"session_id": "w2", "state": "starting"},
            {"session_id": "i1", "state": "idle"}]
        a, b = _mk(client, "Checkout page"), _mk(client, "Payment form")
        _waits(client, a["id"], [b["id"]])
        _move(client, b["id"], "complete")
        assert _starts(app) == 0
        wait = _row(client, a["id"])["wait"]
        assert wait["state"] == "starting" and "2 are working and the cap is 2" in wait["hold"]
        # A session finishes: the next pass starts it, once.
        app.session_manager.get_all_states.return_value = [{"session_id": "w1", "state": "working"}]
        assert [r.get("session_id") is not None for r in ta._pass(app, PROJECT, PROJECT)] == [True]
        assert ta._pass(app, PROJECT, PROJECT) == [] and _starts(app) == 1

    def test_one_pass_never_starts_more_than_the_cap_leaves_room_for(self, world, monkeypatch):
        app, client, repo = world
        monkeypatch.setattr(ta, "cap", lambda: 2)
        app.session_manager.get_all_states.return_value = [{"session_id": "w1", "state": "working"}]
        b = _mk(client, "Payment form")
        firsts = [_mk(client, f"Page {i}") for i in range(3)]
        for t in firsts:
            _waits(client, t["id"], [b["id"]])
        _move(client, b["id"], "complete")
        assert _starts(app) == 1
        states = sorted(_row(client, t["id"])["wait"]["state"] for t in firsts)
        assert states == ["started", "starting", "starting"]


class Died(BaseException):
    """The app stopping at this exact point: nothing after it runs, and no
    ordinary error handler sees it."""


class TestAnInterruptedStart:
    """A stop between claiming a start and tying its session to the task."""

    @pytest.fixture()
    def stopped(self, world, monkeypatch, tmp_path):
        app, client, repo = world
        monkeypatch.setattr(ta, "CLAUDE_PROJECTS", tmp_path / "transcripts")
        (tmp_path / "transcripts" / "proj").mkdir(parents=True)
        a, b = _mk(client, "Checkout page"), _mk(client, "Payment form")
        _waits(client, a["id"], [b["id"]])
        return app, client, repo, a, b, tmp_path / "transcripts" / "proj"

    def _sessions(self, repo, a):
        return [ts.session_id for ts in repo.get_task_sessions(a["id"])]

    def test_stopped_before_the_session_began_it_starts_once_later(self, stopped, monkeypatch):
        app, client, repo, a, b, _ = stopped
        app.session_manager.start_session.side_effect = Died()
        with pytest.raises(Died):
            _move(client, b["id"], "complete")
        claim = tw.load(PROJECT)["started"][a["id"]]
        assert self._sessions(repo, a) == [] and not claim.get("linked")
        wait = _row(client, a["id"])["wait"]
        assert wait["state"] == "starting" and "interrupted" in wait["hold"]
        # The app is back.  A young claim may still be in flight: left alone.
        app.session_manager.start_session.side_effect = None
        app.session_manager.get_session_state.return_value = None
        assert ta._pass(app, PROJECT, PROJECT) == [] and _starts(app) == 1
        # Old enough, and the engine and the transcripts both say it never began.
        monkeypatch.setattr(ta, "RECOVER_AFTER_S", 0)
        out = ta._pass(app, PROJECT, PROJECT)
        assert {"task_id": a["id"], "freed": True} in out
        assert _starts(app) == 2
        new_id = app.session_manager.start_session.call_args.kwargs["session_id"]
        assert new_id != claim["session_id"] and self._sessions(repo, a) == [new_id]
        assert tw.load(PROJECT)["started"][a["id"]]["linked"] is True
        assert ta._pass(app, PROJECT, PROJECT) == [] and _starts(app) == 2      # exactly once

    def test_stopped_after_the_session_began_the_same_session_is_tied(self, stopped, monkeypatch):
        app, client, repo, a, b, _ = stopped
        real_tie = ta._tie
        monkeypatch.setattr(ta, "_tie", lambda *args: (_ for _ in ()).throw(Died()))
        with pytest.raises(Died):
            _move(client, b["id"], "complete")
        first = app.session_manager.start_session.call_args.kwargs["session_id"]
        assert _starts(app) == 1 and self._sessions(repo, a) == []
        monkeypatch.setattr(ta, "_tie", real_tie)
        monkeypatch.setattr(ta, "RECOVER_AFTER_S", 0)
        app.session_manager.get_session_state.return_value = "idle"
        out = ta._pass(app, PROJECT, PROJECT)
        assert {"task_id": a["id"], "session_id": first, "recovered": True} in out
        assert _starts(app) == 1 and self._sessions(repo, a) == [first]          # no second session
        assert repo.get_task(a["id"]).status.value == "working"
        assert ta._pass(app, PROJECT, PROJECT) == [] and _starts(app) == 1

    def test_a_transcript_counts_when_the_engine_has_forgotten_the_session(self, stopped, monkeypatch):
        app, client, repo, a, b, folder = stopped
        real_tie = ta._tie
        monkeypatch.setattr(ta, "_tie", lambda *args: (_ for _ in ()).throw(Died()))
        with pytest.raises(Died):
            _move(client, b["id"], "complete")
        first = app.session_manager.start_session.call_args.kwargs["session_id"]
        monkeypatch.setattr(ta, "_tie", real_tie)
        monkeypatch.setattr(ta, "RECOVER_AFTER_S", 0)
        (folder / f"{first}.jsonl").write_text("{}\n", encoding="utf-8")
        app.session_manager.get_session_state.return_value = None          # restarted, dormant
        ta._pass(app, PROJECT, PROJECT)
        assert _starts(app) == 1 and self._sessions(repo, a) == [first]

    def test_when_nobody_can_say_nothing_starts_and_the_claim_stays(self, stopped, monkeypatch):
        app, client, repo, a, b, _ = stopped
        app.session_manager.start_session.side_effect = Died()
        with pytest.raises(Died):
            _move(client, b["id"], "complete")
        app.session_manager.start_session.side_effect = None
        monkeypatch.setattr(ta, "RECOVER_AFTER_S", 0)
        app.session_manager.get_session_state.return_value = {"ok": False, "error": "timeout"}
        out = ta._pass(app, PROJECT, PROJECT)
        assert out == [{"task_id": a["id"], "held": "Checking whether an interrupted automatic start began."}]
        assert _starts(app) == 1 and a["id"] in tw.load(PROJECT)["started"]


class TestHolds:
    def _released(self, client):
        a, b = _mk(client, "Checkout page"), _mk(client, "Payment form")
        _waits(client, a["id"], [b["id"]])
        _move(client, b["id"], "complete")
        return a, b

    def test_without_private_working_copies_nothing_starts_by_itself(self, world, monkeypatch):
        app, client, repo = world
        monkeypatch.setattr(ta, "_copies_on", lambda cwd: False)
        a, _b = self._released(client)
        assert _starts(app) == 0
        assert "private working copies are off" in _row(client, a["id"])["wait"]["hold"]

    def test_a_weekly_usage_warning_holds_it(self, world, monkeypatch):
        app, client, repo = world
        monkeypatch.setattr(ta, "_usage_warning", lambda: True)
        a, _b = self._released(client)
        assert _starts(app) == 0
        assert "usage warning" in _row(client, a["id"])["wait"]["hold"]
        monkeypatch.setattr(ta, "_usage_warning", lambda: False)
        ta._pass(app, PROJECT, PROJECT)
        assert _starts(app) == 1

    def test_switched_off_holds_it(self, world, monkeypatch):
        app, client, repo = world
        monkeypatch.setattr(ta, "_pref", lambda key, default: False if key == ta.PREF_ON else default)
        a, _b = self._released(client)
        assert _starts(app) == 0 and "switched off" in _row(client, a["id"])["wait"]["hold"]

    def test_an_engine_that_does_not_answer_counts_as_full(self, world, monkeypatch):
        app, client, repo = world
        monkeypatch.setattr(ta, "working_count", lambda sm: None)
        self._released(client)
        assert _starts(app) == 0

    def test_the_cap_is_a_whole_number_of_at_least_one(self, monkeypatch):
        for given, want in ((0, 1), (-4, 1), (7, 7), (900, 50), ("x", ta.DEFAULT_CAP), (None, ta.DEFAULT_CAP)):
            monkeypatch.setattr(ta, "_pref", lambda key, default, g=given: g)
            assert ta.cap() == want


class TestTheRestOfTheRules:
    def test_saving_a_list_over_finished_tasks_starts_nothing(self, world):
        app, client, repo = world
        a, b = _mk(client, "Checkout page"), _mk(client, "Payment form")
        _move(client, b["id"], "complete")
        r = _waits(client, a["id"], [b["id"]])
        assert r.status_code == 200 and r.get_json()["state"] == "ready"
        ta._pass(app, PROJECT, PROJECT)
        assert _starts(app) == 0 and _row(client, a["id"])["wait"]["state"] == "ready"

    def test_every_wait_must_be_met(self, world):
        app, client, repo = world
        a, b, c = _mk(client, "Checkout page"), _mk(client, "Payment form"), _mk(client, "Tax rules")
        _waits(client, a["id"], [b["id"], c["id"]])
        _move(client, b["id"], "complete")
        assert _starts(app) == 0
        states = {w["title"]: w["state"] for w in _row(client, a["id"])["wait"]["waits_on"]}
        assert states == {"Payment form": "met", "Tax rules": "waiting"}
        _move(client, c["id"], "complete")
        assert _starts(app) == 1
        assert "Payment form, Tax rules" in app.session_manager.start_session.call_args.kwargs["prompt"]

    def test_rework_holds_what_has_not_started_and_flags_what_has(self, world):
        app, client, repo = world
        b = _mk(client, "Payment form")
        early, late = _mk(client, "Checkout page"), _mk(client, "Receipts")
        _waits(client, early["id"], [b["id"]])
        _move(client, b["id"], "complete")
        assert _starts(app) == 1
        _waits(client, late["id"], [b["id"]])
        _move(client, b["id"], "remediating")
        ta._pass(app, PROJECT, PROJECT)
        assert _starts(app) == 1
        flagged = _row(client, early["id"])["wait"]
        assert flagged["state"] == "flagged" and flagged["waits_on"][0]["state"] == "rework"
        held = _row(client, late["id"])["wait"]
        assert held["state"] == "waiting" and held["waits_on"][0]["state"] == "rework"
        # Complete again: the flag goes, and the task that never started starts.
        _move(client, b["id"], "complete")
        assert _row(client, early["id"])["wait"]["state"] == "started"
        assert _starts(app) == 2 and _row(client, late["id"])["wait"]["auto_started"]

    def test_a_start_that_fails_is_tried_again_then_left_to_the_person(self, world):
        app, client, repo = world
        app.session_manager.start_session.return_value = {"ok": False, "error": "engine down"}
        a, b = _mk(client, "Checkout page"), _mk(client, "Payment form")
        _waits(client, a["id"], [b["id"]])
        _move(client, b["id"], "complete")
        assert repo.get_task_sessions(a["id"]) == [] and repo.get_task(a["id"]).status.value == "not_started"
        for _ in range(5):
            ta._pass(app, PROJECT, PROJECT)
        assert _starts(app) == tw.MAX_TRIES
        wait = _row(client, a["id"])["wait"]
        assert wait["state"] == "ready" and "engine down" in wait["hold"]
        # Saving its list again clears the count; the next Complete tries again.
        app.session_manager.start_session.return_value = {"ok": True}
        _waits(client, a["id"], [b["id"]])
        _move(client, b["id"], "remediating")
        _move(client, b["id"], "complete")
        assert _starts(app) == tw.MAX_TRIES + 1 and repo.get_task(a["id"]).status.value == "working"

    def test_starting_it_yourself_first_means_no_automatic_start(self, world):
        app, client, repo = world
        a, b = _mk(client, "Checkout page"), _mk(client, "Payment form")
        _waits(client, a["id"], [b["id"]])
        client.post(f"/api/kanban/tasks/{a['id']}/sessions?project={PROJECT}", json={"session_id": "mine"})
        assert _row(client, a["id"])["wait"]["state"] == "flagged"      # started before B was Complete
        _move(client, b["id"], "complete")
        assert _starts(app) == 0 and _row(client, a["id"])["wait"]["state"] == "started"

    def test_deleting_a_task_never_releases_what_waited_on_it(self, world):
        app, client, repo = world
        a, b = _mk(client, "Checkout page"), _mk(client, "Payment form")
        _waits(client, a["id"], [b["id"]])
        assert client.delete(f"/api/kanban/tasks/{b['id']}?project={PROJECT}").status_code == 200
        ta._pass(app, PROJECT, PROJECT)
        assert _starts(app) == 0
        wait = _row(client, a["id"])["wait"]
        assert wait["state"] == "waiting" and wait["waits_on"][0] == {"id": b["id"], "title": "A task that was removed", "state": "missing"}
        # Deleting the waiting task drops its own record.
        client.delete(f"/api/kanban/tasks/{a['id']}?project={PROJECT}")
        assert tw.load(PROJECT)["waits"] == {}

    def test_a_part_of_a_task_neither_waits_nor_is_waited_on(self, world):
        app, client, repo = world
        top, other = _mk(client, "Checkout page"), _mk(client, "Payment form")
        part = _mk(client, "Card field", parent_id=top["id"])
        r = _waits(client, part["id"], [other["id"]])
        assert r.status_code == 400 and r.get_json()["code"] == "not_top_level"
        r = _waits(client, other["id"], [part["id"]])
        assert r.status_code == 400 and r.get_json()["code"] == "unknown_task"
        assert _waits(client, "nope", []).status_code == 404

    def test_what_a_task_could_wait_on_leaves_out_what_would_make_a_circle(self, world):
        app, client, repo = world
        a, b, c = _mk(client, "Alpha"), _mk(client, "Beta"), _mk(client, "Gamma")
        _waits(client, b["id"], [a["id"]])
        d = client.get(f"/api/queue/tasks/{a['id']}/waits?project={PROJECT}").get_json()
        assert [x["title"] for x in d["candidates"]] == ["Gamma"]
        assert d["unblocks"] == [{"id": b["id"], "title": "Beta"}] and d["unblocks_count"] == 1 and d["can_wait"]
        d = client.get(f"/api/queue/tasks/{b['id']}/waits?project={PROJECT}").get_json()
        assert {x["title"]: x["waits"] for x in d["candidates"]} == {"Alpha": True, "Gamma": False}
        assert client.get(f"/api/queue/tasks/nope/waits?project={PROJECT}").status_code == 404

    def test_a_board_where_nothing_waits_is_left_as_it_was(self, world):
        app, client, repo = world
        t = _mk(client, "Checkout page")
        assert "wait" not in _row(client, t["id"])
        assert not (tw._DIR / f"{PROJECT}.json").exists()

    def test_confirming_needs_a_complete_task(self, world):
        app, client, repo = world
        t = _mk(client, "Checkout page")
        assert client.post(f"/api/queue/tasks/{t['id']}/confirm-complete?project={PROJECT}", headers=PAGE).status_code == 409
        assert client.post(f"/api/queue/tasks/nope/confirm-complete?project={PROJECT}", headers=PAGE).status_code == 404

    def test_the_start_button_and_the_automatic_start_send_the_same_request(self, world):
        app, client, repo = world
        from web import workflow_queue as wq
        t = _mk(client, "Checkout page")
        d = client.get(f"/api/queue/tasks/{t['id']}/prompt?project={PROJECT}&session_id=x").get_json()
        assert d["prompt"] == wq.ORCHESTRATOR_START


class TestUnblocksTheMost:
    def test_sessions_count_what_waits_on_their_task(self, world):
        app, client, repo = world
        from web.routes.kanban_api import unblocks_by_session
        with app.test_request_context(f"/?project={PROJECT}"):
            assert unblocks_by_session(PROJECT) == {}
        base, mid = _mk(client, "Payment form"), _mk(client, "Checkout page")
        leaf, done = _mk(client, "Receipts"), _mk(client, "Old page")
        part = _mk(client, "Card field", parent_id=base["id"])
        _waits(client, mid["id"], [base["id"]])
        _waits(client, leaf["id"], [mid["id"]])
        _waits(client, done["id"], [base["id"]])
        _move(client, done["id"], "complete")
        for task, sid in ((base, "s-base"), (part, "s-part"), (mid, "s-mid"), (leaf, "s-leaf")):
            client.post(f"/api/kanban/tasks/{task['id']}/sessions?project={PROJECT}", json={"session_id": sid})
        with app.test_request_context(f"/?project={PROJECT}"):
            got = unblocks_by_session(PROJECT)
        # Two unfinished tasks wait on Payment form (one through another); a
        # finished one is not counted.  A part's session counts for its task.
        assert got == {"s-base": 2, "s-part": 2, "s-mid": 1}

    def test_the_order_puts_most_first_and_keeps_longest_wait_inside_a_tie(self, world, monkeypatch):
        app, client, repo = world
        from web.routes import inbox_api, kanban_api
        monkeypatch.setattr(kanban_api, "unblocks_by_session", lambda project: {"s2": 3, "s4": 1} if project == "p" else {})
        items = [{"session_id": f"s{i}", "project": "p" if i != 3 else "q", "waiting_since": i} for i in range(1, 5)]
        out = inbox_api._by_unblocks(items)
        assert [(it["session_id"], it["unblocks"]) for it in out] == [("s2", 3), ("s4", 1), ("s1", 0), ("s3", 0)]
        assert "unblocks" not in items[0]

    def test_the_route_takes_the_order_and_refuses_another(self, world):
        app, client, repo = world
        assert client.get("/api/needs-you?order=sideways").status_code == 400
        r = client.get("/api/needs-you?order=unblocks")
        assert r.status_code == 200 and r.get_json()["items"] == []
        assert client.get("/api/needs-you?order=waiting").status_code == 200
