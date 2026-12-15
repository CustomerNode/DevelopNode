"""What Continue and Branch carry from one session into a new one.

Both start a new session that already knows where an earlier one got to.
They differ only in what the new session is told to do with it:

* **Continue**: the same task in a fresh session; it carries on at once.
* **Branch**: the same background, a new direction; it waits for a message.

The background is built here, once, for both: the earlier session's last
end-of-turn summary (its task, Short and Full), then its last few exchanges
(the user's messages in full, the session's final reply to each, none of the
tool steps in between), under a word ceiling.  When the ceiling is passed the
oldest exchange goes first, then replies are shortened; the user's messages
and the summary are never cut.

It is written as ONE user-role transcript entry wrapped in the CLI's reminder
tag (``shared.transcripts.CARRIED_BACKGROUND_OPEN``).  Every timeline reader
already treats such an entry as injected context, so it is never drawn as a
typed message; and because it is the new transcript's first line, the CLI
replays it on every wake.  Nothing in the new session points back at the
earlier one, and the earlier one is only ever read.

This module is pure: it reads a transcript and returns text and entries.  The
routes in ``routes/sessions_api.py`` write the file and start the session.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from shared.transcripts import (
    CARRIED_BACKGROUND_OPEN,
    CLI_SYSTEM_MARKERS,
    automated_source,
    is_system_content,
    is_timeline_system_content,
    sent_back_entry,
)

# The ceiling on everything carried, in words.  It is a ceiling, not a
# target: what is carried is set by the selection below, and the ceiling only
# matters when a final reply is very long.
MAX_WORDS = 12000
# How many of the latest exchanges are carried.
EXCHANGES = 3
# A reply shortened to fit keeps this many of its opening words.
SHORTENED_REPLY_WORDS = 150

CONTINUE = "continue"
BRANCH = "branch"
MODES = (CONTINUE, BRANCH)

# What starts a Continue session's first turn.  It is the wording the chat
# already draws as an automatic continue (``automated_source``), so it is
# never shown as a typed message.
CONTINUE_PROMPT = "Continue from where you left off."

_INSTRUCTION = {
    CONTINUE: (
        "This session was started with Continue: it is the same task in a "
        "fresh session. Carry on from where the earlier session stopped, "
        "without waiting for further direction. Do not redo work that is "
        "already done. The files may have changed since this was written, so "
        "check their current state before relying on what is described here."
    ),
    BRANCH: (
        "This session was started with Branch: this background is context "
        "only. Do not resume or finish the earlier session's task on your own "
        "account. The user's next message sets the direction of this "
        "session; wait for it."
    ),
}

_REMINDER_SPAN = re.compile(r"<system-reminder>.*?(</system-reminder>|\Z)", re.DOTALL)
# What the app adds to a message and hides on screen (the phone instructions
# and the "Sent from" line); the same two the namer strips.
_INJECTED_BLOCK = re.compile(
    r"\u27e6VN-(?:MOBILE|NOTE)\u27e7.*?(\u27e6/VN-(?:MOBILE|NOTE)\u27e7|\Z)", re.DOTALL)
_SENT_FROM_LINE = re.compile(
    r"\n*[ \t]*Sent from \S+(?: \S+){0,3} at [^\n]*(\(transcribed from voice[^)]*\))?[ \t]*$")


class CarryError(ValueError):
    """The source session offers nothing to carry."""


def words(text: str) -> int:
    return len((text or "").split())


def _neutral(text: str) -> str:
    """*text* with the reminder tag made inert, so carried words can never
    close the block they are carried in."""
    return (text or "").replace("</system-reminder>", "[/system-reminder]") \
                       .replace("<system-reminder>", "[system-reminder]")


def typed_text(text: str, is_meta: bool = False) -> str:
    """The words a person typed in a user-role text, or '' when nobody typed
    it (injected context, an automated message, a send-back)."""
    t = _INJECTED_BLOCK.sub(" ", text or "")
    t = _REMINDER_SPAN.sub(" ", t)
    t = _SENT_FROM_LINE.sub("", t.strip()).strip()
    if not t:
        return ""
    if sent_back_entry(t) or is_system_content(t, CLI_SYSTEM_MARKERS):
        return ""
    if is_timeline_system_content(t) or automated_source(t, is_meta):
        return ""
    return t


def _card(text: str) -> Optional[dict]:
    if "handoff" not in (text or ""):
        return None
    try:
        from shared.handoff_status import last_card
        return last_card(text)
    except Exception:
        return None


def _expand(text: str) -> str:
    """Assistant text with a summary sent by reference filled in."""
    try:
        from shared.card_refs import expand_text
        return expand_text(text)
    except Exception:
        return text


def _closing(block) -> str:
    """The stored summary a tool result closed its turn on (shared/card_refs.py),
    as assistant text; '' for every other tool result."""
    try:
        from shared.card_refs import closing_of_block
        closing = closing_of_block(block)
    except Exception:
        return ""
    return _expand(closing) if closing else ""


def _s(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _lines(value) -> list:
    return [_s(v) for v in value if _s(v)] if isinstance(value, list) else []


def read_source(path) -> dict:
    """Everything the carry needs from the transcript at *path*.

    ``exchanges``: ``[{"user", "reply", "card"}]`` in order, one per typed
    message, with the session's final reply to it (the text after its last
    tool step) and that reply's end-of-turn summary when it has one.
    ``first_ask``: the first typed message.  ``cwds``: every folder the
    transcript records, first seen first.  ``version`` / ``git_branch`` /
    ``model``: what the transcript's own lines carry, newest wins.
    ``custom_title``: the last title written into the transcript.

    Raises ``CarryError`` when the file cannot be read.
    """
    exchanges: list = []
    cwds: list = []
    out = {"exchanges": exchanges, "first_ask": "", "cwds": cwds, "version": "",
           "git_branch": "", "model": "", "custom_title": ""}
    current = None

    def close(ex):
        if ex is None:
            return
        reply = "\n\n".join(ex.pop("_tail")).strip() or ex.get("_last", "")
        ex.pop("_last", None)
        ex.pop("_worked", None)
        ex["reply"] = reply
        ex["card"] = _card(reply)

    try:
        fh = open(path, encoding="utf-8", errors="replace")
    except OSError as e:
        raise CarryError("The session's history could not be read.") from e
    with fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue
            kind = obj.get("type", "")
            if kind == "custom-title":
                out["custom_title"] = _s(obj.get("customTitle"))
                continue
            if kind not in ("user", "assistant") or obj.get("isSidechain"):
                continue
            cwd = _s(obj.get("cwd"))
            if cwd and cwd not in cwds:
                cwds.append(cwd)
            if _s(obj.get("version")):
                out["version"] = _s(obj.get("version"))
            if isinstance(obj.get("gitBranch"), str):
                out["git_branch"] = obj["gitBranch"]
            msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
            content = msg.get("content", "")
            blocks = [{"type": "text", "text": content}] if isinstance(content, str) else (
                [b for b in content if isinstance(b, dict)] if isinstance(content, list) else [])

            if kind == "user":
                for block in blocks:
                    bt = block.get("type", "")
                    if bt == "tool_result":
                        # A step's result: whatever the session said before it
                        # was narration, not its final reply.
                        if current is not None:
                            current["_tail"] = []
                            current["_worked"] = True
                            # A turn that ended at its summary's passing
                            # check: the stored summary is its final reply.
                            closing = _closing(block)
                            if closing:
                                current["_tail"].append(closing)
                                current["_last"] = closing
                    elif bt == "text":
                        mine = typed_text(block.get("text", ""), bool(obj.get("isMeta")))
                        if not mine:
                            continue
                        if not out["first_ask"]:
                            out["first_ask"] = mine
                        if current is not None and not current["_tail"] \
                                and not current.get("_last") and not current.get("_worked"):
                            # Sent before the session answered the one before
                            # it: one request in two messages.
                            current["user"] += "\n\n" + mine
                        else:
                            close(current)
                            current = {"user": mine, "_tail": [], "_last": ""}
                            exchanges.append(current)
            else:
                model = _s(msg.get("model"))
                if model and not model.startswith("<"):
                    out["model"] = model
                if current is None:
                    continue
                for block in blocks:
                    bt = block.get("type", "")
                    if bt == "text" and _s(block.get("text")):
                        text = _expand(block["text"].strip())
                        current["_tail"].append(text)
                        current["_last"] = text
                    elif bt == "tool_use":
                        current["_tail"] = []
                        current["_worked"] = True
    close(current)
    return out


def render_reply(reply: str, card: Optional[dict]) -> str:
    """A final reply as it is carried.  An end-of-turn summary is carried as
    its plain-language reply, not as the raw block it was written in."""
    if not card:
        return (reply or "").strip()
    parts = []
    head = " ".join(p for p in (_s(card.get("title")), _s(card.get("headline"))) if p)
    if head:
        parts.append(head)
    body = _s(card.get("freeform")) or "\n\n".join(
        p for p in (_s(card.get("answer")), _s(card.get("full_answer"))) if p)
    if body:
        parts.append(body)
    deliverable = card.get("deliverable") if isinstance(card.get("deliverable"), dict) else {}
    if _s(deliverable.get("body")):
        parts.append((_s(deliverable.get("title")) or "Its text") + ":\n" + _s(deliverable["body"]))
    return "\n\n".join(parts).strip() or (reply or "").strip()


def render_summary(card: dict) -> str:
    """Where the earlier session stood, from its last end-of-turn summary:
    the task, then Short and Full, then what it left open or undone."""
    zoom = card.get("zoom") if isinstance(card.get("zoom"), dict) else {}
    status = card.get("status") if isinstance(card.get("status"), dict) else {}
    needs = card.get("needs") if isinstance(card.get("needs"), dict) else {}
    rows = []
    for label, value in (
        ("What the session was for", _s(zoom.get("big"))),
        ("The task at the end", _s(zoom.get("task"))),
        ("What it was working on", _s(card.get("context"))),
        ("Its last summary", " ".join(
            p for p in (_s(card.get("title")), _s(card.get("headline"))) if p)),
    ):
        if value:
            rows.append(label + ": " + value)
    for label, value in (("In short", _s(card.get("answer"))),
                         ("In full", _s(card.get("full_answer")))):
        if value:
            rows.append(label + ":\n" + value)
    for label, items in (("Still to do", _lines(status.get("remaining"))),
                         ("Broken", _lines(status.get("broken")))):
        if items:
            rows.append(label + ":\n" + "\n".join("- " + i for i in items))
    if _s(needs.get("kind")) not in ("", "none") and _s(needs.get("ask")):
        rows.append("It was waiting on the user for: " + _s(needs.get("ask")))
    return "\n\n".join(rows).strip()


def select(source: dict, max_words: int = MAX_WORDS, exchanges: int = EXCHANGES) -> dict:
    """What is carried from *source* (``read_source``), fitted to the ceiling.

    Returns ``{"summary", "first_ask", "exchanges": [{"user", "reply",
    "shortened"}], "dropped", "words"}``.  ``first_ask`` is set only when the
    session has no summary and its first message is not among the carried
    exchanges.  ``dropped`` counts the exchanges left out to fit.

    Raises ``CarryError`` when the session holds no typed message.
    """
    all_ex = source.get("exchanges") or []
    if not all_ex:
        raise CarryError("This session has nothing to carry yet.")
    card = next((e["card"] for e in reversed(all_ex) if e.get("card")), None)
    summary = _neutral(render_summary(card)) if card else ""
    picked = all_ex[-max(1, exchanges):]
    first_ask = ""
    if not summary and picked[0] is not all_ex[0]:
        first_ask = _neutral(source.get("first_ask") or all_ex[0]["user"])
    kept = [{"user": _neutral(e["user"]),
             "reply": _neutral(render_reply(e.get("reply", ""), e.get("card"))),
             "shortened": False} for e in picked]

    def total() -> int:
        return words(summary) + words(first_ask) + sum(
            words(e["user"]) + words(e["reply"]) for e in kept)

    dropped = 0
    while total() > max_words and len(kept) > 1:
        kept.pop(0)
        dropped += 1
    if total() > max_words:
        for e in kept:
            parts = e["reply"].split()
            if len(parts) > SHORTENED_REPLY_WORDS:
                e["reply"] = " ".join(parts[:SHORTENED_REPLY_WORDS])
                e["shortened"] = True
            if total() <= max_words:
                break
    return {"summary": summary, "first_ask": first_ask, "exchanges": kept,
            "dropped": dropped, "words": total()}


def background(selection: dict, mode: str) -> str:
    """The one transcript entry a new session opens with, for *mode*."""
    if mode not in MODES:
        raise ValueError("mode must be one of %s" % (MODES,))
    out = [
        CARRIED_BACKGROUND_OPEN + ".",
        "The app wrote this block when this session was started from an "
        "earlier one. It is background, not a typed message and not a "
        "request. This session stands on its own: the earlier one is "
        "separate and is not changed by anything done here.",
        _INSTRUCTION[mode],
    ]
    if selection.get("summary"):
        out.append("## Where the earlier session stood\n\n" + selection["summary"])
    if selection.get("first_ask"):
        out.append("## The first request\n\n" + selection["first_ask"])
    kept = selection.get("exchanges") or []
    if kept:
        out.append("## The last %s" % ("exchange" if len(kept) == 1 else "%d exchanges" % len(kept))
                   + ", oldest first")
    for n, e in enumerate(kept, 1):
        block = "### Exchange %d\n\nUser message:\n\n%s" % (n, e["user"])
        if e["reply"]:
            block += "\n\nFinal reply%s:\n\n%s" % (
                " (shortened to fit)" if e.get("shortened") else "", e["reply"])
        else:
            block += "\n\n(No reply had been given to this yet.)"
        out.append(block)
    return "\n\n".join(out) + "\n</system-reminder>"


def seed_entries(new_id: str, cwd: str, text: str, version: str = "",
                 git_branch: str = "", now: Optional[datetime] = None) -> list:
    """The transcript lines a carried session starts with: the background as
    its one user-role entry, in the shape the CLI writes and resumes."""
    stamp = (now or datetime.now(timezone.utc)).isoformat().replace("+00:00", "Z")
    return [{
        "parentUuid": None, "isSidechain": False, "userType": "external",
        "cwd": cwd, "sessionId": new_id, "version": version or "",
        "gitBranch": git_branch or "", "type": "user",
        "message": {"role": "user", "content": text},
        "uuid": str(uuid.uuid4()), "timestamp": stamp,
    }]


def home_folder(source: dict, project: str, encode, decode=None) -> str:
    """The folder the source session lives in: the first folder its
    transcript records whose encoded name is the project directory holding
    it (later ones follow every ``cd``), else the project's own folder when
    it exists, else ''."""
    for cwd in source.get("cwds") or []:
        try:
            if encode(cwd) == project and Path(cwd).is_dir():
                return cwd
        except Exception:
            continue
    if decode is not None:
        try:
            guess = decode(project)
            if guess and Path(guess).is_dir():
                return guess
        except Exception:
            pass
    return ""


def carry(path, mode: str, max_words: int = MAX_WORDS, exchanges: int = EXCHANGES) -> dict:
    """Read the transcript at *path* and build what *mode* carries from it:
    ``{"text", "selection", "source"}``.  Raises ``CarryError``."""
    source = read_source(path)
    selection = select(source, max_words=max_words, exchanges=exchanges)
    return {"text": background(selection, mode), "selection": selection, "source": source}
