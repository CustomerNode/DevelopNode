"""The stop runs the Publish scan on what the turn changed (src/engine/turn_scan.py).

Each test builds its own small git repository; the scan rules are the real
Publish scan's, run from this checkout's src/.  The key below is assembled at
run time so this file itself never holds one.
"""
import subprocess
from pathlib import Path

import pytest

from engine import turn_scan
from engine.handoff_evidence import Action, TurnFacts

SRC = Path(turn_scan.__file__).resolve().parents[1]
KEY = "AKIA" + "Q7" * 8          # the shape of a cloud access key, made up


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBENODE_TURN_SCAN", "1")
    monkeypatch.setenv("VIBENODE_USER_WORDS_GUARD", "0")
    r = tmp_path / "repo"
    r.mkdir()
    run = lambda *a: subprocess.run(["git", "-C", str(r), *a], check=True, capture_output=True)
    run("init", "-q")
    run("config", "user.email", "test@example.com")
    run("config", "user.name", "Test Person")
    (r / "app.py").write_text("print('hello')\n", encoding="utf-8")
    (r / "other.py").write_text("x = 1\n", encoding="utf-8")
    (r / ".gitignore").write_text("private/\n", encoding="utf-8")
    run("add", ".")
    run("commit", "-q", "-m", "start")
    return r


def _facts(repo, *actions):
    return TurnFacts(turn_actions=list(actions), cwd=str(repo))


def _problems(repo, *actions):
    return turn_scan.problems(_facts(repo, *actions), root=repo, src=SRC)


def test_a_key_written_by_an_edit_this_turn_is_sent_back(repo):
    (repo / "app.py").write_text(f"print('hello')\nKEY = '{KEY}'\n", encoding="utf-8")
    probs = _problems(repo, Action("Edit", str(repo / "app.py"), True))
    assert probs and probs[0].startswith("app.py: AWS Access Key")
    assert "Reword them now" in probs[-1]


def test_a_key_written_from_the_shell_is_caught_when_the_command_names_the_file(repo):
    (repo / "notes.py").write_text(f"KEY = '{KEY}'\n", encoding="utf-8")
    probs = _problems(repo, Action("Bash", f"cd {repo.as_posix()} && python make.py > notes.py", True))
    assert probs and probs[0].startswith("notes.py: AWS Access Key")


def test_a_key_that_landed_from_a_private_copy_belongs_to_the_turn_that_edited_it_there(repo, tmp_path, monkeypatch):
    """The edit call names the file in the session's copy; what is scanned is
    the project's file it landed in."""
    from shared import working_copy as wc
    monkeypatch.setenv("VIBENODE_COPIES_DIR", str(tmp_path / "copies"))
    monkeypatch.delenv(wc.SESSION_ENV, raising=False)
    copy = Path(wc.create(repo, "one")["path"])
    (repo / "app.py").write_text(f"print('hello')\nKEY = '{KEY}'\n", encoding="utf-8")     # as it landed
    probs = _problems(repo, Action("Edit", str(copy / "app.py"), True))
    assert probs and probs[0].startswith("app.py: AWS Access Key")


def test_a_file_this_turn_never_named_is_not_blamed_on_it(repo):
    (repo / "other.py").write_text(f"x = 1\nKEY = '{KEY}'\n", encoding="utf-8")   # another session's
    (repo / "app.py").write_text("print('hi')\n", encoding="utf-8")
    assert _problems(repo, Action("Edit", str(repo / "app.py"), True)) == []


def test_only_lines_the_turn_added_are_scanned(repo, tmp_path):
    subprocess.run(["git", "-C", str(repo), "config", "core.autocrlf", "false"], check=True)
    (repo / "app.py").write_text(f"KEY = '{KEY}'\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "commit", "-qam", "old line"], check=True)
    (repo / "app.py").write_text(f"KEY = '{KEY}'\nprint('new')\n", encoding="utf-8")
    assert _problems(repo, Action("Edit", str(repo / "app.py"), True)) == []


def test_ignored_files_and_clean_turns_pass(repo):
    (repo / "private").mkdir()
    (repo / "private" / "k.py").write_text(f"KEY = '{KEY}'\n", encoding="utf-8")
    assert _problems(repo, Action("Write", str(repo / "private" / "k.py"), True)) == []
    (repo / "app.py").write_text("print('clean')\n", encoding="utf-8")
    assert _problems(repo, Action("Edit", str(repo / "app.py"), True)) == []


def test_the_kill_switch_and_a_turn_with_no_calls(repo, monkeypatch):
    (repo / "app.py").write_text(f"KEY = '{KEY}'\n", encoding="utf-8")
    assert _problems(repo) == []
    monkeypatch.setenv("VIBENODE_TURN_SCAN", "0")
    assert _problems(repo, Action("Edit", str(repo / "app.py"), True)) == []


def test_it_fails_open_when_the_scan_cannot_run(repo, monkeypatch):
    (repo / "app.py").write_text(f"KEY = '{KEY}'\n", encoding="utf-8")
    monkeypatch.setattr(turn_scan, "scan", lambda *a, **k: (_ for _ in ()).throw(OSError("no python")))
    assert _problems(repo, Action("Edit", str(repo / "app.py"), True)) == []


def test_the_stop_sends_the_turn_back_with_the_findings(repo, monkeypatch):
    from engine import smart_termination as st
    (repo / "app.py").write_text(f"KEY = '{KEY}'\n", encoding="utf-8")
    real = turn_scan.problems
    monkeypatch.setattr(turn_scan, "problems", lambda facts: real(facts, root=repo, src=SRC))
    monkeypatch.setattr(turn_scan, "_vn_mtime", Path(turn_scan.__file__).stat().st_mtime_ns, raising=False)
    found = st.turn_scan_problems(_facts(repo, Action("Edit", str(repo / "app.py"), True)))
    assert found and "AWS Access Key" in found[0]
    reason = st.review("no card here", continued=False, sendbacks=st.MAX_SENDBACKS,
                       facts=_facts(repo, Action("Edit", str(repo / "app.py"), True)), self_check=False)
    assert reason and "AWS Access Key" in reason
