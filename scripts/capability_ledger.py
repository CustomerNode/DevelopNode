"""Capability ledger: what was asked for, what was delivered, and what it cost.

The unit is ONE REQUEST OF THE PERSON'S, read from their own messages.  The
session cannot change it: however many turns or summaries the work takes, a
request is counted once.  The rules, in order (``UNIT_VERSION`` names this set;
changing a rule means bumping it, and every week is then restated, because the
ledger is rebuilt from the transcripts on every run):

1. Whose words.  Only a message the person typed or tapped counts.  A
   background job's notice, a watchdog nudge, a scheduled check-in, the
   automatic continue, a message from another session, a compaction summary,
   a refused summary's send-back and a tool result are never a request.
       "<task-notification>..."            -> not a request
       "Add a dark theme to the report"    -> a request
2. Whose session.  A session a program started is not the person asking: one
   run through the command line's print mode, or one that opens on a role
   assignment ("You are the drafting agent of ...").  Its AI cost is kept
   apart as not tied to a request.
3. A copy counts once.  A branched or resumed session repeats the messages
   and replies of the one it came from; each is counted in one file only.
4. Opening.  A message sent while nothing of the person's is open in that
   session opens ONE request, however many things it lists.  A message is
   never split into several: a list inside a message is far more often pasted
   material (a review, a scan report) than a list of separate asks, so a
   split would count pasted lines as requests.
       "Fix the export and add a csv option"            -> one request
       "Here is the review:\n- point a\n- point b"      -> one request
5. Steering.  A message sent while a request is open (an answer to a choice
   the session put to them, a correction, more detail) belongs to that
   request.  It opens nothing.
6. Closing.  A summary the stop accepted closes what is open: a ``done`` or
   ``deliverable`` summary with nothing left or broken DELIVERS it; an
   ``explain`` summary ANSWERS it (closed, not a delivery).  A summary that
   asks the person something, reports work still running, is blocked, or
   lists something left or broken closes nothing.  Until a session has
   written its first summary, a turn that ends with none closes what is open
   as UNREAD: nothing can be said about it, so it is in no count but
   requested.  After that first summary the summaries are the record, and a
   turn that ends without one (a queued message cut in) closes nothing.
7. Verdicts.  After a delivery: "Problem: ..." or "Flagged summary: ..." (or
   the Workflow task going to remediating, or a flag on record) means it CAME
   BACK; "Done" / "Got it" / "Sent it" or a Done mark means ACCEPTED.  A
   comeback, "Wrong kind of card:", "Change:" and "Not that. Instead:" reopen
   the same request: the redo's minutes and AI cost are added to it and it is
   still counted once.
8. A reply that reads as a complaint.  Most comebacks are never tapped: the
   person says so in their next message.  When nothing is open and their next
   typed message in that session after a delivery is not a verdict of rule 7,
   its opening ``COMPLAINT_CHARS`` characters are read for a failure phrase
   ("not working", "still broken", "that's not what ...") or a strong word
   (the publish scan's own list, held there as fingerprints, so no such word
   is written in this file).  A hit means the delivery CAME BACK BY REPLY and
   reopens the same request like any comeback.  It is a reading, not a
   verdict: some hits are not complaints and a calm complaint is missed.  So
   it is counted apart from rule 7's comebacks, and the two are never added
   into one number.
       "It's still not working on the phone"   -> came back by reply
       "Now add a csv export"                  -> a new request

Five counts are kept apart: requested, delivered, verified, accepted, came
back.  Came back is two numbers, never joined: by verdict (rule 7) and by
reply (rule 8).  ``VERIFIED_MEANING`` says what verified means in a row: 1 is
"the summary lists at least one passing check and no failed one".  Rows of
different meanings are never added into one number.

Minutes are the person's active time on ONE timeline across every session
(a gap under ``GAP_S`` between two of their actions is attention; a longer one
counts ``LONE_S``), split three ways: starting (the message that opens the
request), steering (messages until its first delivery) and reviewing
(everything they send about it after that, and their Done mark).

AI cost is tokens from the session's own records, sub-agents included, each
model reply counted once.  Dollars appear only when a price table is given.

A capability enters the came-back rate once it is ``window`` days old
(``WINDOW_DAYS`` until history holds ``RATE_FLOOR`` comebacks; the first run
that has them fixes the window at the day nine in ten arrived by).  Only rule
7's comebacks set the window: a complaint reply is by construction the next
message, so its delay says nothing about how late a comeback can arrive.  No
rate is drawn from fewer than ``RATE_FLOOR`` capabilities, and a number that
cannot be read is left out, never estimated.

    python scripts/capability_ledger.py            # write ledger + report
    python scripts/capability_ledger.py --print    # also print the weekly table

Writes ``data/capability_ledger.jsonl`` (one request per line) and a report
page ``src/web/static/scratch/capability-ledger.html``.  Both folders are
gitignored: the ledger quotes session transcripts.
"""

from __future__ import annotations

import argparse
import bisect
import collections
import datetime as dt
import html
import json
import math
import os
import re
import sqlite3
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from shared import card_refs  # noqa: E402
from shared.handoff_status import last_card  # noqa: E402
from shared.transcripts import STOP_HOOK_FEEDBACK_PREFIX, automated_source  # noqa: E402

UNIT_VERSION = 2         # the rule set in the module docstring
VERIFIED_MEANING = 1     # 1: at least one passing check on the summary, none failed
VERIFIED_WORDS = {1: "the summary lists at least one passing check and no failed one",
                  2: "every check stated before the work was proven on the integrated code"}
GAP_S = 15 * 60          # a gap shorter than this between the person's actions is attention
LONE_S = 60              # an action after a longer gap counts one minute
WINDOW_DAYS = 14         # a capability this old is in the came-back rate
RATE_FLOOR = 20          # no rate from fewer capabilities than this
_SKIP_DIRS = ("vibenode-experiments", "-claude--system", "AppData-Local-Temp")
_PROGRAM_ENTRYPOINT = "sdk-cli"
_ROLE_ASSIGNMENT = re.compile(r"^You are (?:the|an?|drafting)\b")
_NOTE_BLOCK = re.compile(r"⟦VN-(?:MOBILE|NOTE)⟧.*?⟦/VN-(?:MOBILE|NOTE)⟧", re.S)
_MOBILE_END = "⟦/VN-MOBILE⟧"
_SENT_FROM = re.compile(r"\n?\s*Sent from \S+(?: \S+){0,3} at [^\n]*$")
_ATTACHED = re.compile(r"(?mi)^\s*(?:image|file):\s+\S.*$")
_PASTED_PICTURE = re.compile(r"\[Image #\d+\]\s*")
_NOT_TYPED = ("<", "⟦VN-EVENT", "[VibeNode", "[Image:", "[Request interrupted", "Caveat:",
              "This session is being continued from a previous conversation")
_NOT_TYPED_ORIGINS = ("task-notification", "peer")
_NOT_TYPED_TURNS = ("task_notification", "peer", "system", "scheduled")
_ACCEPT = re.compile(r"^\W*(?:done|got it|sent it)\b\W*(?:thanks?|thank you)?\W*$", re.I)
_ACCEPT_NEXT = re.compile(r"^\W*That[’']s done\.\s*Next:\s*", re.I)
_THANKS = re.compile(r"^\W*(?:thanks?|thank\s+you|cool|great|perfect|nice|awesome|love\s+it)\W*$", re.I)
_CAME_BACK = (("Problem:", "problem"), ("Flagged summary:", "flag"))
_REDO = ("Wrong kind of card:", "Change:", "Not that. Instead:")
COMPLAINT_CHARS = 160    # rule 8 reads this much of a reply: a complaint leads the message
_NT = r"(?:n['’]?t| not)"
_FAILED = re.compile(
    r"\b(?:"
    r"(?:does|did|is|are|was)" + _NT + r" (?:work\w*|fix\w*|stick|show\w*|load\w*|open\w*|right|correct|what i)"
    r"|not (?:working|fixed|what i (?:asked|wanted|said))"
    r"|still (?:not|broken|wrong|missing|the same|(?:does|is|ca|wo)" + _NT + r"|cannot)"
    r"|you broke|broke (?:it|the|my)|is broken"
    r"|keep (?:asking|getting|telling)"
    r"|i (?:already|just) (?:told|said|asked)"
    r"|that['’]?s (?:wrong|not right|not what)"
    r"|(?:this|it|that) is wrong"
    r")", re.I)
_WORD = re.compile(r"[A-Za-z]+")
KANBAN_DB = Path.home() / ".claude" / "gui_kanban.db"
FLAGS_PATH = REPO / "data" / "card_flags.jsonl"
WINDOW_PATH = REPO / "data" / "capability_window.json"
REPLY_SAMPLE_PATH = REPO / "data" / "capability_reply_sample.json"
_TOKEN_KEYS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")


# ── Reading a transcript ────────────────────────────────────────────────

def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(c.get("text", "") for c in content
                         if isinstance(c, dict) and c.get("type") == "text")
    return ""


def _is_tool_result(content) -> bool:
    return isinstance(content, list) and any(
        isinstance(c, dict) and c.get("type") == "tool_result" for c in content)


def _when(ts: str):
    try:
        return dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except Exception:
        return None


def _his_words(text: str) -> str:
    """The person's own words: no injected note block, attachment line or
    sending-device line."""
    text = _NOTE_BLOCK.sub("", text or "")
    if _MOBILE_END in text:
        text = text.split(_MOBILE_END, 1)[1]
    text = _SENT_FROM.sub("", _ATTACHED.sub("", text).strip())
    return _PASTED_PICTURE.sub("", text).strip()


def _typed(entry: dict, words: str) -> bool:
    """Rule 1: is this user entry a message the person typed or tapped?"""
    if not words or entry.get("isCompactSummary") or entry.get("isVisibleInTranscriptOnly"):
        return False
    origin = entry.get("origin")
    if isinstance(origin, dict) and origin.get("kind") in _NOT_TYPED_ORIGINS:
        return False
    if entry.get("turnOrigin") in _NOT_TYPED_TURNS or entry.get("promptSource") == "system":
        return False
    if words.startswith(_NOT_TYPED) or words.startswith(STOP_HOOK_FEEDBACK_PREFIX):
        return False
    return not automated_source(words, bool(entry.get("isMeta")))


def _result_card(block):
    """The summary a turn ended on when it ended at the summary check: such a
    turn has no closing assistant message, only the check's tool result.  The
    engine's record of the turn is asked first; a passing check's own output
    is the fallback, and a later assistant message replaces either."""
    if not isinstance(block, dict) or block.get("type") != "tool_result":
        return None
    try:
        text = card_refs.closing_of_block(block)
        if text:
            return last_card(text)
        content = block.get("content", "")
        if isinstance(content, list):
            content = " ".join(b.get("text", "") for b in content
                               if isinstance(b, dict) and isinstance(b.get("text"), str))
        if not isinstance(content, str) or card_refs.REF_KEY not in content:
            return None
        name = card_refs.passed_ref(content)
        return card_refs.load(name) if name else None
    except Exception:
        return None


def _usage(msg: dict):
    use = msg.get("usage")
    if not isinstance(use, dict):
        return None
    out = [use.get(k) if isinstance(use.get(k), int) else 0 for k in _TOKEN_KEYS]
    return out if any(out) else None


class Seen:
    """Messages and replies already counted, across every file (rule 3)."""

    def __init__(self):
        self.messages, self.replies, self.summaries = set(), set(), set()


def _first_sight(key, known: set) -> bool:
    if key and key in known:
        return False
    if key:
        known.add(key)
    return True


def _parsed(path: Path):
    try:
        lines = path.open("r", encoding="utf-8", errors="replace")
    except OSError:
        return
    with lines:
        for line in lines:
            if '"assistant"' not in line and '"user"' not in line:
                continue
            try:
                e = json.loads(line)
            except Exception:
                continue
            if isinstance(e, dict):
                yield e


def _note_reply(e: dict, when, events: list, local: dict, seen: Seen) -> None:
    msg = e.get("message") or {}
    mid, use = msg.get("id"), _usage(msg)
    if not mid or use is None or msg.get("model") == "<synthetic>":
        return
    at = local.get(mid)
    if at is not None:          # one reply is written as several lines: keep the largest reading
        old = events[at][2]
        events[at] = ("use", events[at][1], [max(a, b) for a, b in zip(old, use)]) + events[at][3:]
        return
    if mid in seen.replies:
        return
    seen.replies.add(mid)
    local[mid] = len(events)
    events.append(("use", when, use, str(msg.get("model") or ""), str(e.get("effort") or "")))


def read_session(path: Path, seen: Seen | None = None):
    """Events of one transcript, in order: ('msg', when, text) for each message
    the person typed, ('card', when, card) for each summary that ended a turn
    (a reference whose summary is not on record arrives as it was written),
    ('end', when) for a turn that ended with no summary,
    ('use', when, tokens, model, effort) for each model reply, and
    ('program',) first when a program started the session (rule 2)."""
    seen = seen if seen is not None else Seen()
    events, pending, local, first, program = [], None, {}, True, False
    for e in _parsed(path):
        kind = e.get("type")
        msg = e.get("message") or {}
        when = _when(e.get("timestamp") or "")
        if when is None:
            continue
        if kind == "assistant":
            _note_reply(e, when, events, local, seen)
            if e.get("isSidechain"):
                continue
            card = last_card(_text(msg.get("content")))
            if card and _first_sight(e.get("uuid"), seen.summaries):
                pending = (when, card)
            elif not card and msg.get("stop_reason") == "end_turn" and msg.get("model") != "<synthetic>":
                pending = (when, None)      # the turn ended on plain words
            continue
        if kind != "user" or e.get("isSidechain"):
            continue
        content = msg.get("content")
        if _is_tool_result(content):
            for block in content:
                card = _result_card(block)
                if card and _first_sight(e.get("uuid"), seen.summaries):
                    pending = (when, card)
            continue
        text = _text(content)
        if text.lstrip().startswith(STOP_HOOK_FEEDBACK_PREFIX):
            pending = None          # the stop refused that summary
            continue
        if pending:
            events.append(_ending(pending))
            pending = None
        words = _his_words(text)
        if first and words:
            first = False
            program = (e.get("entrypoint") == _PROGRAM_ENTRYPOINT
                       or bool(_ROLE_ASSIGNMENT.match(words)))
        if not _typed(e, words):
            continue
        uid = e.get("uuid")
        if uid:
            if uid in seen.messages:
                continue
            seen.messages.add(uid)
        events.append(("msg", when, words))
    if pending:
        events.append(_ending(pending))
    if program:
        events.insert(0, ("program",))
    return events


def _ending(pending) -> tuple:
    when, card = pending
    return ("card", when, card) if card else ("end", when)


def _agent_replies(folder: Path, seen: Seen) -> list:
    """The model replies of a session's sub-agents: AI cost of that session."""
    out = []
    try:
        files = sorted(folder.glob("*.jsonl"))
    except OSError:
        return out
    for f in files:
        local = {}
        for e in _parsed(f):
            when = _when(e.get("timestamp") or "")
            if e.get("type") == "assistant" and when is not None:
                _note_reply(e, when, out, local, seen)
    return out


def _merge(main: list, extra: list) -> list:
    """*extra* placed into *main* by time without reordering *main*."""
    if not extra:
        return main
    times, top = [], None
    for ev in main:
        t = ev[1] if len(ev) > 1 else None
        top = t if top is None or (t is not None and t > top) else top
        times.append(top)
    slots = collections.defaultdict(list)
    timed = all(t is not None for t in times)
    for ev in sorted(extra, key=lambda x: x[1]):
        slots[bisect.bisect_right(times, ev[1]) if timed else len(main)].append(ev)
    out = []
    for i, ev in enumerate(main):
        out.extend(slots.get(i, ()))
        out.append(ev)
    out.extend(slots.get(len(main), ()))
    return out


# ── The unit ────────────────────────────────────────────────────────────

def finishing(card: dict) -> bool:
    """Rule 6: does this summary say the work is finished with nothing left?"""
    if not isinstance(card, dict) or str(card.get("type") or "").lower() not in ("done", "deliverable"):
        return False
    status = card.get("status") if isinstance(card.get("status"), dict) else {}
    if status.get("remaining") or status.get("broken"):
        return False
    return str(card.get("stands") or "").lower() != "partly"


def verified(card: dict) -> bool:
    """Meaning 1 of verified: at least one passing check, none failed."""
    checks = card.get("verified") if isinstance(card.get("verified"), list) else []
    if any(isinstance(c, dict) and c.get("ok") is False for c in checks):
        return False
    return any(isinstance(c, dict) and c.get("ok") is True for c in checks)


def is_capability(card: dict) -> bool:
    """A finishing ``done`` summary that is verified."""
    return (isinstance(card, dict) and str(card.get("type") or "").lower() == "done"
            and finishing(card) and verified(card))


def _verdict(words: str):
    """Rule 7: ``(kind, how, rest)`` for a message that judges the last
    delivery, or None.  kind is back, redo, accept or thanks."""
    for prefix, how in _CAME_BACK:
        if words.startswith(prefix):
            return "back", how, words[len(prefix):].strip()
    for prefix in _REDO:
        if words.startswith(prefix):
            return "redo", "", words[len(prefix):].strip()
    m = _ACCEPT_NEXT.match(words)
    if m:
        return "accept", "", words[m.end():].strip()
    if _ACCEPT.match(words):
        return "accept", "", ""
    if _THANKS.match(words):
        return "thanks", "", ""
    return None


_strong = []     # the publish scan's strong-word rule, once looked up (None: not available)


def _strong_rule():
    """The publish scan's own list of strong words.  It is held there as
    fingerprints, which is why rule 8 asks the scan instead of keeping a list:
    a word list in this file would be refused at publish."""
    if not _strong:
        rule = None
        try:
            from web import git_scanner
            rule = next((r for r in git_scanner._IDENTITY_RULES if r.label == "Swearing"), None)
        except Exception:
            rule = None
        _strong.append(rule)
    return _strong[0]


def reads_as_complaint(words: str) -> str:
    """Rule 8: ``"phrase"`` or ``"word"`` when the opening of a reply reads as
    a complaint, else ``""``."""
    opening = (words or "")[:COMPLAINT_CHARS]
    if _FAILED.search(opening):
        return "phrase"
    rule = _strong_rule()
    if rule is not None and any(rule.word_hit(w) for w in _WORD.findall(opening)):
        return "word"
    return ""


# ── Records beside the transcripts ──────────────────────────────────────

def _holds(proj: Path) -> dict:
    """The person's Done marks for a project's sessions (the sidebar's verdict,
    ``src/web/session_holds.py``), leaving out the one-time backfill."""
    try:
        data = json.loads((proj / "_session_holds.json").read_text(encoding="utf-8"))
    except Exception:
        return {}
    return {sid: h.get("set") or 0 for sid, h in data.items()
            if isinstance(h, dict) and h.get("state") == "done" and not h.get("backfill")}


def _epoch(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    when = _when(str(value or "").replace(" ", "T"))
    if when is None:
        try:
            when = dt.datetime.strptime(str(value), "%Y-%m-%dT%H:%M:%S%z")
        except Exception:
            return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=dt.timezone.utc)
    return when.timestamp()


def flagged(path: Path | None = None) -> list:
    """``[(session id, epoch)]`` for each summary flag on record."""
    out = []
    try:
        lines = Path(path or FLAGS_PATH).read_text("utf-8").splitlines()
    except OSError:
        return out
    for line in lines:
        try:
            rec = json.loads(line)
            at = _epoch(rec.get("at"))
            if isinstance(rec.get("session"), str) and at:
                out.append((rec["session"], at))
        except Exception:
            continue
    return out


def remediated(path: Path | None = None) -> list:
    """``[(session id, epoch)]`` for each time a Workflow task went to
    remediating, for every session linked to that task.  Read-only; an
    unreadable or absent store gives nothing."""
    path = Path(path or KANBAN_DB)
    if not path.is_file():
        return []
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)
        try:
            rows = conn.execute(
                "SELECT s.session_id, h.changed_at FROM task_status_history h "
                "JOIN task_sessions s ON s.task_id = h.task_id "
                "WHERE h.new_status = 'remediating'").fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return []
    out = []
    for sid, at in rows:
        at = _epoch(at)
        if sid and at:
            out.append((str(sid), at))
    return out


def window_days(path: Path | None = None) -> int:
    """The fixed observation window once a run has set it, else the default."""
    try:
        data = json.loads(Path(path or WINDOW_PATH).read_text("utf-8"))
        days = data.get("days")
        if data.get("unit") == UNIT_VERSION and isinstance(days, int) and 1 <= days <= 90:
            return days
    except Exception:
        pass
    return WINDOW_DAYS


def window_from_history(ledger) -> int | None:
    """The day nine in ten comebacks had arrived by, or None while history
    holds fewer than ``RATE_FLOOR`` of them."""
    lags = sorted(r["came_back_after_days"] for r in ledger
                  if r.get("came_back") and r.get("came_back_after_days") is not None)
    if len(lags) < RATE_FLOOR:
        return None
    return max(1, min(90, math.ceil(lags[math.ceil(0.9 * len(lags)) - 1])))


def reply_sample(path: Path | None = None):
    """``(real, read)`` when rule 8's hits were read by hand on this machine:
    how many of the hits read were complaints about that delivery.  The page
    states it beside the reply count; without the record it states nothing."""
    try:
        data = json.loads(Path(path or REPLY_SAMPLE_PATH).read_text("utf-8"))
        real, read = data.get("real"), data.get("read")
        if data.get("unit") == UNIT_VERSION and isinstance(real, int) and isinstance(read, int) and 0 <= real <= read and read:
            return real, read
    except Exception:
        pass
    return None


# ── Building ────────────────────────────────────────────────────────────

class Ledger(list):
    """One row per request, oldest first, with what was read beside them."""

    def __init__(self, rows=()):
        super().__init__(rows)
        self.active_min = {}          # week -> the person's active minutes, all of them
        self.loose_tokens = 0         # AI cost not tied to a request
        self.program_sessions = 0     # sessions a program started (rule 2)
        self.unread_summaries = 0     # references whose summary is not on record
        self.window = WINDOW_DAYS


def _week(when) -> str:
    day = when.date() if isinstance(when, dt.datetime) else dt.date.fromisoformat(str(when)[:10])
    return (day - dt.timedelta(days=day.weekday())).isoformat()


def _new_request(project, sid, when, text):
    return {"opened": when, "project": project, "session": sid, "request": text[:160],
            "status": "open", "delivered_at": None, "closed_at": None,
            "capability": "", "headline": "", "checks": [], "verified": False,
            "verified_meaning": VERIFIED_MEANING, "accepted": False, "came_back": False,
            "came_back_at": None, "came_back_how": "", "came_back_reply": False,
            "came_back_reply_at": None, "came_back_reply_how": "", "came_back_reply_words": "",
            "redos": 0, "summaries": 0,
            "messages": 0.0, "start_s": 0.0, "steer_s": 0.0, "review_s": 0.0,
            "tokens": [0, 0, 0, 0], "replies": 0, "by_model": {}, "_redo": False}


def _charge(targets, seconds, field=None):
    for r in targets:
        r["messages"] += 1.0 / len(targets)
        r[field or ("review_s" if r["delivered_at"] else "steer_s")] += seconds / len(targets)


def _came_back(batch, when, how):
    for r in batch:
        if r["delivered_at"] and not r["came_back"]:
            r["came_back"], r["came_back_at"], r["came_back_how"] = True, when, how


def _came_back_by_reply(batch, when, how, words):
    for r in batch:
        if r["delivered_at"] and not r["came_back_reply"]:
            r.update(came_back_reply=True, came_back_reply_at=when, came_back_reply_how=how,
                     came_back_reply_words=words[:COMPLAINT_CHARS])


def _reopen(batch):
    for r in batch:
        r["redos"] += 1
        r["_redo"] = True
    return list(batch)


def _session_rows(project, sid, events, attention, done_mark, outside, ledger):
    """Walk one session's events (rules 4 to 7) and return its requests."""
    rows, open_, last, summarised = [], [], [], False
    marks = sorted(outside)          # (epoch, how): flags and Workflow rework for this session
    for i, ev in enumerate(events):
        kind = ev[0]
        when = ev[1]
        while marks and marks[0][0] <= when.timestamp():
            _, how = marks.pop(0)
            delivered = [r for r in rows if r["delivered_at"]]
            if delivered:
                at = max(r["delivered_at"] for r in delivered)
                _came_back([r for r in delivered if r["delivered_at"] == at], when, how)
        if kind == "use":
            targets = open_ or last
            if not targets:
                ledger.loose_tokens += sum(ev[2])
                continue
            for r in targets:
                r["tokens"] = [a + b / len(targets) for a, b in zip(r["tokens"], ev[2])]
                r["replies"] += 1.0 / len(targets)
                key = ev[3] + "|" + ev[4]
                r["by_model"][key] = r["by_model"].get(key, 0) + ev[2][3] / len(targets)
            continue
        if kind == "end":
            if summarised:
                continue
            for r in open_:
                if not r["delivered_at"]:
                    r.update(status="unread", closed_at=when)
                r["_redo"] = False
            if open_:
                last, open_ = open_, []
            continue
        if kind == "card":
            card = ev[2]
            summarised = True
            if card_refs.is_ref(card):
                ledger.unread_summaries += 1
                continue
            for r in open_:
                r["summaries"] += 1
            kind_of = str(card.get("type") or "").lower()
            if finishing(card):
                for r in open_:
                    if not r["delivered_at"]:
                        checks = [c for c in card.get("verified") or [] if isinstance(c, dict)]
                        r.update(status="delivered", delivered_at=when, closed_at=when,
                                 capability=str(card.get("title") or card.get("headline") or ""),
                                 headline=str(card.get("headline") or ""),
                                 checks=[str(c.get("check") or "") for c in checks if c.get("ok") is True],
                                 verified=verified(card), summary_type=kind_of)
                    r["_redo"] = False
            elif kind_of == "explain":
                for r in open_:
                    if not r["delivered_at"]:
                        r.update(status="answered", closed_at=when)
                    r["_redo"] = False
            else:
                continue                      # it asks, waits or is not finished: still open
            if open_:
                last, open_ = open_, []
            continue
        # A message of the person's.
        seconds = attention.get((project, sid, i), LONE_S)
        words = ev[2]
        verdict = _verdict(words)
        if verdict and not open_:
            what, how, rest = verdict
            judged = [r for r in last if r["delivered_at"]] or last
            if what == "thanks" or (what == "accept" and not rest):
                if judged:
                    _charge(judged, seconds, "review_s")
                    if what == "accept":
                        for r in judged:
                            r["accepted"] = bool(r["delivered_at"]) or r["accepted"]
                continue
            if judged and what in ("back", "redo"):
                if what == "back":
                    _came_back(judged, when, how)
                _charge(judged, seconds, "review_s")
                open_ = _reopen(judged)
                continue
            if judged and what == "accept":
                for r in judged:
                    r["accepted"] = bool(r["delivered_at"]) or r["accepted"]
                words = rest
        if open_:
            _charge(open_, seconds)
            continue
        judged = [r for r in last if r["delivered_at"]]
        how = reads_as_complaint(words) if judged and not verdict else ""
        if how:                                                # rule 8: it came back by reply
            _came_back_by_reply(judged, when, how, words)
            _charge(judged, seconds, "review_s")
            open_ = _reopen(judged)
            continue
        request = _new_request(project, sid, when, words)      # rule 4: one message, one request
        request["messages"], request["start_s"] = 1.0, float(seconds)
        open_ = [request]
        rows.append(request)
    # The Done mark: the sidebar's verdict on the session's newest delivery.
    delivered = [r for r in rows if r["delivered_at"]]
    if delivered and done_mark:
        at = max(r["delivered_at"] for r in delivered)
        if done_mark[0] >= at.timestamp():
            newest = [r for r in delivered if r["delivered_at"] == at]
            for r in newest:
                r["accepted"] = True
                r["review_s"] += done_mark[1] / len(newest)
    for how_at, how in marks:               # rework recorded after the last event
        if delivered:
            at = max(r["delivered_at"] for r in delivered)
            _came_back([r for r in delivered if r["delivered_at"] == at],
                       dt.datetime.fromtimestamp(how_at, dt.timezone.utc), how)
    return rows


def _finish(r: dict) -> dict:
    """A request as the ledger keeps it."""
    iso = lambda w: w.isoformat() if w else None    # noqa: E731
    out = {k: v for k, v in r.items() if not k.startswith("_") and k not in
           ("opened", "delivered_at", "closed_at", "came_back_at", "came_back_reply_at", "start_s", "steer_s",
            "review_s", "tokens", "by_model", "messages", "replies", "project")}
    lead = max(r["by_model"].items(), key=lambda kv: kv[1])[0] if r["by_model"] else "|"
    lag = reply_lag = None
    if r["came_back"] and r["came_back_at"] and r["delivered_at"]:
        lag = round(max(0.0, (r["came_back_at"] - r["delivered_at"]).total_seconds()) / 86400, 2)
    if r["came_back_reply"] and r["came_back_reply_at"] and r["delivered_at"]:
        reply_lag = round(max(0.0, (r["came_back_reply_at"] - r["delivered_at"]).total_seconds()) / 86400, 2)
    out.update({
        "when": iso(r["delivered_at"] or r["closed_at"] or r["opened"]),
        "opened": iso(r["opened"]), "delivered_at": iso(r["delivered_at"]),
        "project": r["project"].replace("C--Users-", "").split("-Documents-")[-1],
        "came_back_at": iso(r["came_back_at"]), "came_back_after_days": lag,
        "came_back_reply_at": iso(r["came_back_reply_at"]), "came_back_reply_after_days": reply_lag,
        "interventions": round(r["messages"], 2),
        "starting_min": round(r["start_s"] / 60, 2), "steering_min": round(r["steer_s"] / 60, 2),
        "reviewing_min": round(r["review_s"] / 60, 2),
        "attention_min": round((r["start_s"] + r["steer_s"] + r["review_s"]) / 60, 1),
        "tokens": {"fresh": round(r["tokens"][0] + r["tokens"][1]), "reread": round(r["tokens"][2]),
                   "written": round(r["tokens"][3])},
        "replies": round(r["replies"], 1),
        "model": lead.split("|")[0], "effort": lead.split("|")[1],
        "by_model": {k: round(v) for k, v in r["by_model"].items()},
        "unit": UNIT_VERSION,
    })
    return out


def build(projects_dir: Path, flags: Path | None = None, kanban: Path | None = None,
          window: int | None = None) -> Ledger:
    ledger = Ledger()
    ledger.window = int(window) if window else window_days()
    sessions, done_marks, files = {}, {}, []
    for proj in sorted(p for p in projects_dir.iterdir() if p.is_dir()):
        if any(s in proj.name for s in _SKIP_DIRS):
            continue
        for sid, at in _holds(proj).items():
            done_marks[(proj.name, sid)] = at
        for f in proj.glob("*.jsonl"):
            try:
                files.append((-f.stat().st_size, proj.name, f))
            except OSError:
                continue
    # Largest first: a resumed session's file holds the one it came from, so
    # the whole history is counted in the file that has all of it (rule 3).
    seen = Seen()
    for _, project, f in sorted(files, key=lambda x: (x[0], x[1], x[2].name)):
        ev = read_session(f, seen)
        ev = _merge(ev, _agent_replies(f.parent / f.stem / "subagents", seen))
        if ev and ev[0][0] == "program":
            ledger.program_sessions += 1
            ledger.loose_tokens += sum(sum(x[2]) for x in ev if x[0] == "use")
            continue
        if ev:
            sessions[(project, f.stem)] = ev

    # One timeline of the person's actions across all sessions: each carries
    # the attention since the previous action anywhere (or LONE_S).
    acts = [(ev[1].timestamp(), key, i) for key, evs in sessions.items()
            for i, ev in enumerate(evs) if ev[0] == "msg"]
    acts += [(at, key, None) for key, at in done_marks.items() if at and key in sessions]
    attention, mark_s, prev = {}, {}, None
    for at, key, i in sorted(acts, key=lambda a: a[0]):
        gap = at - prev if prev is not None else None
        seconds = gap if gap is not None and 0 <= gap < GAP_S else LONE_S
        prev = at
        if i is None:
            mark_s[key] = seconds
        else:
            attention[key + (i,)] = seconds
        week = _week(dt.datetime.fromtimestamp(at, dt.timezone.utc))
        ledger.active_min[week] = ledger.active_min.get(week, 0.0) + seconds / 60

    outside = collections.defaultdict(list)
    by_id = collections.defaultdict(list)
    for key in sessions:
        by_id[key[1]].append(key)
    for records, how in ((flagged(flags), "flag"), (remediated(kanban), "workflow")):
        for sid, at in records:
            for key in by_id.get(sid, ()):
                outside[key].append((at, how))

    rows = []
    for key, evs in sessions.items():
        mark = (done_marks[key], mark_s.get(key, 0.0)) if done_marks.get(key) else None
        rows.extend(_session_rows(key[0], key[1], evs, attention, mark, outside.get(key, ()), ledger))
    rows.sort(key=lambda r: r["opened"])
    ledger.extend(_finish(r) for r in rows)
    return ledger


# ── Reading the ledger ──────────────────────────────────────────────────

def rate(part: int, whole: int):
    """A rate with its count, or None below the floor."""
    return round(part / whole, 3) if whole >= RATE_FLOOR else None


def _matured(r: dict, now: dt.datetime, window: int) -> bool:
    at = _when(r.get("delivered_at") or "")
    return at is not None and (now - at).total_seconds() >= window * 86400


def tally(rows, now: dt.datetime | None = None, window: int = WINDOW_DAYS, prices=None) -> dict:
    """The five counts and what they cost, for one group of requests.
    Requests are grouped by the caller; a delivered one belongs to the week
    it was first delivered in."""
    now = now or dt.datetime.now(dt.timezone.utc)
    rows = list(rows)
    got = [r for r in rows if r.get("delivered_at")]
    old = [r for r in got if _matured(r, now, window)]
    out = {
        "requested": len(rows), "delivered": len(got),
        "accepted": sum(1 for r in got if r["accepted"]),
        "came_back": sum(1 for r in got if r["came_back"]),
        "answered": sum(1 for r in rows if r["status"] == "answered"),
        "open": sum(1 for r in rows if r["status"] == "open"),
        "unread": sum(1 for r in rows if r["status"] == "unread"),
        "matured": len(old), "maturing": len(got) - len(old),
        "came_back_matured": sum(1 for r in old if r["came_back"]),
        "came_back_reply": sum(1 for r in got if r.get("came_back_reply")),
        "came_back_reply_matured": sum(1 for r in old if r.get("came_back_reply")),
        "redos": sum(r["redos"] for r in got),
    }
    # Two rates, one per way of reading a comeback; they are never added.
    out["came_back_rate"] = rate(out["came_back_matured"], out["matured"])
    out["came_back_reply_rate"] = rate(out["came_back_reply_matured"], out["matured"])
    by_meaning = collections.Counter(r["verified_meaning"] for r in got if r["verified"])
    out["verified_by_meaning"] = {str(k): v for k, v in sorted(by_meaning.items())}
    out["verified"] = sum(by_meaning.values()) if len(by_meaning) <= 1 else None
    out["verified_meaning"] = next(iter(by_meaning), VERIFIED_MEANING) if len(by_meaning) <= 1 else None
    for name in ("starting_min", "steering_min", "reviewing_min", "interventions"):
        out[name] = round(sum(r[name] for r in got), 1)
    out["minutes"] = round(out["starting_min"] + out["steering_min"] + out["reviewing_min"], 1)
    out["tokens"] = {k: sum(r["tokens"][k] for r in got) for k in ("fresh", "reread", "written")}
    if got:
        n = len(got)
        out["each"] = {"minutes": round(out["minutes"] / n, 1),
                       "starting_min": round(out["starting_min"] / n, 1),
                       "steering_min": round(out["steering_min"] / n, 1),
                       "reviewing_min": round(out["reviewing_min"] / n, 1),
                       "messages": round(out["interventions"] / n, 1),
                       "tokens_written": round(out["tokens"]["written"] / n),
                       "tokens_fresh": round(out["tokens"]["fresh"] / n)}
    dollars = cost(got, prices)
    if dollars is not None:
        out["dollars"] = round(dollars, 2)
    return out


def cost(rows, prices) -> float | None:
    """Dollars for *rows* from a price table ``{model prefix: {fresh, reread,
    written}}`` in dollars per million tokens, or None without a table or
    when a model in the rows has no price (a number that cannot be read is
    left out)."""
    if not isinstance(prices, dict) or not prices:
        return None
    total = 0.0
    for r in rows:
        if not r.get("model"):
            if sum(r["tokens"].values()):
                return None
            continue
        price = next((p for name, p in prices.items() if r["model"].startswith(name)), None)
        if not isinstance(price, dict):
            return None
        total += sum(r["tokens"][k] * float(price.get(k, 0)) for k in ("fresh", "reread", "written")) / 1e6
    return total


def _grouped(ledger, key):
    out = collections.OrderedDict()
    for r in ledger:
        out.setdefault(key(r), []).append(r)
    return out


def lines(ledger, now: dt.datetime | None = None, prices=None) -> list:
    """One line per week, oldest first: the five counts, the person's active
    hours, the split of their minutes and the AI cost."""
    window = getattr(ledger, "window", WINDOW_DAYS)
    active = getattr(ledger, "active_min", {})
    weeks = _grouped(ledger, lambda r: _week(r["when"]))
    out = []
    for week in sorted(set(weeks) | set(active)):
        line = {"week_of": week}
        line.update(tally(weeks.get(week, ()), now, window, prices))
        # Requested is counted in the week the request was made.
        line["requested"] = sum(1 for r in ledger if _week(r["opened"]) == week)
        line["active_hours"] = round(active.get(week, 0.0) / 60, 1)
        line["window_days"] = window
        line["unit"] = UNIT_VERSION
        out.append(line)
    return out


def by_project(ledger, now=None, prices=None) -> dict:
    window = getattr(ledger, "window", WINDOW_DAYS)
    return {k: tally(v, now, window, prices) for k, v in sorted(_grouped(ledger, lambda r: r["project"]).items())}


def by_model(ledger, now=None, prices=None) -> dict:
    """The same numbers by model and reasoning level.  A view to read; a
    request is filed under the model that wrote most of its output."""
    window = getattr(ledger, "window", WINDOW_DAYS)
    groups = _grouped((r for r in ledger if r.get("delivered_at")),
                      lambda r: (r["model"] or "not recorded", r["effort"] or "not recorded"))
    return {" · ".join(k): tally(v, now, window, prices) for k, v in sorted(groups.items())}


def weekly(ledger):
    """``{week: [delivered, messages, minutes]}``: the short form the brief's
    kept line was first built on."""
    out = collections.OrderedDict()
    for r in ledger:
        if not r.get("delivered_at"):
            continue
        row = out.setdefault(_week(r["when"]), [0, 0, 0.0])
        row[0] += 1
        row[1] += r["interventions"]
        row[2] += r["attention_min"]
    return out


def monthly(ledger):
    out = collections.OrderedDict()
    for r in ledger:
        if not r.get("delivered_at"):
            continue
        row = out.setdefault(r["when"][:7], {"capabilities": 0, "interventions": 0, "attention_min": 0.0})
        row["capabilities"] += 1
        row["interventions"] += r["interventions"]
        row["attention_min"] += r["attention_min"]
    for row in out.values():
        n = row["capabilities"]
        row["interventions_per"] = round(row["interventions"] / n, 1)
        row["minutes_per"] = round(row["attention_min"] / n, 1)
    return out


# ── The page ────────────────────────────────────────────────────────────

def _n(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value >= 100:
        value = round(value)
    return f"{value:,}" if isinstance(value, (int, float)) else str(value)


def _short(tokens) -> str:
    tokens = float(tokens or 0)
    for size, unit in ((1e9, "B"), (1e6, "M"), (1e3, "k")):
        if tokens >= size:
            return f"{tokens / size:.1f}{unit}"
    return str(int(tokens))


def _rate_cell(line: dict, kind: str = "came_back") -> str:
    """One came-back rate with its count: by verdict, or (``came_back_reply``) by reply."""
    if line["matured"] == 0:
        return "<span class=m>none old enough</span>"
    counts = f"{line[kind + '_matured']} of {line['matured']}"
    if line[kind + "_rate"] is None:
        return f"{counts} <span class=m>(under {RATE_FLOOR}: no rate)</span>"
    return f"{line[kind + '_rate'] * 100:.1f}% <span class=m>({counts})</span>"


def _verified_cell(line: dict) -> str:
    seen = line["verified_by_meaning"]
    if len(seen) <= 1:
        return _n(line["verified"] or 0)
    return " | ".join(f"{n} <span class=m>(meaning {k})</span>" for k, n in seen.items())


def _table(head, rows) -> str:
    cells = "".join(f"<th>{html.escape(h)}</th>" for h in head)
    return f"<div class=scroll><table><tr>{cells}</tr>{''.join(rows)}</table></div>"


def _count_row(label: str, line: dict) -> str:
    each = line.get("each") or {}
    cols = [html.escape(label), _n(line["requested"]), _n(line["delivered"]), _verified_cell(line),
            _n(line["accepted"]), _n(line["came_back"]), _rate_cell(line),
            _n(line["came_back_reply"]), _rate_cell(line, "came_back_reply"), _n(line["maturing"]),
            f"{line['answered']} / {line['open']} / {line['unread']}",
            _n(line.get("active_hours")), _n(each.get("minutes")),
            " / ".join(_n(each.get(k)) for k in ("starting_min", "steering_min", "reviewing_min")) if each else "",
            _short(each.get("tokens_written")) if each else "",
            ("$" + _n(line["dollars"])) if "dollars" in line else ""]
    return "<tr>" + "".join(f"<td>{c}</td>" for c in cols) + "</tr>"


_COUNT_HEAD = ("", "Requested", "Delivered", "Verified", "Accepted", "Came back: tapped or flagged",
               "Tapped rate", "Came back: complaint reply", "Reply rate",
               "Still maturing", "Answered / open / no summary",
               "Your active hours", "Your minutes each",
               "Starting / steering / reviewing", "AI tokens written each", "Cost")


def headline(ledger, now=None, prices=None) -> dict:
    """This week's line and last week's, for the brief."""
    now = now or dt.datetime.now(dt.timezone.utc)
    this_week = _week(now)
    last_week = (dt.date.fromisoformat(this_week) - dt.timedelta(days=7)).isoformat()
    rows = {line["week_of"]: line for line in lines(ledger, now, prices)}
    return {"week": rows.get(this_week), "previous": rows.get(last_week),
            "week_of": this_week, "previous_week_of": last_week,
            "verified_means": VERIFIED_WORDS[VERIFIED_MEANING]}


def safeguard_lines() -> dict:
    """What the approved safeguards cost (``src/engine/safeguards.py``): for
    each one how often it caught something, how often it was let through
    (its false alarms) and the wait its checks added; what is listed for
    review; and each project's notes against their limit.  Empty parts when
    nothing is on record or the record cannot be read."""
    try:
        from engine import safeguards as sg
        if not sg.on():
            return {"cost": [], "review": [], "notes": []}
        notes = [dict(row, project=str(proj)) for proj, _reg in sg._all() for row in sg.notes_state(proj)]
        return {"cost": sg.cost(), "review": sg.review(), "notes": notes}
    except Exception:   # noqa: BLE001 - the scoreboard is still drawn without this part
        return {"cost": [], "review": [], "notes": []}


def _safeguards_html(data: dict) -> str:
    e = html.escape
    name = lambda p: Path(p).name  # noqa: E731
    listed = {r["id"]: "; ".join(k for k, _v in r["reasons"]) for r in data["review"]}
    if data["cost"]:
        rows = [f"<tr><td>{e(name(r['project']))}</td><td>{e(r['what'])}<div class=s>{e(r['kind'].replace('_', ' '))}"
                f"{', retired' if r['state'] == 'retired' else ''}</div></td><td>{e(r['class'])}</td>"
                f"<td>{r['fired']}</td><td>{r['let_through']}</td>"
                f"<td>{r['wait_seconds']:.2f} s over {r['asked']} checks"
                + (f"<div class=s>each run about {r['each_run_seconds']} s</div>" if r.get("each_run_seconds") else "")
                + f"</td><td>{e(listed.get(r['id'], ''))}</td></tr>" for r in data["cost"]]
        table = _table(("Project", "Safeguard", "Class", "Caught something", "Let through by you (false alarms)",
                        "Wait added", "Listed for review"), rows)
    else:
        table = "<p class=lead>No approved safeguards yet.</p>"
    notes = "".join(f"<li>{e(name(n['project']))}, {e(n['file'])}: {n['size']:,} of {n['limit']:,} bytes"
                    f"{' (over its limit)' if n['over'] else ''}</li>" for n in data["notes"])
    return ("<h2>Safeguards: what each one costs</h2>\n"
            "<p class=lead>A safeguard is a check you approved after sending work back. A serious one is never "
            "listed for review only because it stays silent.</p>\n" + table
            + (f"\n<h2>Notes against their limit</h2>\n<ul class=s>{notes}</ul>" if notes else ""))


def report_html(ledger, now=None, prices=None) -> str:
    e = html.escape
    now = now or dt.datetime.now(dt.timezone.utc)
    window = getattr(ledger, "window", WINDOW_DAYS)
    week_lines = lines(ledger, now, prices)
    total = tally(ledger, now, window, prices)
    total["active_hours"] = round(sum(getattr(ledger, "active_min", {}).values()) / 60, 1)
    head = headline(ledger, now, prices)
    top = []
    for label, key in (("This week", "week"), ("Last week", "previous")):
        if head[key]:
            top.append(_count_row(f"{label} ({head[key]['week_of']})", head[key]))
    rows_w = [_count_row(line["week_of"], line) for line in reversed(week_lines)]
    rows_p = [_count_row(name, line) for name, line in by_project(ledger, now, prices).items()]
    rows_m = [_count_row(name, line) for name, line in by_model(ledger, now, prices).items()]
    newest = [r for r in reversed(ledger) if r.get("delivered_at")][:400]
    rows_c = "".join(
        f"<tr><td>{e(r['when'][:10])}</td><td>{e(r['project'])}</td>"
        f"<td>{e(r['capability'])}<div class=s>{e(r['request'])}</div></td>"
        f"<td>{'yes' if r['verified'] else ''}</td><td>{'yes' if r['accepted'] else ''}</td>"
        f"<td>{e(r['came_back_how']) if r['came_back'] else ''}"
        f"{'reply<div class=s>' + e(r['came_back_reply_words']) + '</div>' if r.get('came_back_reply') else ''}</td>"
        f"<td>{r['attention_min']:.0f}</td><td>{_short(r['tokens']['written'])}</td></tr>"
        for r in newest)
    spoken_for = total["requested"] - total["unread"]
    lead = (f"{_n(total['delivered'])} delivered of {_n(spoken_for)} requested · {_n(total['verified'] or 0)} verified · "
            f"{_n(total['accepted'])} accepted · {_n(total['came_back'])} came back by a tap or flag · "
            f"{_n(total['came_back_reply'])} by a complaint reply"
            if total["requested"] else "No requests yet")
    sample = reply_sample()
    read_by_hand = (f" Read by hand, {sample[0]} of {sample[1]} hits were complaints about that delivery."
                    if sample else "")
    if total["unread"]:
        lead += (f". {_n(total['unread'])} more requests were made where no summary was written; "
                 "nothing can be said about those")
    return f"""<!doctype html><html><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>Capability ledger</title>
<style>
:root{{color-scheme:light dark;--bg:#fff;--fg:#1d1d1f;--mut:#6e6e73;--line:#e5e5ea}}
@media (prefers-color-scheme:dark){{:root{{--bg:#1c1c1e;--fg:#f2f2f7;--mut:#98989d;--line:#38383a}}}}
html[data-theme=dark]{{--bg:#1c1c1e;--fg:#f2f2f7;--mut:#98989d;--line:#38383a}}
html[data-theme=light]{{--bg:#fff;--fg:#1d1d1f;--mut:#6e6e73;--line:#e5e5ea}}
body{{font:15px/1.45 -apple-system,Segoe UI,sans-serif;background:var(--bg);color:var(--fg);margin:0;padding:20px;max-width:1200px}}
h1{{font-size:22px;margin:0 0 4px}} h2{{font-size:16px;margin:26px 0 8px}}
.lead{{color:var(--mut);margin:0 0 6px}}
.scroll{{overflow-x:auto}}
table{{border-collapse:collapse;width:100%}} td,th{{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);vertical-align:top}}
th{{font-size:12px;color:var(--mut);font-weight:600}} td{{white-space:nowrap}}
.s,.m{{color:var(--mut);font-size:13px}} .s{{white-space:normal}}
#caps td:nth-child(3){{white-space:normal}}
li{{margin:2px 0}}
</style>
<script>(function(){{var t=new URLSearchParams(location.search).get('theme');if(t)document.documentElement.dataset.theme=t;}})();</script>
</head><body>
<h1>Capability ledger</h1>
<p class=lead>{e(lead)}</p>
<p class=lead>Verified here means: {e(VERIFIED_WORDS[VERIFIED_MEANING])}. The count is shown beside your active hours and the came-back rate because how you slice your requests moves the count.</p>
<h2>This week against last week</h2>
{_table(_COUNT_HEAD, top) if top else '<p class=lead>Nothing in these two weeks.</p>'}
<h2>By week</h2>
{_table(_COUNT_HEAD, rows_w)}
<h2>By project</h2>
{_table(_COUNT_HEAD, rows_p)}
<h2>By model and reasoning level</h2>
<p class=lead>A view to read. Nothing switches a default from it. A request is filed under the model that wrote most of its output.</p>
{_table(_COUNT_HEAD, rows_m)}
{_safeguards_html(safeguard_lines())}
<h2>How it is counted (definition {UNIT_VERSION})</h2>
<ul class=s>
<li>A capability is one request of yours, read from your own messages. One message opens one request, however much it lists. Whatever you send while a request is open is steering on it.</li>
<li>Delivered: a finished summary with nothing left or broken closed it. Answered questions are closed and are not deliveries ({total['answered']} so far; {total['open']} requests are open).</li>
<li>Came back, tapped or flagged: you opened your reply with "Problem:", flagged the summary, or its Workflow task went to rework.</li>
<li>Came back, complaint reply: your next message in that session after a delivery opened on a failure phrase ("not working", "still broken") or a strong word. It is a reading of your words, so it misses a calm complaint and some hits are about something else.{e(read_by_hand)} The two came-back numbers are never added together.</li>
<li>A redo after either kind is charged to the original request and counted once ({total['redos']} redos).</li>
<li>The came-back rate takes a capability once it is {window} days old; younger ones are still maturing. No rate is drawn from fewer than {RATE_FLOOR}.</li>
<li>Your minutes are your active time on one timeline across all sessions: starting is the message that opens a request, steering is what you send until its first delivery, reviewing is what you send after it and your Done mark. Reading that leaves no record is not in it.</li>
<li>AI tokens are from the sessions' own records, sub-agents included, each reply counted once. {_short(getattr(ledger, 'loose_tokens', 0))} tokens were not tied to a request ({getattr(ledger, 'program_sessions', 0)} sessions were started by a program). {getattr(ledger, 'unread_summaries', 0)} summaries could not be read and closed nothing.</li>
</ul>
<h2>Delivered, newest first</h2>
<div class=scroll><table id=caps><tr><th>Date</th><th>Project</th><th>Capability and request</th><th>Verified</th><th>Accepted</th><th>Came back</th><th>Your minutes</th><th>Tokens written</th></tr>{rows_c}</table></div>
</body></html>"""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--projects", default=str(Path.home() / ".claude" / "projects"))
    ap.add_argument("--out", default=str(REPO / "data" / "capability_ledger.jsonl"))
    ap.add_argument("--html", default=str(REPO / "src" / "web" / "static" / "scratch" / "capability-ledger.html"))
    ap.add_argument("--prices", default="", help="a JSON price table: {model prefix: {fresh, reread, written}} "
                                                 "in dollars per million tokens")
    ap.add_argument("--print", action="store_true", help="print the weekly table")
    a = ap.parse_args(argv)
    prices = json.loads(Path(a.prices).read_text("utf-8")) if a.prices else None
    ledger = build(Path(a.projects))
    fixed = window_from_history(ledger)
    if fixed and not WINDOW_PATH.exists():
        # The first run with enough comebacks sets the window for good.
        WINDOW_PATH.parent.mkdir(parents=True, exist_ok=True)
        WINDOW_PATH.write_text(json.dumps({"days": fixed, "unit": UNIT_VERSION}), encoding="utf-8")
        ledger.window = fixed
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in ledger), encoding="utf-8")
    os.replace(tmp, out)
    if a.html:
        page = Path(a.html)
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_text(report_html(ledger, prices=prices), encoding="utf-8")
    if a.print:
        for line in lines(ledger, prices=prices):
            each = line.get("each") or {}
            print(f"{line['week_of']}  asked {line['requested']:4d}  delivered {line['delivered']:4d}  "
                  f"verified {line['verified'] or 0:4d}  accepted {line['accepted']:3d}  "
                  f"came back {line['came_back']:2d}  by reply {line['came_back_reply']:2d}  "
                  f"hours {line['active_hours']:5.1f}  "
                  f"min each {each.get('minutes', 0):5.1f}")
        for r in safeguard_lines()["cost"]:
            print(f"safeguard {r['id']}  stopped {r['fired']:3d}  let through {r['let_through']:2d}  "
                  f"wait {r['wait_seconds']:.2f}s over {r['asked']} checks  {r['what']}")
    print(f"{len(ledger)} requests, {sum(1 for r in ledger if r.get('delivered_at'))} delivered -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
