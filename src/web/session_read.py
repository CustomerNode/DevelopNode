"""What one session may read of another: its status and its latest summary.

A session is told which files other sessions are editing and nothing about
their results, so a person ends up carrying one session's result to another.
Reading is the part of working together that is only information, so it is
the part that is allowed.  Two rules keep it to that, and both live here, at
the read itself, where no instruction to a session is needed to hold them:

* The record is an allow-list.  ``record()`` copies the fields named in
  ``SUMMARY_TEXT``, ``STATUS_LISTS`` and ``NEEDS_TEXT`` out of the summary
  and nothing else: not the transcript, not the reply buttons, links, files
  or pictures, not the text the person typed.  A field added to the summary
  later is not read until it is named here.
* There is nothing here to act with.  The module writes no file, calls no
  route and holds no function that sends a message, passes work or starts a
  session.  Those are separate permissions, and this module grants neither.

The records are built from the Workflow feed's own items
(``sessions_api.feed_items``), so the status a session reads is the status
the person sees, by the same rule.
"""

from __future__ import annotations

# Plain text of the summary a reader gets, in reading order.
SUMMARY_TEXT = ("type", "stands", "you_asked", "title", "headline", "answer", "what_was_done", "checked")
# Only when asked for (``full``): the long version.
FULL_TEXT = ("full_answer",)
# ``status``: what the summary says is done, left and broken.
STATUS_LISTS = ("done", "remaining", "broken")
# ``needs``: what it waits on the person for.  The buttons are not read.
NEEDS_TEXT = ("kind", "ask", "why", "next")

TEXT_MAX = 2000         # one field
FULL_MAX = 12000        # the long version
LIST_MAX = 12           # items of one status list
MIN_ID_PART = 6         # characters of an id that may name a session


def _text(value, limit: int = TEXT_MAX) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ""


def summary_of(card, full: bool = False):
    """The readable part of a summary, or None when there is no summary."""
    if not isinstance(card, dict):
        return None
    out = {}
    for key in SUMMARY_TEXT:
        text = _text(card.get(key))
        if text:
            out[key] = text
    if full:
        for key in FULL_TEXT:
            text = _text(card.get(key), FULL_MAX)
            if text:
                out[key] = text
    status = card.get("status") if isinstance(card.get("status"), dict) else {}
    lists = {}
    for key in STATUS_LISTS:
        items = [_text(i) for i in (status.get(key) if isinstance(status.get(key), list) else [])]
        items = [i for i in items if i][:LIST_MAX]
        if items:
            lists[key] = items
    if lists:
        out["status"] = lists
    needs = card.get("needs") if isinstance(card.get("needs"), dict) else {}
    waits = {key: _text(needs.get(key)) for key in NEEDS_TEXT if _text(needs.get(key))}
    if waits:
        out["needs"] = waits
    return out or None


def record(item: dict, full: bool = False, asker: str = "") -> dict:
    """One session as another may read it, from its feed item."""
    sid = str(item.get("session_id") or "")
    out = {
        "id": sid,
        "name": _text(item.get("name"), 200) or sid,
        "status": str(item.get("label") or ""),          # the word the person sees
        "group": str(item.get("group") or ""),           # needs | working | standby | done
        "last_active": float(item.get("ts") or 0),
        "summary": summary_of(item.get("card"), full),
    }
    if asker and sid == asker:
        out["you"] = True
    return out


def bare(row: dict, asker: str = "") -> dict:
    """A listed session the feed holds nothing for: no summary yet and
    nothing running."""
    sid = str(row.get("id") or "")
    out = {
        "id": sid,
        "name": _text(row.get("custom_title") or row.get("display_title"), 200) or sid,
        "status": "No summary yet" if row.get("message_count") else "New",
        "group": "",
        "last_active": float(row.get("last_activity_ts") or 0),
        "summary": None,
    }
    if asker and sid == asker:
        out["you"] = True
    return out


def pick(records: list, who: str):
    """``(the one record *who* names, [])`` or ``(None, every record it
    could have meant)``.  A session is named by its id, a leading part of its
    id of ``MIN_ID_PART`` characters or more, its whole name, or a part of
    its name only one session has.  Capitals do not matter."""
    want = (who or "").strip()
    if not want:
        return None, []
    low = want.lower()
    for r in records:
        if r["id"].lower() == low:
            return r, []
    exact = [r for r in records if r["name"].strip().lower() == low]
    if len(exact) == 1:
        return exact[0], []
    hits = exact or [r for r in records if low in r["name"].lower()]
    if not hits and len(low) >= MIN_ID_PART:
        hits = [r for r in records if r["id"].lower().startswith(low)]
    if len(hits) == 1:
        return hits[0], []
    return None, hits
