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
