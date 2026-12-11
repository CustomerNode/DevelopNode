"""A summary sent by reference: the session writes its end-of-turn card once.

A session used to write its whole card twice: once into the self-check
(``engine/handoff_check.py``) and again, word for word, as its final message.
The second copy was about a quarter of a typical turn.  With
``summary_by_reference`` on, a card that passes the check is stored here under
its own digest, and the final message is only::

    ```handoff
    {"ref": "<digest>"}
    ```

Every reader of a card gets the stored one back through :func:`expand_text`
(text) or :func:`resolve` (a parsed card), so nothing downstream sees the
pointer.  The store is content-addressed: the name IS the digest of the card,
checked again on every load, so a pointer can only ever show the exact card
the check passed.

The stored card is the record of that summary (the transcript holds only the
pointer), so files here are never expired or cleaned up.

A turn can also end at the passing check itself, with no final message at all
(see "A turn that ends at its summary's passing check" below): the record of
which tool result closed the turn is kept here too, for the same reason.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Optional

from shared.paths import DATA_DIR

FENCE_LANG = "handoff"
REF_KEY = "ref"
PREF_KEY = "summary_by_reference"

_DIGEST = re.compile(r"^[0-9a-f]{32}$")
# Same fence as the checker (engine/handoff_rules.py _FENCE): both fences start a line.
_BLOCK = re.compile(r"(?ms)^([ \t]*(`{3,}|~{3,})[ \t]*" + FENCE_LANG + r"[ \t]*\n)(.*?)(^[ \t]*\2[ \t]*$)")


def digest(card: dict) -> str:
    """The card's name.  Held equal to ``smart_termination.card_digest`` by a test."""
    raw = json.dumps(card, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    try:
        data = raw.encode("utf-8")
    except UnicodeEncodeError:
        data = json.dumps(card, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    return hashlib.sha256(data).hexdigest()[:32]


def store_dir() -> Path:
    override = os.environ.get("VIBENODE_CARD_STORE")
    return Path(override) if override else DATA_DIR / "checked_cards"


def enabled() -> bool:
    """Whether a passing check tells the session to end on a pointer.
    ``VIBENODE_SUMMARY_BY_REFERENCE`` (1 or 0) overrides the preference."""
    forced = os.environ.get("VIBENODE_SUMMARY_BY_REFERENCE")
    if forced in ("0", "1"):
        return forced == "1"
    try:
        from shared.config import get_kanban_config
        return get_kanban_config().get(PREF_KEY, False) is True
    except Exception:
        return False


def store(card: dict) -> str:
    """Keep *card* and return its digest.  Raises when it cannot be read back:
    a pointer must never be handed out for a card that is not safely on disk."""
    name = digest(card)
    d = store_dir()
    d.mkdir(parents=True, exist_ok=True)
    path = d / (name + ".json")
    if load(name) is None:
        tmp = d / (name + ".%d.tmp" % os.getpid())
        with open(tmp, "w", encoding="utf-8", errors="surrogatepass") as fh:
            json.dump(card, fh, ensure_ascii=False)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    if load(name) is None:
        raise OSError("the stored summary could not be read back")
    return name


def load(name: str) -> Optional[dict]:
    """The stored card for a digest, or None (unknown, unreadable, or its
    content no longer matches its name)."""
    if not isinstance(name, str) or not _DIGEST.match(name):
        return None
    try:
        with open(store_dir() / (name + ".json"), encoding="utf-8", errors="surrogatepass") as fh:
            card = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(card, dict) or digest(card) != name:
        return None
    return card


def is_ref(card) -> bool:
    return (isinstance(card, dict) and set(card) == {REF_KEY}
            and isinstance(card[REF_KEY], str) and bool(_DIGEST.match(card[REF_KEY])))


def resolve(card):
    """The stored card when *card* is a pointer that resolves; else *card*."""
    if is_ref(card):
        return load(card[REF_KEY]) or card
    return card


def ref_block(name: str) -> str:
    return "```" + FENCE_LANG + "\n" + json.dumps({REF_KEY: name}) + "\n```"


def expand_text(text):
    """*text* with every pointer block replaced by its stored card.  A pointer
    that does not resolve is left as it is.  Never raises."""
    if not isinstance(text, str) or '"' + REF_KEY + '"' not in text or FENCE_LANG not in text:
        return text
    try:
        def swap(m):
            try:
                card = json.loads(m.group(3))
            except ValueError:
                return m.group(0)
            if not is_ref(card):
                return m.group(0)
            full = load(card[REF_KEY])
            if full is None:
                return m.group(0)
            return m.group(1) + json.dumps(full, ensure_ascii=False) + "\n" + m.group(4)
        return _BLOCK.sub(swap, text)
    except Exception:
        return text


# ── A turn that ends at its summary's passing check ───────────────────────
#
# With pointers on, the reply after a passing check only repeats three lines
# the check has just printed, and costs a whole model call that reads the
# conversation again.  The Session Engine can end the turn at the check
# instead (``SessionManager._make_check_end_callback``): the stop's review runs
# there, and on a pass the turn stops at that tool result.  Such a turn has
# no final message, so the engine records WHICH tool result closed it, and
# every reader of a session's timeline draws the stored summary right after
# that result (:func:`closing_text`).  The record is written before the tool
# result reaches the transcript, so a reader never sees one without the other.

CLOSING_PREF = "end_turn_at_check"

# What the check prints when a summary passed and is on record
# (engine/handoff_check.py): the words, then the pointer block.
_PASSED = re.compile(r"OK: this summary passed and is on record\b.*?\{\s*\"" + REF_KEY
                     + r"\"\s*:\s*\"([0-9a-f]{32})\"\s*\}", re.S)


def end_at_check_enabled() -> bool:
    """Whether a turn may end at its summary's passing check.  Needs pointers
    on (there is nothing to end on otherwise).  ``VIBENODE_END_AT_CHECK`` (1
    or 0) overrides the ``end_turn_at_check`` preference, which is off unless
    set to true: the web server's readers must know a closing before the
    engine starts writing them."""
    if not enabled():
        return False
    forced = os.environ.get("VIBENODE_END_AT_CHECK")
    if forced in ("0", "1"):
        return forced == "1"
    try:
        from shared.config import get_kanban_config
        return get_kanban_config().get(CLOSING_PREF, False) is True
    except Exception:
        return False


def _texts(value, depth: int = 0):
    if isinstance(value, str):
        yield value
    elif depth < 4 and isinstance(value, dict):
        for v in value.values():
            yield from _texts(v, depth + 1)
    elif depth < 4 and isinstance(value, (list, tuple)):
        for v in value:
            yield from _texts(v, depth + 1)


def passed_ref(output) -> Optional[str]:
    """The digest a passing check handed out in *output* (a tool's result: text,
    or the dict or list a backend reports it as), or None.  The words alone
    prove nothing: the caller still asks the stop's review, which accepts only
    a summary this session's own check stamped."""
    for text in _texts(output):
        if REF_KEY not in text:
            continue
        m = _PASSED.search(text)
        if m:
            return m.group(1)
    return None


def closings_dir() -> Path:
    return store_dir() / "closings"


def _closing_path(tool_use_id) -> Optional[Path]:
    if not isinstance(tool_use_id, str):
        return None
    safe = re.sub(r"[^A-Za-z0-9_-]", "", tool_use_id)
    if not safe or safe != tool_use_id or len(safe) > 128:
        return None
    return closings_dir() / safe


def mark_closing(tool_use_id: str, name: str) -> bool:
    """Record that the tool result *tool_use_id* closed its turn on the stored
    summary *name*.  True only when the record reads back: the turn is ended
    at the check only then, so a summary is never lost to a failed write."""
    path = _closing_path(tool_use_id)
    if path is None or load(name) is None:
        return False
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".%d.tmp" % os.getpid())
        with open(tmp, "w", encoding="ascii") as fh:
            fh.write(name)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except OSError:
        return False
    return closing_ref(tool_use_id) == name


def closing_ref(tool_use_id) -> Optional[str]:
    """The digest of the summary the tool result *tool_use_id* closed its turn
    on, or None."""
    path = _closing_path(tool_use_id)
    if path is None:
        return None
    try:
        with open(path, encoding="ascii") as fh:
            name = fh.read(64).strip()
    except (OSError, ValueError):
        return None
    return name if _DIGEST.match(name) else None


def closing_text(tool_use_id, result_text) -> Optional[str]:
    """The final message of a turn that ended at the tool result
    *tool_use_id*: the pointer block to its stored summary, or None for every
    other tool result.  Readers of a timeline add it as an assistant message
    right after that result.  *result_text* is the result's own text: only a
    passing check's output is looked up, so an ordinary result costs one
    substring test.  Never raises."""
    try:
        if not isinstance(result_text, str) or REF_KEY not in result_text or FENCE_LANG not in result_text:
            return None
        name = closing_ref(tool_use_id)
        return ref_block(name) if name else None
    except Exception:
        return None


def closing_of_block(block) -> Optional[str]:
    """:func:`closing_text` for a tool-result block as a transcript holds it
    (``tool_use_id`` and ``content``, a string or a list of text blocks)."""
    if not isinstance(block, dict) or block.get("type") != "tool_result":
        return None
    content = block.get("content", "")
    if isinstance(content, list):
        content = " ".join(b.get("text", "") for b in content
                           if isinstance(b, dict) and isinstance(b.get("text"), str))
    return closing_text(block.get("tool_use_id"), content if isinstance(content, str) else str(content))


def expand_entry(entry) -> None:
    """Expand an assistant timeline entry (a dict with ``kind`` and ``text``) in place."""
    if isinstance(entry, dict) and entry.get("kind") == "asst" and isinstance(entry.get("text"), str):
        entry["text"] = expand_text(entry["text"])


def expand_entries(entries):
    if isinstance(entries, list):
        for e in entries:
            expand_entry(e)
    return entries


def expand_event(data) -> None:
    """Expand a pushed ``session_entry`` payload in place, whatever its shape."""
    if not isinstance(data, dict):
        return
    expand_entry(data)
    for key in ("entry", "entries"):
        v = data.get(key)
        if isinstance(v, dict):
            expand_entry(v)
        elif isinstance(v, list):
            expand_entries(v)
