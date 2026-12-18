"""Voice words: the names dictation mishears, and how each is written.

A speech recognizer hears a name made of joined words as its parts: a project
called "AlphaNode" comes out as "alpha node" or "alpha note".  This module
keeps the list the browser corrects FINAL dictated text with
(``src/web/static/js/voice-words.js``).  Each entry is::

    {"write": "AlphaNode", "hear": ["alpha node", "alpha note"], "source": "seed" | "yours"}

Two sources:

* **Seeds** are worked out each time the list is asked for and never saved:
  the names of the projects the app lists, and a short list of public product
  names.  A joined name is split where its capitals and digits show the parts,
  and its heard forms are those parts said as separate words, plus the same
  with a part swapped for a word it is commonly mistaken for.  Only a name of
  two or more parts is seeded, and every heard form has two or more words, so
  a seed never rewrites a single word.
* **Yours** are the person's own entries, saved in ``data/voice_words.json``
  (``add`` / ``remove``).  One of these may be a single word.  An entry wins
  over a seed with the same heard form, so one whose ``write`` equals its
  ``hear`` keeps a phrase exactly as heard (the way to stop a seed).

The preference ``voice_words`` (on unless set false) switches the fixing off
for every device; the list can still be read and edited while it is off.
"""

from __future__ import annotations

import itertools
import json
import logging
import os
import re
import tempfile
import threading
import unicodedata
from pathlib import Path

from .config import get_kanban_config

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[2]
WORDS_PATH = ROOT / "data" / "voice_words.json"

PREF_KEY = "voice_words"
MAX_ENTRIES = 500        # the person's own heard forms
MAX_CHARS = 80           # each side of an entry
MAX_FORMS = 24           # heard forms worked out for one seeded name
MAX_SEED_NAMES = 300     # one pattern is built from all of them in the browser

# Public product names.  "|" marks a part boundary the name's own capitals do
# not show; it is not written.  A name of one part is never seeded.
PUBLIC_NAMES = (
    "DevelopNode",
    "Claude Code",
    "GitHub",
    "Tail|scale",
    "Play|wright",
    "TypeScript",
    "JavaScript",
    "PowerShell",
    "OpenAI",
    "ChatGPT",
)

# What a common part of a name is mistaken for.  Small on purpose: every word
# here multiplies the heard forms of every name that has the part.  A word that
# is common in ordinary speech next to the other part does not belong (a
# "right" for "wright" would rewrite "play right now").
_SOUNDS_LIKE = {
    "node": ("note", "nod", "noad"),
    "vibe": ("vibes", "five"),
    "claude": ("cloud", "clawed", "claud"),
    "git": ("get",),
    "sync": ("sink",),
    "flow": ("flo",),
    "base": ("bass",),
    "byte": ("bite",),
    "site": ("sight",),
    "mail": ("male",),
    "desk": ("disk",),
    "tail": ("tale",),
    "wright": ("write",),
    "bot": ("bought",),
}

_DIGIT_WORDS = {
    "0": "zero", "1": "one", "2": "two", "3": "three", "4": "four",
    "5": "five", "6": "six", "7": "seven", "8": "eight", "9": "nine",
}

_HYPHENS = "-‐‑"
_APOSTROPHES = "’ʼ"

_lock = threading.Lock()
_lister_warned = False


class WordsError(ValueError):
    """Input the list refuses.  The message is plain words for the person."""


# ---------------------------------------------------------------- validation

def _has_control(text: str) -> bool:
    """Control, format, unassigned and line-break characters: none of them is
    something a person types into a name, and each can hide or reorder text."""
    return any(unicodedata.category(ch)[0] == "C" or unicodedata.category(ch) in ("Zl", "Zp")
               for ch in text)


def clean_hear(value) -> str:
    """The heard form as it is stored and matched: lower case, one space
    between words, a hyphen between words read as a space."""
    if not isinstance(value, str):
        raise WordsError("Say what is heard, as text.")
    if _has_control(value):
        raise WordsError("The heard words cannot contain control characters or line breaks.")
    text = unicodedata.normalize("NFC", value).lower()
    for ch in _APOSTROPHES:
        text = text.replace(ch, "'")
    text = " ".join(re.sub(f"[{re.escape(_HYPHENS)}]", " ", text).split())
    if not text:
        raise WordsError("Say what is heard.")
    if len(text) > MAX_CHARS:
        raise WordsError(f"The heard words are too long (at most {MAX_CHARS} characters).")
    if not all(ch.isalnum() or ch in " '" for ch in text) or not any(ch.isalnum() for ch in text):
        raise WordsError("The heard words can only have letters, numbers, spaces, hyphens and apostrophes.")
    return text


def clean_write(value) -> str:
    """The text to write instead, exactly as the person spelled it."""
    if not isinstance(value, str):
        raise WordsError("Say how it should be written, as text.")
    text = unicodedata.normalize("NFC", value).strip()
    if not text:
        raise WordsError("Say how it should be written.")
    if _has_control(text):
        raise WordsError("The written form cannot contain control characters or line breaks.")
    if len(text) > MAX_CHARS:
        raise WordsError(f"The written form is too long (at most {MAX_CHARS} characters).")
    return text


# ---------------------------------------------------------------- the person's entries

def _load() -> tuple[dict, bool]:
    """``({hear: write}, readable)``.  Rows a hand edit broke are left out;
    ``readable`` is false only when the file is there and is not the list."""
    try:
        raw = json.loads(WORDS_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}, True
    except (OSError, ValueError):
        return {}, False
    words = raw.get("words") if isinstance(raw, dict) else None
    if not isinstance(words, dict):
        return {}, False
    out: dict = {}
    for hear, write in words.items():
        try:
            out.setdefault(clean_hear(hear), clean_write(write))
        except WordsError:
            continue
        if len(out) >= MAX_ENTRIES:
            break
    return out, True


def _save(words: dict, readable: bool) -> None:
    """Write the whole list through a temp file, so a reader never sees half
    of it.  A file that could not be read is moved aside first, not written
    over: it may hold entries a later fix can recover."""
    WORDS_PATH.parent.mkdir(parents=True, exist_ok=True)
    if not readable:
        try:
            os.replace(str(WORDS_PATH), str(WORDS_PATH) + ".unreadable")
        except OSError:
            pass
    fd, tmp = tempfile.mkstemp(dir=str(WORDS_PATH.parent), prefix=WORDS_PATH.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"version": 1, "words": words}, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, str(WORDS_PATH))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def user_words() -> dict:
    """The person's entries, ``{hear: write}``, oldest first."""
    return _load()[0]


def add(hear, write) -> dict:
    """Save one entry of the person's own; the same heard form again replaces
    what it writes.  Raises ``WordsError`` on input the list refuses."""
    h, w = clean_hear(hear), clean_write(write)
    with _lock:
        words, readable = _load()
        if h not in words and len(words) >= MAX_ENTRIES:
            raise WordsError(f"The list is full ({MAX_ENTRIES} entries). Remove one first.")
        words[h] = w
        _save(words, readable)
    return {"hear": h, "write": w}


def remove(hear) -> bool:
    """Delete the person's entry for a heard form.  False when there was none."""
    h = clean_hear(hear)
    with _lock:
        words, readable = _load()
        if h not in words:
            return False
        del words[h]
        _save(words, readable)
    return True


# ---------------------------------------------------------------- seeds

def split_name(token: str) -> list:
    """The parts a joined name shows: ``AlphaNode2`` is Alpha, Node, 2 and
    ``HTTPServer`` is HTTP, Server.  A name with no inner capital or digit is
    one part."""
    parts: list = []
    cur = ""
    for i, ch in enumerate(token):
        if cur:
            prev = cur[-1]
            nxt = token[i + 1] if i + 1 < len(token) else ""
            if (ch.isdigit() != prev.isdigit()
                    or (ch.isupper() and prev.islower())
                    or (ch.isupper() and prev.isupper() and nxt.islower())):
                parts.append(cur)
                cur = ""
        cur += ch
    if cur:
        parts.append(cur)
    return parts


def _sounds(part: str) -> list:
    """The ways one part is heard, the part itself first."""
    low = part.lower()
    out = [low, *_SOUNDS_LIKE.get(low, ())]
    if low in _DIGIT_WORDS:
        out.append(_DIGIT_WORDS[low])
    if part.isalpha() and part.isupper() and 2 <= len(part) <= 4:
        out.append(" ".join(low))        # initials are also heard letter by letter
    return list(dict.fromkeys(out))


def heard_forms(parts: list) -> list:
    """Heard forms of a name, its own words first, then one part swapped, then
    two, up to ``MAX_FORMS``: the likeliest mishearings survive the cap."""
    options = [_sounds(p) for p in parts]
    out: list = []
    seen: set = set()
    for swapped in range(len(parts) + 1):
        for where in itertools.combinations(range(len(parts)), swapped):
            pools = [opts[1:] if i in where else opts[:1] for i, opts in enumerate(options)]
            for combo in itertools.product(*pools):
                form = " ".join(combo)
                if form in seen or len(form) > MAX_CHARS:
                    continue
                seen.add(form)
                out.append(form)
                if len(out) >= MAX_FORMS:
                    return out
    return out


def _project_names() -> list:
    """The names of the projects the project picker lists: the name the person
    gave one, else its folder's own name."""
    from .routes.project_api import _listed_projects
    names = []
    for row in _listed_projects():
        if not isinstance(row, dict):
            continue
        name = str(row.get("custom_name") or "").strip()
        if not name:
            folder = str(row.get("display") or "").replace("\\", "/").rstrip("/")
            name = folder.rsplit("/", 1)[-1]
        if name:
            names.append(name)
    return names


def _known_project_names() -> list:
    """``_project_names``, or nothing when the project list cannot be read
    (no request in progress, a broken project folder): the list still serves
    the person's entries and the public names."""
    global _lister_warned
    try:
        return _project_names()
    except Exception:
        if not _lister_warned:
            _lister_warned = True
            log.warning("voice words: the project list could not be read; no project names seeded",
                        exc_info=True)
        return []


def seeds(taken=()) -> list:
    """Seed entries, never saved.  ``taken`` are heard forms that already
    belong to the person's entries and are left out here."""
    names: list = []             # (write, parts)
    seen: set = set()

    def note(write, parts):
        if len(parts) >= 2 and 3 <= len(write) <= MAX_CHARS and write not in seen \
                and len(names) < MAX_SEED_NAMES:
            seen.add(write)
            names.append((write, parts))

    for name in _known_project_names():
        # Only a joined word inside the name: "my-project" and "Field Notes"
        # are ordinary words, and rewriting those would touch everyday speech.
        for token in re.findall(r"[^\W_]+", name):
            note(token, split_name(token))
    for name in PUBLIC_NAMES:
        note(name.replace("|", ""), [p for piece in re.split(r"[|\s]+", name) for p in split_name(piece)])

    forms = [heard_forms(parts) for _, parts in names]
    claimed = set(taken)
    kept: list = [[] for _ in names]
    # A name's own words first, for every name, so they are never lost to
    # another name's sound-alike ("alpha note" belongs to AlphaNote).
    for i, own in enumerate(forms):
        if own and own[0] not in claimed:
            claimed.add(own[0])
            kept[i].append(own[0])
    for i, own in enumerate(forms):
        for form in own[1:]:
            if form not in claimed:
                claimed.add(form)
                kept[i].append(form)
    return [{"write": write, "hear": hear, "source": "seed"}
            for (write, _), hear in zip(names, kept) if hear]


# ---------------------------------------------------------------- the list

def entries() -> list:
    """Every entry the browser applies: the person's first, then the seeds
    without any heard form the person's entries already cover."""
    mine = user_words()
    by_write: dict = {}
    for hear, write in mine.items():
        by_write.setdefault(write, []).append(hear)
    out = [{"write": write, "hear": hear, "source": "yours"} for write, hear in by_write.items()]
    return out + seeds(taken=mine)


def enabled() -> bool:
    """The Preferences switch: on unless ``voice_words`` is set false."""
    try:
        value = (get_kanban_config() or {}).get(PREF_KEY)
    except Exception:
        return True
    return True if value is None else bool(value)
