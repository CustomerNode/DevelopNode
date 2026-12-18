"""Filesystem locations both layers agree on.

Anything under the user's home is computed at call time, never captured at
import: the test suite points ``Path.home()`` at a sandbox per test, and a
module constant baked at import would escape it.
"""

import os
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = REPO_ROOT / "src"          # the code; on sys.path for every VibeNode process
DATA_DIR = REPO_ROOT / "data"


def claude_home() -> Path:
    """``~/.claude``: where Claude Code keeps its transcripts, and where
    VibeNode keeps its own ``gui_*`` state files beside them."""
    return Path.home() / ".claude"


def claude_projects_dir() -> Path:
    """``~/.claude/projects``: one directory per project, named by
    :func:`encode_cwd`."""
    return claude_home() / "projects"


# Claude Code turns every character that is not an ASCII letter or digit into
# a dash (spaces, parentheses, apostrophes too), so "My Test App" is saved
# under "-My-Test-App". Encoding only separators, colons, underscores and dots
# left spaces in, and such a project showed no sessions.
_NON_ALNUM = re.compile(r"[^A-Za-z0-9]")


def encode_cwd(cwd: str) -> str:
    """Encode a filesystem path into the Claude project directory name format.

    E.g. ``C:\\Users\\foo\\Bar`` → ``C--Users-foo-Bar``

    IMPORTANT: Underscores AND dots must also be replaced with dashes.  Claude
    Code's own project directory encoding converts both to dashes (e.g.
    ``my_project`` → ``my-project``, and ``.claude`` →
    ``-claude``), but the daemon's CWD preserves the original filesystem
    characters.  Without matching that exactly, sessions whose CWD contains
    underscores or dots fail the project filter silently — they appear to not
    exist even though the daemon has them running.

    The dot-encoding rule matters specifically for the ``_SYSTEM_UTILITY_CWD``
    filter in ``src/web/routes/project_api.py::api_projects`` and for
    ``_cleanup_system_sessions()`` in ``src/web/config.py``: the on-disk directory
    is ``C--Users-<user>--claude--system`` (encoded from ``~/.claude/_system``),
    and without the ``.`` → ``-`` rule the filter built the wrong string and
    the system utility project leaked into the user-facing project list AND
    its old JSONLs never got pruned.  Do NOT remove the ``.replace('.', '-')``.
    """
    return _NON_ALNUM.sub("-", cwd)


# Windows refuses a folder path of 248 characters or more and a file path of
# 260 or more unless it is in the extended form or the machine opted in.
_WINDOWS_PATH_LIMIT = 248


def resolve_encoded_segments(root, parts):
    """Find the real directory under ``root`` whose encoding is ``parts``.

    ``parts`` is the encoded project name split on "-".  At each level the
    actual child directories are listed and matched by their own encoding, so
    a name is found however many "-" it encodes to and whatever mix of
    ``-`` / ``_`` / ``.`` it really contains.  The fixed four-segment lookahead
    in the web's ``_decode_project`` cannot do that: ``my_long_project_name_here`` (five
    segments) or ``a_b-c`` (mixed separators) decoded to a path that does not
    exist.  Backtracks when a shorter match at one level strands the rest.
    """
    def walk(path, i, budget):
        if i >= len(parts):
            return path.rstrip("/") or "/"
        if budget[0] <= 0:
            return None
        budget[0] -= 1
        try:
            children = {}
            with os.scandir(path) as it:
                for entry in it:
                    try:
                        if entry.is_dir():
                            children.setdefault(encode_cwd(entry.name), []).append(entry.name)
                    except OSError:
                        continue
        except OSError:
            return None
        for k in range(len(parts) - i, 0, -1):
            for name in children.get("-".join(parts[i:i + k]), ()):
                found = walk(path + name + "/", i + k, budget)
                if found:
                    return found
        return None

    # The budget bounds directory listings so a pathological tree cannot stall
    # a request; a real project path needs one listing per path component.
    return walk(root if root.endswith("/") else root + "/", 0, [200])


def folder_of_project_dir(project_dir: Path) -> str:
    """The folder on THIS machine that a project directory belongs to, or ''.

    A transcript carried over from another machine records only that
    machine's folders, and its project directory keeps that machine's name
    for it, so neither names a folder that exists here.  What does is a
    second name for the same directory: the projects folder holds a link to
    it under the encoding of the local folder.  Every name the directory has
    is tried, its own first, and the first that is the encoding of an existing
    folder wins.
    """
    try:
        project_dir = Path(project_dir)
        real = project_dir.resolve()
        names = [project_dir.name]
        for entry in sorted(project_dir.parent.iterdir()):
            try:
                if entry.name not in names and entry.resolve() == real:
                    names.append(entry.name)
            except OSError:
                continue
    except OSError:
        return ""
    for name in names:
        if "--" in name:
            drive, rest = name.split("--", 1)
            root, parts = drive + ":/", rest.split("-")
        elif name.startswith("-"):
            root, parts = "/", name.lstrip("-").split("-")
        else:
            continue
        if not os.path.isdir(root):
            continue
        found = resolve_encoded_segments(root, parts)
        if found and os.path.isdir(found) and encode_cwd(found) == name:
            return found
    return ""


def long_path(path: Path) -> Path:
    r"""``path`` in a form Windows opens at any length (``\\?\C:\...``).

    A project's folder under ``~/.claude/projects`` holds the project's whole
    path in its own name, so a deep project passes the limit.  A short path,
    and any path on another system, comes back unchanged.
    """
    text = str(path)
    if os.name != "nt" or len(text) < _WINDOWS_PATH_LIMIT or text.startswith("\\\\?\\"):
        return path
    text = os.path.abspath(text)
    if text.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + text[2:])
    return Path("\\\\?\\" + text)


def resolve_sessions_dir(project: str, active_project: str,
                         projects_root: Path, repo_dir: Path) -> Path:
    """Return a project's session directory, auto-detecting if needed.

    When *project* is provided (encoded dir name), use it directly.
    Otherwise fall back to *active_project*, then auto-detect.

    Priority (when no explicit project):
      1. *active_project* (set by the UI project picker, web process only)
      2. Match based on the repo path (*repo_dir*)
      3. Most recently modified .jsonl across all projects

    Never mutates anything but may create *projects_root* if it is missing.
    The web calls this through ``app.config._sessions_dir`` with its own
    (monkeypatchable) globals; the engine calls it through
    :func:`sessions_dir`.
    """
    # --- explicit project parameter ---
    if project:
        if not project.startswith("subagents"):
            p = projects_root / project
            if p.is_dir():
                return p

    # --- active project ---
    if active_project:
        if not active_project.startswith("subagents"):
            p = projects_root / active_project
            if p.is_dir():
                return p

    # Derive from the repo's own path — Claude encodes paths with dashes
    # e.g. C-drive path -> C--path-segments-joined-with-dashes
    if not projects_root.is_dir():
        projects_root.mkdir(parents=True, exist_ok=True)
        return projects_root
    repo_path = encode_cwd(str(repo_dir))
    for d in projects_root.iterdir():
        if not d.is_dir() or d.name.startswith("subagents") or d.name.startswith("_"):
            continue
        # Case-insensitive match — Claude's encoding may differ in case
        if d.name.lower() == repo_path.lower():
            return d

    # Fallback: most recently modified .jsonl
    best, best_ts = None, 0.0
    if not projects_root.is_dir():
        return projects_root
    for d in projects_root.iterdir():
        if not d.is_dir() or d.name.startswith("subagents") or d.name.startswith("_"):
            continue
        for f in d.glob("*.jsonl"):
            if f.stat().st_mtime > best_ts:
                best_ts = f.stat().st_mtime
                best = d
    if best:
        return best
    return projects_root


def sessions_dir(project: str = "") -> Path:
    """The engine's view of :func:`resolve_sessions_dir`: no active project
    (only the web's project picker sets one), so ``project`` or auto-detect.
    Identical to what ``app.config._sessions_dir`` resolved to inside the
    engine process, where its active project was always empty."""
    return resolve_sessions_dir(project, "", claude_projects_dir(), REPO_ROOT)


def is_sync_conflict_copy(name: str) -> bool:
    """A file sync tool's copy of a transcript that two computers changed at
    the same time (Syncthing names it ``<id>.sync-conflict-<date>-<device>.jsonl``).
    It repeats the session it came from, so it is never listed as a session of
    its own; the file stays on disk untouched."""
    return ".sync-conflict-" in name
