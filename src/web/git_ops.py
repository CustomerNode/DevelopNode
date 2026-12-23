"""
Git operations — background fetch, status cache, and sync logic.
"""

import contextlib
import subprocess
import re
import sys
import threading
import time
from pathlib import Path

from .config import _VIBENODE_DIR

from .platform_utils import NO_WINDOW as _NO_WINDOW
from . import requirements_sync as _reqs
import logging as _logging

_log = _logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Git cache and lock
# ---------------------------------------------------------------------------

_git_cache = {"ahead": 0, "behind": 0, "uncommitted": False, "has_git": False, "ready": False,
              "branch": "", "default_branch": "", "on_default": True}
_git_fetch_lock = threading.Lock()
_sync_cooldown_until = 0.0  # epoch; bg refresh is suppressed until this time
_last_refresh_time = 0.0     # epoch; throttle refresh_if_idle
_REFRESH_MIN_INTERVAL = 45   # seconds; don't re-fetch more often than this


# ---------------------------------------------------------------------------
# Branch helpers
# ---------------------------------------------------------------------------

def _current_branch(proj) -> str:
    """Return the current branch name, or "" if detached HEAD / unknown."""
    try:
        r = subprocess.run(
            ["git", "-C", str(proj), "symbolic-ref", "--short", "-q", "HEAD"],
            capture_output=True, text=True, timeout=5, creationflags=_NO_WINDOW)
        if r.returncode == 0:
            return r.stdout.strip()
    except Exception:
        pass
    return ""


def _default_branch(proj) -> str:
    """Return the repo's default branch (e.g. 'main') via origin/HEAD, or "".

    Empty string means "couldn't determine" — callers must treat that as
    "don't gate" (fail open) so we never block a normal sync on uncertainty.
    """
    try:
        r = subprocess.run(
            ["git", "-C", str(proj), "symbolic-ref", "--short", "-q",
             "refs/remotes/origin/HEAD"],
            capture_output=True, text=True, timeout=5, creationflags=_NO_WINDOW)
        if r.returncode == 0:
            name = r.stdout.strip()  # e.g. "origin/main"
            return name.split("/", 1)[1] if "/" in name else name
    except Exception:
        pass
    return ""


# ---------------------------------------------------------------------------
# Background git fetch
# ---------------------------------------------------------------------------

def catch_up_synced_files(proj) -> bool:
    """Move HEAD to upstream when the working tree already holds upstream's files.

    A copy whose files are kept in step by a file-sync tool, with each machine
    keeping its own .git, receives another machine's commits as plain file
    edits: git then reports them as local changes and a pull refuses or
    clashes with itself. When HEAD is strictly behind upstream, nothing is
    staged, and every path upstream changed already matches upstream byte for
    byte (after git's own line-ending filters), only HEAD and the index are
    out of date, so a mixed reset fixes them without touching a file. Any
    other state (ahead, diverged, staged work, a differing file) is left alone.
    Returns True when it moved HEAD.
    """
    def git(*a, **kw):
        return subprocess.run(["git", "-C", str(proj), *a], capture_output=True, text=True,
                              timeout=15, creationflags=_NO_WINDOW, **kw)
    try:
        counts = git("rev-list", "--left-right", "--count", "HEAD...@{upstream}")
        if counts.returncode != 0:
            return False
        ahead, behind = (int(x) for x in counts.stdout.split())
        if ahead or not behind:
            return False
        if git("diff", "--cached", "--quiet").returncode != 0:
            return False
        upstream = git("rev-parse", "@{upstream}").stdout.strip()
        changed = git("diff", "--name-only", "-z", "--no-renames", "HEAD", upstream)
        if changed.returncode != 0:
            return False
        paths = [p for p in changed.stdout.split("\0") if p]
        listing = git("ls-tree", "-r", "-z", upstream, "--", *paths) if paths else None
        want = {}
        for entry in (listing.stdout.split("\0") if listing else []):
            if entry:
                meta, path = entry.split("\t", 1)
                want[path] = meta.split()[2]
        present = [p for p in paths if (Path(proj) / p).is_file()]
        if set(present) != set(want):
            return False  # a file upstream added is missing, or one it deleted is still here
        if present:
            hashed = git("hash-object", "--stdin-paths", input="\n".join(present) + "\n")
            if hashed.returncode != 0:
                return False
            if dict(zip(present, hashed.stdout.split())) != want:
                return False
        if git("reset", "--mixed", "--quiet", upstream).returncode != 0:
            return False
        _log.info("git: caught HEAD up to %s; the synced files already matched", upstream[:10])
        return True
    except Exception:
        return False


def _catch_up_before_pull(proj) -> None:
    """Files another machine committed may already be here by file sync;
    stashing them would make the pop clash with the pull that adds them."""
    try:
        subprocess.run(["git", "-C", str(proj), "fetch", "--quiet"],
                       capture_output=True, timeout=30, creationflags=_NO_WINDOW)
    except Exception:
        return
    catch_up_synced_files(proj)


def _bg_git_fetch():
    """Run git fetch + status in background, update cache when done."""
    proj = _VIBENODE_DIR
    if not (proj / ".git").is_dir():
        _git_cache.update({"has_git": False, "ready": True})
        return
    try:
        subprocess.run(["git", "-C", str(proj), "fetch", "--quiet"],
                       capture_output=True, timeout=15, creationflags=_NO_WINDOW)
    except Exception:
        pass
    catch_up_synced_files(proj)
    ahead = behind = 0
    try:
        r = subprocess.run(
            ["git", "-C", str(proj), "rev-list", "--left-right", "--count", "HEAD...@{upstream}"],
            capture_output=True, text=True, timeout=5, creationflags=_NO_WINDOW)
        if r.returncode == 0:
            parts = r.stdout.strip().split()
            if len(parts) == 2:
                ahead, behind = int(parts[0]), int(parts[1])
    except Exception:
        pass
    uncommitted = False
    try:
        dirty = subprocess.run(["git", "-C", str(proj), "status", "--porcelain"],
                               capture_output=True, text=True, timeout=5, creationflags=_NO_WINDOW)
        uncommitted = bool(dirty.stdout.strip())
    except Exception:
        pass
    branch = _current_branch(proj)
    default_branch = _default_branch(proj)
    # Fail open: if we can't determine the default branch, treat as "on default"
    # so we never warn spuriously.
    on_default = (not default_branch) or (branch == default_branch)
    _git_cache.update({"has_git": True, "ahead": ahead, "behind": behind,
                       "uncommitted": uncommitted, "ready": True,
                       "branch": branch, "default_branch": default_branch,
                       "on_default": on_default})


def start_bg_fetch():
    """Kick off first fetch immediately at startup."""
    threading.Thread(target=_bg_git_fetch, daemon=True).start()


def refresh_if_idle():
    """Trigger a background refresh if no fetch is currently in progress,
    we're not in the post-sync cooldown, and enough time has elapsed since
    the last refresh. Prevents subprocess spam from rapid polling."""
    global _last_refresh_time
    now = time.time()
    if now < _sync_cooldown_until:
        return  # a sync just finished; trust its cache for a few seconds
    if now - _last_refresh_time < _REFRESH_MIN_INTERVAL:
        return  # already refreshed recently; use cached result
    if not _git_fetch_lock.locked():
        _last_refresh_time = now  # mark eagerly to prevent races
        def _refresh():
            with _git_fetch_lock:
                if time.time() < _sync_cooldown_until:
                    return  # re-check inside the lock
                _bg_git_fetch()
        threading.Thread(target=_refresh, daemon=True).start()


def get_git_cache() -> dict:
    """Return the current git cache dict."""
    return _git_cache


# ---------------------------------------------------------------------------
# Dependencies pulled in by an update
# ---------------------------------------------------------------------------

def _requirements_blob(proj) -> str:
    """The blob id of requirements.txt at HEAD, or '' when unknown.

    Compared before and after a pull: a changed blob means the update added,
    removed or re-pinned a dependency, and pip must run.
    """
    try:
        r = subprocess.run(
            ["git", "-C", str(proj), "rev-parse", "HEAD:requirements.txt"],
            capture_output=True, text=True, timeout=5, creationflags=_NO_WINDOW)
        if r.returncode == 0:
            return r.stdout.strip()
    except Exception:
        pass
    return ""


def _install_pulled_requirements(proj) -> dict:
    """Run pip for the requirements the pull just landed, with the server's
    interpreter.  Never raises; the result feeds the sync response."""
    req = proj / "requirements.txt"
    result = _reqs.install_requirements(sys.executable, req)
    if result.get("pip_ok"):
        # Record it, or the next launch installs the same thing again before
        # the web server can start.
        try:
            _reqs.write_stamp(_reqs.requirements_sha256(req), proj / "data" / "requirements.stamp")
        except OSError:
            pass
    return result


# ---------------------------------------------------------------------------
# Commit message for a Publish
# ---------------------------------------------------------------------------
# A bare "Update VibeNode <timestamp>" says nothing about what changed or
# whether the tests ran.  The message is the
# user's one-line summary (or an auto summary of the staged areas), then a
# line recording the publish gate outcome.

_SUMMARY_MAX = 120
_AREAS_SHOWN = 6


def _area_of(path: str) -> str:
    parts = [p for p in path.replace("\\", "/").split("/") if p]
    if len(parts) > 1 and parts[0] == "src":   # the code folder: name its part
        parts = parts[1:]
    if len(parts) >= 3:
        return parts[0] + "/" + parts[1]
    if len(parts) == 2:
        return parts[0]
    return parts[0] if parts else ""


def summarize_staged(paths) -> str:
    """'Update web/routes, web/static, tests (14 files)' from staged paths."""
    paths = [p for p in paths if p and p.strip()]
    if not paths:
        return "Update DevelopNode"
    areas = []
    for p in paths:
        a = _area_of(p.strip())
        if a and a not in areas:
            areas.append(a)
    shown = ", ".join(areas[:_AREAS_SHOWN]) + (", …" if len(areas) > _AREAS_SHOWN else "")
    n = len(paths)
    return "Update %s (%d file%s)" % (shown, n, "" if n == 1 else "s")


def _staged_paths(proj) -> list:
    try:
        r = subprocess.run(
            ["git", "-C", str(proj), "diff", "--cached", "--name-only"],
            capture_output=True, text=True, timeout=10, creationflags=_NO_WINDOW)
        if r.returncode == 0:
            return [l.strip() for l in r.stdout.splitlines() if l.strip()]
    except Exception:
        pass
    return []


COMMIT_TIMEOUT_S = 300  # the commit hook scans every staged file


def format_publish_gate(gate) -> str:
    """One line recording how the publish gate went.

    ``gate`` is the dict the browser sends: ``{"mode": "fast"|"full"|"skipped",
    "passed", "skipped", "failed", "seconds", "anyway": bool}``.  Missing or
    unreadable means the caller did not say, which is recorded as skipped.
    """
    gate = gate if isinstance(gate, dict) else {}
    mode = str(gate.get("mode") or "skipped").lower()
    if mode not in ("fast", "full"):
        return "Publish gate: skipped (no tests run)"

    def _n(key):
        try:
            return int(gate.get(key) or 0)
        except (TypeError, ValueError):
            return 0
    if gate.get("stopped"):
        # The person stopped the run before it finished: the counts are only
        # what ran by then, and the line says so.
        line = "Publish gate: %s, stopped early (%d passed, %d skipped, %d failed so far, %ds)" % (
            mode, _n("passed"), _n("skipped"), _n("failed"), _n("seconds"))
    else:
        line = "Publish gate: %s (%d passed, %d skipped, %d failed, %ds)" % (
            mode, _n("passed"), _n("skipped"), _n("failed"), _n("seconds"))
    # Reuse (src/web/gate_reuse.py): the run was not repeated on identical files,
    # or the A/B tests were left out because nothing they depend on changed.
    # The commit says so; nothing is skipped silently.
    rerun = _n("rerun_passed")
    if rerun:
        line += ", %d passed when rerun alone" % rerun
    reused = " ".join(str(gate.get("reused_from") or "").split())[:40]
    if reused:
        line += ", reused run from " + reused
    ab = " ".join(str(gate.get("ab_reused_from") or "").split())[:40]
    if ab:
        line += ", A/B tests reused from " + ab
    if gate.get("autofixed"):
        # The first run failed; the release auto-fix (src/web/release_fix.py)
        # changed files and these counts are from the run after it.
        line += ", after an automatic fix"
    if gate.get("anyway"):
        line += ", published anyway"
    return line


def build_commit_message(summary: str, gate, staged_paths) -> str:
    summary = " ".join(str(summary or "").split())[:_SUMMARY_MAX].strip()
    if not summary:
        summary = summarize_staged(staged_paths)
    return summary + "\n\n" + format_publish_gate(gate) + "\n"


# ---------------------------------------------------------------------------
# Git sync logic
# ---------------------------------------------------------------------------

def _unmerged_paths(proj) -> list:
    """Files git still marks as conflicted (unmerged), e.g. after a stash pop clash."""
    try:
        r = subprocess.run(["git", "-C", str(proj), "diff", "--name-only", "--diff-filter=U"],
                           capture_output=True, text=True, timeout=10, creationflags=_NO_WINDOW)
    except Exception:
        return []
    return [p for p in r.stdout.splitlines() if p.strip()] if r.returncode == 0 else []


def _stash_is_on_disk(proj, ref: str = "stash@{0}") -> bool:
    """True when every file the stash holds is already on disk, byte for byte.

    A pull that brings in the very files the stash saved as untracked (the same
    work published from another machine) makes ``git stash pop`` stop with
    "already exists, no checkout": the edits are all back, but git keeps the
    stash and exits non-zero.  That is not a clash.  Compared as git blobs
    (``hash-object`` applies the same filters git does), so line endings never
    read as a difference."""
    def run(*a):
        return subprocess.run(["git", "-C", str(proj), *a], capture_output=True, text=True,
                              timeout=30, creationflags=_NO_WINDOW)
    try:
        # Tracked edits: what the stash changed relative to its own base.
        parts = [(ref, run("diff", "--name-only", "--no-renames", ref + "^1", ref))]
        if run("rev-parse", "--verify", "-q", ref + "^3").returncode == 0:
            parts.append((ref + "^3", run("ls-tree", "-r", "--name-only", ref + "^3")))
        for tree, listing in parts:
            if listing.returncode != 0:
                return False
            for path in filter(None, listing.stdout.splitlines()):
                want = run("rev-parse", "-q", "--verify", tree + ":" + path)
                disk = Path(str(proj)) / path
                if want.returncode != 0:          # deleted in the stash
                    if disk.exists():
                        return False
                    continue
                if not disk.is_file():
                    return False
                have = run("hash-object", "--", path)
                if have.returncode != 0 or have.stdout.strip() != want.stdout.strip():
                    return False
        return True
    except Exception:
        return False


def _remote_history_is_unrelated(proj, default: str) -> bool:
    """True when origin/<default> shares NO commit with HEAD — the signature of a
    republished (history-rewritten) VibeNode.  A normal divergence has a common
    ancestor and must NOT take the adopt path (it is handled by rebase/merge,
    which stops on a clash).  Fetches the remote branch first."""
    subprocess.run(["git", "-C", str(proj), "fetch", "origin", default],
                   capture_output=True, text=True, timeout=120, creationflags=_NO_WINDOW)
    have = subprocess.run(["git", "-C", str(proj), "rev-parse", "--verify", "--quiet",
                           "refs/remotes/origin/" + default],
                          capture_output=True, text=True, creationflags=_NO_WINDOW)
    if have.returncode != 0 or not have.stdout.strip():
        return False
    head = subprocess.run(["git", "-C", str(proj), "rev-parse", "--verify", "--quiet", "HEAD"],
                          capture_output=True, text=True, creationflags=_NO_WINDOW)
    if head.returncode != 0 or not head.stdout.strip():
        return False      # an unborn HEAD: an ordinary checkout handles it
    mb = subprocess.run(["git", "-C", str(proj), "merge-base", "HEAD", "origin/" + default],
                        capture_output=True, text=True, creationflags=_NO_WINDOW)
    return mb.returncode != 0 and not mb.stdout.strip()


def _adopt_republished_history(proj, default: str) -> dict:
    """Move this clone onto a republished history that shares no commit with it.
    The clone's old tip is saved on a local backup branch and any local edits in
    the stash, then the branch is hard-reset onto origin/<default>.  Nothing is
    silently dropped, and the backup branch is never pushed (it stays local)."""
    import time as _time
    reqs_before = _requirements_blob(proj)
    stash = subprocess.run(["git", "-C", str(proj), "stash", "--include-untracked"],
                           capture_output=True, text=True, timeout=30, creationflags=_NO_WINDOW)
    stashed = stash.returncode == 0 and "No local changes" not in stash.stdout
    backup = "before-republish-" + _time.strftime("%Y%m%d-%H%M%S")
    subprocess.run(["git", "-C", str(proj), "branch", "-f", backup, "HEAD"],
                   capture_output=True, text=True, creationflags=_NO_WINDOW)
    sw = subprocess.run(["git", "-C", str(proj), "checkout", "-B", default, "origin/" + default],
                        capture_output=True, text=True, timeout=120, creationflags=_NO_WINDOW)
    if sw.returncode != 0:
        if stashed:
            subprocess.run(["git", "-C", str(proj), "stash", "pop"],
                           capture_output=True, creationflags=_NO_WINDOW)
        return {"ok": False, "messages": [
            "Could not move onto the republished DevelopNode: "
            + (sw.stderr.strip() or sw.stdout.strip()),
            "Nothing changed; your copy is as it was."]}
    subprocess.run(["git", "-C", str(proj), "reset", "--hard", "origin/" + default],
                   capture_output=True, text=True, creationflags=_NO_WINDOW)
    msgs = ["Your DevelopNode was rebuilt from the republished version (its history was "
            "rewritten). Your old copy is saved on branch '" + backup + "'."]
    if stashed:
        pop = subprocess.run(["git", "-C", str(proj), "stash", "pop"],
                             capture_output=True, text=True, creationflags=_NO_WINDOW)
        if pop.returncode != 0 or _unmerged_paths(proj):
            # The edits don't apply to the new code: keep them in the stash and
            # leave a clean tree, so the push step never publishes conflict markers.
            subprocess.run(["git", "-C", str(proj), "reset", "--hard", "origin/" + default],
                           capture_output=True, creationflags=_NO_WINDOW)
            msgs.append("Your local edits didn't fit the new version and are kept in git stash.")
    pip_result = None
    reqs_after = _requirements_blob(proj)
    if reqs_after and reqs_after != reqs_before:
        pip_result = _install_pulled_requirements(proj)
    _run_post_update(proj)
    return {"ok": True, "messages": msgs, "pip_result": pip_result, "adopted": True}


def _run_post_update(proj) -> bool:
    """Run ``src/web/post_update.py`` in a fresh interpreter from the pulled tree.
    The running server's own modules are the OLD code, so importing them
    here would run the old migrations.  Never fails the update."""
    try:
        r = subprocess.run([sys.executable, "-m", "web.post_update"], cwd=str(proj),
                           capture_output=True, text=True, timeout=120,
                           creationflags=_NO_WINDOW)
        _log.info("post_update rc=%s %s", r.returncode, (r.stdout or r.stderr or "").strip()[-500:])
        return r.returncode == 0
    except Exception as e:
        _log.warning("post_update failed: %s", e)
        return False


# The steps an Update / Publish reports while it runs, in order, so the dialog
# can fill its ring step by step instead of spinning (git_api.py
# /api/git-sync-stream).  A step that does not apply is skipped, never added.
SYNC_STEPS = {
    "pull": [("pull", "Pulling in updates"), ("restore", "Putting your edits back"),
             ("finish", "Finishing the update")],
    "push": [("scan", "Checking files for keys"), ("save", "Saving a new version"),
             ("upload", "Uploading")],
}


def sync_steps(action: str) -> list:
    """The ordered (key, label) steps ``do_git_sync(action)`` can report."""
    steps = []
    if action in ("pull", "both"):
        steps += SYNC_STEPS["pull"]
    if action in ("push", "both"):
        steps += SYNC_STEPS["push"]
    return steps


# git's own progress lines ("Writing objects:  45% (9/20), 1.2 MiB | 300 KiB/s")
# in plain words, so the dialog can say what is moving and how far it is.
_GIT_PHASES = {
    "Enumerating objects": "Listing changes",
    "Counting objects": "Counting changes",
    "Compressing objects": "Packing changes",
    "Writing objects": "Uploading",
    "Receiving objects": "Downloading",
    "Resolving deltas": "Unpacking",
    "Updating files": "Updating files",
}
_GIT_PROGRESS = re.compile(r"^(?:remote:\s*)?([A-Za-z ]+?):\s+(\d+)%\s*\((\d+)/(\d+)\)(?:,\s*([^|]+?)(?:\s*\|\s*(.+?))?)?(?:,\s*done\.?)?\s*$")


# git restarts its count for each phase, so each phase gets its own slice of
# the step: the ring only ever moves forward.
_PHASE_SHARE = {
    "Listing changes": (0, 5), "Counting changes": (5, 10), "Packing changes": (10, 25),
    "Uploading": (25, 95), "Downloading": (5, 85), "Unpacking": (85, 100),
    "Updating files": (85, 100),
}


def step_share(text: str, pct):
    """Where a phase's own 0-100 lands within the whole step, or None."""
    if pct is None:
        return None
    for words, (lo, hi) in _PHASE_SHARE.items():
        if text.startswith(words + " "):
            return round(lo + (hi - lo) * pct / 100)
    return pct


def parse_git_progress(line: str):
    """(text, pct) for one of git's progress lines, or None for anything else."""
    m = _GIT_PROGRESS.match(line.strip())
    if not m:
        return None
    phase, pct, n, total, size, speed = m.groups()
    words = _GIT_PHASES.get(phase.strip(), phase.strip())
    text = "%s %s of %s" % (words, n, total)
    if size and size.strip() and not size.strip().startswith("done"):
        text += " · " + size.strip()
    if speed and speed.strip():
        text += " · " + speed.strip()
    return text, int(pct)


def _git_live(cmd, timeout, on_progress=None):
    """Run a git command; with ``on_progress``, pass git's progress lines on as
    they come (``--progress`` makes git write them when not on a terminal).

    Returns a CompletedProcess like ``subprocess.run(capture_output=True,
    text=True)``.  Without ``on_progress`` it IS that call, unchanged.
    """
    if on_progress is None:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, creationflags=_NO_WINDOW)
    cmd = list(cmd) + ["--progress"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=_NO_WINDOW)
    out_chunks, err_text = [], []

    def read_out():
        out_chunks.append(proc.stdout.read() or b"")
    t = threading.Thread(target=read_out, daemon=True)
    t.start()
    line = b""
    deadline = time.monotonic() + timeout
    while True:
        ch = proc.stderr.read(1)
        if not ch:
            break
        if ch in (b"\r", b"\n"):
            text = line.decode("utf-8", "replace")
            err_text.append(text + ("\n" if ch == b"\n" else "\r"))
            got = parse_git_progress(text)
            if got:
                try:
                    on_progress(*got)
                except Exception:
                    pass
            line = b""
        else:
            line += ch
        if time.monotonic() > deadline:
            proc.kill()
            raise subprocess.TimeoutExpired(cmd, timeout)
    if line:
        err_text.append(line.decode("utf-8", "replace"))
    proc.wait(timeout=max(1, deadline - time.monotonic()))
    t.join(timeout=5)
    stdout = b"".join(out_chunks).decode("utf-8", "replace")
    # Only the lines that are not progress, as git prints them without --progress.
    stderr = "".join(x for x in err_text if not x.endswith("\r"))
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout=stdout, stderr=stderr)


# One sync at a time, whoever asks.  The lock is here, in the one function
# every route and caller goes through: held by a route alone, a second route
# into the same function ran a second commit and push beside the first.
_sync_lock = threading.Lock()


def do_git_sync(action: str, confirm_branch: bool = False,
                summary: str = "", gate=None, progress=None) -> dict:
    """``_do_git_sync``, never two at once.  A call that arrives while a sync
    is running touches nothing and returns ``{"ok": False, "busy": True}``."""
    if not _sync_lock.acquire(blocking=False):
        return {"ok": False, "busy": True, "messages": ["Another sync is already running."]}
    try:
        with _shared_folder_lock(action, progress) as free:
            if not free:
                return {"ok": False, "busy": True, "messages": [
                    "A session is still landing its changes in the shared folder. "
                    "Nothing was pulled or published. Try again in a moment."]}
            return _do_git_sync(action, confirm_branch=confirm_branch, summary=summary,
                                gate=gate, progress=progress)
    finally:
        _sync_lock.release()


@contextlib.contextmanager
def _shared_folder_lock(action="", progress=None):
    """Hold the lock every write to the shared folder goes through, for the
    length of a sync: a pull or a commit must never run beside a land from a
    private working copy (``shared/working_copy.py``), or it would read or
    write a half-landed folder.  It waits for a land in progress and says so.
    Yields False when the folder is still busy after the wait.  A repository
    that has never had a working copy has no such lock, and nothing is taken."""
    from shared import working_copy
    proj = _VIBENODE_DIR
    try:
        if not working_copy.in_use(proj):
            yield True
            return
    except Exception:  # noqa: BLE001 - the copies' own state never blocks a sync
        yield True
        return

    def waiting(holder):
        steps = sync_steps(action)
        if progress and steps:
            try:                # shown under the sync's first step, which is about to start
                progress(steps[0][0])
                progress(steps[0][0], "Waiting for a session to finish landing its changes", None)
            except Exception:  # noqa: BLE001 - progress is display only
                pass
    try:
        lock = working_copy.writer_lock(proj, "Update", wait=working_copy.LOCK_WAIT_S, on_wait=waiting)
        lock.__enter__()
    except working_copy.Busy:
        yield False
        return
    try:
        yield True
    finally:
        lock.__exit__(None, None, None)


def _do_git_sync(action: str, confirm_branch: bool = False,
                 summary: str = "", gate=None, progress=None) -> dict:
    """
    Perform git sync (pull, push, or both).
    Returns {"ok": bool, "messages": list[str]} plus, after a pull that changed
    requirements.txt, ``pip_ran`` / ``pip_ok`` / ``pip_installed`` /
    ``pip_output_tail``.

    ``summary`` is the user's one-line "What changed" for the commit (auto
    generated from the staged paths when empty); ``gate`` records the publish
    gate outcome (see ``format_publish_gate``).

    ``progress(key)`` is called as each step of ``sync_steps(action)`` starts,
    and ``progress(key, text, pct)`` while it runs: what it is doing right now
    (a file being checked, git's own upload count) and, when known, how far
    through the step it is (0-100, else None).  It never changes what the sync
    does, and an error in it is ignored.

    If the working copy is not on the repo's default branch, this short-circuits
    and returns {"needs_branch_confirm": True, ...} WITHOUT touching git, so a
    user (or agent) who landed on a feature branch via Fork doesn't silently
    commit/push there. Pass confirm_branch=True to proceed on the current branch.
    """
    proj = _VIBENODE_DIR
    if not (proj / ".git").is_dir():
        return {"ok": False, "messages": ["DevelopNode has no git repo."]}

    # ── Branch guard (short-circuit before any git operation) ──
    if not confirm_branch:
        cur = _current_branch(proj)
        default = _default_branch(proj)
        if default and cur != default:
            branch_label = cur if cur else "a detached HEAD (no branch)"
            return {
                "ok": False,
                "needs_branch_confirm": True,
                "branch": cur,
                "default_branch": default,
                "messages": [
                    "You are on branch '" + branch_label + "', not '" + default + "'.",
                    "Syncing now will publish to '" + branch_label + "', not your main "
                    "app. Switch to '" + default + "' first, or continue only if you "
                    "meant to work on this branch.",
                ],
            }

    messages = []
    ok = True
    pip_result = None

    current = {"key": None, "at": 0.0}

    def step(key):
        current["key"] = key
        current["at"] = 0.0
        current["share"] = 0
        if progress is not None:
            try:
                progress(key)
            except Exception:
                pass

    def detail(text, pct=None, force=False):
        # At most ten a second, so a fast scan does not flood the dialog.
        if progress is None:
            return
        now = time.monotonic()
        if not force and now - current["at"] < 0.1 and pct != 100:
            return
        current["at"] = now
        try:
            progress(current["key"], text, pct)
        except Exception:
            pass

    def git_phase(text, pct):
        # Keep the step's share rising: a later phase never goes below an earlier one.
        share = step_share(text, pct)
        if share is not None:
            share = max(share, current.get("share") or 0)
            current["share"] = share
        detail(text, share)

    live = git_phase if progress is not None else None

    def scan_file(n, total, path):
        detail("Checked %d of %d files · %s" % (n, total, path), round(100 * n / total) if total else None)

    def rescan_file(n, total, path):
        # The second check, after the changes are staged: most of saving.
        detail("Checking again before saving: %d of %d files · %s" % (n, total, path),
               round(90 * n / total) if total else None)

    adopted = False
    if action in ("pull", "both"):
        # A clash left by an earlier Update's stash pop blocks everything after
        # it: `git stash` refuses ("needs merge") and the pull fails with git's
        # raw "you have unmerged files".  Say what it is instead, and touch nothing.
        clashed = _unmerged_paths(proj)
        if clashed:
            return {"ok": False, "messages": [
                "An earlier Update left a clash between your local changes and the pulled "
                "code in: " + ", ".join(clashed) + ".",
                "Nothing was pulled or published. Resolve the clash, then Update again.",
            ], "conflicts": clashed}
        # A republished (history-rewritten) VibeNode shares NO commit with an
        # older clone, so a plain `git pull --rebase` tries to replay the clone's
        # whole history onto the new root and drowns in conflicts, and
        # `--no-rebase` refuses "unrelated histories": the Update dies and never
        # recovers.  When the remote's default branch has no common ancestor
        # with this clone, the only safe way on is to adopt it wholesale.
        step("pull")
        default = _default_branch(proj) or "main"
        if _remote_history_is_unrelated(proj, default):
            res = _adopt_republished_history(proj, default)
            messages += res["messages"]
            if not res["ok"]:
                out = {"ok": False, "messages": messages}
                if res.get("conflicts"):
                    out["conflicts"] = res["conflicts"]
                return out
            pip_result = res.get("pip_result") or pip_result
            adopted = True
        if not adopted:
            reqs_before = _requirements_blob(proj)
            _catch_up_before_pull(proj)
            stash = subprocess.run(["git", "-C", str(proj), "stash", "--include-untracked"],
                                   capture_output=True, text=True, timeout=15, creationflags=_NO_WINDOW)
            # Only a stash that ran and saved something may be popped later: a
            # failed `git stash` must never lead to popping an older, unrelated one.
            stashed = stash.returncode == 0 and "No local changes" not in stash.stdout
            # A clash stops the Update; git never picks a side.  `-X theirs` in a
            # rebase keeps the LOCAL line of every clashing hunk, which silently
            # drops lines another commit added.  Do NOT put `-X theirs` / `-X ours`
            # back on either pull.
            detail("Asking the server what is new", force=True)
            pull = _git_live(["git", "-C", str(proj), "pull", "--rebase"], 30, live)
            clashed = []
            if pull.returncode != 0:
                clashed = _unmerged_paths(proj)
                subprocess.run(["git", "-C", str(proj), "rebase", "--abort"],
                              capture_output=True, creationflags=_NO_WINDOW)
                if not clashed:
                    # Not a clash (e.g. a rebase git refuses): try a plain merge,
                    # which also stops on a clash.
                    pull = subprocess.run(["git", "-C", str(proj), "pull", "--no-rebase"],
                                          capture_output=True, text=True, timeout=30, creationflags=_NO_WINDOW)
                    if pull.returncode != 0:
                        clashed = _unmerged_paths(proj)
                        subprocess.run(["git", "-C", str(proj), "merge", "--abort"],
                                      capture_output=True, creationflags=_NO_WINDOW)
            if pull.returncode != 0:
                # Back to exactly where we started: the pull was undone above, and
                # the stash goes back on top of the same commit, so it applies.
                kept = ""
                if stashed:
                    pop = subprocess.run(["git", "-C", str(proj), "stash", "pop"],
                                         capture_output=True, text=True, creationflags=_NO_WINDOW)
                    if pop.returncode != 0 or _unmerged_paths(proj):
                        kept = " Your uncommitted changes are kept in git stash."
                if clashed:
                    return {"ok": False, "messages": messages + [
                        "The update clashes with your saved changes in: " + ", ".join(clashed) + ".",
                        "Nothing was pulled or published, and your code is as it was." + kept,
                    ], "conflicts": clashed, "pull_clash": True}
                messages.append("Could not pull: " + (pull.stderr.strip() or pull.stdout.strip()) + kept)
                return {"ok": False, "messages": messages}
            out = pull.stdout.strip()
            step("restore")
            detail("Putting your unsaved edits back on top" if stashed else "You had no unsaved edits to put back", force=True)
            if stashed:
                pop = subprocess.run(["git", "-C", str(proj), "stash", "pop"],
                                     capture_output=True, text=True, creationflags=_NO_WINDOW)
                # A pop that clashes with the pulled code leaves conflict markers in
                # the working tree and the stash in place. Carrying on would let the
                # push step `git add -A` and publish the markers. Stop here; nothing is lost, the stash is still there.
                clashed = _unmerged_paths(proj)
                if pop.returncode != 0 and not clashed and _stash_is_on_disk(proj):
                    # Only new files the update already brought in, identical:
                    # every edit is back, so the kept stash is a duplicate.
                    subprocess.run(["git", "-C", str(proj), "stash", "drop"],
                                   capture_output=True, text=True, creationflags=_NO_WINDOW)
                elif pop.returncode != 0 or clashed:
                    where = ", ".join(clashed) if clashed else (pop.stderr or pop.stdout or "").strip()
                    return {"ok": False, "messages": messages + [
                        "Pulled the update, but your local changes clashed with it in: " + where + ".",
                        "Nothing was published. Your changes are kept (git stash); resolve the clash, then Update again.",
                    ], "conflicts": clashed}
            if "Already up to date" in out:
                messages.append("DevelopNode is already up to date.")
            else:
                messages.append("Pulled latest DevelopNode updates from remote.")
            step("finish")
            detail("Checking for new dependencies and data updates", force=True)
            # The update changed requirements.txt: install what it asks for, with
            # the interpreter that runs this server.  A pip failure is reported
            # but never undoes the pull.
            reqs_after = _requirements_blob(proj)
            if reqs_after and reqs_after != reqs_before:
                pip_result = _install_pulled_requirements(proj)
                if pip_result["pip_ok"]:
                    n = pip_result.get("pip_installed", 0)
                    messages.append("Installed %d new or updated dependenc%s." % (n, "y" if n == 1 else "ies")
                                    if n else "Dependencies already satisfied.")
                else:
                    messages.append("Dependency install failed; the code update landed but some "
                                    "features may not work until it is fixed. See the pip output below.")
            # Data migrations that ship with the update run NOW, with the pulled
            # code, not at the web server's next restart (src/web/post_update.py).
            if "Already up to date" not in out:
                _run_post_update(proj)

    if action in ("push", "both") and ok and not adopted:
        # A clash left over from an earlier run is never committed: `git add -A`
        # would mark it resolved and publish the conflict markers.
        clashed = _unmerged_paths(proj)
        if clashed:
            return {"ok": False, "messages": messages + [
                "⛔ Not published: unresolved clash in " + ", ".join(clashed) + ".",
                "Resolve it, then Update again.",
            ], "conflicts": clashed}

        # ── Security scan before push ──
        step("scan")
        detail("Listing the files to check", force=True)
        from .git_scanner import scan_staged_files
        from . import scan_pass
        # The browser's check just passed on exactly these files: rely on it
        # instead of reading every file again (src/web/scan_pass.py).  The
        # check after staging below always runs.
        passed = scan_pass.clean_now(proj)
        if passed:
            detail("Already checked %d files a moment ago, nothing found" % passed["files"], 100, force=True)
            scan = {"ok": True, "summary": "", "files_scanned": passed["files"], "reused": True}
        else:
            before = scan_pass.fingerprint(proj)
            scan = scan_staged_files(proj, on_file=scan_file) if progress is not None else scan_staged_files(proj)
            if scan["ok"]:
                scan_pass.record_clean(proj, before, scan_pass.fingerprint(proj),
                                       int(scan.get("files_scanned") or 0))
            else:
                scan_pass.forget()
        if not scan["ok"]:
            return {"ok": False, "messages": messages + [
                "\u26d4 Push blocked by security scan: " + scan["summary"],
                "Run a Code Scan from the toolbar for details."
            ], "scan": scan}

        # Auto-commit any uncommitted changes before pushing
        step("save")
        detail("Looking for changed files", force=True)
        dirty = subprocess.run(["git", "-C", str(proj), "status", "--porcelain"],
                               capture_output=True, text=True, timeout=5, creationflags=_NO_WINDOW)
        if dirty.stdout.strip():
            subprocess.run(["git", "-C", str(proj), "add", "-A"],
                          capture_output=True, creationflags=_NO_WINDOW)

            # Re-scan after staging: git add -A stages exactly the files the
            # check reads (tracked + untracked not ignored), so when their
            # fingerprint still equals the clean check's, nothing new can be
            # in what gets committed and reading every file again proves
            # nothing.  Any file added or changed since means a full re-scan.
            again = scan_pass.clean_now(proj)
            if again:
                detail("Nothing changed since the check, %d files clean" % again["files"], 100, force=True)
                scan2 = {"ok": True, "summary": "", "files_scanned": again["files"], "reused": True}
            else:
                scan2 = scan_staged_files(proj, on_file=rescan_file) if progress is not None else scan_staged_files(proj)
            if not scan2["ok"]:
                # Unstage everything to prevent accidental commit
                subprocess.run(["git", "-C", str(proj), "reset", "HEAD"],
                              capture_output=True, creationflags=_NO_WINDOW)
                return {"ok": False, "messages": messages + [
                    "\u26d4 Push blocked after staging: " + scan2["summary"],
                    "Secrets or sensitive files were detected. Run Code Scan for details."
                ], "scan": scan2}

            staged = _staged_paths(proj)
            detail("Saving %d changed file%s as a new version" % (len(staged), "" if len(staged) == 1 else "s"), 100, force=True)
            msg = build_commit_message(summary, gate, staged)
            # The commit runs the repository's own commit hook (the security
            # scan over every staged file), which takes well over 10 seconds on
            # a large change: a 10 s limit crashed Publish after the commit was
            # already made, so nothing was uploaded.
            commit = subprocess.run(["git", "-C", str(proj), "commit", "-m", msg],
                                    capture_output=True, text=True, timeout=COMMIT_TIMEOUT_S,
                                    creationflags=_NO_WINDOW)
            if commit.returncode != 0:
                err = (commit.stderr.strip() or commit.stdout.strip() or
                       "git commit failed with no output")
                hint = ""
                if "Author identity unknown" in err or "Please tell me who you are" in err:
                    hint = (" Your git identity is missing. Run these in PowerShell:\n"
                            '   git config --global user.name "Your Name"\n'
                            '   git config --global user.email "you@example.com"')
                return {"ok": False, "messages": messages + [
                    "Could not save your changes: " + err + hint,
                ]}
            messages.append("Saved your local changes as a new version.")
        # The versions being published may carry what the working tree no longer
        # does (an old history merged back in): refuse them by name.
        from .git_scanner import scan_outgoing_commits
        outgoing = scan_outgoing_commits(proj)
        if outgoing:
            from .git_scanner import SCAN_COULD_NOT_RUN
            if any(f.get("type") == SCAN_COULD_NOT_RUN for f in outgoing):
                why = ["\u26d4 Not published: the versions waiting to publish could not be checked.",
                       "Nothing was pushed. " + outgoing[0].get("desc", "")]
                summary_line = "The versions waiting to publish could not be checked."
            else:
                why = ["\u26d4 Not published: " + str(len({f["commit"] for f in outgoing}))
                       + " version(s) to publish contain names, keys or notes that must not be"
                       " published, even where a later version removed them.",
                       "Nothing was pushed. Fix with AI can rewrite those versions before publishing."]
                summary_line = "Names, keys or notes in versions waiting to publish."
            return {"ok": False, "messages": messages + why,
                    "scan": {"ok": False, "findings": outgoing[:50], "blocked_files": [],
                             "summary": summary_line}}
        step("upload")
        detail("Connecting to the server", force=True)
        push = _git_live(["git", "-C", str(proj), "push"], 30, live)
        if push.returncode != 0:
            ok = False
            messages.append("Could not push: " + (push.stderr.strip() or push.stdout.strip()))
        else:
            messages.append("Your DevelopNode changes have been pushed to remote.")

    # Update git cache immediately. After a successful push we know ahead=0
    # and uncommitted=False — don't re-check status --porcelain because a
    # concurrent process (e.g. an active agent session) can dirty the tree
    # between our commit and the check, making the button stick.
    global _sync_cooldown_until
    pushed_ok = ok and action in ("push", "both")
    with _git_fetch_lock:
        if pushed_ok:
            # Trust the result: commit+push succeeded → clean state
            _git_cache.update({"has_git": True, "ahead": 0, "behind": 0,
                               "uncommitted": False, "ready": True})
        else:
            # Pull-only or error: re-check actual state
            try:
                r = subprocess.run(
                    ["git", "-C", str(proj), "rev-list", "--left-right", "--count", "HEAD...@{upstream}"],
                    capture_output=True, text=True, timeout=5, creationflags=_NO_WINDOW)
                a = b = 0
                if r.returncode == 0:
                    parts = r.stdout.strip().split()
                    if len(parts) == 2:
                        a, b = int(parts[0]), int(parts[1])
                d = subprocess.run(["git", "-C", str(proj), "status", "--porcelain"],
                                   capture_output=True, text=True, timeout=5, creationflags=_NO_WINDOW)
                _git_cache.update({"has_git": True, "ahead": a, "behind": b,
                                   "uncommitted": bool(d.stdout.strip()), "ready": True})
            except Exception:
                pass
        _sync_cooldown_until = time.time() + 10  # suppress bg refresh for 10s

    result = {"ok": ok, "messages": messages}
    if pip_result is not None:
        result.update({k: pip_result[k] for k in
                       ("pip_ran", "pip_ok", "pip_installed", "pip_output_tail")})
    return result
