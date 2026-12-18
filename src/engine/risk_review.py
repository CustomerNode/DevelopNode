"""A risky change gets an independent look before the turn may say it is done.

The session that wrote a change is the worst-placed reader of it: it checks
what it meant to write.  A second reader with no stake in the change is cheap
next to a bad change to the parts of this app everything else stands on, but
it was only ever run when someone asked.  This grades what a turn changed and,
above a threshold, asks for one fresh reviewer before the summary may say the
work is finished.

- **Grade** (``grade``): the turn's own edit targets in this repository
  (``turn_tests.edited``).  Risky when one of them is in a protected area (who
  may do what, the code that runs every session, what gets published, how the
  app starts, the checks every turn ends on), when a changed hunk sits beside
  a ``PERF-CRITICAL`` marker, or when the change is large (files or lines of
  non-test code).
- **Reviewed** (``reviewed``): after the turn's first edit, a reviewer that is
  not the author ran and came back: an agent whose brief is a review, a second
  opinion through the ChatGPT bridge, or Code Pipeline's own reviewers.
- **Shown** (``problems``): the summary carries a ``verified`` line that starts
  "Independent review", so the reader sees it was checked and by what.

It fails OPEN: no facts, no git, a fault here, and the turn ends as before.

Preference ``independent_check``: ``off`` (default), ``observe`` (record in
``data/risk_review_watch.jsonl``, refuse nothing) or ``enforce``.
Kill switch: ``VIBENODE_RISK_REVIEW=0``.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MODES = ("off", "observe", "enforce")
# Size thresholds, counted on non-test code only.
MAX_FILES = 8
MAX_LINES = 400
_GIT_TIMEOUT_S = 20

# (what it is, in words a person reads; the files).  Kept short on purpose:
# every entry here costs a reviewer run each time it is touched.
PROTECTED = (
    ("who may do what", re.compile(
        r"^src/(?:web/mobile_auth\.py|web/_hook_pre_tool\.py|engine/permission_manager\.py|engine/tool_guards/)")),
    ("the code that runs every session", re.compile(
        r"^src/engine/(?:session_manager\.py|session_host[a-z_]*\.py|session_durable\.py|daemon_server\.py|backends/claude\.py)$")),
    ("what gets published", re.compile(
        r"^src/(?:web/git_ops\.py|web/git_scanner\.py|web/git_hook\.py|web/update_safety\.py|engine/publish_guard\.py)$")),
    ("how the app starts and restarts", re.compile(
        r"^(?:src/launcher/|src/web/routes/main\.py$|vibenode\.py$|session_manager\.py$|reviver\.py$)")),
    ("the checks every turn ends on", re.compile(
        r"^src/engine/(?:smart_termination[a-z_]*\.py|handoff_rules\.py|handoff_evidence\.py|freeform_rules\.py|stop_plugins/)")),
)
_TEST = re.compile(r"^tests/")
_EDIT_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})
_AGENT_TOOLS = frozenset({"Agent", "Task", "Workflow"})
_REVIEW_WORDS = re.compile(
    r"\b(?:review\w*|audit\w*|second[\s-]opinion|critique\w*|adversarial\w*|red[\s-]?team\w*|"
    r"verif(?:y|ies|ied|ier|ication)|independent\w*|double[\s-]check\w*)\b", re.I)
# A reviewer that is not an agent: the bridge to another AI, Code Pipeline's own.
_REVIEW_COMMANDS = re.compile(r"/api/chatgpt/ask\b|-m\s+(?:features\.)?pipeline\.(?:run_check|deliver)\b")
_SHOWN = re.compile(r"^\W*(?:independent(?:ly)?\b|second[\s-]opinion\b|reviewer\b)", re.I)


def mode() -> str:
    """``off`` / ``observe`` / ``enforce``: the ``independent_check`` preference."""
    if os.environ.get("VIBENODE_RISK_REVIEW", "1") == "0":
        return "off"
    try:
        from shared.config import get_kanban_config
        m = get_kanban_config().get("independent_check", "off")
    except Exception:   # noqa: BLE001 - no preference file reads as off
        return "off"
    return m if m in MODES else "off"


def _git(root: Path, *args) -> str:
    try:
        r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=_GIT_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout if r.returncode == 0 else ""


def changed_lines(files: list, root: Path) -> dict:
    """``{file: lines added + removed against the last commit}``; a new file
    counts every line it has."""
    out = {}
    if not files:
        return out
    for line in _git(root, "diff", "--numstat", "--no-ext-diff", "HEAD", "--", *files).splitlines():
        parts = line.split("\t")
        if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
            out[parts[2]] = int(parts[0]) + int(parts[1])
    for f in files:
        if f in out:
            continue
        try:
            if _git(root, "ls-files", "--error-unmatch", "--", f):
                continue                       # tracked and unchanged
            out[f] = sum(1 for _ in open(root / f, encoding="utf-8", errors="replace"))
        except OSError:
            continue
    return out


def beside_a_marker(files: list, root: Path) -> list:
    """The files whose changed hunks sit beside a ``PERF-CRITICAL`` marker."""
    hit = []
    for f in files:
        diff = _git(root, "diff", "--no-color", "-U6", "--no-ext-diff", "HEAD", "--", f)
        if "PERF-CRITICAL" in diff:
            hit.append(f)
    return hit


def grade(files: list, lines: dict = None, marked: list = None) -> dict:
    """``{"risky", "reasons", "files", "lines"}`` for these changed files.

    ``lines`` is ``changed_lines``'s answer and ``marked`` is
    ``beside_a_marker``'s; both are passed in so the grade itself reads nothing."""
    code = [f for f in files if not _TEST.match(f)]
    lines = lines or {}
    total = sum(n for f, n in lines.items() if f in code)
    reasons = []
    for what, pattern in PROTECTED:
        touched = [f for f in code if pattern.search(f)]
        if touched:
            reasons.append(f"it changes {what} ({touched[0].rsplit('/', 1)[-1]}"
                           + (f" and {len(touched) - 1} more" if len(touched) > 1 else "") + ")")
    if marked:
        reasons.append("it changes code beside a performance marker (" + marked[0].rsplit("/", 1)[-1] + ")")
    if len(code) >= MAX_FILES:
        reasons.append(f"it changes {len(code)} code files")
    if total >= MAX_LINES:
        reasons.append(f"it changes {total} lines of code")
    return {"risky": bool(reasons), "reasons": reasons, "files": len(code), "lines": total}


def reviewed(actions) -> bool:
    """Did a reviewer that is not the author run, and return, after the turn's
    first edit?  A review launched before anything was written has seen nothing."""
    seen_edit = False
    for a in actions or ():
        tool = getattr(a, "tool", "") or ""
        detail = getattr(a, "detail", "") or ""
        if tool in _EDIT_TOOLS:
            seen_edit = True
            continue
        if not seen_edit or not getattr(a, "returned", True) or not getattr(a, "ok", False):
            continue
        if tool in _AGENT_TOOLS and _REVIEW_WORDS.search(detail):
            return True
        if tool in ("Bash", "PowerShell") and _REVIEW_COMMANDS.search(detail):
            return True
    return False


def shown(card) -> bool:
    """Does the summary say, where its checks are listed, that it was reviewed?"""
    if not isinstance(card, dict):
        return False
    for v in card.get("verified") or ():
        if isinstance(v, dict) and _SHOWN.search(str(v.get("check") or "")):
            return True
    return False


def _says_finished(card) -> bool:
    return isinstance(card, dict) and (card.get("type") == "done" or card.get("stands") == "applied")


def watch_path() -> Path:
    override = os.environ.get("VIBENODE_RISK_REVIEW_WATCH_FILE")
    return Path(override) if override else ROOT / "data" / "risk_review_watch.jsonl"


def _watch(session_id: str, graded: dict, was_reviewed: bool, was_shown: bool) -> None:
    try:
        path = watch_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": round(time.time(), 1), "session": session_id,
                                 "reasons": graded["reasons"], "files": graded["files"],
                                 "lines": graded["lines"], "reviewed": was_reviewed,
                                 "shown": was_shown}) + "\n")
    except OSError:
        pass


def problems(facts, card=None, root: Path = None, session_id: str = "") -> list:
    """Reasons to send the turn back ([] = let it end).  Never raises."""
    try:
        m = mode()
        if m == "off" or facts is None or not _says_finished(card):
            return []
        actions = getattr(facts, "turn_actions", None)
        if not actions:
            return []
        from engine import turn_tests
        root = Path(root or ROOT)
        files = turn_tests.edited(actions, root, getattr(facts, "cwd", "") or "")
        if not files:
            return []
        graded = grade(files, changed_lines(files, root), beside_a_marker(files, root))
        if not graded["risky"]:
            return []
        was_reviewed, was_shown = reviewed(actions), shown(card)
        if m == "observe":
            _watch(session_id or getattr(facts, "session_id", "") or "", graded, was_reviewed, was_shown)
            return []
        why = "; ".join(graded["reasons"])
        if not was_reviewed:
            return [f"This change is graded risky: {why}. Before it is called finished, have it read by a "
                    "reviewer that did not write it: launch ONE fresh agent with the Agent tool (its "
                    "description starting \"Independent review\"), give it the files you changed, what the "
                    "change must do and what must not break, not your conclusion; fix what it finds that is "
                    "real; then add a \"verified\" line whose check starts \"Independent review:\" and says "
                    "what it read and what it found."]
        if not was_shown:
            return [f"This change is graded risky ({why}) and a reviewer ran, but the summary does not show "
                    "it. Add a \"verified\" line whose check starts \"Independent review:\" and says what it "
                    "read and what it found."]
        return []
    except Exception:   # noqa: BLE001 - the grade never traps a turn
        return []
