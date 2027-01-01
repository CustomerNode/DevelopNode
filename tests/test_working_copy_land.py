"""A land from a private working copy (src/shared/working_copy.py): one writer
at a time, what was tested is what lands, and a land stopped partway is put
back.  Real git repositories under tmp_path; no git call is mocked.

The rules proven here: a new copy starts from the shared folder as it stands;
checks run on the integrated code and the evidence names that code by the
fingerprint Publish uses; two changes that pass apart and fail together
cannot both land; a write to the shared folder while the checks ran forces
them to run again; a land stopped partway leaves the shared folder as it was
at the next start; whoever else writes waits for a land in progress.
"""

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from shared import code_fingerprint  # noqa: E402
from shared import working_copy as wc  # noqa: E402

PY = f'"{sys.executable}"'
# Fails only when BOTH files carry their second version: each change passes
# by itself, the two together do not.
CHECK = ("import sys, pathlib\n"
         "a = 'second' in pathlib.Path('a.txt').read_text()\n"
         "b = 'second' in pathlib.Path('b.txt').read_text()\n"
         "sys.exit(1 if a and b else 0)\n")
SID_A = "11111111-aaaa-4aaa-8aaa-111111111111"
SID_B = "22222222-bbbb-4bbb-8bbb-222222222222"


def git(cwd, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_AUTHOR_NAME="Test Person", GIT_AUTHOR_EMAIL="test@example.invalid",
               GIT_COMMITTER_NAME="Test Person", GIT_COMMITTER_EMAIL="test@example.invalid")
    p = subprocess.run(["git", *args], cwd=str(cwd), env=env, capture_output=True,
                       text=True, timeout=60)
    assert p.returncode == 0, f"git {args} failed: {p.stderr}"
    return p.stdout


def files(root: Path) -> dict:
    """Every file under root outside .git, by content."""
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != ".git"]
        for n in filenames:
            p = Path(dirpath) / n
            if p.name != ".git":
                out[str(p.relative_to(root))] = p.read_bytes()
    return out


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBENODE_COPIES_DIR", str(tmp_path / "copies"))
    monkeypatch.delenv(wc.SESSION_ENV, raising=False)
    r = tmp_path / "shared"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    (r / "a.txt").write_text("first a\n")
    (r / "b.txt").write_text("first b\n")
    (r / "c.txt").write_text("first c\n")
    (r / "check.py").write_text(CHECK)
    (r / ".gitignore").write_text("data/\nnotes/\n")
    git(r, "add", "-A")
    git(r, "commit", "-q", "-m", "start")
    return r


def copy_of(repo, name) -> Path:
    made = wc.create(repo, name)
    assert made["ok"], made
    return Path(made["path"])


def journal(repo) -> Path:
    return wc.home(repo) / wc.JOURNAL


# ── a copy starts from the shared folder as it stands ───────────────────

def test_a_new_copy_holds_work_that_landed_and_is_not_committed(repo):
    (repo / "a.txt").write_text("landed by somebody, not committed\n")
    (repo / "fresh.txt").write_text("a new file nobody committed\n")
    (repo / "data").mkdir()
    (repo / "data" / "state.json").write_text("{}")
    path = copy_of(repo, "one")
    assert (path / "a.txt").read_text() == "landed by somebody, not committed\n"
    assert (path / "fresh.txt").exists() and not (path / "data").exists()   # ignored state stays behind
    state = wc.status(repo, "one")
    assert state["changed"] == [] and state["untracked"] == []      # none of it is the copy's own work
    (path / "b.txt").write_text("the copy's own edit\n")
    assert wc.status(repo, "one")["changed"] == ["b.txt"]
    assert wc.land(repo, "one")["files"] == ["b.txt"]                # and only its own work lands
    assert (repo / "a.txt").read_text() == "landed by somebody, not committed\n"


def test_refresh_brings_in_work_that_landed_after_the_copy_was_made(repo):
    mine, other = copy_of(repo, "mine"), copy_of(repo, "other")
    (other / "a.txt").write_text("second a\n")
    assert wc.land(repo, "other")["ok"]
    (mine / "c.txt").write_text("my own work\n")
    assert (mine / "a.txt").read_text() == "first a\n"
    out = wc.refresh(repo, "mine")
    assert out["ok"] and out["moved"]
    assert (mine / "a.txt").read_text() == "second a\n" and (mine / "c.txt").read_text() == "my own work\n"
    assert wc.status(repo, "mine")["changed"] == ["c.txt"]           # the other's work is not mine to land
    assert wc.land(repo, "mine")["files"] == ["c.txt"]
    # Work that landed on the same lines is a clash: the copy is left as it was.
    (other / "c.txt").write_text("theirs\n")
    (mine / "c.txt").write_text("mine again\n")
    assert wc.land(repo, "other")["clashes"] == ["c.txt"]


# ── checks on the integrated code, evidence bound to it ─────────────────

def test_checks_run_on_the_integrated_code_and_the_evidence_names_it(repo):
    path = copy_of(repo, "one")
    (path / "a.txt").write_text("second a\n")
    (repo / "c.txt").write_text("somebody else's landed work\n")      # in the shared folder only
    # The check sees BOTH: the copy's change and what the shared folder holds.
    probe = (f'{PY} -c "import pathlib, sys; '
             "sys.exit(0 if 'second' in pathlib.Path('a.txt').read_text() "
             "and 'somebody' in pathlib.Path('c.txt').read_text() else 1)\"")
    out = wc.land(repo, "one", checks=[probe, f"{PY} check.py"])
    assert out["ok"] and out["applied"] and out["files"] == ["a.txt"], out
    assert [c["exit"] for c in out["checks"]] == [0, 0] and out["attempts"] == 1
    # The shared folder is now the integrated result the checks ran on, and the
    # evidence names it both ways: as git reads it, and as Publish fingerprints it.
    assert out["verified"] and out["fingerprint"] == code_fingerprint.digest_of(repo)
    landed = json.loads((wc.home(repo) / wc.RECORD).read_text())["copies"]["one"]["landed"]
    assert landed["verified"] and landed["fingerprint"] == out["fingerprint"]
    assert landed["integrated"] == wc._worktree_tree(repo, [])
    assert [c["command"] for c in landed["checks"]] == [probe, f"{PY} check.py"]
    assert not (wc.home(repo) / wc.INTEGRATED / "one").exists()      # the folder the checks ran in is gone
    assert not journal(repo).exists()
    assert "worktree" not in git(repo, "status", "--porcelain")


def test_a_failing_check_lands_nothing_and_keeps_the_integrated_code_to_look_at(repo):
    path = copy_of(repo, "one")
    (path / "a.txt").write_text("second a\n")
    before = files(repo)
    out = wc.land(repo, "one", checks=[f'{PY} -c "print(\'the reason\'); raise SystemExit(3)"',
                                       f"{PY} check.py"])
    assert not out["ok"] and not out["applied"] and "integrated code" in out["error"]
    assert [c["exit"] for c in out["checks"]] == [3]                 # stopped at the first failure
    assert "the reason" in out["checks"][0]["output"]
    assert files(repo) == before and not journal(repo).exists()
    assert (Path(out["integrated"]) / "a.txt").read_text() == "second a\n"
    assert wc.status(repo, "one")["changed"] == ["a.txt"]            # still not landed


def test_two_changes_that_pass_apart_and_fail_together_cannot_both_land(repo):
    one, two = copy_of(repo, SID_A), copy_of(repo, SID_B)
    (one / "a.txt").write_text("second a\n")
    (two / "b.txt").write_text("second b\n")
    check = f"{PY} check.py"
    # Each passes in its own private copy.
    for path in (one, two):
        assert subprocess.run(check, shell=True, cwd=path).returncode == 0
    assert wc.land(repo, SID_A, checks=[check])["verified"]
    before = files(repo)
    out = wc.land(repo, SID_B, checks=[check])
    assert not out["ok"] and out["checks"][0]["exit"] == 1 and files(repo) == before
    # The second can neither land nor call its work done: its change is still
    # only in its private copy.
    state = wc.done_state(repo, SID_B)
    assert state["pending"] == ["b.txt"] and not state["landed"]
    assert wc.done_state(repo, SID_A)["pending"] == [] and wc.done_state(repo, SID_A)["landed"]["verified"]


# ── what was tested is what lands ───────────────────────────────────────

def _write_once_into(repo, tmp_path, always=False) -> str:
    """A check that also writes to the shared folder while it runs, as another
    writer would: the first time only, or every time."""
    script = tmp_path / "meddle.py"
    script.write_text(
        "import pathlib, sys\n"
        f"mark = pathlib.Path({str(tmp_path / 'ran-once')!r})\n"
        f"if {always!r} or not mark.exists():\n"
        "    mark.write_text('x')\n"
        f"    with open({str(repo / 'c.txt')!r}, 'a') as f:\n"
        "        f.write('written while the checks ran\\n')\n")
    return f'{PY} "{script}"'


def test_a_write_to_the_shared_folder_while_the_checks_ran_forces_them_to_run_again(repo, tmp_path):
    path = copy_of(repo, "one")
    (path / "a.txt").write_text("second a\n")
    out = wc.land(repo, "one", checks=[_write_once_into(repo, tmp_path)])
    assert out["ok"] and out["attempts"] == 2, out                   # built and checked a second time
    assert out["verified"] and out["fingerprint"] == code_fingerprint.digest_of(repo)
    assert (repo / "a.txt").read_text() == "second a\n"
    assert (repo / "c.txt").read_text() == "first c\nwritten while the checks ran\n"   # the other write is kept


def test_a_shared_folder_with_other_line_endings_is_still_what_the_checks_ran_on(repo):
    # A checkout made on another system: the same code, CRLF on disk.  Git
    # does not count that as a change, so neither does a land; a byte for byte
    # comparison with the freshly built folder would never match here.
    git(repo, "config", "core.autocrlf", "input")
    for name in ("a.txt", "c.txt", "check.py"):
        # From LF first: where git already checks out CRLF, a blind replace would write \r\r\n.
        (repo / name).write_bytes((repo / name).read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    git(repo, "add", "-A")                                            # git re-reads them: nothing to stage
    assert git(repo, "status", "--porcelain") == ""
    path = copy_of(repo, "one")
    assert b"\r" not in (path / "c.txt").read_bytes()                 # the copy is a fresh checkout
    (path / "b.txt").write_text("second b\n")
    out = wc.land(repo, "one", checks=[f"{PY} check.py"])
    assert out["ok"] and out["files"] == ["b.txt"] and out["verified"] and out["attempts"] == 1, out
    assert (repo / "c.txt").read_bytes() == b"first c\r\n"            # a file the land did not touch keeps its bytes
    # A change to one of those files lands as well, and still verifies.
    (path / "c.txt").write_text("second c\n")
    out = wc.land(repo, "one", checks=[f"{PY} check.py"])
    assert out["ok"] and out["files"] == ["c.txt"] and out["verified"], out
    assert (repo / "c.txt").read_text() == "second c\n"
    # A real edit made by hand right after the write is still seen.
    real = wc._apply

    def apply_then_somebody_edits(repo_, h, name, att):
        done = real(repo_, h, name, att)
        (repo_ / "a.txt").write_bytes(b"edited by hand\r\n")
        return done

    (path / "b.txt").write_text("third b\n")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(wc, "_apply", apply_then_somebody_edits)
        out = wc.land(repo, "one", checks=[f"{PY} check.py"])
    assert out["applied"] and not out["verified"] and "not what the checks ran on" in out["error"]


def test_a_file_marked_executable_on_disk_only_is_still_what_the_checks_ran_on(repo):
    # A checkout that came from a system with no executable bit: git is told
    # not to read the bit (core.fileMode off) and records the file as plain,
    # while the file system marks it executable.  A land reads the mode the
    # way git does; read from the file system, the tree the checks ran on
    # carries a mode the shared tree never shows, and no land of that file
    # is ever proven.
    if os.name == "nt":
        pytest.skip("this system has no executable bit to disagree with git")
    git(repo, "config", "core.fileMode", "false")
    os.chmod(repo / "b.txt", 0o755)
    assert git(repo, "status", "--porcelain") == ""
    path = copy_of(repo, "one")
    (path / "b.txt").write_text("second b\n")
    out = wc.land(repo, "one", checks=[f"{PY} check.py"])
    assert out["ok"] and out["files"] == ["b.txt"] and out["verified"] and out["attempts"] == 1, out
    assert (repo / "b.txt").read_text() == "second b\n"
    # Where git does read the bit, the file system's answer still counts.
    git(repo, "config", "core.fileMode", "true")
    assert wc._file_mode(repo, repo / "check.py", "check.py") == "100644"
    os.chmod(repo / "check.py", 0o755)
    assert wc._file_mode(repo, repo / "check.py", "check.py") == "100755"


def test_a_shared_folder_that_never_holds_still_lands_nothing(repo, tmp_path):
    path = copy_of(repo, "one")
    (path / "a.txt").write_text("second a\n")
    out = wc.land(repo, "one", checks=[_write_once_into(repo, tmp_path, always=True)])
    assert not out["ok"] and out["rerun"] and out["attempts"] == wc.MAX_ATTEMPTS
    assert (repo / "a.txt").read_text() == "first a\n" and not journal(repo).exists()
    assert wc.status(repo, "one")["changed"] == ["a.txt"]


def test_checks_with_nothing_left_to_land_prove_the_shared_folder_as_it_stands(repo):
    path = copy_of(repo, "one")
    (path / "a.txt").write_text("second a\n")
    assert wc.land(repo, "one")["applied"]                           # landed with no check at all
    state = wc.done_state(repo, "one")
    assert state["pending"] == [] and state["landed"]["checks"] == [] and not state["landed"]["verified"]
    out = wc.land(repo, "one", checks=[f"{PY} check.py"])
    assert out["ok"] and not out["applied"] and out["files"] == [] and out["verified"]
    assert wc.done_state(repo, "one")["landed"]["verified"]
    assert wc.land(repo, "one") == {"ok": True, "files": [], "clashes": [], "reasons": {},
                                    "already": [], "applied": False}


# ── an interrupted land is never left half done ─────────────────────────

class Stopped(BaseException):
    """Stands in for the process being stopped: nothing catches it."""


def _stop_partway(repo, monkeypatch, name="one"):
    """Start a land of three files and stop it after two were written."""
    path = copy_of(repo, name)
    (path / "a.txt").write_text("second a\n")
    (path / "b.txt").unlink()
    (path / "new" ).mkdir()
    (path / "new" / "file.txt").write_text("brand new\n")
    before = files(repo)
    real, seen = wc._snapshot, []

    def snapshot(p):
        seen.append(p)
        if len(seen) == 3:
            raise Stopped()
        return real(p)
    monkeypatch.setattr(wc, "_snapshot", snapshot)
    with pytest.raises(Stopped):
        wc.land(repo, name)
    monkeypatch.setattr(wc, "_snapshot", real)
    assert journal(repo).exists()
    assert files(repo) != before                                     # it really is half done
    return before


@pytest.mark.parametrize("next_start", ["recover", "another land", "a new copy", "update"])
def test_a_land_stopped_partway_is_put_back_by_whoever_writes_next(repo, monkeypatch, next_start):
    before = _stop_partway(repo, monkeypatch)
    if next_start == "recover":
        out = wc.recover(repo)
        assert sorted(out["undone"]) == ["a.txt", "b.txt"] and out["left"] == []
    elif next_start == "another land":
        copy_of(repo, "idle")
        assert wc.land(repo, "idle") == {"ok": True, "files": [], "clashes": [], "reasons": {},
                                         "already": [], "applied": False}
    elif next_start == "a new copy":
        assert (copy_of(repo, "later") / "a.txt").read_text() == "first a\n"   # made from the folder put back
    else:
        with wc.writer_lock(repo, "Update"):
            assert files(repo) == before                             # put back before Update touches anything
    assert files(repo) == before and not journal(repo).exists()
    # Nothing of the stopped land counts as landed: it can simply be landed again.
    assert wc.status(repo, "one")["changed"] == ["a.txt", "b.txt"]
    assert sorted(wc.land(repo, "one")["files"]) == ["a.txt", "b.txt", "new/file.txt"]
    assert (repo / "a.txt").read_text() == "second a\n" and not (repo / "b.txt").exists()


def test_a_file_somebody_changed_after_the_stop_is_left_alone_and_named(repo, monkeypatch):
    _stop_partway(repo, monkeypatch)
    (repo / "a.txt").write_text("edited by hand after the stop\n")
    out = wc.recover(repo)
    assert out["undone"] == ["b.txt"] and out["left"] == ["a.txt"]
    assert (repo / "a.txt").read_text() == "edited by hand after the stop\n"
    assert (repo / "b.txt").read_text() == "first b\n"
    report = json.loads((wc.home(repo) / wc.RECORD).read_text())["interrupted"]
    assert report["name"] == "one" and report["left"] == ["a.txt"]


def test_a_write_that_fails_puts_every_file_back_and_leaves_no_journal(repo, monkeypatch):
    path = copy_of(repo, "one")
    (path / "a.txt").write_text("second a\n")
    (path / "c.txt").write_text("second c\n")
    before = files(repo)
    real = wc._write

    def write(p, data, mode):
        if p.name == "c.txt":
            raise OSError("disk full")
        return real(p, data, mode)
    monkeypatch.setattr(wc, "_write", write)
    out = wc.land(repo, "one")
    assert not out["ok"] and "every file was put back" in out["error"]
    assert files(repo) == before and not journal(repo).exists()


def test_a_journal_that_cannot_be_read_is_set_aside_and_nothing_is_touched(repo):
    copy_of(repo, "one")
    before = files(repo)
    journal(repo).write_text("{ not json")
    assert wc.recover(repo)["ok"] and files(repo) == before
    assert not journal(repo).exists() and (wc.home(repo) / (wc.JOURNAL + ".unreadable")).exists()


# ── one writer at a time ────────────────────────────────────────────────

def test_a_second_writer_waits_for_a_land_in_progress_in_another_process(repo, tmp_path):
    copy_of(repo, "one")
    ready = tmp_path / "holding"
    holder = subprocess.Popen([sys.executable, "-c", (
        "import sys, time, pathlib\n"
        f"sys.path.insert(0, {str(ROOT / 'src')!r})\n"
        "from shared import working_copy as wc\n"
        f"with wc._locked(wc.home({str(repo)!r}), what='land of one: writing'):\n"
        f"    pathlib.Path({str(ready)!r}).write_text('x')\n"
        "    time.sleep(1.2)\n")], env={**os.environ, "VIBENODE_COPIES_DIR": os.environ["VIBENODE_COPIES_DIR"]})
    try:
        deadline = time.monotonic() + 20
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert ready.exists()
        with pytest.raises(wc.Busy):                 # not free within the time allowed: it says so
            with wc.writer_lock(repo, "Update", wait=0.2):
                pass
        told, began = [], time.monotonic()
        with wc.writer_lock(repo, "Update", wait=20, on_wait=told.append):
            waited = time.monotonic() - began
        assert waited > 0.3                           # it waited for the land
        assert len(told) == 1 and told[0]["what"] == "land of one: writing"
    finally:
        holder.wait(timeout=20)
    assert wc.holder(wc.home(repo))["what"] == "Update"


def test_two_lands_at_once_both_arrive_whole(repo):
    one, two = copy_of(repo, "one"), copy_of(repo, "two")
    (one / "a.txt").write_text("second a\n")
    (two / "c.txt").write_text("second c\n")
    results = {}
    threads = [threading.Thread(target=lambda n=n: results.setdefault(n, wc.land(repo, n, checks=[f"{PY} check.py"])))
               for n in ("one", "two")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=120)
    assert results["one"]["ok"] and results["two"]["ok"], results
    assert (repo / "a.txt").read_text() == "second a\n" and (repo / "c.txt").read_text() == "second c\n"
    # Whichever wrote second was checked on a result that held the first one's change.
    assert max(r["attempts"] for r in results.values()) <= 2
    assert all(r["verified"] for r in results.values())


def test_the_lock_is_only_for_repositories_that_use_copies(repo, tmp_path):
    assert not wc.in_use(repo)
    copy_of(repo, "one")
    assert wc.in_use(repo)


# ── a session's own copy ────────────────────────────────────────────────

def test_a_sessions_copy_is_named_after_it_and_found_from_any_folder_of_the_project(repo, monkeypatch):
    assert wc.done_state(repo, SID_A) is None                         # no copy: nothing to say
    monkeypatch.setenv(wc.SESSION_ENV, SID_A)
    made = wc.mine(repo)
    assert made["ok"] and Path(made["path"]).name == SID_A and not made["existed"]
    assert wc.mine(repo)["existed"]
    (Path(made["path"]) / "a.txt").write_text("second a\n")
    (repo / "sub").mkdir()
    for folder in (repo, repo / "sub", made["path"]):
        assert wc.done_state(folder, SID_A)["pending"] == ["a.txt"]
    assert wc.done_state(repo, SID_B) is None and wc.done_state(repo, "") is None
    monkeypatch.delenv(wc.SESSION_ENV)
    assert not wc.mine(repo)["ok"]


def test_the_sweep_removes_an_old_copy_only_when_nothing_is_unlanded(repo):
    idle, busy = copy_of(repo, "idle"), copy_of(repo, "busy")
    (busy / "a.txt").write_text("not landed yet\n")
    record = wc.home(repo) / wc.RECORD
    data = json.loads(record.read_text())
    for rec in data["copies"].values():
        rec["created"] = "2020-01-01T00:00:00+00:00"
    record.write_text(json.dumps(data))
    copy_of(repo, "fresh")
    out = wc.sweep(repo)
    assert out["removed"] == ["idle"] and out["kept"] == ["busy"]
    assert not idle.exists() and busy.exists()
    assert sorted(c["name"] for c in wc.list_copies(repo)["copies"]) == ["busy", "fresh"]


def test_the_command_line_lands_with_checks_and_reports_the_evidence(repo, capsys, monkeypatch):
    monkeypatch.setenv(wc.SESSION_ENV, SID_A)
    assert wc.main(["mine", "--repo", str(repo)]) == 0
    path = Path(capsys.readouterr().out.split()[1])
    (path / "a.txt").write_text("second a\n")
    assert wc.main(["evidence", "--repo", str(repo)]) == 0
    assert "not landed  a.txt" in capsys.readouterr().out
    assert wc.main(["land", "--repo", str(repo), "--check", f'{PY} -c "raise SystemExit(2)"']) == 1
    out = capsys.readouterr().out
    assert "FAILED" in out and "nothing was landed" in out and "the integrated code is in" in out
    assert wc.main(["land", "--repo", str(repo), "--check", f"{PY} check.py"]) == 0
    out = capsys.readouterr().out
    assert "landed    a.txt" in out and "the shared folder matches what the checks ran on" in out
    assert wc.main(["evidence", "--repo", str(repo)]) == 0
    out = capsys.readouterr().out
    assert "check     exit 0" in out and "matches the shared folder" in out
    assert wc.main(["recover", "--repo", str(repo)]) == 0 and "nothing to recover" in capsys.readouterr().out
    # The file can be run by its path, with nothing put on the import path first.
    run = subprocess.run([sys.executable, str(ROOT / "src" / "shared" / "working_copy.py"),
                          "list", "--repo", str(repo)], capture_output=True, text=True,
                         env={**os.environ, "VIBENODE_COPIES_DIR": os.environ["VIBENODE_COPIES_DIR"]})
    assert run.returncode == 0 and SID_A in run.stdout


# ── Update takes the same lock ──────────────────────────────────────────

def test_update_waits_for_a_land_in_progress_and_gives_up_only_after_its_wait(repo, monkeypatch):
    from web import git_ops
    monkeypatch.setattr(git_ops, "_VIBENODE_DIR", repo)
    ran = []
    monkeypatch.setattr(git_ops, "_do_git_sync", lambda action, **kw: ran.append(action) or {"ok": True, "messages": []})
    # A repository that never had a copy has no lock to take: Update runs as before.
    assert git_ops.do_git_sync("pull")["ok"] and ran == ["pull"] and not wc.home(repo).exists()
    copy_of(repo, "one")
    release, holding = threading.Event(), threading.Event()

    def a_land():
        with wc._locked(wc.home(repo), what="land of one: writing"):
            holding.set()
            release.wait(timeout=30)
    writer = threading.Thread(target=a_land)
    writer.start()
    try:
        assert holding.wait(timeout=10)
        # Still landing when the wait runs out: nothing is pulled or published.
        monkeypatch.setattr(wc, "LOCK_WAIT_S", 0.2)
        out = git_ops.do_git_sync("pull")
        assert out == {"ok": False, "busy": True, "messages": [out["messages"][0]]} and "landing" in out["messages"][0]
        assert ran == ["pull"]
        # With time to wait, it runs once the land lets go, and says it waited.
        monkeypatch.setattr(wc, "LOCK_WAIT_S", 30)
        said = []
        threading.Timer(0.4, release.set).start()
        began = time.monotonic()
        assert git_ops.do_git_sync("both", progress=lambda *a: said.append(a))["ok"]
        assert time.monotonic() - began > 0.3 and ran == ["pull", "both"]
        assert any(len(a) == 3 and "landing" in a[1] for a in said)
    finally:
        release.set()
        writer.join(timeout=30)
    # A land stopped partway is put back before Update reads the folder.
    assert not journal(repo).exists()
