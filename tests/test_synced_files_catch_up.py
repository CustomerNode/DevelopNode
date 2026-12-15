"""catch_up_synced_files: a copy kept in step by file sync, with its own .git,
gets another machine's commits as plain file edits. Real git repos here: a
bare remote, the machine that commits, and the synced copy whose files are
copied over by hand the way a sync tool would."""

import shutil
import subprocess

import pytest

from web.git_ops import catch_up_synced_files


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout


@pytest.fixture
def machines(tmp_path):
    remote, writer, synced = tmp_path / "remote.git", tmp_path / "writer", tmp_path / "synced"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(remote)], check=True, capture_output=True)
    subprocess.run(["git", "clone", str(remote), str(writer)], check=True, capture_output=True)
    for repo in (writer,):
        _git(repo, "config", "user.email", "dev@example.com")
        _git(repo, "config", "user.name", "Dev")
        _git(repo, "config", "core.autocrlf", "false")
    (writer / "a.txt").write_text("one\n")
    (writer / "gone.txt").write_text("bye\n")
    _git(writer, "add", "-A")
    _git(writer, "commit", "-m", "start")
    _git(writer, "push", "-u", "origin", "main")
    subprocess.run(["git", "clone", str(remote), str(synced)], check=True, capture_output=True)
    _git(synced, "config", "core.autocrlf", "false")
    return writer, synced


def _commit_and_sync(writer, synced):
    """The writer commits and pushes; the files reach the synced copy; it fetches."""
    (writer / "a.txt").write_text("two\n")
    (writer / "new.txt").write_text("added\n")
    (writer / "gone.txt").unlink()
    _git(writer, "add", "-A")
    _git(writer, "commit", "-m", "change")
    _git(writer, "push")
    shutil.copy(writer / "a.txt", synced / "a.txt")
    shutil.copy(writer / "new.txt", synced / "new.txt")
    (synced / "gone.txt").unlink()
    _git(synced, "fetch", "--quiet")


def test_synced_commit_moves_head_without_touching_files(machines):
    writer, synced = machines
    _commit_and_sync(writer, synced)
    assert _git(synced, "status", "--porcelain").strip()  # looks like local edits
    assert catch_up_synced_files(synced) is True
    assert _git(synced, "rev-parse", "HEAD") == _git(writer, "rev-parse", "HEAD")
    assert _git(synced, "status", "--porcelain").strip() == ""
    assert (synced / "a.txt").read_text() == "two\n"


def test_unrelated_local_edit_survives_the_catch_up(machines):
    writer, synced = machines
    _commit_and_sync(writer, synced)
    (synced / "notes.txt").write_text("mine\n")
    assert catch_up_synced_files(synced) is True
    assert _git(synced, "status", "--porcelain").strip() == "?? notes.txt"


def test_file_not_yet_synced_leaves_everything_alone(machines):
    writer, synced = machines
    _commit_and_sync(writer, synced)
    (synced / "a.txt").write_text("one\n")  # this one has not arrived yet
    before = _git(synced, "rev-parse", "HEAD")
    assert catch_up_synced_files(synced) is False
    assert _git(synced, "rev-parse", "HEAD") == before


def test_deleted_file_still_present_leaves_everything_alone(machines):
    writer, synced = machines
    _commit_and_sync(writer, synced)
    (synced / "gone.txt").write_text("bye\n")
    assert catch_up_synced_files(synced) is False


def test_local_commit_is_never_reset(machines):
    writer, synced = machines
    _commit_and_sync(writer, synced)
    _git(synced, "-c", "user.email=dev@example.com", "-c", "user.name=Dev",
         "commit", "--allow-empty", "-m", "local")
    before = _git(synced, "rev-parse", "HEAD")
    assert catch_up_synced_files(synced) is False
    assert _git(synced, "rev-parse", "HEAD") == before


def test_staged_work_is_never_reset(machines):
    writer, synced = machines
    _commit_and_sync(writer, synced)
    (synced / "notes.txt").write_text("mine\n")
    _git(synced, "add", "notes.txt")
    assert catch_up_synced_files(synced) is False


def test_up_to_date_copy_does_nothing(machines):
    _, synced = machines
    assert catch_up_synced_files(synced) is False
