"""The bar: what done means for a piece of work, set before the work starts.

A session that changes files says, before its first edit, what done means and
what will prove it::

    **Done means:** the importer skips blank rows.
    **Proof:**
    - `pytest tests/test_importer.py` passes
    - Look: the import page lists twelve rows

A proof is a command in backticks, or a line that starts ``Look:`` for
something seen in the running app or in a picture.  Nothing else can be
checked by a rule, so nothing else counts as a proof.

It is said by piping those lines into ``done_bar.py set``, in the same
message as the first edit and ahead of it.  The command changes nothing: it
reads the lines back, and the call and its answer are then in the history.
The same lines written in a reply count too, wherever the history holds them
as words that were said; a model's words ahead of a tool call are often kept
only as a retelling of its reasoning, which states nothing, and that is why
the command is the way a session is told to use.

Two rules read it at the end of a turn, and both start by recording only.

**Done means** (preference ``smart_start_bar``).  The statement is read from
the session's own history file, the one record a session does not write by
hand, so the bar that counts is the first one stated for the work.

- Work that changed files with no bar stated is reported.
- A summary that says done needs every standing proof shown by a run made
  after the last edit: the command, run and passing, or for a ``Look:`` a
  step that looked at the app or a picture.
- A later statement may add proofs freely.  One that leaves a proof out
  records a change with its reason; the proof left out still stands until
  the user approves the change (the summary carries an Approve button, and
  only the user's own message answers it).
- The work ends when a summary that says done ends a turn.  The next edit
  starts new work and needs its own bar.

**Pipeline by rule** (preference ``smart_start_depth``).  Code Pipeline's
depth rule (``features/pipeline/depth.py``) is run on the session's own
edits: the files they reached, the lines they added and removed.  A change it
grades full depth may not end on a plain done; it needs a delivery by Code
Pipeline after the last edit.  The working tree is shared, so the rule reads
the session's edit calls, never a diff against the last commit: a diff would
count every other session's uncommitted work as this one's.

The summary's ``bar`` block (the bar, each proof's state, each change with its
reason and whether it was approved) is built here from the record and put on
the summary by the summary check, so it cannot be misreported.

Each preference is ``observe`` (the default: record in
``data/smart_start_watch.jsonl``, refuse nothing), ``enforce`` or ``off``.
Kill switch: ``VIBENODE_SMART_START=0``.  It fails OPEN everywhere: no history
file, a fault here, and the turn ends as before.

Stated limits: an edit made by a shell command or by a sub-agent is not seen;
a whole file written counts every line as added, so rewriting a file grades
at least as deep as the real change; a proof is matched by its command text,
so a command that proves little passes as easily as one that proves much; the
history file belongs to the same user account, so this is a record to read,
not a lock.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[2]
MODES = ("off", "observe", "enforce")
PREF_BAR = "smart_start_bar"
PREF_DEPTH = "smart_start_depth"
EDIT_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})
SHELLS = frozenset({"Bash", "PowerShell"})
OUTPUT_KEPT = 6000      # the end of a run's output: a test runner's verdict is its last lines
MAX_PROOFS = 12         # proofs read from one statement
APPROVAL_PREFIX = "bar-"
_GIT_TIMEOUT_S = 15



def set_command() -> str:
    """The command that states a bar, with absolute forward-slash paths in
    double quotes so bash, cmd and PowerShell all run it from any folder."""
    exe = Path(sys.executable or "python")
    if exe.name.lower() == "pythonw.exe" and (exe.parent / "python.exe").exists():
        exe = exe.parent / "python.exe"
    return '"%s" "%s" set' % (exe.as_posix(), Path(__file__).resolve().as_posix())


# What every session is told (appended to the launch instructions while the
# bar rule is not off).
INSTRUCTIONS = (
    "\nTHE BAR: SAY WHAT DONE MEANS BEFORE YOUR FIRST EDIT. On work that changes files, state the bar in "
    "the same message as your first edit, as the tool call ahead of that edit (no extra step: both calls "
    "go out together). Pipe these lines into the command:\n"
    + set_command() + " <<'BAR'\n"
    "**Done means:** <one sentence: what will be true when this is finished>\n"
    "**Proof:**\n"
    "- `<a command that shows it>` <what it shows>\n"
    "- Look: <what you will look at in the running app or a picture>\n"
    "BAR\n"
    "Run it by itself, with nothing chained before or after. Each proof is a command in backticks or starts "
    "with \"Look:\". The command changes nothing; it reads the bar back, and that puts it in your history. "
    "Words written ahead of a tool call are often not kept as said, so do not rely on writing the bar in "
    "your reply. At the end, a summary that says done "
    "needs each proof shown by a run AFTER your last edit: that command, run and passing, or for a Look a "
    "step that looked. The first bar stands: you may add proofs by stating the bar again with more; "
    "leaving one out is a change with its reason (add a line \"**Why it changed:** <reason>\"), and the "
    "proof you left out still counts until the user approves the change on the summary. The bar is read "
    "from your own history and shown on every summary of the work; the work ends when a done summary "
    "ends a turn, and the next edit needs a new bar.\n")

# The same, in one line, for the note that rides with the user's message.
REMINDER = ("If this turn changes files, state the bar first, as the tool call ahead of your first edit: pipe "
            "\"**Done means:** <one sentence>\" then \"**Proof:**\" and a list where each item is a "
            "`command in backticks` or starts with \"Look:\" into " + set_command() + " <<'BAR' ... BAR, "
            "run by itself.\n")


def mode(pref: str) -> str:
    """``off`` / ``observe`` / ``enforce`` for one of the two rules."""
    if os.environ.get("VIBENODE_SMART_START", "1") == "0":
        return "off"
    try:
        from shared.config import get_kanban_config
        m = get_kanban_config().get(pref, "observe")
    except Exception:   # noqa: BLE001 - no preference file reads as the starting mode
        return "observe"
    return m if m in MODES else "observe"


# ── Reading a statement ────────────────────────────────────────────────────

_FENCE = re.compile(r"(?ms)^[ \t]*(`{3,}|~{3,}).*?^[ \t]*\1[ \t]*$")
_LEAD = r"^[ \t>]*(?:[-*+][ \t]+)?[*_# \t]*"
_MEANS = re.compile(_LEAD + r"done[ \t]+means[*_ \t]*:[*_ \t]*(?P<v>\S.*?)[*_ \t]*$", re.I | re.M)
_PROOF = re.compile(_LEAD + r"proofs?[*_ \t]*:[*_ \t]*(?P<v>.*?)[*_ \t]*$", re.I | re.M)
_WHY = re.compile(_LEAD + r"why[ \t]+(?:it|the[ \t]+bar)[ \t]+changed[*_ \t]*:[*_ \t]*(?P<v>\S.*?)[*_ \t]*$",
                  re.I | re.M)
_ITEM = re.compile(r"^[ \t]*(?:[-*+]|\d+[.)])[ \t]+(?P<v>\S.*?)[ \t]*$")
_TICK = re.compile(r"`([^`\n]+)`")
_LOOK = re.compile(r"^[*_ \t]*look[*_ \t]*:[*_ \t]*(?P<v>\S.*)$", re.I)
_PROOF_WITHIN_LINES = 6   # the proof list belongs to the sentence right above it


def _clean(text: str) -> str:
    return " ".join((text or "").split()).strip()


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def _proof_of(raw: str) -> Optional[dict]:
    """One proof line as a check a rule can settle, or None."""
    look = _LOOK.match(raw)
    if look:
        what = _clean(look.group("v"))
        return {"kind": "look", "what": "Look: " + what, "key": "look:" + _norm(what)} if _norm(what) else None
    tick = _TICK.search(raw)
    if tick and tick.group(1).strip():
        cmd = _clean(tick.group(1))
        return {"kind": "run", "cmd": cmd, "what": _clean(raw), "key": "run:" + cmd}
    return None


def parse_statement(text: str) -> Optional[dict]:
    """``{means, checks, bad, why}`` when *text* states a bar, else None.

    Fenced blocks are left out first: a summary, a quoted example or a file's
    content inside a fence is never a statement."""
    if not text or "means" not in text.lower():
        return None
    plain = _FENCE.sub("", text)
    m = _MEANS.search(plain)
    if not m:
        return None
    rest = plain[m.end():]
    p = _PROOF.search(rest)
    if not p or rest[:p.start()].count("\n") > _PROOF_WITHIN_LINES:
        return None
    items = [p.group("v")] if p.group("v").strip() else []
    started = bool(items)
    for ln in rest[p.end():].split("\n")[1:]:
        it = _ITEM.match(ln)
        if it:
            items.append(it.group("v"))
            started = True
        elif not ln.strip() and not started:
            continue
        else:
            break
    checks, bad, seen = [], [], set()
    for raw in items[:MAX_PROOFS]:
        c = _proof_of(raw)
        if c is None:
            bad.append(_clean(raw)[:160])
        elif c["key"] not in seen:
            seen.add(c["key"])
            checks.append(c)
    why = _WHY.search(plain)
    return {"means": _clean(m.group("v")), "checks": checks, "bad": bad,
            "why": _clean(why.group("v")) if why else ""}


# ── The work, read from the session's history ──────────────────────────────

@dataclass
class Work:
    """One piece of work: from its first edit or its bar, whichever came
    first, until a summary that says done ends a turn."""
    stated: bool = False
    stated_at: int = -1       # where in the history the first statement was made
    late: bool = False        # the bar was stated after the first edit
    means: str = ""
    reworded: str = ""        # a later statement's sentence, when it differs (shown, never judged)
    bad: list = field(default_factory=list)       # proof lines no rule can settle
    checks: list = field(default_factory=list)    # {key, kind, what, cmd?, added, dropped}
    changes: list = field(default_factory=list)   # {id, what, reason, approved}
    edits: list = field(default_factory=list)     # {seq, tool, path, input}: edits that went through
    runs: list = field(default_factory=list)      # {seq, tool, detail, ok, output}
    last_edit: int = -1

    def any(self) -> bool:
        return self.stated or bool(self.edits)


# A file the session keeps for itself (a mockup, a plan, a temp script) is not the work.
_OWN_FILE = re.compile(r"(?:^|[\\/])(?:scratch|plans|temp|tmp|\.claude)[\\/]", re.I)
_TUID = re.compile(r'"tool_use_id"\s*:\s*"([^"]+)"')
_SUMMARY_CHECK = re.compile(r"(?<![\w])handoff_check\b")
# This file's own ``set`` command, run by itself with the bar as a here-document
# (optionally after one ``cd <folder> &&``): its answer is the statement, read
# back.  Anything chained before or after it is not a statement, so a command
# that only tries the program, or prints a bar among other output, sets none.
_BAR_SET = re.compile(
    r"\A\s*(?:cd\s+(?:\"[^\"\n]*\"|'[^'\n]*'|[^\s;&|]+)\s*&&\s*)?"
    r"[^\n;&|<>]*?(?<![\w])done_bar(?:\.py)?[\"']?\s+set\s*"
    r"<<-?\s*(['\"]?)(\w+)\1[ \t]*\n.*?\n[ \t]*\2\s*\Z", re.S)
_APPROVE = re.compile(r"^\W*Approve\s+(" + re.escape(APPROVAL_PREFIX) + r"[0-9a-f]{8})\b")
_HIDDEN_NOTE = re.compile(r"⟦VN-(?:MOBILE|NOTE)⟧.*?⟦/VN-(?:MOBILE|NOTE)⟧", re.S)
_LOOK_TOOL = re.compile(r"browser|playwright|chrom|puppeteer|selenium|screenshot|preview", re.I)
_LOOK_CMD = re.compile(r"playwright|chromium|chrome|puppeteer|selenium|screenshot|/api/preview", re.I)
_PICTURE = re.compile(r"\.(?:png|jpe?g|webp|gif)\b", re.I)
# Asking a browser its version, finding it, or installing it looks at nothing.
_NOT_A_LOOK = re.compile(r"--version\b|^\s*(?:which|where|command\s+-v|type)\s|\bpip3?\s+(?:show|install|list|download)\b"
                         r"|\bplaywright\s+install\b|\bnpm\s+(?:i|install|ls|list)\b", re.I)


def _change_id(key: str, reason: str) -> str:
    return "c" + hashlib.sha1((key + "\n" + reason).encode("utf-8", "replace")).hexdigest()[:6]


def _change(work: Work, cid: str) -> Optional[dict]:
    return next((c for c in work.changes if c["id"] == cid), None)


def pending(work: Work) -> list:
    """The changes the user has not approved."""
    return [c for c in work.changes if not c["approved"]]


def approval_id(work: Work) -> str:
    """One id for the whole set of changes waiting: an approval answers exactly
    the changes it was shown, so a change added later needs its own."""
    ids = sorted(c["id"] for c in pending(work))
    if not ids:
        return ""
    return APPROVAL_PREFIX + hashlib.sha1("|".join(ids).encode("ascii")).hexdigest()[:8]


def _state(work: Work, st: dict, at: int = -1) -> None:
    """Apply one statement: the first sets the bar, a later one may only add
    to it; what it leaves out becomes a change that waits for the user."""
    if not work.stated:
        work.stated = True
        work.stated_at = at
        work.means = st["means"]
        work.bad = list(st["bad"])
        work.checks = [dict(c, added=False, dropped="") for c in st["checks"]]
        return
    work.bad = list(st["bad"])     # the latest statement is the one whose form is judged
    now = {c["key"] for c in st["checks"]}
    have = {c["key"] for c in work.checks}
    for c in st["checks"]:
        if c["key"] not in have:
            work.checks.append(dict(c, added=True, dropped=""))
    for c in work.checks:
        ch = _change(work, c["dropped"]) if c["dropped"] else None
        if c["key"] in now:
            if ch is not None and not ch["approved"]:      # put back: the change is withdrawn
                work.changes.remove(ch)
                c["dropped"] = ""
            continue
        if ch is not None and (ch["approved"] or not st["why"] or st["why"] == ch["reason"]):
            continue
        if ch is not None:                                 # the same change, with a new reason
            work.changes.remove(ch)
        cid = _change_id(c["key"], st["why"])
        work.changes.append({"id": cid, "what": c["what"], "reason": st["why"], "approved": False})
        c["dropped"] = cid
    if _norm(st["means"]) != _norm(work.means):
        work.reworded = st["means"]


def _approve(work: Work, aid: str) -> None:
    if aid and aid == approval_id(work):
        for c in work.changes:
            c["approved"] = True


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text") or "" for b in content
                         if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str))
    return ""


def _card_of(text: str) -> Optional[dict]:
    try:
        from engine import handoff_rules
        card, _prose, err = handoff_rules.extract(text)
    except Exception:   # noqa: BLE001
        return None
    return card if isinstance(card, dict) and not err else None


def _closing_card(tool_use_id: str) -> Optional[dict]:
    """The summary a turn ended on at its passing check, when it ended there."""
    try:
        from shared import card_refs
        name = card_refs.closing_ref(tool_use_id)
        return card_refs.load(name) if name else None
    except Exception:   # noqa: BLE001
        return None


def _automated(text: str, row: dict) -> bool:
    if row.get("isMeta") or row.get("isCompactSummary"):
        return True
    try:
        from shared.transcripts import automated_source
        return bool(automated_source(text))
    except Exception:   # noqa: BLE001
        return text.lstrip().startswith(("<", "[VibeNode"))


def read(path) -> Work:
    """The open work in the history file at *path*.

    The whole file is read, so a bar stated before the conversation was
    compacted still counts.  A tool result is parsed only when it answers a
    call this reader follows (an edit, a shell command, a look), so a long
    file of large outputs costs one pass over its text."""
    work = Work()
    calls: dict = {}
    card = None           # a summary waiting to see whether it ended its turn
    try:
        fh = open(path, encoding="utf-8", errors="replace")
    except OSError:
        return work
    with fh:
        for seq, line in enumerate(fh):
            if '"tool_result"' in line:
                ids = _TUID.findall(line)
                if ids and not any(i in calls for i in ids):
                    continue
            elif '"assistant"' not in line and '"user"' not in line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict) or row.get("isSidechain"):
                continue
            kind = row.get("type")
            msg = row.get("message") if isinstance(row.get("message"), dict) else {}
            content = msg.get("content")
            if kind == "assistant":
                for b in content if isinstance(content, list) else ():
                    if not isinstance(b, dict):
                        continue
                    if b.get("type") == "text" and isinstance(b.get("text"), str):
                        text = b["text"]
                        if "```handoff" in text:
                            card = _card_of(text)
                            continue
                        st = parse_statement(text)
                        if st:
                            _state(work, st, seq)
                    elif b.get("type") == "tool_use":
                        name, tid = str(b.get("name") or ""), b.get("id")
                        inp = b.get("input") if isinstance(b.get("input"), dict) else {}
                        if not tid:
                            continue
                        if name in EDIT_TOOLS:
                            calls[tid] = {"t": "edit", "seq": seq, "tool": name, "input": inp,
                                          "path": str(inp.get("file_path") or inp.get("notebook_path") or "")}
                        elif name in SHELLS:
                            calls[tid] = {"t": "run", "seq": seq, "tool": name,
                                          "detail": str(inp.get("command") or "")}
                        elif _LOOK_TOOL.search(name) or (name == "Read" and _PICTURE.search(str(inp.get("file_path") or ""))):
                            calls[tid] = {"t": "run", "seq": seq, "tool": name,
                                          "detail": str(inp.get("file_path") or inp.get("url") or "")}
                continue
            if kind != "user":
                continue
            results = [b for b in content if isinstance(b, dict) and b.get("type") == "tool_result"] \
                if isinstance(content, list) else []
            for b in results:
                call = calls.pop(b.get("tool_use_id"), None)
                if call is None:
                    continue
                ok = not b.get("is_error")
                if call["t"] == "edit":
                    if ok and call["path"] and not _OWN_FILE.search(call["path"]) \
                            and not call["path"].replace("\\", "/").startswith("/tmp/"):
                        work.edits.append({"seq": call["seq"], "tool": call["tool"], "path": call["path"],
                                           "input": call["input"]})
                        work.last_edit = call["seq"]
                    continue
                if _SUMMARY_CHECK.search(call["detail"]):
                    ended = _closing_card(b.get("tool_use_id"))
                    if ended is not None and str(ended.get("type") or "").lower() == "done":
                        work, card = Work(), None
                    continue                      # writing the summary proves nothing
                if call["tool"] in SHELLS and _BAR_SET.match(call["detail"]):
                    st = parse_statement(_text_of(b.get("content"))) if ok else None
                    if st:
                        _state(work, st, call["seq"])
                    continue                      # stating the bar proves nothing either
                work.runs.append({"seq": call["seq"], "tool": call["tool"], "detail": call["detail"], "ok": ok,
                                  "output": _text_of(b.get("content"))[-OUTPUT_KEPT:]})
            if results:
                continue
            said = _text_of(content)
            if not said.strip():
                continue
            if card is not None:
                ended, card = card, None
                if not said.lstrip().startswith("Stop hook feedback") and str(ended.get("type") or "").lower() == "done":
                    work = Work()
                    continue
            if said.lstrip().startswith("Stop hook feedback") or _automated(said, row):
                continue
            m = _APPROVE.match(_HIDDEN_NOTE.sub("", said).strip())
            if m:
                _approve(work, m.group(1))
    # Late is judged by the order the calls were made in: a statement sent
    # in the same message as the first edit, ahead of it, is on time even
    # when the edit's answer came back first.
    work.late = work.stated and any(e["seq"] < work.stated_at for e in work.edits)
    return work


def transcript_path(session_id: str, cwd: str = "") -> Optional[Path]:
    """The history file of the session with this id, or None."""
    sid = (session_id or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{5,80}", sid):
        return None
    base = Path.home() / ".claude" / "projects"
    if cwd:
        try:
            from shared.paths import encode_cwd
            p = base / encode_cwd(cwd) / f"{sid}.jsonl"
            if p.is_file():
                return p
        except Exception:   # noqa: BLE001
            pass
    return next(iter(base.glob(f"*/{sid}.jsonl")), None)


_read_cache: dict = {}


def work_for(session_id: str, cwd: str = "") -> Optional[Work]:
    """The session's open work, or None when it has no history file.  One
    read per version of the file, however many rules ask."""
    path = transcript_path(session_id, cwd)
    if path is None:
        return None
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = (str(path), st.st_size, st.st_mtime_ns)
    hit = _read_cache.get("last")
    if hit and hit[0] == key:
        return hit[1]
    work = read(path)
    _read_cache["last"] = (key, work)
    return work


# ── Is a proof shown? ──────────────────────────────────────────────────────

def _failed(output: str) -> bool:
    try:
        from engine import handoff_evidence
        return handoff_evidence._failed(output or "") is not None
    except Exception:   # noqa: BLE001
        return False


def _is_look(run: dict) -> bool:
    detail = run["detail"] or ""
    if run["tool"] in SHELLS:
        return bool(_LOOK_CMD.search(detail)) and not _NOT_A_LOOK.search(detail)
    return bool(_LOOK_TOOL.search(run["tool"]) or _PICTURE.search(detail))


def proven(work: Work, check: dict) -> bool:
    """Shown by a run made after the last edit: the proof's command, run and
    passing, or for a look a step that looked at the app or a picture."""
    for r in work.runs:
        if r["seq"] <= work.last_edit or not r["ok"]:
            continue
        if check["kind"] == "run":
            if r["tool"] in SHELLS and check["cmd"] in _clean(r["detail"]) and not _failed(r["output"]):
                return True
        elif _is_look(r):
            return True
    return False


def standing(work: Work) -> list:
    """The proofs a done summary must show: every one stated, the added ones
    too, except those whose removal the user approved."""
    out = []
    for c in work.checks:
        ch = _change(work, c["dropped"]) if c["dropped"] else None
        if ch is None or not ch["approved"]:
            out.append(c)
    return out


def summary(work: Optional[Work]) -> Optional[dict]:
    """The summary's ``bar`` block, or None when the session has no open work."""
    if work is None or not work.any():
        return None
    if not work.stated:
        return {"missing": True}
    checks = []
    for c in work.checks:
        ch = _change(work, c["dropped"]) if c["dropped"] else None
        row = {"what": c["what"],
               "state": "dropped" if (ch is not None and ch["approved"]) else
                        "proven" if proven(work, c) else "not_proven"}
        if c["added"]:
            row["added"] = True
        checks.append(row)
    out = {"means": work.means, "checks": checks}
    if work.late:
        out["late"] = True
    if work.reworded:
        out["reworded"] = work.reworded
    if work.bad:
        out["unreadable"] = list(work.bad)
    if work.changes:
        out["changes"] = [{"what": c["what"], "reason": c["reason"], "approved": c["approved"]}
                          for c in work.changes]
    return out


def approval(work: Optional[Work]) -> Optional[dict]:
    """The summary's Approve band for the changes that wait on the user, in
    fixed words: what is approved is read from the record, never retold."""
    if work is None or not pending(work):
        return None
    waits = pending(work)
    n = len(waits)
    each = "; ".join(f"{c['what']} (reason given: {c['reason'] or 'none'})" for c in waits)
    return {
        "id": approval_id(work),
        "what": f"Lower this work's bar: leave out {n} proof{'s' if n != 1 else ''} it was started with",
        "answer": (f"The work was started with a bar and now asks to leave out {n} of its proofs. Until this "
                   "is approved, each one still has to be shown before a summary may say done."),
        "explained": ("## What this is\n\nBefore its first edit the session said what done means and what "
                      "would prove it. It now wants to finish without part of that proof.\n\n"
                      "## What is being left out\n\n" + "\n".join(f"- {c['what']}. Reason given: {c['reason'] or 'none'}"
                                                                 for c in waits) +
                      "\n\n## What approving does\n\nThe proofs listed above stop counting for this work. "
                      "Everything else on the bar still has to be shown. Leave it unapproved and the "
                      "session has to run them."),
        "full_answer": ("The bar is read from the session's own history, so the first one stated is the one "
                        "that counts. Adding a proof needs no approval. Leaving one out is recorded with "
                        "its reason and waits here.\n\nLeft out: " + each + "."),
    }


def attach(card: dict, work: Optional[Work]) -> dict:
    """*card* with its ``bar`` block (and the Approve band while a change
    waits) as the record has them.  Whatever the draft said under ``bar`` is
    replaced: the block is evidence, not the session's words."""
    if not isinstance(card, dict):
        return card
    out = dict(card)
    block = summary(work)
    if block is None:
        out.pop("bar", None)
    else:
        out["bar"] = block
    band = approval(work)
    mine = isinstance(out.get("approval"), dict) and str(out["approval"].get("id") or "").startswith(APPROVAL_PREFIX)
    if band is not None and (mine or "approval" not in out):
        out["approval"] = band
    elif band is None and mine:
        out.pop("approval", None)
    return out


# ── Pipeline by rule: the depth of the session's own edits ─────────────────

def _git(root: Path, *args, stdin: str = None) -> str:
    try:
        r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=_GIT_TIMEOUT_S, input=stdin)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout if r.returncode in (0, 1) else ""


_roots: dict = {}


def _place(path: str):
    """``(root, relative path)`` of an edited file in its git repository, or
    None outside one.  A private working copy is a checkout of its project,
    so a file edited there has the path it has in the project."""
    p = Path(path)
    folder = str(p.parent)
    if folder not in _roots:
        top = _git(p.parent, "rev-parse", "--show-toplevel").strip() if p.parent.is_dir() else ""
        _roots[folder] = Path(top) if top else None
    root = _roots[folder]
    if root is None:
        return None
    try:
        return root, Path(os.path.realpath(p)).relative_to(os.path.realpath(root)).as_posix()
    except (ValueError, OSError):
        return None


def _line_changes(old: str, new: str):
    a, b = (old or "").splitlines(), (new or "").splitlines()
    added, removed = [], []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag in ("replace", "delete"):
            removed += a[i1:i2]
        if tag in ("replace", "insert"):
            added += b[j1:j2]
    return added, removed


def _edit_lines(edit: dict):
    """(added, removed) lines of one edit call, from what the call itself said."""
    inp = edit.get("input") or {}
    if edit["tool"] == "Edit":
        return _line_changes(str(inp.get("old_string") or ""), str(inp.get("new_string") or ""))
    if edit["tool"] == "MultiEdit":
        added, removed = [], []
        for e in inp.get("edits") or ():
            if isinstance(e, dict):
                a, r = _line_changes(str(e.get("old_string") or ""), str(e.get("new_string") or ""))
                added += a
                removed += r
        return added, removed
    # A whole file written: every line is the session's.
    return str(inp.get("content") or inp.get("new_source") or "").splitlines(), []


def own_changes(work: Work) -> dict:
    """``{root: {files, added, removed, lines}}`` for the work's edits, files
    git ignores left out."""
    by_root: dict = {}
    for e in work.edits:
        placed = _place(e["path"])
        if placed is None:
            continue
        root, rel = placed
        slot = by_root.setdefault(root, {"files": [], "added": [], "removed": [], "lines": 0})
        if rel not in slot["files"]:
            slot["files"].append(rel)
        added, removed = _edit_lines(e)
        slot["added"] += [(rel, ln) for ln in added]
        slot["removed"] += [(rel, ln) for ln in removed]
    for root, slot in list(by_root.items()):
        ignored = set(_git(root, "check-ignore", "--stdin", stdin="\n".join(slot["files"])).split("\n"))
        keep = [f for f in slot["files"] if f not in ignored]
        slot["added"] = [x for x in slot["added"] if x[0] in keep]
        slot["removed"] = [x for x in slot["removed"] if x[0] in keep]
        slot["lines"] = len(slot["added"]) + len(slot["removed"])
        slot["files"] = sorted(keep)
        if not keep:
            del by_root[root]
    return by_root


def grade_changes(root: Path, files: list, added: list, removed: list, lines: int):
    """``('full' | 'light', reasons)`` by Code Pipeline's depth rule, from a
    change given as its parts.

    The rule's own pieces are used (its protected patterns, its marker test,
    its risk signals, its size limits); only the order they are asked in is
    repeated from ``required_depth``, and a test holds the two to the same
    answer on the same change."""
    from features.pipeline import depth as d
    patterns = list(d.DEFAULT_PROTECTED) + d.repo_protected_patterns(root)
    reasons = []
    for f in files:
        pat = d._matches(f, patterns)
        if pat:
            reasons.append(f"{f} is protected ({pat})")
        elif d._has_perf_marker(root, f):
            reasons.append(f"{f} carries a PERF-CRITICAL marker")
    code = lambda pairs: [(f, ln) for f, ln in pairs  # noqa: E731 - prose about code is not code
                          if not (f.endswith(d._PROSE_SUFFIXES) and not f.endswith(".gitignore"))]
    reasons += d.risk_signals(code(added), code(removed))
    if len(files) > d.LIGHT_MAX_FILES:
        reasons.append(f"{len(files)} files changed (light allows {d.LIGHT_MAX_FILES})")
    if lines > d.LIGHT_MAX_LINES:
        reasons.append(f"{lines} lines changed (light allows {d.LIGHT_MAX_LINES})")
    return ("full" if reasons else "light"), reasons


def depth(work: Work) -> Optional[dict]:
    """``{grade, reasons, files}`` for the work's own edits, or None when
    they reach no file a repository tracks."""
    try:
        changes = own_changes(work)
        if not changes:
            return None
        grade, reasons, files = "light", [], 0
        for root, slot in changes.items():
            g, why = grade_changes(root, slot["files"], slot["added"], slot["removed"], slot["lines"])
            files += len(slot["files"])
            reasons += why
            if g == "full":
                grade = "full"
        return {"grade": grade, "reasons": reasons, "files": files}
    except Exception:   # noqa: BLE001 - the grade never traps a turn
        return None


def pipeline_delivered(work: Work) -> bool:
    """Did Code Pipeline deliver after the last edit?  Its own delivery
    program, run and passing, by the harness's rule for what a call of it is."""
    try:
        from engine import freeform_rules as ff
    except Exception:   # noqa: BLE001
        return False
    return any(r["ok"] and r["seq"] > work.last_edit and r["tool"] in SHELLS
               and ff._is_pipeline_call(r["detail"], "deliver") for r in work.runs)


# ── What the rules say ─────────────────────────────────────────────────────

RECORD_ONLY = ("bar set late",)   # shown on the summary, counted, never refused: it cannot be undone


def says_done(card) -> bool:
    return isinstance(card, dict) and str(card.get("type") or "").lower() == "done"


def bar_findings(work: Work, card) -> list:
    """``[(what, how to put it right)]`` for the Done means rule."""
    out = []
    band = card.get("approval") if isinstance(card, dict) else None
    if isinstance(band, dict) and str(band.get("id") or "").startswith(APPROVAL_PREFIX) and band != approval(work):
        # The wording rules do not read this band, so it must be the one the record gives.
        out.append(("approve band not from the record",
                    "The Approve band for the bar is written by the summary check from your history, and the "
                    "one on this summary differs. Take \"approval\" out of the card and run the check again."))
    if not work.stated:
        if work.edits:
            out.append(("no bar", f"This work changed {len(work.edits)} file(s) with no bar set. State it now: "
                        "run this by itself, with nothing chained\n" + set_command() + " <<'BAR'\n"
                        "**Done means:** <one sentence>\n**Proof:**\n"
                        "- `<a command that shows it>` <what it shows>\n- Look: <what you will look at>\nBAR\n"
                        "Then show each proof with a run after your last edit."))
        return out
    if work.bad or not work.checks:
        out.append(("proof no rule can settle",
                    "The bar has a proof that is neither a command in backticks nor a line starting \"Look:\""
                    + (f" (\"{work.bad[0]}\")" if work.bad else " (it lists none)")
                    + ". State the bar again with every proof in one of those two forms."))
    if work.late:
        out.append(("bar set late", "The bar was stated after the first edit of this work."))
    if says_done(card):
        missing = [c for c in standing(work) if not proven(work, c)]
        if missing:
            names = "; ".join(c["what"] for c in missing[:4]) + (f" and {len(missing) - 4} more" if len(missing) > 4 else "")
            waits = [c for c in missing if c["dropped"]]
            out.append(("proof not shown",
                        f"The summary says done, but {len(missing)} proof(s) on this work's bar are not shown by a "
                        f"run after the last edit: {names}. Run them now and check they pass, or end on a "
                        "summary that is not done and says which proof is not shown."
                        + (" Leaving a proof out needs the user's approval: a summary that is not done carries "
                           "the Approve button for it." if waits else "")))
    return out


def depth_findings(work: Work, card) -> list:
    """``[(what, how to put it right)]`` for Pipeline by rule."""
    if not says_done(card) or not work.edits:
        return []
    graded = depth(work)
    if not graded or graded["grade"] != "full" or pipeline_delivered(work):
        return []
    why = "; ".join(graded["reasons"][:3]) + (f" and {len(graded['reasons']) - 3} more" if len(graded["reasons"]) > 3 else "")
    return [("full depth on a plain done",
             f"Code Pipeline's depth rule grades this change full depth ({why}), so it may not end on a plain "
             "done. Take it through Code Pipeline (code-pipeline) and deliver it, or end on a "
             "summary that is not done and says where the change stands.")]


def _work_of(facts, session_id: str = "") -> Optional[Work]:
    sid = session_id or getattr(facts, "session_id", "") or ""
    return work_for(sid, getattr(facts, "cwd", "") or "") if sid else None


def problems(facts, card=None, session_id: str = "") -> list:
    """Reasons to send the summary back, from whichever rule is enforcing
    ([] = let it end).  Never raises."""
    try:
        bar_mode, depth_mode = mode(PREF_BAR), mode(PREF_DEPTH)
        if "enforce" not in (bar_mode, depth_mode) or not isinstance(card, dict):
            return []
        work = _work_of(facts, session_id)
        if work is None:
            return []
        out = []
        if bar_mode == "enforce":
            out += [text for what, text in bar_findings(work, card) if what not in RECORD_ONLY]
        if depth_mode == "enforce":
            out += [text for _what, text in depth_findings(work, card)]
        return out
    except Exception:   # noqa: BLE001 - a rule never traps a turn
        return []


def watch_path() -> Path:
    override = os.environ.get("VIBENODE_SMART_START_WATCH_FILE")
    return Path(override) if override else ROOT / "data" / "smart_start_watch.jsonl"


_watched: dict = {}


def watch(facts, card=None, session_id: str = "") -> None:
    """Record what the rules see in a summary that was let through: one line
    per summary of work that changed files or stated a bar, with or without a
    finding, so the share of work that had a bar can be counted.  Sizes and
    the rules' own words only; the bar's text stays in the history file."""
    try:
        bar_mode, depth_mode = mode(PREF_BAR), mode(PREF_DEPTH)
        if (bar_mode == "off" and depth_mode == "off") or not isinstance(card, dict):
            return
        sid = session_id or getattr(facts, "session_id", "") or ""
        work = _work_of(facts, sid)
        if work is None or not work.any():
            return
        key = (sid, str(card.get("title") or ""), str(card.get("headline") or ""), len(work.edits), len(work.runs))
        if key in _watched:
            return
        if len(_watched) > 2000:
            _watched.clear()
        _watched[key] = True
        rec = {"ts": round(time.time(), 1), "session": sid, "type": str(card.get("type") or ""),
               "stated": work.stated, "late": work.late, "edits": len(work.edits),
               "proofs": len(work.checks), "shown": sum(1 for c in standing(work) if proven(work, c)),
               "changes": len(work.changes), "waiting": len(pending(work))}
        if bar_mode != "off":
            rec["bar"] = {"mode": bar_mode, "findings": [what for what, _t in bar_findings(work, card)]}
        if depth_mode != "off":
            graded = depth(work) if work.edits else None
            rec["depth"] = {"mode": depth_mode, "grade": graded["grade"] if graded else "",
                            "reasons": (graded["reasons"][:4] if graded else []),
                            "delivered": pipeline_delivered(work),
                            "findings": [what for what, _t in depth_findings(work, card)]}
        path = watch_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8", errors="backslashreplace") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:   # noqa: BLE001 - watching never changes a verdict
        pass


def attach_for(card: dict, session_id: str, cwd: str = "") -> dict:
    """*card* with the session's ``bar`` block, for the summary check.  The
    card comes back unchanged when the rule is off or nothing can be read."""
    try:
        if mode(PREF_BAR) == "off" or not isinstance(card, dict):
            return card
        work = work_for(session_id, cwd) if session_id else None
        if work is None:
            return card
        return attach(card, work)
    except Exception:   # noqa: BLE001
        return card


# ── The command: state a bar, or read the session's back ───────────────────

def said_back(st: dict) -> str:
    """A statement as the lines that state it (what ``set`` prints, and so
    what the history holds)."""
    lines = ["**Done means:** " + st["means"], "**Proof:**"]
    lines += ["- " + c["what"] for c in st["checks"]]
    if st.get("why"):
        lines.append("**Why it changed:** " + st["why"])
    return "\n".join(lines)


def set_text(text: str):
    """``(exit code, what to print)`` for a bar piped into ``set``."""
    st = parse_statement(text or "")
    form = ("**Done means:** <one sentence>\n**Proof:**\n- `<a command that shows it>` <what it shows>\n"
            "- Look: <what you will look at>")
    if st is None:
        return 1, "No bar read. Pipe in these lines, filled in:\n" + form
    if st["bad"] or not st["checks"]:
        what = ("this proof is neither a command in backticks nor a line starting \"Look:\": \""
                + st["bad"][0] + "\"") if st["bad"] else "it lists no proof"
        return 1, "No bar set: " + what + ". Pipe it in again in this form:\n" + form
    return 0, ("Bar read. Run by itself (this command and its lines, nothing chained), it is in your history "
               "now, and the first one stated for this work is the one that counts.\n" + said_back(st))


def show_text(session_id: str, cwd: str = "") -> str:
    """The session's bar as its history records it, for the session to read."""
    work = work_for(session_id, cwd) if session_id else None
    block = summary(work)
    if block is None:
        return "No open work in this session's history: nothing was edited and no bar was stated."
    if block.get("missing"):
        return (f"No bar on record. This work has changed {len(work.edits)} file(s). State it by running, by "
                "itself with nothing chained:\n" + set_command() + " <<'BAR'\n**Done means:** <one sentence>\n"
                "**Proof:**\n- `<a command that shows it>` <what it shows>\n- Look: <what you will look at>\nBAR")
    words = {"proven": "shown", "not_proven": "NOT shown since the last edit", "dropped": "left out, approved"}
    lines = ["Done means: " + block["means"] + (" (stated after the first edit)" if block.get("late") else "")]
    lines += [f"- {c['what']}: {words[c['state']]}" for c in block["checks"]]
    lines += [f"Change waiting for the user: leave out {c['what']} (reason: {c['reason'] or 'none'})"
              for c in block.get("changes", []) if not c["approved"]]
    return "\n".join(lines)


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["set"]:
        code, text = set_text(sys.stdin.read())
        print(text)
        return code
    if argv[:1] == ["show"]:
        print(show_text(os.environ.get("CLAUDE_CODE_SESSION_ID", "")))
        return 0
    print("Usage: done_bar.py set   (the bar's lines on standard input)\n       done_bar.py show  (this session's bar, as its history has it)")
    return 2


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT / "src"))
    for stream in (sys.stdout, sys.stdin):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")      # the piped lines are UTF-8, whatever the console is
    sys.exit(main())
