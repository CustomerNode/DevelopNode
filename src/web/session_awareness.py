"""
Cross-session awareness for system prompt injection.

Builds a lightweight context block (~300-400 tokens) listing all other
active sessions in the same project, their status, duration, and recently
edited files.  Injected into every session's system prompt at start so
Claude knows what else is running and can avoid file conflicts.

Gated by the ``cross_session_awareness`` preference in kanban_config.json.
"""

import os
import threading
import time

from .config import state_in_project, _encode_cwd

# ---------------------------------------------------------------------------
# Caps
# ---------------------------------------------------------------------------

_MAX_SESSIONS = 12
_MAX_FILES_PER_SESSION = 3

# PERF-CRITICAL: get_all_states() cache with 2s TTL — do NOT remove or bypass. See CLAUDE.md #10.
#
# Why: build_cross_session_context() is called on every
# session start.  It calls daemon_client.get_all_states() which is a blocking
# TCP IPC round-trip — the Flask-SocketIO worker thread is blocked via
# event.wait(timeout=30) until the daemon responds.  With 5-10 concurrent
# sessions starting, each triggers its own round-trip, serializing all session
# state each time (20-100ms per call under load).  The 2-second cache eliminates
# repeated IPC during burst session starts.  Staleness is negligible — this data
# is advisory (injected into system prompts once at session creation) and sessions
# run for minutes/hours.  The IPC call runs OUTSIDE the lock so cache-hit threads
# are never blocked by a concurrent cache-miss thread doing the actual IPC.
# ---------------------------------------------------------------------------
# get_all_states() cache — avoids blocking IPC round-trip on every call
# ---------------------------------------------------------------------------

_states_cache: list | None = None
_states_cache_time: float = 0.0
_states_cache_lock = threading.Lock()
_STATES_CACHE_TTL = 2.0  # seconds


def _get_all_states_cached(daemon_client) -> list:
    """Return cached result of daemon_client.get_all_states().

    The cache has a 2-second TTL.  Cross-session awareness is advisory
    data injected once at session creation, so brief staleness is fine.
    """
    global _states_cache, _states_cache_time
    now = time.monotonic()
    with _states_cache_lock:
        if _states_cache is not None and (now - _states_cache_time) < _STATES_CACHE_TTL:
            return _states_cache
    # Cache miss — do the IPC call outside the lock to avoid blocking
    # other threads that could serve a cache hit.
    result = daemon_client.get_all_states()
    with _states_cache_lock:
        _states_cache = result
        _states_cache_time = time.monotonic()
    return result

# ---------------------------------------------------------------------------
# Template
# ---------------------------------------------------------------------------

_CROSS_SESSION_TEMPLATE = """## Other Active Sessions in This Project

The following sessions were active in the same project when your session
started.  This list is a snapshot and does not update: a session shown as
working may have stopped since.

{session_lines}

### Multi-Session Conflict Guidance

Multiple sessions may be working in this project.  Follow these rules:

1. **Before editing a file that another session has recently touched**
   (listed above), re-read it first so you are working from the latest
   version on disk.

2. **If you hit unexpected errors** (import failures, missing functions,
   changed signatures) in files another session is editing right now,
   **do not fight it.**  Work on other parts of your task first, then come
   back to it.

3. **Another session is never a reason to leave your task unfinished.**
   Before you hold back, check that the other session is still working:
   when did the files it touched last change?  Nothing in the last 5
   minutes means it has stopped, and the work is yours: finish it, matching
   the direction of its changes (read its diff), and check it.  Only while
   it is still editing those files do you wait or work elsewhere; if you
   end your turn then, say in "tried" what you saw and when.  Smart
   termination sends back a card that leaves work to a session that has
   stopped.

4. **Keep edits surgical** on any file another session may also be
   touching.  Small, targeted changes are far less likely to collide than
   large rewrites.

5. **Do not attempt to coordinate with or send messages to other sessions.**
   Just be aware of them, check whether they are still working before you
   defer to them, and tell the user how you handled any overlap.

6. **You may read another session's status and latest summary**, and
   nothing more, so the user does not have to carry them to you:
   `{read_command} show "<its name>"` (`list` shows every session).  Its
   summary is its own account: check what you rely on."""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _format_duration(created_ts: float) -> str:
    """Return a human-readable duration since *created_ts*."""
    if not created_ts:
        return "unknown"
    try:
        delta = time.time() - created_ts
        minutes = int(delta / 60)
        if minutes < 1:
            return "<1m"
        if minutes < 60:
            return f"{minutes}m"
        hours = minutes // 60
        remaining = minutes % 60
        if remaining:
            return f"{hours}h{remaining}m"
        return f"{hours}h"
    except Exception:
        return "unknown"


def _basenames(file_paths: list, limit: int = _MAX_FILES_PER_SESSION) -> str:
    """Return a comma-separated list of unique basenames from *file_paths*."""
    if not file_paths:
        return "(no file edits yet)"
    seen = []
    for fp in reversed(file_paths):  # most recent last in the list
        name = os.path.basename(fp)
        if name and name not in seen:
            seen.append(name)
        if len(seen) >= limit:
            break
    return ", ".join(seen) if seen else "(no file edits yet)"


def _read_command() -> str:
    """The command that reads another session (shared/session_read_note.py),
    with full paths.  Never fails the note: without it the rule still says
    what is allowed."""
    try:
        from shared.session_read_note import command
        return command()
    except Exception:
        return "scripts/session_read.py"


# ---------------------------------------------------------------------------
# Builder
# ---------------------------------------------------------------------------

def build_cross_session_context(
    daemon_client,
    project: str,
    current_session_id: str,
) -> str | None:
    """Build a cross-session awareness block for the system prompt.

    Returns ``None`` when there are no other active sessions in the
    project (avoids injecting empty noise).

    Args:
        daemon_client: Object with a ``get_all_states()`` method that
            returns a list of session state dicts (the daemon's
            ``SessionManager`` or the web server's ``DaemonClient``).
        project: Encoded project string (from ``_encode_cwd``).
        current_session_id: Session ID to exclude from the listing.

    Returns:
        Formatted context string ready for system prompt injection, or
        ``None`` if there are no other qualifying sessions.
    """
    try:
        all_states = _get_all_states_cached(daemon_client)
    except Exception:
        return None

    if not all_states:
        return None

    # Active states we care about
    active_states = {"working", "idle", "waiting"}

    lines = []
    for state in all_states:
        sid = state.get("session_id", "")

        # Skip self
        if sid == current_session_id:
            continue

        # Skip utility sessions (planner, title generation, etc.)
        stype = state.get("session_type", "")
        if stype in ("planner", "title"):
            continue

        # Skip non-active sessions
        if state.get("state", "") not in active_states:
            continue

        # Skip sessions from other projects
        if not state_in_project(state, project):
            continue

        # Build the line
        name = state.get("name", "").strip()
        display = f'"{name}"' if name else "(unnamed)"
        status = state.get("state", "unknown")
        duration = _format_duration(state.get("created_ts", 0))
        files = _basenames(state.get("tracked_files", []))

        lines.append(f"- {display} [{status}, {duration}] \u2014 recent files: {files}")

        if len(lines) >= _MAX_SESSIONS:
            break

    if not lines:
        return None

    session_lines = "\n".join(lines)

    # Check how many were truncated
    total_active = len(lines)
    if total_active >= _MAX_SESSIONS:
        remaining = sum(
            1 for s in all_states
            if s.get("session_id") != current_session_id
            and s.get("session_type", "") not in ("planner", "title")
            and s.get("state", "") in active_states
        ) - _MAX_SESSIONS
        if remaining > 0:
            session_lines += f"\n(+{remaining} more)"

    return _CROSS_SESSION_TEMPLATE.format(session_lines=session_lines, read_command=_read_command())
