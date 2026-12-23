"""The brief: what happened while the person was away.

One reading of every listed project (``needs_you.snapshot``), cut to a
window of time:

- ``finished``: sessions whose last summary says the work is over (done,
  deliverable, explain), whose newest message falls inside the window and
  which are not running again;
- ``needs_you``: how many sessions wait on the person, and the five that
  have waited longest;
- ``working``: sessions busy by themselves right now;
- ``spend``: only what the app already measures, each number with its unit
  named under ``units``.  A number that cannot be read is left out, never
  estimated;
- ``ledger``: this week's line of the capability ledger
  (``scripts/capability_ledger.py``), from a file a background thread
  writes.  The ledger reads every transcript on the machine, which takes
  many seconds, so nothing here ever computes it in a request: a brief only
  notes that the number is missing or old, and the thread ``start`` runs
  picks that up.  Until a brief is asked for, the thread does nothing.

"Last opened" is kept per device in ``data/brief_seen.json`` so a brief can
default to "since you last looked".  Both files hold numbers only: no
title, no message text.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import time
from pathlib import Path

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[2]
CACHE_PATH = ROOT / "data" / "brief_cache.json"
SEEN_PATH = ROOT / "data" / "brief_seen.json"
LEDGER_SCRIPT = ROOT / "scripts" / "capability_ledger.py"

DEFAULT_HOURS = 16.0
MAX_WINDOW_S = 14 * 86400.0          # a brief never reaches further back
TOP_N = 5
LEDGER_EVERY_S = 6 * 3600.0          # the ledger is computed at most this often
LEDGER_WEEKS_KEPT = 8
SEEN_MAX_DEVICES = 50
SEEN_MAX_AGE_S = 90 * 86400.0
_WEEK_WINDOW = "seven_day"

_ledger_wanted = threading.Event()
_ledger_lock = threading.Lock()      # one ledger computation at a time
_thread_lock = threading.Lock()
_seen_lock = threading.Lock()
_thread: dict = {}                   # {"t": the worker, "stop": its stop flag}
_logged: set = set()


def _log_once(key: str, message: str, *args) -> None:
    if key in _logged:
        return
    _logged.add(key)
    log.warning(message, *args, exc_info=True)


def _read_json(path) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_json(path, data: dict) -> bool:
    """Atomic: a reader never sees half a file."""
    try:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, str(path))
        return True
    except Exception:
        _log_once("write:" + str(path), "brief: %s could not be written", path)
        return False


# ── The window ──────────────────────────────────────────────────────────

def window(since=None, hours=DEFAULT_HOURS, now: float | None = None) -> tuple:
    """``(since, until)`` in epoch seconds.  *since* wins over *hours*; the
    window never starts in the future and never reaches back more than
    ``MAX_WINDOW_S``."""
    until = time.time() if now is None else float(now)
    start = None
    if since is not None:
        try:
            start = float(since)
        except (TypeError, ValueError):
            start = None
    if start is None:
        try:
            span = float(hours)
        except (TypeError, ValueError):
            span = DEFAULT_HOURS
        if not span > 0:
            span = DEFAULT_HOURS
        start = until - span * 3600.0
    start = min(max(start, until - MAX_WINDOW_S), until)
    return start, until


# ── Spend ───────────────────────────────────────────────────────────────

UNITS = {
    "week_used": "share of the weekly usage limit used so far, 0 to 1, as the Claude CLI last reported it",
    "week_resets_at": "epoch seconds when the weekly usage window resets",
    "week_as_of": "epoch seconds of the reading week_used comes from",
    "window_used": "share of the weekly usage limit spent inside the brief's window, 0 to 1",
    "window_measured_from": "epoch seconds the window_used measurement starts at (later than since when "
                            "no earlier reading was kept)",
    "awake_cost_usd": "US dollars at API prices: the Claude CLI's own running total for each session awake "
                      "now, since that session's process started; not a bill and not limited to the window",
    "awake_sessions": "how many awake sessions awake_cost_usd adds up",
}


def _weekly_reading() -> dict:
    from engine import usage_limits as _ul
    # The path is passed at call time: the function's own default was bound
    # when the module loaded.
    return _ul.load(_ul.USAGE_LIMITS_PATH)


def _usage_samples() -> list:
    from . import usage_pace
    samples = usage_pace.load().get("samples")
    return [s for s in samples if isinstance(s, dict)] if isinstance(samples, list) else []


def used_between(samples: list, since: float, until: float):
    """``(share of the weekly limit spent in the window, when the measurement
    starts)``, or ``None`` when no reading at or before *until* was kept.

    The rule is ``usage_pace.used_in_last_day``'s, for any window: the rises
    between consecutive readings, a new weekly window counted from zero."""
    prev = None
    total = 0.0
    first = None
    for s in samples:
        try:
            t, u, r = float(s.get("t", 0)), float(s.get("u", 0)), s.get("r", 0)
        except (TypeError, ValueError):
            continue
        if t > until:
            break
        if first is None:
            first = t
        if prev is not None and t > since:
            if r == prev["r"] and u >= prev["u"]:
                total += u - prev["u"]
            elif r != prev["r"]:
                total += u
        prev = {"u": u, "r": r}
    if first is None:
        return None
    return max(0.0, total), max(float(since), first)


def spend(since: float, until: float, states: list | None = None) -> dict:
    """What the app already measures, and nothing else.  Every key is left
    out when its source is missing, unreadable or out of date."""
    out: dict = {}
    try:
        w = (_weekly_reading().get("windows") or {}).get(_WEEK_WINDOW)
        if isinstance(w, dict):
            util = w.get("utilization")
            resets = int(w.get("resets_at") or 0)
            # A reading whose window already reset describes last week.
            if isinstance(util, (int, float)) and not isinstance(util, bool) and resets > until:
                out["week_used"] = round(float(util), 4)
                out["week_resets_at"] = resets
                seen_at = w.get("seen_at")
                if isinstance(seen_at, (int, float)) and seen_at > 0:
                    out["week_as_of"] = float(seen_at)
    except Exception:
        _log_once("spend:week", "brief: the weekly usage reading could not be read")
    try:
        measured = used_between(_usage_samples(), since, until)
        if measured is not None:
            out["window_used"] = round(measured[0], 4)
            out["window_measured_from"] = measured[1]
    except Exception:
        _log_once("spend:window", "brief: the usage history could not be read")
    try:
        costs = []
        for s in states or ():
            if (s.get("state") or "") in ("", "stopped"):
                continue
            cost = s.get("cost_usd")
            if isinstance(cost, (int, float)) and not isinstance(cost, bool) and cost > 0:
                costs.append(float(cost))
        if costs:
            out["awake_cost_usd"] = round(sum(costs), 4)
            out["awake_sessions"] = len(costs)
    except Exception:
        _log_once("spend:awake", "brief: the awake sessions' cost could not be read")
    if out:
        out["units"] = {k: UNITS[k] for k in out}
    return out


# ── The capability ledger's weekly line ─────────────────────────────────

def ledger_enabled() -> bool:
    return os.environ.get("VIBENODE_BRIEF_LEDGER", "1") != "0"


def _week_of(epoch: float) -> str:
    """The Monday (UTC) of the week holding *epoch*: the ledger's week key."""
    import datetime as dt
    day = dt.datetime.fromtimestamp(float(epoch), dt.timezone.utc).date()
    return (day - dt.timedelta(days=day.weekday())).isoformat()


def _week_line(week_of: str, row) -> dict:
    line = {"week_of": week_of, "capabilities": 0}
    if row:
        count = int(row[0])
        line["capabilities"] = count
        if count > 0:
            line["messages_each"] = round(float(row[1]) / count, 1)
            line["minutes_each"] = round(float(row[2]) / count, 1)
    return line


def _full_lines(cache: dict, this_week: str, last_week: str) -> dict:
    """The ledger's full line for this week and last (requested, delivered,
    verified, accepted, came back, the person's hours and the split of their
    minutes, AI tokens), when the kept file holds them."""
    lines = cache.get("lines")
    if not isinstance(lines, list):
        return {}
    by_week = {str(line.get("week_of")): line for line in lines if isinstance(line, dict)}
    out = {}
    if by_week.get(this_week):
        out["line"] = by_week[this_week]
    if by_week.get(last_week):
        out["previous_line"] = by_week[last_week]
    if out and isinstance(cache.get("verified_means"), str):
        out["verified_means"] = cache["verified_means"]
    return out


def ledger_status(now: float | None = None) -> dict:
    """The ledger's line for the week it was last computed in, from the file
    the background thread writes: ``{available: True, week_of, capabilities,
    messages_each, minutes_each, previous: {...}, as_of}``, plus ``line`` and
    ``previous_line`` (see ``_full_lines``) once a computation has kept them.
    ``{"available": False}`` until it has been computed once.  Never computes
    anything."""
    now = time.time() if now is None else float(now)
    cache = _read_json(CACHE_PATH)
    weeks = cache.get("weeks")
    try:
        as_of = float(cache.get("computed_at") or 0)
    except (TypeError, ValueError):
        as_of = 0.0
    if not isinstance(weeks, list) or as_of <= 0:
        return {"available": False}
    try:
        import datetime as dt
        rows = {str(w[0]): w[1:4] for w in weeks if isinstance(w, list) and len(w) >= 4}
        this_week = _week_of(as_of)
        last_week = (dt.date.fromisoformat(this_week) - dt.timedelta(days=7)).isoformat()
        out = {"available": True}
        out.update(_week_line(this_week, rows.get(this_week)))
        out["previous"] = _week_line(last_week, rows.get(last_week))
        out.update(_full_lines(cache, this_week, last_week))
        out["as_of"] = as_of
        out["stale"] = (now - as_of) >= LEDGER_EVERY_S
        return out
    except Exception:
        _log_once("ledger:read", "brief: the kept ledger line could not be read")
        return {"available": False}


def _ledger_due(now: float) -> bool:
    """True when the kept line is missing or old.  A failed attempt counts as
    an attempt: a ledger that cannot be computed is not retried in a loop."""
    cache = _read_json(CACHE_PATH)
    try:
        last = max(float(cache.get("computed_at") or 0), float(cache.get("tried_at") or 0))
    except (TypeError, ValueError):
        last = 0.0
    return (now - last) >= LEDGER_EVERY_S


def worker_running() -> bool:
    thread = _thread.get("t")
    return thread is not None and thread.is_alive()


def request_ledger(now: float | None = None) -> bool:
    """Ask the background thread for a fresh line when the kept one is
    missing or old.  Returns whether a computation is now on its way: False
    when the line is fresh, when the kill switch is set, and when no thread
    runs to compute it (a test app).  Costs one small file read; the caller
    never waits."""
    if not ledger_enabled():
        return False
    try:
        if _ledger_due(time.time() if now is None else float(now)):
            _ledger_wanted.set()
            return worker_running()
    except Exception:
        pass
    return False


def _load_ledger_module():
    """The ledger script, loaded from its file (``scripts/`` is not a
    package).  It only defines functions; nothing runs at import."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("_brief_capability_ledger", str(LEDGER_SCRIPT))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _compute_weeks():
    """Every week's ``[week_of, capabilities, messages, minutes]``, oldest
    first, from every transcript on the machine, as ``weeks``; and, from a
    ledger that offers it, every week's full line as ``lines`` with what
    verified means.  Slow: background only."""
    from . import config as _cfg
    module = _load_ledger_module()
    ledger = module.build(Path(_cfg._CLAUDE_PROJECTS))
    out = {"weeks": [[week, int(row[0]), int(round(float(row[1]))), round(float(row[2]), 1)]
                     for week, row in sorted(module.weekly(ledger).items())]}
    if hasattr(module, "lines"):
        out["lines"] = module.lines(ledger)
        out["verified_means"] = module.VERIFIED_WORDS[module.VERIFIED_MEANING]
    return out


def refresh_ledger(now: float | None = None, compute=None) -> bool:
    """Compute the ledger's weekly lines and keep the newest ones.  Runs in
    the caller's thread, so only the background thread (and tests, with
    their own *compute*) call it.  A failure keeps the lines already there
    and records the attempt."""
    with _ledger_lock:
        started = time.monotonic()
        cache = _read_json(CACHE_PATH)
        try:
            found = (compute or _compute_weeks)()
            if not isinstance(found, dict):      # the short form alone
                found = {"weeks": found}
            cache = {"weeks": found["weeks"][-LEDGER_WEEKS_KEPT:],
                     "computed_at": time.time() if now is None else float(now),
                     "took_s": round(time.monotonic() - started, 2)}
            if isinstance(found.get("lines"), list):
                cache["lines"] = found["lines"][-LEDGER_WEEKS_KEPT:]
                cache["verified_means"] = str(found.get("verified_means") or "")
            ok = True
        except Exception:
            _log_once("ledger:compute", "brief: the capability ledger could not be computed")
            cache["tried_at"] = time.time() if now is None else float(now)
            ok = False
        _write_json(CACHE_PATH, cache)
        return ok


def start(app=None, socketio=None) -> None:
    """One daemon thread in the web server.  It sleeps until a brief finds
    the ledger's line missing or old, then computes it once (at most every
    ``LEDGER_EVERY_S``).  Never started in a test app; nothing runs until a
    brief is asked for.  Kill switch: VIBENODE_BRIEF_LEDGER=0."""
    if not ledger_enabled():
        return
    with _thread_lock:
        if worker_running():
            return
        stopping = threading.Event()

        def _loop():
            while not stopping.is_set():
                _ledger_wanted.wait()
                if stopping.is_set():
                    return
                _ledger_wanted.clear()
                try:
                    if _ledger_due(time.time()):
                        refresh_ledger()
                except Exception:
                    _log_once("ledger:loop", "brief: the ledger thread hit a fault")

        thread = threading.Thread(target=_loop, name="brief-ledger", daemon=True)
        _thread["t"] = thread
        _thread["stop"] = stopping
        thread.start()


def stop(timeout: float = 5.0) -> None:
    """End the background thread (tests; the web server never needs to)."""
    with _thread_lock:
        thread, stopping = _thread.get("t"), _thread.get("stop")
        if thread is None:
            return
        stopping.set()
        _ledger_wanted.set()
        thread.join(timeout)
        _ledger_wanted.clear()
        _thread.clear()


# ── Last opened, per device ─────────────────────────────────────────────

def device_key(name) -> str:
    """A device's name as a storage key: printable, trimmed, at most 64
    characters; ``""`` when nothing usable is left."""
    text = "".join(ch for ch in str(name or "") if ch.isprintable())
    return " ".join(text.split())[:64]


def last_seen(device: str) -> dict:
    """``{"seen": epoch, "previous": epoch}`` for a device, with only the
    keys that are known."""
    key = device_key(device)
    entry = (_read_json(SEEN_PATH).get("devices") or {}).get(key) if key else None
    out = {}
    if isinstance(entry, dict):
        for k in ("seen", "previous"):
            v = entry.get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
                out[k] = float(v)
    return out


def mark_seen(device: str, now: float | None = None) -> dict:
    """Record that *device* opened the brief now.  The time before this one
    is kept as ``previous``, so a page that reloads right after opening can
    still ask for the brief it just showed."""
    key = device_key(device)
    now = time.time() if now is None else float(now)
    if not key:
        return {}
    with _seen_lock:
        data = _read_json(SEEN_PATH)
        devices = data.get("devices") if isinstance(data.get("devices"), dict) else {}
        old = devices.get(key) if isinstance(devices.get(key), dict) else {}
        entry = {"seen": now}
        prev = old.get("seen")
        if isinstance(prev, (int, float)) and not isinstance(prev, bool) and 0 < prev <= now:
            entry["previous"] = float(prev)
        devices[key] = entry
        # Devices that stopped opening the brief do not pile up for ever.
        kept = {k: v for k, v in devices.items()
                if isinstance(v, dict) and isinstance(v.get("seen"), (int, float))
                and now - v["seen"] <= SEEN_MAX_AGE_S}
        if len(kept) > SEEN_MAX_DEVICES:
            newest = sorted(kept, key=lambda k: kept[k]["seen"], reverse=True)[:SEEN_MAX_DEVICES]
            kept = {k: kept[k] for k in newest}
        _write_json(SEEN_PATH, {"devices": kept})
    return dict(entry)


# ── The brief ───────────────────────────────────────────────────────────

def build(since=None, hours=DEFAULT_HOURS, session_manager=None, now: float | None = None) -> dict:
    """The brief for the window ``since .. now`` (*since* in epoch seconds;
    without it, the last *hours*).

    ``{since, until, finished: [{session_id, project, project_name, title,
    headline, at}], needs_you: {total, top}, working: [{session_id, project,
    project_name, title}], spend: {...}, ledger: {...}, counts: {finished,
    needs_you, working, standby}}``

    ``finished`` is newest first; an item the person already set aside or
    marked Done also carries ``hold``.  A window edge is inside the window.
    ``spend`` and ``ledger`` hold only numbers that were read; see
    ``spend`` and ``ledger_status``."""
    from . import needs_you
    start_at, until = window(since, hours, now)
    snap = needs_you.snapshot(session_manager, until)
    finished = [f for f in snap["finished"] if start_at <= f["at"] <= until]
    needs = snap["needs"]
    working = snap["working"]
    try:
        money = spend(start_at, until, needs_you.live_states(session_manager))
    except Exception:
        _log_once("spend", "brief: spend could not be read")
        money = {}
    try:
        ledger = ledger_status(until)
        if request_ledger(until):
            ledger["pending"] = True
    except Exception:
        _log_once("ledger", "brief: the ledger line could not be read")
        ledger = {"available": False}
    return {
        "since": start_at,
        "until": until,
        "finished": finished,
        "needs_you": {"total": len(needs), "top": needs[:TOP_N]},
        "working": working,
        "spend": money,
        "ledger": ledger,
        "counts": {"finished": len(finished), "needs_you": len(needs),
                   "working": len(working), "standby": snap["standby"]},
    }
