"""A risky change is read by someone who did not write it (src/engine/risk_review.py)."""
import json
import subprocess

import pytest

from engine import risk_review as rr
from engine.handoff_evidence import Action, TurnFacts

DONE = {"type": "done"}
REVIEWED = {"type": "done", "verified": [{"check": "Independent review: read the three changed files",
                                         "result": "one real fault, fixed", "ok": True}]}


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBENODE_RISK_REVIEW", "1")
    monkeypatch.setattr(rr, "mode", lambda: "enforce")
    monkeypatch.setattr(rr, "watch_path", lambda: tmp_path / "watch.jsonl")
    r = tmp_path / "repo"
    for d in ("src/web", "src/engine", "tests"):
        (r / d).mkdir(parents=True)
    run = lambda *a: subprocess.run(["git", "-C", str(r), *a], check=True, capture_output=True)
    run("init", "-q")
    run("config", "user.email", "test@example.com")
    run("config", "user.name", "Test Person")
    (r / "src/web/page.py").write_text("A = 1\n", encoding="utf-8")
    (r / "src/web/mobile_auth.py").write_text("ALLOW = []\n", encoding="utf-8")
    (r / "src/engine/fast.py").write_text(
        "def f():\n    # PERF-CRITICAL: measured, keep the cache\n    return 1\n\n\n\n\n\n\n\n\ndef g():\n    return 2\n",
        encoding="utf-8")
    run("add", ".")
    run("commit", "-q", "-m", "start")
    return r


def _edit(repo, rel, text):
    (repo / rel).parent.mkdir(parents=True, exist_ok=True)
    (repo / rel).write_text(text, encoding="utf-8")
    return Action("Edit", str(repo / rel), True)


def _facts(repo, *actions):
    return TurnFacts(turn_actions=list(actions), cwd=str(repo), session_id="sess-1")


def test_a_small_ordinary_change_is_not_graded_risky(repo):
    a = _edit(repo, "src/web/page.py", "A = 2\n")
    assert rr.problems(_facts(repo, a), DONE, root=repo) == []
    assert rr.grade(["src/web/page.py"]) == {"risky": False, "reasons": [], "files": 1}


def test_a_protected_area_is_risky_whatever_its_size(repo):
    a = _edit(repo, "src/web/mobile_auth.py", "ALLOW = ['x']\n")
    probs = rr.problems(_facts(repo, a), DONE, root=repo)
    assert len(probs) == 1 and "who may do what" in probs[0] and "Independent review" in probs[0]
    assert rr.problems(_facts(repo, a), {"type": "explain"}, root=repo) == []   # nothing called finished


def test_size_counts_code_files_the_turn_edited_not_tests(repo):
    tests_only = [_edit(repo, f"tests/test_m{i}.py", "x = 1\n") for i in range(rr.MAX_FILES)]
    assert rr.problems(_facts(repo, *tests_only), DONE, root=repo) == []
    many = [_edit(repo, f"src/web/m{i}.py", "x = 1\n") for i in range(rr.MAX_FILES)]
    assert f"{rr.MAX_FILES} code files" in rr.problems(_facts(repo, *many), DONE, root=repo)[0]
    assert rr.problems(_facts(repo, *many[:-1]), DONE, root=repo) == []


def test_a_change_beside_a_performance_marker_is_risky_and_one_far_from_it_is_not(repo):
    text = (repo / "src/engine/fast.py").read_text(encoding="utf-8")
    near = _edit(repo, "src/engine/fast.py", text.replace("return 1", "return 10"))
    assert "performance marker" in rr.problems(_facts(repo, near), DONE, root=repo)[0]
    far = _edit(repo, "src/engine/fast.py", text.replace("return 2", "return 20"))
    assert rr.problems(_facts(repo, far), DONE, root=repo) == []


def test_a_reviewer_that_ran_after_the_edit_and_is_shown_lets_the_turn_end(repo):
    edit = _edit(repo, "src/web/mobile_auth.py", "ALLOW = ['x']\n")
    review = Action("Agent", "Independent review of the access change", True)
    # Reviewed but not shown in the summary: asked to show it, nothing more.
    probs = rr.problems(_facts(repo, edit, review), DONE, root=repo)
    assert len(probs) == 1 and "does not show" in probs[0]
    assert rr.problems(_facts(repo, edit, review), REVIEWED, root=repo) == []
    # A line in the summary with no reviewer behind it proves nothing.
    assert "launch ONE fresh agent" in rr.problems(_facts(repo, edit), REVIEWED, root=repo)[0]


def test_what_counts_as_a_review(repo):
    edit = Action("Edit", "/x/a.py", True)
    assert rr.reviewed([edit, Action("Agent", "Review the change", True)])
    assert rr.reviewed([edit, Action("Task", "description: adversarial audit of the diff", True)])
    assert rr.reviewed([edit, Action("Bash", "curl -s -X POST http://127.0.0.1:5050/api/chatgpt/ask -d @p.json", True)])
    assert rr.reviewed([edit, Action("Bash", "cd src/features && python -m pipeline.run_check execute --decision d1", True)])
    assert not rr.reviewed([Action("Agent", "Review the plan", True), edit])            # before anything was written
    assert not rr.reviewed([edit, Action("Agent", "Build the settings page", True)])     # not a review
    assert not rr.reviewed([edit, Action("Agent", "Review the change", False)])          # it failed
    assert not rr.reviewed([edit, Action("Agent", "Review the change", True, returned=False)])   # not back yet
    assert not rr.reviewed([edit, Action("Bash", "grep -rn review src/", True)])


def test_watching_records_and_refuses_nothing(repo, monkeypatch, tmp_path):
    monkeypatch.setattr(rr, "mode", lambda: "observe")
    a = _edit(repo, "src/web/mobile_auth.py", "ALLOW = ['x']\n")
    assert rr.problems(_facts(repo, a), DONE, root=repo) == []
    rec = json.loads((tmp_path / "watch.jsonl").read_text(encoding="utf-8"))
    assert rec["session"] == "sess-1" and rec["reviewed"] is False and "who may do what" in rec["reasons"][0]
    monkeypatch.setattr(rr, "mode", lambda: "off")
    assert rr.problems(_facts(repo, a), DONE, root=repo) == []


def test_the_switches_and_a_fault_never_traps_a_turn(repo, monkeypatch):
    import shared.config as cfg
    monkeypatch.undo()
    monkeypatch.setattr(cfg, "get_kanban_config", lambda: {"independent_check": "enforce"})
    monkeypatch.setenv("VIBENODE_RISK_REVIEW", "1")
    assert rr.mode() == "enforce"
    monkeypatch.setenv("VIBENODE_RISK_REVIEW", "0")
    assert rr.mode() == "off"
    monkeypatch.setenv("VIBENODE_RISK_REVIEW", "1")
    monkeypatch.setattr(cfg, "get_kanban_config", lambda: {})
    assert rr.mode() == "off"
    monkeypatch.setattr(rr, "mode", lambda: "enforce")
    monkeypatch.setattr(rr, "grade", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    a = Action("Edit", str(repo / "src/web/mobile_auth.py"), True)
    assert rr.problems(_facts(repo, a), DONE, root=repo) == []


def test_other_sessions_uncommitted_lines_do_not_make_a_small_edit_risky(repo):
    """The tree is shared: a file holding hundreds of another session's
    uncommitted lines, touched by one line this turn, is not a big change."""
    big = "".join(f"y{i} = {i}\n" for i in range(600))
    (repo / "src/web/page.py").write_text(big, encoding="utf-8")      # someone else's work
    a = _edit(repo, "src/web/page.py", big + "z = 1\n")
    assert rr.problems(_facts(repo, a), DONE, root=repo) == []


def test_a_refused_edit_to_a_protected_file_asks_for_nothing(repo):
    refused = Action("Edit", str(repo / "src/web/mobile_auth.py"), False)
    assert rr.problems(_facts(repo, refused), DONE, root=repo) == []


def test_new_text_that_only_mentions_the_marker_is_not_beside_it(repo):
    a = _edit(repo, "src/web/notes.py", "# see the PERF-CRITICAL rule\nA = 1\n")
    assert rr.problems(_facts(repo, a), DONE, root=repo) == []


def test_a_background_agents_launch_receipt_is_not_a_review(repo):
    edit = _edit(repo, "src/web/mobile_auth.py", "ALLOW = ['y']\n")
    launched = Action("Agent", "Independent review of the change", True,
                      output="Async agent launched successfully. agentId: x")
    assert "Independent review" in rr.problems(_facts(repo, edit, launched), DONE, root=repo)[0]
    came_back = Action("Agent", "Independent review of the change", True, output="Found 2 faults: ...")
    assert rr.reviewed([edit, came_back]) is True


def test_the_gates_own_files_are_protected():
    assert rr.grade(["src/engine/turn_tests.py"])["risky"]
    assert rr.grade(["src/engine/risk_review.py"])["risky"]
    assert rr.grade(["src/shared/test_guards.py"])["risky"]
