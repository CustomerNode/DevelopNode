"""A turn's own tests before it may say it is finished (src/engine/turn_tests.py).

Each test builds a small git repository of its own.  Most inject the test
runner; one runs the real thing end to end in that small repository.
"""
import json
import subprocess
from pathlib import Path

import pytest

from engine import turn_tests as tt
from engine.handoff_evidence import Action, TurnFacts

DONE = {"type": "done"}


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBENODE_TURN_TESTS", "1")
    monkeypatch.setattr(tt, "mode", lambda: "enforce")
    monkeypatch.setattr(tt, "stamp_dir", lambda: tmp_path / "stamps")
    monkeypatch.setattr(tt, "watch_path", lambda: tmp_path / "watch.jsonl")
    tt._mentions_cache.update(at=0.0, root=None, texts={})
    r = tmp_path / "repo"
    for d in ("src/web/routes", "src/web/static/js", "tests", "notes"):
        (r / d).mkdir(parents=True)
    run = lambda *a: subprocess.run(["git", "-C", str(r), *a], check=True, capture_output=True)
    run("init", "-q")
    run("config", "user.email", "test@example.com")
    run("config", "user.name", "Test Person")
    (r / ".gitignore").write_text("notes/\n__pycache__/\n", encoding="utf-8")
    (r / "src/calc.py").write_text("def double(n):\n    return n * 2\n", encoding="utf-8")
    (r / "src/other.py").write_text("LIMIT = 3\n", encoding="utf-8")
    (r / "src/web/routes/things.py").write_text("ROUTES = []\n", encoding="utf-8")
    (r / "src/web/static/js/panel.js").write_text("var a = 1;\n", encoding="utf-8")
    (r / "tests/test_calc.py").write_text(
        "import sys, pathlib\nsys.path.insert(0, str(pathlib.Path(__file__).parents[1] / 'src'))\n"
        "import calc, other\n\n"
        "def test_double():\n    assert calc.double(2) == 4\n\n"
        "def test_limit():\n    assert other.LIMIT == 3\n\n"
        "def test_old_bug():\n    assert calc.double(0) == 1\n", encoding="utf-8")
    (r / "tests/test_calc_edges.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    (r / "tests/test_page.py").write_text("# drives panel.js in a browser\ndef test_ok():\n    assert True\n",
                                          encoding="utf-8")
    for name in ("test_layering", "test_engine_knobs", "test_vocabulary", "test_replace_dollar_patterns",
                 "test_api_docs_coverage", "test_code_pipeline_calc"):
        (r / "tests" / f"{name}.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    run("add", ".")
    run("commit", "-q", "-m", "start")
    return r


def _facts(repo, *paths, sid="sess-1"):
    return TurnFacts(turn_actions=[Action("Edit", str(repo / p), True) for p in paths],
                     cwd=str(repo), session_id=sid)


def test_only_code_this_turn_edited_inside_the_repository_counts(repo, tmp_path):
    (repo / "notes/plan.md").write_text("x", encoding="utf-8")
    acts = [Action("Edit", str(repo / "src/calc.py"), True),
            Action("Write", str(repo / "notes/plan.md") + " (write 1 chars)", True),   # ignored by git
            Action("Write", str(tmp_path / "elsewhere.py"), True),                      # another folder
            Action("Bash", f"sed -i s/3/4/ {repo}/src/other.py", True),                 # not an edit tool
            Action("Edit", "src/web/static/js/panel.js", True)]                         # relative to cwd
    assert tt.edited(acts, repo, str(repo)) == ["src/calc.py", "src/web/static/js/panel.js"]


def test_an_edit_made_in_a_private_copy_is_an_edit_of_the_projects_file(repo, tmp_path, monkeypatch):
    """A session whose changes go through its own copy still changed code:
    placed only by the repository's folder, such a turn looked empty."""
    from shared import working_copy as wc
    monkeypatch.setenv("VIBENODE_COPIES_DIR", str(tmp_path / "copies"))
    monkeypatch.delenv(wc.SESSION_ENV, raising=False)
    copy = Path(wc.create(repo, "one")["path"])
    other = tmp_path / "other"
    other.mkdir()
    subprocess.run(["git", "-C", str(other), "init", "-q"], check=True, capture_output=True)
    acts = [Action("Edit", str(copy / "src/calc.py"), True),
            Action("Write", str(copy / "notes/plan.md"), True),          # ignored there as here
            Action("Edit", str(repo / "src/other.py"), True)]
    assert tt.edited(acts, repo, str(repo)) == ["src/calc.py", "src/other.py"]
    assert tt.edited(acts[:1], other, str(other)) == []                  # a copy of another repository
    assert wc.project_path(copy / "src/calc.py", repo) == "src/calc.py"
    assert wc.project_path(copy / "src/calc.py", other) is None and wc.project_path(repo / "src/calc.py") is None


def test_the_tests_picked_are_the_guards_the_namesakes_and_the_ones_that_mention_it(repo):
    assert tt.select(["src/calc.py"], repo) == [
        "tests/test_layering.py", "tests/test_engine_knobs.py",
        "tests/test_calc.py", "tests/test_calc_edges.py"]
    assert tt.select(["src/web/static/js/panel.js"], repo) == [
        "tests/test_vocabulary.py", "tests/test_replace_dollar_patterns.py", "tests/test_page.py"]
    picked = tt.select(["src/web/routes/things.py", "tests/test_page.py"], repo)
    assert picked[0] == "tests/test_page.py" and "tests/test_api_docs_coverage.py" in picked
    assert not any("code_pipeline" in t for t in tt.select(["src/calc.py"], repo))
    assert tt.select([], repo) == []


def test_a_finished_summary_without_a_run_is_sent_back_with_the_command(repo):
    facts = _facts(repo, "src/calc.py")
    probs = tt.problems(facts, DONE, root=repo)
    assert len(probs) == 1 and "src/calc.py" in probs[0] and "turn_tests.py" in probs[0]
    assert tt.problems(facts, {"type": "explain"}, root=repo) == []          # not a finished claim
    assert tt.problems(facts, {"type": "explain", "stands": "applied"}, root=repo)
    assert tt.problems(TurnFacts(turn_actions=[], cwd=str(repo), session_id="s"), DONE, root=repo) == []
    assert tt.problems(_facts(repo, "src/calc.py", sid=""), DONE, root=repo) == []   # no id, no stamp to find


def test_a_passing_run_stamps_the_files_and_a_later_edit_unstamps_them(repo):
    facts = _facts(repo, "src/calc.py")
    seen = []
    said = []

    def run(tree, targets, seconds):
        seen.append((Path(tree), list(targets)))
        return 0, "4 passed in 0.1s"

    assert tt.run_for("sess-1", facts, root=repo, run=run, out=said.append) == 0
    assert seen == [(repo, tt.select(["src/calc.py"], repo))]
    assert tt.read_stamp("sess-1")["verdict"] == "passed"
    assert tt.problems(facts, DONE, root=repo) == []
    assert tt.problems(_facts(repo, "src/calc.py", sid="sess-2"), DONE, root=repo)   # another session's stamp
    (repo / "src/calc.py").write_text("def double(n):\n    return n + n\n", encoding="utf-8")
    probs = tt.problems(facts, DONE, root=repo)
    assert probs and "changed after the tests last ran" in probs[0]


def test_only_failures_this_turns_files_cause_are_held_against_it(repo):
    # Another session's uncommitted change breaks test_limit; this turn breaks
    # test_double; test_old_bug was failing at the last commit already.
    (repo / "src/other.py").write_text("LIMIT = 4\n", encoding="utf-8")
    (repo / "src/calc.py").write_text("def double(n):\n    return n * 3\n", encoding="utf-8")
    facts = _facts(repo, "src/calc.py")
    said = []
    assert tt.run_for("sess-1", facts, root=repo, seconds=120, out=said.append) == 1
    stamp = tt.read_stamp("sess-1")
    assert stamp["verdict"] == "failed"
    assert stamp["yours"] == ["tests/test_calc.py::test_double"]
    text = "\n".join(said)
    assert "Already failing at the last commit" in text and "test_old_bug" in text
    assert "broken by other changes in the shared tree" in text and "test_limit" in text
    probs = tt.problems(facts, DONE, root=repo)
    assert probs and "test_double" in probs[0] and "test_limit" not in probs[0]
    # Nothing in the shared tree or its git state was touched by the sorting.
    out = subprocess.run(["git", "-C", str(repo), "status", "--porcelain"], capture_output=True, text=True)
    assert sorted(out.stdout.split()) == ["M", "M", "src/calc.py", "src/other.py"]
    assert subprocess.run(["git", "-C", str(repo), "worktree", "list"], capture_output=True,
                          text=True).stdout.count("\n") == 1
    # Fixed: the others' failure and the old one no longer hold the turn.
    (repo / "src/calc.py").write_text("def double(n):\n    return n + n\n", encoding="utf-8")
    assert tt.run_for("sess-1", facts, root=repo, seconds=120, out=said.append) == 0
    assert tt.read_stamp("sess-1")["verdict"] == "passed_yours"
    assert tt.problems(facts, DONE, root=repo) == []


def test_a_test_file_the_turn_wrote_is_its_own(repo):
    (repo / "tests/test_new.py").write_text("def test_fresh():\n    assert 1 == 2\n", encoding="utf-8")
    facts = TurnFacts(turn_actions=[Action("Write", str(repo / "tests/test_new.py"), True)],
                      cwd=str(repo), session_id="sess-1")
    assert tt.run_for("sess-1", facts, root=repo, seconds=120, out=lambda *_: None) == 1
    assert tt.read_stamp("sess-1")["yours"] == ["tests/test_new.py::test_fresh"]


def test_a_run_that_proves_nothing_never_holds_the_turn_and_says_so(repo):
    facts = _facts(repo, "src/calc.py")
    said = []
    assert tt.run_for("sess-1", facts, root=repo, run=lambda *a: (None, ""), out=said.append) == 0
    assert tt.read_stamp("sess-1")["verdict"] == "timeout"
    assert any("NOT proven" in s for s in said)
    assert tt.problems(facts, DONE, root=repo) == []
    assert tt.run_for("sess-1", facts, root=repo, run=lambda *a: (4, "usage error"), out=said.append) == 0
    assert tt.read_stamp("sess-1")["verdict"] == "error"
    assert tt.run_for("sess-1", TurnFacts(turn_actions=[], session_id="sess-1"), root=repo,
                      out=said.append) == 2


def test_watching_records_and_refuses_nothing_and_off_does_nothing(repo, monkeypatch, tmp_path):
    facts = _facts(repo, "src/calc.py")
    monkeypatch.setattr(tt, "mode", lambda: "observe")
    assert tt.problems(facts, DONE, root=repo) == []
    rec = json.loads((tmp_path / "watch.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert rec["files"] == ["src/calc.py"] and rec["session"] == "sess-1"
    monkeypatch.setattr(tt, "mode", lambda: "off")
    assert tt.problems(facts, DONE, root=repo) == []
    assert len((tmp_path / "watch.jsonl").read_text(encoding="utf-8").splitlines()) == 1


def test_the_switches(monkeypatch):
    import shared.config as cfg
    monkeypatch.setattr(cfg, "get_kanban_config", lambda: {"tests_before_done": "enforce"})
    monkeypatch.setenv("VIBENODE_TURN_TESTS", "1")
    assert tt.mode() == "enforce"
    monkeypatch.setenv("VIBENODE_TURN_TESTS", "0")
    assert tt.mode() == "off"
    monkeypatch.setenv("VIBENODE_TURN_TESTS", "1")
    monkeypatch.setattr(cfg, "get_kanban_config", lambda: {"tests_before_done": "sometimes"})
    assert tt.mode() == "off"
    monkeypatch.setattr(cfg, "get_kanban_config", lambda: {})
    assert tt.mode() == "off"


def test_a_fault_never_traps_a_turn(repo, monkeypatch):
    monkeypatch.setattr(tt, "select", lambda *a: (_ for _ in ()).throw(OSError("no tests folder")))
    assert tt.problems(_facts(repo, "src/calc.py"), DONE, root=repo) == []


def test_reading_a_pytest_summary():
    out = ("FAILED tests/test_a.py::test_one - assert 1 == 2\n"
           "ERROR tests/test_b.py::test_two\nFAILED tests/test_a.py::test_one - again\n"
           "2 failed, 3 passed, 1 error in 0.4s\n")
    assert tt.failing(out) == ["tests/test_a.py::test_one", "tests/test_b.py::test_two"]
    assert tt._counts(out) == {"failed": 2, "passed": 3, "error": 1}


def test_the_transcript_reader_names_an_edited_file_as_the_engine_does(tmp_path, monkeypatch):
    """The summary check reads a session's history from its transcript; the
    stop reads the engine's live entries.  Both must name an edit's target the
    same way, whatever order the tool's input keys came in, or the two judge
    different files."""
    from engine.backends.claude_store import ClaudeJsonlStore
    from engine.session_manager import SessionManager
    inputs = [("Edit", {"replace_all": False, "file_path": "/work/repo/src/calc.py",
                        "old_string": "a", "new_string": "b"}),
              ("Write", {"content": "x = 1\n", "file_path": "/work/repo/src/new.py"}),
              ("NotebookEdit", {"new_source": "1", "notebook_path": "/work/repo/nb.ipynb"})]
    blocks = [{"type": "tool_use", "id": f"t{i}", "name": name, "input": inp}
              for i, (name, inp) in enumerate(inputs)]
    transcript = tmp_path / "s.jsonl"
    transcript.write_text(
        json.dumps({"type": "user", "message": {"role": "user", "content": "change it"}}) + "\n"
        + json.dumps({"type": "assistant", "message": {"role": "assistant", "content": blocks}}) + "\n",
        encoding="utf-8")
    monkeypatch.setattr(ClaudeJsonlStore, "find_session_path", lambda self, sid, cwd="": transcript)
    rows = [r for r in ClaudeJsonlStore().read_log_entries("s", max_entries=0) if r.get("kind") == "tool_use"]
    assert [r["desc"] for r in rows] == ["/work/repo/src/calc.py",
                                         "/work/repo/src/new.py (write 6 chars)", "/work/repo/nb.ipynb"]
    for (name, inp), row in zip(inputs[:2], rows):
        assert row["desc"] == SessionManager._extract_tool_desc(inp)
    acts = [Action(r["name"], r["desc"], True) for r in rows]
    assert tt.edited(acts, Path("/work/repo")) == ["src/calc.py", "src/new.py"]
    # The form an older reader wrote is still understood.
    assert tt.edited([Action("Write", "file_path: /work/repo/src/calc.py", True)], Path("/work/repo")) == ["src/calc.py"]


def test_the_stop_and_the_summary_check_both_ask_for_the_run(repo, monkeypatch):
    """Wired into the review every stop and every summary check runs, and kept
    going past the two polish tries: a finished claim with no test run behind
    it is not polish."""
    from engine import smart_termination as st
    real = tt.problems
    monkeypatch.setattr(tt, "problems",
                        lambda facts, card=None, session_id="": real(facts, card, root=repo, session_id=session_id))
    monkeypatch.setattr(tt, "_vn_mtime", Path(tt.__file__).stat().st_mtime_ns, raising=False)
    # The guard table too: its first load in a process reloads this module,
    # which would put the real function back in place of the one above.
    from shared import test_guards as tg
    monkeypatch.setattr(tg, "_vn_mtime", Path(tg.__file__).stat().st_mtime_ns, raising=False)
    facts = _facts(repo, "src/calc.py")
    found = st.turn_gate_problems(facts, DONE)
    assert len(found) == 1 and "turn_tests.py" in found[0]
    card = '```handoff\n{"type": "done", "title": "Sums"}\n```'
    reason = st.review(card, continued=False, sendbacks=st.MAX_SENDBACKS, facts=facts, self_check=False)
    assert reason and "turn_tests.py" in reason
    first = st.review(card, continued=False, sendbacks=0, facts=facts, self_check=False)
    assert "Before this change may be called finished" in first
    # With the run done, the gate says nothing.
    assert tt.run_for("sess-1", facts, root=repo, run=lambda *a: (0, "1 passed"), out=lambda *_: None) == 0
    assert st.turn_gate_problems(facts, DONE) == []
    # A gate that cannot load, or raises, never traps a turn.
    monkeypatch.setattr(tt, "problems", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    assert st.turn_gate_problems(facts, DONE) == []


def test_a_stamp_is_found_under_the_id_the_tool_ran_with(repo):
    """The engine may know a session by the id it launched it with while the
    session's own tools run under another: the run's stamp counts under either."""
    facts = _facts(repo, "src/calc.py", sid="launch-id")
    assert tt.run_for("cli-id", facts, root=repo, run=lambda *a: (0, "1 passed"), out=lambda *_: None) == 0
    assert tt.problems(facts, DONE, root=repo)                                # the launch id alone finds nothing
    assert tt.problems(facts, DONE, root=repo, session_id="cli-id") == []
    assert tt.problems(_facts(repo, "src/calc.py", sid=""), DONE, root=repo, session_id="cli-id") == []


def test_the_skeleton_says_it_up_front_only_for_this_repository_and_only_when_on(repo, monkeypatch, tmp_path):
    from engine import handoff_check as hc, risk_review as rr
    monkeypatch.setattr(tt, "ROOT", repo)
    monkeypatch.setattr(rr, "mode", lambda: "off")
    text = hc.gate_guides(str(repo))
    assert "turn_tests.py" in text and "RISKY" not in text
    assert hc.gate_guides(str(repo / "src")) == text                 # a folder inside it
    assert hc.gate_guides(str(tmp_path)) == ""                       # another project
    assert hc.gate_guides("") == ""
    monkeypatch.setattr(rr, "mode", lambda: "enforce")
    assert "Independent review" in hc.gate_guides(str(repo))
    monkeypatch.setattr(tt, "mode", lambda: "off")
    monkeypatch.setattr(rr, "mode", lambda: "off")
    assert hc.gate_guides(str(repo)) == ""
    assert "turn_tests.py" not in hc.start_text("done", TurnFacts(cwd=str(repo)))


def test_a_failing_test_only_another_session_has_does_not_hide_this_turns_breakage(repo):
    """Another session's untracked test file mentions the same source file and
    fails.  The clean copy does not have it, which must not stop the sorting:
    this turn's own breakage is still held."""
    (repo / "tests/test_calc_extra.py").write_text(
        "# about calc.py\ndef test_theirs():\n    assert False\n", encoding="utf-8")
    (repo / "src/calc.py").write_text("def double(n):\n    return n * 3\n", encoding="utf-8")
    said = []
    assert tt.run_for("sess-1", _facts(repo, "src/calc.py"), root=repo, seconds=120, out=said.append) == 1
    stamp = tt.read_stamp("sess-1")
    assert stamp["verdict"] == "failed" and stamp["yours"] == ["tests/test_calc.py::test_double"]
    assert "test_theirs" in "\n".join(said)


def test_an_old_failure_in_a_test_file_the_turn_edited_is_not_held(repo):
    (repo / "tests/test_calc.py").write_text(
        (repo / "tests/test_calc.py").read_text(encoding="utf-8")
        + "\ndef test_added():\n    assert calc.double(3) == 6\n", encoding="utf-8")
    said = []
    assert tt.run_for("sess-1", _facts(repo, "tests/test_calc.py"), root=repo, seconds=120,
                      out=said.append) == 0
    assert tt.read_stamp("sess-1")["verdict"] == "passed_yours"
    assert "Already failing at the last commit" in "\n".join(said)


def test_a_new_failing_test_in_an_edited_file_is_the_turns(repo):
    (repo / "tests/test_calc.py").write_text(
        (repo / "tests/test_calc.py").read_text(encoding="utf-8")
        + "\ndef test_added():\n    assert calc.double(3) == 7\n", encoding="utf-8")
    assert tt.run_for("sess-1", _facts(repo, "tests/test_calc.py"), root=repo, seconds=120,
                      out=lambda *_: None) == 1
    assert tt.read_stamp("sess-1")["yours"] == ["tests/test_calc.py::test_added"]


def test_a_broken_harness_is_the_turns(repo):
    (repo / "tests/conftest.py").write_text("import no_such_module_here\n", encoding="utf-8")
    facts = _facts(repo, "tests/conftest.py")
    assert tt.select(["tests/conftest.py"], repo) == ["tests/test_layering.py"]
    said = []
    assert tt.run_for("sess-1", facts, root=repo, seconds=120, out=said.append) == 1
    assert tt.read_stamp("sess-1")["verdict"] == "failed"
    assert any("stop running with your files" in s for s in said)


def test_a_sort_that_gets_no_answer_holds_nothing_and_says_so(repo):
    (repo / "src/calc.py").write_text("def double(n):\n    return n * 3\n", encoding="utf-8")
    calls = []

    def run(tree, targets, seconds):
        calls.append(tree)
        if len(calls) == 1:                   # the shared tree: a real failure
            return 1, "FAILED tests/test_calc.py::test_double - assert 6 == 4\n1 failed, 3 passed in 0.1s"
        return 4, "ERROR: not found"          # the clean copy gives no answer
    said = []
    assert tt.run_for("sess-1", _facts(repo, "src/calc.py"), root=repo, run=run, out=said.append) == 0
    assert tt.read_stamp("sess-1")["verdict"] == "unsorted"
    assert any("NOT proven and not held" in s for s in said)


def test_a_refused_edit_is_not_a_change(repo):
    acts = [Action("Edit", str(repo / "src/calc.py"), False)]
    assert tt.edited(acts, repo, str(repo)) == []


def test_a_parametrized_id_with_spaces_is_read_whole():
    out = "FAILED tests/test_x.py::test_p[a b] - assert 1\nFAILED tests/test_x.py::test_q - x\n"
    assert tt.failing(out) == ["tests/test_x.py::test_p[a b]", "tests/test_x.py::test_q"]
