"""
Configuration, path helpers, and project management.

Session bookkeeping (names, tombstones, utility tracking, remaps) has been
extracted to ``session_store.py``.  This module retains path constants,
kanban config, project getter/setter, directory helpers, project display-name
persistence, and format utilities.
"""

import json
import sys
import time
from pathlib import Path

# ---------------------------------------------------------------------------
# Path constants
# ---------------------------------------------------------------------------

import os as _os

from shared.paths import encode_cwd as _common_encode_cwd  # noqa: E402
from shared.paths import resolve_sessions_dir as _resolve_sessions_dir  # noqa: E402
from shared.paths import resolve_encoded_segments as _resolve_encoded_segments  # noqa: E402

_CLAUDE_PROJECTS = Path.home() / ".claude" / "projects"
_active_project: str = ""   # encoded dir name; empty = auto-detect
_VIBENODE_DIR = Path(__file__).resolve().parents[2]  # always the VibeNode repo

# Utility sessions (title gen, AI planner) use this cwd so their JSONL files
# land in a separate project directory, never polluting the user's project.
_SYSTEM_UTILITY_CWD = str(Path.home() / ".claude" / "_system")
_SYSTEM_UTILITY_MAX_AGE = 86400  # 24 hours


def _cleanup_system_sessions() -> None:
    """Delete utility session JSONL files older than 24 hours."""
    import time as _time
    # The encoded project dir for _SYSTEM_UTILITY_CWD
    encoded = _encode_cwd(_SYSTEM_UTILITY_CWD)
    sys_dir = _CLAUDE_PROJECTS / encoded
    if not sys_dir.is_dir():
        return
    now = _time.time()
    for f in sys_dir.glob("*.jsonl"):
        try:
            if now - f.stat().st_mtime > _SYSTEM_UTILITY_MAX_AGE:
                f.unlink()
        except Exception:
            pass


def _is_aititle_only_orphan(path) -> bool:
    """Return True when *path* is a JSONL whose only records are metadata.

    The Claude CLI eagerly writes ``{"type":"ai-title", ...}`` to the
    project JSONL when it auto-generates a session title.  It may also
    write ``{"type":"file-history-snapshot", ...}`` records during session
    bootstrap (tracking files in the cwd before the first user turn).  If
    the conversation then fails to land on disk under that same filename —
    e.g. the user closes the tab before typing, the CLI subprocess dies
    mid-write and silently recreates the file after `api_delete` unlinked
    it, or the SDK remaps the session to a different on-disk ID — the
    user is left with a stub file containing only an ``ai-title`` record
    and (optionally) file-history-snapshot records.  ``src/web/sessions.py``
    doesn't recognise these as conversation types, so the chat surfaces in
    the sidebar with the bare UUID as its display name.

    These orphans are safe to delete: they have no user/assistant turns
    and are not reachable from any live session (active sessions append
    user/assistant records as soon as the first turn flushes).

    Scan bounded to 100 KB.  Real sessions with even one user/assistant
    turn easily exceed this in practice.  The largest stub-with-snapshots
    observed in the wild was 73 KB (the file-history-snapshot machinery
    can attach dozens of records before the first turn).  Files larger
    than the cap return False without scanning so the per-request
    ``all_sessions()`` filter stays cheap on real sidebar contents.

    To declare an orphan we require ``ai-title`` to be present somewhere
    in the file.  A pure file-history-snapshot file (no title) is left
    alone — the function specifically targets the CLI's title-eager
    leak path; it is not a generic "delete any file without messages"
    sweeper.  Malformed lines also cause us to bail out (return False)
    because we can't be sure what they contain.
    """
    import json as _json
    try:
        if path.stat().st_size > 100_000:
            return False
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            lines = [ln.strip() for ln in fh.readlines() if ln.strip()]
    except Exception:
        return False
    if not lines:
        return False
    saw_ai_title = False
    for line in lines:
        try:
            obj = _json.loads(line)
        except Exception:
            return False  # malformed line — be conservative, don't auto-delete
        t = obj.get("type")
        if t == "ai-title":
            saw_ai_title = True
        elif t == "file-history-snapshot":
            continue
        else:
            # Any user/assistant/summary/tool_*/etc. record => real session
            return False
    return saw_ai_title


def _cleanup_aititle_orphans() -> int:
    """Delete ai-title-only orphan JSONL files across every project directory.

    Run at startup (see ``src/web/__init__.py``) to keep the project directories
    free of these zero-message stubs.  Returns the count of files removed
    for logging.

    Skips the encoded ``_SYSTEM_UTILITY_CWD`` project — those files are
    legitimate title-generation transcripts and are pruned by their own
    age-based sweep above.
    """
    if not _CLAUDE_PROJECTS.is_dir():
        return 0
    sys_encoded = _encode_cwd(_SYSTEM_UTILITY_CWD)
    removed = 0
    for d in _CLAUDE_PROJECTS.iterdir():
        if not d.is_dir():
            continue
        if d.name == sys_encoded or d.name.startswith("subagents") or d.name.startswith("_"):
            continue
        for f in d.glob("*.jsonl"):
            if _is_aititle_only_orphan(f):
                try:
                    f.unlink()
                    removed += 1
                except Exception:
                    pass
    return removed
# ---------------------------------------------------------------------------
# Kanban config store: lives in src/shared/config.py (shared with the Session
# Engine, which must not import this package).  PERF-CRITICAL #11 (the 10s
# cache + invalidation on save) is implemented THERE; do not re-implement it
# here.  The module-level state (``_KANBAN_CONFIG_FILE`` and the cache fields)
# is forwarded, reads and writes, so ``app.config._KANBAN_CONFIG_FILE = x``,
# ``app.config._kanban_config_cache = None`` and monkeypatching either still
# act on the one real cache.
# ---------------------------------------------------------------------------
from shared import config as _common_config  # noqa: E402
from shared.config import (  # noqa: E402, F401
    get_kanban_config,
    save_kanban_config,
    _kanban_config_defaults,
)

_FORWARDED_TO_COMMON_CONFIG = frozenset({
    "_KANBAN_CONFIG_FILE",
    "_kanban_config_cache",
    "_kanban_config_cache_time",
    "_KANBAN_CONFIG_CACHE_TTL",
})


def _forwarded(name):
    def _get(self):
        return getattr(_common_config, name)

    def _set(self, value):
        setattr(_common_config, name, value)

    def _del(self):
        raise AttributeError(f"{name} is forwarded to shared.config and cannot be deleted")

    return property(_get, _set, _del)


# Each forwarded name is a data descriptor (a property) on the module's class,
# not a module-level __getattr__.  pytest 9.2's monkeypatch reads the old value
# from the module __dict__ unless a data descriptor sits in the way; with only
# __getattr__ it found nothing, "restored" by deleting, and every test that
# monkeypatched _KANBAN_CONFIG_FILE errored at teardown (180 tests on CI).
_ForwardingConfigModule = type(
    "_ForwardingConfigModule",
    (type(sys),),
    {name: _forwarded(name) for name in _FORWARDED_TO_COMMON_CONFIG},
)

sys.modules[__name__].__class__ = _ForwardingConfigModule


# ---------------------------------------------------------------------------
# Active project getter / setter
# ---------------------------------------------------------------------------

PROJECT_HEADER = "X-VN-Project"


def request_project() -> str:
    """The project THIS request is about, when the page that sent it says so.

    The server keeps one current project for every open page.  A page on one
    device therefore followed whatever another device picked last: a save, a
    rewind or a new session asked for on the computer landed in the project
    the tablet had just opened.  Each page names its own project on every
    request (the ``X-VN-Project`` header, set in ``static/js/utils.js``); a
    request that names one is answered for that project, and the shared value
    is neither read nor moved.  A value that is not an existing project's
    encoded folder name is ignored, and so is anything outside a request."""
    try:
        from flask import has_request_context, request
        if not has_request_context():
            return ""
        from urllib.parse import unquote
        p = unquote(request.headers.get(PROJECT_HEADER) or "").strip()
    except Exception:
        return ""
    if not p or "/" in p or "\\" in p or ".." in p or len(p) > 255:
        return ""
    try:
        return p if (_CLAUDE_PROJECTS / p).is_dir() else ""
    except OSError:
        return ""


def get_active_project() -> str:
    """The project to act on: the one this request names, else the shared one."""
    return request_project() or _active_project


def get_shared_project() -> str:
    """The one project every page shares, whatever the current request names.
    Only for code that maintains that shared value itself."""
    return _active_project


def set_active_project(value: str) -> None:
    global _active_project
    old = _active_project
    _active_project = value
    if old != value:
        # Every switch is recorded with who asked for it (logs/project_switches.log).
        try:
            from .project_switch_log import server_switch
            server_switch(old, value)
        except Exception:
            pass


def resolve_project_alias(project_id: str) -> str:
    """Map a local-path-derived project_id to a remote one for kanban use only.

    VibeNode keys all kanban tasks by ``project_id``, which ``_encode_cwd()``
    derives from the absolute filesystem path of the project folder. That's
    fine for single-machine use but breaks shared Supabase boards: two users
    on Windows + Linux pointing at the same DB end up in different silos
    because their absolute paths differ.

    This function checks ``kanban_config.json["project_id_aliases"]`` for an
    entry whose key matches ``project_id`` and returns the aliased value;
    otherwise returns ``project_id`` unchanged. Only kanban routes call this
    — sessions, git, file paths still use the real local-derived id, since
    those legitimately depend on the actual folder on this machine.

    Example kanban_config.json fragment::

        {
          "project_id_aliases": {
            "-home-me-code-VibeNode": "C--Users-other-Documents-VibeNode"
          }
        }
    """
    if not project_id:
        return project_id
    aliases = (get_kanban_config().get("project_id_aliases") or {})
    return aliases.get(project_id, project_id)


# ---------------------------------------------------------------------------
# Directory helpers
# ---------------------------------------------------------------------------

def _sessions_dir(project: str = "") -> Path:
    """Return a project's session directory, auto-detecting if needed.

    When *project* is provided (encoded dir name), use it directly.
    Otherwise fall back to the global ``_active_project``, then auto-detect.
    See ``shared.paths.resolve_sessions_dir`` for the priority order; this
    passes THIS module's globals so tests that monkeypatch
    ``_CLAUDE_PROJECTS`` / ``_active_project`` keep working.

    IMPORTANT: This function never mutates ``_active_project``.
    """
    return _resolve_sessions_dir(project, get_active_project(), _CLAUDE_PROJECTS, _VIBENODE_DIR)



# The encoding lives in src/shared/paths.py (the Session Engine needs it too and
# must not import this package).  Do NOT remove its ``.replace('.', '-')``.
_encode_cwd = _common_encode_cwd


def cwd_matches_active_project(cwd: str, project: str = "") -> bool:
    """Return True if *cwd* belongs to the currently active project.

    The active project directory name is the encoded form of the project
    path.  We encode *cwd* the same way and do a case-insensitive compare.

    When *project* is provided, use it instead of the global.
    """
    active = project or get_active_project()
    if not active:
        return True  # no project context → don't filter anything
    return _encode_cwd(cwd).lower() == active.lower()


def transcript_elsewhere(sid: str, project: str) -> bool:
    """True when *sid*'s transcript is filed in another project and not in
    *project*.  A running session keeps the folder it started in, but its
    conversation can be moved to another project (a sub-project made for it);
    it then belongs where the transcript is, not where its folder points.
    Costs one stat for a session filed here; only a live session with no
    transcript here walks the project folders."""
    if not sid or not project or "/" in sid or "\\" in sid:
        return False
    try:
        if (_CLAUDE_PROJECTS / project / f"{sid}.jsonl").is_file():
            return False
        for d in _CLAUDE_PROJECTS.iterdir():
            if d.name.lower() != project.lower() and (d / f"{sid}.jsonl").is_file():
                return True
    except OSError:
        pass
    return False


def state_in_project(state: dict, project: str = "") -> bool:
    """Whether a live session's engine state belongs to *project*: its folder
    encodes to the project AND its transcript is not filed in another one.
    Every place that files live sessions by project goes through this, so a
    moved session is never listed or counted in the project it left."""
    project = project or get_active_project()
    cwd = (state or {}).get("cwd", "")
    if cwd and not cwd_matches_active_project(cwd, project=project):
        return False
    return not transcript_elsewhere((state or {}).get("session_id", ""), project)


def _decode_project(encoded: str) -> str:
    """Convert encoded project name back to filesystem path.
    Handles ambiguity where '-' could be '/' or '_' or '-' in the original."""

    # ---- Windows-style encoding: contains "--" for drive letter (e.g. "C--Users-foo") ----
    if "--" in encoded:
        drive, rest = encoded.split("--", 1)
        simple = drive + ":/" + rest.replace("-", "/")
        if Path(simple).is_dir():
            return simple
        # Rebuild path segment by segment, checking which variant exists
        parts = rest.split("-")
        path = drive + ":/"
        i = 0
        while i < len(parts):
            found = False
            for lookahead in range(min(4, len(parts) - i), 0, -1):
                for sep in ['_', '-', '/']:
                    candidate = sep.join(parts[i:i+lookahead])
                    test_path = path + candidate
                    if Path(test_path).is_dir():
                        path = test_path + "/"
                        i += lookahead
                        found = True
                        break
                if found:
                    break
            if not found:
                path += parts[i] + "/"
                i += 1
        result = path.rstrip("/")
        if Path(result).is_dir():
            return result
        resolved = _resolve_encoded_segments(drive + ":/", parts)
        if resolved:
            return resolved
    elif sys.platform != "win32":
        # ---- Unix-style encoding: no drive letter, starts with "-" (e.g. "-home-user-proj") ----
        # Try simple reconstruction: replace all dashes with "/"
        simple = "/" + encoded.lstrip("-").replace("-", "/")
        if Path(simple).is_dir():
            return simple
        # Rebuild segment by segment with ambiguity resolution
        parts = encoded.lstrip("-").split("-")
        path = "/"
        i = 0
        while i < len(parts):
            found = False
            for lookahead in range(min(4, len(parts) - i), 0, -1):
                for sep in ['_', '-', '/']:
                    candidate = sep.join(parts[i:i+lookahead])
                    test_path = path + candidate
                    if Path(test_path).is_dir():
                        path = test_path + "/"
                        i += lookahead
                        found = True
                        break
                if found:
                    break
            if not found:
                path += parts[i] + "/"
                i += 1
        result = path.rstrip("/")
        if Path(result).is_dir():
            return result
        resolved = _resolve_encoded_segments("/", parts)
        if resolved:
            return resolved
    else:
        # Windows but no "--" — return as-is
        return encoded

    # Final validation: if the reconstructed path isn't a real directory,
    # fall back to scanning common directories for a matching encoded name
    _fallback_scan_dirs = [Path.home() / "Documents"]
    if sys.platform == "darwin":
        _fallback_scan_dirs.append(Path.home() / "Developer")
    elif sys.platform != "win32":
        for name in ("projects", "src", "code", "dev", "repos"):
            _fallback_scan_dirs.append(Path.home() / name)

    for scan_dir in _fallback_scan_dirs:
        if not scan_dir.is_dir():
            continue
        try:
            for child in scan_dir.iterdir():
                if not child.is_dir():
                    continue
                enc = _encode_cwd(str(child))
                if enc == encoded:
                    return str(child)
                # The encoding maps each character on its own, so a folder
                # inside ``child`` encodes to ``enc + "-" + ...``: only a child
                # whose code starts ``encoded`` can hold the match.  Skipping
                # the rest spared ~440 stat calls per unresolvable project on
                # every /api/projects (it decodes each project in turn).
                if not encoded.startswith(enc + "-"):
                    continue
                try:
                    for sub in child.iterdir():
                        if not sub.is_dir():
                            continue
                        enc2 = _encode_cwd(str(sub))
                        if enc2 == encoded:
                            return str(sub)
                except (PermissionError, OSError):
                    continue
        except (PermissionError, OSError):
            pass
    return result if '--' in encoded or sys.platform != "win32" else encoded


# ---------------------------------------------------------------------------
# Project display-name store (separate from session names)
# ---------------------------------------------------------------------------

_PROJECT_NAMES_FILE = _CLAUDE_PROJECTS / "_project_names.json"


def _load_project_names() -> dict:
    try:
        return json.loads(_PROJECT_NAMES_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_project_names(names: dict):
    _PROJECT_NAMES_FILE.write_text(json.dumps(names, indent=2), encoding="utf-8")


# ---------------------------------------------------------------------------
# Caches
# ---------------------------------------------------------------------------

_summary_cache: dict = {}  # key: (path_str, mtime, size) -> summary dict
# path_str -> the key currently held in _summary_cache for that path.  Every
# turn changes a transcript's (mtime, size), so without this index each turn
# left the previous key behind for the life of the process (only delete /
# rename evicted).  ``load_session_summary`` pops the indexed key before it
# stores a new one.  Code that evicts keys directly (delete, move, admin
# scrub, tests calling ``_summary_cache.clear()``) may leave a dangling index
# entry; that is harmless because the pop is ``pop(key, None)``.
_summary_cache_index: dict = {}


# ---------------------------------------------------------------------------
# Utilities
# ---------------------------------------------------------------------------

def _format_size(file_bytes: int) -> str:
    if file_bytes < 1024:
        return f"{file_bytes} B"
    elif file_bytes < 1024 * 1024:
        return f"{file_bytes / 1024:.0f} KB"
    return f"{file_bytes / (1024*1024):.0f} MB"


# ---------------------------------------------------------------------------
# Backwards-compatible re-exports from session_store
# ---------------------------------------------------------------------------
# These were originally defined here and are imported by many modules.
# Re-export from session_store so existing ``from .config import X``
# statements continue to work without modification.

from .session_store import (  # noqa: E402, F401
    _names_file,
    _load_names,
    _save_name,
    _delete_name,
    _remap_name,
    _load_names_cached,
    _load_tombstones,
    _save_tombstones,
    _prune_tombstones,
    _mark_deleted,
    _mark_deleted_bulk,
    _get_deleted_ids,
    _unmark_deleted,
    move_to_trash,
    move_session,
    list_trash,
    restore_from_trash,
    purge_from_trash,
    _mark_utility,
    _get_utility_ids,
    _mark_remapped,
    _get_remapped_ids,
    _load_remaps_cached,
    _resolve_remapped_id,
    _load_remaps,
    _record_session_access,
    _load_session_access_cached,
)
