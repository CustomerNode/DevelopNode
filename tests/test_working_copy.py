"""Private working copies (src/shared/working_copy.py), against real git
repositories built under tmp_path.  No git call is mocked.

The rules proven here: a copy lives outside the repository and leaves the
shared tree's status alone; a land writes every file or none and never picks a
side in a clash; a land of the same state happens once; refresh carries the
copy's work onto newer shared commits or leaves the copy exactly as it was;
remove never deletes work that has not landed, nor a folder it did not make.
"""

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from shared import working_copy as wc  # noqa: E402

A_LINES = "".join(f"line {i}\n" for i in range(1, 21))
BIN = bytes(range(256)) * 4


def git(cwd, *args, check=True):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_AUTHOR_NAME="Test Person", GIT_AUTHOR_EMAIL="test@example.invalid",
               GIT_COMMITTER_NAME="Test Person", GIT_COMMITTER_EMAIL="test@example.invalid")
    p = subprocess.run(["git", *args], cwd=str(cwd), env=env, capture_output=True,
                       text=True, timeout=60)
    if check and p.returncode != 0:
        raise AssertionError(f"git {args} failed: {p.stderr}")
    return p.stdout


def snapshot(root: Path):
    """Every file under root (outside .git): kind, bytes or link target, mode."""
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != ".git"]
        for n in filenames + [d for d in dirnames if (Path(dirpath) / d).is_symlink()]:
            p = Path(dirpath) / n
            rel = str(p.relative_to(root))
            if rel == ".git":
                continue
            if p.is_symlink():
                out[rel] = ("link", os.readlink(p))
            else:
                out[rel] = ("file", p.read_bytes(), os.stat(p).st_mode & 0o777)
    return out


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBENODE_COPIES_DIR", str(tmp_path / "copies"))
    r = tmp_path / "shared"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    (r / "a.txt").write_text(A_LINES)
    (r / "b.txt").write_text("bee\n")
    (r / "run.sh").write_text("#!/bin/sh\necho hi\n")
    (r / "blob.bin").write_bytes(BIN)
    (r / "pkg").mkdir()
    (r / "pkg" / "mod.py").write_text("x = 1\n")
    (r / ".gitignore").write_text("docs/plans/\nkanban_config.json\ndata/\nlogs/\n")
    git(r, "add", "-A")
    git(r, "commit", "-q", "-m", "start")
    (r / "docs" / "plans").mkdir(parents=True)
    (r / "docs" / "plans" / "notes.md").write_text("private\n")
    (r / "kanban_config.json").write_text("{}\n")
    (r / "data").mkdir()
    (r / "data" / "state.json").write_text("{}\n")
    return r.resolve()


def make(repo, name="one"):
    res = wc.create(repo, name)
    assert res["ok"], res
    return Path(res["path"])


# ── create ─────────────────────────────────────────────────────────────────

def test_create_is_idempotent_outside_the_repo_and_leaves_shared_status_alone(repo, tmp_path):
    before = git(repo, "status", "--porcelain", "--ignored")
    res = wc.create(repo, "one")
    assert res["ok"] and not res["existed"]
    path = Path(res["path"])
    assert path.is_dir() and not str(path).startswith(str(repo) + os.sep)
    assert path.parent == wc.home(repo)
    assert str(wc.home(repo)).startswith(str(tmp_path / "copies"))
    assert res["branch"] == "copy/one"
    assert res["base"] == git(repo, "rev-parse", "HEAD").strip()
    again = wc.create(repo, "one")
    assert again["ok"] and again["existed"] and again["path"] == res["path"]
    assert git(repo, "status", "--porcelain", "--ignored") == before
    rec = json.loads((wc.home(repo) / "copies.json").read_text())
    assert rec["copies"]["one"]["base"] == res["base"]
    assert rec["repo"] == str(repo)


def _can_symlink(folder: Path) -> bool:
    """False for a Windows account without the symbolic link privilege."""
    probe = folder / "link-probe"
    try:
        os.symlink(folder, probe, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            raise
        return False
    probe.unlink()
    return True


def test_private_folders_are_linked_and_runtime_state_is_not(repo, tmp_path):
    res = wc.create(repo, "one")
    assert res["ok"], res
    path = Path(res["path"])
    private = ["docs/plans", "kanban_config.json"]
    if _can_symlink(tmp_path):
        assert (path / "docs" / "plans").is_symlink()
        assert (path / "docs" / "plans" / "notes.md").read_text() == "private\n"
        assert (path / "kanban_config.json").is_symlink()
        assert res["linked"] == private and res["skipped"] == []
    else:
        # The copy is made without them and says so; never a silent second
        # copy of the private files.
        assert res["linked"] == [] and res["skipped"] == private
        assert not any(os.path.lexists(path / rel) for rel in private)
    assert not os.path.lexists(path / "data")
    assert not os.path.lexists(path / "logs")


def test_the_linked_private_folders_never_appear_in_a_patch_or_status(repo):
    path = make(repo)
    (path / "b.txt").write_text("changed\n")
    p = wc.patch(repo, "one")
    assert "b.txt" in p
    assert "docs/plans" not in p and "kanban_config" not in p
    st = wc.status(repo, "one")
    assert st["ok"] and st["changed"] == ["b.txt"] and st["untracked"] == []


@pytest.mark.parametrize("bad", ["../up", "a/b", "..", "Upper", "-lead", "", "x" * 42, "a.b"])
def test_a_bad_name_is_refused(repo, bad):
    res = wc.create(repo, bad)
    assert res["ok"] is False and "name" in res["error"]
    assert not (wc.home(repo).parent / "up").exists()


def test_two_creates_at_once_both_survive_in_the_record(repo):
    results = {}

    def go(n):
        results[n] = wc.create(repo, n)

    ts = [threading.Thread(target=go, args=(n,)) for n in ("left", "right")]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout=60)
    assert results["left"]["ok"] and results["right"]["ok"], results
    rec = json.loads((wc.home(repo) / "copies.json").read_text())
    assert set(rec["copies"]) == {"left", "right"}


def test_an_existing_unrecorded_folder_is_left_alone(repo):
    h = wc.home(repo)
    (h / "squat").mkdir(parents=True)
    (h / "squat" / "keep.txt").write_text("mine")
    res = wc.create(repo, "squat")
    assert res["ok"] is False
    assert (h / "squat" / "keep.txt").read_text() == "mine"


# ── land ───────────────────────────────────────────────────────────────────

def test_land_an_edit_a_new_file_a_deletion_a_rename_a_binary_and_a_mode(repo):
    path = make(repo)
    (path / "a.txt").write_text(A_LINES.replace("line 3\n", "line three\n"))
    (path / "new" / "deep").mkdir(parents=True)
    (path / "new" / "deep" / "file.txt").write_text("fresh\n")
    (path / "b.txt").unlink()
    git(path, "mv", "pkg/mod.py", "pkg/renamed.py")
    (path / "blob.bin").write_bytes(BIN[::-1])
    os.chmod(path / "run.sh", 0o755)
    res = wc.land(repo, "one")
    assert res["ok"] and res["applied"], res
    assert (repo / "a.txt").read_text() == (path / "a.txt").read_text()
    assert (repo / "new" / "deep" / "file.txt").read_text() == "fresh\n"
    assert not (repo / "b.txt").exists() or (repo / "b.txt").read_text() != "from cli\n"
    assert not (repo / "pkg" / "mod.py").exists()
    assert (repo / "pkg" / "renamed.py").read_text() == "x = 1\n"
    assert (repo / "blob.bin").read_bytes() == BIN[::-1]
    assert os.access(repo / "run.sh", os.X_OK)
    # The shared index is untouched: landing is not staging.
    assert git(repo, "diff", "--cached", "--name-only") == ""
    left = wc.patch(repo, "one")
    assert left == "", left


def test_land_beside_another_uncommitted_change_in_a_different_file(repo):
    path = make(repo)
    (repo / "b.txt").write_text("someone else\n")
    (path / "a.txt").write_text(A_LINES + "line 21\n")
    res = wc.land(repo, "one")
    assert res["ok"] and res["applied"]
    assert (repo / "b.txt").read_text() == "someone else\n"
    assert (repo / "a.txt").read_text().endswith("line 21\n")


def test_land_into_the_same_file_on_other_lines_keeps_both(repo):
    path = make(repo)
    (repo / "a.txt").write_text(A_LINES.replace("line 2\n", "shared two\n"))
    (path / "a.txt").write_text(A_LINES.replace("line 18\n", "copy eighteen\n"))
    res = wc.land(repo, "one")
    assert res["ok"] and res["applied"], res
    text = (repo / "a.txt").read_text()
    assert "shared two\n" in text and "copy eighteen\n" in text


def test_a_clash_on_the_same_lines_applies_nothing(repo):
    path = make(repo)
    (repo / "a.txt").write_text(A_LINES.replace("line 5\n", "shared five\n"))
    (path / "a.txt").write_text(A_LINES.replace("line 5\n", "copy five\n"))
    (path / "c.txt").write_text("would be new\n")
    (path / "b.txt").write_text("would change\n")
    shared_before, copy_before = snapshot(repo), snapshot(path)
    res = wc.land(repo, "one")
    assert res["ok"] is False and res["clashes"] == ["a.txt"] and not res["applied"]
    assert "same lines" in res["reasons"]["a.txt"]
    assert snapshot(repo) == shared_before
    assert snapshot(path) == copy_before


def test_a_new_file_that_exists_in_the_shared_tree(repo):
    path = make(repo)
    (repo / "same.txt").write_text("identical\n")
    (repo / "other.txt").write_text("theirs\n")
    (path / "same.txt").write_text("identical\n")
    (path / "other.txt").write_text("mine\n")
    res = wc.land(repo, "one")
    assert res["clashes"] == ["other.txt"] and "other content" in res["reasons"]["other.txt"]
    (path / "other.txt").unlink()
    res = wc.land(repo, "one")
    assert res["ok"] and res["already"] == ["same.txt"]
    assert (repo / "other.txt").read_text() == "theirs\n"


def test_deleting_a_file_the_shared_tree_changed_is_a_clash(repo):
    path = make(repo)
    (repo / "b.txt").write_text("edited in shared\n")
    (path / "b.txt").unlink()
    res = wc.land(repo, "one")
    assert res["clashes"] == ["b.txt"]
    assert (repo / "b.txt").read_text() == "edited in shared\n"


def test_a_binary_changed_on_both_sides_is_a_clash(repo):
    path = make(repo)
    (repo / "blob.bin").write_bytes(BIN + b"\0shared")
    (path / "blob.bin").write_bytes(BIN + b"\0copy")
    res = wc.land(repo, "one")
    assert res["clashes"] == ["blob.bin"] and "binary" in res["reasons"]["blob.bin"]


def test_land_twice_applies_once_and_a_second_round_lands_only_the_new_part(repo):
    path = make(repo)
    (path / "a.txt").write_text(A_LINES.replace("line 1\n", "first\n"))
    assert wc.land(repo, "one")["applied"]
    again = wc.land(repo, "one")
    assert again["ok"] and not again["applied"] and again["files"] == []
    # The owner puts line 1 back in the shared tree; a second round in the
    # copy must not re-apply the first round.
    (repo / "a.txt").write_text(A_LINES)
    (path / "a.txt").write_text(A_LINES.replace("line 1\n", "first\n")
                                .replace("line 15\n", "fifteen\n"))
    res = wc.land(repo, "one")
    assert res["ok"] and res["applied"] and res["files"] == ["a.txt"]
    assert (repo / "a.txt").read_text() == A_LINES.replace("line 15\n", "fifteen\n")
    rec = json.loads((wc.home(repo) / "copies.json").read_text())["copies"]["one"]
    assert len(rec["landed"]["patch_sha256"]) == 64


def test_land_includes_the_copys_own_commits_and_keeps_its_staging(repo):
    path = make(repo)
    (path / "b.txt").write_text("committed in the copy\n")
    git(path, "commit", "-qam", "copy work")
    (path / "pkg" / "mod.py").write_text("x = 2\n")
    git(path, "add", "pkg/mod.py")
    staged_before = git(path, "diff", "--cached", "--name-only")
    res = wc.land(repo, "one")
    assert res["ok"] and sorted(res["files"]) == ["b.txt", "pkg/mod.py"]
    assert git(path, "diff", "--cached", "--name-only") == staged_before


# ── refresh ────────────────────────────────────────────────────────────────

def test_refresh_brings_in_a_new_shared_commit(repo):
    path = make(repo)
    (path / "a.txt").write_text(A_LINES.replace("line 10\n", "copy ten\n"))
    (path / "extra.txt").write_text("untracked in copy\n")
    (path / "pkg" / "mod.py").write_text("x = 3\n")
    git(path, "add", "pkg/mod.py")
    (repo / "b.txt").write_text("shared commit\n")
    git(repo, "commit", "-qam", "shared moves on")
    assert wc.status(repo, "one")["behind"] == 1
    res = wc.refresh(repo, "one")
    assert res["ok"] and res["moved"] and res["staging_kept"], res
    assert (path / "b.txt").read_text() == "shared commit\n"
    assert "copy ten\n" in (path / "a.txt").read_text()
    assert (path / "extra.txt").read_text() == "untracked in copy\n"
    assert git(path, "diff", "--cached", "--name-only").split() == ["pkg/mod.py"]
    assert "extra.txt" in git(path, "status", "--porcelain")
    st = wc.status(repo, "one")
    assert st["behind"] == 0 and sorted(st["changed"]) == ["a.txt", "pkg/mod.py"]
    assert st["untracked"] == ["extra.txt"]
    assert "b.txt" not in wc.patch(repo, "one")


def test_a_clashing_refresh_leaves_the_copy_exactly_as_it_was(repo):
    path = make(repo)
    (path / "a.txt").write_text(A_LINES.replace("line 4\n", "copy four\n"))
    (path / "loose.txt").write_text("untracked\n")
    git(path, "add", "a.txt")
    (path / "a.txt").write_text(A_LINES.replace("line 4\n", "copy four, again\n"))
    (repo / "a.txt").write_text(A_LINES.replace("line 4\n", "shared four\n"))
    git(repo, "commit", "-qam", "shared edits line 4")
    files = snapshot(path)
    head = git(path, "rev-parse", "HEAD")
    index = git(path, "ls-files", "-s")
    res = wc.refresh(repo, "one")
    assert res["ok"] is False and res["clashes"] == ["a.txt"]
    assert snapshot(path) == files
    assert git(path, "rev-parse", "HEAD") == head
    assert git(path, "ls-files", "-s") == index


def test_refresh_after_a_land_that_was_published(repo):
    path = make(repo)
    (path / "a.txt").write_text(A_LINES.replace("line 7\n", "seven\n"))
    assert wc.land(repo, "one")["applied"]
    git(repo, "commit", "-qam", "publish the landed change")
    res = wc.refresh(repo, "one")
    assert res["ok"] and res["moved"]
    assert wc.patch(repo, "one") == ""
    assert wc.status(repo, "one")["behind"] == 0


def test_refresh_after_landed_work_was_committed_in_an_earlier_form(repo):
    # Landed, committed, then landed again on the same lines: the copy holds
    # the file exactly as the shared folder does, so there is nothing to clash.
    path = make(repo)
    (path / "a.txt").write_text(A_LINES.replace("line 7\n", "seven\n"))
    assert wc.land(repo, "one")["applied"]
    git(repo, "commit", "-qam", "publish the first form")
    (path / "a.txt").write_text(A_LINES.replace("line 7\n", "seven, again\n"))
    assert wc.land(repo, "one")["applied"]
    (path / "b.txt").write_text("not landed yet\n")
    res = wc.refresh(repo, "one")
    assert res["ok"] and res["moved"], res
    assert "seven, again\n" in (path / "a.txt").read_text()
    st = wc.status(repo, "one")
    assert st["behind"] == 0 and st["changed"] == ["b.txt"]
    assert git(path, "rev-parse", "HEAD") == git(repo, "rev-parse", "HEAD")


def test_refresh_when_work_the_copy_was_made_with_is_committed_in_a_later_form(repo):
    # The copy never touched a.txt: it only started with what the shared
    # folder held then.  A later form of that work is no clash for the copy.
    (repo / "a.txt").write_text(A_LINES.replace("line 7\n", "landed, first form\n"))
    path = make(repo)
    assert "landed, first form\n" in (path / "a.txt").read_text()
    (path / "b.txt").write_text("the copy's own edit\n")
    (repo / "a.txt").write_text(A_LINES.replace("line 7\n", "landed, later form\n"))
    git(repo, "commit", "-qam", "publish the later form")
    res = wc.refresh(repo, "one")
    assert res["ok"] and res["moved"], res
    assert "landed, later form\n" in (path / "a.txt").read_text()
    assert (path / "b.txt").read_text() == "the copy's own edit\n"
    st = wc.status(repo, "one")
    assert st["behind"] == 0 and st["changed"] == ["b.txt"]
    assert wc.land(repo, "one")["files"] == ["b.txt"]


def test_a_clash_with_landed_work_stops_the_whole_refresh(repo):
    # New commits that fit and landed work that does not: nothing moves, so a
    # copy is never left half way between two states of the shared folder.
    path = make(repo)
    (path / "a.txt").write_text(A_LINES.replace("line 4\n", "copy four\n"))
    (repo / "b.txt").write_text("shared commit\n")
    git(repo, "commit", "-qam", "shared moves on")
    (repo / "a.txt").write_text(A_LINES.replace("line 4\n", "landed four\n"))
    files, head = snapshot(path), git(path, "rev-parse", "HEAD")
    res = wc.refresh(repo, "one")
    assert res["ok"] is False and res["clashes"] == ["a.txt"]
    assert snapshot(path) == files and git(path, "rev-parse", "HEAD") == head
    assert wc.status(repo, "one")["behind"] == 1


# ── remove ─────────────────────────────────────────────────────────────────

def test_remove_refuses_unlanded_work_then_removes_folder_branch_and_record(repo):
    path = make(repo)
    (path / "b.txt").write_text("not landed\n")
    res = wc.remove(repo, "one")
    assert res["ok"] is False and res["unlanded"] == ["b.txt"]
    assert path.is_dir()
    assert wc.land(repo, "one")["applied"]
    assert wc.remove(repo, "one")["ok"]
    assert not path.exists()
    assert "copy/one" not in git(repo, "branch", "--list")
    assert "one" not in json.loads((wc.home(repo) / "copies.json").read_text())["copies"]
    # The private notes it linked to are still there.
    assert (repo / "docs" / "plans" / "notes.md").read_text() == "private\n"
    assert (repo / "kanban_config.json").exists()


def test_remove_after_the_folder_vanished_leaves_other_stale_worktrees_alone(repo, tmp_path):
    import shutil
    other = tmp_path / "someone-elses"
    git(repo, "worktree", "add", "-q", "-b", "theirs", str(other))
    shutil.rmtree(other)
    path = make(repo)
    shutil.rmtree(path)
    res = wc.remove(repo, "one")
    assert res["ok"], res
    listing = git(repo, "worktree", "list", "--porcelain")
    # git prints forward slashes on every system.
    assert other.as_posix() in listing and path.as_posix() not in listing
    assert "copy/one" not in git(repo, "branch", "--list")
    assert "theirs" in git(repo, "branch", "--list")


def test_remove_with_force_drops_unlanded_work(repo):
    path = make(repo)
    (path / "b.txt").write_text("thrown away\n")
    assert wc.remove(repo, "one", force=True)["ok"]
    assert not path.exists()
    assert (repo / "b.txt").read_text() == "bee\n"


def test_remove_refuses_a_foreign_path_and_an_unknown_name(repo, tmp_path):
    make(repo)
    outside = tmp_path / "precious"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    rec_file = wc.home(repo) / "copies.json"
    data = json.loads(rec_file.read_text())
    data["copies"]["evil"] = {"name": "evil", "path": str(outside), "branch": "copy/evil",
                              "base": "x", "base_tree": "x"}
    rec_file.write_text(json.dumps(data))
    res = wc.remove(repo, "evil", force=True)
    assert res["ok"] is False and "not inside" in res["error"]
    assert (outside / "keep.txt").read_text() == "keep"
    assert wc.remove(repo, "ghost", force=True)["ok"] is False


# ── find, CLI ──────────────────────────────────────────────────────────────

def test_find_from_a_nested_folder(repo, tmp_path):
    path = make(repo)
    assert wc.find(path / "pkg") == {"repo": str(repo), "name": "one"}
    assert wc.find(path) == {"repo": str(repo), "name": "one"}
    assert wc.find(repo / "pkg") is None
    assert wc.find(tmp_path) is None


def test_the_command_line(repo, tmp_path):
    env = dict(os.environ, VIBENODE_COPIES_DIR=str(tmp_path / "copies"))

    def run(*args):
        return subprocess.run([sys.executable, "-m", "shared.working_copy", *args,
                               "--repo", str(repo)], cwd=str(ROOT / "src"), env=env,
                              capture_output=True, text=True, timeout=120)

    r = run("create", "cli")
    assert r.returncode == 0 and "created" in r.stdout, r.stderr
    path = Path(json.loads((wc.home(repo) / "copies.json").read_text())
                ["copies"]["cli"]["path"])
    (path / "b.txt").write_text("from cli\n")
    r = run("status", "cli")
    assert r.returncode == 0 and "changed   b.txt" in r.stdout
    r = run("remove", "cli")
    assert r.returncode == 1 and "unlanded  b.txt" in r.stdout
    r = run("land", "cli")                       # no check: nothing lands
    assert r.returncode == 1 and "give at least one --check" in r.stdout and "landed    b.txt" not in r.stdout
    assert not (repo / "b.txt").exists() or (repo / "b.txt").read_text() != "from cli\n"
    r = run("land", "cli", "--check", f'{sys.executable} -c "pass"')
    assert r.returncode == 0 and "landed    b.txt" in r.stdout
    r = run("list")
    assert r.returncode == 0 and "cli" in r.stdout
    r = run("create", "Bad/Name")
    assert r.returncode == 1 and "error:" in r.stdout
    assert run("remove", "cli").returncode == 0
