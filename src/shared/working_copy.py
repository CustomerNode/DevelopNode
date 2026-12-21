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

Bookkeeping.  Each copy has a record in ``<home>/copies.json``:

* ``base``: the shared commit the copy is built on (``behind`` counts from it).
* ``base_tree``: the tree everything the copy changed is measured from.  It
  starts as ``base``'s tree; after a land it becomes the copy's tree at that
  moment, so a second land of the same state does nothing and the next land
  carries only the new part.  Nothing in the copy's files, index or branch is
  changed by a land.
* ``links``: the private folders and files linked in (git ignores them, so a
  fresh worktree lacks them).  They are never part of a patch.

Landing writes files in the shared working tree only, never its index or a
commit: the shared tree holds other sessions' uncommitted work and Publish
commits later.  A file the shared tree also changed is merged three ways with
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
from pathlib import Path

KNOBS = [
    ("VIBENODE_COPIES_DIR", "Working copies", "~/.vibenode-copies",
     "Folder that holds private working copies of a repository (one subfolder per repository). "
     "Must be outside the repository so its status and test collection never see a copy."),
]

NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,40}\Z")
RECORD = "copies.json"
BRANCH_PREFIX = "copy/"

# Linked into a copy when present in the repository and absent in the copy.
# Git ignores them, so a fresh worktree would not have them.
LINKS = ("docs/plans", "kanban_config.json")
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


@contextlib.contextmanager
def _locked(h: Path):
    """One operation per repository at a time, across threads and processes."""
    h.mkdir(parents=True, exist_ok=True)
    with _thread_locks_guard:
        tl = _thread_locks.setdefault(str(h), threading.Lock())
    with tl:
        f = open(h / ".lock", "a+b")
        try:
            if os.name == "nt":
                import msvcrt
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            yield
        finally:
            try:
                if os.name == "nt":
                    import msvcrt
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(f.fileno(), fcntl.LOCK_UN)
            finally:
                f.close()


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


@_safe
def create(repo, name) -> dict:
    """Make (or return) the copy ``name``: a linked worktree on branch
    ``copy/<name>`` started from the shared HEAD."""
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
    with _locked(h):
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
        _ok(repo, "worktree", "add", "-q", "-b", branch, str(dest), head,
            timeout=SLOW_GIT_TIMEOUT)
        linked, skipped = _link_private(repo, dest)
        rec = {"name": name, "path": str(dest), "branch": branch, "base": head,
               "base_tree": _line(repo, "rev-parse", f"{head}^{{tree}}"),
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
    """The mode git would record for the shared tree's file ``rel``.  Windows
    has no executable bit (``os.access`` calls every file executable), so there
    it is what git uses itself: the index's mode, or a plain file if untracked."""
    if os.name != "nt":
        return "100755" if os.access(p, os.X_OK) else "100644"
    staged = _line(repo, "--literal-pathspecs", "ls-files", "-s", "--", rel)
    return "100755" if staged.startswith("100755 ") else "100644"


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


@_safe
def land(repo, name) -> dict:
    """Apply everything the copy changed to the SHARED working tree, all files
    or none.  Not a commit, and the shared index is not touched."""
    repo = Path(repo).resolve()
    h = home(repo)
    with _locked(h):
        h, data, rec, path = _record(repo, name)
        if not path.is_dir():
            raise _GitError(f"the folder of copy {name!r} is gone")
        tree, changes = _pending(path, rec)
        if not changes:
            return {"ok": True, "files": [], "clashes": [], "reasons": {},
                    "already": [], "applied": False}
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
        if clashes:
            return {"ok": False, "files": [], "clashes": clashes, "reasons": reasons,
                    "already": already, "applied": False,
                    "error": f"{len(clashes)} file(s) clash; nothing was applied"}
        patch_sha = hashlib.sha256(
            _patch_text(path, rec["base_tree"], tree).encode("utf-8", "surrogateescape")
        ).hexdigest()
        snaps, done = {}, []
        try:
            for action, rel, payload in plan:
                p = repo / rel
                snaps[rel] = _snapshot(p)
                if action == "write":
                    _write(p, *payload)
                elif action == "chmod":
                    _chmod(p, payload)
                elif action == "delete":
                    os.unlink(p)
                    _prune_dirs(p, repo)
                done.append(rel)
        except Exception as e:
            for rel in reversed(done + ([rel] if rel not in done else [])):
                with contextlib.suppress(Exception):
                    _restore(repo / rel, snaps.get(rel))
            raise _GitError(f"writing {rel} failed ({e}); every file was put back")
        rec["base_tree"] = tree
        rec["landed"] = {"patch_sha256": patch_sha, "tree": tree, "at": _now(),
                         "files": done}
        data["copies"][name] = rec
        _save(h, data)
    return {"ok": True, "files": done, "clashes": [], "reasons": {},
            "already": already, "applied": True}


# ── refresh ────────────────────────────────────────────────────────────────

@_safe
def refresh(repo, name) -> dict:
    """Bring the shared tree's newer commits into the copy, keeping the copy's
    uncommitted work on top.  On a clash nothing in the copy changes."""
    repo = Path(repo).resolve()
    h = home(repo)
    with _locked(h):
        h, data, rec, path = _record(repo, name)
        if not path.is_dir():
            raise _GitError(f"the folder of copy {name!r} is gone")
        links = rec.get("links", [])
        shared = _line(repo, "rev-parse", "--verify", "HEAD^{commit}")
        own = _line(path, "rev-parse", "--verify", "HEAD^{commit}")
        rc, _, _ = _git(repo, "merge-base", "--is-ancestor", shared, own)
        if rc == 0:
            return {"ok": True, "clashes": [], "moved": False}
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
        work2, clash = _merge_trees(repo, tree_of(own), work, new_tree)
        if clash:
            return {"ok": False, "clashes": clash, "moved": False,
                    "error": "the copy's changes clash with the shared commits; "
                             "the copy was left exactly as it was"}
        staged2, sclash = _merge_trees(repo, tree_of(own), staged, new_tree)
        if sclash:
            staged2 = new_tree  # staging cannot be carried; the files are kept
        old_base_tree = tree_of(rec["base"])
        if rec["base_tree"] == old_base_tree:
            base_tree2 = tree_of(shared)
        else:
            base_tree2, bclash = _merge_trees(repo, old_base_tree, rec["base_tree"],
                                              tree_of(shared))
            if bclash:
                base_tree2 = tree_of(shared)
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
        rec["base_tree"] = base_tree2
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
    with _locked(h):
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


# ── CLI ────────────────────────────────────────────────────────────────────

def _default_repo() -> Path:
    return Path(__file__).resolve().parents[2]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m shared.working_copy",
                                 description="Private working copies of a repository.")
    ap.add_argument("action", choices=["create", "status", "land", "refresh",
                                       "remove", "list", "patch"])
    ap.add_argument("name", nargs="?")
    ap.add_argument("--repo", default=str(_default_repo()))
    ap.add_argument("--force", action="store_true", help="remove even with unlanded changes")
    a = ap.parse_args(argv)
    if a.action != "list" and not a.name:
        print(f"{a.action} needs a copy name")
        return 2
    if a.action == "patch":
        sys.stdout.write(patch(a.repo, a.name))
        return 0
    if a.action == "list":
        r = list_copies(a.repo)
        for c in r.get("copies", []):
            print(f"{c.get('name')}  {c.get('path')}  base {str(c.get('base', ''))[:10]}")
    elif a.action == "create":
        r = create(a.repo, a.name)
        if r.get("ok"):
            print(("exists " if r.get("existed") else "created ") + r["path"])
            print(f"branch {r['branch']}  base {r['base'][:10]}")
            for s in r.get("skipped", []):
                print(f"not linked (no symlinks here): {s}")
    elif a.action == "status":
        r = status(a.repo, a.name)
        if r.get("ok"):
            print(f"{r['path']}  base {r['base'][:10]}  shared is {r['behind']} commit(s) ahead")
            for f in r["changed"]:
                print(f"changed   {f}")
            for f in r["untracked"]:
                print(f"new       {f}")
    elif a.action == "land":
        r = land(a.repo, a.name)
        for f in r.get("files", []):
            print(f"landed    {f}")
        for f in r.get("clashes", []):
            print(f"clash     {f}: {r['reasons'].get(f, '')}")
        if r.get("ok") and not r.get("applied"):
            print("nothing to land")
    elif a.action == "refresh":
        r = refresh(a.repo, a.name)
        for f in r.get("clashes", []):
            print(f"clash     {f}")
        if r.get("ok"):
            print("refreshed" if r.get("moved") else "already up to date")
    else:
        r = remove(a.repo, a.name, force=a.force)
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
