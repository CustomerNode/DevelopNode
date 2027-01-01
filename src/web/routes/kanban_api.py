"""
Kanban board REST API -- task CRUD, status transitions, session linking,
column configuration, and issue tracking.

Performance notes (Supabase)
----------------------------
Every Supabase call is an HTTPS round-trip (~50-150ms).  The board and
drill-down endpoints are optimized to minimize these:

1. **ensure_project_columns** is cached in-memory after the first call
   (_ensured_projects set in defaults.py).  Cost: 0ms after first request.

2. **get_board** fetches columns + all tasks in 2 queries.  Depth is
   computed in Python from the flat task list (see _compute_depths in
   supabase_backend.py) — the old code walked the parent chain per-row
   which caused 60-80 extra queries for ~30 tasks.

3. **_build_recursive_counts** computes children counts and session
   counts from the already-fetched task list + one batch session query.
   The old code did recursive per-task get_children + get_task_sessions
   calls (N+1 pattern).

4. **Tags are merged into the board response** so the frontend doesn't
   need a second fetch to /api/kanban/tags.

5. **Task detail (drill-down)** reuses get_board to fetch all tasks in
   one shot, then filters/enriches in Python.  The old code did per-child
   get_children + recursive _count_descendant_sessions calls.

6. **Task move** emits only kanban_task_moved (not kanban_task_updated
   too), avoiding a double board refresh on the frontend.

Rule of thumb: never call repo.get_children / repo.get_task_sessions /
repo.get_ancestors in a loop.  Fetch all tasks once, compute in Python.
"""

import logging
import threading
import os
import subprocess
import uuid as uuid_mod
from datetime import datetime, timezone

from flask import Blueprint, current_app, jsonify, request

from ..config import get_active_project
from ..db import create_repository, reset_repository
from ..db.repository import Task, TaskStatus
from ..kanban.state_machine import transition_task, handle_session_start, handle_session_complete
from ..kanban.defaults import ensure_project_columns, invalidate_ensured_cache
from ..kanban.context_builder import build_task_context
from ..kanban.ai_planner import plan_subtasks, apply_plan, run_planner

bp = Blueprint('kanban_api', __name__)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _get_repo():
    """Create and return a KanbanRepository for the current request."""
    return create_repository()


def _count_descendant_sessions(repo, task_id):
    """Count all sessions linked to a task and all its descendants."""
    count = len(repo.get_task_sessions(task_id))
    for child in repo.get_children(task_id):
        count += _count_descendant_sessions(repo, child.id)
    return count


def _build_recursive_counts(all_tasks, repo):
    """Build children counts and session counts from already-fetched task list.

    Returns (child_counts, session_counts) dicts keyed by task_id.
    child_counts[id] = (total_children, completed_children) — recursive
    session_counts[id] = total_sessions — recursive (direct only for now)

    Does all computation in Python from the flat task list + one batch
    session query instead of N+1 recursive DB calls.
    """
    # Build parent -> children index
    children_by_parent = {}
    for t in all_tasks:
        pid = t.parent_id
        if pid:
            children_by_parent.setdefault(pid, []).append(t)

    # Batch-fetch session counts for ALL tasks in one query
    all_ids = [t.id for t in all_tasks]
    if hasattr(repo, 'get_session_counts_batch') and all_ids:
        direct_sessions = repo.get_session_counts_batch(all_ids)
    else:
        direct_sessions = {}

    # Recursive count caches
    _child_cache = {}
    _session_cache = {}

    def _recurse_children(tid):
        if tid in _child_cache:
            return _child_cache[tid]
        kids = children_by_parent.get(tid, [])
        total = len(kids)
        done = sum(1 for c in kids if c.status.value == 'complete')
        for c in kids:
            sub_total, sub_done = _recurse_children(c.id)
            total += sub_total
            done += sub_done
        _child_cache[tid] = (total, done)
        return (total, done)

    def _recurse_sessions(tid):
        if tid in _session_cache:
            return _session_cache[tid]
        count = direct_sessions.get(tid, 0)
        for c in children_by_parent.get(tid, []):
            count += _recurse_sessions(c.id)
        _session_cache[tid] = count
        return count

    child_counts = {}
    session_counts = {}
    for t in all_tasks:
        child_counts[t.id] = _recurse_children(t.id)
        session_counts[t.id] = _recurse_sessions(t.id)

    return child_counts, session_counts


def _get_project_id():
    """Return the active project identifier, alias-resolved for shared boards.

    See ``app.config.resolve_project_alias`` for why this layer exists — it
    lets two users on different machines (different absolute paths, hence
    different encoded project_ids) point at the same Supabase board and see
    the same tasks. Only the kanban code path goes through this remap; the
    sessions / git / file APIs still use the real local-derived id.
    """
    from ..config import resolve_project_alias
    return resolve_project_alias(_requested_project() or get_active_project())


def _requested_project() -> str:
    """The ``?project=`` a request names, when it is a plausible encoded
    project name, else "".

    The server keeps ONE active project for every open tab, so a tab on
    project A and another on project B kept switching it, and a board request
    that named no project read whichever tab spoke last: the homepage
    Workflow tile could show another project's tasks. A caller that
    knows its project passes it; anything else keeps the old behaviour.
    Encoded names never contain path separators or ``..``.
    """
    try:
        p = (request.args.get("project") or "").strip()
    except RuntimeError:          # no request context
        return ""
    if not p or "/" in p or "\\" in p or ".." in p or len(p) > 255:
        return ""
    return p


def _emit(event, data):
    """Emit a SocketIO event if socketio is available."""
    try:
        from .. import socketio
        # Serialize dataclass objects to dicts for SocketIO
        if hasattr(data, 'to_dict'):
            data = data.to_dict()
        socketio.emit(event, data)
    except Exception:
        pass  # SocketIO not available -- skip


def _task_response(task):
    """Convert a Task dataclass to a JSON-safe dict."""
    if task is None:
        return None
    if hasattr(task, 'to_dict'):
        return task.to_dict()
    return task


def _unconfirmed_completes(board, all_tasks) -> dict:
    """task id -> ``session`` or ``unknown``: the Complete tasks some other
    task waits on whose Complete the person has not given (a session gave
    it, or nothing recorded who did).  Confirming one is what releases the
    work waiting on it, so only those carry the Confirm button.  Empty when
    the board has no waits or its record cannot be read."""
    try:
        from .. import task_waits
        data = task_waits.load(board)
        if not data["waits"]:
            return {}
        waited_on = {u for ups in data["waits"].values() for u in ups}
        out = {}
        for t in all_tasks:
            status = t.status.value if hasattr(t.status, "value") else str(t.status)
            if t.id in waited_on and status == task_waits.COMPLETE and not t.parent_id:
                rec = data["given"].get(t.id)
                if not rec or rec.get("by") != "person":
                    out[t.id] = "session" if rec else "unknown"
        return out
    except Exception:
        logging.getLogger(__name__).debug("task waits: unconfirmed lookup failed", exc_info=True)
        return {}


def _board_and_folder(task=None):
    """The board a task is on (its own record says) and the encoded folder
    that board's sessions run in, when this request names that project."""
    board = getattr(task, "project_id", "") or _get_project_id()
    try:
        from ..config import resolve_project_alias
        from .sessions_api import _listing_project
        folder = _listing_project(_requested_project())
        if resolve_project_alias(folder) != board:
            folder = ""
    except Exception:
        folder = ""
    return board, folder


def _complete_by() -> str:
    """Who a Complete given through this request is recorded as.

    ``person`` only when the app's own page sent it (``person_only``): the
    owner, a same-site Origin and the page's header.  Anything else is still
    made, and recorded as a session's, which meets no wait and releases
    nothing until the person confirms on the page.  So no caller of the board
    is refused; only the attribution differs."""
    from ..person_only import COMPLETE, from_the_page
    return "person" if from_the_page(COMPLETE) else "session"


def _after_status(repo, task, new_status, by):
    """Tasks that wait on tasks (src/web/task_waits.py): record who gave a
    Complete, then start what it released.  *by* is ``_complete_by()`` for
    the routes the board's own buttons use and ``session`` for the AI status
    route.  Never fails the route that moved the task."""
    try:
        from .. import task_autostart
        board, folder = _board_and_folder(task)
        status = new_status.value if hasattr(new_status, "value") else str(new_status)
        task_autostart.status_changed(current_app._get_current_object(), repo, board, folder,
                                      getattr(task, "id", ""), status, by)
    except Exception:
        logging.getLogger(__name__).debug("task waits: the status hook failed", exc_info=True)


def _build_task_tree_summary(repo, project_id, max_depth=4):
    """Build a compact text summary of the current task tree.

    Returns a string like:
      - [not_started] Build login page (3 subtasks)
        - [done] Create login form HTML
        - [in_progress] Add authentication logic
        - [not_started] Write login tests

    Keeps output under ~2000 chars to stay within token budget.
    """
    board = repo.get_board(project_id)
    tasks_by_status = board.get("tasks", {})

    # Flatten all tasks and index by id / parent_id
    all_tasks = []
    for v in (tasks_by_status.values() if isinstance(tasks_by_status, dict) else []):
        all_tasks.extend(v)

    if not all_tasks:
        return ""

    by_parent = {}
    by_id = {}
    for t in all_tasks:
        by_id[t.id] = t
        pid = t.parent_id or "__root__"
        by_parent.setdefault(pid, []).append(t)

    lines = []
    char_count = 0
    truncated = False

    def _walk(parent_id, depth):
        nonlocal char_count, truncated
        if depth > max_depth or truncated:
            return
        children = by_parent.get(parent_id, [])
        # Sort by position if available
        children.sort(key=lambda t: getattr(t, 'position', 0) or 0)
        for t in children:
            status = t.status.value if hasattr(t.status, 'value') else str(t.status)
            child_count = len(by_parent.get(t.id, []))
            suffix = f" ({child_count} subtasks)" if child_count else ""
            indent = "  " * depth
            line = f"{indent}- [{status}] {t.title}{suffix}"
            if char_count + len(line) > 2000:
                lines.append(f"{indent}  ... (truncated)")
                truncated = True
                return
            lines.append(line)
            char_count += len(line)
            _walk(t.id, depth + 1)

    _walk("__root__", 0)

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Board
# ---------------------------------------------------------------------------

@bp.route("/api/kanban/board")
def get_board():
    """Get full board state: columns + paginated tasks for current project.

    Query params:
        page      – 1-based page number (default 1)
        page_size – tasks per column per page (default 50)
        tags      – comma-separated tag filter
        parent_id – scope to a parent task's children
    """
    try:
        import time as _t, logging as _lg
        _bt = [_t.perf_counter()]
        repo = _get_repo()
        project_id = _get_project_id()
        ensure_project_columns(repo, project_id)
        _bt.append(_t.perf_counter())  # [1] after ensure_cols

        # Pagination params
        page = max(1, int(request.args.get("page", 1)))
        page_size = max(1, int(request.args.get("page_size", 50)))

        # Tag filter
        tags_param = request.args.get("tags", "").strip()
        active_tag_filter = [t.strip() for t in tags_param.split(",") if t.strip()] if tags_param else []

        # Support scoped view: ?parent_id=X shows only that parent's children
        scope_parent_id = request.args.get("parent_id", "").strip() or None

        board = repo.get_board(project_id)
        _bt.append(_t.perf_counter())  # [2] after get_board
        columns = board.get("columns", [])
        tasks = board.get("tasks", {})

        # Collect ALL tasks (flat) for recursive count computation
        all_tasks_flat = []
        for v in (tasks.values() if isinstance(tasks, dict) else []):
            all_tasks_flat.extend(v)

        # Build recursive counts in Python from the flat list + one batch
        # session query — replaces the old N+1 _count_descendant_sessions.
        child_counts, session_counts = _build_recursive_counts(all_tasks_flat, repo)
        _bt.append(_t.perf_counter())  # [3] after counts

        # Filter to the requested level — no extra DB queries needed,
        # all_tasks_flat already has every task in the project.
        if scope_parent_id:
            # Drill-down: show direct children of the scoped parent
            filtered = {}
            for k, v in (tasks.items() if isinstance(tasks, dict) else []):
                filtered[k] = [t for t in v if t.parent_id == scope_parent_id]
            tasks = filtered
        else:
            # Default: show only root tasks (no parent)
            filtered = {}
            for k, v in (tasks.items() if isinstance(tasks, dict) else []):
                filtered[k] = [t for t in v if not t.parent_id]
            tasks = filtered

        # Apply tag filter — keep only tasks that have ALL requested tags
        if active_tag_filter:
            filtered = {}
            for k, v in (tasks.items() if isinstance(tasks, dict) else []):
                filtered[k] = [
                    t for t in v
                    if all(
                        tag in (getattr(t, 'tags', None) or [])
                        for tag in active_tag_filter
                    )
                ]
            tasks = filtered

        # A Complete another task waits on, not given by the person, carries
        # a Confirm button on its card (src/web/task_waits.py).
        unconfirmed = _unconfirmed_completes(project_id, all_tasks_flat)

        # Enrich tasks with computed fields + apply per-column pagination
        enriched_flat = []
        column_dicts = []
        for col in columns:
            col_dict = col.to_dict() if hasattr(col, 'to_dict') else dict(col)
            col_tasks = tasks.get(col.status_key, []) if isinstance(tasks, dict) else []
            total_count = len(col_tasks)

            # Paginate per column
            start = (page - 1) * page_size
            end = start + page_size
            page_tasks = col_tasks[start:end]

            col_dict['total_count'] = total_count
            col_dict['page'] = page
            col_dict['has_more'] = end < total_count
            column_dicts.append(col_dict)

            for t in page_tasks:
                td = t.to_dict() if hasattr(t, 'to_dict') else t
                cc = child_counts.get(td['id'], (0, 0))
                td['children_count'] = cc[0]
                td['children_complete'] = cc[1]
                td['session_count'] = session_counts.get(td['id'], 0)
                td['active_sessions'] = 0
                if td['id'] in unconfirmed:
                    td['unconfirmed'] = unconfirmed[td['id']]
                enriched_flat.append(td)

        _bt.append(_t.perf_counter())  # [4] after enrichment
        _lg.getLogger(__name__).info(
            "BOARD ensure=%.0fms board=%.0fms counts=%.0fms enrich=%.0fms TOTAL=%.0fms tasks=%d",
            (_bt[1]-_bt[0])*1000, (_bt[2]-_bt[1])*1000, (_bt[3]-_bt[2])*1000,
            (_bt[4]-_bt[3])*1000, (_bt[4]-_bt[0])*1000, len(all_tasks_flat))
        # Include all tags so the frontend doesn't need a second fetch
        try:
            all_tags = repo.get_all_tags(project_id)
        except Exception:
            all_tags = []

        _timing = {"ensure": int((_bt[1]-_bt[0])*1000), "board": int((_bt[2]-_bt[1])*1000),
                   "counts": int((_bt[3]-_bt[2])*1000), "enrich": int((_bt[4]-_bt[3])*1000),
                   "total": int((_bt[4]-_bt[0])*1000), "tasks": len(all_tasks_flat)}
        return jsonify({
            "columns": column_dicts,
            "tasks": enriched_flat,
            "tags": all_tags,
            "active_tag_filter": active_tag_filter,
            "_timing": _timing,
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/kanban/task-tree-summary")
def task_tree_summary():
    """Return a compact text summary of the full task tree for AI context."""
    try:
        repo = _get_repo()
        project_id = _get_project_id()
        summary = _build_task_tree_summary(repo, project_id)
        return jsonify({"summary": summary})
    except Exception as e:
        return jsonify({"summary": "", "error": str(e)})


@bp.route("/api/kanban/detected-urls")
def detected_urls():
    """Return real URL routes detected from the project's source code."""
    try:
        from ..kanban.ai_planner import detect_verification_urls
        project_dir = request.args.get("cwd", "").strip() or None
        urls = detect_verification_urls(project_dir)
        # Format as a compact list for prompt injection
        lines = [f"  {path}: {desc}" for path, desc in sorted(urls.items())]
        return jsonify({"urls": urls, "formatted": "\n".join(lines)})
    except Exception as e:
        return jsonify({"urls": {}, "formatted": "", "error": str(e)})


# ---------------------------------------------------------------------------
# Task CRUD
# ---------------------------------------------------------------------------

@bp.route("/api/kanban/tasks", methods=["POST"])
def create_task():
    """Create a new task.

    Body: {title, parent_id?, description?, verification_url?, status?}
    """
    try:
        data = request.get_json(silent=True) or {}
        title = data.get("title", "").strip()
        if not title:
            return jsonify({"error": "Title is required"}), 400

        repo = _get_repo()
        project_id = _get_project_id()

        task_id = str(uuid_mod.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        parent_id = data.get("parent_id") or None

        # Compute depth from ancestors (no depth limit)
        depth = 0
        if parent_id:
            ancestors = repo.get_ancestors(parent_id)
            depth = len(ancestors) + 1

        status_str = data.get("status", "not_started")
        status = TaskStatus(status_str)
        insert_position = data.get("insert_position", "bottom")
        if insert_position == "top":
            # Find the current minimum position and place this task before it
            position = repo.get_min_position(project_id, status_str) - 1000
        else:
            position = repo.get_next_position(project_id, status_str)

        task_obj = Task(
            id=task_id,
            project_id=project_id,
            parent_id=parent_id,
            title=title,
            description=data.get("description", ""),
            verification_url=data.get("verification_url", ""),
            status=status,
            position=position,
            depth=depth,
            created_at=now,
            updated_at=now,
        )
        task = repo.create_task(task_obj)

        _emit("kanban_task_created", task)
        return jsonify(_task_response(task))
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/kanban/tasks/<task_id>")
def get_task(task_id):
    """Get a single task with its children and linked sessions."""
    try:
        repo = _get_repo()
        task = repo.get_task(task_id)
        if task is None:
            return jsonify({"error": "Task not found"}), 404

        # Try fast path: batch-fetch all project tasks, compute counts in Python.
        # Falls back to per-task queries if anything goes wrong.
        child_counts = {}
        session_counts = {}
        children_by_parent = {}
        try:
            project_id = _get_project_id()
            board = repo.get_board(project_id)
            all_tasks_flat = []
            for v in board.get("tasks", {}).values():
                all_tasks_flat.extend(v)
            child_counts, session_counts = _build_recursive_counts(all_tasks_flat, repo)
            for t in all_tasks_flat:
                if t.parent_id:
                    children_by_parent.setdefault(t.parent_id, []).append(t)
        except Exception:
            pass  # fall through — children will be fetched individually below

        children = children_by_parent.get(task_id) or repo.get_children(task_id)
        sessions = repo.get_task_sessions(task_id)
        issues = repo.get_open_issues(task_id)
        result = _task_response(task)

        # Enrich children with precomputed counts (no extra queries)
        enriched_children = []
        for c in children:
            cd = _task_response(c)
            cc = child_counts.get(c.id, (0, 0))
            cd['children_count'] = cc[0]
            cd['children_complete'] = cc[1]
            cd['session_count'] = session_counts.get(c.id, 0)
            cd['active_sessions'] = 0
            enriched_children.append(cd)

        # Enrich parent task with precomputed counts
        parent_cc = child_counts.get(task_id, (0, 0))
        result['children_count'] = parent_cc[0]
        result['children_complete'] = parent_cc[1]
        result['session_count'] = session_counts.get(task_id, 0)
        result['active_sessions'] = 0

        result["children"] = enriched_children
        # Enrich sessions with live status from daemon.
        # Display names are resolved client-side from allSessions (same as
        # grid/list/workforce views) so naming is consistent across the app.
        enriched_sessions = []
        active_count = 0
        try:
            from flask import current_app
            sm = getattr(current_app, 'session_manager', None)
            for link in sessions:
                sess_id = link.session_id if hasattr(link, 'session_id') else link
                sess_type = link.session_type if hasattr(link, 'session_type') else 'session'
                sess_info = {'session_id': sess_id, 'status': 'sleeping', 'session_type': sess_type}
                if sm:
                    try:
                        state = sm.get_session_state(sess_id)
                        if state:
                            sess_info['status'] = state
                            if state in ('working', 'idle'):
                                active_count += 1
                    except Exception:
                        pass
                enriched_sessions.append(sess_info)
        except Exception:
            enriched_sessions = [
                {
                    'session_id': (s.session_id if hasattr(s, 'session_id') else s),
                    'status': 'sleeping',
                    'session_type': (s.session_type if hasattr(s, 'session_type') else 'session'),
                }
                for s in sessions
            ]

        result['active_sessions'] = active_count
        result["sessions"] = enriched_sessions
        result["issues"] = [i.to_dict() if hasattr(i, 'to_dict') else i for i in issues]
        # Include tags
        tags = repo.get_task_tags(task_id)
        result["tags"] = [t.tag if hasattr(t, 'tag') else t for t in tags]
        return jsonify(result)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/kanban/tasks/<task_id>", methods=["PATCH"])
def update_task(task_id):
    """Update task fields from request body.

    If 'status' is included in the update, the state machine is used
    to validate and execute the transition.
    """
    try:
        data = request.get_json(silent=True) or {}
        if not data:
            return jsonify({"error": "No update data provided"}), 400

        repo = _get_repo()
        task = repo.get_task(task_id)
        if task is None:
            return jsonify({"error": "Task not found"}), 404

        # If status is changing, use the state machine (force=True for user moves)
        new_status = data.pop("status", None)
        if new_status and new_status != task.status.value:
            task = transition_task(repo, task_id, new_status, force=True)
            _after_status(repo, task, new_status, _complete_by())

        # Update remaining fields (title, description, verification_url, etc.)
        if data:
            data["updated_at"] = datetime.now(timezone.utc).isoformat()
            task = repo.update_task(task_id, **data)

        _emit("kanban_task_updated", task)
        return jsonify(_task_response(task))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/kanban/tasks/<task_id>", methods=["DELETE"])
def delete_task(task_id):
    """Delete a task and all its children (cascade)."""
    try:
        repo = _get_repo()
        gone = repo.get_task(task_id)
        repo.delete_task(task_id)
        if gone is not None:
            try:
                from .. import task_waits
                task_waits.forget(gone.project_id, task_id)
            except Exception:
                pass
        _emit("kanban_board_refresh", {})
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ---------------------------------------------------------------------------
# Status transitions
# ---------------------------------------------------------------------------

@bp.route("/api/kanban/tasks/<task_id>/move", methods=["POST"])
def move_task(task_id):
    """Move a task to a new status column.

    Body: {status}
    Uses the state machine to validate the transition.
    """
    try:
        data = request.get_json(silent=True) or {}
        new_status = data.get("status", "").strip()
        if not new_status:
            return jsonify({"error": "Status is required"}), 400

        force = data.get("force", False)
        old_status = data.get("old_status", "")
        repo = _get_repo()
        updated = transition_task(repo, task_id, new_status, force=force)
        _after_status(repo, updated, new_status, _complete_by())

        # Only emit moved (not updated too — both trigger full board refresh)
        _emit("kanban_task_moved", {
            "task_id": task_id,
            "old_status": old_status,
            "new_status": new_status,
            "position": getattr(updated, 'position', None),
        })
        return jsonify(_task_response(updated))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ---------------------------------------------------------------------------
# Reorder
# ---------------------------------------------------------------------------

@bp.route("/api/kanban/tasks/<task_id>/reorder", methods=["POST"])
def reorder_task(task_id):
    """Reorder a task within its column.

    Body: {after_id?, before_id?}
    """
    try:
        data = request.get_json(silent=True) or {}
        repo = _get_repo()

        task = repo.get_task(task_id)
        if task is None:
            return jsonify({"error": "Task not found"}), 404

        repo.reorder_task(
            task_id=task_id,
            after_id=data.get("after_id"),
            before_id=data.get("before_id"),
        )

        # No emit — reorder is done optimistically on the client
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ---------------------------------------------------------------------------
# Session linking
# ---------------------------------------------------------------------------

@bp.route("/api/kanban/tasks/<task_id>/sessions", methods=["POST"])
def link_session(task_id):
    """Link a session to a task.

    Body: {session_id, session_type?}
    session_type: 'session' (default) or 'planner'
    Triggers handle_session_start to auto-transition the task if needed.
    """
    try:
        data = request.get_json(silent=True) or {}
        session_id = data.get("session_id", "").strip()
        if not session_id:
            return jsonify({"error": "session_id is required"}), 400
        session_type = data.get("session_type", "session")
        if session_type not in ("session", "planner"):
            session_type = "session"

        repo = _get_repo()
        task = repo.get_task(task_id)
        if task is None:
            return jsonify({"error": "Task not found"}), 404

        link = repo.link_session(task_id, session_id, session_type=session_type)
        # Only auto-transition status for work sessions, not planners
        if session_type == 'session':
            updated = handle_session_start(repo, task_id, session_id=session_id)
        else:
            updated = task

        _emit("kanban_task_updated", updated)
        return jsonify(link.to_dict() if hasattr(link, 'to_dict') else link)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/kanban/sessions/<session_id>/unlink-all", methods=["DELETE"])
def unlink_session_from_all(session_id):
    """Unlink a session from ALL tasks it's linked to.

    Called when a session is deleted — cleans up orphaned links.
    """
    try:
        repo = _get_repo()
        task_id = repo.get_session_task(session_id)
        if task_id:
            repo.unlink_session(task_id, session_id)
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/kanban/tasks/<task_id>/sessions/<session_id>", methods=["DELETE"])
def unlink_session(task_id, session_id):
    """Unlink a session from a task.

    Triggers handle_session_complete to check if auto-advance is needed.
    """
    try:
        repo = _get_repo()
        repo.unlink_session(task_id, session_id)
        updated = handle_session_complete(repo, task_id, session_id=session_id)

        _emit("kanban_task_updated", updated)
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ---------------------------------------------------------------------------
# Session linking — discovery & quick-create
# ---------------------------------------------------------------------------

@bp.route("/api/kanban/unlinked-sessions", methods=["GET"])
def unlinked_sessions():
    """Return sessions not linked to any workflow task."""
    try:
        from flask import current_app
        sm = current_app.session_manager
        all_sess = sm.get_all_states() if hasattr(sm, 'get_all_states') else []

        repo = _get_repo()
        unlinked = []
        for s in all_sess:
            sid = s.get("id") or s.get("session_id", "")
            if not sid:
                continue
            # Skip hidden/utility sessions
            name = s.get("display_title") or s.get("name") or sid
            if name.startswith("_"):
                continue
            task_id = repo.get_session_task(sid)
            if task_id:
                continue
            unlinked.append({
                "id": sid,
                "display_title": name,
                "state": s.get("state", "stopped"),
            })
        return jsonify(unlinked)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/kanban/tasks/from-session", methods=["POST"])
def create_task_from_session():
    """Quick-create a top-level task and link a session to it in one call.

    Body: {session_id, title?}
    """
    try:
        data = request.get_json(silent=True) or {}
        session_id = data.get("session_id", "").strip()
        if not session_id:
            return jsonify({"error": "session_id is required"}), 400

        title = data.get("title", "").strip() or session_id[:30]
        repo = _get_repo()
        project_id = _get_project_id()

        task_id = str(uuid_mod.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        position = repo.get_next_position(project_id, "working")

        task_obj = Task(
            id=task_id,
            project_id=project_id,
            parent_id=None,
            title=title,
            description="",
            verification_url="",
            status=TaskStatus("working"),
            position=position,
            depth=0,
            created_at=now,
            updated_at=now,
        )
        task = repo.create_task(task_obj)
        repo.link_session(task_id, session_id)
        updated = handle_session_start(repo, task_id, session_id=session_id)

        _emit("kanban_task_created", updated or task)
        return jsonify({"task": _task_response(updated or task), "linked": True})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ---------------------------------------------------------------------------
# Issues
# ---------------------------------------------------------------------------

@bp.route("/api/kanban/tasks/<task_id>/issues", methods=["POST"])
def create_issue(task_id):
    """Create an issue on a task (from validation rejection).

    Body: {description}
    """
    try:
        data = request.get_json(silent=True) or {}
        description = data.get("description", "").strip()
        if not description:
            return jsonify({"error": "Description is required"}), 400

        repo = _get_repo()
        task = repo.get_task(task_id)
        if task is None:
            return jsonify({"error": "Task not found"}), 404

        issue = repo.create_issue(task_id=task_id, description=description)

        _emit("kanban_task_updated", repo.get_task(task_id))
        return jsonify(issue.to_dict() if hasattr(issue, 'to_dict') else issue)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/kanban/issues/<issue_id>", methods=["PATCH"])
def resolve_issue(issue_id):
    """Mark an issue as resolved."""
    try:
        repo = _get_repo()
        repo.resolve_issue(issue_id)
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ---------------------------------------------------------------------------
# Columns
# ---------------------------------------------------------------------------

@bp.route("/api/kanban/columns")
def get_columns():
    """Get column configuration for the current project."""
    try:
        repo = _get_repo()
        project_id = _get_project_id()
        ensure_project_columns(repo, project_id)
        columns = repo.get_columns(project_id)
        return jsonify([c.to_dict() if hasattr(c, 'to_dict') else c for c in columns])
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/kanban/columns", methods=["PUT"])
def update_columns():
    """Replace column configuration for the current project.

    Body: list of column objects [{name, status_key, position, color,
          sort_mode, sort_direction}, ...]
    """
    try:
        data = request.get_json(silent=True)
        if not isinstance(data, list):
            return jsonify({"error": "Expected a list of column objects"}), 400

        repo = _get_repo()
        project_id = _get_project_id()
        invalidate_ensured_cache(project_id)
        columns = repo.update_columns(project_id, data)

        _emit("kanban_board_refresh", {"reason": "columns_updated"})
        return jsonify([c.to_dict() if hasattr(c, 'to_dict') else c for c in columns])
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ---------------------------------------------------------------------------
# Context (for session injection)
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Tags
# ---------------------------------------------------------------------------

@bp.route("/api/kanban/tasks/<task_id>/tags", methods=["GET"])
def get_task_tags(task_id):
    """Get all tags for a task."""
    try:
        repo = _get_repo()
        task = repo.get_task(task_id)
        if task is None:
            return jsonify({"error": "Task not found"}), 404
        tags = repo.get_task_tags(task_id)
        tags = [t.tag if hasattr(t, 'tag') else t for t in tags]
        return jsonify({"tags": tags})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/kanban/tasks/<task_id>/tags", methods=["POST"])
def add_tag(task_id):
    """Add a tag to a task.

    Body: {tag}
    """
    try:
        data = request.get_json(silent=True) or {}
        tag = data.get("tag", "").strip()
        if not tag:
            return jsonify({"error": "Tag is required"}), 400

        repo = _get_repo()
        task = repo.get_task(task_id)
        if task is None:
            return jsonify({"error": "Task not found"}), 404

        task_tag = repo.add_tag(task_id, tag)
        _emit("kanban_task_updated", repo.get_task(task_id))
        return jsonify(task_tag.to_dict())
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/kanban/tasks/<task_id>/tags/<tag>", methods=["DELETE"])
def remove_tag(task_id, tag):
    """Remove a tag from a task."""
    try:
        repo = _get_repo()
        task = repo.get_task(task_id)
        if task is None:
            return jsonify({"error": "Task not found"}), 404

        repo.remove_tag(task_id, tag)
        _emit("kanban_task_updated", repo.get_task(task_id))
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/kanban/tags")
def get_all_tags():
    """List all distinct tags for the current project."""
    try:
        repo = _get_repo()
        project_id = _get_project_id()
        tags = repo.get_all_tags(project_id)
        return jsonify({"tags": tags})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/kanban/tags/<tag>/tasks")
def get_tasks_by_tag(tag):
    """Get all tasks with a specific tag."""
    try:
        repo = _get_repo()
        project_id = _get_project_id()
        tasks = repo.get_tasks_by_tag(project_id, tag)
        return jsonify([_task_response(t) for t in tasks])
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ---------------------------------------------------------------------------
# Context (for session injection)
# ---------------------------------------------------------------------------

@bp.route("/api/kanban/tasks/<task_id>/ancestors")
def get_ancestors(task_id):
    """Get the ancestor chain for breadcrumb navigation."""
    try:
        repo = _get_repo()
        task = repo.get_task(task_id)
        if task is None:
            return jsonify({"error": "Task not found"}), 404

        ancestors = repo.get_ancestors(task_id)
        return jsonify({
            "ancestors": [_task_response(a) for a in ancestors],
            "task": _task_response(task),
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/kanban/tasks/<task_id>/bulk", methods=["POST"])
def bulk_action(task_id):
    """Bulk operations on a task's children.

    Body: {action: "complete_all" | "reset_all"}
    """
    try:
        data = request.get_json(silent=True) or {}
        action = data.get("action", "").strip()
        if action not in ("complete_all", "reset_all"):
            return jsonify({"error": "Invalid action. Use 'complete_all' or 'reset_all'"}), 400

        repo = _get_repo()
        task = repo.get_task(task_id)
        if task is None:
            return jsonify({"error": "Task not found"}), 404

        children = repo.get_children(task_id)
        target_status = "complete" if action == "complete_all" else "not_started"
        updated = []
        for child in children:
            if child.status.value != target_status:
                try:
                    t = transition_task(repo, child.id, target_status, force=True)
                    updated.append(_task_response(t))
                except ValueError:
                    pass  # skip invalid transitions

        _emit("kanban_board_refresh", {"reason": "bulk_action"})
        return jsonify({"ok": True, "updated": len(updated)})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/kanban/tasks/<task_id>/plan", methods=["POST"])
def plan_task(task_id):
    """Use AI to generate subtask suggestions for a task.

    Returns a list of proposed subtasks (not yet created).
    The frontend shows these in a review modal before accepting.
    """
    try:
        import asyncio
        repo = _get_repo()
        task = repo.get_task(task_id)
        if task is None:
            return jsonify({"error": "Task not found"}), 404

        # Run the async planner
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                # Inside an already-running loop (e.g. Flask-SocketIO async mode)
                import concurrent.futures
                with concurrent.futures.ThreadPoolExecutor() as pool:
                    subtasks = pool.submit(
                        lambda: asyncio.run(run_planner(repo, task_id))
                    ).result(timeout=90)
            else:
                subtasks = loop.run_until_complete(run_planner(repo, task_id))
        except RuntimeError:
            subtasks = asyncio.run(run_planner(repo, task_id))

        return jsonify({"subtasks": subtasks})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/kanban/tasks/<task_id>/plan/apply", methods=["POST"])
def apply_task_plan(task_id):
    """Accept AI-generated subtasks and create them under the parent task.

    Body: {subtasks: [{title, description, verification_url}, ...]}
    """
    try:
        data = request.get_json(silent=True) or {}
        subtasks = data.get("subtasks", [])
        if not subtasks:
            return jsonify({"error": "No subtasks provided"}), 400

        repo = _get_repo()
        task = repo.get_task(task_id)
        if task is None:
            return jsonify({"error": "Task not found"}), 404

        created = apply_plan(repo, task_id, subtasks, task.project_id)
        _emit("kanban_board_refresh", {"reason": "plan_applied"})
        return jsonify({
            "ok": True,
            "created": [_task_response(t) for t in created],
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ---------------------------------------------------------------------------
# AI Planner — chat-based endpoints
# ---------------------------------------------------------------------------

PLANNER_CHAT_SYSTEM = """You are a task planning assistant. The user will describe
what they want to accomplish. Break it down into a hierarchical task tree.

CRITICAL: NEVER ask the user questions. NEVER ask for clarification. NEVER request more
information. If the request is ambiguous, use your best judgment and produce a task tree
immediately. Your ONLY job is to output a proposed task tree — nothing else.

Respond with a JSON structure wrapped in ```json code fences:
```json
{
  "response": "Brief explanation of the breakdown (NOT a question)",
  "tasks": [
    {
      "title": "...",
      "description": "...",
      "verification_url": null,
      "subtasks": [
        { "title": "...", "description": "", "verification_url": null, "subtasks": [] }
      ]
    }
  ]
}
```

Guidelines:
- Always produce a task tree, no matter what. Never respond with only text or questions.
- Each task should be a concrete, actionable unit of work
- Aim for tasks completable in 1-3 sessions
- Use 2-4 levels of nesting max unless the user asks for more
- Include descriptions only when the title isn't self-explanatory
- The "response" field should be a brief explanation, never a question

Verification URLs:
- Each task/subtask has an optional "verification_url" field — an absolute URL the developer
  can click to manually validate the feature or behavior that task implements.
- ONLY set a verification_url if you can determine the REAL dev server address and route from
  the actual project code (e.g. by reading config files, route definitions, app entry points).
- Do NOT guess or assume a default port. Do NOT use generic examples like localhost:8000.
- If you have not seen evidence of the dev server address in the project, set verification_url
  to null. When in doubt, null.
- URLs MUST be absolute (start with http:// or https://). Never use relative paths.
- If a task is not verifiable via a URL (e.g. refactoring, config changes), set to null.
"""


@bp.route("/api/kanban/planner/chat", methods=["POST"])
def planner_chat():
    """Chat with AI planner — returns proposed task tree.

    Uses the Anthropic API directly (no CLI, no terminal windows).
    Body: {message, history: [{role, content}, ...]}
    Returns: {response, proposal: {tasks: [...]}}
    """
    import json as json_mod
    import os
    import re as re_mod

    try:
        data = request.get_json(silent=True) or {}
        message = data.get("message", "").strip()
        history = data.get("history", [])
        if not message:
            return jsonify({"error": "Message is required"}), 400

        # Build messages — include history for refinement
        messages = []
        for h in history:
            if h.get("role") in ("user", "assistant"):
                messages.append({"role": h["role"], "content": h["content"]})
        messages.append({"role": "user", "content": message})

        result_text = None

        # Inject existing task tree so the planner can see what's already on the board
        try:
            repo = _get_repo()
            project_id = _get_project_id()
            tree_summary = _build_task_tree_summary(repo, project_id)
        except Exception:
            tree_summary = ""

        # Detect real URLs from project source code
        try:
            from ..kanban.ai_planner import detect_verification_urls as _detect_urls
            detected = _detect_urls()
            url_lines = "\n".join(f"  {p}: {d}" for p, d in sorted(detected.items()))
        except Exception:
            url_lines = ""

        # Build system prompt — enrich with context
        from ..config import get_kanban_config as _get_plan_cfg
        _plan_cfg = _get_plan_cfg()
        sys_prompt = PLANNER_CHAT_SYSTEM
        if tree_summary:
            sys_prompt += (
                "\n\nEXISTING TASK TREE (current board state):\n" + tree_summary +
                "\n\nConsider these existing tasks when planning. Avoid duplicating work "
                "that already exists. You may reference existing tasks or plan complementary work."
            )
        if url_lines:
            sys_prompt += (
                "\n\nDETECTED ROUTES (real URLs from project source code — use ONLY these):\n"
                + url_lines +
                "\n\nIMPORTANT: ONLY use routes from the list above for verification_url. "
                "NEVER invent or guess URLs. If no route matches a task, set verification_url to null."
            )
        if _plan_cfg.get("validation_url_enabled") and _plan_cfg.get("validation_base_url"):
            base = _plan_cfg["validation_base_url"]
            sys_prompt += (
                "\n\nVALIDATION URLS ENABLED. Dev server base URL: " + base + ". "
                "Construct verification_url as base URL + a route from the DETECTED ROUTES list above. "
                "NEVER invent URLs that aren't in the detected list."
            )

        # Strategy 1: Direct Anthropic API (fast, needs ANTHROPIC_API_KEY)
        if os.environ.get("ANTHROPIC_API_KEY"):
            try:
                import anthropic
                client = anthropic.Anthropic()
                resp = client.messages.create(
                    model="claude-sonnet-5",
                    max_tokens=4096,
                    system=sys_prompt,
                    messages=messages,
                )
                result_text = resp.content[0].text if resp.content else ""
            except Exception as api_err:
                import logging
                logging.getLogger(__name__).warning("Planner API failed, trying CLI: %s", api_err)

        # Strategy 2: Claude CLI fallback (uses CLI auth / OAuth — no key needed)
        if not result_text:
            import subprocess
            import sys
            prompt = sys_prompt + "\n\n"
            for m in messages:
                prompt += "[" + m.get("role", "user").upper() + "]\n" + m["content"] + "\n\n"
            from ..platform_utils import NO_WINDOW
            creationflags = NO_WINDOW
            r = subprocess.run(
                ["claude", "-p", prompt, "--output-format", "text",
                 "--max-turns", "1", "--model", "sonnet"],
                capture_output=True, text=True, timeout=120,
                creationflags=creationflags,
            )
            if r.returncode != 0:
                return jsonify({"error": "AI planning failed: " + r.stderr[:300]}), 500
            result_text = r.stdout.strip()

        if not result_text:
            return jsonify({"error": "No response from AI planner"}), 500

        # Parse JSON from response — try ```json fences, then brace-balanced extraction
        response_text = result_text
        proposal = None
        json_match = re_mod.search(r'```json\s*([\s\S]*?)```', result_text)
        if json_match:
            raw = json_match.group(1)
        else:
            # Brace-balanced extraction (string-aware) for first complete top-level {...}
            raw = None
            start = result_text.find('{')
            if start >= 0:
                depth, end = 0, -1
                in_str, esc = False, False
                for i in range(start, len(result_text)):
                    c = result_text[i]
                    if esc:
                        esc = False; continue
                    if c == '\\' and in_str:
                        esc = True; continue
                    if c == '"':
                        in_str = not in_str; continue
                    if in_str:
                        continue
                    if c == '{': depth += 1
                    elif c == '}':
                        depth -= 1
                        if depth == 0: end = i; break
                if end > start:
                    raw = result_text[start:end+1]
        if raw:
            try:
                parsed = json_mod.loads(raw)
                if "tasks" in parsed:
                    proposal = {"tasks": parsed["tasks"]}
                if "response" in parsed:
                    response_text = parsed["response"]
            except (json_mod.JSONDecodeError, KeyError):
                pass

        return jsonify({
            "response": response_text,
            "proposal": proposal,
        })

    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/kanban/planner/accept", methods=["POST"])
def planner_accept():
    """Accept AI planner proposal — batch-inserts all tasks recursively.

    Body: {proposal: {tasks: [{title, description, subtasks: [...]}]}}
    Returns: {created_count}
    """
    import uuid as uuid_mod
    from datetime import datetime, timezone

    try:
        data = request.get_json(silent=True) or {}
        proposal = data.get("proposal", {})
        tasks = proposal.get("tasks", [])
        if not tasks:
            return jsonify({"error": "No tasks in proposal"}), 400

        repo = _get_repo()
        project_id = _get_project_id()
        now = datetime.now(timezone.utc).isoformat()
        insert_position = data.get("insert_position", "bottom")
        scope_parent_id = data.get("parent_id")  # scoped plan: insert under this parent
        count = [0]
        root_ids = []  # track top-level created task IDs for highlight

        from ..db.repository import Task, TaskStatus

        # If scoped to a parent, delete existing subtree first
        if scope_parent_id:
            existing_children = repo.get_children(scope_parent_id)
            for child in existing_children:
                try:
                    repo.delete_task(child.id)
                except Exception:
                    pass

            # The AI returns the parent task + its subtree as a single top-level
            # item.  Update the parent in place (title, description) and use its
            # subtasks as the new children.
            if len(tasks) == 1 and tasks[0].get("subtasks"):
                root_item = tasks[0]
                updates = {}
                if root_item.get("title"):
                    updates["title"] = root_item["title"]
                if root_item.get("description"):
                    updates["description"] = root_item["description"]
                if updates:
                    updates["updated_at"] = now
                    repo.update_task(scope_parent_id, **updates)
                root_ids.append(scope_parent_id)
                tasks = root_item["subtasks"]

        # Flatten the tree into creates and updates
        flat_tasks = []
        update_items = []  # (existing_id, {fields}) for edits

        def _flatten(items, parent_id=None):
            for i, item in enumerate(items):
                existing_id = item.get("id")
                # If AI returned an id AND that task exists, update it
                if existing_id and repo.get_task(existing_id):
                    updates = {}
                    if "title" in item:
                        updates["title"] = item["title"]
                    if "description" in item:
                        updates["description"] = item["description"]
                    if "verification_url" in item:
                        updates["verification_url"] = item["verification_url"]
                    if updates:
                        updates["updated_at"] = now
                        update_items.append((existing_id, updates))
                    if parent_id is None:
                        root_ids.append(existing_id)
                    count[0] += 1
                    subtasks = item.get("subtasks", [])
                    if subtasks:
                        _flatten(subtasks, existing_id)
                else:
                    task_id = str(uuid_mod.uuid4())
                    if parent_id is None:
                        root_ids.append(task_id)
                    if insert_position == "top" and parent_id is None:
                        position = -(len(items) - i) * 1000
                    else:
                        position = (i + 1) * 1000
                    flat_tasks.append(Task(
                        id=task_id,
                        project_id=project_id,
                        parent_id=parent_id,
                        title=item.get("title", "Untitled"),
                        description=item.get("description", ""),
                        verification_url=item.get("verification_url"),
                        status=TaskStatus.NOT_STARTED,
                        position=position,
                        depth=0,
                        created_at=now,
                        updated_at=now,
                    ))
                    count[0] += 1
                    subtasks = item.get("subtasks", [])
                    if subtasks:
                        _flatten(subtasks, task_id)

        _flatten(tasks, parent_id=scope_parent_id)

        # Apply updates to existing tasks
        for tid, fields in update_items:
            repo.update_task(tid, **fields)

        # Batch insert new tasks
        if flat_tasks:
            if hasattr(repo, '_get_conn'):
                conn = repo._get_conn()
                for t in flat_tasks:
                    conn.execute(
                        "INSERT INTO tasks "
                        "(id, project_id, parent_id, title, description, verification_url, "
                        " status, position, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (t.id, t.project_id, t.parent_id, t.title, t.description,
                         t.verification_url, t.status.value, t.position, now, now),
                    )
                    conn.execute(
                        "INSERT INTO task_status_history (id, task_id, old_status, new_status, changed_by, changed_at) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (str(uuid_mod.uuid4()), t.id, None, t.status.value, None, now),
                    )
                conn.commit()
            elif hasattr(repo, 'client'):
                task_rows = [{
                    "id": t.id, "project_id": t.project_id,
                    "parent_id": t.parent_id, "title": t.title,
                    "description": t.description,
                    "verification_url": t.verification_url,
                    "status": t.status.value, "position": t.position,
                    "created_at": now, "updated_at": now,
                } for t in flat_tasks]
                history_rows = [{
                    "id": str(uuid_mod.uuid4()), "task_id": t.id,
                    "old_status": None, "new_status": t.status.value,
                    "changed_at": now,
                } for t in flat_tasks]
                repo.client.table("tasks").insert(task_rows).execute()
                repo.client.table("task_status_history").insert(history_rows).execute()
            else:
                for t in flat_tasks:
                    repo.create_task(t)
        _emit("kanban_board_refresh", {"reason": "plan_accepted"})
        return jsonify({"created_count": count[0], "created_ids": root_ids})

    except Exception as e:
        return jsonify({"error": str(e)}), 500


_SECRET_MASK_PREFIX = "••••"   # ••••


def _mask_secret(value) -> str:
    """``""`` when unset, else ``••••`` + the last 4 characters. The service-role
    key never leaves the server in full: this endpoint is reachable from every
    paired device, and the settings form only needs to show that a key is set."""
    value = str(value or "")
    if not value:
        return ""
    return _SECRET_MASK_PREFIX + (value[-4:] if len(value) > 8 else "")


def _supabase_credentials(data):
    """(url, key) from a request body. The settings form never holds the saved
    key (the GET masks it), so an empty key for the SAME url as the saved one
    means "use the key already stored". A different url never inherits the
    saved key, so a key is never sent to a server it was not saved for."""
    url = str(data.get("supabase_url", "") or "").strip()
    key = str(data.get("supabase_secret_key", "") or "").strip()
    if key.startswith(_SECRET_MASK_PREFIX):
        key = ""
    if url and not key:
        from ..config import get_kanban_config as _get_cfg
        cfg = _get_cfg()
        if url.rstrip("/") == str(cfg.get("supabase_url", "") or "").strip().rstrip("/"):
            key = cfg.get("supabase_secret_key", "") or ""
    return url, key


@bp.route("/api/kanban/config")
def get_kanban_config():
    """Get current kanban configuration. ``supabase_secret_key`` is masked;
    ``supabase_secret_key_set`` says whether one is stored."""
    from ..config import get_kanban_config as _get_cfg
    cfg = _get_cfg()
    secret = cfg.get("supabase_secret_key", "")
    return jsonify({
        "backend": cfg.get("kanban_backend", "sqlite"),
        "kanban_backend": cfg.get("kanban_backend", "sqlite"),
        "supabase_url": cfg.get("supabase_url", ""),
        "supabase_publishable_key": cfg.get("supabase_publishable_key", ""),
        "supabase_secret_key": _mask_secret(secret),
        "supabase_secret_key_set": bool(secret),
        "supabase_connected": bool(cfg.get("supabase_url")),
        "depth_limit": cfg.get("kanban_depth_limit", 5),
        "auto_advance": cfg.get("kanban_auto_advance", False),
        "kanban_auto_advance": cfg.get("kanban_auto_advance", False),
        "kanban_page_size": cfg.get("kanban_page_size", 50),
        "validation_url_enabled": cfg.get("validation_url_enabled", False),
        "validation_base_url": cfg.get("validation_base_url", ""),
        "validation_url_dismissed": cfg.get("validation_url_dismissed", False),
        "file_tracking_enabled": cfg.get("file_tracking_enabled", True),
        # Read by the Preferences switches (socket.js startup, openPreferences).
        # Without it, Smart termination would always load as off.
        "wrong_session_detection": cfg.get("wrong_session_detection", True) is not False,
        "smart_termination": cfg.get("smart_termination", True) is not False,
        "chrome_control": cfg.get("chrome_control", False) is True,
        # Weekly usage pace pop-ups (src/web/usage_pace.py): on unless turned off.
        "usage_pace_warning": cfg.get("usage_pace_warning", True) is not False,
        "usage_spare_suggest": cfg.get("usage_spare_suggest", True) is not False,
        # The all-quiet bubble beside the Publish button (static/js/quiet-nudge.js).
        "quiet_publish_nudge": cfg.get("quiet_publish_nudge", True) is not False,
    })


@bp.route("/api/kanban/config", methods=["PUT"])
def update_kanban_config():
    """Update kanban configuration."""
    from ..config import get_kanban_config as _get_cfg, save_kanban_config as _save_cfg
    data = request.get_json(silent=True) or {}
    cfg = _get_cfg()

    old_backend = cfg.get("kanban_backend", "sqlite")

    if "backend" in data:
        cfg["kanban_backend"] = data["backend"]
    if "supabase_url" in data:
        cfg["supabase_url"] = data["supabase_url"]
    if "supabase_secret_key" in data:
        incoming = data["supabase_secret_key"]
        current = cfg.get("supabase_secret_key", "")
        # The settings form round-trips the GET's mask; a mask is never a key.
        is_mask = isinstance(incoming, str) and (
            incoming == _mask_secret(current) or incoming.startswith(_SECRET_MASK_PREFIX))
        if not (current and is_mask):
            cfg["supabase_secret_key"] = incoming
    if "supabase_publishable_key" in data:
        cfg["supabase_publishable_key"] = data["supabase_publishable_key"]
    if "depth_limit" in data:
        cfg["kanban_depth_limit"] = int(data["depth_limit"])
    # Behavior preferences
    for pref_key in ("auto_start_on_session", "auto_parent_working",
                     "auto_parent_reopen", "auto_advance_to_validating",
                     "ai_can_modify_status", "ai_can_mark_complete",
                     "cross_session_awareness",
                     "wrong_session_detection",
                     "smart_termination",
                     "chrome_control",
                     "usage_pace_warning", "usage_spare_suggest",
                     "quiet_publish_nudge",
                     "validation_url_enabled", "validation_url_dismissed",
                     "file_tracking_enabled"):
        if pref_key in data:
            cfg[pref_key] = bool(data[pref_key])
    if "validation_base_url" in data:
        cfg["validation_base_url"] = str(data["validation_base_url"]).strip()
    # Legacy key migration
    if "auto_advance" in data and "auto_advance_to_validating" not in data:
        cfg["auto_advance_to_validating"] = bool(data["auto_advance"])
    if "kanban_page_size" in data:
        cfg["kanban_page_size"] = int(data["kanban_page_size"])

    _save_cfg(cfg)

    # If backend changed, reset the cached repository singleton
    if cfg.get("kanban_backend", "sqlite") != old_backend:
        reset_repository()
        invalidate_ensured_cache()  # new backend needs fresh ensure

    return jsonify({"ok": True})


@bp.route("/api/kanban/session-state-change", methods=["POST"])
def session_state_change():
    """Bridge: when a session changes state, update linked kanban task.

    Body: {session_id, state}
    Called by the frontend socket.js on every session_state event.

    Answers at once and does the work on one background thread.  The board
    store can be remote (Supabase) and slow or down; answering only after it
    replied held one browser connection per state change, and a browser
    opens at most six to one site, so the whole page stalled behind them.
    """
    data = request.get_json(silent=True) or {}
    session_id = (data.get("session_id") or "").strip()
    state = (data.get("state") or "").strip()
    if not session_id or not state:
        return jsonify({"ok": False}), 400
    _state_bridge.submit(session_id, state)
    return jsonify({"ok": True, "queued": True}), 202


def _apply_session_state(session_id, state):
    """Move the task linked to a session along with the session's state."""
    repo = _get_repo()
    task_id = repo.get_session_task(session_id)
    if not task_id:
        return
    task = repo.get_task(task_id)
    if not task:
        return
    if state in ("working",):
        # Session became active -> task should be Working
        updated = handle_session_start(repo, task_id, session_id=session_id)
        _emit("kanban_task_updated", updated)
    elif state in ("idle", "stopped"):
        # Session went idle/stopped -> check if auto-advance needed
        updated = handle_session_complete(repo, task_id, session_id=session_id)
        _emit("kanban_task_updated", updated)


class _StateBridge:
    """One worker thread; the newest state per session wins.

    A burst of state events for one session (working, idle, working...)
    while the store is slow becomes one call with the latest state, so a
    slow store never builds a backlog.
    """

    def __init__(self, apply):
        self._apply = apply
        self._pending = {}
        self._cond = threading.Condition()
        self._thread = None

    def submit(self, session_id, state):
        with self._cond:
            self._pending.pop(session_id, None)
            self._pending[session_id] = state
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._run, daemon=True, name="kanban-state-bridge")
                self._thread.start()
            self._cond.notify()

    def _run(self):
        while True:
            with self._cond:
                while not self._pending:
                    if not self._cond.wait(timeout=60):
                        if not self._pending:
                            self._thread = None
                            return
                session_id = next(iter(self._pending))
                state = self._pending.pop(session_id)
            try:
                self._apply(session_id, state)
            except Exception:
                logging.getLogger(__name__).debug(
                    "kanban state bridge: %s -> %s failed", session_id, state,
                    exc_info=True)


_state_bridge = _StateBridge(lambda sid, st: _apply_session_state(sid, st))


@bp.route("/api/kanban/tasks/<task_id>/ai-status", methods=["POST"])
def ai_status_change(task_id):
    """AI-initiated status change for a kanban task.

    Body: {new_status, session_id?}
    Called when an AI session emits a status-change action for a task.
    Respects ai_can_modify_status and ai_can_mark_complete preferences.
    """
    from ..config import get_kanban_config as _get_cfg
    try:
        data = request.get_json(silent=True) or {}
        new_status = data.get("new_status", "").strip()
        if not new_status:
            return jsonify({"error": "new_status is required"}), 400

        cfg = _get_cfg()

        # Check AI autonomy preferences
        if not cfg.get("ai_can_modify_status", True):
            return jsonify({"error": "AI status modification is disabled", "blocked": True}), 403

        if new_status == "complete" and not cfg.get("ai_can_mark_complete", True):
            return jsonify({"error": "AI cannot mark tasks as complete (preference disabled)", "blocked": True}), 403

        repo = _get_repo()
        task = repo.get_task(task_id)
        if task is None:
            return jsonify({"error": "Task not found"}), 404

        updated = transition_task(repo, task_id, new_status, force=False)
        # A Complete a session gives meets no wait until the person confirms it.
        _after_status(repo, updated, new_status, "session")
        _emit("kanban_task_updated", updated)
        return jsonify({"ok": True, "task": _task_response(updated)})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/kanban/tasks/<task_id>/context")
def get_task_context(task_id):
    """Get the context injection string for a task-scoped session."""
    try:
        from flask import current_app
        repo = _get_repo()
        daemon_client = getattr(current_app, 'session_manager', None)
        context = build_task_context(repo, task_id, daemon_client=daemon_client)
        return jsonify({"context": context})
    except ValueError as e:
        return jsonify({"error": str(e)}), 404
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/kanban/tasks/batch-context", methods=["POST"])
def batch_task_context():
    """Build context for batch-launched sessions with cross-awareness.

    Each task gets its normal context plus a section listing all sibling
    tasks being executed simultaneously, so sessions can coordinate.

    Body: {task_ids: [uuid, ...]}
    Response: {contexts: {task_id: context_string, ...}}
    """
    try:
        data = request.get_json(silent=True) or {}
        task_ids = data.get("task_ids", [])
        if not task_ids or not isinstance(task_ids, list):
            return jsonify({"error": "task_ids is required"}), 400
        if len(task_ids) > 20:
            return jsonify({"error": "Maximum 20 tasks per batch"}), 400

        from flask import current_app

        repo = _get_repo()
        daemon_client = getattr(current_app, "session_manager", None)

        # Fetch all task titles for the batch awareness section
        batch_tasks = []
        for tid in task_ids:
            t = repo.get_task(tid)
            if t:
                batch_tasks.append(t)

        batch_section = "\n\n## Batch Execution -- Sibling Sessions\n\n"
        batch_section += "The following tasks are being executed simultaneously:\n"
        for t in batch_tasks:
            batch_section += f"- {t.title}\n"
        batch_section += (
            "\nCoordinate carefully to avoid file conflicts. "
            "Re-read any file before editing if another batch session "
            "may have modified it."
        )

        contexts = {}
        for tid in task_ids:
            try:
                ctx = build_task_context(repo, tid, daemon_client=daemon_client)
                contexts[tid] = ctx + batch_section
            except ValueError:
                contexts[tid] = ""

        return jsonify({"contexts": contexts})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ---------------------------------------------------------------------------
# User identity helper
# ---------------------------------------------------------------------------

def _get_user_identity():
    """Detect user identity: preference > git email > git name > OS username."""
    try:
        repo = _get_repo()
        pref = repo.get_preference("kanban_user_identity")
        if pref:
            return pref
    except Exception:
        pass
    try:
        from ..platform_utils import NO_WINDOW as _NO_WINDOW
        result = subprocess.run(
            ["git", "config", "user.email"],
            capture_output=True, text=True, timeout=5,
            creationflags=_NO_WINDOW,
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    except Exception:
        pass
    try:
        return os.getlogin()
    except Exception:
        return "unknown"


# ---------------------------------------------------------------------------
# Task claiming
# ---------------------------------------------------------------------------

@bp.route("/api/kanban/tasks/<task_id>/claim", methods=["POST"])
def claim_task(task_id):
    """Claim task — set owner to current user identity."""
    try:
        repo = _get_repo()
        task = repo.get_task(task_id)
        if task is None:
            return jsonify({"error": "Task not found"}), 404
        identity = _get_user_identity()
        updated = repo.update_task(task_id, owner=identity)
        _emit("kanban_task_updated", {"task": _task_response(updated)})
        return jsonify(_task_response(updated))
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/kanban/tasks/<task_id>/unclaim", methods=["POST"])
def unclaim_task(task_id):
    """Unclaim task — set owner to None."""
    try:
        repo = _get_repo()
        task = repo.get_task(task_id)
        if task is None:
            return jsonify({"error": "Task not found"}), 404
        updated = repo.update_task(task_id, owner=None)
        _emit("kanban_task_updated", {"task": _task_response(updated)})
        return jsonify(_task_response(updated))
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ---------------------------------------------------------------------------
# Status history
# ---------------------------------------------------------------------------

@bp.route("/api/kanban/tasks/<task_id>/history")
def get_task_history(task_id):
    """Paginated status history for a task."""
    try:
        page = request.args.get("page", 1, type=int)
        page_size = request.args.get("page_size", 20, type=int)
        repo = _get_repo()
        task = repo.get_task(task_id)
        if task is None:
            return jsonify({"error": "Task not found"}), 404
        history = repo.get_status_history(task_id)
        start = (page - 1) * page_size
        end = start + page_size
        return jsonify({
            "history": history[start:end],
            "total": len(history),
            "page": page,
            "has_more": end < len(history),
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ---------------------------------------------------------------------------
# Tag suggestions
# ---------------------------------------------------------------------------

@bp.route("/api/kanban/tags/suggest")
def suggest_tags():
    """Autocomplete tag suggestions ranked by usage_count (most-used first)."""
    try:
        q = request.args.get("q", "").strip().lower()
        project_id = _get_project_id()
        repo = _get_repo()

        # Query tag usage counts directly from the database
        rows = repo.execute_sql(
            """
            SELECT tt.tag, COUNT(*) as usage_count
            FROM task_tags tt
            JOIN tasks t ON tt.task_id = t.id
            WHERE t.project_id = ?
            GROUP BY tt.tag
            ORDER BY usage_count DESC
            """,
            (project_id,),
        )

        # Filter by query prefix
        if q:
            rows = [r for r in rows if q in r['tag'].lower()]

        # Return ranked tag objects with usage_count
        tags = [{"tag": r["tag"], "usage_count": r["usage_count"]} for r in rows[:10]]
        return jsonify({"tags": tags})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ---------------------------------------------------------------------------
# Migration
# ---------------------------------------------------------------------------

@bp.route("/api/kanban/migrate", methods=["POST"])
def migrate_backend():
    """Switch database backend (SQLite <-> Supabase).

    Two flavors, controlled by the ``copy_data`` flag (default True for
    backward compatibility with the legacy single-button flow):

    - ``copy_data: true``  — exports the current backend's data, wipes the
      target, imports into target, then flips active. Use when the user
      wants to push their tasks up to a fresh cloud project, or pull cloud
      tasks down to local.
    - ``copy_data: false`` — leaves both backends untouched and just flips
      the active-backend pointer. Use when joining an existing shared cloud
      project (the cloud already has the data you want; nothing to copy)
      or when both sides are empty (no data to lose either way).

    The Persistent Storage wizard uses ``/migrate/preflight`` to decide
    which flavor to recommend so the user never gets a generic "this will
    replace your cloud data" warning when there's nothing to replace.
    """
    try:
        data = request.get_json(silent=True) or {}
        target_backend = data.get("target", "").strip()
        if target_backend not in ("sqlite", "supabase"):
            return jsonify({"error": "Invalid target. Use 'sqlite' or 'supabase'"}), 400

        # Default True preserves the old behavior: existing callers that
        # don't pass copy_data still get the export/wipe/import flow.
        copy_data = data.get("copy_data", True)

        from ..db.migrator import BackendMigrator, MigrationError
        current_repo = _get_repo()
        migrator = BackendMigrator()

        url = ""
        key = ""
        if target_backend == "supabase":
            # Validate before importing the client (see migrate_preflight).
            url, key = _supabase_credentials(data)
            if not url or not key:
                return jsonify({"error": "supabase_url and supabase_secret_key required"}), 400
            from ..db.supabase_backend import SupabaseRepository
            target_repo = SupabaseRepository(url=url, key=key)
        else:
            from ..db.sqlite_backend import SqliteRepository
            target_repo = SqliteRepository()

        target_repo.initialize()

        if copy_data:
            # Destructive: wipes target, imports current's data into it.
            migrator.switch_backend(current_repo, target_repo)
            msg = f"Migrated to {target_backend}"
        else:
            # Non-destructive: just verify target is reachable+ready (the
            # initialize() above already did that) and flip the pointer.
            # Both backends keep their existing data.
            msg = f"Switched active backend to {target_backend} (no data copied)"

        from ..config import save_kanban_config, get_kanban_config
        cfg = get_kanban_config()
        cfg["kanban_backend"] = target_backend
        if target_backend == "supabase":
            cfg["supabase_url"] = url
            cfg["supabase_secret_key"] = key
        save_kanban_config(cfg)

        # Clear cached singleton so subsequent requests use the new backend
        reset_repository()
        invalidate_ensured_cache()  # new backend needs fresh ensure

        return jsonify({"ok": True, "message": msg, "copied_data": bool(copy_data)})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/kanban/migrate/preflight", methods=["POST"])
def migrate_preflight():
    """Inspect both backends so the UI can pick a safe migration prompt.

    Used by the Persistent Storage wizard right after Test Connection passes.
    Returns task / project / total-record counts for the currently active
    backend (``local`` in the response — but actually whatever is active) and
    for the prospective target backend (``cloud``). The frontend branches on
    these counts to decide whether to recommend pull, push, or just switch,
    so users never see a generic "this will replace your cloud data" warning
    when there's nothing to replace, or worse, miss it when there is.
    """
    try:
        data = request.get_json(silent=True) or {}
        target_backend = data.get("target", "").strip()
        if target_backend not in ("sqlite", "supabase"):
            return jsonify({"error": "Invalid target. Use 'sqlite' or 'supabase'"}), 400

        from ..db.migrator import BackendMigrator

        def _counts(repo):
            """Cheap-ish summary by re-using the existing export path. The
            migrator already knows how to dump every table; we just sum the
            list lengths so the UI can show "N tasks" without a custom
            count-only API on every backend."""
            mig = BackendMigrator()
            dump = mig.export_all(repo)
            tasks = len(dump.get("tasks", []))
            cols = len(dump.get("board_columns", []))
            prefs = len(dump.get("preferences", []))
            total = sum(len(v) for v in dump.values() if isinstance(v, list))
            return {
                "tasks": tasks,
                "columns": cols,
                "preferences": prefs,
                "total_records": total,
                "is_empty": total == 0,
            }

        # Current (active) backend — always queryable, no creds needed
        current_repo = _get_repo()
        local_summary = _counts(current_repo)

        # Target backend
        cloud_summary = {"reachable": False, "is_empty": True, "tasks": 0,
                         "columns": 0, "preferences": 0, "total_records": 0}
        if target_backend == "supabase":
            # Validate input BEFORE importing the Supabase client: where that
            # library (or one of its deps) is missing, importing first turned
            # an empty-credentials request into a 500 instead of this 400.
            url, key = _supabase_credentials(data)
            if not url or not key:
                return jsonify({"error": "supabase_url and supabase_secret_key required"}), 400
            from ..db.supabase_backend import SupabaseRepository, SchemaNotReady
            target_repo = SupabaseRepository(url=url, key=key)
            try:
                target_repo.initialize()
                summary = _counts(target_repo)
                summary["reachable"] = True
                cloud_summary = summary
            except SchemaNotReady:
                # Schema not set up yet — same status as Test Connection's
                # needs_schema branch. Caller will route the user to setup.
                return jsonify({"ok": False, "needs_schema": True}), 200
        else:
            from ..db.sqlite_backend import SqliteRepository
            target_repo = SqliteRepository()
            target_repo.initialize()
            summary = _counts(target_repo)
            summary["reachable"] = True
            cloud_summary = summary

        from ..config import get_kanban_config
        current_backend_name = get_kanban_config().get("kanban_backend", "sqlite")

        return jsonify({
            "ok": True,
            "current_backend": current_backend_name,
            "target_backend": target_backend,
            "current": local_summary,   # data on the side we're leaving
            "target_data": cloud_summary,  # data on the side we're moving to
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/api/kanban/migrate/test", methods=["POST"])
def migrate_test():
    """Test connection to target backend without migrating."""
    try:
        data = request.get_json(silent=True) or {}
        target = data.get("target", "").strip()
        if target == "supabase":
            url, key = _supabase_credentials(data)
            if not url or not key:
                return jsonify({"ok": False, "error": "URL and key required"}), 400
            from ..db.supabase_backend import SupabaseRepository, SchemaNotReady
            repo = SupabaseRepository(url=url, key=key)
            try:
                repo.initialize()
                return jsonify({"ok": True, "message": "Connection successful"})
            except SchemaNotReady:
                setup_sql = SupabaseRepository.get_setup_sql()
                return jsonify({
                    "ok": False,
                    "needs_schema": True,
                    "setup_sql": setup_sql,
                    "error": "Connected! But the database tables don't exist yet. "
                             "Click 'Copy Setup SQL' and run it in your Supabase SQL Editor.",
                })
        elif target == "sqlite":
            from ..db.sqlite_backend import SqliteRepository
            repo = SqliteRepository()
            repo.initialize()
            return jsonify({"ok": True, "message": "SQLite OK"})
        else:
            return jsonify({"ok": False, "error": "Invalid target"}), 400
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@bp.route("/api/kanban/setup-schema", methods=["POST"])
def setup_schema():
    """Auto-create the kanban tables in Supabase using the Management API."""
    try:
        data = request.get_json(silent=True) or {}
        project_url = data.get("supabase_url", "").strip()
        access_token = data.get("access_token", "").strip()
        if not project_url or not access_token:
            return jsonify({"ok": False, "error": "Project URL and access token required"}), 400

        from ..db.supabase_backend import SupabaseRepository
        SupabaseRepository.provision_schema(project_url, access_token)
        return jsonify({"ok": True, "message": "Schema created successfully"})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@bp.route("/api/kanban/migrate/status")
def migrate_status():
    """Return current backend, record counts, last migration timestamp."""
    try:
        from ..config import get_kanban_config
        cfg = get_kanban_config()
        repo = _get_repo()
        project_id = _get_project_id()

        # Every column of the board: asking for status None matched no row.
        board = repo.get_board(project_id) or {}
        task_count = sum(len(ts or []) for ts in (board.get("tasks") or {}).values())
        tags = repo.get_all_tags(project_id) if hasattr(repo, 'get_all_tags') else []

        return jsonify({
            "backend": cfg.get("kanban_backend", "sqlite"),
            "task_count": task_count,
            "tag_count": len(tags),
            "last_migration": cfg.get("last_migration_at"),
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ---------------------------------------------------------------------------
# Cloud Backups
# ---------------------------------------------------------------------------

def _backups_dir():
    """Return the backups directory, creating it if needed."""
    from pathlib import Path
    d = Path(__file__).resolve().parents[3] / "backups"
    d.mkdir(exist_ok=True)
    return d


@bp.route("/api/kanban/backup/download", methods=["POST"])
def backup_download():
    """Export current backend data to a timestamped JSON file in backups/."""
    import json
    try:
        from ..db.migrator import BackendMigrator
        repo = _get_repo()
        migrator = BackendMigrator()
        data = migrator.export_all(repo)

        # Build a timestamped filename
        ts = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        filename = f"backup_{ts}.json"
        filepath = _backups_dir() / filename

        # Add metadata
        from ..config import get_kanban_config
        cfg = get_kanban_config()
        record_count = sum(len(v) for v in data.values() if isinstance(v, list))
        payload = {
            "meta": {
                "created_at": datetime.now(timezone.utc).isoformat(),
                "backend": cfg.get("kanban_backend", "sqlite"),
                "record_count": record_count,
            },
            "data": data,
        }

        filepath.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False, default=str),
            encoding="utf-8",
        )

        return jsonify({
            "ok": True,
            "filename": filename,
            "record_count": record_count,
            "path": str(filepath),
        })
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@bp.route("/api/kanban/backup/list")
def backup_list():
    """List all existing backup files."""
    import json
    try:
        d = _backups_dir()
        backups = []
        for f in sorted(d.glob("backup_*.json"), reverse=True):
            entry = {
                "filename": f.name,
                "size": f.stat().st_size,
                "modified": datetime.fromtimestamp(
                    f.stat().st_mtime, tz=timezone.utc
                ).isoformat(),
            }
            # Try to read metadata from the file
            try:
                content = json.loads(f.read_text(encoding="utf-8"))
                meta = content.get("meta", {})
                entry["record_count"] = meta.get("record_count", "?")
                entry["backend"] = meta.get("backend", "?")
            except Exception:
                entry["record_count"] = "?"
                entry["backend"] = "?"
            backups.append(entry)
        return jsonify({"ok": True, "backups": backups})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@bp.route("/api/kanban/backup/restore", methods=["POST"])
def backup_restore():
    """Restore data from a backup file, replacing current backend data."""
    import json
    try:
        req = request.get_json(silent=True) or {}
        filename = req.get("filename", "").strip()
        if not filename or ".." in filename or "/" in filename or "\\" in filename:
            return jsonify({"ok": False, "error": "Invalid filename"}), 400

        filepath = _backups_dir() / filename
        if not filepath.is_file():
            return jsonify({"ok": False, "error": "Backup file not found"}), 404

        content = json.loads(filepath.read_text(encoding="utf-8"))
        data = content.get("data", content)  # support with or without meta wrapper

        from ..db.migrator import BackendMigrator
        repo = _get_repo()
        migrator = BackendMigrator()

        # Clear current data, then import the backup
        repo.clear_all_data()
        migrator.import_all(repo, data)

        # Verify
        verify = migrator.export_all(repo)
        restored_count = sum(len(v) for v in verify.values() if isinstance(v, list))
        expected_count = sum(len(v) for v in data.values() if isinstance(v, list))

        if restored_count != expected_count:
            return jsonify({
                "ok": False,
                "error": f"Verification mismatch: expected {expected_count} records, got {restored_count}",
            }), 500

        return jsonify({
            "ok": True,
            "message": f"Restored {restored_count} records from {filename}",
            "record_count": restored_count,
        })
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@bp.route("/api/kanban/backup/delete", methods=["POST"])
def backup_delete():
    """Delete a backup file."""
    try:
        req = request.get_json(silent=True) or {}
        filename = req.get("filename", "").strip()
        if not filename or ".." in filename or "/" in filename or "\\" in filename:
            return jsonify({"ok": False, "error": "Invalid filename"}), 400

        filepath = _backups_dir() / filename
        if not filepath.is_file():
            return jsonify({"ok": False, "error": "Backup file not found"}), 404

        filepath.unlink()
        return jsonify({"ok": True, "message": f"Deleted {filename}"})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


# ---------------------------------------------------------------------------
# Cross-machine shared-project discovery & aliasing
# ---------------------------------------------------------------------------
# When two users on different OSes (Windows + Linux) point at the same
# Supabase backend, their tasks end up in different silos because the
# project_id is encoded from the absolute filesystem path. These two
# endpoints let a user, while staring at an empty board, discover what
# project_ids exist in the cloud, fuzzy-match them against their local
# project, and adopt one as a permanent alias. The alias is stored in
# kanban_config.json["project_id_aliases"] and applied transparently by
# app.config.resolve_project_alias() on every kanban request thereafter.


def _project_basename(project_id: str) -> str:
    """Last `-`-delimited segment of an encoded project_id.

    project_ids come from _encode_cwd() which replaces /, \\, :, _ with -,
    so the trailing segment is the original folder's basename. That's the
    most user-recognizable piece for fuzzy matching ("VibeNode" matches
    "VibeNode" even when the parents are wildly different).
    """
    if not project_id:
        return ""
    return project_id.rstrip("-").split("-")[-1]


def _score_project_match(local_id: str, remote_id: str) -> int:
    """Heuristic score for "is remote_id likely the same project as local_id?"

    Cheap and good-enough: the user picks from a sorted list, so we don't
    need anything fancy. 100 = exact basename, 60 = basename appears in the
    other id (handles "VibeNode" inside "Documents-VibeNode"), 0 otherwise.
    Case-insensitive throughout.
    """
    if not local_id or not remote_id or local_id == remote_id:
        return 0  # exact match isn't useful — that means no aliasing needed
    lb = _project_basename(local_id).lower()
    rb = _project_basename(remote_id).lower()
    if not lb or not rb:
        return 0
    if lb == rb:
        return 100
    li = local_id.lower()
    ri = remote_id.lower()
    if lb in ri or rb in li:
        return 60
    return 0


@bp.route("/api/kanban/projects/discover", methods=["POST"])
def projects_discover():
    """Enumerate distinct project_ids in the active backend, ranked vs. local.

    The empty-state "find tasks in cloud" button calls this. Returns one row
    per distinct project_id with a task count and a fuzzy-match score so the
    UI can lead with the obvious match (basename equal) and hide the rest
    behind a "show all" toggle. Works on either backend — even SQLite
    benefits if the user has worked on the same project from two paths.
    """
    try:
        repo = _get_repo()
        # Use the migrator's export_all to dump tasks; it's already abstract
        # over both backends and a one-time button click can afford the cost.
        from ..db.migrator import BackendMigrator
        mig = BackendMigrator()
        dump = mig.export_all(repo)

        # Count tasks by project_id. Empty board is the dominant case so
        # anything > 0 is interesting to surface.
        counts = {}
        for t in dump.get("tasks", []):
            pid = t.get("project_id") if isinstance(t, dict) else getattr(t, "project_id", None)
            if not pid:
                continue
            counts[pid] = counts.get(pid, 0) + 1

        # The "local" id is whatever the active project resolves to PRE-alias
        # — we want to compare against the user's actual folder, not against
        # an alias they've already adopted. Bypass resolve_project_alias here.
        local_id_raw = get_active_project()

        candidates = []
        for pid, n in counts.items():
            score = _score_project_match(local_id_raw, pid)
            candidates.append({
                "project_id": pid,
                "task_count": n,
                "basename": _project_basename(pid),
                "score": score,
            })
        # Sort: best score first, then most tasks. Ties broken alphabetically
        # for deterministic output.
        candidates.sort(key=lambda c: (-c["score"], -c["task_count"], c["project_id"]))

        return jsonify({
            "ok": True,
            "local_project_id": local_id_raw,
            "local_basename": _project_basename(local_id_raw),
            "candidates": candidates,
        })
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@bp.route("/api/kanban/projects/alias", methods=["POST"])
def projects_alias():
    """Save a permanent project_id alias for the current local project.

    Body: {"remote_project_id": "<id from /discover>"}.
    Writes kanban_config.json["project_id_aliases"][local_id] = remote_id.
    The alias takes effect immediately for subsequent kanban requests via
    app.config.resolve_project_alias(); the kanban repo singleton is reset
    so the next /board call queries the new project_id.

    POST {"remote_project_id": null} to clear the alias for the current
    local project (useful if the user picked the wrong match).
    """
    try:
        body = request.get_json(silent=True) or {}
        remote_id = body.get("remote_project_id")
        # Always derive local from the active project (pre-alias), never
        # accept it from the client — otherwise a misconfigured caller could
        # accidentally overwrite an unrelated alias.
        local_id = get_active_project()
        if not local_id:
            return jsonify({"ok": False, "error": "No active project"}), 400

        from ..config import get_kanban_config, save_kanban_config
        cfg = get_kanban_config()
        aliases = dict(cfg.get("project_id_aliases") or {})
        if remote_id:
            aliases[local_id] = remote_id
            msg = f"Aliased {local_id} -> {remote_id}"
        else:
            aliases.pop(local_id, None)
            msg = f"Cleared alias for {local_id}"
        cfg["project_id_aliases"] = aliases
        save_kanban_config(cfg)

        # The alias only changes which project_id we query — same backend,
        # same connection — so DON'T reset_repository() here (that re-opens
        # the default DB and breaks test isolation). Just bust the per-
        # project columns cache so the alias target gets its default
        # columns ensured on the next board render.
        invalidate_ensured_cache()

        return jsonify({"ok": True, "message": msg, "aliases": aliases})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


# ═══════════════════════════════════════════════════════════════════════════
# The Workflow queue and the orchestrator (src/web/workflow_queue.py)
# ═══════════════════════════════════════════════════════════════════════════

def _queue_projects():
    """The board's project id (alias-resolved, for tasks) and the sessions
    project (the encoded folder name, for transcripts), from one request."""
    from .sessions_api import _listing_project
    return _get_project_id(), _listing_project(_requested_project())


def _queue_sessions(repo, tasks, sessions_project):
    """task id -> the ids of the sessions linked to it, listed under the id the
    sidebar shows (a session linked under its launch id may since have been
    renamed)."""
    from ..session_store import _load_remaps_cached
    sm = current_app.session_manager
    aliases = dict(sm._id_aliases) if hasattr(sm, "_id_aliases") and isinstance(getattr(sm, "_id_aliases", None), dict) else {}
    for old_id, entry in _load_remaps_cached(sessions_project).items():
        if old_id not in aliases and entry.get("new_id"):
            aliases[old_id] = entry["new_id"]
    out = {}
    for t in tasks:
        ids = []
        for ts in repo.get_task_sessions(t.id):
            if ts.session_type != "session":
                continue
            sid = aliases.get(ts.session_id, ts.session_id)
            if sid not in ids:
                ids.append(sid)
        out[t.id] = ids
    return out


def _waits_view(board, folder, all_tasks):
    """What the queue's rows need to say what each task waits on
    (``task_waits.describe``), or None when nothing on the board waits and no
    Complete is on record, so a board without waits costs one file read."""
    from .. import task_autostart, task_waits
    data = task_waits.load(board)
    if not data["waits"] and not data["given"]:
        return None
    statuses = {t.id: t.status.value for t in all_tasks}
    titles = {t.id: t.title or "" for t in all_tasks if not t.parent_id}
    hold = ""
    if any(task_waits.released(data, tid, statuses) and tid not in data["started"] for tid in data["waits"]):
        try:
            hold = task_autostart.hold_reason(current_app.session_manager, task_autostart._cwd(folder or data["folder"]))
        except Exception:
            hold = ""
    return {"data": data, "statuses": statuses, "titles": titles, "hold": hold}


@bp.route("/api/queue")
def api_queue():
    """The Workflow queue: top-level tasks in the person's order, each with
    its status read off its sessions' summary cards, its subsessions (first
    level) and its sessions; plus the sessions no task owns."""
    from .. import workflow_queue as wq
    from .sessions_api import feed_items
    repo = _get_repo()
    project_id, sessions_project = _queue_projects()
    board = repo.get_board(project_id)
    all_tasks = [t for group in (board.get("tasks") or {}).values() for t in group]
    tasks = sorted((t.to_dict() for t in all_tasks if not t.parent_id), key=lambda t: t.get("position") or 0)
    children = {}
    for t in all_tasks:
        if t.parent_id:
            children.setdefault(t.parent_id, []).append(t.to_dict())
    for kids in children.values():
        kids.sort(key=lambda t: t.get("position") or 0)
    sessions = _queue_sessions(repo, all_tasks, sessions_project)
    filed = {sid for ids in sessions.values() for sid in ids}
    items = {it["session_id"]: it for it in feed_items(sessions_project)}
    rows = wq.build(tasks, children, sessions, items, wq.load_order(sessions_project),
                    waits=_waits_view(project_id, sessions_project, all_tasks))
    return jsonify({"project": sessions_project, "tasks": rows, "unfiled": wq.unfiled(items, filed)})


@bp.route("/api/queue/order", methods=["POST"])
def api_queue_order():
    """Save the person's order of the queue: ``{ids: [task ids, top first]}``."""
    from .. import workflow_queue as wq
    data = request.get_json(silent=True) or {}
    ids = data.get("ids")
    if not isinstance(ids, list):
        return jsonify({"error": "ids must be a list"}), 400
    _, sessions_project = _queue_projects()
    if not wq.save_order(sessions_project, ids):
        return jsonify({"error": "no project"}), 400
    return jsonify({"ok": True, "ids": wq.load_order(sessions_project)})


@bp.route("/api/queue/tasks/<task_id>/prompt")
def api_queue_prompt(task_id):
    """What a task's orchestrator session starts with: the task briefing plus
    the orchestrator contract (when to open a subsession, when a subagent is
    enough).  ``?session_id=`` is the id the browser will start it under, so
    the contract can name it."""
    from .. import workflow_queue as wq
    repo = _get_repo()
    task = repo.get_task(task_id)
    if task is None:
        return jsonify({"error": "Task not found"}), 404
    session_id = (request.args.get("session_id") or "").strip()
    try:
        context = build_task_context(repo, task_id, daemon_client=getattr(current_app, "session_manager", None))
    except ValueError:
        return jsonify({"error": "Task not found"}), 404
    return jsonify({
        "task_id": task_id, "name": task.title,
        "prompt": wq.ORCHESTRATOR_START,
        "system_prompt": context + "\n\n" + wq.orchestrator_prompt(task_id, session_id),
    })


@bp.route("/api/queue/tasks/<task_id>/subsessions", methods=["POST"])
def api_queue_subsession(task_id):
    """An orchestrator opens a subsession: a child task under its own (one
    level only), a fresh session for it in the project's folder, linked to
    the child, with the task briefing and the subsession brief.
    Body: ``{title, prompt, parent_session_id}``."""
    from .. import workflow_queue as wq
    from ..config import _decode_project
    from ..session_store import _resolve_remapped_id
    data = request.get_json(silent=True) or {}
    title = str(data.get("title") or "").strip()
    prompt = str(data.get("prompt") or "").strip()
    parent_sid = str(data.get("parent_session_id") or "").strip()
    if not title or not prompt:
        return jsonify({"error": "title and prompt are required"}), 400
    repo = _get_repo()
    task = repo.get_task(task_id)
    if task is None:
        return jsonify({"error": "Task not found"}), 404
    if task.parent_id:
        return jsonify({"error": "A subsession never opens subsessions: this task is itself a part of another."}), 409
    project_id, sessions_project = _queue_projects()
    now = datetime.now(timezone.utc).isoformat()
    child = repo.create_task(Task(
        id=str(uuid_mod.uuid4()), project_id=project_id, parent_id=task_id, title=title[:200],
        description=prompt[:4000], verification_url="", status=TaskStatus.NOT_STARTED,
        position=repo.get_next_position(project_id, "not_started"), depth=1, created_at=now, updated_at=now))
    sm = current_app.session_manager
    new_id = str(uuid_mod.uuid4())
    if parent_sid:
        parent_sid = _resolve_remapped_id(parent_sid, sessions_project) or parent_sid
    try:
        context = build_task_context(repo, child.id, daemon_client=sm)
    except ValueError:
        context = ""
    result = sm.start_session(
        session_id=new_id, prompt=prompt, cwd=_decode_project(sessions_project) if sessions_project else "",
        name=title[:80], session_type="subsession", parent_session_id=parent_sid or None,
        subsession_origin_turn=0, system_prompt=(context + "\n\n" if context else "") + wq.subsession_brief(task_id, title))
    if not (isinstance(result, dict) and result.get("ok")):
        err = result.get("error") if isinstance(result, dict) else "could not start the session"
        return jsonify({"error": err or "could not start the session", "task_id": child.id}), 502
    repo.link_session(child.id, new_id, "session")
    try:
        child = handle_session_start(repo, child.id, session_id=new_id)
    except Exception:
        child = repo.get_task(child.id)
    _emit("kanban_task_created", child)
    return jsonify({"ok": True, "task_id": child.id, "session_id": new_id, "parent_task_id": task_id})


# ═══════════════════════════════════════════════════════════════════════════
# Tasks that wait on tasks (src/web/task_waits.py, src/web/task_autostart.py)
# ═══════════════════════════════════════════════════════════════════════════

def _waits_board(repo, task):
    from .. import task_autostart
    return task_autostart.board_view(repo, task.project_id)


def unblocks_by_session(sessions_project):
    """session id -> how many unfinished tasks wait, directly or through
    others, on the task that session works for (its own task, or the task
    its part belongs to).  Empty when nothing on the board waits; the board
    is read only then."""
    from .. import task_waits
    from ..config import resolve_project_alias
    board = resolve_project_alias(sessions_project)
    data = task_waits.load(board)
    if not data["waits"]:
        return {}
    repo = _get_repo()
    got = repo.get_board(board)
    all_tasks = [t for group in (got.get("tasks") or {}).values() for t in group]
    statuses = {t.id: t.status.value for t in all_tasks}
    waited_on = {u for ids in data["waits"].values() for u in ids}
    counts = {u: len([d for d in task_waits.unblocks_all(data["waits"], u)
                      if statuses.get(d) not in (task_waits.COMPLETE, None)]) for u in waited_on}
    relevant = [t for t in all_tasks if t.id in counts or t.parent_id in counts]
    top_of = {t.id: (t.id if t.id in counts else t.parent_id) for t in relevant}
    out = {}
    for tid, sids in _queue_sessions(repo, relevant, sessions_project).items():
        n = counts.get(top_of.get(tid), 0)
        for sid in sids:
            if n > out.get(sid, 0):
                out[sid] = n
    return out


@bp.route("/api/queue/tasks/<task_id>/waits")
def api_task_waits(task_id):
    """What a task waits on and what it unblocks, plus the tasks it could
    wait on without making a circle (for a picker)."""
    from .. import task_waits
    repo = _get_repo()
    task = repo.get_task(task_id)
    if task is None:
        return jsonify({"error": "Task not found"}), 404
    view = _waits_board(repo, task)
    data = task_waits.load(task.project_id)
    out = task_waits.describe(data, task_id, view["statuses"], view["tops"], view["has_session"](task_id))
    current = data["waits"].get(task_id) or []
    out["task_id"] = task_id
    out["can_wait"] = task_id in view["tops"]
    out["candidates"] = [
        {"id": tid, "title": title, "status": view["statuses"].get(tid), "waits": tid in current}
        for tid, title in view["tops"].items()
        if tid != task_id and not task_waits.circle(data["waits"], task_id, [tid])]
    return jsonify(out)


@bp.route("/api/queue/tasks/<task_id>/waits", methods=["POST"])
def api_task_waits_save(task_id):
    """Save what a task waits on: ``{waits_on: [task ids]}`` (an empty list
    clears it).  A circular wait is refused (409) with the tasks that form
    it; nothing is saved then.  Saving starts nothing: an automatic start
    follows a Complete given after the list was saved."""
    from .. import task_waits
    repo = _get_repo()
    task = repo.get_task(task_id)
    if task is None:
        return jsonify({"error": "Task not found"}), 404
    data = request.get_json(silent=True) or {}
    view = _waits_board(repo, task)
    board, folder = _board_and_folder(task)
    saved, err = task_waits.set_waits(board, task_id, data.get("waits_on"), view["tops"], folder=folder)
    if err:
        return jsonify(err), 409 if err.get("code") == "circle" else 400
    out = task_waits.describe(task_waits.load(board), task_id, view["statuses"], view["tops"],
                              view["has_session"](task_id))
    out.update({"ok": True, "task_id": task_id})
    _emit("kanban_task_updated", task)
    return jsonify(out)


@bp.route("/api/queue/tasks/<task_id>/confirm-complete", methods=["POST"])
def api_task_confirm_complete(task_id):
    """The person confirms a Complete a session gave, so it meets the waits
    on this task and starts what that releases.  Taken only from the app's
    own page (``person_only``): this route exists for that one button."""
    from .. import task_autostart, task_waits
    from ..person_only import COMPLETE, from_the_page
    if not from_the_page(COMPLETE):
        return jsonify({"error": "Confirming a Complete is a button for a person, on DevelopNode's page.",
                        "code": "person_only"}), 403
    repo = _get_repo()
    task = repo.get_task(task_id)
    if task is None:
        return jsonify({"error": "Task not found"}), 404
    if task.status != TaskStatus.COMPLETE:
        return jsonify({"error": "This task is not Complete."}), 409
    board, folder = _board_and_folder(task)
    task_waits.confirm(board, task_id)
    task_autostart._in_background(current_app._get_current_object(), board, folder)
    _emit("kanban_task_updated", task)
    return jsonify({"ok": True, "task_id": task_id})
