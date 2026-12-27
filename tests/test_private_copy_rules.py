"""In a project with private working copies on, a session cannot write to the
shared folder directly (src/engine/copy_guard.py) and cannot call its work
done on evidence from its private copy only (private_copy_problems in
src/engine/handoff_evidence.py).  Real git repositories under tmp_path."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from engine import copy_guard, handoff_evidence, publish_guard, tool_guards  # noqa: E402
from shared import config as shared_config  # noqa: E402
from shared import working_copy as wc  # noqa: E402

SID = "33333333-cccc-4ccc-8ccc-333333333333"
PY = f'"{sys.executable}"'
DONE = {"type": "done", "title": "Export button", "headline": "Export works"}


def sh(path) -> str:
    """A folder as a shell command names it: forward slashes, which bash reads
    as the path itself (an unquoted backslash is an escape to bash)."""
    return Path(path).as_posix()


def git_bash(path) -> str:
    """The same folder as Git Bash writes it on Windows: ``/c/Users/...``."""
    text = sh(path)
    return f"/{text[0].lower()}{text[2:]}" if os.name == "nt" and text[1:2] == ":" else text


def git(cwd, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_AUTHOR_NAME="Test Person", GIT_AUTHOR_EMAIL="test@example.invalid",
               GIT_COMMITTER_NAME="Test Person", GIT_COMMITTER_EMAIL="test@example.invalid")
    p = subprocess.run(["git", *args], cwd=str(cwd), env=env, capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBENODE_COPIES_DIR", str(tmp_path / "copies"))
    r = tmp_path / "project"
    (r / "src").mkdir(parents=True)
    git(r, "init", "-q", "-b", "main")
    (r / "src" / "app.py").write_text("x = 1\n")
    (r / "ok.py").write_text("raise SystemExit(0)\n")
    (r / ".gitignore").write_text("notes/\ndata/\n")
    git(r, "add", "-A")
    git(r, "commit", "-q", "-m", "start")
    (r / "notes").mkdir()
    return r


@pytest.fixture
def copies_on(repo, monkeypatch):
    monkeypatch.setattr(shared_config, "get_kanban_config", lambda: {wc.PROJECTS_PREF: [str(repo)]})
    return repo


def facts(repo, sid=SID):
    return handoff_evidence.TurnFacts(cwd=str(repo), session_id=sid)


# ── the guard ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("tool, key", [("Edit", "file_path"), ("Write", "file_path"),
                                       ("MultiEdit", "file_path"), ("NotebookEdit", "notebook_path")])
def test_a_direct_write_to_the_shared_folder_is_refused_and_says_where_to_work(copies_on, tool, key):
    repo = copies_on
    why = copy_guard.decide(tool, {key: str(repo / "src" / "app.py")}, str(repo))
    assert why and "src/app.py" in why and "private working copies" in why
    assert " mine --repo " in why and " land --repo " in why and str(repo) in why
    assert copy_guard.decide(tool, {key: "src/new_file.py"}, str(repo))          # a new file, given relative
    # Through the loader every session's tool call goes through, whatever its folder.
    out = tool_guards.decide(tool, {key: str(repo / "src" / "app.py")}, "/somewhere/else",
                             config=repo / "no-guards.json")
    assert out and out.startswith(f"[{copy_guard.NAME}] ")


def test_what_is_not_code_stays_writable(copies_on):
    repo = copies_on
    for path in (repo / "notes" / "plan.md", repo / "data" / "state.json", repo / ".git" / "config"):
        assert copy_guard.decide("Write", {"file_path": str(path)}, str(repo)) is None
    assert copy_guard.decide("Read", {"file_path": str(repo / "src" / "app.py")}, str(repo)) is None
    assert copy_guard.decide("Write", {"file_path": str(repo.parent / "elsewhere.py")}, str(repo)) is None


def test_the_sessions_own_copy_is_where_it_may_write(copies_on):
    repo = copies_on
    path = Path(wc.mine(repo, SID)["path"])
    assert copy_guard.decide("Edit", {"file_path": str(path / "src" / "app.py")}, str(repo)) is None
    assert tool_guards.decide("Edit", {"file_path": str(path / "src" / "app.py"), "new_string": "x = 2\n"},
                              str(repo), config=repo / "no-guards.json") is None


def test_a_project_without_the_preference_is_left_alone(repo, monkeypatch):
    monkeypatch.setattr(shared_config, "get_kanban_config", lambda: {})
    assert copy_guard.decide("Edit", {"file_path": str(repo / "src" / "app.py")}, str(repo)) is None
    assert copy_guard.decide("Bash", {"command": f"rm {repo}/src/app.py"}, str(repo)) is None
    assert wc.on_for(repo) is None and not wc.in_use(repo)


@pytest.mark.parametrize("command", [
    # A path given in full.
    "echo x > {repo}/src/app.py",
    "printf y >> {repo}/src/app.py",
    "sed -i 's/1/2/' {repo}/src/app.py",
    "rm -f {repo}/src/app.py",
    "mv {repo}/src/app.py /tmp/gone.py",
    "cp /tmp/other.py {repo}/src/app.py",
    "cd /tmp && cp other.py {repo}/src/made.py",
    "make build | tee {repo}/src/log.py",
    "git -C {repo} checkout -- src/app.py",
    "git -C {repo} stash",
    "git -c core.pager=cat -C {repo} reset --hard",
    "find {repo}/src -name '*.py' -delete",
    # A path read against the session's folder, which is the shared folder.
    "echo x > src/app.py",
    "sed -i 's/1/2/' src/app.py",
    "rm src/*.py",
    "cp /tmp/other.py src/made.py",
    "python build.py 2> errors.txt",                         # a new file git does not ignore
    "cd src && rm app.py",
    "cd /tmp\nrm {repo}/src/app.py",                         # a second line is a second command
    "(cd /tmp && ls); rm src/app.py",                        # a subshell's cd ends with it
    "git checkout -- src/app.py",
    "git stash",
    "git pull --rebase",
    "git switch -c another-branch",
    "FORCE=1 sudo rm src/app.py",
    # Around a here-document: its body is data, the line that starts it is not.
    "cat <<'EOF' > {repo}/src/app.py\nx = 3\nEOF",
    "python - <<'EOF'\nprint(1)\nEOF\nrm src/app.py",
    # The folder as Git Bash writes it on Windows.
    "echo x > {git_bash}/src/app.py",
    "cd {git_bash} && rm src/app.py",
    "git -C {git_bash} stash",
])
def test_a_shell_command_whose_text_shows_a_write_to_the_shared_folder_is_refused(copies_on, command):
    repo = copies_on
    assert copy_guard.decide("Bash", {"command": command.format(repo=sh(repo), git_bash=git_bash(repo))}, str(repo))


@pytest.mark.parametrize("command", [
    "cat {repo}/src/app.py",
    "cp {repo}/src/app.py /tmp/a-copy.py",                  # reads the shared folder, writes elsewhere
    "python {repo}/src/app.py > /tmp/out.txt",
    "python src/app.py > /dev/null 2>&1",
    "python src/app.py 2>&1 | tail -5",
    "echo note > {repo}/notes/plan.md",                     # not code
    "echo note > notes/plan.md",
    "rm -f notes/old.md data/state.json",
    "git -C {repo} status --short",
    "git diff",
    "git log --oneline -5",
    "git stash list",
    "git stash drop -q",
    "REF=$(git stash create); git archive -o notes/code.zip ${{REF:-HEAD}}",   # makes a commit, moves no file
    "git restore --staged src/app.py",                      # the index only
    "git reset -- src/app.py",
    "git rm --cached src/app.py",
    "git clean -nd",
    "git apply --check /tmp/a.patch",
    "git commit -m \"\" --allow-empty",
    "python - <<'EOF'\nprint('rm {repo}/src/app.py')\nEOF",  # a here-document is data
    "sed -n 1,5p {repo}/src/app.py",
    "sed 's/1/2/' src/app.py",
    "grep -rn 'rm -f' {repo}/src",
    "echo 'rm src/app.py; git stash'",
    "wc -l < src/app.py",
    "find src -name '*.py'",
    "cp /tmp/a.md notes/b.md 2>/dev/null",                  # the 2 is a descriptor, not a file
    "sed -i 's|" + "a long pattern " * 40 + "|b|' notes/plan.md",   # a word too long to be a file name
    "cat > /tmp/tidy.sh <<'EOF'\nrm {repo}/src/app.py\nEOF",  # a script written elsewhere
    # What the text does not say is let through.
    "rm \"$TARGET\"",
    "cp src/app.py \"$COPY\"",
    "echo x > $OUT",
    "cd \"$SOMEWHERE\" && rm src/app.py",
    "rm $(cat list.txt)",
    "echo 'never closed > src/app.py",
])
def test_a_shell_command_that_does_not_is_let_through(copies_on, command):
    repo = copies_on
    assert copy_guard.decide("Bash", {"command": command.format(repo=sh(repo))}, str(repo)) is None


def test_a_command_that_works_in_the_sessions_copy_is_let_through(copies_on):
    repo = copies_on
    path, shared = sh(wc.mine(repo, SID)["path"]), sh(repo)
    for command in (f"cd {git_bash(path)} && rm src/app.py",
                    f"cd {path} && sed -i 's/1/2/' src/app.py && echo done > src/made.py",
                    f"cd {path} && git checkout -- src/app.py && git stash",
                    f"git -C {path} reset --hard",
                    f"rm {path}/src/app.py",
                    f'"{sys.executable}" "{wc.__file__}" land --repo "{shared}" --check "pytest -q"'):
        assert copy_guard.decide("Bash", {"command": command}, str(repo)) is None, command
    # Back in the shared folder after the copy, the same write is refused again.
    assert copy_guard.decide("Bash", {"command": f"cd {path} && ls; cd {shared} && rm src/app.py"}, str(repo))


def test_the_guard_fails_open(copies_on, monkeypatch):
    repo = copies_on
    monkeypatch.setattr(copy_guard, "_root_of", lambda path: 1 / 0)
    assert tool_guards.decide("Edit", {"file_path": str(repo / "src" / "app.py")}, str(repo),
                              config=repo / "no-guards.json") is None


def test_the_publish_scan_reads_a_file_in_a_copy_of_this_repository_as_the_same_file(tmp_path, monkeypatch):
    # A copy of THIS repository, as the record describes one; no worktree is needed to map a path.
    monkeypatch.setenv("VIBENODE_COPIES_DIR", str(tmp_path / "copies"))
    home = wc.home(publish_guard.ROOT)
    (home / SID / "src" / "web").mkdir(parents=True)
    wc._save(home, {"repo": str(publish_guard.ROOT), "copies": {SID: {"name": SID, "path": str(home / SID)}}})
    inside = str(home / SID / "src" / "web" / "page.py")
    assert publish_guard._repo_path({"file_path": inside}, "") == "src/web/page.py"
    assert publish_guard._repo_path({"file_path": str(tmp_path / "unrelated" / "x.py")}, "") is None
    # A copy of another repository is not this repository's business.
    other = wc.home(tmp_path / "other-project")
    (other / "one").mkdir(parents=True)
    wc._save(other, {"repo": str(tmp_path / "other-project"), "copies": {"one": {"name": "one", "path": str(other / "one")}}})
    assert publish_guard._repo_path({"file_path": str(other / "one" / "x.py")}, "") is None


# ── the stop rule ────────────────────────────────────────────────────────

def test_a_session_with_no_copy_is_not_judged(repo):
    assert handoff_evidence.private_copy_problems(DONE, facts(repo)) == []
    assert handoff_evidence.private_copy_problems(DONE, handoff_evidence.TurnFacts()) == []


def test_done_is_refused_while_the_change_is_only_in_the_private_copy(repo):
    path = Path(wc.mine(repo, SID)["path"])
    assert handoff_evidence.private_copy_problems(DONE, facts(repo)) == []      # a copy with nothing changed
    (path / "src" / "app.py").write_text("x = 2\n")
    [why] = handoff_evidence.private_copy_problems(DONE, facts(repo))
    assert "src/app.py" in why and "have not landed" in why and " land --repo " in why
    # Only a Done is held to it: a summary that says what is left may end the turn.
    for kind in ("needs_you", "working", "blocked", "explain"):
        assert handoff_evidence.private_copy_problems({**DONE, "type": kind}, facts(repo)) == []
    # Another session's copy is not this one's business.
    assert handoff_evidence.private_copy_problems(DONE, facts(repo, "44444444-dddd-4ddd-8ddd-444444444444")) == []


def test_done_needs_a_check_that_passed_on_the_integrated_code(repo):
    path = Path(wc.mine(repo, SID)["path"])
    (path / "src" / "app.py").write_text("x = 2\n")
    assert wc.land(repo, SID)["applied"]                                        # landed, nothing checked
    [why] = handoff_evidence.private_copy_problems(DONE, facts(repo))
    assert "private copy only" in why and "--check" in why
    assert wc.land(repo, SID, checks=[f"{PY} ok.py"])["verified"]               # checked on what is there
    assert handoff_evidence.private_copy_problems(DONE, facts(repo)) == []
    # The whole rule set carries it, and a session with no copy passes it untouched.
    assert not [p for p in handoff_evidence.problems(DONE, facts(repo)) if "private" in p]
    (path / "src" / "app.py").write_text("x = 3\n")
    assert [p for p in handoff_evidence.problems(DONE, facts(repo)) if "have not landed" in p]


def test_done_is_refused_when_the_shared_folder_is_not_what_the_checks_ran_on(repo, monkeypatch):
    path = Path(wc.mine(repo, SID)["path"])
    (path / "src" / "app.py").write_text("x = 2\n")
    real = wc._apply

    def apply_then_somebody_edits(repo_, h, name, att):
        # Somebody edits the shared folder by hand between the write and the comparison.
        done = real(repo_, h, name, att)
        (repo_ / "ok.py").write_text("raise SystemExit(0)  # edited by hand\n")
        return done

    monkeypatch.setattr(wc, "_apply", apply_then_somebody_edits)
    out = wc.land(repo, SID, checks=[f"{PY} ok.py"])
    assert out["applied"] and not out["verified"] and "not what the checks ran on" in out["error"]
    [why] = handoff_evidence.private_copy_problems(DONE, facts(repo))
    assert "not what your checks ran on" in why
    monkeypatch.setattr(wc, "_apply", real)
    assert wc.land(repo, SID, checks=[f"{PY} ok.py"])["verified"]              # checked again on what is there
    assert handoff_evidence.private_copy_problems(DONE, facts(repo)) == []


def test_two_changes_that_pass_apart_and_fail_together_the_second_cannot_land_or_say_done(repo):
    other = "44444444-dddd-4ddd-8ddd-444444444444"
    (repo / "a.txt").write_text("first\n")
    (repo / "b.txt").write_text("first\n")
    (repo / "check.py").write_text(
        "import pathlib\n"
        "changed = [n for n in ('a.txt', 'b.txt') if pathlib.Path(n).read_text() != 'first\\n']\n"
        "raise SystemExit(1 if len(changed) == 2 else 0)\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "two files and their check")
    one, two = Path(wc.mine(repo, SID)["path"]), Path(wc.mine(repo, other)["path"])
    (one / "a.txt").write_text("second\n")
    (two / "b.txt").write_text("second\n")
    check = f"{PY} check.py"
    for path in (one, two):                                # each passes where it was written
        assert subprocess.run(check, shell=True, cwd=path).returncode == 0
    assert wc.land(repo, SID, checks=[check])["verified"]
    assert handoff_evidence.private_copy_problems(DONE, facts(repo)) == []
    out = wc.land(repo, other, checks=[check])
    assert not out["ok"] and not out["applied"] and (repo / "b.txt").read_text() == "first\n"
    [why] = handoff_evidence.private_copy_problems(DONE, facts(repo, other))
    assert "b.txt" in why and "have not landed" in why


def test_a_record_that_cannot_be_read_never_traps_a_turn(repo):
    wc.mine(repo, SID)
    (wc.home(repo) / wc.RECORD).write_text("{ not json")
    assert handoff_evidence.private_copy_problems(DONE, facts(repo)) == []
