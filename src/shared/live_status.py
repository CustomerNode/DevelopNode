"""When is a changed file live?

Each part of the app picks up a change at a different moment: an open tab
reloads a changed page file by itself, the web server and the Session Engine
keep the Python they started with until they restart, a few engine files are
reloaded while the engine runs, and a script run from the command line reads
its code fresh every time.  ``classify()`` says which of those a file is, and
``report()`` turns a list of changed files into one sentence a person can act
on.

This module imports nothing from ``web`` or ``engine`` (``tests/test_layering.py``),
so the engine's hot-reload lists are copied here.  ``tests/test_live_status.py``
holds them equal to the lists the engine itself uses.

Run from ``src``::

    python -m shared.live_status <path> [<path> ...]

It asks the running web server when it started (``GET /api/web/status``) and
reads what the Session Engine loaded from ``data/engine_code.json``; when
either cannot be read it answers from the kind of file alone.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ENGINE_RECORD = ROOT / "data" / "engine_code.json"

# Engine files the running engine reloads by itself once they change:
# * src/engine/smart_termination_live.py ``FILES`` (the end-of-turn rules);
# * src/engine/smart_termination.py, which reloads ``turn_scan`` and the
#   ``turn_tests`` / ``risk_review`` gates as they are on disk at each use;
# * src/engine/health_monitor.py ``HOT_RELOAD_MODULES`` (the watchdog), a
#   superset of src/web/engine_freshness.py ``HOT_RELOAD_FILES``.
ENGINE_HOT = frozenset({
    "src/engine/stop_plugins/__init__.py",
    "src/engine/freeform_rules.py",
    "src/engine/handoff_evidence.py",
    "src/engine/handoff_rules.py",
    "src/engine/smart_termination.py",
    "src/engine/turn_scan.py",
    "src/engine/turn_tests.py",
    "src/engine/risk_review.py",
    "src/engine/orphaned_workers.py",
    "src/engine/silent_wait.py",
    "src/engine/limit_watch.py",
    "src/engine/eta_watch.py",
    "src/engine/backends/claude_touch.py",
    "src/engine/keep_warm.py",
    "src/engine/health_monitor.py",
})

# Engine files run as their own program each time they are used.
ENGINE_TOOLS = frozenset({
    "src/engine/handoff_check.py",
})

# Top-level files that start the app: each run reads them fresh.
TOP_TOOLS = frozenset({"vibenode.py", "session_manager.py", "reviver.py"})

KINDS = ("page", "web", "engine_hot", "engine", "host", "tool", "tests", "docs", "none")

# Plain words for when each kind that waits goes live: (one file, several).
_WHEN = {
    "page": ("goes live when open tabs pick it up by themselves (within about a minute)",
             "go live when open tabs pick them up by themselves (within about a minute)"),
    "web_auto": ("goes live when the web server next restarts (it does that by itself when nothing is busy)",
                 "go live when the web server next restarts (it does that by itself when nothing is busy)"),
    "web": ("goes live when the web server next restarts",
            "go live when the web server next restarts"),
    "web_manual": ("needs a web server restart (it does not restart by itself)",
                   "need a web server restart (it does not restart by itself)"),
    "engine_hot": ("goes live in the running Session Engine without a restart (at its next use, or about a minute after it settles)",
                   "go live in the running Session Engine without a restart (at their next use, or about a minute after they settle)"),
    "engine": ("goes live when the Session Engine next restarts (it does that by itself when nothing is busy)",
               "go live when the Session Engine next restarts (it does that by itself when nothing is busy)"),
    "host": ("reaches sessions started from now on (running sessions keep the old copy)",
             "reach sessions started from now on (running sessions keep the old copy)"),
}


def _norm(rel_path) -> str:
    """Repo-relative, forward slashes.  An absolute path inside the repo is
    made relative; ``web/x.py`` (as written from ``src``) gets its ``src/``."""
    p = str(rel_path).replace("\\", "/").strip()
    try:
        path = Path(p)
        if path.is_absolute():
            p = path.resolve().relative_to(ROOT).as_posix()
    except (ValueError, OSError):
        pass
    while p.startswith("./"):
        p = p[2:]
    if p.split("/", 1)[0] in ("web", "engine", "shared", "features", "launcher"):
        p = "src/" + p
    return p


def classify(rel_path) -> str:
    """Which part of the app picks a change to this file up, and so when."""
    p = _norm(rel_path)
    if not p:
        return "none"
    first = p.split("/", 1)[0]
    if first == "tests":
        return "tests"
    if first == "docs" or (("/" not in p) and p.lower().endswith((".md", ".txt"))):
        return "docs"
    if first == "scripts" or p in TOP_TOOLS:
        return "tool"
    if p.startswith(("src/web/static/", "src/web/templates/")):
        return "page"
    if p.startswith("src/engine/"):
        if not p.endswith(".py"):
            return "none"
        name = p.rsplit("/", 1)[-1]
        if p.count("/") == 2 and name.startswith("session_host"):
            return "host"
        if p in ENGINE_TOOLS:
            return "tool"
        if p in ENGINE_HOT:
            return "engine_hot"
        return "engine"
    if p.startswith(("src/web/", "src/shared/", "src/features/", "src/launcher/")):
        # Agent guides and other data files are read from disk when used.
        return "web" if p.endswith(".py") else "none"
    if p.startswith("src/") and p.endswith(".py"):
        return "web"
    return "none"


def _mtime(p: str):
    try:
        return os.stat(ROOT / p).st_mtime
    except OSError:
        return None


def _engine_has(p: str, engine_started_at, engine_loaded) -> bool:
    """The running engine holds this file's version on disk."""
    mtime = _mtime(p)
    if mtime is None:
        return False
    if engine_loaded and p in engine_loaded:
        try:
            return int(engine_loaded[p]) == os.stat(ROOT / p).st_mtime_ns
        except (OSError, TypeError, ValueError):
            return False
    return engine_started_at is not None and mtime < float(engine_started_at)


def report(paths, web_started_at=None, engine_started_at=None, web_auto=False,
           engine_loaded=None) -> dict:
    """``{live_now: [...], later: [{path, kind, when}], line}``.

    A file the process that loads it started after (its mtime is older than
    that process's start) is live now.  ``engine_loaded`` is the engine's own
    record of the version it loaded of each file (``data/engine_code.json``),
    which also covers the files it reloaded while running.
    """
    live_now, later = [], []
    for raw in paths:
        p = _norm(raw)
        kind = classify(p)
        when = None
        if kind == "page":
            when = "page"
        elif kind == "web":
            mtime = _mtime(p)
            in_engine = p.startswith("src/shared/")
            web_has = (web_started_at is not None and mtime is not None
                       and mtime < float(web_started_at))
            engine_ok = (not in_engine) or _engine_has(p, engine_started_at, engine_loaded)
            if not web_has:
                # None: unknown whether it restarts by itself.
                when = "web" if web_auto is None else ("web_auto" if web_auto else "web_manual")
            elif not engine_ok:
                when = "engine"
        elif kind in ("engine", "engine_hot"):
            if not _engine_has(p, engine_started_at, engine_loaded):
                when = kind
        elif kind == "host":
            when = "host"
        if when is None:
            live_now.append(p)
        else:
            later.append({"path": p, "kind": kind, "_key": when})
    line = _line(live_now, later)
    for item in later:
        item["when"] = _WHEN[item.pop("_key")][0]
    return {"live_now": live_now, "later": later, "line": line}


def _files(n: int) -> str:
    return "%d file%s" % (n, "" if n == 1 else "s")


def _line(live_now, later) -> str:
    if not later:
        return "Live now."
    groups = {}
    for item in later:
        groups.setdefault(item["_key"], []).append(item["path"])
    parts = []
    if live_now:
        parts.append("%s %s live now" % (_files(len(live_now)), "is" if len(live_now) == 1 else "are"))
    for key, items in groups.items():
        parts.append("%s %s" % (_files(len(items)), _WHEN[key][0 if len(items) == 1 else 1]))
    text = "; ".join(parts)
    return text[0].upper() + text[1:] + "."


# ── Command line ──────────────────────────────────────────────────────────

def _web_status(timeout=1.5):
    port = (int(os.environ.get("VIBENODE_TEST_PORT", "0") or 0)
            or int(os.environ.get("VIBENODE_WEB_PORT", "0") or 0) or 5050)
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/api/web/status" % port,
                                    timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return data if isinstance(data, dict) and data.get("ok") else None
    except Exception:
        return None


def _engine_record():
    try:
        data = json.loads(ENGINE_RECORD.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print("usage: python -m shared.live_status <path> [<path> ...]", file=sys.stderr)
        return 2
    web = _web_status()
    engine = _engine_record()
    out = report(
        args,
        web_started_at=(web or {}).get("started_at"),
        engine_started_at=(engine or {}).get("recorded_at"),
        web_auto=bool(web.get("enabled")) if web else None,
        engine_loaded=(engine or {}).get("loaded") if isinstance((engine or {}).get("loaded"), dict) else None,
    )
    print(out["line"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
