"""A private working copy of the code for one coding session.

Why this exists.  Every session used to edit ONE shared working tree, so a
half-written file from one session broke another session's tests and the
running app, and nobody could say whose change broke what.  A working copy is
a linked git worktree outside the repository: it shares the object store but
has its own files and its own index, so a session can work there without
touching the shared tree.  Its changes reach the shared tree in one step, and
only when every file applies cleanly.

The landing rule matches Update's (``do_git_sync``): on a clash nothing is
written and the clashing files are reported.  A side is never picked.

A land stays an applied change: it writes files in the shared working tree,
never its index or a commit.  The shared tree holds work that is not
committed yet (other sessions' landed work, a person's own edits) and Publish
is the one step that commits, scans and pushes; a land that committed would
have to commit that work too, or set it aside.  What makes an applied change
safe is that it is one exact set of files, so the shared tree can be compared
with it before and after the write.  The comparison is on the files as git
reads them (a tree id), not on raw bytes: a checkout made on another system
can hold the same code with other line endings, which git does not count as
a change, and a byte comparison against a freshly built folder would then
never match.

Three guarantees.

1. One writer at a time.  Every write to the shared tree goes through
   ``writer_lock``: lands here, and Update.
2. What was tested is what lands.  A land with checks first builds the
   INTEGRATED RESULT in a folder of its own: the shared tree as it stands,
   other sessions' landed work included, plus this copy's changes.  The
   checks run there.  Under the lock the shared tree is compared with what
   the integrated result was built from; if it moved, the result is built
   and checked again.  The files written are the integrated result's own.
   After the write the shared tree is compared with the integrated result
   the checks ran on; a mismatch is recorded as not verified.
3. An interrupted land is never left half done.  A land writes its intent
   (``landing.json``) before it touches a file.  Whoever takes the lock next
   finds it and puts back every file the land had written.

A folder a person can edit by hand cannot be made atomic; the comparison
after the write is what makes such an edit visible.

Standing checks.  A project may list commands every land of its code also
runs, in ``pyproject.toml`` (``[tool.vibenode]`` ``land-checks``, one command
a line, ``{python}`` for the interpreter running the land).  They are for the
guards that catch an omission a change itself makes (a route nobody
documented, a setting nobody described): the session picks the check that
proves its change, and such a guard is not the one it thinks of, so the
omission used to surface at Publish.  The list is read from the integrated
result, and each command runs there after the session's own checks pass.  A
standing check that fails is run once more on the shared tree as it stands:
failing there too, it is not this land's doing, so it is reported and does
not hold the land; passing there, the land made it fail and nothing lands.
A check the land itself adds to the list has no earlier state, so its
failure always holds that land.

Bookkeeping.  Each copy has a record in ``<home>/copies.json``:

* ``base``: the shared commit the copy is built on (``behind`` counts from it).
* ``base_tree``: the tree everything the copy changed is measured from.  It
  starts as the shared tree as it stood when the copy was made (its
  uncommitted work included, so a new copy sees what has landed); after a
  land it becomes the copy's tree at that moment, so a second land of the
  same state does nothing and the next land carries only the new part.
  Nothing in the copy's files, index or branch is changed by a land.
* ``links``: the private folders and files linked in (git ignores them, so a
  fresh worktree lacks them).  They are never part of a patch.
* ``landed``: the last land's evidence: the files, each check with its exit
  code, the integrated result the checks ran on (``integrated``, a tree id),
  whether the shared tree matched it afterwards (``verified``), and the
  shared tree's fingerprint after the write, which is the one Publish
  computes (``shared/code_fingerprint.py``).

A file the shared tree also changed is merged three ways with
``git merge-file``; overlapping changes, binary files changed on both sides,
symlinks or submodules changed on both sides, a new file that already exists
with other content, and a deletion of a file the shared tree changed are all
clashes.

Standard library and the ``git`` command only; never raises on a git failure
(results carry ``ok`` False and a plain ``error``); never touches a folder it
did not create.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

if __package__ in (None, ""):      # run by its path: make ``shared`` importable
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from shared import code_fingerprint  # noqa: E402

KNOBS = [
    ("VIBENODE_COPIES_DIR", "Working copies", "~/.vibenode-copies",
     "Folder that holds private working copies of a repository (one subfolder per repository). "
     "Must be outside the repository so its status and test collection never see a copy."),
]

NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,40}\Z")
RECORD = "copies.json"
BRANCH_PREFIX = "copy/"
INTEGRATED = ".integrated"     # <home>/.integrated/<name>: one copy's integrated result
JOURNAL = "landing.json"       # a land's intent, written before it touches a file
LOCK_INFO = ".lock.json"       # who holds the writer lock, for whoever waits on it
PROJECTS_PREF = "working_copy_projects"   # the preference: project folders with copies on
SESSION_ENV = "CLAUDE_CODE_SESSION_ID"   # a session's copy is named after its own id
LOCK_WAIT_S = 600              # how long Update waits for a land before it says so
CHECK_TIMEOUT = 1800           # one check on the integrated result
MAX_ATTEMPTS = 3               # builds of the integrated result before a land gives up
OUTPUT_KEPT = 1500             # characters of a check's output kept in the record
STANDING_FILE = "pyproject.toml"   # where a project lists its standing checks
STANDING_MAX = 8               # standing checks read from one project
BASELINE = ".shared"           # <name>.shared: the shared tree alone, to see whose failure it is
SWEEP_DAYS = 7                 # a copy with nothing unlanded is removed after this long

# Linked into a copy when present in the repository and absent in the copy.
# Git ignores them, so a fresh worktree would not have them.
LINKS = ("docs/plans", "kanban_config.json", "src/web/static/scratch")
# Never linked: runtime state and interpreters stay per checkout or shared by
# their own path, and a link would let a copy's tests write the real data.
NEVER_LINK = ("data", "logs", ".venv", "venv")

GIT_TIMEOUT = 120
SLOW_GIT_TIMEOUT = 900  # worktree add / remove on a large checkout
SYMLINK_MODE = "120000"
SUBMODULE_MODE = "160000"

_ENV_DROP = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX",
             "GIT_OBJECT_DIRECTORY", "GIT_COMMON_DIR")
_SYNTH_IDENT = {
    "GIT_AUTHOR_NAME": "working-copy", "GIT_AUTHOR_EMAIL": "working-copy@localhost",
    "GIT_COMMITTER_NAME": "working-copy", "GIT_COMMITTER_EMAIL": "working-copy@localhost",
}


# ── git plumbing ───────────────────────────────────────────────────────────

class _GitError(Exception):
    """Internal: a git step failed; turned into ``{ok: False, error}``."""


def _git(cwd, *args, env=None, data=None, timeout=GIT_TIMEOUT):
    """Run git; return ``(rc, stdout bytes, stderr text)``.  Never raises."""
    full_env = {k: v for k, v in os.environ.items() if k not in _ENV_DROP}
    full_env["GIT_TERMINAL_PROMPT"] = "0"
    full_env["LC_ALL"] = "C"
    if env:
        full_env.update(env)
    try:
        p = subprocess.run(["git", "-c", "core.quotepath=false", *args],
                           cwd=str(cwd), env=full_env, input=data,
                           capture_output=True, timeout=timeout)
    except FileNotFoundError:
        return -1, b"", "git is not installed"
    except subprocess.TimeoutExpired:
        return -1, b"", f"git {args[0] if args else ''} timed out after {timeout}s"
    except OSError as e:
        return -1, b"", str(e)
    return p.returncode, p.stdout, p.stderr.decode("utf-8", "replace").strip()


def _ok(cwd, *args, **kw) -> bytes:
    rc, out, err = _git(cwd, *args, **kw)
    if rc != 0:
        raise _GitError(f"git {' '.join(args[:2])} failed: {err or 'exit ' + str(rc)}")
    return out


def _line(cwd, *args, **kw) -> str:
    return _ok(cwd, *args, **kw).decode("utf-8", "replace").strip()


def _commit_of_tree(cwd, tree: str) -> str:
    """A parentless commit object wrapping ``tree`` (no ref points at it)."""
    return _line(cwd, "commit-tree", tree, "-m", "working copy merge input",
                 env=_SYNTH_IDENT)


def _merge_trees(cwd, base: str, ours: str, theirs: str):
    """Three-way merge of trees.  Returns ``(tree, clashing paths)``."""
    if ours == theirs or theirs == base:
        return ours, []
    if ours == base:
        return theirs, []
    cb, co, ct = (_commit_of_tree(cwd, t) for t in (base, ours, theirs))
    rc, out, err = _git(cwd, "merge-tree", "--write-tree", "--name-only",
                        "--no-messages", "-z", f"--merge-base={cb}", co, ct)
    if rc not in (0, 1):
        raise _GitError(f"git merge-tree failed: {err or rc}")
    parts = [p for p in out.decode("utf-8", "surrogateescape").split("\0") if p]
    tree, names = parts[0].strip(), []
    for n in parts[1:]:
        if n not in names:
            names.append(n)
    return tree, (names if rc == 1 else [])


def _worktree_tree(path: Path, links) -> str:
    """The tree of the copy's files as they are now: tracked and untracked,
    ignored files and our links left out.  Uses a temporary index started from
    a copy of the real one (for its stat cache), so what the session staged is
    never changed."""
    idx = Path(_line(path, "rev-parse", "--git-path", "index"))
    if not idx.is_absolute():
        idx = path / idx
    with tempfile.TemporaryDirectory(prefix="vn-wc-") as td:
        tmp = Path(td) / "index"
        env = {"GIT_INDEX_FILE": str(tmp)}
        if idx.is_file():
            # copy2 keeps the index file's mtime: git's racy-clean check
            # compares entry mtimes against it, and a fresh mtime would let a
            # same-size edit made in the same instant pass as unchanged.
            shutil.copy2(idx, tmp)
        else:
            _ok(path, "read-tree", "HEAD", env=env)
        _ok(path, "add", "-A", "--", ".", env=env)
        if links:
            _ok(path, "rm", "--cached", "-r", "-q", "--ignore-unmatch", "--",
                *links, env=env)
        return _line(path, "write-tree", env=env)


def _changes(cwd, a: str, b: str):
    """``[(old_mode, new_mode, old_sha, new_sha, status, path)]`` between trees."""
    if a == b:
        return []
    out = _ok(cwd, "diff-tree", "-r", "-z", "--no-renames", a, b)
    fields = out.decode("utf-8", "surrogateescape").split("\0")
    res, i = [], 0
    while i + 1 < len(fields):
        meta, path = fields[i], fields[i + 1]
        i += 2
        if not meta.startswith(":"):
            continue
        om, nm, osha, nsha, st = meta[1:].split(" ")
        res.append((om, nm, osha, nsha, st[0], path))
    return res


def _now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


# ── where copies live, and their records ───────────────────────────────────

def home(repo) -> Path:
    """Where copies of ``repo`` live, outside it, so the shared tree's status
    and test collection never see one."""
    repo = Path(repo).resolve()
    root = os.environ.get("VIBENODE_COPIES_DIR", "").strip()
    base = Path(root).expanduser() if root else Path.home() / ".vibenode-copies"
    key = hashlib.sha256(str(repo).encode("utf-8")).hexdigest()[:8]
    return base / f"{repo.name}-{key}"


_thread_locks: dict = {}
_thread_locks_guard = threading.Lock()


class Busy(Exception):
    """The writer lock was not free within the time allowed."""


def _try_file_lock(f) -> bool:
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def _file_unlock(f) -> None:
    if os.name == "nt":
        import msvcrt
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(f.fileno(), fcntl.LOCK_UN)


def holder(h: Path) -> dict:
    """Who last took the writer lock: ``{pid, what, since}``, or nothing known."""
    try:
        data = json.loads((h / LOCK_INFO).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


@contextlib.contextmanager
def _locked(h: Path, what: str = "", wait=None, on_wait=None):
    """One operation per repository at a time, across threads and processes.
    ``wait``: seconds before ``Busy`` is raised (None waits for as long as it
    takes).  ``on_wait`` is called once, with the holder, if it has to wait."""
    h.mkdir(parents=True, exist_ok=True)
    with _thread_locks_guard:
        tl = _thread_locks.setdefault(str(h), threading.Lock())
    deadline = None if wait is None else time.monotonic() + wait
    told = []

    def waiting():
        if not told:
            told.append(True)
            if on_wait:
                with contextlib.suppress(Exception):
                    on_wait(holder(h))

    def left():
        return -1 if deadline is None else max(0.0, deadline - time.monotonic())

    if not tl.acquire(blocking=False):
        waiting()
        if not tl.acquire(timeout=left()):
            raise Busy(f"another write to the shared folder is still running ({holder(h).get('what') or 'unnamed'})")
    try:
        f = open(h / ".lock", "a+b")
        try:
            while not _try_file_lock(f):
                waiting()
                if deadline is not None and time.monotonic() >= deadline:
                    raise Busy("another write to the shared folder is still running "
                               f"({holder(h).get('what') or 'unnamed'})")
                time.sleep(0.05)
            try:
                with contextlib.suppress(OSError):
                    (h / LOCK_INFO).write_text(json.dumps(
                        {"pid": os.getpid(), "what": what, "since": _now()}), encoding="utf-8")
                yield
            finally:
                _file_unlock(f)
        finally:
            f.close()
    finally:
        tl.release()


def in_use(repo) -> bool:
    """Has this repository ever had a working copy, or are copies switched on
    for it?  Only then is there a lock for Update to take."""
    repo = Path(repo).resolve()
    return home(repo).is_dir() or on_for(repo) is not None


@contextlib.contextmanager
def writer_lock(repo, what: str = "", wait=LOCK_WAIT_S, on_wait=None):
    """The ONE lock every write to the shared folder goes through: a land
    takes it, and so does Update.  Raises ``Busy`` when it is not free within
    ``wait`` seconds.  A land a crash left half done is put back first."""
    repo = Path(repo).resolve()
    h = home(repo)
    with _locked(h, what=what, wait=wait, on_wait=on_wait):
        with contextlib.suppress(Exception):
            _recover(repo, h)
        yield


def on_for(folder):
    """The project folder private copies are switched on for that holds
    ``folder`` (the preference lists project folders), or None."""
    try:
        from shared.config import get_kanban_config
        listed = get_kanban_config().get(PROJECTS_PREF) or []
        p = Path(folder).resolve()
        for item in listed:
            root = Path(str(item)).expanduser().resolve()
            if p == root or _inside(p, root):
                return root
    except Exception:  # noqa: BLE001 - no preference to read means off
        return None
    return None


def _load(h: Path, repo: Path) -> dict:
    """The record file.  An unreadable one is reported, never rewritten."""
    try:
        data = json.loads((h / RECORD).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"repo": str(repo), "copies": {}}
    except (OSError, ValueError) as e:
        raise _GitError(f"{h / RECORD} cannot be read ({e}); it was left as it is")
    if not isinstance(data, dict) or not isinstance(data.get("copies"), dict):
        raise _GitError(f"{h / RECORD} is not a copies record; it was left as it is")
    return data


def _save(h: Path, data: dict) -> None:
    tmp = h / f".{RECORD}.{os.getpid()}.{threading.get_ident()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, sort_keys=True)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, h / RECORD)


def _check_name(name) -> None:
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise _GitError("a copy name is 1 to 41 characters: lowercase letters, digits "
                        "and hyphens, starting with a letter or digit")


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
    except ValueError:
        return False
    return child != parent


def _record(repo: Path, name: str):
    """``(home, data, rec, path)`` for a recorded copy whose folder is strictly
    inside ``home``; anything else is refused."""
    _check_name(name)
    h = home(repo)
    data = _load(h, repo)
    rec = data["copies"].get(name)
    if not isinstance(rec, dict):
        raise _GitError(f"no working copy named {name!r}")
    path = Path(rec.get("path", ""))
    if not path.is_absolute() or path.name != name or path.parent.resolve() != h.resolve():
        raise _GitError(f"the record for {name!r} points at {path}, which is not inside "
                        f"{h}; refusing to touch it")
    return h, data, rec, path


def _safe(fn):
    """Public entry points never raise: a failure becomes ``ok: False``."""
    def wrapper(*a, **kw):
        try:
            return fn(*a, **kw)
        except _GitError as e:
            return {"ok": False, "error": str(e)}
        except Busy as e:
            return {"ok": False, "busy": True, "error": str(e)}
        except Exception as e:  # noqa: BLE001 - the contract is "never raises"
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    return wrapper


# ── create ─────────────────────────────────────────────────────────────────

def _link_private(repo: Path, dest: Path):
    linked, skipped = [], []
    for rel in LINKS:
        if rel.split("/", 1)[0] in NEVER_LINK:
            continue
        src, tgt = repo / rel, dest / rel
        if not os.path.lexists(src) or os.path.lexists(tgt):
            continue
        try:
            tgt.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(src, tgt, target_is_directory=src.is_dir())
            linked.append(rel)
        except (OSError, NotImplementedError):
            # Windows without the symlink privilege: the copy runs without it.
            skipped.append(rel)
    return linked, skipped


def _carry(path: Path, have: str, want: str) -> None:
    """Move the files of the worktree ``path`` from tree ``have`` (what they
    are now) to tree ``want``, through an index of its own so the real index
    and whatever is staged there stay as they are."""
    if have == want:
        return
    with tempfile.TemporaryDirectory(prefix="vn-wc-") as td:
        env = {"GIT_INDEX_FILE": str(Path(td) / "index")}
        _ok(path, "read-tree", have, env=env)
        _git(path, "update-index", "-q", "--refresh", env=env)
        _ok(path, "read-tree", "-m", "-u", have, want, env=env)


@_safe
def create(repo, name) -> dict:
    """Make (or return) the copy ``name``: a linked worktree on branch
    ``copy/<name>`` started from the shared HEAD, with its files brought to
    the shared tree as it stands, so work that has landed and is not yet
    committed is there too."""
    _check_name(name)
    repo = Path(repo).resolve()
    top = _line(repo, "rev-parse", "--show-toplevel")
    if Path(top).resolve() != repo:
        raise _GitError(f"{repo} is not the top of a git working tree")
    h = home(repo)
    if _inside(h.resolve(), repo) or h.resolve() == repo:
        raise _GitError(f"{h} is inside the repository; copies must live outside it")
    dest = h / name
    branch = BRANCH_PREFIX + name
    with _locked(h, what=f"making copy {name}"):
        _recover(repo, h)
        data = _load(h, repo)
        rec = data["copies"].get(name)
        if rec:
            if not Path(rec["path"]).is_dir():
                raise _GitError(f"copy {name!r} is recorded but its folder is gone; "
                                "remove it, then create it again")
            return {"ok": True, "path": rec["path"], "base": rec["base"],
                    "branch": rec["branch"], "existed": True,
                    "linked": rec.get("links", []), "skipped": rec.get("skipped", [])}
        if os.path.lexists(dest):
            raise _GitError(f"{dest} exists and is not a recorded copy; it was left alone")
        rc, _, _ = _git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")
        if rc == 0:
            raise _GitError(f"branch {branch} already exists; it was left alone")
        head = _line(repo, "rev-parse", "--verify", "HEAD^{commit}")
        head_tree = _line(repo, "rev-parse", f"{head}^{{tree}}")
        seed = _worktree_tree(repo, [])
        _ok(repo, "worktree", "add", "-q", "-b", branch, str(dest), head,
            timeout=SLOW_GIT_TIMEOUT)
        try:
            _carry(dest, head_tree, seed)
        except _GitError:
            _git(repo, "worktree", "remove", "--force", str(dest), timeout=SLOW_GIT_TIMEOUT)
            _git(repo, "branch", "-D", "-q", branch)
            raise
        linked, skipped = _link_private(repo, dest)
        rec = {"name": name, "path": str(dest), "branch": branch, "base": head,
               "base_tree": seed,
               "created": _now(), "links": linked, "skipped": skipped}
        data["repo"] = str(repo)
        data["copies"][name] = rec
        _save(h, data)
    return {"ok": True, "path": str(dest), "base": head, "branch": branch,
            "existed": False, "linked": linked, "skipped": skipped}


# ── status and patch ───────────────────────────────────────────────────────

def _pending(path: Path, rec: dict):
    tree = _worktree_tree(path, rec.get("links", []))
    return tree, _changes(path, rec["base_tree"], tree)


@_safe
def status(repo, name) -> dict:
    """What the copy changed and how far the shared tree has moved on."""
    repo = Path(repo).resolve()
    _, _, rec, path = _record(repo, name)
    if not path.is_dir():
        raise _GitError(f"the folder of copy {name!r} is gone")
    _, changes = _pending(path, rec)
    links = set(rec.get("links", []))
    out = _ok(path, "ls-files", "-z", "--others", "--exclude-standard")
    untracked = sorted(p for p in out.decode("utf-8", "surrogateescape").split("\0")
                       if p and p not in links)
    unt = set(untracked)
    changed = sorted(c[5] for c in changes if c[5] not in unt)
    behind = int(_line(repo, "rev-list", "--count", f"{rec['base']}..HEAD") or 0)
    return {"ok": True, "path": str(path), "base": rec["base"], "changed": changed,
            "untracked": [p for p in untracked if any(c[5] == p for c in changes)],
            "behind": behind}


def _patch_text(path: Path, a: str, b: str) -> str:
    if a == b:
        return ""
    out = _ok(path, "diff", "--binary", "--full-index", "--no-renames",
              "--no-color", "--no-ext-diff", a, b)
    return out.decode("utf-8", "surrogateescape")


def patch(repo, name) -> str:
    """Everything the copy changed since its base, as one binary-safe patch.
    Untracked files are included; ignored files and the private links never
    are; the session's index is untouched.  Empty on any failure."""
    try:
        repo = Path(repo).resolve()
        _, _, rec, path = _record(repo, name)
        tree = _worktree_tree(path, rec.get("links", []))
        return _patch_text(path, rec["base_tree"], tree)
    except Exception:  # noqa: BLE001 - documented: returns "" on failure
        return ""


# ── land ───────────────────────────────────────────────────────────────────

def _file_mode(repo: Path, p: Path, rel: str) -> str:
    """The mode git would record for the shared tree's file ``rel``.  Where git
    does not read the executable bit from the file system, it is what git uses
    itself: the index's mode, or a plain file if untracked.  That is Windows,
    which has no such bit (``os.access`` calls every file executable), and any
    repository with ``core.fileMode`` off, where a file can be executable on
    disk and recorded as plain.  Read from the disk there, the integrated tree
    carries a mode the shared tree never shows, and the land is never proven."""
    if os.name != "nt" and _reads_file_modes(repo):
        return "100755" if os.access(p, os.X_OK) else "100644"
    staged = _line(repo, "--literal-pathspecs", "ls-files", "-s", "--", rel)
    return "100755" if staged.startswith("100755 ") else "100644"


def _reads_file_modes(repo: Path) -> bool:
    """Does git take a file's executable bit from the file system here?  Yes
    unless ``core.fileMode`` says no (unset means yes)."""
    rc, out, _err = _git(repo, "config", "--type=bool", "--get", "core.fileMode")
    return not (rc == 0 and out.decode("utf-8", "replace").strip() == "false")


def _shared_state(repo: Path, rel: str):
    """``None`` if absent, else ``(mode, sha)`` of the shared tree's file as git
    would store it (clean filters applied)."""
    p = repo / rel
    if not os.path.lexists(p):
        return None
    if p.is_symlink():
        target = os.fsencode(os.readlink(p))
        sha = _line(repo, "hash-object", "--stdin", "--no-filters", data=target)
        return SYMLINK_MODE, sha
    if p.is_dir():
        return "dir", ""
    return _file_mode(repo, p, rel), _line(repo, "hash-object", "--", rel)


def _blob_for_tree(repo: Path, rel: str, sha: str, mode: str) -> bytes:
    """The bytes a checkout would write for this blob (smudge filters applied)."""
    if mode == SYMLINK_MODE:
        return _ok(repo, "cat-file", "blob", sha)
    return _ok(repo, "cat-file", "--filters", f"--path={rel}", sha)


def _binary(*blobs) -> bool:
    return any(b"\0" in b[:8000] for b in blobs)


def _merge_file(cur: bytes, base: bytes, other: bytes):
    """Three-way merge of contents; ``None`` when the changes overlap."""
    with tempfile.TemporaryDirectory(prefix="vn-wc-merge-") as td:
        paths = []
        for nm, data in (("shared", cur), ("base", base), ("copy", other)):
            f = Path(td) / nm
            f.write_bytes(data)
            paths.append(str(f))
        rc, out, _ = _git(td, "merge-file", "-p", "-L", "shared", "-L", "base",
                          "-L", "copy", *paths)
    return out if rc == 0 else None


def _plan_one(repo: Path, change):
    """``(action, payload, reason)``: action is write/chmod/delete/skip/clash."""
    om, nm, osha, nsha, st, rel = change
    if SUBMODULE_MODE in (om, nm):
        return "clash", None, "submodule changes are not landed"
    cur = _shared_state(repo, rel)
    if cur is None:
        if st == "A":
            return "write", (_blob_for_tree(repo, rel, nsha, nm), nm), ""
        if st == "D":
            return "skip", None, "already deleted"
        return "clash", None, "deleted in the shared tree; the copy changed it"
    cmode, csha = cur
    if cmode == "dir":
        return "clash", None, "is a folder in the shared tree"
    if st == "D":
        if csha == osha:
            return "delete", None, ""
        return "clash", None, "changed in the shared tree; the copy deletes it"
    if csha == nsha:
        if cmode == nm:
            return "skip", None, "already the same"
        if cmode == om and SYMLINK_MODE not in (cmode, nm):
            return "chmod", nm, ""
        return "clash", None, "file mode differs in the shared tree"
    if st == "A":
        return "clash", None, "already exists in the shared tree with other content"
    # A modification (or type change).  Which mode results?
    if om == nm:
        mode = cmode
    elif cmode == om:
        mode = nm
    else:
        return "clash", None, "file mode changed on both sides"
    if csha == osha:
        return "write", (_blob_for_tree(repo, rel, nsha, nm), mode), ""
    if SYMLINK_MODE in (om, nm, cmode):
        return "clash", None, "a link changed on both sides"
    cur_bytes = (repo / rel).read_bytes()
    base_b = _blob_for_tree(repo, rel, osha, om)
    new_b = _blob_for_tree(repo, rel, nsha, nm)
    if _binary(cur_bytes, base_b, new_b):
        return "clash", None, "binary file changed on both sides"
    merged = _merge_file(cur_bytes, base_b, new_b)
    if merged is None:
        return "clash", None, "both changed the same lines"
    return "write", (merged, mode), ""


def _snapshot(p: Path):
    if not os.path.lexists(p):
        return None
    if p.is_symlink():
        return ("link", os.readlink(p), None)
    return ("file", p.read_bytes(), os.stat(p).st_mode & 0o7777)


def _restore(p: Path, snap) -> None:
    if os.path.lexists(p) and not (p.is_dir() and not p.is_symlink()):
        os.unlink(p)
    if snap is None:
        return
    kind, data, mode = snap
    p.parent.mkdir(parents=True, exist_ok=True)
    if kind == "link":
        os.symlink(data, p)
    else:
        p.write_bytes(data)
        os.chmod(p, mode)


def _write(p: Path, data: bytes, mode: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.parent / f".{p.name}.vn-wc-{os.getpid()}.tmp"
    if os.path.lexists(tmp):
        os.unlink(tmp)
    if mode == SYMLINK_MODE:
        os.symlink(os.fsdecode(data), tmp)
    else:
        tmp.write_bytes(data)
        os.chmod(tmp, 0o755 if mode == "100755" else 0o644)
    os.replace(tmp, p)


def _chmod(p: Path, mode: str) -> None:
    cur = os.stat(p).st_mode & 0o7777
    if mode == "100755":
        os.chmod(p, cur | ((cur & 0o444) >> 2))
    else:
        os.chmod(p, cur & ~0o111)


def _prune_dirs(p: Path, repo: Path) -> None:
    d = p.parent
    while d != repo and _inside(d, repo):
        try:
            d.rmdir()
        except OSError:
            return
        d = d.parent


def _kind(mode) -> str:
    return "link" if mode == SYMLINK_MODE else "file"


def _tree_with(repo: Path, tree: str, plan) -> str:
    """``tree`` with a land's plan applied to it: the integrated result as a
    tree, built in an index of its own."""
    if not plan:
        return tree
    with tempfile.TemporaryDirectory(prefix="vn-wc-") as td:
        env = {"GIT_INDEX_FILE": str(Path(td) / "index")}
        _ok(repo, "read-tree", tree, env=env)
        for action, rel, payload in plan:
            if action == "delete":
                _ok(repo, "update-index", "--force-remove", "--", rel, env=env)
                continue
            if action == "chmod":
                mode = payload
                sha = _shared_state(repo, rel)[1]
            else:
                data, mode = payload
                how = ("--no-filters",) if mode == SYMLINK_MODE else (f"--path={rel}",)
                sha = _line(repo, "hash-object", "-w", "--stdin", *how, data=data)
            _ok(repo, "update-index", "--add", "--cacheinfo", f"{mode},{sha},{rel}", env=env)
        return _line(repo, "write-tree", env=env)


def _integrated(repo: Path, path: Path, rec: dict) -> dict:
    """The integrated result of one copy, as trees: the shared tree as it
    stands plus what the copy changed.  The caller holds the lock."""
    shared = _worktree_tree(repo, [])
    copy, changes = _pending(path, rec)
    repo_real = repo.resolve()
    plan, clashes, reasons, already = [], [], {}, []
    for ch in changes:
        rel = ch[5]
        dest = repo / rel
        if not _inside(dest.parent.resolve() / dest.name, repo_real) or \
                rel.split("/", 1)[0] == ".git":
            action, payload, why = "clash", None, "outside the shared tree"
        else:
            action, payload, why = _plan_one(repo, ch)
        if action == "clash":
            clashes.append(rel)
            reasons[rel] = why
        elif action == "skip":
            already.append(rel)
        else:
            plan.append((action, rel, payload))
    return {"shared": shared, "copy": copy, "base_tree": rec["base_tree"],
            "changes": len(changes), "clashes": clashes, "reasons": reasons,
            "already": already,
            "integrated": shared if clashes else _tree_with(repo, shared, plan)}


def _drop_integration(repo: Path, h: Path, name: str) -> None:
    """Remove one copy's integrated-result folder.  If git cannot remove it,
    it is left where it is and the next build reports that."""
    dest = h / INTEGRATED / name
    if not _inside(dest, h):
        return
    for rel in LINKS:
        link = dest / rel
        if link.is_symlink():
            os.unlink(link)
    if dest.is_dir():
        _git(repo, "worktree", "remove", "--force", str(dest), timeout=SLOW_GIT_TIMEOUT)
    if not dest.is_dir():
        _drop_admin(repo, dest)


def _integration_folder(repo: Path, h: Path, name: str, tree: str) -> Path:
    """A folder holding exactly the integrated result, for the checks to run
    in: a detached worktree of a commit that wraps the tree."""
    dest = h / INTEGRATED / name
    _drop_integration(repo, h, name)
    dest.parent.mkdir(parents=True, exist_ok=True)
    _ok(repo, "worktree", "add", "-q", "--detach", str(dest), _commit_of_tree(repo, tree),
        timeout=SLOW_GIT_TIMEOUT)
    _link_private(repo, dest)
    return dest


def _run_checks(folder: Path, checks, timeout) -> list:
    """Run each check in ``folder``, stopping at the first that fails."""
    env = {k: v for k, v in os.environ.items() if k not in _ENV_DROP}
    results = []
    for command in checks:
        began = time.monotonic()
        kw = {"start_new_session": True} if os.name != "nt" else {}
        try:
            proc = subprocess.Popen(command, shell=True, cwd=str(folder), env=env,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **kw)
        except OSError as e:
            results.append({"command": command, "exit": -1, "seconds": 0.0, "output": str(e)})
            break
        try:
            out, _ = proc.communicate(timeout=timeout)
            code = proc.returncode
        except subprocess.TimeoutExpired:
            if os.name != "nt" and proc.pid > 1:
                with contextlib.suppress(OSError):
                    os.killpg(proc.pid, 9)
            else:
                proc.kill()
            out, _ = proc.communicate()
            code, out = -1, (out or b"") + f"\n[stopped after {timeout}s]".encode()
        results.append({"command": command, "exit": code,
                        "seconds": round(time.monotonic() - began, 1),
                        "output": (out or b"").decode("utf-8", "replace")[-OUTPUT_KEPT:]})
        if code != 0:
            break
    return results


def standing_checks(folder) -> list:
    """The commands every land of this project also runs, read from the code
    in ``folder``: ``[tool.vibenode]`` ``land-checks`` in its ``pyproject.toml``,
    one command a line, ``#`` lines skipped, ``{python}`` replaced by the
    interpreter running the land.  A project without the table, or with one
    that cannot be read, has none."""
    try:
        import tomllib
        with open(Path(folder) / STANDING_FILE, "rb") as f:
            raw = ((tomllib.load(f).get("tool") or {}).get("vibenode") or {}).get("land-checks")
    except Exception:   # noqa: BLE001 - no file, no table, not TOML: no standing checks
        return []
    lines = raw.splitlines() if isinstance(raw, str) else [x for x in raw if isinstance(x, str)] if isinstance(raw, list) else []
    py = '"%s"' % sys.executable
    out = []
    for line in lines:
        line = line.strip()
        if line.startswith("- "):
            line = line[2:].strip()
        if line and not line.startswith("#"):
            out.append(line.replace("{python}", py))
    return out[:STANDING_MAX]


def _run_standing(repo: Path, h: Path, name: str, folder: Path, shared_tree: str, timeout) -> list:
    """Run the project's standing checks on the integrated result, stopping
    at the first this land makes fail.  Each result carries ``standing``; one
    that fails on the shared tree too carries ``already_failing`` and does
    not stop the run: the fault was there before this land."""
    results = []
    for command in standing_checks(folder):
        r = _run_checks(folder, [command], timeout)[0]
        r["standing"] = True
        if r["exit"] != 0:
            try:
                with _locked(h, what=f"land of {name}: building the shared tree to compare"):
                    base = _integration_folder(repo, h, name + BASELINE, shared_tree)
                try:
                    # A check this land adds has no earlier state to fail in:
                    # only one the shared tree lists too can be "already failing".
                    if command in standing_checks(base) and _run_checks(base, [command], timeout)[0]["exit"] != 0:
                        r["already_failing"] = True
                finally:
                    with contextlib.suppress(Exception), _locked(h, what=f"land of {name}: cleaning up"):
                        _drop_integration(repo, h, name + BASELINE)
            except (_GitError, Busy, OSError):
                pass            # whose failure it is could not be settled: it holds the land
        results.append(r)
        if r["exit"] != 0 and not r.get("already_failing"):
            break
    return results


# The journal: a land's intent, on disk before the first file is touched.

def _journal_write(h: Path, entry: dict) -> None:
    tmp = h / f".{JOURNAL}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(entry, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, h / JOURNAL)


def _journal_clear(h: Path) -> None:
    with contextlib.suppress(FileNotFoundError):
        os.unlink(h / JOURNAL)


def _recover(repo: Path, h: Path):
    """Put back what a land that never finished had written.  The caller holds
    the lock, so a journal still on disk belongs to a land that stopped
    partway.  A file is put back only when it is exactly what that land
    wrote; a file somebody changed since is left alone and named."""
    try:
        entry = json.loads((h / JOURNAL).read_text(encoding="utf-8"))
        changes = _changes(repo, entry["shared"], entry["integrated"])
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError, _GitError):
        # A journal that cannot be read names nothing to put back.  It is set
        # aside, not deleted, and the shared folder is left as it is.
        with contextlib.suppress(OSError):
            os.replace(h / JOURNAL, h / (JOURNAL + ".unreadable"))
        return {"unreadable": True, "undone": [], "left": []}
    undone, left = [], []
    for om, nm, osha, nsha, st, rel in changes:
        p = repo / rel
        cur = _shared_state(repo, rel)
        before = None if st == "A" else (om, osha)
        after = None if st == "D" else (nm, nsha)
        if cur == after and cur != before:
            if before is None:
                os.unlink(p)
                _prune_dirs(p, repo)
            elif osha == nsha:
                _chmod(p, om)
            else:
                _write(p, _blob_for_tree(repo, rel, osha, om), om)
            undone.append(rel)
        elif cur is None and before is None:
            continue
        elif cur is not None and before is not None and cur[1] == osha and _kind(cur[0]) == _kind(om):
            continue
        else:
            left.append(rel)
    report = {"name": entry.get("name", ""), "started": entry.get("at", ""),
              "recovered": _now(), "undone": undone, "left": left}
    with contextlib.suppress(Exception):
        data = _load(h, repo)
        data["interrupted"] = report
        _save(h, data)
    _journal_clear(h)
    return report


@_safe
def recover(repo) -> dict:
    """Put back every file a land that a crash stopped partway had written."""
    repo = Path(repo).resolve()
    h = home(repo)
    if not h.is_dir():
        return {"ok": True, "undone": [], "left": []}
    with _locked(h, what="recovering an interrupted land"):
        report = _recover(repo, h) or {}
    return {"ok": True, "undone": report.get("undone", []), "left": report.get("left", []),
            "name": report.get("name", "")}


class _Moved(Exception):
    """The shared folder is no longer what the integrated result was built from."""


def _apply(repo: Path, h: Path, name: str, att: dict) -> list:
    """Write the integrated result's files into the shared tree, all or none.
    The caller holds the lock."""
    changes = _changes(repo, att["shared"], att["integrated"])
    for om, nm, osha, nsha, st, rel in changes:
        cur = _shared_state(repo, rel)
        if st == "A":
            moved = cur is not None
        else:
            moved = cur is None or cur[0] == "dir" or cur[1] != osha or _kind(cur[0]) != _kind(om)
        if moved:
            raise _Moved(rel)
    if not changes:
        return []
    _journal_write(h, {"name": name, "at": _now(), "pid": os.getpid(),
                       "shared": att["shared"], "integrated": att["integrated"]})
    snaps, done, rel = {}, [], ""
    try:
        for om, nm, osha, nsha, st, rel in changes:
            p = repo / rel
            snaps[rel] = _snapshot(p)
            if st == "D":
                os.unlink(p)
                _prune_dirs(p, repo)
            elif osha == nsha:
                _chmod(p, nm)
            else:
                _write(p, _blob_for_tree(repo, rel, nsha, nm), nm)
            done.append(rel)
    except Exception as e:
        for back in reversed(done + ([rel] if rel not in done else [])):
            with contextlib.suppress(Exception):
                _restore(repo / back, snaps.get(back))
        _journal_clear(h)
        raise _GitError(f"writing {rel} failed ({e}); every file was put back")
    return done


@_safe
def land(repo, name, checks=None, check_timeout=CHECK_TIMEOUT, require_check=False) -> dict:
    """Apply everything the copy changed to the SHARED working tree, all files
    or none.  Not a commit, and the shared index is not touched.

    With ``require_check`` (what the ``land`` command passes, the way sessions
    land), changes with no check are refused and nothing is applied: code
    reaches the shared folder only after a check passed on the integrated
    result.

    With ``checks`` (shell commands), each is run on the integrated result
    first, in a folder of its own, and nothing lands unless all pass.  The
    result then carries ``verified`` (after the write the shared tree is the
    integrated result the checks ran on, as git reads the files) and
    ``fingerprint`` (the shared tree's, as Publish computes it).  Checks given
    with nothing left to land are run on the shared tree as it stands."""
    repo = Path(repo).resolve()
    h = home(repo)
    checks = [str(c) for c in (checks or []) if str(c).strip()]
    attempts = 0
    while True:
        attempts += 1
        with _locked(h, what=f"land of {name}: building the integrated result"):
            _recover(repo, h)
            h, data, rec, path = _record(repo, name)
            if not path.is_dir():
                raise _GitError(f"the folder of copy {name!r} is gone")
            att = _integrated(repo, path, rec)
            if att["clashes"]:
                return {"ok": False, "files": [], "clashes": att["clashes"],
                        "reasons": att["reasons"], "already": att["already"], "applied": False,
                        "error": f"{len(att['clashes'])} file(s) clash; nothing was applied"}
            if require_check and att["changes"] and not checks:
                return {"ok": False, "files": [], "clashes": [], "reasons": {},
                        "already": att["already"], "applied": False,
                        "error": "nothing was landed: give at least one --check, a command that proves "
                                 "the change, and it runs on the integrated code first"}
            if not att["changes"] and not checks:
                return {"ok": True, "files": [], "clashes": [], "reasons": {},
                        "already": [], "applied": False}
            folder = None
            if checks:
                folder = _integration_folder(repo, h, name, att["integrated"])
            patch_sha = hashlib.sha256(
                _patch_text(path, rec["base_tree"], att["copy"]).encode("utf-8", "surrogateescape")
            ).hexdigest()
        # The checks run with the lock free: they can take minutes, and the
        # comparison below is what notices a write that happened meanwhile.
        results = _run_checks(folder, checks, check_timeout) if checks else []
        if any(r["exit"] != 0 for r in results):
            return {"ok": False, "files": [], "clashes": [], "reasons": {}, "already": att["already"],
                    "applied": False, "checks": results,
                    "integrated": str(folder), "attempts": attempts,
                    "error": "a check failed on the integrated code; nothing was landed"}
        # The project's standing checks, on the same integrated result.  Only
        # when something is landing: they guard what a change leaves out.
        standing = _run_standing(repo, h, name, folder, att["shared"], check_timeout) \
            if checks and att["changes"] else []
        already_failing = [r for r in standing if r.get("already_failing")]
        standing = [r for r in standing if not r.get("already_failing")]
        if any(r["exit"] != 0 for r in standing):
            return {"ok": False, "files": [], "clashes": [], "reasons": {}, "already": att["already"],
                    "applied": False, "checks": results + standing, "already_failing": already_failing,
                    "integrated": str(folder), "attempts": attempts,
                    "error": "a standing check of this project failed on the integrated code, and passes "
                             "without this change; nothing was landed"}
        results = results + standing
        with _locked(h, what=f"land of {name}: writing"):
            _recover(repo, h)
            h, data, rec, path = _record(repo, name)
            try:
                if _worktree_tree(repo, []) != att["shared"] or rec["base_tree"] != att["base_tree"]:
                    raise _Moved("")
                done = _apply(repo, h, name, att)
            except _Moved:
                if attempts < MAX_ATTEMPTS:
                    continue          # the shared folder moved: build and check again
                return {"ok": False, "files": [], "clashes": [], "reasons": {},
                        "already": att["already"], "applied": False, "rerun": True,
                        "checks": results, "attempts": attempts,
                        "error": "the shared folder kept changing while the checks ran; "
                                 "nothing was landed. Land again."}
            # As git reads the files, not byte for byte: see the module's note
            # on line endings.
            verified = bool(checks) and _worktree_tree(repo, []) == att["integrated"]
            fingerprint = code_fingerprint.digest_of(repo) if checks else ""
            rec["base_tree"] = att["copy"]
            rec["landed"] = {"patch_sha256": patch_sha, "tree": att["copy"], "at": _now(),
                             "files": done, "integrated": att["integrated"] if checks else "",
                             "fingerprint": fingerprint,
                             "verified": verified, "attempts": attempts,
                             "checks": [dict({k: r[k] for k in ("command", "exit", "seconds")},
                                             **({"standing": True} if r.get("standing") else {}))
                                        for r in results],
                             "already_failing": [r["command"] for r in already_failing]}
            data["copies"][name] = rec
            _save(h, data)
            _journal_clear(h)
            if folder is not None:
                with contextlib.suppress(Exception):
                    _drop_integration(repo, h, name)
        out = {"ok": True, "files": done, "clashes": [], "reasons": {},
               "already": att["already"], "applied": bool(att["changes"]), "attempts": attempts}
        if checks:
            out.update(checks=results, fingerprint=fingerprint, verified=verified,
                       already_failing=already_failing)
            if not verified:
                out["error"] = ("the shared folder is not what the checks ran on "
                                "(it was changed during the land); land again so the "
                                "checks run on what is there")
        return out


# ── refresh ────────────────────────────────────────────────────────────────

def _take_uncommitted(repo: Path, path: Path, rec: dict):
    """Bring what the shared tree holds beyond its commits (work that landed
    and is not committed yet) into the copy.  ``(moved, clashes)``; on a clash
    nothing in the copy changes."""
    target = _worktree_tree(repo, [])
    if target == rec["base_tree"]:
        return False, []
    work = _worktree_tree(path, rec.get("links", []))
    work2, clash = _merge_trees(repo, rec["base_tree"], work, target)
    if clash:
        return False, clash
    _carry(path, work, work2)
    rec["base_tree"] = target
    return True, []


@_safe
def refresh(repo, name) -> dict:
    """Bring the shared tree as it stands into the copy: its newer commits
    and the work that has landed there and is not committed yet, in one step.
    The copy's own work stays on top.  On a clash nothing in the copy changes."""
    repo = Path(repo).resolve()
    h = home(repo)
    with _locked(h, what=f"refreshing copy {name}"):
        _recover(repo, h)
        h, data, rec, path = _record(repo, name)
        if not path.is_dir():
            raise _GitError(f"the folder of copy {name!r} is gone")
        links = rec.get("links", [])
        shared = _line(repo, "rev-parse", "--verify", "HEAD^{commit}")
        own = _line(path, "rev-parse", "--verify", "HEAD^{commit}")
        rc, _, _ = _git(repo, "merge-base", "--is-ancestor", shared, own)
        if rc == 0:
            moved, clash = _take_uncommitted(repo, path, rec)
            if clash:
                return {"ok": False, "clashes": clash, "moved": False,
                        "error": "the copy's changes clash with work that landed in the "
                                 "shared folder; the copy was left exactly as it was"}
            if moved:
                rec["refreshed"] = _now()
                data["copies"][name] = rec
                _save(h, data)
            return {"ok": True, "clashes": [], "moved": moved}
        tree_of = lambda c: _line(repo, "rev-parse", f"{c}^{{tree}}")  # noqa: E731
        work = _worktree_tree(path, links)
        rc, out, err = _git(path, "write-tree")
        if rc != 0:
            raise _GitError("the copy has an unfinished merge; finish it first")
        staged = out.decode().strip()
        mb = _line(repo, "merge-base", own, shared)
        if mb == own:
            new_head = shared
        else:
            # The copy committed on its own branch: merge the shared commits in.
            mtree, clash = _merge_trees(repo, tree_of(mb), tree_of(own), tree_of(shared))
            if clash:
                return {"ok": False, "clashes": clash, "moved": False,
                        "error": "the copy's commits clash with the shared commits"}
            new_head = _line(repo, "commit-tree", mtree, "-p", own, "-p", shared,
                             "-m", "Bring in the shared tree's commits")
        new_tree = tree_of(new_head)
        # ONE merge, from the tree the copy's own work is measured from
        # (base_tree) to the shared tree as it stands, its commits and the
        # work landed on top of them together.  Measured from the copy's HEAD
        # instead, everything the copy was seeded with and everything it has
        # landed reads as the copy's own change; once that work is committed
        # in the shared tree in a later form, a file the copy holds exactly
        # as the shared tree does clashes with itself and no refresh passes.
        target = _worktree_tree(repo, [])
        work2, clash = _merge_trees(repo, rec["base_tree"], work, target)
        if clash:
            return {"ok": False, "clashes": clash, "moved": False,
                    "error": "the copy's changes clash with the shared folder as it "
                             "stands; the copy was left exactly as it was"}
        staged2, sclash = _merge_trees(repo, tree_of(own), staged, new_tree)
        if sclash:
            staged2 = new_tree  # staging cannot be carried; the files are kept
        with tempfile.TemporaryDirectory(prefix="vn-wc-") as td:
            env = {"GIT_INDEX_FILE": str(Path(td) / "index")}
            _ok(path, "read-tree", work, env=env)
            _git(path, "update-index", "-q", "--refresh", env=env)
            moved_files = False
            try:
                _ok(path, "read-tree", "-m", "-u", work, work2, env=env)
                moved_files = True
                _ok(path, "update-ref", "HEAD", new_head, own)
                _ok(path, "read-tree", staged2)
                _git(path, "update-index", "-q", "--refresh")
            except _GitError as e:
                if moved_files:
                    _git(path, "read-tree", "-m", "-u", work2, work, env=env)
                _git(path, "update-ref", "HEAD", own)
                _git(path, "read-tree", staged)
                raise _GitError(f"{e}; the copy was put back as it was")
        rec["base"] = shared
        rec["base_tree"] = target
        rec["refreshed"] = _now()
        data["copies"][name] = rec
        _save(h, data)
    return {"ok": True, "clashes": [], "moved": True, "head": new_head,
            "staging_kept": not sclash}


# ── remove, list, find ─────────────────────────────────────────────────────

def _drop_admin(repo: Path, path: Path) -> None:
    """The copy's folder is already gone: drop only ITS entry under
    ``.git/worktrees``.  ``git worktree prune`` is not used because it would
    also drop other stale worktrees this module did not make."""
    common = Path(_line(repo, "rev-parse", "--git-common-dir"))
    if not common.is_absolute():
        common = repo / common
    admin = common / "worktrees"
    if not admin.is_dir():
        return
    want = os.path.normpath(str(path / ".git"))
    for d in admin.iterdir():
        try:
            gitdir = (d / "gitdir").read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if os.path.normpath(gitdir) == want:
            shutil.rmtree(d)


@_safe
def remove(repo, name, force=False) -> dict:
    """Remove the copy's folder, branch and record.  Refuses while it holds
    changes not yet landed, unless ``force``."""
    repo = Path(repo).resolve()
    h = home(repo)
    with _locked(h, what=f"removing copy {name}"):
        _recover(repo, h)
        h, data, rec, path = _record(repo, name)
        if path.is_dir() and not force:
            _, changes = _pending(path, rec)
            if changes:
                return {"ok": False, "unlanded": sorted(c[5] for c in changes),
                        "error": f"copy {name!r} holds {len(changes)} change(s) not "
                                 "yet landed; land them or remove with force"}
        for rel in rec.get("links", []):
            link = path / rel
            if link.is_symlink():
                os.unlink(link)
        if path.is_dir():
            rc, _, err = _git(repo, "worktree", "remove", "--force", str(path),
                              timeout=SLOW_GIT_TIMEOUT)
            if rc != 0:
                raise _GitError(f"git worktree remove failed: {err}")
        else:
            _drop_admin(repo, path)
        with contextlib.suppress(Exception):
            _drop_integration(repo, h, name)
        branch = rec.get("branch", BRANCH_PREFIX + name)
        if branch.startswith(BRANCH_PREFIX):
            _git(repo, "branch", "-D", "-q", branch)
        del data["copies"][name]
        _save(h, data)
    return {"ok": True}


@_safe
def list_copies(repo) -> dict:
    repo = Path(repo).resolve()
    data = _load(home(repo), repo)
    return {"ok": True, "copies": sorted(data["copies"].values(),
                                         key=lambda r: r.get("name", ""))}


def find(path):
    """``{repo, name}`` when ``path`` is inside a recorded copy, else None."""
    try:
        p = Path(path).resolve()
        for anc in (p, *p.parents):
            rec_file = anc.parent / RECORD
            if not rec_file.is_file():
                continue
            try:
                data = json.loads(rec_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            rec = (data.get("copies") or {}).get(anc.name)
            if isinstance(rec, dict) and Path(rec.get("path", "")).resolve() == anc:
                return {"repo": data.get("repo"), "name": anc.name}
    except Exception:  # noqa: BLE001
        return None
    return None


def project_path(path, repo=None):
    """The path a file inside a recorded copy has in its project (relative,
    forward slashes), or None.  With *repo*, only for a copy of that
    repository.  A copy is a checkout of its project, so a rule that judges
    a session's edits by project path reads an edit made in a copy this way."""
    try:
        p = Path(path).resolve()
        hit = find(p)
        if not hit or (repo is not None and Path(hit["repo"]).resolve() != Path(repo).resolve()):
            return None
        for anc in (p, *p.parents):
            if anc.name == hit["name"] and (anc.parent / RECORD).is_file():
                return p.relative_to(anc).as_posix()
    except Exception:  # noqa: BLE001
        return None
    return None


# ── a session's own copy ───────────────────────────────────────────────────

def _session_name(session_id=None) -> str:
    sid = str(session_id or os.environ.get(SESSION_ENV) or "").strip().lower()
    if not NAME_RE.match(sid):
        raise _GitError("no session id to name the copy after (pass a name)")
    return sid


def mine(repo, session_id=None) -> dict:
    """The copy of the session asking, made the first time it asks.  It is
    named after the session's own id, so a session keeps its home in the
    project (its transcript, its place in the list) and only its edits move."""
    try:
        name = _session_name(session_id)
    except _GitError as e:
        return {"ok": False, "error": str(e)}
    out = create(repo, name)
    if out.get("ok") and not out.get("existed"):
        with contextlib.suppress(Exception):
            sweep(repo)
    return out


def _owner(folder, name: str):
    """``(repo, record)`` for the copy ``name`` of the repository that holds
    ``folder``, or None."""
    p = Path(folder).resolve()
    inside = find(p)
    candidates = [Path(inside["repo"])] if inside and inside.get("repo") else [p, *p.parents]
    for repo in candidates:
        h = home(repo)
        if not (h / RECORD).is_file():
            continue
        try:
            rec = _load(h, repo)["copies"].get(name)
        except _GitError:
            return None
        if isinstance(rec, dict):
            return repo, rec
    return None


def done_state(folder, session_id):
    """What a session's copy says about calling its work done, or None when
    the session has no copy: ``{name, path, pending, landed}``.  ``pending``
    lists what the copy changed that has not landed; ``landed`` is the last
    land's evidence.  Never raises."""
    try:
        # The id given, never this process's own: the stop rule asks from the
        # engine about a session that is not the one running this code.
        name = str(session_id or "").strip().lower()
        found = _owner(folder, name) if NAME_RE.match(name) else None
        if not found:
            return None
        repo, rec = found
        path = Path(rec.get("path", ""))
        if not path.is_dir():
            return {"name": name, "path": str(path), "pending": [], "landed": rec.get("landed"),
                    "gone": True}
        _, changes = _pending(path, rec)
        return {"name": name, "path": str(path), "repo": str(repo),
                "pending": sorted(c[5] for c in changes), "landed": rec.get("landed")}
    except Exception:  # noqa: BLE001 - a rule that reads this must never trap a turn
        return None


def _age_days(stamp: str) -> float:
    try:
        then = datetime.datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return 0.0
    return (datetime.datetime.now(datetime.timezone.utc) - then).total_seconds() / 86400


@_safe
def sweep(repo, days=SWEEP_DAYS) -> dict:
    """Remove copies nobody has landed from or made for ``days`` and that hold
    nothing unlanded.  A copy holding work is never removed here."""
    repo = Path(repo).resolve()
    removed, kept = [], []
    for rec in list_copies(repo).get("copies", []):
        name = rec.get("name", "")
        last = (rec.get("landed") or {}).get("at") or rec.get("refreshed") or rec.get("created") or ""
        if _age_days(last) < days:
            continue
        out = remove(repo, name)
        (removed if out.get("ok") else kept).append(name)
    return {"ok": True, "removed": removed, "kept": kept}


# ── CLI ────────────────────────────────────────────────────────────────────

def _default_repo() -> Path:
    """The repository this file belongs to.  Run from inside a copy, that is
    the repository the copy was made from, not the copy."""
    here = Path(__file__).resolve().parents[2]
    owner = find(here)
    return Path(owner["repo"]) if owner and owner.get("repo") else here


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m shared.working_copy",
                                 description="Private working copies of a repository.")
    ap.add_argument("action", choices=["mine", "create", "status", "land", "refresh",
                                       "remove", "list", "patch", "evidence", "recover", "sweep"])
    ap.add_argument("name", nargs="?", help="the copy; left out, the asking session's own")
    ap.add_argument("--repo", default=str(_default_repo()))
    ap.add_argument("--force", action="store_true", help="remove even with unlanded changes")
    ap.add_argument("--check", action="append", default=[], metavar="COMMAND",
                    help="land: a command that must pass on the integrated code (repeatable; "
                         "at least one is required to land changes)")
    a = ap.parse_args(argv)
    if a.action in ("list", "recover", "sweep"):
        name = ""
    elif a.name:
        name = a.name
    else:
        try:
            name = _session_name()
        except _GitError:
            print(f"{a.action} needs a copy name")
            return 2
    if a.action == "patch":
        sys.stdout.write(patch(a.repo, name))
        return 0
    if a.action == "list":
        r = list_copies(a.repo)
        for c in r.get("copies", []):
            print(f"{c.get('name')}  {c.get('path')}  base {str(c.get('base', ''))[:10]}")
    elif a.action == "recover":
        r = recover(a.repo)
        for f in r.get("undone", []):
            print(f"put back  {f}")
        for f in r.get("left", []):
            print(f"left as it is (changed since)  {f}")
        if r.get("ok") and not r.get("undone") and not r.get("left"):
            print("nothing to recover")
    elif a.action == "sweep":
        r = sweep(a.repo)
        for n in r.get("removed", []):
            print(f"removed   {n}")
        for n in r.get("kept", []):
            print(f"kept (holds unlanded work)  {n}")
    elif a.action in ("create", "mine"):
        r = create(a.repo, name) if a.action == "create" else mine(a.repo, name)
        if r.get("ok"):
            print(("exists " if r.get("existed") else "created ") + r["path"])
            print(f"branch {r['branch']}  base {r['base'][:10]}")
            for s in r.get("skipped", []):
                print(f"not linked (no symlinks here): {s}")
    elif a.action == "status":
        r = status(a.repo, name)
        if r.get("ok"):
            print(f"{r['path']}  base {r['base'][:10]}  shared is {r['behind']} commit(s) ahead")
            for f in r["changed"]:
                print(f"changed   {f}")
            for f in r["untracked"]:
                print(f"new       {f}")
    elif a.action == "evidence":
        state = done_state(a.repo, name)
        r = {"ok": state is not None, "error": f"no working copy named {name!r}"}
        if state:
            landed = state.get("landed") or {}
            for f in state["pending"]:
                print(f"not landed  {f}")
            for c in landed.get("checks", []):
                print(f"check     exit {c['exit']}  {c['seconds']}s  {c['command']}")
            if landed:
                print(f"last land {landed.get('at', '')}  {len(landed.get('files', []))} file(s)  "
                      f"fingerprint {str(landed.get('fingerprint', ''))[:12] or 'none'}  "
                      + ("matches the shared folder" if landed.get("verified")
                         else "NOT proven on the shared folder"))
            else:
                print("nothing has landed from this copy")
    elif a.action == "land":
        r = land(a.repo, name, checks=a.check, require_check=True)
        for c in r.get("checks", []):
            kind = "standing  " if c.get("standing") else "check     "
            print(f"{kind}{'passed' if c['exit'] == 0 else 'FAILED'} in {c['seconds']}s  {c['command']}")
            if c["exit"] != 0 and c.get("output"):
                print(c["output"].rstrip())
        for c in r.get("already_failing", []):
            print(f"standing  already failing on the shared folder, so not from this change  {c['command']}")
            if c.get("output"):
                print(c["output"].rstrip())
        for f in r.get("files", []):
            print(f"landed    {f}")
        for f in r.get("clashes", []):
            print(f"clash     {f}: {r['reasons'].get(f, '')}")
        if r.get("ok") and not r.get("applied") and not r.get("checks"):
            print("nothing to land")
        if r.get("fingerprint") and r.get("ok"):
            print(f"fingerprint {r['fingerprint'][:12]}  "
                  + ("the shared folder matches what the checks ran on" if r.get("verified")
                     else "the shared folder does NOT match what the checks ran on"))
        if r.get("integrated") and not r.get("ok"):
            print(f"the integrated code is in {r['integrated']}")
        if r.get("ok") and r.get("error"):
            print(f"error: {r['error']}")
            return 1
    elif a.action == "refresh":
        r = refresh(a.repo, name)
        for f in r.get("clashes", []):
            print(f"clash     {f}")
        if r.get("ok"):
            print("refreshed" if r.get("moved") else "already up to date")
    else:
        r = remove(a.repo, name, force=a.force)
        for f in r.get("unlanded", []):
            print(f"unlanded  {f}")
        if r.get("ok"):
            print("removed")
    if not r.get("ok"):
        print(f"error: {r.get('error', 'failed')}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
