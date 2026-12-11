"""Keeping an idle conversation in the model's memory (watchdog job 8).

The model service keeps a conversation it has read for an hour.  A session
that sits idle longer pays to have the whole conversation written again on
its next message, at many times the price of a read, and that message starts
slower.  For a large conversation one such return costs more than a day of
reads.

So an awake, idle session with a large conversation is *touched* shortly
before the hour is up: a separate short process reads the conversation as a
fork that is never saved (``engine/backends/claude_touch.py``).  The session,
its process and its transcript are not involved, and nothing is added to the
conversation.  Touches go on, one each time the hour nears, for
``KEEP_FOR_S`` after the session's last own model call.

A touch must never cost more than it saves, so the job is strict about when
it acts and stops itself when it is wrong:

* **Only inside the hour.**  A touch is sent between ``TOUCH_AFTER_S`` and
  ``LAPSED_AFTER_S`` after the last read.  Later than that the conversation
  is already gone and a touch would pay for the full write itself, so the
  session is left alone until its next own call.
* **Only what matches.**  A touch is launched with the settings the session's
  own process was launched with.  A session whose settings are not known is
  not touched.
* **A touch that wrote is the last one.**  A touch that did not read the
  conversation from memory stops further touches for that idle stretch.
* **The job switches itself off** when touches keep writing, keep failing, or
  when sessions that were touched still had their conversation written again
  on return (``_breaker``).  It stays off until the ``off`` entry is removed
  from the state file.

Off unless the preference ``keep_idle_in_memory`` is on;
``VIBENODE_KEEP_WARM`` forces it on (1) or off (0).  State is kept in
``data/keep_warm.json`` and every touch is one line in
``data/keep_warm.jsonl`` (sizes and counts only, never content).

The policy here is plain data in, decision out; the watchdog
(``HealthMonitor._keep_idle_warm``) supplies the sessions, and the backend
module supplies the reads.  Hot-reloadable with the watchdog.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from shared.paths import DATA_DIR

logger = logging.getLogger(__name__)

# Module globals so tests (tests/conftest.py) can point them at a sandbox.
STATE_PATH: Path = DATA_DIR / "keep_warm.json"
LOG_PATH: Path = DATA_DIR / "keep_warm.jsonl"
LAUNCH_DIR: Path = DATA_DIR / "keep_warm_launch"

PREF = "keep_idle_in_memory"
#: Conversations smaller than this are cheap to write again; a touch for one
#: costs more than the returns it saves.
MIN_TOKENS = 300_000
#: Seconds after the last read at which a touch is due.
TOUCH_AFTER_S = 52 * 60
#: Seconds after the last read past which the conversation is taken as gone.
LAPSED_AFTER_S = 57 * 60
#: Touches stop this long after the session's last own model call.
KEEP_FOR_S = 12 * 3600
#: A touch that read at least this share of the conversation read it from memory.
HIT_SHARE = 0.8
#: A return that wrote at least this share of the conversation wrote it again.
REWRITE_SHARE = 0.5
#: Launch settings kept for sessions whose process outlives the engine.
LAUNCH_KEEP_S = 14 * 86400


def enabled() -> bool:
    env = os.environ.get("VIBENODE_KEEP_WARM", "").strip()
    if env in ("0", "1"):
        return env == "1"
    try:
        from shared.config import get_kanban_config
        return get_kanban_config().get(PREF) is True
    except Exception:   # noqa: BLE001 - unreadable preferences mean off
        return False


# ── Launch settings of a session whose process outlives the engine ───────

def _safe(session_id: str) -> str:
    sid = str(session_id or "")
    return sid if sid and len(sid) <= 128 and all(c.isalnum() or c in "-_" for c in sid) else ""


def _write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".%d.tmp" % os.getpid())
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(value, fh)
    os.replace(tmp, path)


def save_launch(session_id: str, fields, base: Optional[Path] = None) -> bool:
    """Keep the settings a session's process was launched with, so it can
    still be touched after a Session Engine restart reattaches to it.
    *base*: the folder, when the caller resolved it before handing the write
    to another thread."""
    sid = _safe(session_id)
    if not sid or not isinstance(fields, dict):
        return False
    try:
        _write_json(Path(base or LAUNCH_DIR) / (sid + ".json"), fields)
        return True
    except (OSError, TypeError, ValueError):
        return False


def load_launch(session_id: str) -> Optional[dict]:
    sid = _safe(session_id)
    if not sid:
        return None
    try:
        with open(LAUNCH_DIR / (sid + ".json"), "r", encoding="utf-8") as fh:
            value = json.load(fh)
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def rename_launch(old_id: str, new_id: str) -> None:
    old, new = _safe(old_id), _safe(new_id)
    if not old or not new or old == new:
        return
    try:
        os.replace(LAUNCH_DIR / (old + ".json"), LAUNCH_DIR / (new + ".json"))
    except OSError:
        pass


def forget_launch(session_id: str) -> None:
    sid = _safe(session_id)
    if sid:
        try:
            os.unlink(LAUNCH_DIR / (sid + ".json"))
        except OSError:
            pass


def sweep_launch(keep_ids, now: Optional[float] = None) -> int:
    """Remove kept launch settings of sessions that are gone and old."""
    now = time.time() if now is None else now
    keep, gone = {_safe(k) for k in keep_ids}, 0
    try:
        files = list(LAUNCH_DIR.glob("*.json"))
    except OSError:
        return 0
    for p in files:
        try:
            if p.stem not in keep and now - p.stat().st_mtime > LAUNCH_KEEP_S:
                p.unlink()
                gone += 1
        except OSError:
            continue
    return gone


# ── The decision ─────────────────────────────────────────────────────────

def decide(entry: Optional[dict], last: dict, now: float) -> tuple:
    """``(action, why)`` for one idle session.  *last* is its last own model
    call (``at``: when the request was sent, ``tokens``: the conversation's
    size); *entry* is what is recorded for the idle stretch after that call.
    Actions: ``touch``, ``wait``, ``stop`` (no touches until its next own
    call; *why* is recorded), ``skip`` (already stopped)."""
    if entry and entry.get("stopped"):
        return "skip", entry["stopped"]
    if int(last.get("tokens") or 0) < MIN_TOKENS:
        return "wait", "small"
    call_at = float(last.get("at") or 0)
    if call_at <= 0:
        return "wait", "no reading"
    if now - call_at > KEEP_FOR_S:
        return "stop", "idle longer than the keep time"
    read_at = float((entry or {}).get("touched_at") or 0) or call_at
    age = now - read_at
    if age < TOUCH_AFTER_S:
        return "wait", "fresh"
    if age >= LAPSED_AFTER_S:
        return "stop", "the hour passed without a read"
    return "touch", ""


def judge_touch(result: dict, tokens: int) -> str:
    """``read`` (from memory), ``wrote`` (the conversation was written again)
    or ``failed`` (no reading came back)."""
    if not isinstance(result, dict) or not result.get("ok"):
        return "failed"
    return "read" if int(result.get("read") or 0) >= HIT_SHARE * max(1, int(tokens or 0)) else "wrote"


def judge_return(first: dict, entry: dict) -> Optional[str]:
    """``read`` or ``rewrote`` for the first own call after touches, or None
    when it says nothing about them (another model, a shortened conversation,
    or a return after the touches had stopped)."""
    if not first or not entry or not entry.get("touches"):
        return None
    if first.get("model") and entry.get("model") and first["model"] != entry["model"]:
        return None
    if float(first.get("at") or 0) - float(entry.get("touched_at") or 0) >= LAPSED_AFTER_S:
        return None
    size = int(first.get("tokens") or 0)
    if size < 0.5 * int(entry.get("tokens") or 0):
        return None
    return "rewrote" if int(first.get("written") or 0) >= REWRITE_SHARE * max(1, size) else "read"


def _breaker(totals: dict) -> Optional[str]:
    """Why the job must switch itself off, or None."""
    read, wrote = int(totals.get("read") or 0), int(totals.get("wrote") or 0)
    if wrote >= 2 and wrote * 5 >= read + wrote:
        return "touches wrote the conversation instead of reading it (%d of %d)" % (wrote, read + wrote)
    if int(totals.get("failed_in_a_row") or 0) >= 5:
        return "touches kept failing"
    back_read, back_wrote = int(totals.get("returns_read") or 0), int(totals.get("returns_rewrote") or 0)
    if back_wrote >= 2 and back_wrote * 2 >= back_read + back_wrote:
        return ("sessions that were touched still had their conversation written again "
                "(%d of %d returns)" % (back_wrote, back_read + back_wrote))
    return None


# ── The keeper: state, the queue of touches, the record ──────────────────

class Keeper:
    """Holds what is recorded per session and runs the touches, one at a
    time, on its own thread.  Every collaborator is passed in, so tests run
    it with a fake clock, fake transcripts and a fake touch."""

    def __init__(self, *, last_call: Callable, first_call_after: Callable, touch: Callable,
                 clock: Callable = time.time, path: Optional[Path] = None,
                 log: Optional[Path] = None, threaded: bool = True) -> None:
        self._last_call, self._first_call_after, self._touch = last_call, first_call_after, touch
        self._clock = clock
        self._path = Path(path) if path else STATE_PATH
        self._log = Path(log) if log else LOG_PATH
        self._threaded = threaded
        self._lock = threading.Lock()
        self._due: list = []
        self._worker: Optional[threading.Thread] = None
        self._reads: dict = {}        # transcript path -> ((size, mtime_ns), last call)
        self.state = self._load()

    # state on disk

    def _load(self) -> dict:
        try:
            with open(self._path, "r", encoding="utf-8") as fh:
                state = json.load(fh)
        except (OSError, ValueError):
            state = {}
        if not isinstance(state, dict):
            state = {}
        state.setdefault("off", None)
        state.setdefault("totals", {})
        state.setdefault("sessions", {})
        return state

    def _save(self) -> None:
        try:
            _write_json(self._path, self.state)
        except (OSError, TypeError, ValueError) as e:
            logger.warning("Keep-in-memory state not saved: %s", e)

    def _note(self, **line) -> None:
        line = {"at": round(self._clock(), 1), **line}
        try:
            self._log.parent.mkdir(parents=True, exist_ok=True)
            with open(self._log, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(line) + "\n")
        except OSError:
            pass

    @property
    def off(self) -> Optional[dict]:
        return self.state.get("off")

    def _count(self, key: str, by: int = 1) -> None:
        totals = self.state["totals"]
        totals[key] = int(totals.get(key) or 0) + by

    def _check_breaker(self) -> None:
        why = _breaker(self.state["totals"])
        if why and not self.state.get("off"):
            self.state["off"] = {"why": why, "at": round(self._clock(), 1)}
            self._note(event="off", why=why)
            logger.error("Keeping idle conversations in memory switched itself off: %s. "
                         "Remove the \"off\" entry from %s to try again.", why, self._path.name)

    # one session, one tick

    def _read_last(self, path: Path) -> Optional[dict]:
        try:
            st = os.stat(path)
        except OSError:
            return None
        sig = (st.st_size, st.st_mtime_ns)
        cached = self._reads.get(str(path))
        if cached and cached[0] == sig:
            return cached[1]
        last = self._last_call(path)
        self._reads[str(path)] = (sig, last)
        if len(self._reads) > 500:
            self._reads.pop(next(iter(self._reads)))
        return last

    def consider(self, sid: str, *, idle: bool, path, model: str = "", effort: Optional[str] = None,
                 fields: Optional[Callable] = None) -> str:
        """Look at one live session.  Returns what was decided (for the log
        and the tests): ``busy``, ``fresh``, ``wait``, ``stop``, ``skip``,
        ``queued`` or ``off``.  *fields* returns the session's launch settings
        when a touch is about to run."""
        if self.off:
            return "off"
        if not path:
            return "wait"
        path = Path(path)
        now = self._clock()
        try:
            mtime = os.stat(path).st_mtime
        except OSError:
            return "wait"
        with self._lock:
            entry = self.state["sessions"].get(sid)
            # Did a session that was touched read from memory when it came back?
            if entry and entry.get("touches") and not entry.get("returned") \
                    and mtime > float(entry.get("touched_at") or 0) + 2:
                first = self._first_call_after(path, float(entry["touched_at"]))
                if first:
                    verdict = judge_return(first, entry)
                    entry["returned"] = True
                    if verdict:
                        self._count("returns_" + verdict)
                        self._note(event="return", sid=sid[:8], verdict=verdict, tokens=first.get("tokens"),
                                   read=first.get("read"), written=first.get("written"),
                                   touches=entry.get("touches"))
                        self._check_breaker()
                    self._save()
        if not idle:
            return "busy"
        # A transcript written to lately had a model call lately; the tail is
        # only parsed once a touch could be due.
        if now - mtime < TOUCH_AFTER_S - 300:
            return "fresh"
        if now - mtime > KEEP_FOR_S + 3600:
            return "skip"
        last = self._read_last(path)
        if not last:
            return "wait"
        with self._lock:
            entry = self.state["sessions"].get(sid)
            if entry is None or float(entry.get("call_at") or 0) != float(last["at"]):
                entry = {"call_at": float(last["at"]), "tokens": int(last["tokens"]),
                         "model": last.get("model") or "", "touches": 0}
                self.state["sessions"][sid] = entry
            action, why = decide(entry, last, now)
            # The session's model was changed while it sat idle: its next call
            # reads nothing that a touch on the old model would keep.
            if action == "touch" and model and last.get("model") \
                    and model.split("[")[0] != str(last["model"]).split("[")[0]:
                action, why = "stop", "the model was changed"
            if action == "stop":
                entry["stopped"] = why
                self._note(event="stop", sid=sid[:8], why=why, touches=entry.get("touches"))
                self._save()
                return "stop"
            if action != "touch":
                return action
            if any(job["sid"] == sid for job in self._due):
                return "queued"
            self._due.append({"sid": sid, "path": path, "model": model, "effort": effort,
                              "fields": fields, "call_at": entry["call_at"]})
        self._kick()
        return "queued"

    # the touches

    def _kick(self) -> None:
        if not self._threaded:
            self._drain()
            return
        with self._lock:
            if self._worker is not None and self._worker.is_alive():
                return
            self._worker = threading.Thread(target=self._drain, daemon=True, name="keep-in-memory")
            self._worker.start()

    def _drain(self) -> None:
        while True:
            with self._lock:
                if not self._due or self.off:
                    self._due.clear()
                    return
                job = self._due.pop(0)
            try:
                self._touch_one(job)
            except Exception:   # noqa: BLE001 - one session's touch never stops the rest
                logger.exception("Keep-in-memory touch failed for %s", job["sid"][:8])

    def _touch_one(self, job: dict) -> None:
        sid = job["sid"]
        with self._lock:
            entry = self.state["sessions"].get(sid)
            if not entry or entry.get("stopped") or entry.get("call_at") != job["call_at"]:
                return
            # Decided again at the moment of sending: a touch that waited in
            # the queue past the hour must not be sent.
            read_at = float(entry.get("touched_at") or 0) or float(entry["call_at"])
            age = self._clock() - read_at
            if age >= LAPSED_AFTER_S:
                entry["stopped"] = "the hour passed without a read"
                self._note(event="stop", sid=sid[:8], why=entry["stopped"], touches=entry.get("touches"))
                self._save()
                return
            if age < TOUCH_AFTER_S:
                return
            tokens, model = int(entry.get("tokens") or 0), job["model"] or entry.get("model") or ""
        fields = None
        try:
            fields = job["fields"]() if callable(job["fields"]) else None
        except Exception:   # noqa: BLE001
            fields = None
        if not isinstance(fields, dict) or not model:
            with self._lock:
                entry["stopped"] = "its launch settings are not known"
                self._note(event="stop", sid=sid[:8], why=entry["stopped"], touches=entry.get("touches"))
                self._save()
            return
        started = self._clock()
        result = self._touch(fields, Path(job["path"]).stem, model, job["effort"])
        verdict = judge_touch(result, tokens)
        with self._lock:
            self._count("touches")
            if verdict == "read":
                entry["touched_at"] = float(result.get("sent_at") or started)
                entry["touches"] = int(entry.get("touches") or 0) + 1
                entry["returned"] = False
                self._count("read")
                self.state["totals"]["failed_in_a_row"] = 0
            elif verdict == "wrote":
                entry["stopped"] = "a touch wrote the conversation instead of reading it"
                self._count("wrote")
                self.state["totals"]["failed_in_a_row"] = 0
            else:
                entry["stopped"] = "a touch failed: " + str((result or {}).get("error") or "no reading")[:120]
                self._count("failed")
                self._count("failed_in_a_row")
            self._note(event="touch", sid=sid[:8], verdict=verdict, tokens=tokens,
                       read=(result or {}).get("read"), written=(result or {}).get("written"),
                       cost=round(float((result or {}).get("cost") or 0), 4),
                       seconds=round(self._clock() - started, 1), n=entry.get("touches"),
                       error=(result or {}).get("error") or None)
            self._check_breaker()
            self._save()
        if verdict != "read":
            logger.warning("Keep-in-memory: %s is no longer touched (%s)", sid[:8], entry["stopped"])

    def watching(self, sid: str) -> bool:
        """True while a session that was touched has not been seen coming back."""
        entry = self.state["sessions"].get(sid)
        return bool(entry and entry.get("touches") and not entry.get("returned"))

    def forget(self, live_ids) -> None:
        """Drop what is recorded for sessions that are gone."""
        with self._lock:
            gone = [k for k in self.state["sessions"] if k not in live_ids]
            for k in gone:
                del self.state["sessions"][k]
            if gone:
                self._save()
