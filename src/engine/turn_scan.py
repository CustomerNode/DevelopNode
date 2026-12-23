"""The Publish scan on what a turn changed, at the end of that turn.

The write guard (``src/engine/publish_guard.py``) judges a Write or Edit as it
happens, but it never sees a file written from the shell, and Publish was the
first place such text was reported, long after the session that wrote it had
moved on.  At every stop of a session that changed this repository, this runs
the Publish scan's own content check (``git_scanner.scan_text``) on the lines
the turn added, so that session rewords them while it still has the context.

- **Which files:** this turn's Write / Edit / MultiEdit / NotebookEdit targets,
  and any file git reports changed or new whose path a shell command of this
  turn names.  A file another session changed and this turn never named is
  never blamed on it.
- **Which text:** only the lines added against the last commit (a new file:
  all of it), so an old line is not blamed on a turn that edited near it.
- Only files inside this repository that git does not ignore.  Other projects
  are untouched.
- One scan run for every file, in a separate interpreter (the engine never
  imports ``web``, ``tests/test_layering.py``).  It fails OPEN: a timeout, no
  git, a scanner error, and the turn ends as before.  Publish still runs the
  full scan.

Kill switch: ``VIBENODE_TURN_SCAN=0``.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_EDIT_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})
_SHELL_TOOLS = frozenset({"Bash", "PowerShell"})
_TIMEOUT_S = 30
_MAX_FILES = 40
_MAX_REPORTED = 8

_SCAN_MANY = r"""
import json, sys
sys.path.insert(0, sys.argv[1])
from web import git_scanner as g
fn = getattr(g, "scan_text", None)
out = {}
if fn is not None:
    for rel, text in json.loads(sys.stdin.read()).items():
        found = fn(rel, text)
        if found:
            out[rel] = found
print(json.dumps(out))
"""


def _git(root: Path, *args) -> str:
    r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=_TIMEOUT_S)
    return r.stdout if r.returncode == 0 else ""


def _changed(root: Path) -> dict:
    """Files git reports changed or new (not ignored): {posix path: is_new}."""
    out = {}
    for line in _git(root, "status", "--porcelain", "-uall", "-z").split("\0"):
        if len(line) < 4:
            continue
        code, path = line[:2], line[3:]
        if "D" in code:
            continue
        out[path.replace("\\", "/")] = code == "??"
    return out


def _rel(raw: str, root: Path, cwd: str):
    p = Path(raw)
    if not p.is_absolute():
        p = Path(cwd or root) / p
    try:
        return Path(os.path.realpath(p)).relative_to(os.path.realpath(root)).as_posix()
    except (ValueError, OSError):
        pass
    try:
        # An edit made in a private working copy of this repository is an
        # edit of the project's file: without this the turn looks as if it
        # changed nothing.
        from shared import working_copy
        return working_copy.project_path(p, root)
    except Exception:   # noqa: BLE001
        return None


def candidates(actions, root: Path, cwd: str, changed: dict) -> list:
    """The changed files this turn's tool calls name."""
    picked = []
    commands = []
    for a in actions or ():
        tool = getattr(a, "tool", "") or ""
        detail = getattr(a, "detail", "") or ""
        if tool in _EDIT_TOOLS and detail:
            raw = re.sub(r"\s+\(write \d+ chars\)$", "", detail.strip())
            rel = _rel(raw, root, cwd)
            if rel and rel in changed and rel not in picked:
                picked.append(rel)
        elif tool in _SHELL_TOOLS and detail:
            commands.append(detail.replace("\\", "/"))
    if commands:
        text = "\n".join(commands)
        for rel in changed:
            if rel not in picked and rel in text:
                picked.append(rel)
    return picked[:_MAX_FILES]


def _added_text(root: Path, rel: str, is_new: bool) -> str:
    if is_new:
        try:
            return (root / rel).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return ""
    diff = _git(root, "diff", "--no-color", "-U0", "--no-ext-diff", "HEAD", "--", rel)
    return "\n".join(line[1:] for line in diff.splitlines()
                     if line.startswith("+") and not line.startswith("+++"))


def scan(texts: dict, src: Path) -> dict:
    r = subprocess.run([sys.executable, "-c", _SCAN_MANY, str(src)], input=json.dumps(texts),
                       capture_output=True, text=True, encoding="utf-8", timeout=_TIMEOUT_S,
                       cwd=str(src.parent))
    if r.returncode != 0:
        return {}
    out = json.loads(r.stdout or "{}")
    return out if isinstance(out, dict) else {}


def problems(facts, root: Path = None, src: Path = None) -> list:
    """Reasons to send the turn back, one per finding.  Never raises."""
    try:
        if os.environ.get("VIBENODE_TURN_SCAN", "1") == "0" or facts is None:
            return []
        actions = getattr(facts, "turn_actions", None)
        if not actions:
            return []
        root = Path(root or ROOT)
        changed = _changed(root)
        if not changed:
            return []
        files = candidates(actions, root, getattr(facts, "cwd", "") or "", changed)
        texts = {}
        for rel in files:
            t = _added_text(root, rel, changed[rel])
            if t.strip():
                texts[rel] = t
        if not texts:
            return []
        found = scan(texts, Path(src or (ROOT / "src")))
        out = []
        for rel, items in found.items():
            for f in items:
                if len(out) >= _MAX_REPORTED:
                    break
                line = str(f.get("line") or "?")
                src_lines = texts.get(rel, "").splitlines()
                try:
                    shown = src_lines[int(line) - 1].strip()[:80]
                except (ValueError, IndexError):
                    shown = ""
                out.append(f"{rel}: {f.get('type', '?')} ({f.get('desc', '')})"
                           + (f" in the line \"{shown}\"" if shown and f.get("type") != "Your Own Words" else ""))
        if out:
            out.append("Publish would refuse these lines this turn added. Reword them now (made-up names "
                       "and values; for 'Your Own Words', the rule in neutral words of your own, never the "
                       "user's phrasing), then stop again.")
        return out
    except Exception:   # noqa: BLE001 - the scan never traps a turn
        return []
