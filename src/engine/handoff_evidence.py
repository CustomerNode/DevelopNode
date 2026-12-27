"""Handoff evidence: the card's claims must match what the session did, and
the card must account for everything the user asked for in this task.

Third layer of Smart termination, after the card format and the banned
phrases (``src/engine/handoff_rules.py``).  Phrase lists lag behind: a session
kept from saying "caveat" says the same thing another way.  These two checks
look at behaviour instead, so they cannot be reworded around:

1. **Claims against actions.**  "Tests pass", "checked it in the real app"
   and "pushed" are checked against the session's own tool calls.  A claim
   with nothing behind it, or one the latest run contradicts (the last test
   run failed), sends the card back.
2. **The card against the requests.**  Every request the user made in this
   task must appear in the card's ``asks`` list with its state.  A request
   missing from the card sends it back, and a request the user has had to
   make more than once must be done, not parked.

Pure and backend-neutral.  ``facts_from_entries`` reads the session's log
entries (anything with ``kind``/``name``/``desc``/``text``/``is_error``);
``problems`` compares a parsed card with those facts.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable, Optional

# ── Facts ─────────────────────────────────────────────────────────────────


@dataclass
class Action:
    tool: str
    detail: str          # command line, file path or short description
    ok: bool             # the tool result came back and was not an error
    output: str = ""
    returned: bool = True   # False while the call has no result: it proves nothing


@dataclass
class TurnFacts:
    actions: list = field(default_factory=list)    # every tool call still in memory, oldest first
    requests: list = field(default_factory=list)   # the user's messages in this task, oldest first
    complete: bool = True   # False when older entries were trimmed: "no evidence" can't be concluded
    prev_big: str = ""      # the "Big picture" line of the session's last card that ended a turn
    prev_path: str = ""     # the first "path" step of that same card
    last_user: str = ""     # the user's latest message, whatever it is ("ok" included)
    history: list = field(default_factory=list)    # every request still in memory, oldest first
    # Other sessions in this project that are working right now, as the
    # Session Engine sees them at the stop (names or short ids).  None when
    # the caller cannot tell (the settings-file copy, an older engine).
    others_working: Optional[list] = None
    # Background work this session launched that has not reported back
    # (a background shell or agent, a scheduled wake-up).  None when it
    # cannot be told (history trimmed).
    background_live: Optional[bool] = None
    # The last Decide / Approve card that ended a turn and that none of his
    # later messages answered (open_choice()).  None when there is none.
    open_choice: Optional[dict] = None
    # The tool calls made since the user's latest message (this turn), for
    # the What was done / Checked lines.  None when it cannot be told.
    turn_actions: Optional[list] = None
    # The title and "This task" line of that last card that ended a turn.
    prev_title: str = ""
    prev_task: str = ""
    # Who woke this turn when it was not the user: no message of his since
    # the last card that ended a turn, only automated ones (a background
    # job's notice, a scheduled check-in, the watchdog).  '' otherwise.
    woken_by: str = ""
    # The first request of the session still in memory: the task he gave it.
    # Only set when nothing older was trimmed away.
    first_ask: str = ""
    # The folder the session runs in ('' when the caller cannot tell).  A
    # project's own stop checks apply only to sessions inside its folders
    # (src/engine/stop_plugins), so another project's session can never qualify.
    cwd: str = ""
    # The session's unique id, the key its folder and history were looked up
    # by.  The folder above is only ever the one recorded under this id.
    session_id: str = ""
    # The last card that ended a turn itself (prev_title / prev_task come
    # from it), for checks that compare this card with that one.
    prev_card: Optional[dict] = None


# A user message that carries no request of its own.
_ACK = re.compile(r"^\W*(?:yes|yeah|yep|yup|ok(?:ay)?|sure|go|go\s+ahead|do\s+it|continue|proceed|"
                  r"thanks?|thank\s+you|cool|great|perfect|nice|y|k|approved?|lgtm|ship\s+it)\W*$", re.I)
_MOBILE = re.compile(r"⟦VN-(?:MOBILE|NOTE)⟧.*?⟦/VN-(?:MOBILE|NOTE)⟧", re.S)
_SENT_FROM = re.compile(r"\n?\s*Sent from \S+(?: \S+){0,3} at [^\n]*$")


_NOT_ASKED = ("<", "⟦VN-EVENT", "[VibeNode", "[Image: original ", "[Image #", "[Request interrupted")

# The CLI's marker when the user cuts a turn short.  The message before it
# was withdrawn or about to be restated, so it and the message after it are
# read as ONE request: covered when an ask covers either.
_INTERRUPTED = re.compile(r"^\W*\[Request interrupted by user", re.I)


def clean_request(text: str) -> str:
    """The user's own words: no injected mobile preamble, no 'Sent from' line."""
    t = _MOBILE.sub("", text or "")
    t = _SENT_FROM.sub("", t)
    return t.strip()


def _is_request(text: str) -> bool:
    # "<…>" is CLI-injected; "⟦VN-EVENT …⟧" is an app event posted into the
    # session (a release went live, an approval was tapped); "[VibeNode …]"
    # is the watchdog's own nudge; "[Image: original WxH, displayed at …]" is
    # the CLI's note on a screenshot the session read.  None of them is the
    # user asking.
    if not text or text.startswith(_NOT_ASKED) or _ACK.match(text):
        return False
    return len(text.split()) >= 3


def _automated(e) -> bool:
    """A user entry the owner did not type: marked ``auto`` by the engine or
    a transcript reader, or recognisable by its text (a background job's
    notice, the watchdog, the automatic Continue, a scheduled check-in).
    Reading one as a request makes the summaries drift onto it."""
    if getattr(e, "auto", ""):
        return True
    text = getattr(e, "text", "") or ""
    try:
        from shared.transcripts import automated_source
    except ImportError:   # an engine still holding the older shared.transcripts
        t = text.lstrip()
        return t.startswith(("<task-notification>", "[VibeNode")) or \
            t.strip().lower().rstrip(". ") == "continue from where you left off"
    return bool(automated_source(text))


def _automated_label(e) -> str:
    if getattr(e, "auto", ""):
        return e.auto
    try:
        from shared.transcripts import automated_source
        return automated_source(getattr(e, "text", "") or "") or "an automated message"
    except ImportError:
        return "an automated message"


_BG_LAUNCHED = re.compile(r"running in (?:the )?background with ID|Async agent launched"
                          r"|Monitor started \(task", re.I)
# The id a launch reports: a background command's ID, an agent's agentId, a
# Monitor's task.  The CLI names the same id in the notices about that job.
_BG_ID = re.compile(r"background with ID:?\s*([\w-]+)|agentId:\s*([\w-]+)"
                    r"|Monitor started \(task\s+([\w-]+)", re.I)
_WAKE_TOOLS = ("ScheduleWakeup", "Monitor", "CronCreate")
_NOTICE_IDS = re.compile(r"<task-id>\s*([^<\s]+)\s*</task-id>")
_NOTICE_STATUS = re.compile(r"<status>\s*([\w-]+)\s*</status>")
# An agent that stopped with work of its own still running notifies again
# when that work ends: its "completed" notice is interim.
_INTERIM = re.compile(r"may resume on its own|result below may be interim", re.I)


def _notice_is_final(text: str) -> bool:
    """A task notice that says the job ENDED.  A Monitor posts one notice per
    event it sees (no status) while it keeps watching; only its closing
    notice, like every job's, carries a status."""
    if _NOTICE_STATUS.search(text):
        return not _INTERIM.search(text)
    return "<event>" not in text and "Monitor event" not in text


def _background_live(entries: list, last_human: int) -> bool:
    """Something this session launched is still out.

    Each background command, agent and Monitor is followed by the id its
    launch reported, and is over only when a final notice names that id
    (completed, failed, killed, stopped, a Monitor's expiry).  Progress
    notices (a Monitor's events) end nothing, and a new message from the user
    ends nothing either: a job launched before it is still running.  A launch
    with no readable id is matched against final notices with no known id,
    by count.  A wake-up with no id (ScheduleWakeup, CronCreate, a Monitor
    whose start names no task) counts from the user's latest message, once
    it came back without an error."""
    out = set()          # ids launched and not yet ended
    anonymous = 0        # launches with no readable id, not yet matched to a notice
    wakes = set()        # id-less wake-up calls since his latest message, by call id
    wake_live = False
    for i, e in enumerate(entries):
        kind = getattr(e, "kind", "")
        text = getattr(e, "text", "") or ""
        if kind == "tool_result":
            head = text[:600]
            m = _BG_ID.search(head) if _BG_LAUNCHED.search(head) else None
            if m and not getattr(e, "is_error", False):
                out.add(next(g for g in m.groups() if g))
            elif getattr(e, "tool_use_id", "") in wakes:
                # A wake-up counts only once it came back without an error:
                # a failed or unanswered one would keep a false Working card.
                if not getattr(e, "is_error", False):
                    wake_live = True
            elif _BG_LAUNCHED.search(head) and not getattr(e, "is_error", False):
                anonymous += 1
        elif kind == "user" and text.lstrip().startswith("<task-notification>"):
            if not _notice_is_final(text):
                continue
            ids = [t for t in _NOTICE_IDS.findall(text) if not t.startswith("__")]
            known = [t for t in ids if t in out]
            for t in known:
                out.discard(t)
            if not known and anonymous:
                anonymous -= 1
        elif kind == "tool_use" and i > last_human and (getattr(e, "name", "") or "") in _WAKE_TOOLS:
            if getattr(e, "id", ""):
                wakes.add(e.id)
    return bool(out) or anonymous > 0 or wake_live


def ended_waiting_on_background(entries) -> bool:
    """The session's history ENDS with it waiting on background work it
    launched: nothing was said to it and it did nothing after that.

    Read when the computer went down under an idle session
    (``SessionRegistry.recover_sessions``).  The shutdown killed that work,
    so it can never report back and the session would wait for ever.  All
    three must hold:

    * The last thing in the history is the session's own message.  A later
      message started a turn of its own, and a history that ends inside a
      turn (a tool call, a result) was cut off or stopped by the user, which
      is never this case.
    * That message says it is waiting on its own work: a "working" card, or,
      from a session that writes no cards, wording that names background
      work (``silent_wait.says_waiting_on_background``).  Work left running
      under any other ending (a server started for the user, say) is not
      something the session was waiting on.
    * Something it launched had not reported back (``_background_live``).
    """
    entries = list(entries or ())
    last = -1
    for i in range(len(entries) - 1, -1, -1):
        if getattr(entries[i], "kind", "") not in ("system", "stream"):
            last = i
            break
    if last < 0 or getattr(entries[last], "kind", "") != "asst":
        return False
    text = getattr(entries[last], "text", "") or ""
    if "```handoff" in text:
        from engine import handoff_rules  # local: handoff_rules imports this module
        card, _, err = handoff_rules.extract(text)
        if err or not isinstance(card, dict) or card.get("type") != "working":
            return False
    else:
        from engine import silent_wait
        if not silent_wait.says_waiting_on_background(text):
            return False
    human = [i for i, e in enumerate(entries)
             if getattr(e, "kind", "") == "user" and not _automated(e)
             and _is_request(clean_request(getattr(e, "text", "")))]
    return _background_live(entries, human[-1] if human else -1)


def working_problems(card: dict, facts: TurnFacts) -> list:
    """A "working" card says background work is running; the session's own
    calls must show some."""
    if card.get("type") != "working" or facts.background_live is not False:
        return []
    return ["This is a \"working\" card, but nothing this session launched is still running: no "
            "background command, agent, Monitor or scheduled wake-up is out. If your work runs where "
            "this session cannot see it (a job started some other way), put a Monitor on it; "
            "otherwise finish the work now, or use the card type that says where it really stands."]


def _closes_task(text: str) -> bool:
    """An assistant message whose handoff card closed a task."""
    if "```" not in (text or ""):
        return False
    from engine import handoff_rules  # local: handoff_rules imports this module
    card, _, err = handoff_rules.extract(text)
    return not err and isinstance(card, dict) and card.get("type") in ("done", "deliverable", "explain")


def _joined_requests(entries: list, human: list) -> list:
    """The user's requests, with one the user interrupted joined to the one
    that followed it.

    "make a Rev3 with the tabs in illogical order" / [Request interrupted by
    user] / "make a Rev3 with the tabs in a logical order ..." is one request,
    restated; demanding both verbatim sends a card back for an ask the user
    withdrew.  An interrupted message with nothing after it stays as it is.
    """
    out, pending = [], ""
    for n, i in enumerate(human):
        text = clean_request(entries[i].text)
        if pending:
            text, pending = (pending + " " + text).strip(), ""
        nxt = human[n + 1] if n + 1 < len(human) else len(entries)
        cut = any(getattr(e, "kind", "") == "user" and _INTERRUPTED.match(getattr(e, "text", "") or "")
                  for e in entries[i + 1:nxt])
        if cut and n + 1 < len(human):
            pending = text
            continue
        out.append(text)
    return out


def facts_from_entries(entries: Iterable, *, trimmed: bool = False, max_requests: int = 12) -> TurnFacts:
    """Facts for the stop that is happening now.

    Requests are the user's messages since the last card that closed a task
    (done, deliverable or explain) BEFORE the user's latest message, so a
    task the user keeps adding to keeps all of its asks.
    """
    entries = list(entries or ())
    facts = TurnFacts(complete=not trimmed)
    pending = {}
    called_at = []   # (entry index, Action) for each tool call, for turn_actions
    for idx, e in enumerate(entries):
        kind = getattr(e, "kind", "")
        if kind == "tool_use":
            # Not a success until its result comes back: a call cut off or
            # still hanging must not prove tests, a push or a check.
            a = Action(tool=getattr(e, "name", "") or "", detail=getattr(e, "desc", "") or "",
                       ok=False, returned=False)
            facts.actions.append(a)
            called_at.append((idx, a))
            if getattr(e, "id", ""):
                pending[e.id] = a
        elif kind == "tool_result":
            a = pending.pop(getattr(e, "tool_use_id", ""), None)
            if a is None:   # a result with no call in memory still counts as output
                a = Action(tool="", detail="", ok=True)
                facts.actions.append(a)
            a.returned = True
            a.ok = not bool(getattr(e, "is_error", False))
            a.output = getattr(e, "text", "") or ""

    human = [i for i, e in enumerate(entries)
             if getattr(e, "kind", "") == "user" and not _automated(e)
             and _is_request(clean_request(getattr(e, "text", "")))]
    if not trimmed:
        facts.background_live = _background_live(entries, human[-1] if human else -1)
    if human:
        facts.turn_actions = [a for i, a in called_at if i > human[-1]]
    if human:
        last_human = human[-1]
        start = -1
        for i in range(last_human - 1, -1, -1):
            e = entries[i]
            if getattr(e, "kind", "") == "asst" and _closes_task(getattr(e, "text", "")):
                start = i
                break
        facts.requests = _joined_requests(entries, [i for i in human if i > start])[-max_requests:]
    for e in reversed(entries):
        t = clean_request(getattr(e, "text", "")) if getattr(e, "kind", "") == "user" and not _automated(e) else ""
        if t and not t.startswith(_NOT_ASKED + ("Stop hook feedback",)):
            facts.last_user = t
            break
    facts.prev_big, facts.prev_path = _prev_big(entries, with_path=True)
    facts.history = [clean_request(entries[i].text) for i in human][-60:]
    prev, prev_i = _prev_card(entries)
    if prev:
        facts.prev_card = prev
        z = prev.get("zoom") if isinstance(prev.get("zoom"), dict) else {}
        facts.prev_title = prev.get("title") if isinstance(prev.get("title"), str) else ""
        facts.prev_task = z.get("task") if isinstance(z.get("task"), str) else ""
        later = [e for e in entries[prev_i + 1:] if getattr(e, "kind", "") == "user"
                 and not (getattr(e, "text", "") or "").lstrip().startswith("Stop hook feedback")]
        if later and not any(i > prev_i for i in human) and all(_automated(e) for e in later):
            facts.woken_by = _automated_label(later[-1])
    if human and not trimmed:
        facts.first_ask = clean_request(entries[human[0]].text)
    facts.open_choice = open_choice(entries)
    return facts


# ── An unanswered choice stays open ───────────────────────────────────────
#
# A question back or another request is not a pick, so a Decide / Approve
# choice stays open until the user sends one of its replies, hands the pick
# over, or drops it.  Until then every card must carry it.

_PICK_LEAD = re.compile(r"^(?:(?:go with|pick|choose|i pick|i choose|let'?s do|let'?s go with)\s+)?(?:option\s+)?")
_PICK_TAIL = re.compile(r"[.!,]?(?:\s+(?:please|thanks))?[.!]?$")
# A choice's key inside a sentence, right after a go word and followed by
# the end or a joining word ("do f and update X" picks F).
# "lets do a quick fix" is not a pick: "a" runs on into more words.
_KEY_IN_SENTENCE = re.compile(
    # The key may also open the message ("a but change the hover", "b, and …").
    r"(?:^|\b(?:do|go with|with|pick|choose|use|take|build|ship|prefer|want|like|love|option|variant)\s+)"
    # like / love name a pick too ("i like d, but …").
    # what may follow the key ("do option b however instead of…")
    r"([a-z0-9])(?=\s*(?:$|[.!,;:]|\s(?:and|but|then|please|thanks|is|looks|it|for|now|"
    r"however|though|except|with|instead|only|so|minus|plus)\b))")
_DONE_SAID = re.compile(r"^(?:done|did it|i did it|i'?ve done it|logged in|i logged in|finished)\b")
# He lets the choice go, or hands it to the session.
_RELEASES = re.compile(
    r"\b(?:forget|never\s*mind|nevermind|drop|skip|scrap|ditch|cancel)\s+(?:about\s+)?(?:it|that|this|(?:the|that|this)\s+(?:[\w-]+\s+){0,3}(?:choice|decision|pick|options?|question))\b"
    r"|^\W*(?:never\s*mind|nevermind|forget\s+it|skip\s+it|drop\s+it)\b"
    r"|\b(?:you|u)\s+(?:pick|choose|decide)\b|\byour\s+(?:call|choice|pick)\b|\bwhatever\s+you\s+(?:think|prefer|recommend)\b"
    r"|\b(?:go|do)\s+(?:with\s+)?(?:what|whichever)\s+you\s+(?:think|prefer|recommend)"
    r"|\b(?:either|any|both)\s+(?:one\s+)?(?:is|are)\s+fine\b|\bgo\s+with\s+(?:your|the)\s+recommend"
    # a flat rejection closes the choice too ("i said i didn't want that", "get the left waiting out")
    r"|\b(?:did|do)\s*(?:n'?t|not)\s*(?:(?:even|really|necessarily|actually|f\w*ing)\s*)*want\s+(?:it|that|this|these|those|any|to\s+\w+)\b"
    # "not the one i liked": the user wants what was shown before, not these choices
    r"|\bno[t]?\s+the\s+one\s+i\s+(?:f\w*ing\s+)?(?:liked|wanted|picked|chose)\b"
    r"|\bleft\s+waiting\b"
    # told the work itself is the wrong thing ("you are building the wrong thing", "go back to what i asked")
    r"|\b(?:doing|building|making|working\s+on)\s+the\s+wrong\s+(?:\w+\s+){0,2}(?:thing|stuff|work|sh[i]t|crap)\b"
    r"|\bget\s+back\s+to\s+what\s+i\s+(?:actually\s+|really\s+)?(?:said|asked|meant)\b"
    # taken off the work, or told to drop its reminder ("you're fired", "don't touch it",
    # "drop the back to it")
    r"|\b(?:you'?re|you\s+are)\s+fired\b|\b(?:do\s+not|don'?t)\s+(?:\w+\s+){0,2}touch\s+(?:it|this|that)\b"
    r"|\bdrop\s+the\s+(?:\w+\s+){0,3}back\s+to\b"
    # a refusal to be asked at all ("no more telling me what to do")
    r"|\bno\s+more\s+(?:\w+\s+){0,2}telling\s+me\s+what\s+to\s+do\b"
    # his own answer instead of a button ("we could try X", "how about X", "let's go with X")
    r"|^\W*(?:we\s+could\s+(?:try|do|use)|let'?s\s+(?:try|go\s+with|use|do)|how\s+about|what\s+about)\b"
    # ... or opening a later sentence, when it is not a question ("not that. what about X")
    r"|[.!]\s*(?:how|what)\s+about\b(?![^?]*\?)", re.I)


_LOOKS_FIRST = re.compile(r"\?|\b(?:mock|mockup|demo|show|explain|compare|differen|preview|example|what|how|why|which|"
                          r"look\s+like|see|not\s+sure|unsure)", re.I)


# A go-ahead on what is in front of the user ("ok build it" after a demo of
# one choice) settles the choice: that one was taken.  The card's own "Yes, do that: …" offer button is a different yes and does
# not count.
_GO_AHEAD = re.compile(
    r"^\W*(?:(?:ok(?:ay)?|yes|yeah|yep|sure|great|cool|perfect|good|nice|love\s+it|looks\s+good)\W*)*"
    r"(?:(?:then\s+|now\s+|please\s+)?(?:build|ship|do|make|implement|use|keep|apply|go\s+with|go\s+ahead\s+(?:with|and)?|"
    r"roll\s+out|put\s+in|add)\s*(?:it|that|this|them|that\s+one|this\s+one)?\b.*)?$", re.I)


# A plain approval of what is on screen ("looks good" after the session built
# the user's own version) also settles the choice; otherwise every later
# summary would carry a Left waiting strip already answered.
_APPROVES = re.compile(
    r"^\W*(?:(?:ok(?:ay)?|yes|yeah|yep|that|this|it|that'?s|this\s+is|it'?s|now\s+it|all|so|very|really)\W*)*"
    r"(?:looks?\s+(?:good|great|right|fine|perfect|better)|lgtm|love\s+(?:it|that|this)|good|great|perfect|"
    r"nice(?:\s+work)?|works?|works\s+(?:now|great)|much\s+better|better|that'?s\s+it|good\s+to\s+go)\W*$", re.I)


def _go_ahead(said: str) -> bool:
    s = (said or "").strip()
    if not s or s.lower().startswith("yes, do that:") or "?" in s or len(s.split()) > 8:
        return False
    if _APPROVES.match(s):
        return True
    return bool(_GO_AHEAD.match(s)) and bool(_ACK.match(s) or re.search(
        r"\b(?:build|ship|do|make|implement|use|keep|apply|go\s+with|go\s+ahead|roll\s+out|put\s+in|add)\b", s, re.I))


# The user's own version instead of any of the choices ("i was imagining
# X instead"): a direction, not a question, that
# puts something else in their place.  The choice is replaced, not unmade.
_OWN_WAY = re.compile(
    r"\bi\s+(?:was|am|'?m)\s+(?:imagining|picturing|envisioning|thinking\s+(?:of|more|about|something))\b"
    r"|\bi\s+(?:had|have)\s+(?:in\s+mind|pictured|imagined)\b|\bi'?d\s+(?:rather|prefer)\b"
    r"|\bnone\s+of\s+(?:these|those|them|the)\b|\bneither\s+(?:one|of)\b", re.I)


def _own_way(said: str) -> bool:
    s = (said or "").strip()
    return bool(s) and not s.rstrip().endswith("?") and bool(_OWN_WAY.search(s))


def _norm_said(text: str) -> str:
    return " ".join((text or "").lower().split())


# The Decide popup's first tab, "Now", keeps things as they are.  Its button
# is a choice the popup itself offers, so its words answer a decision like
# any reply's, although no reply on the card holds them (twin: _NOW_REPLY in
# src/web/static/js/last-card.js).
NOW_LABEL = "Keep it as it is"
NOW_REPLY = "Keep it as it is: no change"


def answers_choice(card: dict, text: str) -> bool:
    """Does the user's message answer this Decide / Approve card?  The same test
    the card itself uses to mark a choice answered (``_answers`` in
    src/web/static/js/last-card.js): a reply's own words anywhere, its label or key
    as the whole message, the popup's own "keep it as it is" for a decision,
    "done" for an action."""
    needs = card.get("needs") if isinstance(card.get("needs"), dict) else {}
    said = _norm_said(text)
    if not said:
        return False
    # A split-view template (a form, pairs) is answered by the one message
    # its popup sends.
    from engine.handoff_rules import SPLIT_TEMPLATES   # local: handoff_rules imports this module
    if any(needs.get(k) and text.lstrip().startswith(t["prefix"]) for k, t in SPLIT_TEMPLATES.items()):
        return True
    rs = [r for r in (needs.get("replies") or []) if isinstance(r, dict)]
    for r in rs:
        v = _norm_said(r.get("reply") if isinstance(r.get("reply"), str) else "")
        if len(v) >= 3 and v[:40] in said:
            return True
    pick = _PICK_TAIL.sub("", _PICK_LEAD.sub("", said)).strip()
    if needs.get("kind") == "decision" and (_norm_said(NOW_REPLY) in said or pick == _norm_said(NOW_LABEL)):
        return True
    for r in rs:
        v = _norm_said(r.get("label") if isinstance(r.get("label"), str) else "").rstrip(".!")
        if len(v) >= 3 and pick == v:
            return True
    keys = [str(r.get("key") or chr(65 + i)).lower() for i, r in enumerate(rs)]
    if re.fullmatch(r"[a-z0-9]", pick) and pick in keys:
        return True
    # A pick is judged by its own clause: "i like c, did we lose the highlight?"
    # picks c even though the message ends on a question; "do you like c?"
    # does not.
    named_keys = set()
    for m in _KEY_IN_SENTENCE.finditer(said):
        if m.group(1) in keys:
            stop = re.search(r"[,.;!?]", said[m.end():])
            if not (stop.group(0) == "?" if stop else said.rstrip().endswith("?")):
                named_keys.add(m.group(1))
    if len(named_keys) == 1:
        return True
    # A direction in his own words that names exactly one choice ("…cancel
    # hide" for "Hide it until reload").  Not a question, and not a request
    # to see or compare them first.
    if not _LOOKS_FIRST.search(said):
        mine = _stem(_words(said))
        own = [_stem(_words(r.get("label") if isinstance(r.get("label"), str) else "")) for r in rs]
        named = [i for i, w in enumerate(own) if (w - set().union(*(own[:i] + own[i + 1:]))) & mine]
        if len(named) == 1:
            return True
    return needs.get("kind") == "action" and bool(_DONE_SAID.match(said)) and not said.rstrip().endswith("?")


def _his(e) -> str:
    """The user's own words in a user entry, or '' for anything the app or the CLI posted."""
    if getattr(e, "kind", "") != "user" or _automated(e):
        return ""
    t = clean_request(getattr(e, "text", ""))
    if not t or t.startswith(_NOT_ASKED + ("Stop hook feedback", "<task-notification>")):
        return ""
    return t


def open_choice(entries: list) -> Optional[dict]:
    """The last Decide / Approve card with buttons that ended a turn, when
    none of the user's messages since answered it, handed the pick over, or let it
    go.  A card sent back (Stop hook feedback follows) and the card being
    checked now (nothing follows) do not count."""
    from engine import handoff_rules  # local: handoff_rules imports this module
    entries = list(entries or ())
    last = None
    for i, e in enumerate(entries):
        if getattr(e, "kind", "") != "asst" or "```handoff" not in (getattr(e, "text", "") or ""):
            continue
        nxt = next((x for x in entries[i + 1:] if getattr(x, "kind", "") == "user"), None)
        if nxt is None or (getattr(nxt, "text", "") or "").lstrip().startswith("Stop hook feedback"):
            continue
        card, _, err = handoff_rules.extract(e.text)
        if err or not isinstance(card, dict):
            continue
        needs = card.get("needs") if isinstance(card.get("needs"), dict) else {}
        if needs.get("kind") in ("decision", "approve") and \
                (any(isinstance(r, dict) for r in needs.get("replies") or []) or handoff_rules.split_items(needs)):
            last = (i, card)
        elif needs.get("kind") in ("decision", "approve", "action"):
            last = None   # a newer question replaced it
    if last is None:
        return None
    i, card = last
    for e in entries[i + 1:]:
        said = _his(e)
        if not said:
            continue
        if said.startswith("Wrong kind of card:") or answers_choice(card, said) or _RELEASES.search(said) \
                or _go_ahead(said) or _own_way(said):
            return None
    if _built_and_moved_on(card, entries[i + 1:]):
        return None
    return card


# The user can pick in words that name no choice ("use the same left panel as
# the questions" for "Split view list").  The work shows the pick was made: the
# user gave a direction, the session then finished a build on the choice's own
# topic (a Done card sharing at least two words with the choice), and the
# user's next message moved on without objecting.
_OBJECTS = re.compile(
    r"^\W*(?:no|nope|nah)\b|\b(?:wrong|not\s+what|that'?s\s+not|isn'?t\s+what|didn'?t\s+(?:ask|want|mean)|"
    r"i\s+said|undo|revert|roll\s+(?:it\s+)?back|redo|go\s+back|instead|other\s+one|different\s+one)\b", re.I)


def _built_and_moved_on(card: dict, later: list) -> bool:
    from engine import handoff_rules   # local: handoff_rules imports this module
    topic = _stem(_words(_choice_words(card)))
    directed = built = False
    for e in later:
        said = _his(e)
        if said:
            if built:
                return not _OBJECTS.search(said) and not said.startswith("Wrong kind of card:")
            directed = not said.rstrip().endswith("?") and not _LOOKS_FIRST.search(said)
            continue
        if not directed or getattr(e, "kind", "") != "asst" or "```handoff" not in (getattr(e, "text", "") or ""):
            continue
        done, _, err = handoff_rules.extract(e.text)
        if err or not isinstance(done, dict) or done.get("type") != "done":
            continue
        said_there = " ".join(x for x in (done.get("title"), done.get("headline"), done.get("what_was_done"))
                              if isinstance(x, str))
        if len(topic & _stem(_words(said_there))) >= 2:
            built = True
    return False


def _choice_words(card: dict) -> str:
    needs = card.get("needs") if isinstance(card.get("needs"), dict) else {}
    bits = [card.get("title"), needs.get("ask")]
    for r in needs.get("replies") or []:
        if isinstance(r, dict):
            bits += [r.get("label"), r.get("reply")]
    from engine import handoff_rules   # local: handoff_rules imports this module
    field = handoff_rules.split_field(needs)
    for x in handoff_rules.split_items(needs, field):
        bits.append(x.get(handoff_rules.SPLIT_TEMPLATES[field]["title"]))
    return " ".join(b for b in bits if isinstance(b, str))


def _page_key(url) -> str:
    """A page address without its #section or ?query, '' for a picture or nothing."""
    if not isinstance(url, str) or not url.strip():
        return ""
    u = url.strip().split("#", 1)[0].split("?", 1)[0]
    if re.search(r"\.(?:png|jpe?g|gif|webp|svg)$", u, re.I):
        return ""
    return u if re.search(r"\.html?$", u, re.I) else ""


def _pages_of_choice(card: dict) -> set:
    needs = card.get("needs") if isinstance(card.get("needs"), dict) else {}
    urls = [l.get("url") for l in needs.get("look") or [] if isinstance(l, dict)]
    for r in needs.get("replies") or []:
        if isinstance(r, dict):
            urls += [s.get("url") for s in r.get("screens") or [] if isinstance(s, dict)]
    return {k for k in map(_page_key, urls) if k}


def _pages_of_card(card: dict) -> set:
    urls = [l.get("url") for l in card.get("links") or [] if isinstance(l, dict)]
    v = card.get("validate")
    if isinstance(v, dict):
        urls.append(v.get("url"))
    return {k for k in map(_page_key, urls) if k}


def open_choice_problems(card: dict, facts: TurnFacts) -> list:
    """A choice the user has not made yet is carried on every card until the user makes
    it: asked again with its buttons, or held in "back_to"."""
    old = getattr(facts, "open_choice", None)
    if not isinstance(old, dict) or not isinstance(card, dict):
        return []
    if facts.last_user and (answers_choice(old, facts.last_user) or _RELEASES.search(facts.last_user)
                           or _go_ahead(facts.last_user) or _own_way(facts.last_user)):
        return []
    needs = card.get("needs") if isinstance(card.get("needs"), dict) else {}
    old_words = _stem(_words(_choice_words(old)))
    from engine import handoff_rules   # local: handoff_rules imports this module
    field = handoff_rules.split_field(needs)
    if needs.get("kind") == "decision" and field and handoff_rules.split_field(old.get("needs")) == field:
        if len(old_words & _stem(_words(_choice_words(card)))) >= 2:
            return []
    if needs.get("kind") in ("decision", "approve") and needs.get("replies"):
        old_r = {_norm_said(r.get(k)) for r in (old.get("needs") or {}).get("replies") or [] if isinstance(r, dict)
                 for k in ("label", "reply") if isinstance(r.get(k), str) and r.get(k).strip()}
        new_r = {_norm_said(r.get(k)) for r in needs.get("replies") or [] if isinstance(r, dict)
                 for k in ("label", "reply") if isinstance(r.get(k), str) and r.get(k).strip()}
        if old_r & new_r or len(old_words & _stem(_words(_choice_words(card)))) >= 2:
            return []
    on = (old.get("needs") or {})
    what = _short(on.get("ask") if isinstance(on.get("ask"), str) else (old.get("title") or ""), 110)
    labels = [r.get("label") for r in on.get("replies") or [] if isinstance(r, dict) and isinstance(r.get("label"), str)]
    # "back_to" is for a card about SOMETHING ELSE.  A card whose own work is
    # the thing the choice is about (it shows the same page) has not moved on:
    # it refined what waits on the pick, so the pick is its next step, not a
    # quiet strip under a Done that reads as finished.
    shared = _pages_of_choice(old) & _pages_of_card(card)
    if shared:
        return [f"This card's work is the very thing an earlier, still unanswered choice is about (\"{what}\": "
                f"{', '.join(labels[:4])}; both show {sorted(shared)[0]}). Refining it does not finish it, so do "
                "not end on a Done with that choice in \"back_to\": it reads as finished while nothing the user is "
                "waiting for has happened. End on that choice again: type \"needs_you\", needs.kind \"decision\" "
                "with the same replies (refreshed to the current version), and say what changed this turn in "
                "\"answer\" and \"what_was_done\"."]
    bt = card.get("back_to")
    if isinstance(bt, dict) and isinstance(bt.get("label"), str) and bt["label"].strip():
        said = " ".join(bt.get(k) for k in ("label", "status", "reply") if isinstance(bt.get(k), str))
        if old_words & _stem(_words(said)):
            return []
    return [f"An earlier card asked the user to choose (\"{what}\": {', '.join(labels[:4])}), and the user has not "
            "picked yet: the user's messages since were questions or other requests, not one of its replies. Do not "
            "drop the choice. Either end on that choice again (needs.kind \"decision\" with the same replies, "
            "your answer to the user's message in \"answer\"), or keep this card's type and add \"back_to\": "
            "{\"label\": \"<the choice, in a few words>\", \"status\": \"waiting on your pick\", \"reply\": "
            "\"Show me the choices again\"}. The choice closes when the user sends one of its replies, hands you the "
            "pick, or says to drop it."]


def _prev_card(entries: list):
    """(card, index) of the last card that ended a turn (the same rule as
    ``_prev_big``), or (None, -1)."""
    from engine import handoff_rules  # local: handoff_rules imports this module
    found, at = None, -1
    for i, e in enumerate(entries):
        if getattr(e, "kind", "") != "asst" or "```handoff" not in (getattr(e, "text", "") or ""):
            continue
        nxt = next((x for x in entries[i + 1:] if getattr(x, "kind", "") not in ("asst", "tool_use", "tool_result", "system", "stream")), None)
        if nxt is None or getattr(nxt, "kind", "") != "user" or \
                (getattr(nxt, "text", "") or "").lstrip().startswith("Stop hook feedback"):
            continue
        card, _, err = handoff_rules.extract(e.text)
        if not err and isinstance(card, dict):
            found, at = card, i
    return found, at


def _prev_big(entries: list, with_path: bool = False):
    """The big-picture line of the last card that ended a turn.

    A card counts once the user's next message follows it; a card that was
    sent back (a ``sent_back`` entry follows) and the card being checked now
    (nothing follows yet) do not."""
    from engine import handoff_rules  # local: handoff_rules imports this module
    found = ""
    path0 = ""
    for i, e in enumerate(entries):
        if getattr(e, "kind", "") != "asst" or "```handoff" not in (getattr(e, "text", "") or ""):
            continue
        nxt = next((x for x in entries[i + 1:] if getattr(x, "kind", "") not in ("asst", "tool_use", "tool_result", "system", "stream")), None)
        if nxt is None or getattr(nxt, "kind", "") != "user" or \
                (getattr(nxt, "text", "") or "").lstrip().startswith("Stop hook feedback"):
            continue
        card, _, err = handoff_rules.extract(e.text)
        z = card.get("zoom") if not err and isinstance(card, dict) else None
        if isinstance(z, dict) and isinstance(z.get("big"), str) and z["big"].strip():
            found = z["big"].strip()
        p = card.get("path") if not err and isinstance(card, dict) else None
        if isinstance(p, list) and p and isinstance(p[0], str) and p[0].strip():
            path0 = p[0].strip()
    return (found, path0) if with_path else found


# ── 1. Claims against actions ─────────────────────────────────────────────

_TEST_CMD = re.compile(
    r"\b(?:pytest|py\.test|unittest|vitest|jest|mocha|tox|nox|rspec|phpunit)\b"
    r"|\bnpm\s+(?:run\s+)?test\b|\bnpx\s+(?:playwright\s+test|vitest|jest)\b|\bplaywright\s+test\b"
    r"|\bgo\s+test\b|\bcargo\s+test\b|\bmake\s+(?:test|check)\b|\bnode\s+\S*tests?/\S+"
    # A test script being RUN (not read: "cat tests/foo.py" is not a run).
    r"|(?:^|[;&|]\s*|\b(?:bash|sh|python3?|node|uv\s+run)\s+)\.?/?\S*test\S*\.(?:sh|py|js|mjs)\b", re.I)
# A test runner's summary, wherever it shows up (a backgrounded run's output
# is read later through another tool).  Runner-shaped only, so a file that
# merely says "1 failed" is not a run: pytest's "=== 3 failed, 409 passed ==="
# or "... in 1.2s", jest/vitest's "Tests: ...", TAP's "# pass N", mocha's
# "N passing", and key-value runners ("passed=12108 failed=0",
# "passed 13733 failed 0").
_SUMMARY = re.compile(
    r"^=+\s[^\n]*\b\d+\s+(?:passed|failed)\b[^\n]*=+\s*$"
    r"|\b\d+\s+(?:passed|failed)\b[^\n]*\bin\s+\d+(?:\.\d+)?s\b"
    r"|^\s*Tests?:?\s+\d+\s+(?:passed|failed)\b"
    r"|^#\s*(?:pass|fail)\s+\d+|\b\d+\s+(?:passing|failing)\b"
    r"|\bpassed\s*[=:\s]\s*\d+[^\n]{0,40}\bfailed\s*[=:\s]\s*\d+", re.I | re.M)
_SOURCE_FILE = re.compile(r"\.(?:md|py|pyi|tsx?|jsx?|mjs|ya?ml|toml|cfg|ini|html|css|rs|go|java|rb)\b", re.I)
# A tool call that never ran: refused by the user or the permission layer.
_NOT_RUN = re.compile(r"doesn'?t want to proceed|tool use was rejected|permission request failed"
                      r"|permission stream closed|user denied", re.I)
# A claim about a red-first proof: the latest run may well be the deliberate red one.
_RED_GREEN = re.compile(r"\bred\b[^.;\n]{0,40}\bgreen\b|\bseen\s+red\b|\bproven\s+red\b|\b(?:goes|went|turns?|turned)\s+red\b"
                        r"|\bfail(?:s|ed)?\s+(?:on|against|with)\s+(?:the\s+)?(?:old|\S*\d)\S*[^.;\n]{0,40}\bpass", re.I)
_FAIL_KV = re.compile(r"\b(?:failed|failures|failing)\s*[=:]\s*(\d+)|\bfailed\s+(\d+)\b", re.I)
_FAIL_N = re.compile(r"\b([1-9]\d*)\s+(?:failed|failing|errors?)\b|^#\s*fail\s+([1-9]\d*)|^(FAILED)\b"
                     r"|\bTests?:\s+([1-9]\d*)\s+failed", re.I | re.M)
_BACKGROUND = re.compile(r"running in (?:the )?background|background (?:task|job|shell)|with ID:", re.I)

_BROWSER_TOOL = re.compile(r"browser|playwright|chrom|puppeteer|selenium|screenshot|preview", re.I)
_BROWSER_CMD = re.compile(r"playwright|chromium|chrome|puppeteer|selenium|screenshot|/api/preview", re.I)
_IMAGE = re.compile(r"\.(?:png|jpe?g|webp|gif)\b", re.I)
# Asking a browser its version, finding it, or installing it looks at nothing.
_BROWSER_NOT_A_CHECK = re.compile(
    r"--version\b|^\s*(?:which|where|command\s+-v|type)\s|\bpip3?\s+(?:show|install|list|download)\b"
    r"|\bplaywright\s+install\b|\bnpm\s+(?:i|install|ls|list)\b", re.I)

# "git push", "git -C <dir> push", or a push's own output wherever it shows
# up (a release script pushes for the session).
_PUSH_CMD = re.compile(r"\bgit\b[^;&|\n]{0,200}?\spush\b|\bgh\s+pr\s+merge\b|\bgit\b[^;&|\n]{0,200}?\smerge\b", re.I)
_COMMIT_CMD = re.compile(r"\bgit\b[^;&|\n]{0,200}?\scommit\b", re.I)
_PUSH_OUT = re.compile(r"\b[0-9a-f]{7,}\.\.\.?[0-9a-f]{7,}\s+\S+\s+->\s+\S+|\[new branch\]\s+\S+\s+->\s+\S+")

#: Tools that hand work to another agent.  Their report is the only trace of
#: what that agent did, so it counts as evidence for push and app claims.
DELEGATION_TOOLS = ("Agent", "Task")


def _failed(output: str) -> Optional[str]:
    """The failure count line in a runner's output, or None when it passed.
    A "failed=0" / "failed 0" key-value summary wins over the "N failed" form,
    because "passed 13733 failed 0" also reads as "13733 failed".

    Only the runner's LAST summary line decides: a log can say anything above
    it ("connection to localhost:55432 failed" above "5 passed in 8.35s")."""
    lines = [output[output.rfind("\n", 0, m.start()) + 1:(output.find("\n", m.end()) + 1 or len(output) + 1) - 1]
             for m in _SUMMARY.finditer(output)]
    if not lines:
        return None
    last = lines[-1]
    # TAP prints "# pass N" and "# fail N" on separate lines: read both.
    if re.match(r"\s*#\s*(?:pass|fail)\b", last):
        last = "\n".join(l for l in lines if re.match(r"\s*#\s*(?:pass|fail)\b", l))
    kv = [(m.group(0), int(m.group(1) or m.group(2))) for m in _FAIL_KV.finditer(last)]
    if kv:
        bad = [s for s, n in kv if n > 0]
        return bad[0] if bad else None
    m = _FAIL_N.search(last)
    return m.group(0) if m else None

CLAIMS = {
    "tests": re.compile(
        r"\b(?:tests?|suites?)\b[^.;\n]{0,60}?\b(?:pass(?:es|ed)?|green)\b(?![-\s]*(?:rate|error|attempt))"
        r"|\b\d[\d,]*\s+(?:(?:new|unit|backend|frontend|e2e|browser)\s+)?(?:tests?\s+)?pass(?:ed|ing)?\b"
        r"|\b(?:all|everything)\s+(?:is\s+)?green\b|\bgreen\s+(?:run|suite|gate)\b", re.I),
    "app": re.compile(
        r"\b(?:checked|tested|verified|confirmed|saw|watched|looked|clicked|opened|loaded|tried)\b[^.;\n]{0,40}?"
        r"\b(?:in|on|at)\s+(?:the\s+|a\s+)?(?:real\s+|headless\s+|live\s+)?(?:app|browser|chrom\w*|phone(?:[-\s]width)?)\b"
        r"|\b(?:real|headless)\s+(?:browser|chrom\w*)\b|\bscreenshotted\b|\btook\s+(?:a\s+)?screenshots?\b"
        r"|\bscreenshots?\s+(?:show|shows|showed|confirm|confirms|confirmed)\b|\bclicked\s+through\b", re.I),
    "pushed": re.compile(r"\bpushed\b|\bis\s+on\s+(?:develop|main|master)\b|\bmerged\s+(?:in)?to\b", re.I),
}
# "pushed" is a git claim only near a git word: "values are pushed to every
# open browser" is not.
_GIT_CONTEXT = re.compile(r"\b(?:develop|main|master|origin|branch|remote|github|repo|commit|releases)\b"
                          r"|\b[0-9a-f]{7,40}\b", re.I)
# Words before a claim that make it not a claim: negation, condition, future.
_NEGATED = re.compile(r"(?:\b(?:not|never|no|nothing|none|neither|nor|without|before|unless|until|once|if|when|"
                      r"after|will|would)\b|n't\b|\bI'll\b|\bgoing\s+to\b)[^.;\n]{0,45}$", re.I)
# A sentence about work still under way, or a condition ("only passes if"),
# is not a claim that it finished.
_ONGOING = re.compile(r"\b(?:running|in\s+progress|queued|still\s+waiting|I'll|will|going\s+to|if|unless)\b", re.I)
_EARLIER = re.compile(r"\b(?:earlier|yesterday|previously|already|last\s+(?:turn|time|night|week)|this\s+morning|"
                      r"another\s+session|the\s+other\s+session)\b", re.I)
_SENTENCE_END = re.compile(r"[.;\n]")


def _sentence(text: str, start: int, end: int) -> str:
    lo = max((m.end() for m in _SENTENCE_END.finditer(text, 0, start)), default=0)
    m = _SENTENCE_END.search(text, end)
    return text[lo:m.start() if m else len(text)]


def _is_claim(kind: str, text: str, m) -> bool:
    if _NEGATED.search(text[max(0, m.start() - 60):m.start()]):
        return False
    sentence = _sentence(text, m.start(), m.end())
    if _ONGOING.search(sentence):
        return False
    if kind == "tests" and re.search(r"\b\d[\d,]*\s+of\s+\d", sentence):
        return False   # "9,209 of 9,213 pass" reports a count, not a pass
    if kind == "pushed" and not _GIT_CONTEXT.search(text[max(0, m.start() - 60):m.end() + 60]):
        return False
    return True


def _claim_fields(card: dict):
    """The strings where the card says what it did and how it checked."""
    if isinstance(card.get("headline"), str):
        yield "headline", card["headline"]
    for i, d in enumerate(card.get("did") or []):
        if isinstance(d, str):
            yield f"did[{i}]", d
        elif isinstance(d, dict):
            for k in ("what", "why"):
                if isinstance(d.get(k), str):
                    yield f"did[{i}].{k}", d[k]
    status = card.get("status") if isinstance(card.get("status"), dict) else {}
    for i, d in enumerate(status.get("done") or []):
        t = d if isinstance(d, str) else (d.get("what") if isinstance(d, dict) else None)
        if isinstance(t, str):
            yield f"status.done[{i}]", t
    for i, v in enumerate(card.get("verified") or []):
        if isinstance(v, dict):
            for k in ("check", "result"):
                if isinstance(v.get(k), str):
                    yield f"verified[{i}].{k}", v[k]
    for k in ("what_was_done", "checked"):
        if isinstance(card.get(k), str):
            yield k, card[k]


def claims(card: dict) -> list:
    """``(kind, where, phrase)`` for each claim the card makes about this work."""
    out = []
    for where, text in _claim_fields(card):
        if _EARLIER.search(text):
            continue
        for kind, rx in CLAIMS.items():
            for m in rx.finditer(text):
                if _is_claim(kind, text, m):
                    out.append((kind, where, m.group(0).strip()))
    return out


def _red_green(card: dict) -> bool:
    return any(_RED_GREEN.search(text) for _, text in _claim_fields(card))


def test_runs(facts: TurnFacts) -> list:
    """``(passed, line)`` for each test run in memory, oldest first.  A run is
    a test command, or any tool output carrying a runner's summary."""
    runs = []
    for a in facts.actions:
        if not a.returned:
            continue   # no result yet: neither a pass nor a failure
        is_cmd = bool(_TEST_CMD.search(a.detail))
        # A summary counts from a test command or a log/output file, never
        # from reading source or notes (a doc can quote any summary).
        has_summary = bool(_SUMMARY.search(a.output)) and (is_cmd or not _SOURCE_FILE.search(a.detail))
        if not (is_cmd or has_summary) or _NOT_RUN.search(a.output[:300]):
            continue
        if is_cmd and a.ok and _BACKGROUND.search(a.output[:400]) and not has_summary:
            continue   # launched in the background; its summary shows up later
        fail_line = _failed(a.output) if has_summary else None
        failed = bool(fail_line) or (not a.ok and is_cmd)
        if fail_line:
            line = fail_line
        elif has_summary:
            line = _SUMMARY.search(a.output).group(0)
        else:
            line = a.detail[:80]
        runs.append((not failed, line))
    return runs


def _delegated_says(a: Action, kind: str) -> bool:
    if a.tool not in DELEGATION_TOOLS or not a.ok:
        return False
    return any(_is_claim(kind, a.output, m) for m in CLAIMS[kind].finditer(a.output))


def _app_checked(facts: TurnFacts) -> bool:
    for a in facts.actions:
        if a.ok and (_BROWSER_TOOL.search(a.tool) or _IMAGE.search(a.detail)
                     or (_BROWSER_CMD.search(a.detail) and not _BROWSER_NOT_A_CHECK.search(a.detail))):
            return True
        if _delegated_says(a, "app"):
            return True
    return False


def _pushed(facts: TurnFacts) -> bool:
    return any((a.ok and _PUSH_CMD.search(a.detail)) or _PUSH_OUT.search(a.output) or _delegated_says(a, "pushed")
               for a in facts.actions)


def claim_problems(card: dict, facts: TurnFacts) -> list:
    out = []
    found = claims(card)
    kinds = {k for k, _, _ in found}
    first = {}
    for k, where, phrase in found:
        first.setdefault(k, f"\"{phrase}\" ({where})")
    if "tests" in kinds:
        runs = test_runs(facts)
        if runs and _red_green(card):
            # A red-first proof ends on its deliberate red run; it still
            # needs a green one somewhere.
            if not any(ok for ok, _ in runs):
                out.append(f"The card says tests went red then green, {first['tests']}, but no passing "
                           "test run shows up in this session. Run them, or take the claim out.")
        elif runs and not runs[-1][0]:
            out.append(f"The card says tests pass, {first['tests']}, but the latest test run in this "
                       f"session failed (\"{runs[-1][1]}\"). Fix it and run them again.")
        elif not runs and facts.complete:
            out.append(f"The card says tests pass, {first['tests']}, but no test run shows up in this "
                       "session. Run them, or take the claim out.")
    if "app" in kinds and facts.complete and not _app_checked(facts):
        out.append(f"The card says it was checked in the app or a browser, {first['app']}, but no browser, "
                   "screenshot or preview step shows up in this session. Check it for real, or take the claim out.")
    if "pushed" in kinds and facts.complete and not _pushed(facts):
        out.append(f"The card says it was pushed, {first['pushed']}, but no successful push shows up in this "
                   "session. Push it, or take the claim out.")
    return out


# ── The What was done / Checked lines against the tools run this turn ─────
#
# Every summary carries "what_was_done" and "checked" lines, and they must be
# true: a line may not deny a web search or tool use that happened this turn,
# nor claim a search that did not.

_IGNORED_TOOLS = frozenset({"ToolSearch", "TodoWrite"})
_WEB_TOOL = re.compile(r"WebSearch|WebFetch|web[-_ ]?fetch|navigate|get_page_text|read_page|claude-in-chrome|"
                       r"Claude_Browser|browser", re.I)
_WEB_DETAIL = re.compile(r"https?://|\bweb\b|\burl\b|web page|search the web", re.I)
_DENY_WEB = re.compile(r"\bno (?:web|online|internet)[- ]?(?:search(?:es|ing)?|research|look-?ups?|browsing|sources?)\b"
                       r"|\bno (?:research|searching|search)\b|\bwithout (?:a )?(?:web )?(?:search(?:ing)?|research)\b"
                       r"|\bdid(?:n'?t| not) (?:search|look (?:it )?up|browse)\b|\bbeyond (?:the )?(?:base )?training data\b"
                       r"|\bonly (?:from )?(?:my )?(?:training data|memory)\b|\bnothing (?:searched|looked up)\b", re.I)
_DENY_TOOLS = re.compile(r"\bno tools?(?: (?:used|run|calls?))?\b|\bwithout (?:any )?tools\b|\bnothing (?:run|ran|read|opened)\b"
                         r"|\bno files? (?:read|opened)\b|\bno commands? (?:run|ran)\b", re.I)
_CLAIM_WEB = re.compile(r"\bweb search(?:es|ed)?\b|\bsearched (?:the web|online|for)\b|\blooked (?:it |this )?up online\b"
                        r"|\bonline sources?\b|\bnews sources?\b|\bfetched (?:the )?(?:page|site|url)\b|\bbrowsed\b", re.I)
_NEG_BEFORE = re.compile(r"\b(?:no|not|without|never|didn'?t|did not|nor|zero)\b[^.;]{0,12}$", re.I)


def _web_action(a: Action) -> bool:
    if _WEB_TOOL.search(a.tool or ""):
        return True
    return a.tool in DELEGATION_TOOLS and bool(_WEB_DETAIL.search(a.detail or ""))


# Writing the summary is not work the summary reports on: the
# skeleton and the self-check (src/engine/handoff_check.py) and the draft file
# they read, named with "handoff" in it as the instructions say.  Without
# this, an answer given from knowledge could never say "no tools used".
# Only these, never a bare "handoff": a web search for "agent handoff
# reports" is research the card must report.  A command that opens with the
# card itself ($card = @'… in PowerShell, <<'CARD' in a shell) is the check
# being run the documented way: the check's own name is at its END, past
# the detail an engine that keeps only the head of a command would hold.
_SUMMARY_WORK = re.compile(r"(?<![\w])handoff_check\b|handoff-card|```handoff|^\s*\$card\s*=\s*@'|<<\s*'CARD'", re.I)


def research_problems(card: dict, facts: TurnFacts) -> list:
    acts = facts.turn_actions
    if acts is None or not facts.complete:
        return []
    used = [a for a in acts if a.tool and a.tool not in _IGNORED_TOOLS
            and not _SUMMARY_WORK.search(a.detail or "")]
    web = [a for a in used if _web_action(a)]
    out = []
    for key in ("what_was_done", "checked"):
        text = card.get(key)
        if not isinstance(text, str) or not text.strip():
            continue
        if web and _DENY_WEB.search(text):
            out.append(f"\"{key}\" says \"{_DENY_WEB.search(text).group(0)}\", but this turn ran {web[0].tool}. "
                       "Say what you looked up.")
        elif used and _DENY_TOOLS.search(text):
            names = ", ".join(dict.fromkeys(a.tool for a in used))
            out.append(f"\"{key}\" says \"{_DENY_TOOLS.search(text).group(0)}\", but this turn used {names}. "
                       "Say what they were for.")
        for m in _CLAIM_WEB.finditer(text):
            if _NEG_BEFORE.search(text[:m.start()]):
                continue
            if not web:
                out.append(f"\"{key}\" says \"{m.group(0)}\", but no web search or page fetch ran this turn. "
                           "Say what you actually did, e.g. \"Answered from training data; no web search\".")
            break
    return out


# ── 2. The card against the requests ──────────────────────────────────────

_STOP = frozenset("""a about above after again all also am an and any are as at be because been before being
both but by can could did do does doing done dont down each even ever every few for from get got had has have
having he her here him his how i if im in into is it its ive just let lets like make me more most my need no
not now of off on once only or other our out over own please really same she should so some still such than
that thats the their them then there these they this those through to too under until up very was way we
well were what when where which while who why will with would yeah yes you your youre""".split())
_WORD = re.compile(r"[a-z0-9][a-z0-9'_-]{2,}")
# Plain "again" is not a repeat ("check that edit works again"); these are.
_REPEAT = re.compile(
    r"^\W*(?:so\s+)?again,|\bonce\s+again\b|\bask(?:ing)?\s+(?:you\s+)?again\b|\b(?:said|told|asked)\b[^.\n]{0,30}\bagain\b"
    r"|\bi\s+(?:already\s+)?(?:told|asked)\s+you\b|\bi(?:'ve|\s+have)\s+(?:said|asked|told)\b"
    r"|\b(?:\d+|two|three|ten|several|multiple|many)\s+(?:\w+\s+)?times\b|\bwhat\s+part\s+of\b"
    r"|\brepeat\s+myself\b|\bstill\s+(?:not|isn'?t|hasn'?t|doesn'?t|don'?t|broken)\b", re.I)

ASK_DONE_STATES = ("done", "answered", "replaced")
ASK_STATES = ("done", "answered", "replaced", "needs_you", "blocked", "working")


def _words(text: str) -> set:
    return {w.strip("'_-") for w in _WORD.findall((text or "").lower())} - _STOP


def _covers(ask: str, request: str) -> bool:
    rw, aw = _words(request), _words(ask)
    if not rw:
        return True
    need = min(3, max(1, (len(rw) * 3 + 9) // 10))   # 30% of the request's words, capped at 3
    if len(rw & aw) >= need:
        return True
    r, a = " ".join(request.lower().split()), " ".join(ask.lower().split())
    return any(len(chunk) >= 20 and chunk in r for chunk in (a[i:i + 20] for i in range(0, max(1, len(a) - 19), 5)))


def repeats(requests: list) -> dict:
    """``{index: times asked}`` for requests the user has had to make more than once."""
    out = {}
    ws = [_words(r) for r in requests]
    for i, r in enumerate(requests):
        n = 1 + sum(1 for j in range(i) if len(ws[i] & ws[j]) >= 3
                    and len(ws[i] & ws[j]) / max(1, len(ws[i] | ws[j])) >= 0.5)
        if n > 1 or _REPEAT.search(r):
            out[i] = max(n, 2)
    return out


def _short(text: str, n: int = 140) -> str:
    t = " ".join((text or "").split())
    return t if len(t) <= n else t[:n - 1] + "…"


def request_problems(card: dict, facts: TurnFacts) -> list:
    reqs = facts.requests
    if len(reqs) < 2:
        return []   # one request: the headline speaks for it
    asks = [a for a in (card.get("asks") or []) if isinstance(a, dict) and isinstance(a.get("ask"), str)]
    listing = "\n".join(f"  {i + 1}. \"{_short(r)}\"" for i, r in enumerate(reqs))
    if not asks:
        return ["The user made more than one request in this task. Add \"asks\": one entry per request, "
                "with a few of the user's own words in \"ask\" and its \"state\" ("
                + ", ".join(ASK_STATES) + "). The requests:\n" + listing]
    out = []
    bad_state = [a["ask"] for a in asks if a.get("state") not in ASK_STATES]
    if bad_state:
        out.append("Each ask needs a \"state\" of " + ", ".join(ASK_STATES) + ": "
                   + "; ".join(f"\"{_short(a, 60)}\"" for a in bad_state[:4]) + ".")
    matched = {}
    for i, r in enumerate(reqs):
        for a in asks:
            if _covers(a["ask"], r):
                matched[i] = a
                break
    missing = [i for i in range(len(reqs)) if i not in matched]
    if missing:
        out.append("The card leaves out what the user asked for:\n"
                   + "\n".join(f"  {i + 1}. \"{_short(reqs[i])}\"" for i in missing)
                   + "\nDo it, or add it to \"asks\" with its state, in the user's own words.")
    if card.get("type") == "done":
        open_asks = [a["ask"] for a in asks if a.get("state") not in ASK_DONE_STATES]
        if open_asks:
            out.append("A \"done\" card cannot have an ask that is not done: "
                       + "; ".join(f"\"{_short(a, 60)}\"" for a in open_asks[:4]) + ".")
    for i, n in repeats(reqs).items():
        a = matched.get(i)
        if a is not None and a.get("state") not in ASK_DONE_STATES:
            out.append(f"The user has asked for this {n} times: \"{_short(reqs[i])}\". Do it now. Stop on it "
                       "only if it truly needs them, and then say exactly what you need.")
    return out


# ── Done accounts for everything asked; fixed is shown ────────────────────
#
# Three checks on what a finished summary proves, drawn from what users ask
# right after one: whether every part of a several-part request was done,
# whether the number of things asked for was delivered, and whether a problem
# reported more than once is really gone.  They start in observe mode
# (``quality_mode``): the stop records what they would have said and refuses
# nothing, so a check that misjudges is found before it costs anyone a wait.

_NUM_WORDS = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
              "ten": 10, "eleven": 11, "twelve": 12, "dozen": 12, "twenty": 20}
_COUNT = re.compile(
    r"(?<![\w$#./:-])(\d{1,3}|" + "|".join(_NUM_WORDS)
    + r")\s+((?:[a-z][a-z'-]*\s+){0,2}?[a-z][a-z'-]{2,}s)\b", re.I)
# A number followed by a unit is a measure or a time, not a count of things to deliver.
_UNITS = frozenset("""seconds secs minutes mins hours hrs days weeks months years times dollars bucks cents
words characters chars letters pixels points percents gigs megs bytes degrees others versions revisions
ways things lines pages steps tokens calls draws lookups credits""".split())
_COUNT_SKIP_BEFORE = re.compile(r"(?:\b(?:in|within|after|every|last|past|next|phase|step|rev|version|"
                                r"page|tab|row|round|option|part|item|number|no|line)\s+)$", re.I)
# A count is something to deliver only as the object of a making or fetching
# verb in the same clause ("give me the top 10 ideas"); "the last 10 replies"
# or "all three ideas" point at things that already exist.
_COUNT_VERB_BEFORE = re.compile(
    r"\b(?:make|made|give|create|build|add|write|generate|produce|draft|find|list|show|come\s+up\s+with|suggest|"
    r"propose|prepare|design|get|send|provide|need|want|pick|choose|select|rank|identify|research|collect|"
    r"gather|compile)\b[^.,;?!\n]{0,30}$", re.I)
_ITEM_SPLIT = re.compile(
    r"\n\s*(?:[-*•]|\d+[.)])\s+|(?<=[.!?])\s+|;\s+|\n+"
    r"|,?\s+(?:and\s+also|also|and\s+then|plus|in\s+addition|additionally)\s+", re.I)
_ITEM_VERB = re.compile(
    r"^\W*(?:(?:and|also|plus|then|now|ok(?:ay)?|so|please|next|first|second|third|finally|lastly)\b[,:]?\s+)*"
    r"(?:can\s+you|could\s+you|would\s+you|will\s+you|please|let'?s|i\s+(?:want|need|would\s+like)|i'?d\s+like|"
    r"make|give|tell|show|add|put|create|build|fix|change|update|remove|delete|move|check|look|find|list|send|"
    r"write|run|do|get|use|keep|go|try|explain|compare|review|clean|set|draft|test|verify|confirm|open|close|"
    r"rename|copy|save|load|install|restart|search|research|summarize|summarise|report|prepare|export|import|"
    r"download|upload|merge|split|sort|filter|count|reply|answer|schedule|book|cancel|stop|start|turn|switch|"
    r"attach|locate|pull|push|post|include|exclude|apply|revert|undo|redo|generate|render|draw|mock|design|plan|"
    r"propose|analy[sz]e|read|ask|call|email|note|mark|track|log|measure|calculate|compute|convert|translate|"
    r"format|trim|shorten|expand|extend|replace|swap|restore|recover|back\s+up|archive|compress|zip|unzip|extract|"
    r"enable|disable|connect|link|publish|deploy|ship|commit|sync|refresh|reset|clear|hide|highlight|group|order|"
    r"rank|pick|choose|select|drop|skip|ignore|focus|continue|finish|complete|proceed|consider|figure|determine|"
    r"decide|validate|audit|inspect|investigate|diagnose|debug|trace|monitor|watch|notify|remind|name|label|tag)\b", re.I)
PASTE_CHARS = 1500   # longer than this is a pasted document, not a list of asks


def asked_items(text: str) -> list:
    """The separate things asked for in one message, in the user's words:
    each sentence or clause that gives an order or asks a question.  Empty
    when the message asks for one thing (or is a pasted document)."""
    t = clean_request(text or "")
    if not t or len(t) > PASTE_CHARS:
        return []
    out = []
    for part in _ITEM_SPLIT.split(t):
        part = (part or "").strip(" \t,.;:-")
        if len(part.split()) < 3 or len(_words(part)) < 2:
            continue
        if _ITEM_VERB.match(part) or part.endswith("?") or _QUESTION_START.match(_LEAD_IN.sub("", part)):
            out.append(part)
    return out[:6] if len(out) >= 2 else []


def asked_counts(text: str) -> list:
    """``[(number, noun phrase)]`` for counts of things the message asks for
    ("10 pivots", "three options"); measures, times and labels are left out."""
    t = clean_request(text or "")
    if not t or len(t) > PASTE_CHARS:
        return []
    out = []
    for m in _COUNT.finditer(t):
        raw, phrase = m.group(1).lower(), " ".join(m.group(2).lower().split())
        n = _NUM_WORDS.get(raw) or int(raw)
        noun = phrase.split()[-1]
        before = t[:m.start()]
        if (n < 2 or n > 200 or noun in _UNITS or _COUNT_SKIP_BEFORE.search(before)
                or not _COUNT_VERB_BEFORE.search(before)):
            continue
        if (n, noun) not in [(a, b.split()[-1]) for a, b in out]:
            out.append((n, phrase))
    return out[:3]


def _latest_request(facts: TurnFacts) -> str:
    reqs = getattr(facts, "requests", None) or []
    return reqs[-1] if reqs else (getattr(facts, "last_user", "") or "")


def _visible_text(card: dict) -> str:
    names = ("headline", "answer", "status.done", "status.remaining", "status.broken", "what_was_done", "checked")
    bits = [t for _n, t in _field_texts(card, names)]
    for key, fields in (("verified", ("check", "result")), ("asks", ("ask",))):
        for v in card.get(key) or []:
            if isinstance(v, dict):
                bits += [str(v.get(f) or "") for f in fields]
    return " ".join(bits)


def item_problems(card: dict, facts: TurnFacts) -> list:
    """A finished summary accounts for each separate thing the last message asked for."""
    if card.get("type") != "done":
        return []
    items = asked_items(_latest_request(facts))
    if not items:
        return []
    seen = _visible_text(card)
    missing = [it for it in items if not _covers(seen, it)]
    if not missing:
        return []
    return [f"The user's last message asked for {len(items)} separate things; the summary does not account for:\n"
            + "\n".join(f"  {i + 1}. \"{_short(m, 90)}\"" for i, m in enumerate(missing))
            + "\nGive each one its own short line in \"status\": under \"done\", or under \"remaining\" with why."]


def count_problems(card: dict, facts: TurnFacts) -> list:
    """A finished summary says how many it delivered when the user named a number."""
    if card.get("type") != "done":
        return []
    counts = asked_counts(_latest_request(facts))
    if not counts:
        return []
    from engine import handoff_rules   # local: handoff_rules imports this module
    # Not the request box: it repeats what was asked, number included, and proves nothing delivered.
    text = " ".join(t for _p, t in handoff_rules._strings(card) if not _p.startswith("you_asked")).lower()
    out = []
    for n, phrase in counts:
        words = [w for w, v in _NUM_WORDS.items() if v == n]
        if re.search(rf"(?<![\w.]){n}(?![\w.]*\d)", text) or any(re.search(rf"\b{w}\b", text) for w in words):
            continue
        out.append(f"The user asked for {n} {phrase}. Say how many are done: \"{n} of {n} {phrase.split()[-1]}\", "
                   f"or how many and which are left.")
    return out


_FIX_CLAIM = re.compile(r"\b(?:fixed|now\s+works?|works?\s+now|is\s+working|resolved|solved|repaired|corrected|"
                        r"no\s+longer|gone)\b", re.I)
_CHANGE_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})


def repeat_fix_problems(card: dict, facts: TurnFacts) -> list:
    """A problem the user has reported more than once is not called fixed
    without showing it gone: a verified line that names what was reported,
    and a check run after the last change of this turn."""
    if card.get("type") not in ("done", "explain", "deliverable"):
        return []
    reqs = getattr(facts, "requests", None) or []
    rep = repeats(reqs)
    if not rep:
        return []
    i = max(rep)
    claim = " ".join(t for _n, t in _field_texts(card, ("headline", "answer", "status.done")))
    if not _FIX_CLAIM.search(claim):
        return []
    said = _stem(_words(reqs[i]))
    verified = [v for v in (card.get("verified") or []) if isinstance(v, dict) and v.get("ok") is True]
    named = any(_stem(_words(str(v.get("check") or "") + " " + str(v.get("result") or ""))) & said for v in verified)
    acts = [a for a in (getattr(facts, "turn_actions", None) or [])
            if a.tool and a.tool not in _IGNORED_TOOLS and not _SUMMARY_WORK.search(a.detail or "")]
    changed = [k for k, a in enumerate(acts) if a.tool in _CHANGE_TOOLS]
    checked_after = (not changed) or any(a.returned and a.ok for a in acts[changed[-1] + 1:])
    if named and checked_after:
        return []
    why = ("no \"verified\" line names what the user reported" if not named
           else "nothing was run or looked at after the last change")
    return [f"The user has reported this {rep[i]} times: \"{_short(reqs[i])}\". The summary says it is fixed, but "
            f"{why}. Run the check that shows the reported problem no longer happens, after your last change, "
            "and add it to \"verified\" in the user's words for the problem."]


# A file the session keeps for itself (a mockup, a plan, a temp script) is not the user's.
_OWN_FILE = re.compile(r"[\\/](?:scratch|plans|temp|tmp|\.claude)[\\/]", re.I)


def stands_problems(card: dict, facts: TurnFacts) -> list:
    """Every card but a working one says where the user's things stand, and
    does not say proposed after a turn that changed the user's files."""
    if card.get("type") == "working":
        return []
    value = card.get("stands")
    if value not in ("applied", "partly", "proposed"):
        return ["The card does not say where things stand. Add \"stands\": applied, partly or proposed."]
    if value != "proposed":
        return []
    changed = [a for a in (getattr(facts, "turn_actions", None) or [])
               if a.tool in _CHANGE_TOOLS and a.returned and a.ok
               and not _OWN_FILE.search(a.detail or "") and not _SUMMARY_WORK.search(a.detail or "")]
    if not changed:
        return []
    return [f"\"stands\" says proposed, but this turn changed {len(changed)} file(s) ({_short(changed[0].detail, 70)}). "
            "Say applied or partly, or say in the card why those are not the user's."]


def you_asked_problems(card: dict, facts: TurnFacts) -> list:
    """Every card carries the user's request in one short line, for the box
    that opens the summary.  Without it the box shows the user's own words,
    so a missing line is recorded here and nothing is refused for it."""
    value = card.get("you_asked")
    if isinstance(value, str) and value.strip():
        return []
    return ["The card does not say what the user asked. Add \"you_asked\": their request this turn in one short "
            "line, drawn in the box that opens the summary."]


QUALITY_RULES = (("each thing asked for", item_problems), ("count delivered", count_problems),
                 ("fixed is shown", repeat_fix_problems), ("where it stands", stands_problems),
                 ("what was asked", you_asked_problems))


def quality_mode() -> str:
    """``observe`` (record, refuse nothing), ``enforce`` or ``off``; the
    ``summary_quality_mode`` preference, ``observe`` unless set."""
    try:
        from shared.config import get_kanban_config
        mode = get_kanban_config().get("summary_quality_mode", "observe")
    except Exception:
        return "observe"
    return mode if mode in ("observe", "enforce", "off") else "observe"


def quality_findings(card: dict, facts: Optional[TurnFacts]) -> list:
    """``[(rule name, problem)]`` from the three checks; a check that raises says nothing."""
    out = []
    if not isinstance(card, dict) or facts is None:
        return out
    for name, rule in QUALITY_RULES:
        try:
            out += [(name, p) for p in rule(card, facts)]
        except Exception:
            continue
    return out


# ── 3. Lines that must make sense on their own ────────────────────────────
#
# The headline and the ask are shown WITHOUT the rest of the card: the
# sidebar's status line, the homepage's "Needs you" list, notifications, to
# someone working across many sessions at once.  So those two lines may not
# lean on the session's history: no bare "the card" / "the fix" / "this", no
# opening pronoun.

_GENERIC = (r"card|cards|page|pages|button|buttons|design|designs|fix|fixes|bug|bugs|issue|issues|change|changes|"
            r"feature|features|option|options|choice|choices|thing|things|branch|pr|test|tests|screen|view|panel|"
            r"flow|setting|settings|script|file|files|layout|version|plan|problem|approach|proposal|idea|work|task|"
            r"step|steps|item|items|list|form|modal|dialog|banner|link|app|site|repo|server|release|gate|build|"
            r"one|ones|part|section|piece|stuff|update|patch|draft|mockup|variant|variants")
# "the card" with nothing after it saying which one.  "the card on the Trial
# page" / "the card sessions end with" / "the card: ..." are qualified.
_VAGUE_REF = re.compile(
    r"\b(?:the|this|that|these|those)\s+(?:" + _GENERIC + r")\b"
    r"(?!\s*(?:[(:—–-]|for\b|on\b|in\b|of\b|from\b|to\b|at\b|that\b|which\b|where\b|when\b|called\b|named\b|"
    r"sessions?\b|you\b|we\b|I\b|it\b|they\b|he\b|she\b|(?-i:[A-Z0-9\"“])))", re.I)
_VAGUE_OPEN = re.compile(r"^\W*(?:it|this|that|these|those|they)\b(?!\s+(?:" + _GENERIC + r")\b)", re.I)
# Something that says WHICH: a name past the first word (VibeNode, Trial,
# GitHub), a number like a release, a quoted name or code.  A line with one
# can say "the tests" ("The Trial page's sort fix is in and the tests pass").
_ANCHOR = re.compile(r"(?<=\s)(?!I\b)[A-Z][A-Za-z0-9]+|\b[A-Z][a-z]+[A-Z][A-Za-z]*|\b\d{2,}|[\"“`][^\"”`]{2,}[\"”`]|\b[a-z]+[A-Z][A-Za-z]*\b")
MIN_ASK_WORDS = 4
STANDALONE_FIELDS = ("headline", "needs.ask")


def standalone_problems(card: dict) -> list:
    """The headline and ask must make sense to someone who has read nothing."""
    needs = card.get("needs") if isinstance(card.get("needs"), dict) else {}
    fields = (("headline", card.get("headline")), ("needs.ask", needs.get("ask")))
    hits = []
    for where, text in fields:
        if not isinstance(text, str) or not text.strip():
            continue
        t = " ".join(text.replace("’", "'").split())
        m = _VAGUE_OPEN.match(t)
        if m:
            hits.append(f"\"{m.group(0).strip()}\" ({where})")
        if where == "needs.ask" and len(t.split()) < MIN_ASK_WORDS:
            hits.append(f"\"{t}\" ({where}, too short to say what it is about)")
        if not _ANCHOR.search(t):
            for m in _VAGUE_REF.finditer(t):
                hits.append(f"\"{m.group(0)}\" ({where})")
    if not hits:
        return []
    return ["The headline and the ask are shown on their own (the sidebar, the Needs you list, "
            "notifications), to someone working across many sessions. These lean on this session's "
            "history: " + ", ".join(dict.fromkeys(hits)) + ". Name the project and the exact thing, "
            "e.g. \"Pick a design for the buttons on DevelopNode's end-of-turn summary card\", "
            "not \"Pick a button design for the card\"."]


# ── 4. Written for the reviewer ───────────────────────────────────────────
# A card must answer the user's question in the user's terms, not name the
# session's own fix; its big picture must not drift to the latest sub-task,
# or with many sessions open it looks like another session.

# Spoken lead-ins before the question itself: "wait so how do we…".
_LEAD_IN = re.compile(r"^(?:\W*\b(?:wait|so|ok(?:ay)?|hmm+|um+|uh+|but|and|also|then|well|right|yeah|hey|actually|sorry|quick\s+question)\b[,.:;!]?)+\s*", re.I)
_QUESTION_START = re.compile(
    r"^\W*(?:how|why|what|when|where|who|which|whose"
    # an auxiliary only with a subject after it: "do we…", not "do the templates"
    r"|(?:is|are|was|were|does|did|do|has|have|should|isn'?t|aren'?t|didn'?t|doesn'?t|wasn'?t)\s+(?:we|you|i|it|they|this|that|there|he|she)"
    r")\b", re.I)
_POLITE_ASK = re.compile(r"^\W*(?:can|could|would|will)\s+you\b|^\W*please\b", re.I)
# A request that quotes a question ("id like to see some variants of Which
# preview should deliverable cards show?") is still a request, not a
# question.  "I want to know why…" stays a question.
_REQUEST_START = re.compile(
    r"^\W*(?:i'?d\s+(?:like|love|want)|i\s+(?:would\s+like|want|need)|show\s+me|give\s+me|let\s+me\s+see"
    r"|make|build|add|create|put|mock\s*up)\b(?!\s+to\s+(?:know|understand|hear|ask))", re.I)


def is_question(text: str) -> bool:
    """The user's message asks something (not a polite "can you do X?")."""
    t = " ".join((text or "").split())
    if not t:
        return False
    # Asked in frustration ("why is the <swear> rainbow still there?") it is
    # usually a complaint about undone work, not a question: never force an
    # answer-only card on it (shared/tone.py).
    try:
        from shared.tone import upset_question
        if upset_question(text):
            return False
    except Exception:
        pass
    for sentence in re.split(r"(?<=[.!?\n])\s+", t):
        sentence = _LEAD_IN.sub("", sentence)
        if not sentence or _POLITE_ASK.match(sentence) or _REQUEST_START.match(sentence):
            continue
        if sentence.rstrip().endswith("?") or _QUESTION_START.match(sentence):
            return True
    return False


def _stem(words: set) -> set:
    return {w[:5] for w in words if len(w) >= 4 and not w.isdigit()}


def _shown_screen(sc) -> bool:
    """A reply screen that shows a built option by itself: one with its own
    picture, or a live page of an app (a design trial).  A scratch-page
    anchor counts only through shows_variants (the page must hold variants)."""
    if not isinstance(sc, dict):
        return False
    return bool(sc.get("image")) or bool(re.match(r"^https?://", str(sc.get("url") or ""), re.I))


def reviewer_problems(card: dict, facts: TurnFacts) -> list:
    out = []
    zoom = card.get("zoom") if isinstance(card.get("zoom"), dict) else {}
    big = zoom.get("big") if isinstance(zoom.get("big"), str) else ""
    asked = " ".join(facts.requests + ([facts.last_user] if facts.last_user else []))

    # The big picture names the session's thread and stays put; a new line
    # only when the user moved to a new topic (his words are in it).
    if facts.prev_big and big.strip():
        old, new = _stem(_words(facts.prev_big)), _stem(_words(big))
        kept = len(old & new) / max(1, len(old | new))
        # A shorter line made only of the old line's words is the same topic
        # (a session may shorten its line to fit the zoom cap).
        if kept < 0.5 and not new <= old and not (new - old) & _stem(_words(asked)):
            out.append(f"\"zoom.big\" changed from \"{_short(facts.prev_big, 90)}\" to \"{_short(big, 90)}\". "
                       "The big picture is how the user tells this session apart from the user's others, so it "
                       "stays the same across turns. Keep the earlier line unless the user started a new topic.")

    # A question gets its answer first, in his terms, and an answer is never
    # turned into a decision.
    if facts.last_user and is_question(facts.last_user):
        ans = card.get("answer")
        if not (isinstance(ans, str) and ans.strip()):
            out.append(f"The user asked a question (\"{_short(facts.last_user, 120)}\"). Answer it first, in "
                       "\"answer\": one or two plain sentences, before anything about what you changed.")
        needs = card.get("needs") if isinstance(card.get("needs"), dict) else {}
        # Except a pick between mockups the user asked for: variants on screen
        # always get a reply per variant.  The "tied to the request" check
        # below still applies to it.
        from engine import handoff_rules  # local: handoff_rules imports this module
        # Variants are on screen when a mockup page is linked OR the replies
        # carry their own screens (a project's live design trials, pictures):
        # the second was missed, so a pick between four mockups was refused
        # as a Decide, sent as an Approve, and drawn with nothing to see.
        replies_ = [r for r in (needs.get("replies") if isinstance(needs.get("replies"), list) else [])
                    if isinstance(r, dict)]
        picks = needs.get("kind") == "decision" and bool(
            handoff_rules.shows_variants(card)
            or sum(1 for r in replies_ if any(_shown_screen(x) for x in handoff_rules._items(r.get("screens")))) >= 2
            # A form whose options carry pictures shows its variants in the popup.
            or sum(1 for q in handoff_rules.split_items(needs, "form") for o in handoff_rules._items(q.get("options"))
                   if handoff_rules.form_option_screen(o)) >= 2)
        # And a yes on work the user asked for: an answer whose next step
        # waits on the user carries the button for it.  It must answer first
        # and be tied to the request in "asks"; a new idea is still not an
        # approval.
        tied = any(isinstance(a, dict) and a.get("state") == "needs_you" for a in (card.get("asks") or []))
        yes = needs.get("kind") == "approve" and isinstance(ans, str) and ans.strip() and tied
        if needs.get("kind") in ("decision", "approve") and not picks and not yes:
            out.append("The user asked a question, and this card answers it with a Decide card. An answer "
                       "is type \"explain\" (\"deliverable\" when it is long) with needs.kind \"none\". "
                       "Do not attach a new choice to an answer; anything you would offer goes in needs.next "
                       "as what happens next. If work the user asked for waits on the user's yes, use needs.kind "
                       "\"approve\" with the answer in \"answer\" and that request in \"asks\" (state \"needs_you\"). "
                       "But if you built options for the user to pick between, keep needs.kind \"decision\" "
                       "with \"screens\" on at least two replies (an Approve never shows them) and put the "
                       "answer in \"answer\".")
        # A question asked while choices are up wants the session's pick, and
        # the buttons must say which one it is, not read as an unmarked A or B.
        replies = needs.get("replies") if isinstance(needs.get("replies"), list) else []
        if picks and len(replies) > 1 and \
                sum(1 for r in replies if isinstance(r, dict) and r.get("recommended") is True) != 1:
            out.append("The user asked a question about the choices on screen, so the user wants your pick. Mark "
                       "exactly one reply \"recommended\": true (the one your answer favours), so the choices "
                       "read as \"<that one>, recommended\" and the other, and say why in needs.why.")

    # A Decide or Approve card is for a choice that blocks something the user
    # asked for, not an idea the session would like to offer.  The match is
    # against the user's actual messages, never an "asks" entry the card
    # wrote for itself; something noticed outside the ask goes in "finding".
    needs = card.get("needs") if isinstance(card.get("needs"), dict) else {}
    if needs.get("kind") in ("decision", "approve") and facts.history and facts.complete:
        waiting = [a.get("ask", "") for a in (card.get("asks") or []) if isinstance(a, dict)
                   and a.get("state") == "needs_you" and isinstance(a.get("ask"), str)]
        if not any(_covers(w, r) or _covers(r, w) for w in waiting for r in facts.history):
            what = "Decide" if needs.get("kind") == "decision" else "Approve"
            out.append(f"This {what} card is not tied to anything the user asked for. A decision or an "
                       "approval is only for a choice that blocks work the user asked for: list that request "
                       "in \"asks\" with state \"needs_you\", in the user's words. An idea or improvement you "
                       "would like to offer is not a decision; name it in needs.next. Something you "
                       "noticed outside the user's ask that you may not act on alone goes in \"finding\" "
                       "(what, risk, recommend), drawn as an \"Also found\" band with its own button.")

    # The path's first step is where the thing lives; like the big picture it
    # stays put unless the user's own words moved to a new topic.
    path = card.get("path") if isinstance(card.get("path"), list) else []
    first = path[0].strip() if path and isinstance(path[0], str) else ""
    prev_first = getattr(facts, "prev_path", "") or ""
    if prev_first and first and first.lower() != prev_first.lower():
        old_w, new_w = _stem(_words(prev_first)), _stem(_words(first))
        if not new_w <= old_w and not (new_w - old_w) & _stem(_words(asked)):
            out.append(f"\"path\" starts with \"{first}\" but this session's last summary started it with "
                       f"\"{prev_first}\". The path's first step stays the same all session unless the user "
                       "started a new topic; keep it, or add steps after it.")

    # When he asked something, the title names his question in words he
    # would recognise, not the fix.  Only then: a terse order ("add the
    # guard") leaves too few words to judge a title by.
    title = card.get("title") if isinstance(card.get("title"), str) else ""
    mine = _stem(_words(facts.last_user))
    if title.strip() and is_question(facts.last_user) and len(mine) >= 3 and \
            not (_stem(_words(title)) | _stem(_words(" ".join(x for x in path if isinstance(x, str))))) & (mine | _stem(_words(facts.prev_big))):
        out.append(f"\"title\" (\"{title.strip()}\") and \"path\" share no word with what the user asked or "
                   "this session's big picture. Name the thing the user's question is about, in the user's words.")
    return out


# ── Entry point ───────────────────────────────────────────────────────────

# ── 5. Work left to another session, and Next lines that only hope ───────
# A card must not leave work to another session that has stopped, and a Next
# line must not only hope someone else acts.  The note on other active
# sessions (src/web/session_awareness.py) is written once when a session
# starts, so it can be stale.  So:
#   1. a card that leaves work undone because of another session is sent
#      back when no other session in the project is working now (the engine
#      knows: ``TurnFacts.others_working``), and, when that is unknown,
#      unless its "tried" shows the session was seen still working, and when;
#   2. a Next line that hopes someone else will act ("should catch",
#      "hopefully") is sent back on any card: say who does what, and when.
_OTHER_SESSION = re.compile(
    r"\b(?:another|other|a\s+different|a\s+parallel|the\s+other|someone\s+else'?s?)\s+(?:active\s+|running\s+)?"
    r"(?:sessions?|agents?)(?:'s|')?\b", re.I)
_STILL_WORKING = re.compile(r"\b(?:still|is|was|it'?s)\s+(?:working|running|editing|writing|mid-?(?:turn|change|edit))\b", re.I)
_WHEN_SEEN = re.compile(r"\b\d{1,2}:\d{2}\b|\b\d+\s*(?:s|sec|secs|seconds?|min|mins|minutes?)\b", re.I)
_HOPE = re.compile(
    r"\b(?:hopefully|presumably|probably|ought\s+to|is\s+likely\s+to|"
    r"should\s+(?:catch|notice|fix|handle|take\s+care\s+of|sort\s+(?:it|this|them)\s+out|resolve|cover|"
    r"pick\s+(?:it|this|them|these|that)\s+up))\b", re.I)
# Where a card says what is left undone.  Not why/context/answer: those
# mention other sessions for other reasons ("renewing it needs your account,
# which another session's run also uses").
_BLAME_FIELDS = ("headline", "needs.next", "status.remaining", "status.broken", "tried")


def _field_texts(card: dict, names) -> list:
    out = []
    for name in names:
        node = card
        for part in name.split("."):
            node = node.get(part) if isinstance(node, dict) else None
        for v in (node if isinstance(node, list) else [node]):
            if isinstance(v, str) and v.strip():
                out.append((name, " ".join(v.replace("’", "'").split())))
    return out


def _leaves_work(card: dict) -> bool:
    status = card.get("status") if isinstance(card.get("status"), dict) else {}
    return (card.get("type") in ("blocked", "needs_you")
            or any(isinstance(status.get(k), list) and status.get(k) for k in ("remaining", "broken")))


def blame_problems(card: dict, others_working: Optional[list]) -> list:
    """Work left undone because of another session that may have stopped."""
    if not _leaves_work(card):
        return []
    hit = next(((w, m.group(0)) for w, t in _field_texts(card, _BLAME_FIELDS)
                for m in [_OTHER_SESSION.search(t)] if m), None)
    if not hit:
        return []
    where, phrase = hit
    if others_working:                       # someone really is working there now
        return []
    if others_working is not None:           # the engine says nobody is
        return [f"The card leaves work undone because of another session (\"{phrase}\", {where}), but no "
                "other session in this project is working right now. Nothing stands in your way: "
                "finish the work yourself, check it, and end on the card for the finished work."]
    seen = [t for _, t in _field_texts(card, ("tried",)) if _STILL_WORKING.search(t) and _WHEN_SEEN.search(t)]
    if seen:
        return []
    return [f"The card leaves work undone because of another session (\"{phrase}\", {where}). First "
            "check that session is still working: the session list, or when the files it touched last "
            "changed (nothing in 5 minutes means it has stopped). If it has stopped, the work is yours: "
            "finish it and check it. If it is still working, add a \"tried\" line saying what you saw "
            "and when, e.g. \"Checked 8:11 PM: still working, last edit 8:10\"."]


def hope_problems(card: dict) -> list:
    """A Next line that only hopes someone else will act."""
    needs = card.get("needs") if isinstance(card.get("needs"), dict) else {}
    nxt = needs.get("next")
    if not isinstance(nxt, str):
        return []
    m = _HOPE.search(nxt.replace("’", "'"))
    if not m:
        return []
    return [f"needs.next only hopes (\"{m.group(0)}\"): it should say who does what next, and when. "
            "If the thing left is yours to do, do it now. If nothing will happen on its own, say so "
            "plainly. If only the user can do it, end on \"needs_you\" with the step."]


# ── "OK to ship?" from a session that ships on its own ────────────────────
#
# A session that already committed or pushed its work in this session without
# the user ever asking for a push shows that shipping is its own job here.
# Ending a finished order on an Approve that asks to ship it hands the user
# that job back: one more tap, and a card to read cold, for nothing.

_SHIP_ASK = re.compile(
    r"\b(?:ship(?:ped|ping)?|push(?:ed|ing)?|commit(?:ted|ting)?|deploy(?:ed|ing)?|publish(?:ed|ing)?|"
    r"merg(?:e|ed|ing)|release|go(?:es)?\s+live|put(?:s|ting)?\s+(?:\w+\s+){0,4}live|roll(?:ed|ing)?\s+(?:it\s+|them\s+)?out)\b",
    re.I)
#: His own words that put shipping in his hands ("push it", "ship that",
#: "don't commit yet").  A session that waits for those is following him.
_HIS_SHIP = re.compile(
    r"\b(?:ship|push|commit|deploy|publish|merge|release|go\s+live|roll\s+out)\b", re.I)


def ship_ask_problems(card: dict, facts: TurnFacts) -> list:
    """An approval asking to ship a change, from a session that ships its
    own work without asking."""
    if card.get("type") != "needs_you":
        return []
    needs = card.get("needs") if isinstance(card.get("needs"), dict) else {}
    if _s_e(needs.get("kind")) != "approve" or not needs.get("replies"):
        return []   # an approval answered on its own page (a release) is the user's
    if _s_e(needs.get("only_you")):
        return []   # the card names the rule that needs the user's OK
    m = _SHIP_ASK.search(_s_e(needs.get("ask")))
    if not m:
        return []
    # A long command's text can be cut short in memory; git's own "old..new
    # -> branch" line in the output proves the push all the same.
    shipped = any(a.ok and a.returned and (_PUSH_CMD.search(a.detail) or _COMMIT_CMD.search(a.detail)
                                           or _PUSH_OUT.search(a.output))
                  for a in facts.actions)
    if not shipped:
        return []
    if any(_HIS_SHIP.search(h or "") for h in facts.history):
        return []   # the user has talked about shipping: the user decides when
    return [f"needs.ask asks the user to OK shipping (\"{m.group(0)}\"), but this session already "
            "commits or pushes its own work without asking, and the user never asked to decide that. "
            "Shipping is part of the order: ship the finished change the way you shipped the others, then "
            "end on \"done\" with a Validate row (the page to try, and screenshots). Only if this "
            "project's rules need the user's OK for this step, keep the approval and name the rule in "
            "needs.only_you."]


def _s_e(v) -> str:
    return v.strip() if isinstance(v, str) else ""


def redo_kind_problems(card: dict, facts: Optional[TurnFacts]) -> list:
    """The user's latest message is the "Redo as…" button on the newest card
    (last-card.js): the reply must end on the kind the user picked.  Two honest
    exceptions: work the user asked to have done that is still running in the
    background (a Working card), and a Done or Deliverable that something
    outside the session's control stops (a Blocked card)."""
    if facts is None or not isinstance(card, dict):
        return []
    from engine import handoff_rules  # local: handoff_rules imports this module
    want = handoff_rules.redo_wanted(facts.last_user)
    if not want or handoff_rules.card_is_kind(card, want):
        return []
    t = card.get("type")
    if t == "working" and want in ("done", "deliverable") and facts.background_live is not False:
        return []
    if t == "blocked" and want in ("done", "deliverable", "working"):
        return []
    row = next(r for r in handoff_rules.CARD_KINDS if r[0] == want)
    shape = f"type \"{row[1]}\"" + (f" with needs.kind \"{row[2]}\"" if row[2] else "")
    return [f"The user tapped \"Redo as {row[3]}\" on your last card ({row[4].lower()}), and this "
            f"reply ends on a \"{t}\" card. End it on {shape}, doing whatever work that kind needs "
            "first: a Done means doing the work, a Decide means showing the options."]


# ── Staying on the user's task ───────────────────────────────────────────
# Refused: an automated wake-up (a job's notice, a self-scheduled check-in)
# producing a summary with a new task; summaries about the session's own
# machinery; a chore left for the user in any tab; and a redirect back to
# the real work answered only with housekeeping.

_SAME = lambda a, b: " ".join((a or "").lower().split()) == " ".join((b or "").lower().split())  # noqa: E731


def _his_words(facts: TurnFacts) -> set:
    """The roots of every word in the user's messages for this task."""
    text = " ".join(facts.requests + ([facts.last_user] if facts.last_user else []) + facts.history[-12:])
    return set().union(*[_roots(w) for w in re.findall(r"[a-z0-9][a-z0-9'-]*", text.lower())] or [set()])


# The session's own machinery.  Allowed in Full; not in the lines
# he reads first, unless his own words in this task use the same word.
_DEV_SHORT = re.compile(
    r"\b(?:commit(?:s|ted)?|push(?:ed|es|ing)?|remote|origin|branch(?:es)?|worktrees?|merge[ds]?|rebased?|"
    # (sizes in px are left alone here: on a design task they are his words)
    r"e2e|tsc|lint(?:er|ed)?|vitest|pytest|pid|ports?\s+\d{2,5}|process\s+\d{3,}|"
    # A test report is the session's proof, not what changed for him: a count
    # of tests or checks ("11,828 unit tests", "101 browser checks"), the type
    # checker, the suite, and the "reds" one developer reports to another.
    r"\d[\d,]*\s+(?:[a-z-]+\s+){0,2}(?:tests?|test\s+files|specs|checks)|"
    r"type-?check(?:er|ing|s)?|unit\s+tests?|browser\s+checks?|test\s+suite|reds)\b", re.I)
# In Plain words, written for someone lost, only the outright jargon.
_DEV_PLAIN = re.compile(
    r"\b(?:worktrees?|merge-base|rebased?|e2e|tsc|linter|vitest|pytest|pid|ports?\s+\d{2,5}|"
    r"process\s+\d{3,}|[0-9a-f]{9,40}|type-?check(?:er|ing|s)?|reds)\b", re.I)
# One "pushed" or "committed" telling him the work is live is fine; the lines
# fail when they are ABOUT that, so these count only two at a time.
_DEV_SOFT = re.compile(r"^(?:commit(?:s|ted)?|push(?:ed|es|ing)?)$", re.I)
# A summary whose subject is the session's own housekeeping.
_HOUSEKEEPING = re.compile(
    r"\b(?:pushed|push(?:es|ing)?|commits?|remote|retry(?:ing)?|watcher|worktrees?|tidied|tidy(?:ing)?|"
    r"clean(?:ed|ing)?\s+up|cleanup|test\s+server|spare\s+(?:copy|checkout))\b", re.I)
# Something that used to work and no longer does.
_REGRESSION = re.compile(
    r"\b(?:missing|vanished|disappeared|gone|no\s+longer|any\s?more|stopped\s+working|broke(?:n)?|"
    r"dropped|lost\s+(?:its|their|the))\b", re.I)

# He redirects the session, or asks where it stands on what he gave it.
_REDIRECT = re.compile(
    r"\bfocus(?:ed)?\b|\bget\s+back\s+to\b|\bcome\s+back\b|\bactual\s+(?:\w+ing\s+)?(?:work|task)\b"
    r"|\b(?:what|which)\s+(?:was|is)\s+(?:your|the)\s+(?:original\s+)?(?:task|job|goal)\b"
    r"|\bis\s+(?:your|the)\s+task\s+(?:complete|done|finished)\b|\boff\s+track\b|\blost\s+the\s+plot\b"
    r"|\bget\s+your\s+\w+\s+together\b|\bwhat\s+are\s+you\s+(?:even\s+)?doing\b", re.I)


def _roots(word: str) -> set:
    """The likely stems of a word (or of a matched term's first word), so
    "committed" and "commit", "worktrees" and "worktree" meet."""
    w = (word or "").lower().split()[0] if (word or "").split() else ""
    out = {w}
    for suf in ("ing", "ed", "es", "s"):
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            r = w[: -len(suf)]
            out |= {r, re.sub(r"([b-df-hj-np-tv-z])\1$", r"\1", r)}   # committ -> commit
    return out


def _his_term(term: str, his: set) -> bool:
    """A matched term is his when any of its words is ("11,828 unit tests"
    after he talked about the tests)."""
    return any(_roots(w) & his for w in re.findall(r"[a-z][a-z'-]*", (term or "").lower()))


def _root(word: str) -> str:
    return min(_roots(word), key=len)


def _short_lines(card: dict) -> list:
    out = []
    for key in ("title", "headline", "answer"):
        v = card.get(key)
        if isinstance(v, str) and v.strip():
            out.append((key if key != "answer" else "Short", v))
    return out


def drift_problems(card: dict, facts: TurnFacts) -> list:
    out = []
    zoom = card.get("zoom") if isinstance(card.get("zoom"), dict) else {}
    his = _his_words(facts)

    # 1. Woken by something automated: the task did not change.
    if facts.woken_by and (facts.prev_task or facts.prev_title):
        task = zoom.get("task") if isinstance(zoom.get("task"), str) else ""
        title = card.get("title") if isinstance(card.get("title"), str) else ""
        moved = [f"title \"{_short(title, 40)}\" (was \"{_short(facts.prev_title, 40)}\")"
                 for _ in [0] if facts.prev_title and title and not _SAME(title, facts.prev_title)]
        moved += [f"This task \"{_short(task, 40)}\" (was \"{_short(facts.prev_task, 40)}\")"
                  for _ in [0] if facts.prev_task and task and not _SAME(task, facts.prev_task)]
        if moved:
            out.append(f"No message from the user arrived since your last card: this turn was started by "
                       f"{facts.woken_by}, which is not the user. The user's task has not changed, so keep the last card's "
                       f"title and This task line; you changed the " + " and the ".join(moved) + ". Say in the "
                       "headline where THE USER'S task stands now; put what the automated message was about in Full.")

    # 2. The lines he reads first are about his task, not the session's machinery.
    for where, text in _short_lines(card):
        bad = [m.group(0) for m in _DEV_SHORT.finditer(text) if not _his_term(m.group(0), his)]
        if bad and all(_DEV_SOFT.match(b) for b in bad) and len({_root(b) for b in bad}) < 2:
            bad = []
        if bad:
            out.append(f"The {where} talks about how you worked (\"" + "\", \"".join(dict.fromkeys(bad[:4]))
                       + "\"), not about what the user asked for. Say what changed for the user, in the user's words; "
                       "commits, branches, test counts and ports go in Full.")
    expl = card.get("explained")
    if isinstance(expl, str):
        bad = [m.group(0) for m in _DEV_PLAIN.finditer(expl) if not _his_term(m.group(0), his)]
        if bad:
            out.append("Plain words is for someone lost, and it uses insider terms (\""
                       + "\", \"".join(dict.fromkeys(bad[:4])) + "\"). Say what they mean for the user instead; "
                       "the exact names belong in Full.")
    ans = card.get("answer") if isinstance(card.get("answer"), str) else ""
    head = card.get("headline") if isinstance(card.get("headline"), str) else ""
    hk = [m.group(0).lower() for m in _HOUSEKEEPING.finditer(ans + " " + head)]
    if len(set(hk)) >= 2 and not any(_roots(w) & his for w in hk):
        out.append("The headline and Short are about your own housekeeping (\"" + "\", \"".join(dict.fromkeys(hk[:4]))
                   + "\"), which the user never asked about. Report where the user's task stands; housekeeping "
                   "goes in Full.")

    # 2b. "Also found" is for something outside his ask. Something in his own
    # task that stopped working (a filter gone since the lists moved) is damage
    # to fix, not a finding to hand him.
    f = card.get("finding") if isinstance(card.get("finding"), dict) else {}
    ftext = " ".join(str(f.get(k) or "") for k in ("what", "risk", "answer"))
    if ftext.strip() and _REGRESSION.search(ftext):
        task = _stem(_words(" ".join(facts.requests + ([facts.last_user] if facts.last_user else [])
                                     + facts.history[-12:] + [str(zoom.get("big") or ""), str(zoom.get("task") or "")])))
        shared = sorted(_stem(_words(ftext)) & task)
        if len(shared) >= 2:
            out.append("The \"Also found\" describes something in the user's own task that stopped working (\""
                       + _short(str(f.get("what") or ""), 100) + "\"). That is not something outside the ask: it is "
                       "damage to fix before you call the work done. Fix it now; if only the user can unblock it, end on "
                       "needs_you or blocked and say what stops you.")

    # 3. A redirect is answered whole, and against the task he gave you.
    last = facts.last_user or ""
    if last and len(last.split()) <= 40 and _REDIRECT.search(last):
        asks = [a.get("ask") for a in (card.get("asks") or []) if isinstance(a, dict) and isinstance(a.get("ask"), str)]
        lw = _words(last)
        need = min(8, max(2, int(len(lw) * 0.6)))
        whole = any(lw and len(lw & _words(a)) >= need for a in asks)
        if not whole:
            out.append(f"The user redirected you (\"{_short(last, 120)}\"). Put the user's WHOLE message in \"asks\" "
                       "with its state, not only the part that is easiest to do, and act on all of it.")
        if facts.first_ask:
            fw = _stem(_words(facts.first_ask))
            said = _stem(_words(" ".join(str(card.get(k) or "") for k in ("headline", "answer", "explained", "context"))))
            need = 1 if len(fw) <= 3 else 2
            if fw and len(fw & said) < need:
                out.append(f"The user is asking you back to the task the user gave this session: \"{_short(facts.first_ask, 140)}\". "
                           "Say where THAT task stands (done, not done and why, what is left) in the headline or "
                           "Short, and go back to it.")
    return out


# Work left for him in any tab ("`git worktree prune` clears it"), and leaving
# your own processes or copies behind on a Done card.
_CHORE_ANYWHERE = re.compile(
    r"\b(?:you\s+(?:can|could|may|might|should|need\s+to|'ll\s+need\s+to|will\s+need\s+to)|please)\s+run\b"
    r"|`[^`\n]{3,100}`\s+(?:clears|cleans|fixes|removes|resets|frees)\s+(?:it|them|that|this|those)\b"
    r"|\brun\s+`[^`\n]{3,100}`\s+(?:yourself|to\s+(?:clear|clean|fix|remove|reset))", re.I)
_LEFT_BEHIND = re.compile(
    r"\bI\s+(?:left|have\s+left|'ve\s+left)\b[^.\n]{0,80}\b(?:running|registered|in\s+place|behind|open|up)\b"
    r"|\b(?:my|the)\s+(?:test\s+)?(?:server|checkout|worktree|watcher|background\s+job)s?\s+(?:is|are)\s+still\s+(?:running|up|registered)\b",
    re.I)
_TAB_FIELDS = ("headline", "context", "answer", "explained", "full_answer")


def chore_problems(card: dict) -> list:
    out = []
    needs = card.get("needs") if isinstance(card.get("needs"), dict) else {}
    texts = [(k, card.get(k)) for k in _TAB_FIELDS] + [("needs.next", needs.get("next")), ("needs.why", needs.get("why"))]
    from engine import handoff_rules  # local: handoff_rules imports this module
    for where, v in texts:
        if not isinstance(v, str):
            continue
        for m in _CHORE_ANYWHERE.finditer(v):
            # A phrase quoted to talk about it ("you can run…" is refused)
            # is not an order to him.
            if m.start() > 0 and v[m.start() - 1] in "\"'“‘":
                continue
            around = v[max(0, m.start() - 80): m.end() + 80]
            if handoff_rules._HUMAN_ONLY.search(around):
                continue
            out.append(f"{where} leaves the user a job you can do yourself (\"{_short(m.group(0), 70)}\"). "
                       "Do it, then say it is done.")
            break
    if card.get("type") == "done":
        for where, v in texts:
            if isinstance(v, str):
                m = _LEFT_BEHIND.search(v)
                if m:
                    out.append(f"A Done card with your own things left behind (\"{_short(m.group(0), 70)}\" in "
                               f"{where}). Stop your own servers, background jobs and spare copies first, "
                               "then report it done.")
                    break
    return out


# ── One version of a matter of taste ─────────────────────────────────────
# Subjective design choices should come back as a range of variants.  A Done card
# answering an open-ended taste ask ("redesign the header", "make it look
# cleaner", "better wording for the banner") with ONE version is sent back
# once to show a range of variants instead.  A rough edge, not an unusable
# card: it counts toward MAX_SENDBACKS, so it is a nudge, never a trap.
# Not fired when he spelled the result out (quotes, a colour code, a size,
# "rename X to"), picked or handed the pick over, or the card says why one
# version fits ("One version because …").
_OPEN_TASTE = re.compile(
    r"\b(?:re-?design|re-?style|re-?think|re-?skin|revamp|overhaul|spruce\s+up|"
    r"polish(?:\s+up)?\s+(?:the\s+|its\s+|this\s+)?(?:look|ui|design|layout|styl\w*|visuals?|page|screen|card)|"
    r"make\s+(?:it|this|that|the\s+\w+(?:\s+\w+)?)\s+(?:look\s+)?(?:better|nicer|cleaner|prettier|sleeker|"
    r"more\s+(?:modern|polished|elegant|readable|friendly|professional|subtle|minimal|premium)|pop|less\s+(?:noisy|busy|cluttered|ugly|heavy))|"
    r"(?:improve|rework|refresh|modernize|modernise|clean\s+up|tidy\s+up)\s+(?:the\s+|its\s+|this\s+|how\s+)?"
    r"(?:\w+\s+)?(?:look|looks|ui|design|layout|styl\w*|visuals?|appearance|wording|copy|tone|typography|spacing)|"
    r"(?:looks?|feels?)\s+(?:bad|ugly|dated|cluttered|busy|noisy|heavy|cheap|bland|meh)|"
    r"(?:bad|ugly|weak)\s+(?:design|visuals?|layout|look)|(?:way\s+)?too\s+(?:text[- ]heavy|busy|cluttered|noisy|plain|bland|dense)|"
    r"find\s+(?:a\s+)?(?:better|nicer|new)\s+(?:word|name|label|title|colou?r|icon|phrase)|"
    r"(?:colou?rs?|fonts?|icons?|style)\s+(?:do(?:es)?\s*n'?o?t|do(?:es)?\s+not)\s+(?:really\s+)?(?:match|fit|work|go)|"
    r"(?:new|better|nicer|fresh)\s+(?:design|look|layout|logo|icon|style|theme|name|wording|copy|tagline|headline)s?|"
    r"design\s+(?:a|an|the|some|me\s+a)\s+\w+|come\s+up\s+with\s+(?:a\s+)?(?:design|look|layout|name|logo|icon|style)|"
    r"punchier|catchier)\b", re.I)
# He said what the result is, so there is nothing to range over.
_SPELLED_OUT = re.compile(
    r"[\"“”'‘’][^\"“”'‘’]{2,}[\"“”'‘’]|#[0-9a-f]{3,8}\b|\b\d+\s*(?:px|pt|rem|em|%)|"
    r"\b(?:rename|retitle|relabel)\b.{0,60}\bto\b|\bexactly\b|"
    # ...or the direction to take: "you could just make that the chair".
    r"\byou\s+could\s+just\b|\bjust\s+(?:make|use|put|move|change|turn)\b|\binstead\s+of\b", re.I)
# He picked a variant, or handed the pick over.
_TASTE_PICKED = re.compile(
    r"^\s*(?:go\s+with|use|pick|build|ship|keep|i\s+like|let'?s\s+(?:do|go)|do\s+the)\b|"
    r"\b(?:your\s+call|you\s+(?:pick|choose|decide)|just\s+(?:pick|do|make)\s+(?:one|it)|"
    r"no\s+(?:options|variants|mockups)|don'?t\s+(?:give|show)\s+me\s+(?:options|variants)|one\s+version)\b", re.I)
_ONE_VERSION_WHY = re.compile(r"\b(?:one|single)\s+version\s+because\b", re.I)


def one_version_problems(card: dict, facts: TurnFacts) -> list:
    if card.get("type") != "done":
        return []
    said = facts.last_user or ""
    m = _OPEN_TASTE.search(said)
    if not m or _SPELLED_OUT.search(said) or _TASTE_PICKED.search(said):
        return []
    if any(isinstance(card.get(k), str) and _ONE_VERSION_WHY.search(card[k])
           for k in ("answer", "explained", "full_answer", "context")):
        return []
    from engine import handoff_rules  # local: handoff_rules imports this module
    if handoff_rules.shows_variants(card):
        return []
    validate = card.get("validate") if isinstance(card.get("validate"), dict) else {}
    if len(handoff_rules._variant_keys(handoff_rules._s(validate.get("url")))) >= 2:
        return []
    return [f"The user asked for a matter of taste (\"{_short(m.group(0), 60)}\") and this Done card shows one "
            "version. Lean toward variants: build 3 or 4 that span a real range, from close to how it is "
            "now to clearly bolder, each a different idea, on a scratch page, and end on a Decide card "
            "with one reply per variant. If one version truly fits (the user spelled it out, or it is not a "
            "matter of taste), keep the Done and say so in Full, starting \"One version because\"."]


# A round of variants that comes back with at most ONE variant new or
# changed (the rest the same as last time) is usually the session patching
# one detail instead of doing the work the user's reply asked for: the user
# then repeats the same feedback round after round.  It is judged by what
# changed, never by how the user worded the reply: sometimes the same set is
# right (a page that would not load, a question before the pick), so the
# session may keep it by giving its reason in the card's "same_set_because"
# field.  The user does not want to read it: the summary never draws that
# field; it stays in the transcript for debugging the rule later.
# A variant is identified by its reply label.
_SAME_SET_MIN_WORDS = 5


def _variant_labels(card) -> list:
    needs = card.get("needs") if isinstance(card, dict) and isinstance(card.get("needs"), dict) else {}
    return [_norm_said(r.get("label")).rstrip(".!") for r in needs.get("replies") or []
            if isinstance(r, dict) and isinstance(r.get("label"), str) and r.get("label").strip()]


def refine_variants_problems(card: dict, facts: TurnFacts) -> list:
    prev = getattr(facts, "prev_card", None)
    if not isinstance(prev, dict) or not isinstance(card, dict) or getattr(facts, "woken_by", ""):
        return []
    if (prev.get("needs") or {}).get("kind") != "decision" or (card.get("needs") or {}).get("kind") != "decision":
        return []
    old, new = _variant_labels(prev), _variant_labels(card)
    if len(old) < 2 or len(new) < 2:
        return []
    kept = [l for l in new if l in old]
    fresh = [l for l in new if l not in old]
    if len(kept) < 2 or len(fresh) > 1:
        return []
    why = card.get("same_set_because")
    if isinstance(why, str) and len(_WORD.findall(why.lower())) >= _SAME_SET_MIN_WORDS:
        return []
    said = _short(facts.last_user or "", 110)
    what = (f"only \"{fresh[0]}\" is new" if fresh else "none of them is new")
    return [f"This card brings back the last round of variants with at most one changed: {what}, and "
            f"{len(kept)} came back as they were ({', '.join(chr(34) + l + chr(34) for l in kept[:4])}). That "
            "usually means patching one thing instead of doing what the user's reply asked"
            + (f" (\"{said}\")" if said else "") + ". Reread the reply. If it gave feedback, the old set is "
            "finished: keep what the user did not object to and make 3 or 4 NEW variants of exactly the part "
            "the user objected to, with new labels naming that difference. If the same set truly is right "
            "(the page would not load, the user asked a question and has not picked), keep it and give the real "
            "reason, at least five words, in a top-level card field \"same_set_because\". It is not shown to "
            "the user (do not repeat it in the card's text); it is kept for debugging."]


# Variants answered with a direction of the user's own ("how about we make
# the ring the button", "what if it were a list") instead of a pick: the
# direction is set, the look is not, so the next round is variants of that
# direction.  Building one version and ending on Done drops the variant flow
# exactly when the user is steering it.  Judged by the shape of the exchange
# (the last card offered design variants, the user's reply picked none of
# them, and this Done reports work on the same topic), not by a list of
# words.  A pick, a go-ahead, a hand-over or a drop exempts it, as does a
# result the user spelled out, a removal or reuse (_NO_LOOK_LEFT), or "One
# version because" in the card.
_DIRECTION_ONLY = re.compile(
    r"^\W*(?:we\s+could\s+(?:try|do|use)|let'?s\s+(?:try|use)|how\s+about|what\s+about)\b"
    r"|[.!]\s*(?:how|what)\s+about\b", re.I)
# A direction that leaves no look to choose: taking something away ("why
# have the button as well as the tap") or reusing what already exists ("the
# same panel as the questions").  One version is the answer there.
_NO_LOOK_LEFT = re.compile(
    r"\b(?:remove|delete|get\s+rid\s+of|take\s+out|no\s+need\s+for|in\s+addition\s+to|as\s+well\s+as|"
    r"redundant|duplicat\w*)\b"
    r"|\bthe\s+same\s+(?:[\w-]+\s+){0,3}as\b|\bjust\s+like\s+(?:the|our|its)\b", re.I)


def _offered_design_variants(card: dict) -> bool:
    needs = card.get("needs") if isinstance(card.get("needs"), dict) else {}
    if needs.get("kind") != "decision":
        return False
    rs = [r for r in needs.get("replies") or [] if isinstance(r, dict)]
    if len(rs) < 2:
        return False
    from engine import handoff_rules  # local: handoff_rules imports this module
    return bool(handoff_rules.shows_variants(card)) or \
        sum(1 for r in rs if any(isinstance(s, dict) and s.get("url") for s in r.get("screens") or [])) >= 2


def direction_variants_problems(card: dict, facts: TurnFacts) -> list:
    prev = getattr(facts, "prev_card", None)
    if card.get("type") != "done" or not isinstance(prev, dict) or getattr(facts, "woken_by", ""):
        return []
    said = (facts.last_user or "").strip()
    if not said or said.startswith(("Wrong kind of card:", "Flagged summary:", "My answers to the", "My review of the")):
        return []
    if not _offered_design_variants(prev):
        return []
    if answers_choice(prev, said) or _go_ahead(said) or _SPELLED_OUT.search(said) or _TASTE_PICKED.search(said) \
            or _NO_LOOK_LEFT.search(said):
        return []
    # A drop or a hand-over closes the round; "how about X" alone is the
    # user's direction, which is exactly the case this check is for.
    if _RELEASES.search(_DIRECTION_ONLY.sub(" ", said)):
        return []
    if any(isinstance(card.get(k), str) and _ONE_VERSION_WHY.search(card[k])
           for k in ("answer", "explained", "full_answer", "context")):
        return []
    from engine import handoff_rules  # local: handoff_rules imports this module
    if handoff_rules.shows_variants(card):
        return []
    topic = _stem(_words(_choice_words(prev)))
    work = " ".join(x for x in (card.get("title"), card.get("headline"), card.get("what_was_done"))
                    if isinstance(x, str))
    if len(topic & _stem(_words(work))) < 2:
        return []
    labels = [r.get("label") for r in (prev.get("needs") or {}).get("replies") or []
              if isinstance(r, dict) and isinstance(r.get("label"), str)]
    return [f"The last card offered design variants ({', '.join(labels[:4])}), and the user answered with a "
            f"direction of their own instead of a pick (\"{_short(said, 110)}\"). This Done builds ONE version of "
            "it. The direction is set, how it looks is not: build 3 or 4 variants of that direction on a scratch "
            "page (from the plainest take to a clearly bolder one), and end on a Decide card with one reply per "
            "variant. If the user truly spelled the result out, keep the Done and say so in Full, starting "
            "\"One version because\"."]


# A design choice about an app that exists and runs (another project's own
# product, which the session has been driving on this machine) is shown with
# variants built IN that app: its own components, styles and data, on its live
# pages (through its design-trial machinery when it has one), or pictures of
# them.  A scratch page here that redraws the product by hand in its own HTML
# and CSS is an imitation: it judges a picture of an idea, not the product, and
# the pick then has to be rebuilt and judged again.  "The demo data is thin" is
# not a reason: seed the dev copy.  A scratch page stays right for VibeNode
# itself (its scratch pages load the real stylesheet) and for things with no
# app (a deck, an image, copy), and a page that frames the real app (an
# iframe, a picture of it, a page on its port) is the real product.
_LOCAL_PORT = re.compile(r"(?:127\.0\.0\.1|localhost|0\.0\.0\.0|\[::1\]):(\d{2,5})\b", re.I)
# Words naming a part of a product's screen that the general visual-choice
# pattern leaves out (it serves other checks, so it is not widened here).
_SCREEN_WORDS = re.compile(r"\b(?:re-?design(?:s|ed|ing)?|windows?|pages?|panels?|views?|tabs?|cards?|forms?|"
                           r"home\s*page|shows?|shown|showing|appears?|reads?\s+as)\b", re.I)
_PRODUCT_DRAWN = re.compile(r"<(?:iframe|img|video|object|embed)\b", re.I)


def _is_vibenode_folder(cwd: str) -> bool:
    from pathlib import Path
    try:
        return (Path(cwd) / "src" / "engine" / "handoff_rules.py").is_file()
    except (OSError, ValueError):
        return False


def _app_ports_used(facts: TurnFacts) -> list:
    """Local ports other than VibeNode's that this session's tool calls reached."""
    from engine import handoff_rules
    own = {handoff_rules._own_port(), "5050", "5051"}
    ports = []
    for a in getattr(facts, "actions", None) or ():
        for txt in (getattr(a, "detail", "") or "", (getattr(a, "output", "") or "")[:20000]):
            for p in _LOCAL_PORT.findall(txt):
                if p not in own and p not in ports:
                    ports.append(p)
    return ports


_NOT_APP_DIRS = {"node_modules", "venv", "cn_venv", "env", "build", "dist", "site-packages"}


def _has_front_end(cwd: str) -> bool:
    """The project folder holds a web app's front end of its own."""
    from pathlib import Path
    try:
        level = [Path(cwd)]
        for _ in range(3):   # the folder, its children and grandchildren
            if any((d / "package.json").is_file() for d in level):
                return True
            level = [c for d in level for c in sorted(d.iterdir())[:200]
                     if c.is_dir() and not c.name.startswith((".", "_")) and c.name not in _NOT_APP_DIRS]
        return False
    except (OSError, ValueError):
        return False


def _hand_drawn_variants(text: str, keys: list) -> list:
    """The variant keys whose section of a scratch page shows no part of a real
    app: no frame, picture or video, and no address on a local app's port."""
    from engine import handoff_rules
    own = {handoff_rules._own_port(), "5050", "5051"}
    out = []
    for k in keys:
        sec = handoff_rules._section_html(text, k)
        if not sec:
            continue
        if _PRODUCT_DRAWN.search(sec) or any(p not in own for p in _LOCAL_PORT.findall(sec)):
            continue
        out.append(k)
    return out


def real_product_problems(card: dict, facts: TurnFacts) -> list:
    needs = card.get("needs") if isinstance(card.get("needs"), dict) else {}
    if needs.get("kind") != "decision":
        return []
    cwd = getattr(facts, "cwd", "") or ""
    if not cwd or _is_vibenode_folder(cwd):
        return []
    from engine import handoff_rules
    pages = []
    for r in needs.get("replies") or []:
        for sc in (r.get("screens") or []) if isinstance(r, dict) else []:
            u = sc.get("url") if isinstance(sc, dict) else ""
            if isinstance(u, str) and handoff_rules._MOCKUP_PAGE.match(u):
                page = re.sub(r"[?#].*$", "", u)
                if page not in pages:
                    pages.append(page)
    if not pages:
        return []
    naming = [card.get("title"), card.get("headline"), needs.get("ask")]
    naming += [r.get("label") for r in needs.get("replies") or [] if isinstance(r, dict)]
    said = " \n ".join(x for x in naming if isinstance(x, str))
    if not (handoff_rules._VISUAL_CHOICE.search(said) or _SCREEN_WORDS.search(said)):
        return []
    ports = _app_ports_used(facts)
    if not ports and not _has_front_end(cwd):
        return []
    drawn = []
    for page in pages:
        try:
            f = (handoff_rules._SCRATCH_DIR / page.rsplit("/", 1)[-1]).resolve()
            if f.parent != handoff_rules._SCRATCH_DIR.resolve() or not f.is_file():
                continue
            text = f.read_text(encoding="utf-8", errors="replace")[:600_000]
        except OSError:
            continue
        keys = [k for k in dict.fromkeys(m.strip() for m in handoff_rules._OPTION_ATTR.findall(text))
                if k.lower() != "now"]
        if len(keys) < 2:
            continue
        bad = _hand_drawn_variants(text, keys)
        if len(bad) * 2 >= len(keys):
            drawn.append((page.rsplit("/", 1)[-1], bad))
    if not drawn:
        return []
    page, bad = drawn[0]
    return [f"These variants are drawn by hand on a scratch page ({page}: {', '.join(bad[:4])} show no part of the "
            f"real app), but this session works on a project with an app of its own"
            + (f" (running on this machine, port {', '.join(ports[:3])})" if ports else "") + ". A design choice about that app is shown with real product variants: build "
            "each one IN the app, from its own components, styles and data (through the project's design-trial "
            "way of showing options when it has one), and give each reply \"screens\" on the app's live page "
            "(\"http://127.0.0.1:<port>/...\") with its pictures in \"image\", or frame the live app or its "
            "screenshots on the scratch page. Too little data to show it is not a reason to imitate it: add "
            "realistic data to the dev copy first."]


# Variants of a screen he showed.  When the user's request in this task came
# with a screenshot, he pointed at a real screen: the variants are that
# screen, changed.  A scratch page that redraws an imitation of it (a fake
# phone, a stand-in header, the parts it remembered) shows something he never
# looked at, so the pick is about a copy, not his screen.  This holds for
# VibeNode's own screens too (real_product_problems covers only other
# projects): frame the real page (an iframe of the app with the variant
# applied) or build the variant on a screenshot of it.  A screenshot of
# something that is not a screen (a logo, a photo) is the honest exception:
# "Drawn by hand because …" in Full says so.
_SCREENSHOT_SENT = re.compile(r"(?m)^\s*Image:\s*\S+\.(?:png|jpe?g|gif|webp|heic)\s*$", re.I)
# A page whose sections are built by script shows the real thing when it
# frames a page or shows a picture anywhere, in markup or from its script.
_PAGE_SHOWS_PRODUCT = re.compile(r"<(?:iframe|img|video|object|embed)\b|createElement\(\s*['\"](?:iframe|img|video)['\"]", re.I)
_STYLE_SCRIPT = re.compile(r"<(style|script)\b.*?</\1\s*>", re.I | re.S)
_DRAWN_BECAUSE = re.compile(r"\bdrawn\s+by\s+hand\s+because\b", re.I)


def _mockup_pages(needs: dict) -> list:
    from engine import handoff_rules
    pages = []
    urls = [sc.get("url") for r in needs.get("replies") or [] if isinstance(r, dict)
            for sc in (r.get("screens") or []) if isinstance(sc, dict)]
    urls += [it.get("url") for it in needs.get("look") or [] if isinstance(it, dict)]
    for u in urls:
        if isinstance(u, str) and handoff_rules._MOCKUP_PAGE.match(u):
            page = re.sub(r"[?#].*$", "", u)
            if page not in pages:
                pages.append(page)
    return pages


def screenshot_variants_problems(card: dict, facts: TurnFacts) -> list:
    needs = card.get("needs") if isinstance(card.get("needs"), dict) else {}
    if needs.get("kind") != "decision":
        return []
    if not any(_SCREENSHOT_SENT.search(r or "") for r in getattr(facts, "requests", None) or ()):
        return []
    if _DRAWN_BECAUSE.search(card.get("full_answer") if isinstance(card.get("full_answer"), str) else ""):
        return []
    from engine import handoff_rules
    for page in _mockup_pages(needs):
        try:
            f = (handoff_rules._SCRATCH_DIR / page.rsplit("/", 1)[-1]).resolve()
            if f.parent != handoff_rules._SCRATCH_DIR.resolve() or not f.is_file():
                continue
            text = f.read_text(encoding="utf-8", errors="replace")[:600_000]
        except OSError:
            continue
        keys = [k for k in dict.fromkeys(m.strip() for m in handoff_rules._OPTION_ATTR.findall(text))
                if k.lower() != "now"]
        if len(keys) < 2:
            continue
        # One shared live copy of the app with each option applied inside it
        # IS the real screen, changed: the sections are only the popup's keys.
        if handoff_rules._APP_FRAME.search(text) and handoff_rules._one_kept_frame(text):
            continue
        # Sections are read from the markup only: a style rule or a script
        # naming a key is not a section of the page.
        markup = _STYLE_SCRIPT.sub("", text)
        if any(handoff_rules._section_html(markup, k) for k in keys):
            bad = _hand_drawn_variants(markup, keys)
        else:   # the sections are built by the page's script: judge the page whole
            bad = [] if _PAGE_SHOWS_PRODUCT.search(text) else keys
        if len(bad) * 2 >= len(keys):
            return [f"The user sent a screenshot of the screen they mean, but these variants are redrawn by hand "
                    f"({page.rsplit('/', 1)[-1]}: {', '.join(bad[:4])} show no part of the real screen): the user would be "
                    "picking between imitations of a screen, not that screen. Show each variant ON that real screen: "
                    "frame the real page in each section (an iframe of the app's own page with the variant applied, "
                    "by a query or an injected style or script), or build it over a screenshot of that screen. Keep "
                    "everything the screenshot shows. If the picture is not of a screen, say \"Drawn by hand "
                    "because …\" in Full."]
    return []


# An answer card after work.  An "explain" card draws no Validate row and no
# page to try: it is for answering a question.  When the user's latest
# message gave an order (a redirect, "do that", a complaint to act on) and
# the turn then changed files, the user has work to look at, and an answer
# card hides it.  Changing files is read from the turn's own tool calls:
# Edit / Write tools, or a shell command that writes into a file outside the
# temp folder (sed -i, a Python write, a redirect, a copy, a restore).
_EDIT_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})


# A page the user is asked to look at or try, served by a copy of an app the
# session started itself (an app server it launched on a port, or an address
# it published on the private network for that server), that fails when it is
# loaded: its main page or the page's own calls come back with server errors.
# A copy started in a fresh folder often has an empty database of its own; it
# can still draw the page, so a screenshot or a "200" from curl looks fine,
# but the page's own calls fail, and in the user's browser (which sends the
# host's sign-in cookies on every port) the page itself errors.  Copies that
# load clean pass: starting a worktree copy for review is normal.  The stop
# loads the page itself (handoff_rules.page_errors), at most a few per card.
# VIBENODE_LINK_CHECK=0 turns the loading off (the suite).
_APP_SERVER = re.compile(
    r"\b(?:runserver|uvicorn|gunicorn|daphne|hypercorn|flask\s+run|rails\s+s(?:erver)?|php\s+artisan\s+serve"
    r"|(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?(?:dev|start|serve|preview)|vite(?:\s+(?:dev|preview))?|next\s+(?:dev|start))\b",
    re.I)
_SERVER_PORT = re.compile(
    r"(?:127\.0\.0\.1|localhost|0\.0\.0\.0|\[::1\]):(\d{2,5})\b|--port[=\s]+(\d{2,5})\b|\s-p\s+(\d{2,5})\b"
    r"|\bPORT=(\d{2,5})\b", re.I)
_PUBLISH = re.compile(
    r"\btailscale\s+(?:serve|funnel)\b[^;&|\n]*?--(?:https?|tcp|tls-terminated-tcp)[=\s]+(\d{2,5})\b"
    r"(?:[^;&|\n]*?(?:127\.0\.0\.1|localhost|\[::1\])?:(\d{2,5})\b)?", re.I)
_SESSION_PAGE = re.compile(r"^https?://(localhost|127\.0\.0\.1|\[::1\]|[\w-]+(?:\.[\w-]+)*\.ts\.net):(\d{2,5})(?:[/?#]|$)", re.I)
_FRESH_COPY_MAX_LOADS = 3


def _copies_started(facts: TurnFacts) -> dict:
    """{port: command} for app servers this session started and addresses it
    published for them on the private network."""
    started, published = {}, []
    for a in getattr(facts, "actions", None) or ():
        if getattr(a, "tool", "") != "Bash":
            continue
        cmd = getattr(a, "detail", "") or ""
        for part in re.split(r"(?:&&|\|\||;|\n|(?<![>&])&(?!&))", cmd):
            if _APP_SERVER.search(part):
                for m in _SERVER_PORT.finditer(part):
                    p = next(g for g in m.groups() if g)
                    started.setdefault(p, _short(part.strip(), 90))
            for m in _PUBLISH.finditer(part):
                published.append((m.group(1), m.group(2), _short(part.strip(), 90)))
    for front, back, cmd in published:
        if back is None or back in started:
            started.setdefault(front, cmd)
    return started


def _fresh_copy_pages(card: dict, facts: TurnFacts) -> list:
    """(where, url, command) for pages the card opens on a copy this session started."""
    import urllib.parse
    from engine import handoff_rules
    started = _copies_started(facts)
    if not started:
        return []
    own = {handoff_rules._own_port(), "5050", "5051"}
    out, seen = [], set()
    for where, url in handoff_rules._pages_opened(card):
        m0 = re.search(r"/api/preview/proxy\?(?:.*&)?u=([^&#]+)", url)
        if m0:
            url = urllib.parse.unquote(m0.group(1))
        for target in handoff_rules._framed_addresses(url) or [url]:
            m = _SESSION_PAGE.match(_s_e(target))
            if m and m.group(2) not in own and m.group(2) in started and target not in seen:
                seen.add(target)
                out.append((where, target, started[m.group(2)]))
    return out


def fresh_copy_problems(card: dict, facts: TurnFacts) -> list:
    import os
    if os.environ.get("VIBENODE_LINK_CHECK") == "0":
        return []
    from engine import handoff_rules
    for where, url, cmd in _fresh_copy_pages(card, facts)[:_FRESH_COPY_MAX_LOADS]:
        errors = handoff_rules.page_errors(url)
        if errors:
            return [f"{where} ({url}) is served by a copy of the app you started yourself (\"{cmd}\"), and "
                    f"loading it runs into server errors: {_short(errors, 160)}. A copy started on its own "
                    "usually has its own, often empty, database: it can still draw the page, so a "
                    "screenshot or a \"200\" looks fine, but the page's own calls fail, and in the user's "
                    "browser, which sends that host's sign-in cookies on every port, the page itself errors. "
                    "A check in a fresh headless browser sends no cookies, so it never sees that. Fix the "
                    "copy (give it the data and settings of the copy the user uses, then load the page "
                    "again and read your server's log for errors), or bring the change to the copy and "
                    "address the user already uses and link that."]
    return []


_SHELL_WRITE = re.compile(
    r"\bsed\s+-i\b|\bopen\([^)]*,\s*['\"][wa]b?['\"]|\.write_text\(|\.write\("
    r"|(?<![<>&\d=-])>{1,2}\s*(?!/dev/null|/tmp/|&)['\"]?[\w~./-]+\.\w+"
    r"|\bcp\s+[^\n;&|]*\s(?!/tmp/)[\w~./-]+\.(?!(?:png|jpe?g|gif|webp|svg)\b)\w+\s*(?:$|[;&|])"
    r"|\bgit\s+(?:checkout\s+--(?=\s)|restore\b)|\bpatch\b\s+-p", re.M)
_TEMP_ONLY = re.compile(r"^\s*cd\s+/tmp\b[^\n;&]*(?:&&|;)", re.I)
# A lead-in statement followed by "but how does X ...": still a question.
_ASKS_MIDWAY = re.compile(r"\b(?:but|so|and|ok(?:ay)?)\s+(?:why|how|what|where|when|which|who)\s+(?:is|are|was|were|do|does|did|am|can|would|should|has|have)\b", re.I)
_REDO_PREFIX = re.compile(r"^\W*(?:Wrong kind of card|Flagged summary)\s*:", re.I)
_DRAFT_FILE = re.compile(r"handoff-card\.json|vibenode-smart-termination", re.I)


def _changed_files(a) -> bool:
    detail = getattr(a, "detail", "") or ""
    if _DRAFT_FILE.search(detail):
        return False
    if a.tool in _EDIT_TOOLS:
        # Both forms a reader has given an edit's target: the bare path, and
        # the older "file_path: <path>".
        return not re.match(r"\s*(?:(?:file_path|notebook_path):\s*)?/tmp/", detail)
    if a.tool == "Bash":
        if _TEMP_ONLY.match(detail) and "cd /home" not in detail and "cd ~" not in detail:
            return False
        return bool(_SHELL_WRITE.search(detail))
    return False


def answer_after_work_problems(card: dict, facts: TurnFacts) -> list:
    if card.get("type") != "explain" or facts.turn_actions is None:
        return []
    last = facts.last_user or ""
    if not last.strip() or is_question(last) or _ASKS_MIDWAY.search(last) or _REDO_PREFIX.match(last):
        return []
    if not any(_changed_files(a) for a in facts.turn_actions if a.returned and a.ok):
        return []
    return [f"The user's last message (\"{_short(last, 100)}\") gave an order, not a question, and this turn "
            "changed things, but you ended on an answer card, which has no Validate row and nothing to try. "
            "End on the card that work calls for: \"done\" with \"validate\" (how the user sees it work, and the "
            "page to try it on) and links to the work, or \"needs_you\" if a choice blocks it. Answers to an "
            "earlier question go in \"answer\" on that card."]


# ── Handing the user the job ─────────────────────────────────────────────
# A session that cannot see an easy way hands the owner click-steps, offers
# him choices that cost him money, hands or screen time, brings back a route
# he refused, or leaves its own window open on his screen.  Four checks, all
# kept going back past the polish tries (``locked_handover_problems``):
#   1. attempts are real: a To do or Blocked card that lists what it tried
#      must have run at least MIN_TRIED real attempts this turn, and looking
#      for a tool is not an attempt;
#   2. his refusals stick: what he forbade in this task (taking over his
#      screen, spending money, the store, doing it himself) may not come back
#      in a choice, a step or the next line;
#   3. "you do it" locks hand-offs: once he says so in this task, a choice
#      that puts the work on him is refused;
#   4. nothing of the session's is left open on his screen for him.

# Tried entries that are only looking around, not an attempt at the job.
_TOOL_HUNT = re.compile(
    r"\b(?:look(?:ed)?|search(?:ed)?|check(?:ed)?)\s+(?:through\s+|for\s+|in\s+)?(?:my|this\s+session'?s|the|a|for\s+a)\s+tools?\b"
    r"|\ba\s+tool\s+(?:to|that|for)\b|\bno\s+(?:such\s+)?tools?\b|\bnone\s+(?:here|available|found)\b"
    r"|\btool\s*search\b", re.I)
_POLICY_REFUSAL = re.compile(r"Blocked by the .{0,40}policy|permission policy|denied by (?:the )?(?:user|policy)"
                             r"|safety block|refused by (?:the )?(?:session )?safety", re.I)
_LOOK_ONLY = frozenset({"Read", "Grep", "Glob", "ToolSearch", "TodoWrite", "Skill", "LS"})


def _real_attempts(facts: TurnFacts) -> list:
    return [a for a in (facts.turn_actions or []) if a.tool and a.tool not in _LOOK_ONLY
            and not _SUMMARY_WORK.search(a.detail or "")]


def _gives_up(card: dict) -> bool:
    needs = card.get("needs") if isinstance(card.get("needs"), dict) else {}
    return card.get("type") == "blocked" or (card.get("type") == "needs_you" and needs.get("kind") == "action")


def attempt_problems(card: dict, facts: TurnFacts) -> list:
    if not _gives_up(card):
        return []
    from engine import handoff_rules  # local: handoff_rules imports this module
    needs = card.get("needs") if isinstance(card.get("needs"), dict) else {}
    tried_items = handoff_rules._items(needs.get("tried")) + handoff_rules._items(card.get("tried"))
    if not tried_items and not handoff_rules._s(needs.get("only_you")) and card.get("type") != "blocked":
        return []   # a plain sign-in or code request: nothing was tried, nothing is claimed
    out = []
    hunts = []
    for it in tried_items:
        txt = (handoff_rules._s(it.get("what")) + " " + handoff_rules._s(it.get("result"))) if isinstance(it, dict) \
            else handoff_rules._s(it)
        if _TOOL_HUNT.search(txt):
            hunts.append(txt.strip())
    if hunts:
        out.append(f"\"tried\" lists looking for a tool as an attempt (\"{_short(hunts[0], 70)}\"). Not having a "
                   "ready-made tool is where the work starts: write a script, use the program's own files, "
                   "settings, command line or API, or a headless browser, and list those real attempts.")
    if facts.turn_actions is not None and facts.complete:
        from engine.handoff_rules import MIN_TRIED
        real = _real_attempts(facts)
        # A Blocked card stopped by a safety rule on the action itself is a
        # real wall, not a reason to keep probing around the rule.
        policy = card.get("type") == "blocked" and (
            any(_POLICY_REFUSAL.search(a.output or "") for a in real)
            or any(_POLICY_REFUSAL.search(handoff_rules._s(card.get(k))) for k in ("headline", "answer", "context")))
        if len(real) < MIN_TRIED and not policy:
            out.append(f"This card hands the job back after {len(real)} real attempt"
                       f"{'' if len(real) == 1 else 's'} this turn (reading, searching and looking for tools do not "
                       f"count). Try at least {MIN_TRIED} different ways that need no hands and no screen from the "
                       "user, and do the work if one of them works.")
    return out


# What he forbids, and what in a card brings it back.  Each entry: a name, his
# words that forbid it, his words that lift it again, and card text that
# proposes it.  Only proposals are read (choices, steps, the ask and the next
# line), never the card's account of what it avoided.
_REFUSALS = (
    ("taking over the user's screen",
     re.compile(r"\b(?:stop|don'?t|do\s+not|never|no|without)\b[^.!?\n]{0,40}\b(?:tak\w*\s+over|touch\w*|driv\w*|"
                r"us\w*|control\w*|mov\w*|grab\w*)\b[^.!?\n]{0,25}\b(?:my|the)\s+(?:mother\s*\w*\s+)?(?:screen|desktop|"
                r"mouse|keyboard|chrome|browser|computer)\b|\bheadless(?:ly)?\b", re.I),
     re.compile(r"\b(?:you\s+can|ok(?:ay)?\s+to|go\s+ahead\s+and|fine,?\s+)\s*(?:use|take\s+over|drive)\s+my\s+"
                r"(?:screen|desktop|chrome|browser)\b", re.I),
     re.compile(r"\b(?:on-?screen|your\s+(?:open\s+|live\s+)?(?:screen|desktop|chrome|browser)\s+(?:pass|takeover)|"
                r"(?:drive|click\s+through|take\s+over|flash\w*)\s+(?:on\s+)?your\s+(?:open\s+|live\s+)?"
                r"(?:screen|desktop|chrome|browser|extensions\s+page)|two-second\s+pass|visible\s+(?:browser|window))", re.I)),
    ("spending money",
     re.compile(r"\b(?:not|no|never|don'?t|won'?t)\b[^.!?\n]{0,20}\b(?:spend\w*|pay\w*|money|buy\w*|purchas\w*)\b", re.I),
     re.compile(r"\b(?:ok(?:ay)?\s+to|fine\s+to|i'?ll|go\s+ahead\s+and)\s+(?:pay|spend)\b", re.I),
     re.compile(r"[$€£]\s?\d|\b(?:\d+\s*(?:dollars|usd|euros?)|one-off\s+fee|registration\s+fee|subscription|"
                r"you\s+pay|pay\s+(?:the|a|\$)|paid\s+(?:plan|tier|account))\b", re.I)),
    ("a public store listing",
     re.compile(r"\b(?:not|no|nor|never|don'?t|shouldn'?t)\b[^.!?\n]{0,30}\b(?:list\w*|publish\w*|put\w*)\b"
                r"[^.!?\n]{0,20}\bstore\b", re.I),
     re.compile(r"\b(?:ok(?:ay)?\s+to|go\s+ahead\s+and|fine\s+to)\s+(?:list|publish)\b", re.I),
     re.compile(r"\b(?:web\s+store|app\s+store|play\s+store|store\s+listing|unlisted\s+listing|publish\s+it)\b", re.I)),
)
# "You do it": he will not do the work himself.
_YOU_DO_IT = re.compile(
    r"\byou\s+(?:\w+\s+)?do\s+it\b|\bdo\s+(?:your|ur)\s+(?:\w+\s+)?job\b|\b(?:stop|quit)\s+(?:with\s+the\s+)?"
    r"(?:\w+\s+)?(?:telling|asking|making)\s+me\s+(?:to\s+)?(?:do|run|click)\b"
    r"|\b(?:not|never)\s+(?:\w+\s+)?doing\s+(?:this|it|that)\s+for\s+you\b|\bdon'?t\s+make\s+me\b"
    r"|\bwithout\s+(?:\w+\s+)?telling\s+me\s+to\b|\bi'?m\s+not\s+(?:\w+\s+)?doing\s+(?:this|it|that)\b", re.I)
_LIFT_YOU_DO_IT = re.compile(r"\b(?:i'?ll|i\s+will|let\s+me)\s+(?:\w+\s+)?(?:do|click|handle|install)\s+it\b", re.I)
# A choice that puts the work on him.
_ON_HIM = re.compile(
    r"\byou\s+(?:make|click|do|run|install|flip|press|pick|load|sign\s+up|register|set\s+up|handle|open|paste)\b"
    r"|\byour\s+(?:\w+-second\s+)?(?:click|one\s+click|clicks|hands)\b|\b(?:by\s+hand|yourself|manually)\b", re.I)
_PROP_NEGATED = re.compile(r"\b(?:no|not|never|without|nor|zero|don'?t|won'?t|stop\w*)\b[^.;,!?]{0,25}$", re.I)


def _proposals(card: dict) -> list:
    """(where, text) for what the card proposes: its choices, steps, ask, next, offer."""
    needs = card.get("needs") if isinstance(card.get("needs"), dict) else {}
    out = [("needs.ask", needs.get("ask")), ("needs.next", needs.get("next")), ("offer", card.get("offer"))]
    for st in needs.get("steps") or []:
        out.append(("needs.steps", st.get("text") if isinstance(st, dict) else st))
    for r in needs.get("replies") or []:
        if isinstance(r, dict):
            name = r.get("label") or r.get("key") or "a choice"
            for k in ("label", "reply", "what", "gain", "detail"):
                out.append((f"the choice \"{_short(str(name), 40)}\"", r.get(k)))
    return [(w, t) for w, t in out if isinstance(t, str) and t.strip()]


def _proposes(rx, text: str):
    for m in rx.finditer(text):
        if not _PROP_NEGATED.search(text[:m.start()]):
            return m
    return None


def _in_force(forbid, lift, requests: list):
    """His latest words forbidding it, unless a later message lifts it."""
    said = None
    for r in requests:
        m = forbid.search(r)
        if m:
            said = r
        elif said and lift.search(r):
            said = None
    return said


def refusal_problems(card: dict, facts: TurnFacts) -> list:
    requests = list(facts.requests or [])
    if not requests:
        return []
    props = _proposals(card)
    if not props:
        return []
    out = []
    for name, forbid, lift, rx in _REFUSALS:
        said = _in_force(forbid, lift, requests)
        if not said:
            continue
        for where, text in props:
            m = _proposes(rx, text)
            if m:
                out.append(f"{where} brings back {name} (\"{_short(m.group(0), 40)}\"), which the user ruled out in "
                           f"this task: \"{_short(said, 120)}\". Drop it, and find a way that keeps to everything the "
                           "user said.")
                break
    said = _in_force(_YOU_DO_IT, _LIFT_YOU_DO_IT, requests)
    if said:
        needs = card.get("needs") if isinstance(card.get("needs"), dict) else {}
        for where, text in props:
            if where.startswith("needs.steps"):
                continue   # steps are judged by the closed list of what only a person can do
            m = _proposes(_ON_HIM, text)
            if m:
                out.append(f"{where} puts the work on the user (\"{_short(m.group(0), 40)}\"), though this task asked "
                           f"you to do it: \"{_short(said, 120)}\". Do it yourself; only a password or code, "
                           "a sign-in, a payment, an approval or something physical may be asked of the user.")
                break
        if needs.get("kind") == "action" and card.get("type") == "needs_you":
            from engine import handoff_rules
            if not handoff_rules._step_texts(card) and not handoff_rules._ONLY_YOU.search(
                    handoff_rules._s(needs.get("ask"))) and not handoff_rules.asks_for_own_words(card):
                out.append(f"This To do hands the user a job, though this task asked you to do it: "
                           f"\"{_short(said, 120)}\". Do it yourself.")
    return out


# Something of the session's left on his screen for him to close.
_MESS_LEFT = re.compile(
    r"\b(?:left|leave|leaving)\s+(?:it|them|that|this|the\s+\w+(?:\s+\w+)?)\s+(?:open\s+)?for\s+you\b"
    r"|\b(?:I|I'?ve|I\s+had)\s+opened\b[^.\n]{0,60}\b(?:is|are)\s+still\s+(?:open|up|showing|on\s+your\s+screen)\b"
    r"|\bstill\s+open\s+on\s+your\s+screen\b"
    r"|\byou(?:'ll|\s+will)?\s+(?:need\s+to|have\s+to|may\s+want\s+to)\s+close\s+(?:it|them|that|the|my)\b"
    r"(?!\s+session)",
    re.I)


def mess_problems(card: dict) -> list:
    for where in _TAB_FIELDS + ("what_was_done",):
        v = card.get(where)
        if isinstance(v, str):
            m = _MESS_LEFT.search(v)
            if m:
                return [f"{where} leaves something of yours open for the user (\"{_short(m.group(0), 70)}\"). Close "
                        "what you opened yourself, without moving the user's screen (end the process, or the "
                        "program's own command for it), then say it is closed."]
    return []


def locked_handover_problems(card, facts) -> list:
    """The hand-off rules that keep sending back past the polish tries, up to
    the hard ceiling: a session must not out-wait them."""
    if not isinstance(card, dict):
        return []
    from engine import handoff_rules
    out = handoff_rules.click_step_problems(card) + mess_problems(card)
    if facts is not None:
        out += attempt_problems(card, facts) + refusal_problems(card, facts)
    return out


def private_copy_problems(card: dict, facts: TurnFacts) -> list:
    """A summary may not say done on evidence from the private copy only.

    A session with a private working copy (``src/shared/working_copy.py``)
    changes code there; the app and every other session run the shared
    folder.  So Done needs three things the copy's own record shows: nothing
    left in the copy that has not landed, at least one check that ran on the
    integrated code (the shared folder's plus this session's) and passed, and
    the shared folder matching what those checks ran on after the write.  A
    session with no copy is not judged."""
    if str(card.get("type") or "").lower() != "done":
        return []
    try:
        import sys
        from shared import working_copy
        state = working_copy.done_state(getattr(facts, "cwd", "") or "",
                                        getattr(facts, "session_id", "") or "")
        if not state:
            return []
        tool = (f'"{sys.executable}" "{working_copy.__file__}" land --repo "{state.get("repo", "")}" '
                '--check "<a command that proves it>"')
    except Exception:  # noqa: BLE001 - a rule that cannot read its record says nothing
        return []
    pending = state.get("pending") or []
    if pending:
        names = ", ".join(pending[:4]) + (f" and {len(pending) - 4} more" if len(pending) > 4 else "")
        return [f"Not in the shared folder yet: your private working copy holds {len(pending)} change(s) that "
                f"have not landed ({names}), so the app and the other sessions do not have them and the "
                f"summary cannot say done. Land them: {tool}. The check runs on the shared folder's code "
                "plus yours. If the land is refused, end on a summary that says what stopped it."]
    landed = state.get("landed") or {}
    if not landed:
        return []
    checks = landed.get("checks") or []
    if not checks or any(c.get("exit") != 0 for c in checks if isinstance(c, dict)):
        return ["Proven in your private copy only: your changes landed with no check run on the integrated "
                "code (the shared folder's code plus yours), so nothing shows they work beside the other "
                f"sessions' landed work. Run the check there: {tool}. With nothing left to land it runs on "
                "the shared folder as it stands."]
    if not landed.get("verified"):
        return ["The shared folder is not what your checks ran on: it was changed while your changes were "
                f"being written, so the passing check proves a different set of files. Run it again: {tool}."]
    return []


def problems(card: dict, facts: Optional[TurnFacts]) -> list:
    if not isinstance(card, dict):
        return []
    out = (standalone_problems(card) + hope_problems(card) + chore_problems(card) + mess_problems(card)
           + blame_problems(card, getattr(facts, "others_working", None) if facts is not None else None))
    if facts is None:
        return out
    return (out + drift_problems(card, facts) + claim_problems(card, facts) + research_problems(card, facts)
            + request_problems(card, facts) + reviewer_problems(card, facts)
            + working_problems(card, facts) + redo_kind_problems(card, facts) + open_choice_problems(card, facts)
            + ship_ask_problems(card, facts)
            + one_version_problems(card, facts) + refine_variants_problems(card, facts)
            + direction_variants_problems(card, facts)
            + (real_product_problems(card, facts) or screenshot_variants_problems(card, facts))
            + answer_after_work_problems(card, facts) + fresh_copy_problems(card, facts)
            + attempt_problems(card, facts) + refusal_problems(card, facts)
            + private_copy_problems(card, facts)
            + ([p for _name, p in quality_findings(card, facts)] if quality_mode() == "enforce" else []))
