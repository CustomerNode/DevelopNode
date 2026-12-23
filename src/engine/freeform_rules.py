"""Freeform in Smart termination: the one place its rules live.

A card may carry a top-level ``"freeform"`` string: the reply a session would
give as an ordinary chat message, drawn as a fourth tab beside Short, Plain
words and Full.  The communication rules (length, structure, style, counted
words) do not apply to it.  Everything else does: what the card claims must be
true, and unfinished work, decisions, approvals and authorization stay where
the card's rules put them.

The rule that keeps the exemption from leaking: **the existing review never
sees the key.**  ``split()`` removes ``freeform`` from the card, and every
existing validator runs on the rest, exactly as it always has.  The checks on
freeform itself are adapters in this file that import the existing patterns
(``handoff_rules.HAND_BACK``, ``handoff_evidence.CLAIMS``, and so on); no
existing validator is edited and none is told about freeform.  A communication
exemption can therefore never apply to any other field, and a freeform key
nested anywhere else (``needs.freeform``) is just an ordinary unknown key.

Three states, from the session's captured switch (``shared/freeform.py``) and
the system-level emergency disable:

* OFF: the key is an ordinary field for every existing rule (counted, capped).
  A card that carries a ``freeform`` key anyway gets two additions: its text is
  held to the truth and hand-off rules and its unfinished work is observed, and
  a refusal ends with one sentence naming the cause.  A card without the key is
  judged exactly as before.
* ON: freeform is required on the card types in ``REQUIRED_TYPES``, its shape
  is checked, and the governance checks below apply to its text.
* RETIRED (captured ON, emergency disable active): the key is stripped before the
  existing rules, so it is never counted.  What stops: the requirement, the shape
  check, the word budgets and the observation log, and a session still obeying
  its launch instructions is never trapped by the key.  What keeps running: the
  truth and hand-off rules (claims, hand-backs, chores, the what-was-done
  direction) on any freeform string, with ``freeform_unfinished_mode`` as
  configured.  A session captured ON still receives the Freeform instructions
  on every launch and resume; only a launch while the disable is set is captured
  OFF, for life.

Governance on the text (``governance_problems``): a decision handed back as
prose and a job left to the user are enforced; a claim that tests pass, that
the work was checked in the app, or that it was pushed is held to the session's
own tool calls; the What was done / Checked direction (claiming or denying a
web search or tool use) is held to the tools run.  Unfinished work, blaming
something else and parking are in observation mode (``observe``): they are
logged, locally, for a person to measure how often they occur and never change
what is sent back, until ``freeform_unfinished_mode`` is set to ``enforce`` in
the config file.  Phrases are matched after quoted text, fenced code and
blockquotes are removed, and one problem is reported per kind however often it
repeats.

Everything in this module that touches a file swallows its error: a log that
cannot be written never changes the verdict.  This module imports no engine
module at load time (``handoff_rules`` and ``smart_termination`` import it).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from shared import freeform as _sw

logger = logging.getLogger(__name__)

KEY = "freeform"

#: Card types that must carry freeform when the session is ON.  A "working"
#: card is exempt (its job is to say what is running); an invalid or missing
#: type is not evaluated, the type fault is reported alone.
REQUIRED_TYPES = ("done", "needs_you", "blocked", "deliverable", "explain")


#: The keys Code Pipeline lets an agent add to a card it issued without voiding it
#: (mirrors ``features.pipeline.decisions.AGENT_MAY_ADD``; a test keeps the two equal, and this
#: module never imports the pipeline).
AGENT_MAY_ADD = ("asks", "links", "back_to")


class _Absent:
    def __repr__(self) -> str:   # pragma: no cover - debugging aid
        return "ABSENT"

    def __bool__(self) -> bool:
        return False


#: ``split`` returns this when the card has no freeform key at all.
ABSENT = _Absent()


def is_absent(value) -> bool:
    """Whether ``value`` is the "no freeform key" marker.  Compared by class name,
    not identity: the rules reload live (smart_termination_live), and a marker made
    before a reload is a different object from the one after it."""
    return type(value).__name__ == "_Absent"


@dataclass(frozen=True)
class State:
    """What the rules do about freeform for one stop."""
    on: bool = False
    retired: bool = False
    cwd: str = ""
    unfinished_mode: str = "observe"

    @property
    def active(self) -> bool:
        """Freeform is stripped from the card before the existing review."""
        return self.on or self.retired


OFF = State()


def state_for(captured: Any, cwd: str = "") -> State:
    """The state for a session whose captured value is ``captured``.

    ``captured`` is a bool (the session's switch), an existing ``State``, or
    anything falsy (OFF).  The emergency disable is read here, at every stop."""
    if type(captured).__name__ == "State":   # by name: a State made before a live reload is still one
        return captured
    if captured is not True and captured != 1:
        return OFF
    try:
        if _sw.emergency_disabled():
            # The safety switch never loosens governance: the unfinished-work mode is the same in every state.
            return State(retired=True, cwd=cwd or "", unfinished_mode=_sw.unfinished_mode())
        return State(on=True, cwd=cwd or "", unfinished_mode=_sw.unfinished_mode())
    except Exception:   # noqa: BLE001 - an unreadable switch means OFF
        return OFF


def coerce_state(captured: Any, facts=None) -> State:
    """``state_for`` with the session's folder taken from the turn's facts."""
    if type(captured).__name__ == "State":
        return captured
    if not captured:
        return OFF
    return state_for(captured, getattr(facts, "cwd", "") or "")


def split(card, state: State):
    """``(card_without_freeform, value)``.  ``value`` is ``ABSENT`` when the
    card has no top-level freeform key.  A card that is not a dict, or a state
    that is not active, comes back unchanged."""
    if not state.active or not isinstance(card, dict):
        return card, ABSENT
    if KEY not in card:
        return card, ABSENT
    rest = {k: v for k, v in card.items() if k != KEY}
    return rest, card[KEY]


# ── Words the session is given ──────────────────────────────────────────────

INSTRUCTION_BLOCK = (
    "FREEFORM. Every card except a working one begins with a \"freeform\" key. It is the fourth version in "
    "the Summary switch, after Short, Plain words and Full. Inside freeform, and only there, you are released "
    "from the card's structure, formatting rules and length limits: reply to the user as you would in an "
    "ordinary chat, choosing the content, the organization, the depth and the format that suit the request. "
    "It still follows the user's request, the project's and the user's Markdown instructions and preferences, "
    "this session's context, and every other rule here: whatever you say you did must be true, and unfinished "
    "work, decisions, approvals and authorization stay where the card's rules put them. Write a standalone "
    "reply, not a second summary and not a longer Full, and add no detail that is not called for. This release "
    "covers the text of freeform only; every other field, limit, rule and check on the card is unchanged. Put "
    "freeform first, as the first key of the card, in the same message. It is a JSON string: write line breaks "
    "as \\n and quotes as \\\", never as raw line breaks."
)

_FENCE_MARK = "```handoff\n"


def instructions_for(base: str, on: bool = True) -> str:
    """``base`` (the card instructions) with the freeform block inserted
    immediately before the first fenced schema example, when ``on``.  Off, or
    when the schema example cannot be found, the text is returned unchanged."""
    if not on or INSTRUCTION_BLOCK in base:
        return base
    i = base.find(_FENCE_MARK)
    if i < 0:
        return base
    return base[:i] + INSTRUCTION_BLOCK + "\n\n" + base[i:]


SKELETON_PLACEHOLDER = ("<Freeform: the reply you would give as a normal chat message; standalone; "
                        "not counted; JSON string, line breaks written as \\n>")

PREAMBLE_LINE = ("freeform (the first key) is not counted toward the limits and is held to no length or style "
                 "rule; it is still held to the truth rules: no claim you did not earn, no decision, "
                 "approval or job pushed back to the user in it.\n")


def skeleton_with_freeform(card: dict) -> dict:
    """The skeleton with ``freeform`` as its FIRST key (JSON order is the order the model writes in)."""
    out = {KEY: SKELETON_PLACEHOLDER}
    out.update(card)
    return out


_WHAT_IT_IS = (
    "Every summary except a Working one now has a fourth version, \"freeform\", drawn as the Freeform tab after "
    "Short, Plain words and Full. Add it as the FIRST key of your card, holding what you would say to the "
    "user in an ordinary chat. In freeform alone you decide the content, the organization, the depth and the "
    "format; it has no length limit and none of the card's structure or style rules. Write a standalone reply, "
    "not a second summary or a longer Full, and do not pad: when little is called for, write little. Nothing "
    "else changes: every other field keeps its limits, whatever you say you did must be true, and unfinished "
    "work, decisions, approvals and authorization stay where the card's rules put them; freeform replaces none "
    "of them. It is a JSON string: write line breaks as \\n and quotes as \\\", never raw line breaks. "
    "Rewrite only your final message."
)


def missing_text(kind: str = "missing", got: Any = None) -> str:
    """The send-back for a freeform that is missing, empty or not a string.
    It teaches a session that never saw the instructions: what freeform is, how
    to supply it, that the exceptions are for freeform only, and that every other
    requirement stays in force."""
    if kind == "empty":
        first = "Freeform is empty: it needs text."
    elif kind == "type":
        first = f"Freeform must be a JSON string (got {_type_name(got)})."
    else:
        first = "Freeform is missing."
    return first + " " + _WHAT_IT_IS


def _type_name(v: Any) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, list):
        return "list"
    if isinstance(v, dict):
        return "object"
    return type(v).__name__


PARSE_HINT = ("If the break is inside \"freeform\": line breaks and quotes inside a JSON string must be "
              "written as \\n and \\\", and a line that is only a code fence must not start a physical "
              "line of the card.")


def parse_hint(message: str, state: State) -> str:
    """The extra line for a parse failure, only for an ON session whose broken
    block mentions freeform; '' otherwise (so nothing else changes)."""
    if not state.on or not message or '"freeform"' not in message:
        return ""
    return PARSE_HINT


# ── Shape and requirement (the only checks on shape) ────────────────────────

def freeform_problems(card, value, state: State, facts=None) -> list:
    """The requirement problems: ``card`` is the card WITHOUT the key, ``value``
    what ``split`` returned.  Three questions only: is it there when the card
    type needs it, is it text, does it hold anything but blanks.  Its contents
    are never judged here."""
    if not state.on or not isinstance(card, dict):
        return []
    kind = card.get("type")
    if is_absent(value):
        if kind in REQUIRED_TYPES and not is_programmatic(card, state.cwd, facts):
            return [missing_text("missing")]
        return []
    if kind not in (REQUIRED_TYPES + ("working",)):
        return []   # a missing or invalid type is reported alone
    if not isinstance(value, str):
        return [missing_text("type", value)]
    if not value.strip():
        return [missing_text("empty")]
    return []


def _core(card: dict) -> dict:
    """The card without the keys an agent may add to an issued card."""
    return {k: v for k, v in card.items() if k not in AGENT_MAY_ADD}


_DECISION_ID = re.compile(r"\(([0-9a-f]{8})\)\s*$")


#: The programs in ``src/features/pipeline`` that print a card and can be run (read-only list; a test
#: re-reads the pipeline's sources and fails when it drifts).  ``run_check`` prints the card that asks
#: to run a command; ``deliver`` prints the card that asks to deliver below the top grade.
CARD_PRINTING_PROGRAMS = ("deliver", "run_check")
_SHELLS = ("Bash", "PowerShell")

# The pipeline harness decides what counts as a call of one of its programs
# (``features/pipeline/transcripts.py``: ``is_pipeline_call``, ``_ALLOWED_PREFIX_RE``,
# ``_SHELL_CHAIN_RE``).  This is a copy of that rule, kept in step by a test that runs both over the same
# commands, so the Freeform exemption is never more generous than the harness:
#
# * the command is ONE call of the program: ``python -m pipeline.<program>`` (run from the features folder) or
#   ``python -m features.pipeline.<program>`` (run from src, the spelling the guide documents);
# * the only thing allowed before the interpreter is ``cd <dir> &&`` (or ``;``, or ``Set-Location``), then the
#   interpreter bare, quoted or after the PowerShell call operator, then ``-m``;
# * nothing chains after it: no ``; && || | &``, no new line (so no heredoc body), no backtick or ``$(``, and no
#   second program (python, sh, bash, pwsh, node) after a program name.
#
# Two consequences, stated on purpose.  An environment prefix (``X=1 python -m ...``, ``env``, ``$env:X=...``) is
# NOT accepted, nor is an interpreter flag before ``-m``: they change what the verified command does.  A script
# path (``python src/features/pipeline/run_check.py``), a copied or renamed script, and any command that merely
# mentions the program are NOT accepted: the call must be ``-m`` on the pipeline's own module.
_ALLOWED_PREFIX_RE = re.compile(
    r"""\s*(?:(?:cd|Set-Location)\s+(?:"[^"$`(]*"|'[^'$`(]*'|[^\s;&|$`"'()]+)\s*(?:&&|;)\s*)?"""
    r"""(?:&\s*)?(?:"[^"$`(]*python[^"$`(]*"|'[^'$`(]*python[^'$`(]*'|[^\s"';&|=$`()]*python[^\s"';&|=$`()]*)"""
    r"""\s+-m\s+""",
    re.IGNORECASE,
)
_SHELL_CHAIN_RE = re.compile(
    r";|&&|(?<![>&])&(?![&>])|\|\||\||\n|`|\$\(|\b(run_check|attest|escalate|deliver)\b.*\b(python|sh|bash|pwsh|node)\b")


def _is_pipeline_call(command: str, module: str) -> bool:
    """The harness's rule for one program (see above)."""
    cmd = command.replace("\\", "/")
    idx = max(cmd.find(f"pipeline.{module}"), cmd.find(f"src/features/pipeline/{module}"))
    if idx < 0:
        return False
    if _SHELL_CHAIN_RE.search(cmd[idx:]):
        return False
    prefix = cmd[:idx]
    if prefix.endswith("features."):   # ``-m features.pipeline.<program>`` is the same program (see transcripts.py)
        prefix = prefix[: -len("features.")]
    return _ALLOWED_PREFIX_RE.fullmatch(prefix) is not None


def is_pipeline_invocation(command: str) -> bool:
    """Whether the command is one call of one of the pipeline's card-printing programs, by the harness's own
    rule (``_is_pipeline_call``).  ``cd src/features && python -m pipeline.run_check ...``,
    ``cd src && python -m features.pipeline.run_check ...`` and ``python -m pipeline.deliver ...`` count; a heredoc body, a branch that never runs, a chained or
    piped command, an environment prefix, a script path and a mere mention do not."""
    return any(_is_pipeline_call(command or "", m) for m in CARD_PRINTING_PROGRAMS)


_HANDOFF_BLOCK = re.compile(r"(?ms)^[ \t]*(`{3,}|~{3,})[ \t]*handoff[^\n]*\n(.*?)^[ \t]*\1[ \t]*$")


def _printed_by_the_pipeline(card, facts) -> bool:
    """Whether this session's own transcript shows the pipeline program printing this card:
    a successful Bash or PowerShell call whose command runs one of the pipeline's card-printing
    programs (``is_pipeline_invocation``) and whose result holds a handoff block equal to the card
    (apart from ``AGENT_MAY_ADD``)."""
    if facts is None:
        return False
    want = _core(card)
    for a in getattr(facts, "actions", None) or []:
        if getattr(a, "tool", "") not in _SHELLS or not getattr(a, "ok", False):
            continue
        if not is_pipeline_invocation(getattr(a, "detail", "") or ""):
            continue
        for m in _HANDOFF_BLOCK.finditer(getattr(a, "output", "") or ""):
            try:
                printed = json.loads(m.group(2))
            except ValueError:
                continue
            if isinstance(printed, dict) and _core(printed) == want:
                return True
    return False


def is_programmatic(card, cwd: str, facts=None) -> bool:
    """True for a card Code Pipeline printed from its own fixed table.

    The pipeline records every card it issues in ``<run>/decisions/<id>.json``
    and ends each reply text with that id; a card is programmatic only when the
    record exists in a run folder above the session's folder AND holds exactly
    this card in everything except ``AGENT_MAY_ADD`` (the asks, links and "left waiting"
    strip the agent is allowed to add) AND this session's own transcript shows the
    pipeline program printing it (``_printed_by_the_pipeline``).  A decision file alone
    proves nothing, because the session can write one; the card's own content can never
    exempt it either.  Residual limit, stated plainly: an agent that crafts a shell
    command that runs one of the pipeline programs and also prints a card, and writes a matching
    record, still passes; the pipeline's own provenance checks (forged-record findings)
    are what catch that.  This reads the pipeline's files without importing it.
    Any error means not programmatic."""
    try:
        if not isinstance(card, dict) or not cwd or not _printed_by_the_pipeline(card, facts):
            return False
        needs = card.get("needs")
        replies = needs.get("replies") if isinstance(needs, dict) else None
        ids = set()
        for r in replies or []:
            if isinstance(r, dict):
                m = _DECISION_ID.search(str(r.get("reply") or ""))
                if m:
                    ids.add(m.group(1))
        if not ids:
            return False
        here = Path(cwd).resolve()
        for base in (here, *here.parents):
            runs = base / "docs" / "plans" / "runs"
            if not runs.is_dir():
                continue
            for did in ids:
                for rec_path in runs.glob(f"*/decisions/{did}.json"):
                    try:
                        rec = json.loads(rec_path.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        continue
                    stored = rec.get("card") if isinstance(rec, dict) else None
                    if isinstance(stored, dict) and _core(stored) == _core(card):
                        return True
        return False
    except Exception:   # noqa: BLE001
        return False


# ── Governance: what is checked in the text ─────────────────────────────────

# A fenced block (``` or ~~~, indented or not) is dropped only when it CLOSES and its info
# string names a programming or data language from this fixed list: that is code, an example
# of code, not the session talking.  An untagged fence, or one tagged text, markdown, log,
# output and the like, is prose in a box and is scanned like any other text, so fencing a
# claim hides nothing; an opened fence that never closes is scanned too.
CODE_LANGS = frozenset((
    "python", "py", "javascript", "js", "jsx", "typescript", "ts", "tsx", "json", "jsonc", "yaml", "yml",
    "toml", "ini", "xml", "html", "css", "scss", "sql", "bash", "sh", "shell", "zsh", "powershell", "ps1",
    "cmd", "bat", "diff", "patch", "c", "cpp", "csharp", "cs", "java", "kotlin", "go", "rust", "rs", "ruby",
    "rb", "php", "swift", "lua", "perl", "r", "dockerfile", "makefile", "graphql", "regex", "csv"))
_FENCED = re.compile(r"(?ms)^[ \t]*(`{3,}|~{3,})[ \t]*([^\n]*)\n(.*?)^[ \t]*\1[ \t]*$")
_QUOTED = re.compile(r"\"[^\"\n]{1,200}\"|\u201c[^\u201d\n]{1,200}\u201d")
# Only explicit markers that what follows is an example, a quotation or somebody else's words.
# Generic words (say, text, message, report, if, like...) are NOT here: they sit beside real claims.
_FRAME = re.compile(
    r"\b(?:for\s+example|for\s+instance|example|e\.g\.|such\s+as|quote[ds]?|quoting|"
    r"the\s+(?:phrase|string|line|word|words)|hypothetical(?:ly)?|suppose|imagine|"
    r"(?:they|he|she|someone|the\s+user|the\s+person|users?)\s+(?:said|wrote|asked|typed|says|writes)|"
    r"the\s+(?:old|earlier|previous)\s+(?:log|output|report|message|note)\s+(?:read|reads|said|says|showed|shows)|"
    r"the\s+(?:old|earlier|previous)\s+(?:log|output))\b", re.I)
_HYPOTHETICAL = re.compile(
    r"^\W*(?:for\s+example|for\s+instance|e\.g|suppose|imagine|hypothetically|what\s+if|say\s+a\s+case\s+where)(?![A-Za-z])",
    re.I)
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?;])\s+|\n+")


def _framed(before: str) -> bool:
    """Whether the words just before a quotation mark it as an example or somebody
    else's words (the last 80 characters of the line, or of the line above)."""
    return bool(_FRAME.search(before[-80:]))


def _fence(m) -> str:
    lang = m.group(2).strip().split(" ")[0].lower().strip("{}.")
    return "\n" if lang in CODE_LANGS else "\n" + m.group(3)


def strip_non_claims(text: str, hypothetical: bool = False) -> str:
    """The text without what only mentions a phrase.  The rule, in full:

    * a fenced block (``` or ~~~, indented or not) is dropped only when it is CLOSED
      and its info string names a programming or data language in ``CODE_LANGS``
      (python, json, bash...).  An untagged fence, or one tagged text, markdown,
      log, output, console, is prose and is scanned; an unclosed fence is scanned;
    * a blockquote, and a span in quotation marks, is dropped only when the words
      just before it frame it with an explicit marker (``_FRAME``: for example,
      such as, quoted, the phrase, he wrote, the old log read...); with no such
      framing it is kept, because a claim wrapped in nothing but markup is still a
      claim.  Generic words (say, text, report, if, like) are not framing;
    * with ``hypothetical`` (claims, the what-was-done direction and the unfinished-work
      detection and observation), a SENTENCE that opens with an explicit marker (for example, for instance, e.g.,
      suppose, imagine, hypothetically, what if, say a case where) is dropped: an
      example or a hypothetical scenario is not a claim.  Accepted limit: a claim
      can be excused by opening its sentence with one of these words, in plain
      view of the reader; the marker has to start the sentence, so a claim with
      "for example" in the middle of it is still read.  A semicolon ends a sentence
      for this purpose: the clause after "For example, ...;" is read on its own;

    The framing test is visible to a reader: a claim can only be excused by saying,
    in plain words, that it is an example or a quotation."""
    t = (text or "").replace("\u2019", "'").replace("\u2018", "'")
    t = _FENCED.sub(_fence, t)
    out, prev, lines, i = [], "", t.split("\n"), 0
    while i < len(lines):
        if lines[i].lstrip().startswith(">"):
            body = []
            while i < len(lines) and lines[i].lstrip().startswith(">"):
                body.append(lines[i].lstrip()[1:].strip())
                i += 1
            if not _framed(prev):
                out.extend(body)
            continue
        out.append(lines[i])
        if lines[i].strip():
            prev = lines[i]
        i += 1
    t = "\n".join(out)

    def quote(m):
        start = t.rfind("\n", 0, m.start()) + 1
        before = t[start:m.start()]
        if not before.strip():
            before = t[:start].rstrip("\n").rsplit("\n", 1)[-1] + " " + before
        return " " if _framed(before) else m.group(0)

    t = _QUOTED.sub(quote, t)
    if hypothetical:
        t = re.sub(r"\b([Ee])\.g\.", r"\1.g", t)    # "e.g." is not the end of a sentence
        t = "\n".join(x for x in _SENTENCE_SPLIT.split(t) if not _HYPOTHETICAL.search(x))
    return t


def _distinct(found: list, limit: int = 5) -> list:
    return list(dict.fromkeys(f.strip().lower() for f in found if f.strip()))[:limit]


def _phrases(rx, text: str) -> list:
    return _distinct([m.group(0) for m in rx.finditer(text)])


def _group_problem(group, text: str, label: str) -> list:
    name, advice, rx = group
    found = _phrases(rx, text)
    if not found:
        return []
    return [f"Not allowed in freeform, {name}: " + ", ".join(f"\"{p}\"" for p in found) + ". " + advice
            + f" Freeform is free in how it is written, not in what it may leave undone ({label})."]


def _claim_kind(problem: str) -> str:
    if "says tests" in problem:
        return "tests"
    if "checked in the app" in problem:
        return "app"
    if "was pushed" in problem:
        return "pushed"
    return problem[:30]


def _as_freeform(problem: str) -> str:
    return problem.replace("(checked)", "(freeform)").replace("The card says", "Your freeform says")


def claim_problems(card, value, facts) -> list:
    """Success claims made in freeform (tests pass, checked in the app, pushed)
    that the session's tool calls do not back up.  A claim the rest of the card
    also makes is reported once, by the existing check."""
    if facts is None or not isinstance(value, str):
        return []
    from engine import handoff_evidence as ev
    text = strip_non_claims(value, hypothetical=True)
    mine = ev.claim_problems({"checked": text}, facts)
    if not mine:
        return []
    other = {_claim_kind(p) for p in ev.claim_problems(card, facts)} if isinstance(card, dict) else set()
    return [_as_freeform(p) for p in mine if _claim_kind(p) not in other]


def _research_kind(problem: str) -> str:
    if "but this turn ran" in problem:
        return "deny_web"
    if "but this turn used" in problem:
        return "deny_tools"
    return "claim_web"


def research_problems(card, value, facts) -> list:
    """The What was done / Checked direction applied to freeform: it may not
    claim a web search that did not run, nor deny tool use that happened."""
    if facts is None or not isinstance(value, str):
        return []
    from engine import handoff_evidence as ev
    text = strip_non_claims(value, hypothetical=True)
    mine = ev.research_problems({"checked": text}, facts)
    if not mine:
        return []
    other = {_research_kind(p) for p in ev.research_problems(card, facts)} if isinstance(card, dict) else set()
    out = []
    for p in mine:
        if _research_kind(p) in other:
            continue
        out.append(p.replace('"checked" says', "Your freeform says"))
    return out


def unproven_claims(card, value, facts, state: State) -> list:
    """Freeform's unproven success claims, for the stop that keeps going back
    past the polish limit (a claim with nothing behind it reads as verified)."""
    if not state.active or not isinstance(value, str):
        return []
    try:
        return ["Not proven: " + p for p in claim_problems(card, value, facts)]
    except Exception:   # noqa: BLE001
        return []


def governance_problems(card, value, facts, state: State) -> list:
    """Every governance problem in freeform's text.  ``card`` is the card
    without the key.  A freeform that is not a non-empty string has none here
    (the requirement check reports its shape)."""
    # ON, and RETIRED by the emergency disable: the requirement and the shape checks stop when
    # retired (an in-flight session is never trapped), the truth and hand-off rules never do.
    if not state.active or not isinstance(value, str) or not value.strip():
        return []
    from engine import handoff_evidence as ev
    from engine import handoff_rules as hr
    text = strip_non_claims(value)
    out = []
    out += _group_problem(hr.HAND_BACK, text, "a decision belongs on the card's buttons")
    out += _group_problem(hr.CHORES, text, "a job you can do yourself is yours to do")
    chores = []
    for m in ev._CHORE_ANYWHERE.finditer(text):
        around = text[max(0, m.start() - 80): m.end() + 80]
        if not hr._HUMAN_ONLY.search(around):
            chores.append(m.group(0))
    if chores and not any("physical work pushed" in o for o in out):
        out.append("freeform leaves the user a job you can do yourself (\"" + _distinct(chores, 1)[0]
                   + "\"). Do it, then say it is done.")
    if isinstance(card, dict) and card.get("type") == "done":
        m = ev._LEFT_BEHIND.search(text)
        if m:
            out.append("A Done card whose freeform leaves your own things behind (\"" + m.group(0).strip()[:70]
                       + "\"). Stop your own servers, background jobs and spare copies first.")
    out += claim_problems(card, value, facts)
    out += research_problems(card, value, facts)
    if state.unfinished_mode == "enforce":
        out += [f"freeform {h['group']}: \"{h['phrase']}\". " + _OBSERVED_ADVICE[h["group"]]
                for h in observation_hits(card, value, state)[:5]]
    return out


# ── A stray freeform text in a session judged OFF ───────────────────────

def stray_governance(card, facts=None) -> list:
    """The truth and hand-off rules (claims, hand-backs, chores, the what-was-done direction)
    applied to a top-level ``freeform`` string in a card judged OFF.  No communication rule
    and no requirement: the key stays an ordinary field for everything else.  ``[]`` for
    a card without the key.  Unfinished work is logged by ``observe``, never enforced here."""
    if not isinstance(card, dict) or not isinstance(card.get("freeform"), str):
        return []
    rest = {k: v for k, v in card.items() if k != KEY}
    return governance_problems(rest, card["freeform"], facts, State(on=True, unfinished_mode=_sw.unfinished_mode()))


def stray_unproven_claims(card, facts, state: State) -> list:
    """``unproven_claims`` for a stray key in a session judged OFF."""
    if state.active or not isinstance(card, dict) or not isinstance(card.get(KEY), str):
        return []
    rest = {k: v for k, v in card.items() if k != KEY}
    return unproven_claims(rest, card[KEY], facts, State(on=True))


# ── Observation: unfinished work in freeform (logs only by default) ────────

_OBSERVED_ADVICE = {
    "unfinished": "Finish it now, or use needs_you or blocked when the rest truly needs the user.",
    "blame": "Deal with it, or use blocked and say what you tried.",
    "parked": "Do not send notes to yourself; use working or needs_you.",
}
_UNFINISHED_TYPES = ("done", "deliverable", "explain")
_BLAME_TYPES = ("done", "deliverable", "needs_you", "working")
_G_REQUIRED = re.compile(r"\b(?:not\s+yet|haven'?t|still\s+need|remaining|not\s+done|untested|unverified|not\s+(?:fixed|finished))\b", re.I)
_G_LIMIT = re.compile(r"\b(?:caveat|known\s+(?:limitation|issue|gap)s?|risk)\b", re.I)
_G_FUTURE = re.compile(r"\b(?:follow[\s-]?ups?|next\s+steps?|out\s+of\s+scope|deferred|for\s+later)\b", re.I)


def _guess(phrase: str) -> str:
    if _G_REQUIRED.search(phrase):
        return "required_incomplete"
    if _G_LIMIT.search(phrase):
        return "limit_or_risk"
    if _G_FUTURE.search(phrase):
        return "future_work"
    return "unclear"


def observation_hits(card, value, state: State = OFF) -> list:
    """``[{group, phrase, guess, ctx}]`` for unfinished-work, blame and parking
    phrases in freeform, using the existing patterns on the same card types as
    the existing fields.  The guess is only a label to speed a person's review."""
    if not isinstance(value, str) or not isinstance(card, dict):
        return []
    from engine import handoff_rules as hr
    kind = card.get("type")
    text = strip_non_claims(value, hypothetical=True)
    groups = []
    if kind in _UNFINISHED_TYPES:
        groups.append(("unfinished", hr.UNFINISHED[2]))
    if kind in _BLAME_TYPES:
        groups.append(("blame", hr.BLAME[2]))
    groups.append(("parked", hr.PARKED[2]))
    hits, seen = [], set()
    for name, rx in groups:
        for m in rx.finditer(text):
            key = (name, m.group(0).strip().lower())
            if key in seen:
                continue
            seen.add(key)
            lo, hi = max(0, m.start() - 70), min(len(text), m.end() + 70)
            hits.append({"group": name, "phrase": m.group(0).strip()[:60], "guess": _guess(m.group(0)),
                         "ctx": " ".join(text[lo:hi].split())[:160]})
    return hits


_observed: dict = {}


def _sid_hash(session_id: str) -> str:
    return hashlib.sha256((session_id or "").encode("utf-8", "backslashreplace")).hexdigest()[:8]


def _words(t: str) -> list:
    return re.findall(r"[a-z0-9']+", (t or "").lower())


def _shingles(words: list) -> set:
    return {tuple(words[i:i + 3]) for i in range(max(0, len(words) - 2))}


_REFERS_ONLY = re.compile(r"\bsee\s+(?:the\s+)?(?:full|summary|above|plain)\b|\bas\s+above\b|\bsee\s+above\b", re.I)


def observe(card_full, state: State, facts=None, session_id: str = "") -> None:
    """Write the observation and metrics records for one stop, once per
    (session, card).  Called AFTER the verdict is decided; it can neither
    change it nor raise."""
    try:
        if not state.on or not isinstance(card_full, dict):
            return
        value = card_full.get(KEY)
        if not isinstance(value, str) or not value.strip():
            return
        digest = hashlib.sha256(json.dumps(card_full, sort_keys=True, ensure_ascii=True)
                                .encode("utf-8")).hexdigest()[:12]
        sid = _sid_hash(session_id or getattr(facts, "session_id", "") or "")
        key = (sid, digest)
        if key in _observed:
            return
        if len(_observed) > 2000:
            _observed.clear()
        _observed[key] = True
        rest = {k: v for k, v in card_full.items() if k != KEY}
        kind = rest.get("type") if isinstance(rest.get("type"), str) else ""
        now = int(__import__("time").time())
        hits = observation_hits(rest, value, state)
        for h in hits:
            _sw.append_line(_sw.OBSERVATION_PATH, {
                "v": 1, "kind": "observed", "ts": now, "sid": sid, "card": digest, "type": kind,
                "group": h["group"], "phrase": h["phrase"], "guess": h["guess"], "ctx": h["ctx"],
                "mode": state.unfinished_mode})
        fw, full = _words(value), _words(str(rest.get("full_answer") or ""))
        a, b = _shingles(fw), _shingles(full)
        jac = round(len(a & b) / len(a | b), 3) if (a or b) else 0.0
        _sw.append_line(_sw.OBSERVATION_PATH, {
            "v": 1, "kind": "metrics", "ts": now, "sid": sid, "card": digest, "type": kind,
            "ff_words": len(fw), "full_words": len(full), "jaccard_full": jac,
            "refers_only": bool(len(fw) < 40 and _REFERS_ONLY.search(value)), "hits": len(hits)})
    except Exception as e:   # noqa: BLE001 - observation never changes a verdict
        logger.debug("Freeform observation skipped: %s", e)


# ── A card that carries the key in a session judged OFF ──────────────────

STRAY_NOTICE = ("Freeform: this session's Freeform setting is off or could not be read, so the \"freeform\" "
                "field is not allowed here. Remove the \"freeform\" field and write the card without it.")


def stray_key_notice(card, state: State) -> str:
    """The one plain sentence for a session judged OFF whose card has a top-level
    ``freeform`` key (for example when the capture store was lost, so a session that
    was taught Freeform is read as off).  Otherwise the key is only word-counted and
    the send-back never names it.  Empty for every card without the key, and for ON
    and RETIRED sessions."""
    if state.active or not isinstance(card, dict) or KEY not in card:
        return ""
    return STRAY_NOTICE


# ── The classification the tests hold the code to ─────────────────────────

#: Every validator the existing review runs, and what freeform does about it:
#: "not seen" (the existing review never receives the key), "excluded" (a
#: communication rule freeform is exempt from), "enforced" (adapter in this
#: module) or "observed".  ``tests/test_freeform_governance.py`` fails when a
#: validator is added to the existing review without a row here.
CLASSIFICATION = {
    "format_problems": "not seen", "download_problems": "not seen", "proof_link_problems": "not seen",
    "email_tail_problems": "not seen", "deliverable_pointer_problems": "not seen",
    "handover_problems": "not seen", "typing_button_problems": "not seen", "words_card_problems": "not seen",
    "errand_button_problems": "not seen", "device_order_problems": "not seen",
    "length_problems": "excluded", "machinery_problems": "not seen", "variant_name_problems": "not seen",
    "broken_link_problems": "not seen", "signin_wall_problems": "not seen",
    "_checks": "enforced:HAND_BACK,CHORES; observed:UNFINISHED,BLAME,PARKED; excluded:style",
    "label_problems": "excluded",
    "standalone_problems": "not seen", "hope_problems": "not seen", "chore_problems": "enforced",
    "attempt_problems": "not seen", "refusal_problems": "not seen", "mess_problems": "not seen",
    "blame_problems": "observed",
    "drift_problems": "not seen", "claim_problems": "enforced", "research_problems": "enforced",
    "request_problems": "not seen", "reviewer_problems": "not seen", "working_problems": "not seen",
    "redo_kind_problems": "not seen", "open_choice_problems": "not seen", "ship_ask_problems": "not seen",
    "one_version_problems": "not seen", "refine_variants_problems": "not seen",
    "direction_variants_problems": "not seen", "real_product_problems": "not seen",
    "screenshot_variants_problems": "not seen", "answer_after_work_problems": "not seen",
    "fresh_copy_problems": "not seen", "private_copy_problems": "not seen",
}
