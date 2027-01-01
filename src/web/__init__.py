"""
VibeNode Flask application factory.
"""

import gzip as _gzip
import logging as _logging
import os as _os
import sys as _sys

from flask import Flask, request
from flask_socketio import SocketIO

from .config import _VIBENODE_DIR

socketio = SocketIO()

# --- SpeechNode (extracted package: github.com/CustomerNode/SpeechNode) ---
# Prefer a real install; fall back to the sibling source checkout next to the repo.
# Reuse VibeNode's existing model/venv cache so consuming the package never triggers
# a re-download. (Mounted via register_speechnode() in create_app.)
try:
    import speechnode  # noqa: F401
except ImportError:
    _sn_src = _VIBENODE_DIR.parent / "SpeechNode"
    if _sn_src.is_dir():
        _sys.path.insert(0, str(_sn_src))
_os.environ.setdefault("SPEECHNODE_MODEL_DIR", str(_VIBENODE_DIR / ".cache" / "speechnode-models"))
_os.environ.setdefault("SPEECHNODE_VENV_DIR", str(_VIBENODE_DIR / ".cache" / "speechnode-venv"))


# Files served from /static as downloads, with the type every browser knows
# (Windows' registry names .zip application/x-zip-compressed, which iOS does
# not save).  PDFs and pictures stay viewable: they are not here.
_DOWNLOAD_TYPES = {
    ".zip": "application/zip",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".7z": "application/x-7z-compressed",
    ".gz": "application/gzip",
    ".tgz": "application/gzip",
}


# ── Compression for other devices ──────────────────────────────────────────
# The page reaches the phone through Mobile Command (a tailnet proxy), which
# sends what it gets as it gets it: the session list alone was 0.5 MB of JSON
# and a first load ~2 MB of scripts, all uncompressed.  gzip shrinks text ~9x
# for ~3 ms of CPU per 0.5 MB.  A browser on this machine reads over loopback,
# where the bytes cost nothing, so its responses are left as they were.
# GET and HEAD get the same headers, and a 200 and its 304 the same tag; a
# body that is not compressed keeps its strong tag (If-Range needs one).
# Ranges and already-encoded bodies are never touched, and the only streamed
# body ever read is a file of known size (``_is_file_body``): a generator is
# never run to be compressed.
_COMPRESSIBLE = frozenset({
    "application/json", "text/html", "text/css", "text/javascript",
    "application/javascript", "image/svg+xml", "text/plain", "text/markdown",
})
_COMPRESS_MIN_BYTES = 1400          # under one packet: nothing to win
_COMPRESS_MAX_BYTES = 16 << 20      # larger is a download, not a page load
_COMPRESS_LEVEL = 5                 # ~level 6's size at ~70% of its time


def _weaken_etag(response):
    # One tag names both encodings of the file: weak, so a revalidation
    # (If-None-Match compares weakly) still answers 304.
    etag, weak = response.get_etag()
    if etag and not weak:
        response.set_etag(etag, weak=True)


def _is_file_body(response) -> bool:
    """A body ``send_file`` streams from a file of known size."""
    from werkzeug.wsgi import FileWrapper
    kinds = (FileWrapper,)
    custom = request.environ.get("wsgi.file_wrapper")
    if isinstance(custom, type):
        kinds += (custom,)
    return (response.direct_passthrough and response.content_length is not None
            and isinstance(response.response, kinds))


def compress_for_remote(response):
    try:
        if (request.method not in ("GET", "HEAD")
                or response.headers.get("Content-Encoding")
                or response.mimetype not in _COMPRESSIBLE
                or "no-transform" in (response.headers.get("Cache-Control") or "")):
            return response
        from .mobile_auth import request_is_local
        if request_is_local():
            return response
        # From here the encoding follows Accept-Encoding, gzip or not.
        response.vary.add("Accept-Encoding")
        if not request.accept_encodings["gzip"]:
            return response
        if request.headers.get("Range") or response.status_code not in (200, 304):
            return response
        # Whether a body is compressed is decided from what a 200 and its 304
        # both carry (type, size, kind of body), never from gzip's outcome, so
        # a 304 names the same tag as its 200: weak when compressed, the
        # original strong tag otherwise.
        if response.is_streamed and not _is_file_body(response):
            return response
        size = response.content_length
        if size is None:
            size = len(response.get_data())
        if not (_COMPRESS_MIN_BYTES <= size <= _COMPRESS_MAX_BYTES):
            return response
        _weaken_etag(response)
        if response.status_code != 200:
            return response
        response.direct_passthrough = False
        response.set_data(_gzip.compress(response.get_data(), compresslevel=_COMPRESS_LEVEL, mtime=0))
        response.headers["Content-Encoding"] = "gzip"
    except Exception:
        _logging.getLogger("app").exception("compression skipped")
    return response


def create_app(testing=False) -> Flask:
    """Create and configure the Flask application.

    Args:
        testing: If True, skip all background services (daemon, git fetch,
                 compose watcher, session cleanup). Used by pytest so tests
                 don't spawn hundreds of threads and daemon connections.
    """
    app = Flask(
        __name__,
        template_folder=str(_VIBENODE_DIR / "src" / "web" / "templates"),
        static_folder=str(_VIBENODE_DIR / "src" / "web" / "static"),
    )
    app.config["TEMPLATES_AUTO_RELOAD"] = True

    if testing:
        app.config["TESTING"] = True

    # Initialize SocketIO with threading mode (Flask's default).
    # Origins: the same predicate handle_connect applies (src/web/mobile_auth.py):
    # loopback on any port, or the Mobile Command host. Was '*'.
    from . import mobile_auth
    socketio.init_app(app, async_mode='threading',
                      cors_allowed_origins=mobile_auth.origin_allowed)
    # Paired-tier gate for every page and /api/* route (local callers and the
    # pairing cookie pass; see src/web/mobile_auth.py). Installed in test mode too,
    # so the tests drive the real gate.
    mobile_auth.install(app)

    if not testing:
        # Connect to the session daemon (runs in a separate process)
        from .daemon_client import DaemonClient
        app.session_manager = DaemonClient()
        app.session_manager.start(socketio, app=app)

        # Register WebSocket event handlers
        from .routes.ws_events import register_ws_events
        register_ws_events(socketio, app)
    else:
        # In test mode, provide a no-op session manager stub so routes
        # that reference app.session_manager don't crash on attribute access.
        from unittest.mock import MagicMock
        app.session_manager = MagicMock()
        # Sane defaults for the daemon-state accessors that /api/sessions and
        # the live endpoints iterate/serialize.  A bare MagicMock auto-returns
        # child MagicMocks, which are truthy and non-JSON-serializable — so
        # without these the subsession-decoration and restart-memory overlays
        # leak a MagicMock into the session list and jsonify() raises.  These
        # are the "no live/dormant sessions" defaults (routes then fall through
        # to file-based logic); individual tests override as needed.
        app.session_manager.has_session.return_value = False
        app.session_manager.get_all_states.return_value = []
        app.session_manager.get_dormant_states.return_value = {}
        app.session_manager.get_entry_count.return_value = 0

    # Register blueprints
    from .routes.main import bp as main_bp
    from .routes.sessions_api import bp as sessions_bp
    from .routes.project_api import bp as project_bp
    from .routes.git_api import bp as git_bp
    from .routes.live_api import bp as live_bp
    from .routes.analysis_api import bp as analysis_bp
    from .routes.auth_api import bp as auth_bp
    from .routes.kanban_api import bp as kanban_bp
    from .routes.kanban_report_api import bp as kanban_reports_bp
    from .routes.compose_api import bp as compose_bp
    from .routes.test_api import bp as test_bp
    from .routes.admin_api import bp as admin_bp
    from .routes.watchdog_api import bp as watchdog_bp
    from .routes.mobile_api import bp as mobile_bp
    from .routes.preview_api import bp as preview_bp
    from .routes.chatgpt_api import bp as chatgpt_bp
    from .routes.search_api import bp as search_bp
    from .routes.jobs_api import bp as jobs_bp
    from .routes.usage_pace_api import bp as usage_pace_bp
    from .routes.disk_api import bp as disk_bp
    from .routes.pace_api import bp as pace_bp
    from .routes.orgs_api import bp as orgs_bp
    from .routes.fleet_api import bp as fleet_bp
    from .routes.records_api import bp as records_bp
    from .routes.voice_words_api import bp as voice_words_bp
    from .routes.inbox_api import bp as inbox_bp
    from .routes.freshness_api import bp as freshness_bp
    from .routes.push_api import bp as push_bp

    app.register_blueprint(main_bp)
    app.register_blueprint(sessions_bp)
    app.register_blueprint(project_bp)
    app.register_blueprint(git_bp)
    app.register_blueprint(live_bp)
    app.register_blueprint(analysis_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(kanban_bp)
    app.register_blueprint(kanban_reports_bp)
    app.register_blueprint(compose_bp)
    app.register_blueprint(test_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(watchdog_bp)
    app.register_blueprint(mobile_bp)
    app.register_blueprint(preview_bp)
    app.register_blueprint(chatgpt_bp)
    app.register_blueprint(search_bp)
    app.register_blueprint(jobs_bp)
    app.register_blueprint(usage_pace_bp)
    app.register_blueprint(disk_bp)
    app.register_blueprint(pace_bp)
    app.register_blueprint(orgs_bp)
    app.register_blueprint(fleet_bp)
    app.register_blueprint(records_bp)
    app.register_blueprint(voice_words_bp)
    app.register_blueprint(inbox_bp)
    app.register_blueprint(freshness_bp)
    app.register_blueprint(push_bp)

    # SpeechNode (extracted package) — mount its routes + serve its web assets.
    # Optional: if the package isn't importable, VibeNode still runs (voice off).
    try:
        from speechnode.flask import register_speechnode
        import speechnode as _speechnode
        register_speechnode(app)                       # /api/speechnode/*
        from flask import send_from_directory as _sfd
        _sn_web = _speechnode.web_dir()

        @app.route("/speechnode/<path:filename>")
        def _speechnode_assets(filename):              # serves speechnode.js / speechnode.css
            return _sfd(_sn_web, filename)

        # Pre-warm: if the model was already installed before this restart, start
        # reloading it into memory NOW (in the background) rather than waiting for
        # the first client poll. The web-server restart animation takes ~5-10s, so
        # the model is often warm again before the user can even try to use voice.
        # start_install() is idempotent and thread-safe — safe to call at startup.
        #
        # Never in a test app: the model is loaded by native code on a daemon
        # thread, and a process that exits while that load is running dies with
        # SIGABRT ("terminate called without an active exception", exit 134).
        # A short pytest run that built an app in its last second ended that
        # way after every test had passed.
        try:
            from speechnode import engine as _sn_engine
            if not testing and _sn_engine._deps_available():
                _sn_engine.start_install()
                _logging.getLogger("app").info("SpeechNode: pre-warming model after restart.")
        except Exception:
            pass  # best-effort; client-side polling handles it if this fails
    except Exception as _e:                            # noqa: BLE001
        _logging.getLogger("app").warning("SpeechNode unavailable: %s", _e)

    if not testing:
        # Git runs the Publish scan on every commit and push of this public
        # repository, from any tool (src/web/git_hook.py).
        try:
            from .git_hook import ensure_installed
            _logging.getLogger("app").info("git hooks: %s", ensure_installed())
        except Exception as _e:                        # noqa: BLE001
            _logging.getLogger("app").warning("git hooks not set: %s", _e)

        # PERF-CRITICAL: Startup-only cleanup — do NOT call from all_sessions() or per-request paths. See CLAUDE.md #13.
        # Prune stale utility session JSONL files (>24h) — once at startup,
        # not on every /api/sessions request.
        from .config import _cleanup_system_sessions, _cleanup_aititle_orphans
        _cleanup_system_sessions()

        # Prune ai-title-only JSONL orphans created when the CLI auto-titles
        # a session but the conversation never lands on disk under that ID
        # (CLI death mid-write after a delete, or SDK session-ID remap).
        # Without this sweep these files accumulate and surface in the
        # sidebar as bare-UUID "empty chats".  Startup-only — same hot-path
        # rule as _cleanup_system_sessions.
        try:
            n = _cleanup_aititle_orphans()
            if n:
                _logging.getLogger("app").info(
                    "Pruned %d ai-title-only orphan JSONL file(s) at startup", n
                )
        except Exception:
            _logging.getLogger("app").exception("ai-title orphan cleanup failed")

        # Finish a move onto the src layout on this computer even when the
        # post-Update step could not run (an older server pulled it): keep the
        # old file spots working for processes started before, re-point the
        # sign-in entries and the end-of-turn hook, restore the private notes.
        # Idempotent and off the request path.
        def _settle_layout():
            try:
                from . import post_update as _pu
                out = {"bridge": _pu.bridge_old_layout(), "entries": _pu.repoint_entries(),
                       "private_notes": _pu.restore_private_notes()}
                _logging.getLogger("app").info("layout settle: %s", out)
            except Exception:
                _logging.getLogger("app").exception("layout settle failed")
        import threading as _threading
        _threading.Thread(target=_settle_layout, daemon=True, name="layout-settle").start()

        # Start background git fetch at startup
        from .git_ops import start_bg_fetch
        start_bg_fetch()

        # Start compose-context.json file watcher for real-time board pushes
        from .compose.watcher import start_compose_watcher
        start_compose_watcher(socketio, app)
        from .auto_namer import start_auto_namer; start_auto_namer(app)  # names untitled sessions (src/web/auto_namer.py); never in a test app
        # One-line project descriptions for the project hover (src/web/project_descriptions.py); never in a test app.
        from .project_descriptions import start_describer; start_describer(app)
        # A full test run by itself once editing is quiet, so Publish can
        # reuse it (src/web/test_prewarm.py, src/web/gate_reuse.py); never in a test app.
        from .test_prewarm import start_test_prewarm; start_test_prewarm(app)
        # The Session Engine restarts itself once idle when its code is
        # outdated; no banner asks.
        from .engine_freshness import start_auto_restart; start_auto_restart(app)
        # The web server restarts itself once its changed code has settled and
        # nothing is busy (off unless web_auto_restart is true).
        from .web_freshness import start as start_web_freshness; start_web_freshness(app, socketio)
        # Phone alerts with the app closed (src/web/push.py); only to devices that opted in.
        from .push import start as _push_start; _push_start(app, socketio)
        # Weekly usage pace pop-ups (src/web/usage_pace.py); never in a test app.
        from .usage_pace import start as start_usage_pace; start_usage_pace(app, socketio)
        # Captures the ChatGPT bridge keeps of a send that went wrong expire
        # whether or not ChatGPT is used (src/web/chatgpt_bridge.py); never in a test app.
        from . import chatgpt_bridge as _cgb
        _threading.Thread(target=_cgb.keep_captures_pruned, args=(_threading.Event(),),
                          daemon=True, name="chatgpt-capture-keeper").start()
        # Tasks that wait on tasks: a released task held back (the cap on working
        # sessions, a usage warning) is tried again (src/web/task_autostart.py); never in a test app.
        from .task_autostart import start as start_task_waits; start_task_waits(app)
        # The brief's capability-ledger line, computed in the background at most
        # every 6 h when a brief finds it missing or old (src/web/morning_brief.py).
        from .morning_brief import start as start_brief; start_brief(app, socketio)
        # Disk cap: frees disk when sessions and Trash take more than the cap
        # set in the usage panel (src/web/disk_cleanup.py); never in a test app.
        from .disk_cleanup import start_cap_watch; from .config import _CLAUDE_PROJECTS as _cp; start_cap_watch(app, socketio, _cp)
        # 5-hour pacing: a self-set 5-hour limit from the weekly one (src/web/pace_5h.py).
        from .pace_5h import start as start_pace_5h; start_pace_5h(app, socketio)
        # Phone a Friend: post shared threads, pick up friends' messages, ping
        # on a new call (src/web/orgs/phone.py); quiet when not in an org.
        from .orgs.phone import start as start_phone_a_friend; start_phone_a_friend(app, socketio)

        # Mobile Command: if the user left phone access ON, re-establish the private
        # tailnet bridge (tailscale serve) now so it persists across restarts —
        # mirrors the Persistent Storage "set once, always works" behavior.
        # Best-effort and silent; no-ops when disabled or Tailscale is unavailable.
        try:
            from . import mobile_command
            mobile_command.rearm()
        except Exception:
            _logging.getLogger("app").exception("Mobile Command rearm failed (non-fatal)")

    # Auto cache-busting: {{ versioned_static('js/app.js') }} → /static/js/app.js?v=<mtime>
    @app.context_processor
    def _static_cache_buster():
        def versioned_static(filename):
            filepath = _os.path.join(app.static_folder, filename)
            try:
                mtime = int(_os.path.getmtime(filepath))
            except OSError:
                mtime = 0
            return f"/static/{filename}?v={mtime}"
        return dict(versioned_static=versioned_static)

    # Baseline for send_file; the after_request below sets the real policy.
    app.config['SEND_FILE_MAX_AGE_DEFAULT'] = 0

    # Registered before the cache policy below, so it runs AFTER it (Flask
    # runs after_request hooks in reverse) and sees the final headers.
    @app.after_request
    def _compress_for_remote(response):
        return compress_for_remote(response)

    @app.after_request
    def _static_cache_policy(response):
        if request.path.startswith('/static/'):
            # A ?v= URL came from versioned_static() and is content-addressed by
            # mtime: the URL cannot outlive the bytes it names, so the response
            # is safe to cache permanently.  This is what stops the browser
            # re-downloading ~2 MB of JS on every load -- previously 'no-store'
            # forbade keeping a copy at all, which defeated the whole point of
            # stamping the URL in the first place.
            #
            # Only for a 200: a 404/500 with a ?v= on it must never be pinned
            # into the cache for a year.
            if request.args.get('v') and response.status_code == 200:
                response.headers['Cache-Control'] = (
                    'public, max-age=31536000, immutable')
                response.headers.pop('Pragma', None)
                response.headers.pop('Expires', None)
            else:
                # Un-versioned asset: still always revalidate, but 'no-cache'
                # (revalidate, then 304 with an empty body) instead of
                # 'no-store' (re-ship the whole file).  Identical freshness.
                response.headers['Cache-Control'] = 'no-cache'
                response.headers['Pragma'] = 'no-cache'
                response.headers['Expires'] = '0'
            # A file a summary card hands over as a Download (deliverable.files)
            # is SAVED, never shown: iPhone Safari would not save a .zip the
            # server sent "inline" as Windows' own type
            # (application/x-zip-compressed, from the registry), so the
            # Download button did nothing on the phone.
            ext = _os.path.splitext(request.path)[1].lower()
            if ext in _DOWNLOAD_TYPES and response.status_code in (200, 206):
                name = _os.path.basename(request.path)
                response.headers['Content-Type'] = _DOWNLOAD_TYPES[ext]
                response.headers['Content-Disposition'] = f'attachment; filename="{name}"'
        elif response.mimetype == 'text/html':
            # The SPA shell must revalidate every load. Without this the browser
            # (esp. iOS Safari / home-screen PWA) serves a cached HTML that points
            # at stale cache-busted JS/CSS — so fixes never reach the device even
            # though versioned_static changed the ?v= for the assets.
            response.headers['Cache-Control'] = 'no-cache, must-revalidate'
            response.headers['Pragma'] = 'no-cache'
        return response

    return app
