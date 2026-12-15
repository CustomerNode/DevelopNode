"""A one-line description of each project, shown when the pointer rests on it.

The hover over a project used to show only its folder.  This module writes a
line saying what the person works on there, and keeps it current.

What it reads
-------------
- **Every session's name**, so the line covers the project's whole history,
  not the last week.  A session with no name gives the start of its first
  message instead.
- **The opening message of 10 to 15 substantial sessions**, spread across the
  history: the history is cut into equal slices by time and the longest
  session of each slice gives its first message (the person's own words say
  why the work was done; the last messages of a session are mostly "yes do
  that").
- **The project's README or CLAUDE.md**, its own framing.

When it writes
--------------
- **A full read** when a project has no line yet, or its last full read is
  older than ``FULL_EVERY_S``, so small edits can never drift from the whole.
- **A gentle update** once ``UPDATE_AFTER`` new sessions have come in: the
  model gets the current line and only the new sessions, and keeps the line
  unless the new work changes what the project is about.
- **Never** over a line the person wrote (``by: "you"``).  Clearing it hands
  it back to the writer.

One background thread (``start_describer``, from ``create_app`` inside
``if not testing``) handles at most one project a minute.  The model is Haiku
with effort low, through the API when a key is set, else the Claude CLI run in
``~/.claude/_system`` with no saved session.  ``VIBENODE_PROJECT_DESCRIPTIONS=0``
turns the writer off; saved lines still show.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from pathlib import Path

from . import config as _cfg

log = logging.getLogger(__name__)

STORE_NAME = "_project_descriptions.json"
TICK_SECONDS = 60
UPDATE_AFTER = 10                 # new sessions before a gentle update
FULL_EVERY_S = 90 * 86400         # a fresh full read at least this often
MIN_SESSIONS = 2                  # fewer: nothing to describe yet, the path shows
PROMPT_SLICES = 12                # opening messages read, one per slice of history
PROMPT_CHARS = 400
TITLES_CHARS = 40000              # every name fits for any real project; past it, an even sample
README_CHARS = 1500
MAX_WORDS = 26
MAX_CHARS = 140
RETRY_AFTER_S = 3600              # a project whose write failed waits this long

_lock = threading.Lock()


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------

def _store_path() -> Path:
    # Read at call time so a test's monkeypatched _CLAUDE_PROJECTS applies.
    return _cfg._CLAUDE_PROJECTS / STORE_NAME


def load() -> dict:
    """``{encoded: {"text", "by", "sessions", "at", "full_at"}}``."""
    try:
        data = json.loads(_store_path().read_text(encoding="utf-8"))
    except Exception:
        return {}
    rows = data.get("projects") if isinstance(data, dict) else None
    if not isinstance(rows, dict):
        return {}
    return {k: v for k, v in rows.items() if isinstance(k, str) and isinstance(v, dict)}


def _save(rows: dict) -> None:
    path = _store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"projects": rows}, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def texts() -> dict:
    """``{encoded: line}`` for every project that has one."""
    return {k: v["text"] for k, v in load().items() if isinstance(v.get("text"), str) and v["text"]}


def set_by_person(encoded: str, text: str) -> dict:
    """The person's own line, never replaced.  An empty ``text`` drops the
    line and hands the project back to the writer."""
    text = " ".join((text or "").split())[:MAX_CHARS * 2]
    with _lock:
        rows = load()
        if text:
            rows[encoded] = {"text": text, "by": "you", "at": time.time()}
        else:
            rows.pop(encoded, None)
        _save(rows)
    _wake()
    return rows.get(encoded, {})


def _record(encoded: str, text: str, sessions: int, full: bool, now: float) -> None:
    with _lock:
        rows = load()
        old = rows.get(encoded) or {}
        if old.get("by") == "you":
            return   # the person wrote one while the model was busy: theirs wins
        rows[encoded] = {
            "text": text, "by": "auto", "sessions": sessions, "at": now,
            "full_at": now if full else old.get("full_at", now),
        }
        _save(rows)


# ---------------------------------------------------------------------------
# What it reads
# ---------------------------------------------------------------------------

def _sessions(project: str) -> list:
    """The project's sessions with at least one message, oldest first."""
    from .sessions import all_sessions
    rows = all_sessions(summary_only=True, project=project)
    rows = [r for r in rows if (r.get("message_count") or 0) > 0]
    rows.sort(key=lambda r: r.get("sort_ts") or r.get("effective_ts") or 0)
    return rows


def _name_of(row: dict) -> str:
    from .titling import _clean_message
    name = (row.get("custom_title") or "").strip()
    if name:
        return name
    return _clean_message(row.get("preview") or "")[:80].strip()


def _names_block(rows: list) -> str:
    names = [n for n in (_name_of(r) for r in rows) if n]
    block = "\n".join("- " + n for n in names)
    if len(block) <= TITLES_CHARS:
        return block
    # Far past any real project: an even sample keeps every era in.
    step = len(block) / TITLES_CHARS
    keep = names[::max(2, int(step) + 1)]
    return "\n".join("- " + n for n in keep)


def _opening(project: str, sid: str) -> str:
    from .titling import _extract_user_texts, collect_title_messages
    path = _cfg._sessions_dir(project) / f"{sid}.jsonl"
    try:
        texts = _extract_user_texts(collect_title_messages(path), max_msgs=1, max_chars=PROMPT_CHARS)
    except Exception:
        return ""
    return texts[0] if texts else ""


def pick_openers(rows: list, slices: int = PROMPT_SLICES) -> list:
    """The longest session of each of ``slices`` equal slices of the history,
    oldest first.  Sessions of fewer than 3 messages (probes) are left out."""
    rows = [r for r in rows if (r.get("message_count") or 0) >= 3]
    if not rows:
        return []
    n = min(slices, len(rows))
    out = []
    for i in range(n):
        part = rows[i * len(rows) // n:(i + 1) * len(rows) // n]
        if part:
            out.append(max(part, key=lambda r: r.get("message_count") or 0))
    return out


def _openings_block(project: str, rows: list) -> str:
    lines = []
    for r in rows:
        t = _opening(project, r.get("id") or "")
        if t:
            lines.append("- " + t)
    return "\n".join(lines)


def _readme(project: str) -> str:
    folder = _cfg._decode_project(project)
    for name in ("README.md", "readme.md", "README.txt", "CLAUDE.md"):
        p = Path(folder) / name
        try:
            if p.is_file():
                return " ".join(p.read_text(encoding="utf-8", errors="replace")[:README_CHARS].split())
        except OSError:
            continue
    return ""


# ---------------------------------------------------------------------------
# The model
# ---------------------------------------------------------------------------

_RULES = (
    "Write ONE sentence of 12 to 20 words saying what the project does and why it matters, "
    "shaped like 'Turning bike shop repair requests into booked jobs and ordered parts, so no bike waits on the bench'. "
    "Name the real subjects (products, customers, documents), but never as a list of topics or features. "
    "Weight each theme by how much of the history it takes; leave out one-off detours. "
    "Plain words, no quotes, no label, no colon, no full stop at the end. "
    "Use the project's name only when it helps. "
    "Describe the work itself; never mention sessions, the history, the folder or the person. "
    "Reply with the line only."
)

FULL_SYSTEM = "You describe a person's software or writing project in one line for a hover tooltip. " + _RULES

UPDATE_SYSTEM = (
    "You keep a one-line project description current for a hover tooltip. "
    "You get the current line and the sessions started since it was written. "
    "If the new work does not change what the project is about, reply with the current line exactly. "
    "If it does, reply with the smallest edit that covers it. " + _RULES
)


def _shown_name(project: str) -> str:
    """The name the person gave the project, which can differ from its folder."""
    try:
        n = _cfg._load_project_names().get(project)
    except Exception:
        return ""
    return n.strip() if isinstance(n, str) else ""


def full_prompt(name: str, names: str, openings: str, readme: str, shown_name: str = "") -> str:
    parts = [f"Project folder name: {name}"]
    if shown_name and shown_name != name:
        parts.append(f"The project is called {shown_name}; use that name, never the folder name")
    if readme:
        parts.append("Its README begins:\n" + readme)
    parts.append("Every session in it, oldest first:\n" + (names or "(none)"))
    if openings:
        parts.append("How some of the larger sessions opened, in the person's own words:\n" + openings)
    return "\n\n".join(parts)


def update_prompt(current: str, names: str, openings: str) -> str:
    parts = [f"Current line: {current}", "New sessions since it was written:\n" + (names or "(none)")]
    if openings:
        parts.append("How the larger new sessions opened:\n" + openings)
    return "\n\n".join(parts)


_LABEL = re.compile(r"^\s*(description|line|project|summary)\s*:\s*", re.I)
_GENERIC = {"project", "projects", "app", "application", "codebase", "tool", "repo", "repository",
            "a", "an", "the", "software", "code", "work", "files"}


def clean_line(raw: str, max_words: int = MAX_WORDS) -> str | None:
    """The model's reply as a line fit to show, or None."""
    if not raw:
        return None
    lines = [ln.strip() for ln in raw.strip().splitlines() if ln.strip()]
    if not lines:
        return None
    line = _LABEL.sub("", lines[0]).strip().strip("\"'`*").strip()
    line = line.rstrip(".").strip()
    words = line.split()
    if not 2 <= len(words) <= max_words or len(line) > MAX_CHARS * 2:
        return None
    if all(w.lower().strip(",;:") in _GENERIC for w in words):
        return None
    if line.lower().startswith(("i ", "i'm", "sorry", "here is", "here's", "sure")):
        return None
    return line


_API_MODELS = {"haiku": "claude-haiku-4-5-20251001"}   # others go through the CLI, which names them itself


def ask_model(system: str, prompt: str, model: str = "haiku", effort: str = "low", timeout: float = 120) -> str | None:
    """Haiku, effort low: the API when a key is set, else the Claude CLI with
    no saved session, run in the hidden utility folder so no project appears."""
    if os.environ.get("ANTHROPIC_API_KEY") and model in _API_MODELS:
        try:
            import anthropic
            resp = anthropic.Anthropic().messages.create(
                model=_API_MODELS[model], max_tokens=300, system=system,
                messages=[{"role": "user", "content": prompt}])
            return resp.content[0].text
        except Exception as e:
            log.info("project_descriptions: API call failed: %s", e)
    import subprocess
    try:
        from .platform_utils import NO_WINDOW
        Path(_cfg._SYSTEM_UTILITY_CWD).mkdir(parents=True, exist_ok=True)
        r = subprocess.run(
            ["claude", "-p", "--output-format", "text", "--max-turns", "1",
             "--model", model, "--effort", effort, "--no-session-persistence",
             "--append-system-prompt", system + " Do not use any tools."],
            input=prompt, capture_output=True, text=True, timeout=timeout,
            cwd=_cfg._SYSTEM_UTILITY_CWD, creationflags=NO_WINDOW)
    except (FileNotFoundError, subprocess.TimeoutExpired) as e:
        log.info("project_descriptions: CLI call failed: %s", e)
        return None
    if r.returncode != 0:
        log.info("project_descriptions: CLI exit %s: %s", r.returncode, (r.stderr or "")[:200])
        return None
    return r.stdout


# ---------------------------------------------------------------------------
# Help me write it: a suggestion the person asked for, never saved here
# ---------------------------------------------------------------------------

SUGGEST_SYSTEM = (
    "You help a person word the one-line description of their project, shown when they hover over it. "
    "You get the project's own README, passages from its sessions that say what it is or match what they "
    "asked, the session names, and your conversation with them so far. "
    "A good line says what the project IS and why it matters, the way its maker would explain it to a peer; "
    "a list of features is a weak line. Ground it in the sources: when the README or a passage says plainly "
    "what the project is or what problem it answers, build on that. "
    "Follow what they ask for (its focus, its words, its tone, its length). "
    "When they ask for a specific change, make it in each line and keep the rest. "
    "When they push back (weak, wrong, shallow, deeper, no), do not reword your last lines: read the sources "
    "again, find what you missed, and write lines that are clearly different from everything you offered so far. "
    "Call the project by the name they see. "
    "Describe the work itself; never mention sessions, the history, the folder or the person, and use no colon. "
    "Reply with exactly three lines, three different takes (for example: what it is; the problem it answers; "
    "what sets it apart), one per line, each 10 to 25 words unless they ask for another length, plain words, "
    "no numbering, no quotes, no label, no full stop at the end. Nothing else."
)
SUGGEST_MAX_WORDS = 40
SUGGEST_README_CHARS = 8000
SUGGEST_MODEL = "sonnet"          # on request only, so the better writer is worth its cost
SUGGEST_EFFORT = "medium"         # pushing back needs it to rethink, not reword
SUGGEST_TAKES = 3
SUGGEST_TIMEOUT_S = 60            # the person is waiting on it
PASSAGES = 14                     # passages from the sessions, at most
PASSAGE_CHARS = 1000
PER_SESSION = 2
SEARCH_BUDGET_S = 4.0             # a search past this returns what it found

_STOP = set("""a an the and or but of to in on at for with by from as is are was were be been it its this that
these those there here what which who how why when where i me my you your we our they them he she his her
not no do does did done make made let lets please just so very really more most some any all one would
should could can will look looking find read go going deeper deep session sessions say says said tell like
want wants line description describe describes describing project shorter longer short long word words write
change changed again also about into than then them get got give use used thing things kind sort bit""".split())
_DEFINES = re.compile(r"\b(is|are) (a|an|the|built|made|designed)\b|\b(lets|helps|gives) (you|people|teams|developers)\b"
                      r"|\bbuilt (for|to)\b|\bplatform\b|\bin one (line|sentence)\b", re.I)
_SKIP_USER = ("<", "Stop hook", "[VibeNode", "\u27e6VN", "You are ", "Caveat:", "[Request interrupted",
              "This session is being continued", "(Earlier in the session")
_FENCE = re.compile(r"```.*?```|\u27e6VN-[A-Z]+\u27e7.*?\u27e6/VN-[A-Z]+\u27e7", re.S)


def _keywords(text: str) -> list:
    words = re.findall(r"[A-Za-z][A-Za-z0-9+#.-]{2,}", text or "")
    out = []
    for w in words:
        w = w.strip(".-").lower()
        if len(w) >= 3 and w not in _STOP and w not in out:
            out.append(w)
    return out[:12]


def _texts_of(entry: dict) -> list:
    """The person's and the assistant's own words in one transcript line."""
    kind = entry.get("type")
    if kind not in ("user", "assistant") or entry.get("isMeta"):
        return []
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        parts = [content]
    elif isinstance(content, list):
        parts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
    else:
        return []
    out = []
    for t in parts:
        t = (t or "").strip()
        if not t or (kind == "user" and t.startswith(_SKIP_USER)):
            continue
        out.append(_FENCE.sub(" ", t))
    return out


def find_passages(project: str, names: list, words: list, *, budget_s: float = SEARCH_BUDGET_S) -> list:
    """Passages of the project's sessions that say what it is or match the
    request, best first.  Each is ``{"session", "text"}``.  A line of a
    transcript is opened only when its raw bytes hold a name or a word."""
    terms = [t for t in dict.fromkeys([n.lower() for n in names if n] + list(words)) if t]
    if not terms:
        return []
    names_l = [n.lower() for n in names if n]
    raw = [t.encode() for t in terms]
    folder = _cfg._sessions_dir(project)
    try:
        files = sorted(folder.glob("*.jsonl"), key=lambda f: f.stat().st_mtime, reverse=True)
    except OSError:
        return []
    deadline = time.monotonic() + budget_s
    scored = []
    for f in files:
        if time.monotonic() > deadline:
            break
        try:
            fh = f.open("rb")
        except OSError:
            continue
        with fh:
            for line in fh:
                low = line.lower()
                if b'"type":"tool_result"' in low[:4000] or not any(t in low for t in raw):
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                for text in _texts_of(entry):
                    for para in re.split(r"\n\s*\n", text):
                        para = " ".join(para.split())
                        if len(para) < 60:
                            continue
                        pl = para.lower()
                        named = any(n in pl for n in names_l)
                        hits = sum(1 for w in words if w in pl)
                        score = hits + (3 if named else 0) + (4 if named and _DEFINES.search(para) else 0)
                        if score >= 3:
                            scored.append((score, f.stem, para[:PASSAGE_CHARS]))
    scored.sort(key=lambda x: -x[0])
    out, per, seen = [], {}, set()
    for score, sid, para in scored:
        key = para[:120]
        if key in seen or per.get(sid, 0) >= PER_SESSION:
            continue
        seen.add(key)
        per[sid] = per.get(sid, 0) + 1
        out.append({"session": sid, "text": para})
        if len(out) >= PASSAGES:
            break
    return out


def _readme_long(project: str, chars: int = SUGGEST_README_CHARS) -> str:
    folder = _cfg._decode_project(project)
    for name in ("README.md", "readme.md", "README.txt", "CLAUDE.md"):
        p = Path(folder) / name
        try:
            if p.is_file():
                return p.read_text(encoding="utf-8", errors="replace")[:chars].strip()
        except OSError:
            continue
    return ""


def suggest_prompt(name: str, names: str, openings: str, current: str, previous: str, ask: str,
                   *, shown_name: str = "", readme: str = "", passages: list | None = None,
                   turns: list | None = None) -> str:
    parts = [f"Project folder name: {name}"]
    if shown_name and shown_name != name:
        parts.append(f"The name the person sees for it: {shown_name}; use it, never the folder name")
    if current:
        parts.append(f"The line it shows now: {current}")
    if readme:
        parts.append("Its README:\n" + readme)
    if passages:
        parts.append("Passages from its sessions that match the request, best first:\n"
                     + "\n".join("- " + p["text"] for p in passages))
    parts.append("Its sessions, oldest first:\n" + (names or "(none)"))
    if openings:
        parts.append("How some of the larger sessions opened:\n" + openings)
    if turns:
        convo = []
        for t in turns:
            if t.get("ask"):
                convo.append("Person: " + t["ask"])
            for line in t.get("suggestions") or ([t["suggestion"]] if t.get("suggestion") else []):
                convo.append("You: " + line)
        if convo:
            parts.append("Your conversation so far:\n" + "\n".join(convo))
    elif previous:
        parts.append(f"Your last suggestion: {previous}")
    parts.append("What the person wants now: " + (ask.strip() or "Write a good line from the sources."))
    return "\n\n".join(parts)


def _clean_turns(turns) -> list:
    """The conversation as ``[{"ask", "suggestions"}]``; a turn with one
    ``suggestion`` (an older page) counts as a list of one."""
    out = []
    for t in (turns or [])[-12:]:
        if not isinstance(t, dict):
            continue
        a = t.get("ask") if isinstance(t.get("ask"), str) else ""
        lines = t.get("suggestions") if isinstance(t.get("suggestions"), list) else [t.get("suggestion")]
        lines = [x[:400] for x in lines if isinstance(x, str) and x.strip()][:SUGGEST_TAKES]
        if a or lines:
            out.append({"ask": a[:2000], "suggestions": lines})
    return out


def clean_lines(raw: str, max_words: int = SUGGEST_MAX_WORDS) -> list:
    """Every usable line of a reply, numbering and bullets taken off, no repeats."""
    out = []
    for ln in (raw or "").splitlines():
        ln = re.sub(r"^\s*(?:[-*\u2022]|\d+[.)]|take\s*\d+\s*[:.)-])\s*", "", ln, flags=re.I)
        line = clean_line(ln, max_words=max_words)
        if line and line.lower() not in (x.lower() for x in out):
            out.append(line)
    return out[:SUGGEST_TAKES]


def suggest_lines(project: str, ask: str, *, current: str = "", previous: str = "", shown_name: str = "",
                  turns=None, ask_model_fn=None) -> list:
    """Up to three takes written to the person's request.  Nothing is saved:
    the person takes one into the box and saves it themselves."""
    ask_model_fn = ask_model_fn or (lambda system, prompt: ask_model(system, prompt, model=SUGGEST_MODEL,
                                                                     effort=SUGGEST_EFFORT, timeout=SUGGEST_TIMEOUT_S))
    turns = _clean_turns(turns)
    rows = _sessions(project)
    name = Path(_cfg._decode_project(project)).name or project
    ask = (ask or "")[:2000]
    words = _keywords(" ".join([ask] + [t["ask"] for t in turns]))
    try:
        passages = find_passages(project, [shown_name or _shown_name(project), name], words)
    except Exception as e:
        log.info("project_descriptions: session search failed: %s", e)
        passages = []
    prompt = suggest_prompt(name, _names_block(rows), _openings_block(project, pick_openers(rows, 6)),
                            current, previous, ask, shown_name=shown_name or _shown_name(project), readme=_readme_long(project),
                            passages=passages, turns=turns)
    raw = ask_model_fn(SUGGEST_SYSTEM, prompt)
    lines = clean_lines(raw or "")
    if raw and not lines:   # a reply in the wrong shape gets one more try; a failed or timed-out call does not
        lines = clean_lines(ask_model_fn(SUGGEST_SYSTEM, prompt + "\n\nReply with three plain lines only.") or "")
    return lines


def suggest(project: str, ask: str, **kw) -> str | None:
    lines = suggest_lines(project, ask, **kw)
    return lines[0] if lines else None


# ---------------------------------------------------------------------------
# Deciding and writing
# ---------------------------------------------------------------------------

def due(rec: dict | None, sessions: int, now: float) -> str | None:
    """``"full"``, ``"update"`` or None for a project with ``sessions``."""
    if sessions < MIN_SESSIONS:
        return None
    if not rec:
        return "full"
    if rec.get("by") == "you":
        return None
    if now - float(rec.get("full_at") or 0) > FULL_EVERY_S:
        return "full"
    if sessions - int(rec.get("sessions") or 0) >= UPDATE_AFTER:
        return "update"
    return None


def describe(project: str, kind: str = "full", *, ask=None, now: float | None = None) -> str | None:
    """Write (``kind="full"``) or update one project's line and save it.
    Returns the saved line, or None when the model gave nothing usable."""
    ask = ask or ask_model
    now = time.time() if now is None else now
    rows = _sessions(project)
    rec = load().get(project) or {}
    if rec.get("by") == "you":
        return rec.get("text")
    if kind == "update" and rec.get("text"):
        since = float(rec.get("at") or 0)
        new = [r for r in rows if (r.get("sort_ts") or r.get("effective_ts") or 0) > since] or rows[-UPDATE_AFTER:]
        prompt = update_prompt(rec["text"], _names_block(new), _openings_block(project, pick_openers(new, 4)))
        line = clean_line(ask(UPDATE_SYSTEM, prompt) or "")
        full = False
    else:
        name = Path(_cfg._decode_project(project)).name or project
        prompt = full_prompt(name, _names_block(rows), _openings_block(project, pick_openers(rows)), _readme(project),
                             shown_name=_shown_name(project))
        line = clean_line(ask(FULL_SYSTEM, prompt) or "")
        full = True
    if not line:
        return None
    # The same count the writer compares against (every transcript file).
    _record(project, line, _session_count(project), full, now)
    log.info("project_descriptions: %s (%s) -> %r", project, "full" if full else "update", line)
    return line


# ---------------------------------------------------------------------------
# The writer thread
# ---------------------------------------------------------------------------

def _session_count(project: str) -> int:
    from shared.paths import is_sync_conflict_copy
    d = _cfg._CLAUDE_PROJECTS / project
    try:
        return sum(1 for f in d.glob("*.jsonl") if not is_sync_conflict_copy(f.name))
    except OSError:
        return 0


class Describer:
    def __init__(self, *, ask=None, clock=time.time, tick_seconds: float = TICK_SECONDS):
        self.ask = ask
        self.clock = clock
        self.tick_seconds = tick_seconds
        self.failed: dict = {}          # project -> when its last write failed
        self._stop = threading.Event()
        self.wake = threading.Event()
        self._thread = None

    def next_project(self):
        """The project to write next and how, or None.  New projects first,
        then the one with most sessions waiting."""
        from .auto_namer import _project_dirs
        now = self.clock()
        recs = load()
        best = None
        for project in _project_dirs(_cfg._CLAUDE_PROJECTS):
            if project in self.failed and now - self.failed[project] < RETRY_AFTER_S:
                continue
            n = _session_count(project)
            kind = due(recs.get(project), n, now)
            if not kind:
                continue
            rank = (kind == "full" and project not in recs, n - int((recs.get(project) or {}).get("sessions") or 0))
            if best is None or rank > best[0]:
                best = (rank, project, kind)
        return (best[1], best[2]) if best else None

    def tick(self):
        pick = self.next_project()
        if not pick:
            return None
        project, kind = pick
        try:
            line = describe(project, kind, ask=self.ask, now=self.clock())
        except Exception as e:
            log.warning("project_descriptions: %s failed: %s", project, e)
            line = None
        if not line:
            self.failed[project] = self.clock()
        return project, kind, line

    def _run(self):
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:
                log.exception("project_descriptions: tick failed")
            self.wake.wait(self.tick_seconds)
            self.wake.clear()

    def start(self):
        if self._thread and self._thread.is_alive():
            return self._thread
        self._thread = threading.Thread(target=self._run, name="project-describer", daemon=True)
        self._thread.start()
        return self._thread

    def stop(self):
        self._stop.set()
        self.wake.set()


_describer: Describer | None = None


def _wake() -> None:
    if _describer is not None:
        _describer.failed.clear()
        _describer.wake.set()


def start_describer(app=None) -> Describer | None:
    """Called from ``create_app`` inside ``if not testing``."""
    global _describer
    if os.environ.get("VIBENODE_PROJECT_DESCRIPTIONS", "1") == "0":
        log.info("project_descriptions: off (VIBENODE_PROJECT_DESCRIPTIONS=0)")
        return None
    if _describer is None:
        _describer = Describer()
    _describer.start()
    return _describer
