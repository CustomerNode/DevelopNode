"""
Git status and sync routes.
"""

import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from ..platform_utils import NO_WINDOW as _NO_WINDOW

from flask import Blueprint, jsonify, request, Response

from ..git_ops import get_git_cache, refresh_if_idle, do_git_sync, sync_steps
from ..config import get_active_project, _decode_project, _sessions_dir, _CLAUDE_PROJECTS
from ..mobile_auth import local_only

bp = Blueprint('git_api', __name__)


@bp.route("/api/git-status")
def api_git_status():
    # Return cached result instantly; trigger a refresh in background
    refresh_if_idle()
    return jsonify(get_git_cache())


@bp.route("/api/git-changes")
def api_git_changes():
    """What an Update brings in and a Publish sends out, by area (src/web/change_areas.py)."""
    from ..change_areas import changes
    from ..git_ops import _VIBENODE_DIR
    return jsonify(changes(_VIBENODE_DIR))


@bp.route("/api/git-sync", methods=["POST"])
def api_git_sync():
    data = request.get_json() or {}
    action = data.get("action", "both")
    confirm_branch = bool(data.get("confirm_branch", False))
    # "What changed" (one line, optional) and the publish gate outcome both
    # go into the commit message (src/web/git_ops.py build_commit_message).
    summary = str(data.get("summary") or "")
    gate = data.get("gate") if isinstance(data.get("gate"), dict) else None
    result = do_git_sync(action, confirm_branch=confirm_branch,
                         summary=summary, gate=gate)
    # Include the freshly-updated git status so the frontend can use it
    # directly instead of making a separate poll that might race.
    result["git_status"] = get_git_cache()
    return jsonify(result)


# The newest streamed sync, kept so a page that reloads mid-run (the minimized
# Publish pill) can pick the run up again: /api/git-sync-job.
_job_lock = threading.Lock()
_job = None


# A sync still running is never started twice: two tabs (or a tab and its own
# reload) would commit and push at once.  Past this age a run without a result
# is taken for dead and no longer blocks.
_JOB_BUSY_MAX_S = 30 * 60


def _new_job(action, steps):
    """The new run, or None while another one is still running."""
    global _job
    with _job_lock:
        if (_job is not None and _job["result"] is None
                and time.time() - _job["started_at"] < _JOB_BUSY_MAX_S):
            return None
        _job = {"id": uuid.uuid4().hex[:12], "action": action, "steps": steps,
                "events": [], "result": None, "started_at": time.time()}
        return _job


@bp.route("/api/git-sync-job")
def api_git_sync_job():
    """The newest streamed sync: its steps, its events from ``since`` on, and
    its result once it has one.  ``{"job": null}`` when none ran since the web
    server started."""
    try:
        since = max(0, int(request.args.get("since") or 0))
    except ValueError:
        since = 0
    with _job_lock:
        job = _job
        if job is None:
            return jsonify({"job": None})
        return jsonify({"job": job["id"], "action": job["action"], "steps": job["steps"],
                        "events": job["events"][since:], "count": len(job["events"]),
                        "done": job["result"] is not None, "result": job["result"]})


@bp.route("/api/git-sync-stream", methods=["POST"])
def api_git_sync_stream():
    """The same sync as /api/git-sync, reporting each step as it starts.

    One JSON object per line: ``{"type": "steps", "steps": [{key, label}]}``
    first, then ``{"type": "step", "key": ...}`` as each step begins and
    ``{"type": "detail", "key", "text", "pct"}`` while it runs (what it is
    doing right now, and how far through the step when known), then
    ``{"type": "done", "result": {...}}`` with exactly what /api/git-sync
    returns.  The sync runs on its own thread, so a reader that goes away never
    stops it half way.
    """
    import json
    import queue
    import threading

    data = request.get_json() or {}
    action = data.get("action", "both")
    confirm_branch = bool(data.get("confirm_branch", False))
    summary = str(data.get("summary") or "")
    gate = data.get("gate") if isinstance(data.get("gate"), dict) else None
    events = queue.Queue()
    steps = [{"key": k, "label": label} for k, label in sync_steps(action)]
    job = _new_job(action, steps)
    if job is None:
        with _job_lock:
            running = _job["id"] if _job else None
        return jsonify({"ok": False, "busy": True, "job": running,
                        "messages": ["Another sync is already running."]}), 409

    def put(ev):
        with _job_lock:
            job["events"].append(ev)
        events.put(ev)

    def report(key, text=None, pct=None):
        if text is None:
            put({"type": "step", "key": key})
        else:
            put({"type": "detail", "key": key, "text": text, "pct": pct})

    def run():
        try:
            result = do_git_sync(action, confirm_branch=confirm_branch, summary=summary, gate=gate,
                                 progress=report)
        except Exception as e:   # the dialog must always get an answer
            result = {"ok": False, "messages": ["Could not complete: " + str(e)]}
        result["git_status"] = get_git_cache()
        with _job_lock:
            job["result"] = result
        put({"type": "done", "result": result})

    threading.Thread(target=run, name="git-sync-stream", daemon=True).start()

    def generate():
        yield json.dumps({"type": "steps", "steps": steps, "job": job["id"]}) + "\n"
        while True:
            ev = events.get()
            yield json.dumps(ev) + "\n"
            if ev["type"] == "done":
                return

    return Response(generate(), mimetype="application/x-ndjson",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@bp.route("/api/git-scan")
def api_git_scan():
    """Run deterministic security scan on uncommitted/staged files."""
    from ..git_scanner import scan_staged_files
    return jsonify(scan_staged_files())


@bp.route("/api/git-scan-stream")
def api_git_scan_stream():
    """SSE endpoint — streams real file-by-file scan progress.

    A clean result is remembered with a fingerprint of the files, taken before
    and after the check, so the publish that follows can skip reading the same
    files again (src/web/scan_pass.py).
    """
    import json
    from ..git_scanner import scan_staged_files_stream
    from .. import scan_pass
    from ..config import _VIBENODE_DIR

    def generate():
        before = scan_pass.fingerprint(_VIBENODE_DIR)
        for line in scan_staged_files_stream():
            try:
                ev = json.loads(line)
            except ValueError:
                ev = {}
            if ev.get("type") == "done":
                if ev.get("ok"):
                    scan_pass.record_clean(_VIBENODE_DIR, before, scan_pass.fingerprint(_VIBENODE_DIR),
                                           int(ev.get("files_scanned") or 0))
                else:
                    scan_pass.forget()
            yield f"data: {line}\n\n"

    return Response(generate(), mimetype='text/event-stream',
                    headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})


@bp.route("/api/project-git-status")
def project_git_status():
    """Get git status for the active project directory (not the GUI app)."""
    try:
        # Resolve the active project's filesystem path
        proj = get_active_project()
        if proj:
            proj_path = Path(_decode_project(proj))
        else:
            sd = _sessions_dir(project=proj)
            if sd != _CLAUDE_PROJECTS:
                proj_path = Path(_decode_project(sd.name))
            else:
                proj_path = Path.cwd()

        if not proj_path.is_dir():
            return jsonify({"is_git": False, "error": "Project directory not found"})

        proj_str = str(proj_path)

        # Check if it's a git repo
        check = subprocess.run(
            ["git", "-C", proj_str, "rev-parse", "--is-inside-work-tree"],
            capture_output=True, text=True, timeout=5, creationflags=_NO_WINDOW,
        )
        if check.returncode != 0:
            return jsonify({"is_git": False, "project_path": proj_str})

        # Get current branch
        branch = ""
        try:
            br = subprocess.run(
                ["git", "-C", proj_str, "branch", "--show-current"],
                capture_output=True, text=True, timeout=5, creationflags=_NO_WINDOW,
            )
            if br.returncode == 0:
                branch = br.stdout.strip()
        except Exception:
            pass

        # Get dirty file count
        dirty_count = 0
        try:
            st = subprocess.run(
                ["git", "-C", proj_str, "status", "--porcelain"],
                capture_output=True, text=True, timeout=5, creationflags=_NO_WINDOW,
            )
            if st.returncode == 0:
                lines = [l for l in st.stdout.splitlines() if l.strip()]
                dirty_count = len(lines)
        except Exception:
            pass

        # Get recent commits
        recent_commits = []
        try:
            lg = subprocess.run(
                ["git", "-C", proj_str, "log", "--oneline", "-5"],
                capture_output=True, text=True, timeout=5, creationflags=_NO_WINDOW,
            )
            if lg.returncode == 0:
                for line in lg.stdout.strip().splitlines():
                    line = line.strip()
                    if line:
                        parts = line.split(" ", 1)
                        recent_commits.append({
                            "hash": parts[0],
                            "message": parts[1] if len(parts) > 1 else "",
                        })
        except Exception:
            pass

        return jsonify({
            "is_git": True,
            "branch": branch,
            "dirty_count": dirty_count,
            "recent_commits": recent_commits,
            "project_path": proj_str,
        })

    except Exception as e:
        return jsonify({"is_git": False, "error": str(e)}), 500


# ── Download code (System → Download code) ───────────────────────────────────
# Owner only: the listing runs a command, and the zip is every code file.

@bp.route("/api/code-download/info")
@local_only
def api_code_download_info():
    """Whether a download can be built right now, asked when the pane opens,
    so the button is switched off with the reason and a tap never saves an
    error message under the zip's name."""
    from ..code_download import CodeDownloadError, list_files
    from ..git_ops import _VIBENODE_DIR
    try:
        files = list_files(_VIBENODE_DIR)
    except CodeDownloadError as e:
        return jsonify({"ok": False, "error": str(e)})
    return jsonify({"ok": True, "files": len(files)})


@bp.route("/api/code-download")
@local_only
def api_code_download():
    """One zip of this app's code as it is on disk now (src/web/code_download.py)."""
    import io
    from flask import send_file
    from ..code_download import DOWNLOAD_NAME, CodeDownloadError, build_zip
    from ..git_ops import _VIBENODE_DIR
    buf = io.BytesIO()
    try:
        build_zip(_VIBENODE_DIR, buf)
    except CodeDownloadError as e:
        return Response(str(e), status=503, mimetype="text/plain")
    buf.seek(0)
    resp = send_file(buf, mimetype="application/zip", as_attachment=True,
                     download_name=DOWNLOAD_NAME, max_age=0)
    resp.headers["Cache-Control"] = "no-store"
    return resp
