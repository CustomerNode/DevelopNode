"""Check a draft end-of-turn summary before stopping.

Most sent-back summaries are sent back for length: a session cannot count its
own words while it writes, so it guesses, stops, and is sent back.  This
check lets it count first.

Two commands, one module::

    python src/engine/handoff_check.py --start [type]   # a skeleton to fill in
    python src/engine/handoff_check.py <<'CARD' ... CARD   # the draft, piped in (never a file)

``--start`` builds the quality in before anything is written: a card
skeleton of the right type, every required key present, each value a
placeholder naming its budget, and what the session's own history fixes
already filled in: the path's first step and the big picture from the last
summary, the asks from the user's requests, a choice not yet answered.

The check runs the draft through the same rules the stop uses
(``engine.smart_termination.review``, which calls ``handoff_rules`` and
``handoff_evidence``), with the facts read from the session's own transcript
when it can find it, and prints the word count and every problem at once;
too long, it prints where the words are, so the cut lands first time.  A
draft that passes is stamped (``smart_termination.stamp_card``): the stop
refuses a card without that stamp.  Exit 0 when the stop would let it
through, 1 when it would send it back, 2 when there is nothing to check.

The transcript is found through ``CLAUDE_CODE_SESSION_ID`` (the CLI sets it
for every tool call) or ``--session <id>``.  The check's own tool calls are
left out of the facts, so a card that says "no tools used" is judged on the
work, not on the check.  Without a transcript only the card's own rules run,
and the output says so.  Read-only apart from the stamp.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from types import SimpleNamespace

_REPO = Path(__file__).resolve().parents[2]
# The check's own run, not a test file named after it ("test_handoff_check.py"):
# hiding that one dropped the session's test runs from its own evidence.
_SELF = re.compile(r"(?<![\w])handoff_check\b")


def as_message(draft: str) -> str:
    """The draft as a final message: a bare card JSON is fenced."""
    text = (draft or "").strip()
    if "```handoff" in text:
        return text
    if text.startswith("{"):
        return "```handoff\n" + text + "\n```"
    return text


_START = re.compile(r"(?<![\w])handoff_check\b[^\n]*--start\b")


def started_this_turn(rows: list) -> bool:
    """Whether the skeleton (``--start``) ran since the user's latest message.

    Cards drafted without it come in at 130 words and bounce two or three
    times; the skeleton prints the targets that make the first draft fit.
    Automated messages (a background job's notice, the stop's own feedback)
    do not start a new turn."""
    from engine import handoff_evidence as ev
    last = -1
    for i, r in enumerate(rows):
        if r.get("kind") != "user":
            continue
        e = SimpleNamespace(**{"auto": "", **r})
        text = ev.clean_request(r.get("text") or "")
        if ev._automated(e) or text.startswith("Stop hook feedback") or not ev._is_request(text):
            continue
        last = i
    if last >= 0 and TEMPLATE_MARK in (rows[last].get("text") or ""):
        return True   # the skeleton came with the user's message (template_note)
    return any(r.get("kind") == "tool_use" and _START.search(r.get("desc") or "") for r in rows[last + 1:])


# The skeleton delivered with the user's message, so a turn does not spend a
# round trip fetching it.  The web server appends it to the message as a
# hidden note (the same kind of block as the tone note, stripped from every
# bubble, title and reading of the user's words).
TEMPLATE_MARK = "[VibeNode summary template]"
TEMPLATE_PREF = "summary_template_with_message"


def template_note(session_id: str, prompt: str, cwd: str = "", freeform: bool = False) -> str:
    """The hidden note carrying this turn's skeleton, '' when there is none to give."""
    facts = facts_for(session_id, cwd, extra_user=prompt)
    kind = suggested_type(facts)
    body = start_text(kind, facts, freeform=freeform)
    if "⟦" in body:
        return ""   # would break out of the note
    return ("⟦VN-NOTE⟧\n" + TEMPLATE_MARK + " Hidden from the user; do not mention it. This is the skeleton "
            "--start would print for the message above, so do NOT run --start this turn: fill this in when "
            "you write your final summary (run --start <type> only when another card type fits better).\n"
            + _bar_reminder() + body + "\n⟦/VN-NOTE⟧")


def _entries(session_id: str, cwd: str, started: list | None = None, extra_user: str = "") -> list:
    from engine.backends.claude_store import ClaudeJsonlStore
    rows = ClaudeJsonlStore().read_log_entries(session_id, cwd, max_entries=0) if session_id else []
    if extra_user:
        rows = list(rows) + [{"kind": "user", "text": extra_user}]
    if started is not None:
        started.append(started_this_turn(rows))
    out, skip = [], set()
    for r in rows:
        if r.get("kind") == "tool_use" and _SELF.search(r.get("desc") or ""):
            skip.add(r.get("id"))
            continue
        if r.get("kind") == "tool_result" and r.get("tool_use_id") in skip:
            continue
        out.append(SimpleNamespace(**{"name": "", "desc": "", "id": "", "tool_use_id": "",
                                      "is_error": False, **r}))
    return out


def home_folder(session_id: str) -> str:
    """The folder the session with this unique id was started in, '' when it
    cannot be tied to the id.

    Bound to the id by Claude itself: the session's history file is
    ``~/.claude/projects/<encoded home folder>/<session id>.jsonl``, so the
    answer is the first recorded ``cwd`` whose encoding equals the directory
    name (the engine's own rule, ``_transcript_cwd``).  A ``cwd`` line alone is
    not enough: it follows every ``cd``, and a bad wake can record a wrong
    folder.  No match means no folder, and no folder means no project checks."""
    if not session_id:
        return ""
    try:
        from shared.paths import encode_cwd
    except Exception:
        return ""
    for f in (Path.home() / ".claude" / "projects").glob(f"*/{session_id}.jsonl"):
        home = f.parent.name
        try:
            with open(f, encoding="utf-8", errors="replace") as fh:
                for i, line in enumerate(fh):
                    if i > 2000:
                        break
                    if '"cwd"' not in line:
                        continue
                    try:
                        cwd = json.loads(line).get("cwd")
                    except ValueError:
                        continue
                    if isinstance(cwd, str) and cwd and encode_cwd(cwd) == home:
                        return cwd
        except OSError:
            continue
    return ""


def facts_for(session_id: str, cwd: str = "", extra_user: str = ""):
    """The stop's facts for this session, or None when its transcript is
    not found.  ``extra_user`` is a message the user is sending now, not yet
    in the transcript."""
    if not session_id and not extra_user:
        return None
    try:
        from engine import handoff_evidence as ev
        started = []
        entries = _entries(session_id, cwd, started, extra_user)
        if not entries:
            return None
        facts = ev.facts_from_entries(entries)
        facts.started = bool(started and started[0])
        facts.session_id = session_id
        facts.cwd = home_folder(session_id)
        return facts
    except Exception:
        return None


def ended_waiting_on_background(session_id: str, cwd: str = "") -> bool:
    """``handoff_evidence.ended_waiting_on_background`` for a session read
    from its history on disk (the session need not be running).  False when
    the history is missing or cannot be read."""
    if not session_id:
        return False
    try:
        from engine import handoff_evidence as ev
        return ev.ended_waiting_on_background(_entries(session_id, cwd))
    except Exception:
        return False


def freeform_on() -> bool:
    """Whether this CLI's session captured Freeform ON (the engine sets the
    environment name when it launches the CLI).  Advisory: the stop re-judges
    from the engine's own record, and the stamp never lets a bad card through."""
    try:
        from shared import freeform as sw
        return sw.session_env_on()
    except Exception:
        return False


def _with_bar(card: dict, session_id: str, facts=None) -> dict:
    """The card with its ``bar`` block as the session's history records it
    (``src/engine/done_bar.py``): the bar set for the work, each proof's state,
    each change.  Only when summaries are sent by reference, because then the
    card this check stores is the card that is shown; a session that sends
    its own text shows the card without the block."""
    try:
        from shared import card_refs
        if not session_id or not card_refs.enabled():
            return card
        from engine import done_bar
        card = done_bar.attach_for(card, session_id, getattr(facts, "cwd", "") or "")
    except Exception:   # noqa: BLE001 - the block never fails a check
        return card
    try:
        # The Approve band a safeguard waits on (src/engine/safeguards.py): a
        # proposal, a request to let one through, to retire one, or to raise a
        # notes limit.  Written from the record, like the bar block above.
        from engine import safeguards
        return safeguards.attach_for(card, session_id, getattr(facts, "cwd", "") or "")
    except Exception:   # noqa: BLE001
        return card


def bar_text(facts) -> str:
    """The work's bar as the session's history has it, said before the first
    draft: each proof and whether it is shown, or that no bar was stated.
    Nothing for a session with no open work, or while the rule is off."""
    try:
        from engine import done_bar
        sid = getattr(facts, "session_id", "") or ""
        if not sid or done_bar.mode(done_bar.PREF_BAR) == "off":
            return ""
        cwd = getattr(facts, "cwd", "") or ""
        work = done_bar.work_for(sid, cwd)
        if work is None or not work.any():
            return ""
        return ("THIS WORK'S BAR, AS YOUR HISTORY HAS IT (a summary that says done needs every proof shown "
                "by a run after your last edit):\n" + done_bar.show_text(sid, cwd) + "\n")
    except Exception:   # noqa: BLE001 - the skeleton never fails on this
        return ""


def _bar_reminder() -> str:
    """One line asking for the bar before the first edit, while that rule is on."""
    try:
        from engine import done_bar
        return done_bar.REMINDER if done_bar.mode(done_bar.PREF_BAR) != "off" else ""
    except Exception:   # noqa: BLE001
        return ""


def check(draft: str, facts=None, session_id: str = "", freeform=None) -> dict:
    """{ok, words, limit, reason, table} for one draft.

    ``freeform`` is the session's Freeform switch (default: this CLI's
    environment).  With it on, the word count and table are of the card
    WITHOUT freeform, which is shown as a "not counted" row."""
    from engine import handoff_rules as rules
    from engine import smart_termination as st
    if freeform is None:
        freeform = freeform_on()
    message = as_message(draft)
    card, _prose, err = rules.extract(message)
    have_card = isinstance(card, dict) and not err
    as_written = card
    if have_card and not (_prose or "").strip():
        barred = _with_bar(card, session_id, facts)
        if barred != card:
            card = barred
            message = as_message(json.dumps(card, ensure_ascii=False))
    counted, ff_words = card, None
    if have_card and freeform:
        from engine import freeform_rules as ff
        fs = ff.coerce_state(freeform, facts)
        counted, ffv = ff.split(card, fs)
        if isinstance(ffv, str):
            ff_words = len(ffv.split())
    words = rules.card_words(counted) if have_card else None
    table = rules.word_table(counted) if have_card else []
    if ff_words is not None:
        table = [("freeform", ff_words, False, None)] + table
    if freeform:
        reason = st.review(message, continued=False, sendbacks=0, facts=facts, self_check=False,
                           freeform=freeform)
    else:
        reason = st.review(message, continued=False, sendbacks=0, facts=facts, self_check=False)
    if have_card and facts is not None and getattr(facts, "started", True) is False:
        # No stamp without the skeleton: the stop refuses an unstamped card,
        # so a session cannot skip the step that sets the target lengths.
        kind = card.get("type") if card.get("type") in rules.TYPES else "done"
        skip = ("Run the skeleton first, then rewrite the card to its targets (about "
                f"{int(rules.MAX_WORDS * 0.8)} words, headline {int(rules.MAX_HEADLINE_WORDS * 0.7)}, "
                f"answer {int(rules.MAX_ANSWER_WORDS * 0.75)}):\n  {_command()} --start {kind}\n"
                "Cards written without it come in long and are sent back two or three times.")
        reason = ("Smart termination: your handoff card was sent back.\n\n" + skip
                  + ("\n\n" + reason.split("\n\n", 1)[1] if reason and "\n\n" in reason else ""))
    if reason is None and have_card:
        foreign = getattr(st, "foreign_card_problem", lambda *_a: [])(card, session_id)
        if foreign:
            reason = "Smart termination: your handoff card was sent back.\n\n" + "\n".join(foreign)
    ref = None
    if have_card:
        save_draft(card, session_id)
    if reason:
        note_misses(session_id, reason)
    if reason is None and have_card:
        # The stamp the stop looks for: this exact card passed. Written only
        # on a pass, so a failing draft never satisfies the stop.
        st.stamp_card(card, session_id)
        if as_written is not card:
            # The card as the session wrote it passed too: the block added
            # above is read by no rule.  A session that ends on its own text
            # (a card another program must find word for word in the message)
            # is then not told its card was never checked.
            st.stamp_card(as_written, session_id)
        ref = stored_ref(card)
    return {"ok": reason is None, "words": words, "limit": rules.MAX_WORDS,
            "reason": reason, "table": table, "ref": ref, "card": card if have_card else None}


# ── Write the summary once ───────────────────────────────────────────────
# Measured on 1,685 turns: the summary phase was 54 of a typical turn's 100
# seconds, and the check itself one second.  The time was the session writing:
# the whole card into the check, the same card again as its final message, and
# the whole card once more for every failed check.  Two things remove that
# without changing a rule:
#   * a passing card is stored (shared/card_refs.py) and the session ends on a
#     pointer to it, so the card is written once;
#   * after a failed check the session pipes only the fields it changes into
#     ``--patch``; they are merged over its last draft and every rule runs on
#     the merged card.
# The last draft is kept per session id, so no two sessions share one.

def _state_dir() -> Path:
    import tempfile
    return Path(tempfile.gettempdir()) / "vibenode-smart-termination"


def _session_file(kind: str, session_id: str):
    """This session's own file of one kind ("drafts", "misses"); None without an id."""
    safe = re.sub(r"[^A-Za-z0-9_-]", "", session_id or "")
    return (_state_dir() / kind / (safe + ".json")) if safe else None


def _draft_path(session_id: str):
    return _session_file("drafts", session_id)


def save_draft(card: dict, session_id: str) -> None:
    p = _draft_path(session_id)
    if p is None:
        return
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".%d.tmp" % os.getpid())
        tmp.write_text(json.dumps(card, ensure_ascii=True), "utf-8")
        os.replace(tmp, p)
    except Exception:
        pass


def load_draft(session_id: str):
    p = _draft_path(session_id)
    try:
        card = json.loads(p.read_text("utf-8")) if p is not None else None
    except Exception:
        return None
    return card if isinstance(card, dict) else None


def merge(base, patch):
    """*patch* laid over *base*: an object merges key by key, ``null`` removes
    a key, anything else (a string, a list, a number) replaces the value."""
    if not isinstance(base, dict) or not isinstance(patch, dict):
        return patch
    out = dict(base)
    for k, v in patch.items():
        if v is None:
            out.pop(k, None)
        elif isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = merge(out[k], v)
        else:
            out[k] = v
    return out


PATCH_NO_DRAFT = ("Not checked: --patch changes the last card this session piped into the check, and there "
                  "is none on record. Pipe the whole card in once first.")
PATCH_NOT_OBJECT = ("Not checked: --patch takes one JSON object holding only the fields you change, for "
                    "example {\"headline\": \"...\", \"needs\": {\"next\": \"...\"}}. null removes a field; "
                    "a list is replaced whole.")


def patched_draft(patch_text: str, session_id: str):
    """``(merged card as text, error)`` for a ``--patch`` call."""
    base = load_draft(session_id)
    if base is None:
        return None, PATCH_NO_DRAFT
    text = (patch_text or "").strip()
    m = re.search(r"(?ms)^[ \t]*(`{3,}|~{3,})[^\n]*\n(.*?)^[ \t]*\1[ \t]*$", text)
    if m:
        text = m.group(2).strip()
    try:
        patch = json.loads(text)
    except ValueError as e:
        return None, PATCH_NOT_OBJECT + f" (It was not valid JSON: {e}.)"
    if not isinstance(patch, dict):
        return None, PATCH_NOT_OBJECT
    return json.dumps(merge(base, patch), ensure_ascii=False), None


# ── A session learns from its own misses ─────────────────────────────────
# Every failed check is counted per session by what it failed on, and the
# skeleton lists that session's most frequent ones, in the check's own words,
# so the next first draft avoids them.  The check already has the failures;
# this costs the session nothing but a few lines to read.

_MISS_LINE = re.compile(r"^(?:- |Not allowed in |Labels the user may not know)")
MISSES_SHOWN = 3


def miss_lines(reason: str) -> list:
    """The separate problems in a send-back reason, one line each."""
    out = []
    for line in (reason or "").splitlines():
        line = line.strip()
        if _MISS_LINE.match(line):
            out.append(line[2:] if line.startswith("- ") else line)
    return out


def _miss_key(line: str) -> str:
    """What kind of problem a line is: quoted text and numbers taken out, so
    the same rule counts as one whatever it quoted."""
    return re.sub(r"\s+", " ", re.sub(r"\"[^\"]*\"|\([^)]*\)|\d+", "#", line))[:60]


def note_misses(session_id: str, reason: str) -> None:
    p = _session_file("misses", session_id)
    if p is None:
        return
    try:
        try:
            data = json.loads(p.read_text("utf-8"))
        except Exception:
            data = {}
        if not isinstance(data, dict):
            data = {}
        for line in miss_lines(reason):
            rec = data.get(_miss_key(line)) if isinstance(data.get(_miss_key(line)), list) else [0, ""]
            data[_miss_key(line)] = [int(rec[0]) + 1, line[:220]]
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".%d.tmp" % os.getpid())
        tmp.write_text(json.dumps(data, ensure_ascii=True), "utf-8")
        os.replace(tmp, p)
    except Exception:
        pass


def top_misses(session_id: str, n: int = MISSES_SHOWN) -> list:
    """``[(times, the check's words)]`` for what this session's drafts failed on at least twice."""
    p = _session_file("misses", session_id)
    try:
        data = json.loads(p.read_text("utf-8")) if p is not None else {}
    except Exception:
        return []
    rows = [(int(v[0]), str(v[1])) for v in data.values() if isinstance(v, list) and len(v) == 2 and int(v[0]) >= 2]
    return sorted(rows, key=lambda r: -r[0])[:n]


def own_misses_text(session_id: str) -> str:
    rows = top_misses(session_id)
    if not rows:
        return ""
    return ("THIS SESSION'S DRAFTS WERE SENT BACK MOST FOR (get these right in the first draft):\n"
            + "".join(f"  {n}x  {text}\n" for n, text in rows))


def asked_text(facts) -> str:
    """What the user's latest message asks for, part by part, so a finished
    card accounts for each part and for any number of things asked for."""
    if facts is None:
        return ""
    try:
        from engine import handoff_evidence as ev
        latest = ev._latest_request(facts)
        items, counts = ev.asked_items(latest), ev.asked_counts(latest)
    except Exception:
        return ""
    out = ""
    if items:
        out += ("THE USER'S LAST MESSAGE ASKS FOR " + str(len(items)) + " SEPARATE THINGS. A done card gives each "
                "its own short line in \"status\" (done, or remaining with why):\n"
                + "".join(f"  {i + 1}. {_short(it, 16)}\n" for i, it in enumerate(items)))
    for n, phrase in counts:
        out += (f"THE USER NAMED A NUMBER: {n} {phrase}. Say how many are done "
                f"(\"{n} of {n} {phrase.split()[-1]}\", or how many and which are left).\n")
    return out


def stored_ref(card: dict):
    """The pointer for a card that just passed, when summaries are sent by
    reference and the card is safely on disk; else None (send the full card)."""
    try:
        from shared import card_refs
        if not card_refs.enabled():
            return None
        return card_refs.store(card)
    except Exception:
        return None


def ok_text(res: dict, patched: bool) -> str:
    """What a passing check tells the session to end its turn on."""
    if res.get("ref"):
        from shared import card_refs
        return ("OK: this summary passed and is on record. End your turn with exactly these three lines "
                "and nothing else; do NOT write the card again:\n" + card_refs.ref_block(res["ref"]))
    if patched and res.get("card") is not None:
        return ("OK: the stop would let this summary through. Send exactly this card as your final message:\n"
                "```handoff\n" + json.dumps(res["card"], ensure_ascii=False) + "\n```")
    return "OK: the stop would let this summary through."


def retry_hint(session_id: str) -> str:
    if _draft_path(session_id) is None:
        return ""
    return ("\nDo NOT rewrite the whole card. Pipe only the fields you change; they are merged over this "
            "draft and every rule runs again:\n  " + _command() + " --patch <<'CARD'\n"
            "  {\"headline\": \"...\"}\n  CARD")


def where_the_words_are(table: list, limit: int) -> str:
    """The counted fields, biggest first, and how much to cut."""
    counted = sorted([(w, n) for w, n, c, _cap in table if c and n], key=lambda t: -t[1])
    total = sum(n for _w, n in counted)
    lines = [f"Where the words are (counted toward the {limit}; cut {total - limit}):"]
    lines += [f"  {n:3d}  {w}" for w, n in counted[:12]]
    skipped = [w for w, n, c, _cap in table if not c and n]
    if skipped:
        lines.append("  not counted: " + ", ".join(sorted({w.split("[")[0].split(".")[0] for w in skipped})))
    lines.append(trim_plan(counted, limit))
    return "\n".join(lines)


TRIM_MARGIN = 10


def trim_plan(counted: list, limit: int) -> str:
    """A cut that lands well under the limit in one pass.

    Sessions cut exactly the overshoot, miscount by a few words and are sent
    back again (137, then 122, then a pass).  The plan aims TRIM_MARGIN
    under the limit and spreads the cut over the biggest fields in
    proportion to their size, so each gets a word count to write to.
    """
    total = sum(n for _w, n in counted)
    aim = limit - TRIM_MARGIN
    need = total - aim
    if need <= 0:
        return ""
    big = [(w, n) for w, n in counted if n >= 6][:5] or counted[:3]
    pool = sum(n for _w, n in big)
    out, left = [], need
    for i, (w, n) in enumerate(big):
        cut = left if i == len(big) - 1 else min(left, round(need * n / pool))
        cut = min(cut, n - 2)
        if cut <= 0:
            continue
        out.append(f"  {w}: at most {n - cut} words (now {n})")
        left -= cut
    return (f"Trim plan, one pass (lands near {aim}, {TRIM_MARGIN} under the limit so a miscount still passes):\n"
            + "\n".join(out))


# ── The skeleton ─────────────────────────────────────────────────────────

def _short(text: str, n: int = 10) -> str:
    w = (text or "").split()
    return " ".join(w[:n]) + ("…" if len(w) > n else "")


def suggested_type(facts) -> str:
    """explain when the user's latest message asks something, else done."""
    try:
        from engine import handoff_evidence as ev
        if facts is not None and ev.is_question(getattr(facts, "last_user", "") or ""):
            return "explain"
    except Exception:
        pass
    return "done"


def skeleton(kind: str, facts=None, freeform: bool = False) -> dict:
    """A card of ``kind`` with every required key, placeholders naming each
    budget, and what history fixes filled in.  With ``freeform`` (the session
    captured it ON) the first key is "freeform", except on a working card, which
    does not carry one."""
    from engine import handoff_rules as rules
    from engine import smart_termination as st
    # A split-view template ("form", "pairs") is a needs_you decision whose
    # answers live in its items (SPLIT_TEMPLATES in handoff_rules.py).
    split = kind if kind in rules.SPLIT_TEMPLATES else ""
    if split:
        kind = "needs_you"
    if kind not in rules.TYPES:
        raise ValueError("type must be one of: " + ", ".join(rules.TYPES + tuple(rules.SPLIT_TEMPLATES)))
    prev_path = (getattr(facts, "prev_path", "") or "") if facts else ""
    prev_big = (getattr(facts, "prev_big", "") or "") if facts else ""
    requests = list(getattr(facts, "requests", []) or []) if facts else []
    last_user = (getattr(facts, "last_user", "") or "") if facts else ""
    open_choice = getattr(facts, "open_choice", None) if facts else None
    L, H, A, Z = rules.MAX_LINE_WORDS, rules.MAX_HEADLINE_WORDS, rules.MAX_ANSWER_WORDS, st.ZOOM_MAX_CHARS

    card = {
        "type": kind,
        "path": [prev_path or "<area the user knows, ≤4 words; keep the first step all session>",
                 "<the thing itself, ≤4 words>"],
        "title": f"<name of the thing: ≤{rules.MAX_TITLE_WORDS} words, ≤{rules.MAX_TITLE_CHARS} chars, "
                 "no verb first, no question word, no : , ; . ? !>",
        "headline": f"<≤{H} words: what happened to it, naming the project and the exact thing>",
        "context": f"<≤{L} words: what we are working on, plain words>",
        "answer": f"<Short: ≤{A} words, one level past the headline, never a repeat of it>",
        "explained": f"<Plain words: markdown, ## headings, ≥{st.EXPLAINED_MIN_WORDS} words and longer "
                     "than Short; every fact of the card, each insider term explained; NOT counted>",
        "full_answer": "<Full: markdown, everything behind it, no limit; NOT counted>",
        "what_was_done": f"<≤{L} words: what you actually did this turn, true to the tools you ran>",
        "checked": f"<≤{L} words: what you looked at to be sure, true to the tools you ran>",
        "asks": ([{"ask": _short(r), "state": "<done | answered | replaced | needs_you | blocked | working>"}
                  for r in requests[-4:]]
                 or [{"ask": "<the user's request, a few of the user's own words>", "state": "done"}]),
        "zoom": {"big": prev_big or f"<≤{Z} chars: what the whole session is for; same every card>",
                 "task": _short(last_user, 6) if last_user and len(_short(last_user, 6)) <= Z
                 else f"<≤{Z} chars: the user's latest ask in the user's words>",
                 "now": f"<≤{Z} chars: what changed for the user this turn>"},
    }
    needs = {"kind": "none", "why": f"<≤{L} words: why nothing waits on the user>",
             "next": f"<≤{L} words: what happens next, never 'once you confirm'>"}
    if kind == "done":
        card["status"] = {"done": ["<≤4 items, ≤%d words each>" % L], "remaining": [], "broken": []}
        card["verified"] = [{"check": "<what was checked>", "result": "<what it showed>", "ok": True}]
        card["links"] = [{"label": "<what to review: the page, commit or files>", "kind": "link|file|commit|image",
                          "url": "</static/... or http://... that loads; a scratch page needs an image link too>"}]
        card["validate"] = {"how": f"<≤{L} words: how the user sees it work himself>",
                            "url": "<a page the user opens NOW: /static/... or http://...; never the app's front page, never a screenshot>",
                            "later": "<only when the real moment is later; else drop this key>"}
    elif kind == "explain":
        pass
    elif kind == "deliverable":
        card["deliverable"] = {"kind": "<email|notes|report|…>", "title": "<its title>",
                               "body": "<the text, markdown; NOT counted>"}
    elif kind == "working":
        needs = {"kind": "none", "why": "<what your own background work is doing>",
                 "next": "<what you do when it reports>", "eta_minutes": "<a number of minutes>",
                 "stages": ["<the job's stages in order, 2 to 8 short names>"], "stage": "<the one running>"}
    elif kind == "blocked":
        needs = {"kind": "none", "why": "<exactly what outside your control blocks you>",
                 "next": "<what happens next>",
                 "tried": [{"what": "<a way you tried>", "result": "<what happened>"},
                           {"what": "<a second way>", "result": "<what happened>"}]}
    elif kind == "needs_you":
        needs = {"kind": "decision",
                 "ask": f"<≤{L} words: the one yes-or-no the user can picture, project and thing named, no code>",
                 "why": f"<≤{L} words: why the recommended choice wins>",
                 "next": f"<≤{L} words: what you do after the user's answer>",
                 "replies": [
                     {"key": "A", "label": "<the choice spelled out>", "reply": "<what the button sends>",
                      "what": "<≥6 words: what it is>", "gain": "<≥6 words: what it gets the user>",
                      "verdict": "<≥6 words: why it beats the others>", "recommended": True},
                     {"key": "B", "label": "<the other choice>", "reply": "<what the button sends>",
                      "what": "<≥6 words>", "gain": "<≥6 words>",
                      "verdict": "<≥6 words: why the recommended one wins over it>"}]}
    if split:
        t = rules.SPLIT_TEMPLATES[split]
        needs = {"kind": "decision",
                 "ask": f"<≤{L} words: what the user answers, project and thing named, no code>",
                 "why": f"<≤{L} words: why these block the work>",
                 "next": f"<≤{L} words: what you do with the answers>",
                 split: [dict(t["example"], id=f"<short id {i + 1}>") for i in range(max(t["min"], 2))]}
        if split == "matrix":
            needs["matrix_page"] = "<the live page every axis switches: http://127.0.0.1:<port>/... or /static/...>"
    card["needs"] = needs
    head = {"type": card["type"]}
    if kind != "working":
        # Right after the type: where the user's things stand (handoff_rules.STANDS).
        head["stands"] = ("<applied | partly | proposed: applied = what the user asked for is in place now; partly = "
                          "some of it is, and status.remaining says what is not; proposed = nothing of the user's "
                          "was changed, this is a plan or an answer>")
    # Then the request this summary answers, for the box that opens it
    # (handoff_rules.you_asked_format_problems); on every card, a working one too.
    head["you_asked"] = (f"<at most {rules.YOU_ASKED_MAX_CHARS} characters, aim for 70: what the user asked this turn, "
                         "cleaned up and shortened; drawn in a box above the summary; not counted>")
    card = {**head, **{k: v for k, v in card.items() if k != "type"}}
    if isinstance(open_choice, dict):
        card["_open_choice"] = ("The user has not answered this earlier choice; ask it again with its buttons or "
                                "carry it in back_to, then DELETE this key: "
                                + _short(" ".join(str(open_choice.get(k, "")) for k in ("title", "ask")), 14))
    if freeform and kind != "working":
        from engine import freeform_rules as ff
        card = ff.skeleton_with_freeform(card)
    return card


_PREAMBLE = """\
Fill every <placeholder> with real words and keep every key; delete nothing but "_open_choice".
Do NOT save it to a file: pipe it straight into the check, so there is nothing on disk another session can overwrite:
  {command} <<'CARD'
  {{ ...the card... }}
  CARD
Counted toward the {limit}: headline, context, answer, status, verified, links, validate, needs.
Not counted: explained, full_answer, asks, you_asked, zoom, what_was_done, checked, deliverable.
AIM BELOW THE LIMITS, you cannot count while you write: about {target} words in all, headline {target_headline}, answer {target_answer},
every other counted line under {target_line}; the limits ({limit} / {max_headline} / {max_answer} / {max_line}) are where it is sent back.
Write for the reviewer, in the user's words: no engine, hook, cache, module, config, regex, reload (except "reload the tab");
no option letters ("Header A") or column letters; no file paths in the text (files go in links).
{banned}"""

# A session meets the rejected words only by failing on them; naming them in
# the skeleton lets it avoid them before it writes.  Built from the rule
# groups themselves so the two never drift apart.
_BANNED_SAMPLES = (
    ("unfinished work (never on a done, explain or deliverable card)",
     "caveat, open item, leftover, deferred, parked, for later, follow-up, unverified, untested, "
     "not yet fixed, should work, known issue, out of scope"),
    ("not my fault", "unrelated, pre-existing, predates, flaky, not my change, another session's"),
    ("handing the job back", "want me to, should I, your call, say the word, do one of these, I'd ship"),
    ("sounds like AI", "quietly, genuinely, honest, honestly"),
    ("ritual apology", "my mistake, you're right, noted, understood, from now on I, that's on me"),
    ("waiting on the user in a none card", "once you confirm, when you say go, on your word, if you want it"),
)


def banned_text() -> str:
    from engine import handoff_rules as rules
    lines = ["Words the check rejects (say the thing another way):"]
    for name, sample in _BANNED_SAMPLES:
        lines.append(f"  {name}: {sample}")
    lines.append("  machinery words in the title, headline, zoom lines and ask: "
                 "cache, engine, module, hook, config, regex, schema, payload, endpoint, parser, handler, "
                 "backend, frontend, refactor, stale, async, null")
    lines.append("  a title is a name, not a sentence: no verb or question word first, "
                 f"at most {rules.MAX_TITLE_WORDS} words; a bare \"card\" or \"fix\" is not a name.")
    return "\n".join(lines) + "\n"


# A card is checked from what is piped in, never from a file: every session
# runs as the same user, so a draft file with one shared name can be
# overwritten by another session.  Piping leaves nothing to collide on and
# needs no session id.
FILE_REFUSED = ("Not checked: pipe the card into the check instead of passing a file. Every session shares "
                "the temp folder, so a draft file can be overwritten by another session between your write "
                "and this check. Run:\n  {command} <<'CARD'\n  {{ ...the card... }}\n  CARD")


def _command() -> str:
    try:
        from engine import smart_termination as st
        return st._CHECK_COMMAND
    except Exception:
        return "python src/engine/handoff_check.py"


def _split_hint(kind: str) -> str:
    """On a decision's blank: the split-view templates, so a session meets
    them at the moment it picks its card."""
    from engine import handoff_rules as rules
    if kind == "needs_you":
        return "".join(f"If {t['when']}, use --start {k} instead.\n" for k, t in rules.SPLIT_TEMPLATES.items())
    if kind in rules.SPLIT_TEMPLATES:
        t = rules.SPLIT_TEMPLATES[kind]
        return (f"needs.{kind}: {t['min']} to {t['max']} items; {t['rules']}. Add or remove items as needed; "
                f"the user's answer arrives as one message starting \"{t['prefix']}\".\n")
    return ""


def start_text(kind: str, facts=None, limit: int = 120, freeform: bool = False) -> str:
    from engine import handoff_rules as rules
    card = skeleton(kind, facts, freeform=freeform)
    pre = _PREAMBLE.format(limit=limit, command=_command(), banned=banned_text(),
                           target=int(limit * 0.8), target_headline=int(rules.MAX_HEADLINE_WORDS * 0.7),
                           target_answer=int(rules.MAX_ANSWER_WORDS * 0.75), target_line=int(rules.MAX_LINE_WORDS * 0.8),
                           max_headline=rules.MAX_HEADLINE_WORDS, max_answer=rules.MAX_ANSWER_WORDS,
                           max_line=rules.MAX_LINE_WORDS)
    if freeform and kind != "working":
        from engine import freeform_rules as ff
        pre += ff.PREAMBLE_LINE
    return pre + project_guides(getattr(facts, "cwd", "") if facts else "") \
        + gate_guides(getattr(facts, "cwd", "") if facts else "") + bar_text(facts) + _split_hint(kind) \
        + asked_text(facts) + own_misses_text(getattr(facts, "session_id", "") if facts else "") \
        + json.dumps(card, indent=1, ensure_ascii=False)


def project_guides(cwd: str) -> str:
    """This project's own stop checks, printed before the first draft so a
    session writes to them instead of discovering them by failing and then
    reading the add-on's code to reword around it."""
    try:
        from engine import stop_plugins as sp
        found = sp.guides(cwd)
    except Exception:
        return ""
    if not found:
        return ""
    parts = ["THIS PROJECT ALSO CHECKS THE CARD (follow these; never reword to slip past them):"]
    for name, text in found:
        parts.append(f"--- {name} ---\n{text}")
    return "\n".join(parts) + "\n"


def gate_guides(cwd: str) -> str:
    """What a turn that changes this repository's code must do before its card
    may say the work is finished (``turn_tests``, ``risk_review``), said before
    the first draft so no session learns it by being sent back.  Nothing for a
    session of another project, or while both are off."""
    try:
        from engine import risk_review, turn_tests
        root = os.path.realpath(turn_tests.ROOT)
        here = os.path.realpath(cwd) if cwd else ""
        if not here or (here != root and not here.startswith(root + os.sep)):
            return ""
        parts = []
        if turn_tests.mode() == "enforce":
            parts.append(
                "IF THIS TURN CHANGED CODE IN THIS REPOSITORY: before a card that says the work is finished, run\n"
                + turn_tests.command() + "\n"
                "It runs the tests that guard the files you changed, writes the API-docs entries new routes "
                "lack, and holds only the failures your files cause against you. A finished card without that "
                "run, or with an edit after it, is sent back.")
        if risk_review.mode() == "enforce":
            areas = ", ".join(what for what, _pattern in risk_review.PROTECTED)
            parts.append(
                f"A RISKY CHANGE (it touches {areas}; a hunk beside a PERF-CRITICAL marker; "
                f"{risk_review.MAX_FILES} or more code files) also needs ONE fresh reviewer after your edits, "
                "run in the foreground so its findings return this turn: an agent whose description starts "
                "\"Independent review\", given "
                "the files and what the change must do, not your conclusion. Then a \"verified\" line whose check "
                "starts \"Independent review:\".")
        return "\n".join(parts) + "\n" if parts else ""
    except Exception:   # noqa: BLE001 - guidance never fails a skeleton
        return ""


def _freeform_for_skeleton() -> bool:
    """On when this CLI's session captured Freeform and the emergency disable is off."""
    try:
        from shared import freeform as sw
        return sw.session_env_on() and not sw.emergency_disabled()
    except Exception:
        return False


def _safe_stdout() -> None:
    """Printing a problem that quotes the card must never fail on a lone surrogate:
    escape what the console cannot hold instead of raising."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(errors="backslashreplace")
            except Exception:
                pass


def main(argv=None) -> int:
    _safe_stdout()
    argv = list(sys.argv[1:] if argv is None else argv)
    sid = os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    if "--session" in argv:
        i = argv.index("--session")
        sid = argv[i + 1] if i + 1 < len(argv) else ""
        del argv[i:i + 2]
    if "--start" in argv:
        i = argv.index("--start")
        kind = argv[i + 1] if i + 1 < len(argv) and not argv[i + 1].startswith("-") else ""
        facts = facts_for(sid, os.getcwd())
        kind = kind or suggested_type(facts)
        try:
            print(start_text(kind, facts, freeform=_freeform_for_skeleton()))
        except ValueError as e:
            print(str(e))
            return 2
        if facts is None:
            print("\nNote: no transcript found, so nothing from this session's history is filled in.")
        return 0
    path = next((a for a in argv if not a.startswith("-")), None)
    if path:
        print(FILE_REFUSED.format(command=_command()))
        return 1
    patched = "--patch" in argv
    draft = sys.stdin.read()
    if not draft.strip():
        print("Nothing to check: pipe the card in. --start [type] prints a skeleton to fill in.")
        return 2
    if patched:
        draft, problem = patched_draft(draft, sid)
        if problem:
            print(problem)
            return 1
    facts = facts_for(sid, os.getcwd())
    res = check(draft, facts, session_id=sid)
    if res["words"] is not None:
        print(f"Words: {res['words']} of {res['limit']}")
    if facts is None:
        print("Note: no transcript found, so only the card's own rules ran "
              "(not the checks against what you did and what the user asked).")
    if res["ok"]:
        print(ok_text(res, patched))
        return 0
    print(res["reason"])
    if res["words"] is not None and res["words"] > res["limit"]:
        print()
        print(where_the_words_are(res["table"], res["limit"]))
    if res.get("card") is not None:
        print(retry_hint(sid))
    return 1


if __name__ == "__main__":
    sys.path.insert(0, str(_REPO / "src"))
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    # The piped card is UTF-8. On Windows stdin defaults to the console code page,
    # so a card with an ellipsis or a curly quote was read as other characters:
    # the check passed and stamped THAT card, and the stop, reading the real one,
    # found no stamp.
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    sys.exit(main())
