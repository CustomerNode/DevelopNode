"""Reuse a passing test run on identical files, and skip the A/B tests when
nothing they depend on changed.

The full publish run is real work: 2,176 s of test time over 8 workers, about
5 minutes on a quiet machine.  Most of the time the files being
published are byte-for-byte the files a full run already passed on, so:

* **Whole-suite reuse.**  Every full run that passes records a fingerprint
  (``record_run``, called from ``tests/conftest.py`` on the xdist controller):
  the content hash of every tracked and untracked non-ignored file, plus the
  interpreter.  When the publish gate (``src/web/routes/test_api.py``) finds a
  record under ``MAX_AGE_S`` old whose fingerprint equals the working tree's,
  it does not run the tests again and the commit message says which run it
  reused.  ``src/web/test_prewarm.py`` starts a full run by itself once editing
  has been quiet for a while, so the fingerprint usually matches at publish.
* **A/B area skip.**  The Controlled A/B Test, AI Compare and A/B script tests
  are 411 of those 2,176 s and depend only on a small set of files
  (``area_files``: the test files, everything they import inside this
  repository, transitively, every file of a package they import, plus the
  suite's shared setup).  When the whole fingerprint differs but the area's
  does not, the gate runs everything except those three files and the commit
  says so.  ``tests/test_gate_reuse.py`` pins the area: the closure must never
  reach ``src/web/``, ``src/engine/`` or ``src/web/static/``.

A record counts only when the run covered the whole suite (``scope_of``:
``tests/`` as the target, no ``-k`` / ``-m`` / ``--deselect`` / ``--lf`` /
``--sw``, no ignores beyond Code Pipeline's and the A/B files), exited 0, and
ran under the same interpreter.  ``VIBENODE_TEST_REUSE=0`` turns both reuses
off.

A record stands in only for what its run really ran:

* It says which parts did not run (``missing``: tests skipped because the test
  browser or Node is absent).  A record that names a part, or that does not
  say, is never reused as the whole suite.
* Its A/B tests count as run (``ab_covered``) only when every A/B file had a
  test that passed and none of their tests was skipped (``ab_ran``).
* A run that left the A/B tests out is recorded only when the gate named the
  run that did run them and that run checks out (``ab_evidence``); its record
  keeps that run's time (``ab_evidence_at``), so the stand-in ends ``MAX_AGE_S``
  after the A/B tests last ran, however often it is passed on.
"""

from __future__ import annotations

import ast
import json
import os
import re
import sys
import time
from pathlib import Path

from shared import code_fingerprint

REPO_ROOT = Path(__file__).resolve().parents[2]
RUNS_FILE = REPO_ROOT / "data" / "test_runs.json"   # gitignored
MAX_AGE_S = 24 * 3600
KEEP_RECORDS = 30

CODE_PIPELINE_GLOB = "tests/test_code_pipeline*.py"
AB_TESTS = (
    "tests/test_controlled_ab_test.py",
    "tests/test_ai_compare.py",
    "tests/test_ab_test_script.py",
)
# The suite's shared setup applies to the A/B tests too (sandboxing fixtures,
# the kill guards), so a change there re-runs them.  Its own imports (src/web/,
# src/engine/) are not followed: they are what it sandboxes, not what the A/B
# tests exercise.
AB_SHARED = ("tests/conftest.py", "pyproject.toml")
AREA_FORBIDDEN = ("src/web/", "src/engine/", "src/web/static/")


def enabled() -> bool:
    return os.environ.get("VIBENODE_TEST_REUSE", "1") != "0"


def interpreter() -> str:
    return "%s %s" % (sys.version.split()[0], sys.prefix)


# ── files and hashes ────────────────────────────────────────────────────────
# The hashing itself lives in ``shared/code_fingerprint.py``: a land from a
# private working copy binds its evidence to the same fingerprint, so the two
# can never disagree on what "the same files" means.

_hash_cache = code_fingerprint._hash_cache
_file_hash = code_fingerprint.file_hash
_digest = code_fingerprint.digest


def listed_files(repo: Path = REPO_ROOT) -> list[str]:
    """Every tracked file plus every untracked file git does not ignore,
    repo-relative with forward slashes, sorted; files that exist on disk."""
    return code_fingerprint.listed_files(repo)


def _internal_imports(path: Path, repo: Path) -> set[str]:
    """Repo-relative paths of the modules ``path`` imports from this repo."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError):
        return set()
    names: set[str] = set()
    beside: set[Path] = set()      # relative imports, as paths without a suffix
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module)
            names.update(node.module + "." + a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level:
            base = path.parent
            for _ in range(node.level - 1):
                base = base.parent
            stem = base.joinpath(*(node.module.split(".") if node.module else ()))
            beside.add(stem)
            beside.update(stem / a.name for a in node.names)
    found: set[str] = set()
    for stem in beside:
        for cand in (stem.parent / (stem.name + ".py"), stem / "__init__.py"):
            if cand.is_file():
                try:
                    found.add(cand.relative_to(repo).as_posix())
                except ValueError:      # above the repository: not ours
                    pass
                break
    for name in names:
        parts = name.split(".")
        for i in range(len(parts), 0, -1):
            # App code lives under src/ (on the import path); tests at the top.
            base = repo.joinpath("src", *parts[:i])
            if not (base.with_suffix(".py").is_file() or (base / "__init__.py").is_file()):
                base = repo.joinpath(*parts[:i])
            if base.with_suffix(".py").is_file():
                found.add(base.with_suffix(".py").relative_to(repo).as_posix())
                break
            if (base / "__init__.py").is_file():
                found.add((base / "__init__.py").relative_to(repo).as_posix())
                break
    return found


def area_files(repo: Path = REPO_ROOT) -> list[str]:
    """The A/B tests, everything they import inside the repo (transitively),
    the A/B scripts, and the suite's shared setup.

    A package of ``src/`` that they import is taken whole, subfolders
    included: the A/B code also starts files of its own package as commands,
    by path, and no import names those."""
    seen: set[str] = set()
    todo = list(AB_TESTS) + sorted(
        p.relative_to(repo).as_posix() for p in (repo / "scripts").glob("*.py")
        if "ab_test" in p.name or "ai_compare" in p.name)
    while todo:
        rel = todo.pop()
        if rel in seen or not (repo / rel).is_file():
            continue
        seen.add(rel)
        todo.extend(_internal_imports(repo / rel, repo) - seen)
        if rel.startswith("src/") and rel.endswith("/__init__.py"):
            todo.extend(q.relative_to(repo).as_posix() for q in (repo / rel).parent.rglob("*.py"))
    seen.update(s for s in AB_SHARED if (repo / s).is_file())
    return sorted(seen)


def whole_digest(repo: Path = REPO_ROOT) -> str:
    """``fingerprint(repo)["all"]`` alone, without the A/B area walk."""
    return _digest(repo, listed_files(repo))


def fingerprint(repo: Path = REPO_ROOT) -> dict:
    files = listed_files(repo)
    area = set(area_files(repo))
    return {
        "all": _digest(repo, files),
        "ab": _digest(repo, [f for f in files if f in area]),
        "files": len(files),
        "interpreter": interpreter(),
    }


# ── what a pytest run covered ───────────────────────────────────────────────

def scope_of(config, repo: Path = REPO_ROOT) -> dict:
    """{"full": bool, "ab_ignored": bool} for a pytest ``config``: did the run
    target the whole suite with nothing deselected?"""
    def opt(name, default=None):
        try:
            return config.getoption(name)
        except (ValueError, AttributeError):
            return default

    tests_dir = (repo / "tests").resolve()
    inv = Path(str(getattr(getattr(config, "invocation_params", None), "dir", repo)))
    targets = list(getattr(config, "args", None) or [])
    full = bool(targets)
    for t in targets:
        try:
            if Path(t if os.path.isabs(t) else inv / t).resolve() != tests_dir:
                full = False
        except OSError:
            full = False
    if opt("keyword") or opt("markexpr") or opt("deselect") or opt("lf") or opt("failedfirst"):
        full = False
    if opt("collectonly") or opt("setuponly") or opt("setupplan"):
        full = False
    # Resumed part-way: the tests before the resume point did not run.
    if opt("stepwise") or opt("stepwise_skip") or opt("stepwise_reset"):
        full = False
    ab = {Path(a).as_posix() for a in AB_TESTS}
    ab_ignored = False
    for ig in opt("ignore") or []:
        try:
            rel = Path(ig if os.path.isabs(ig) else inv / ig).resolve().relative_to(repo.resolve()).as_posix()
        except ValueError:
            full = False
            continue
        if rel in ab:
            ab_ignored = True
        else:
            full = False
    for g in opt("ignore_glob") or []:
        if str(g).replace("\\", "/") != CODE_PIPELINE_GLOB:
            full = False
    return {"full": full, "ab_ignored": ab_ignored}


# ── what really ran ─────────────────────────────────────────────────────────
# A skipped test is not a test that ran.  Two whole groups of tests skip when
# the machine lacks their tool: the browser tests without the test browser,
# and the tests that run page code without Node.  A run where that happened
# passed less than its count says, so the part is named by its skip reason.
# Node is asked first: "Playwright ships no Node binary" is about Node.
_NODE_REASON = re.compile(r"\bnode\b", re.I)
_BROWSER_REASON = re.compile(r"chromium|playwright|no browser could be launched", re.I)
_PART_WORDS = {
    "browser": ("browser test", "The test browser is missing: install it with "
                                "\"python -m playwright install chromium\"."),
    "node": ("Node test", "Node was not found, on the path or inside Playwright."),
}


def missing_part(reason) -> str | None:
    """"browser" or "node" when a skip reason says that tool is absent."""
    text = str(reason or "")
    if _NODE_REASON.search(text):
        return "node"
    if _BROWSER_REASON.search(text):
        return "browser"
    return None


def missing_parts(reasons) -> dict:
    """{part: tests skipped for want of it} over skip reasons; {} when every
    required part ran."""
    out: dict = {}
    for reason in reasons:
        part = missing_part(reason)
        if part:
            out[part] = out.get(part, 0) + 1
    return out


def missing_lines(missing) -> list:
    """One line per part that did not run, for the gate's output.  They start
    with "[tests]": the dialog reads a line that starts with a failure word
    as a failing test."""
    out = []
    for part in sorted(missing or {}):
        n = int(missing[part])
        what, fix = _PART_WORDS[part]
        out.append("[tests] Not accepted: %d %s%s did not run here. %s"
                   % (n, what, "" if n == 1 else "s", fix))
    return out


def ab_ran(passed, skipped) -> bool:
    """Did the A/B tests really run?  ``passed`` and ``skipped`` are node ids.
    Every A/B file needs a test that passed, and none of their tests may have
    been skipped: a skipped test has a timing and proves nothing."""
    passed = list(passed)
    if any(str(i).startswith(f + "::") for i in skipped for f in AB_TESTS):
        return False
    return all(any(str(i).startswith(f + "::") for i in passed) for f in AB_TESTS)


# ── records ─────────────────────────────────────────────────────────────────

def _load(path: Path = RUNS_FILE) -> list:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def record_run(*, fp: dict, passed: int, skipped: int, failed: int, seconds: float,
               ab_covered: bool, source: str, command: str, ab_reused_from=None,
               missing=None, ab_evidence_at=None,
               path: Path = RUNS_FILE, now: float | None = None) -> dict:
    """Append one record of a passing, whole-suite run.  Returns it.

    ``missing`` is what ``missing_parts`` found ({} when everything ran); a
    record written without it does not say what ran and is never reused.
    ``ab_evidence_at`` is the finish time of the run whose A/B tests this one
    left out (``ab_evidence``)."""
    rec = {
        "finished": now if now is not None else time.time(),
        "all": fp["all"], "ab": fp["ab"], "interpreter": fp["interpreter"],
        "files": fp.get("files"),
        "passed": int(passed), "skipped": int(skipped), "failed": int(failed),
        "seconds": round(float(seconds), 1),
        "ab_covered": bool(ab_covered), "source": source, "command": command[:300],
    }
    if ab_reused_from is not None:
        rec["ab_reused_from"] = ab_reused_from
    if missing is not None:
        rec["missing"] = {str(k): int(v) for k, v in dict(missing).items()}
    if ab_evidence_at is not None:
        rec["ab_evidence_at"] = float(ab_evidence_at)
    records = _load(path)
    records.append(rec)
    records = records[-KEEP_RECORDS:]
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(records, indent=1), encoding="utf-8")
    os.replace(tmp, path)
    return rec


def same_tree(start: dict | None, end: dict | None) -> bool:
    """Did the run end on the files it started on?  A pass proves only the code
    that was there for the whole run: a file edited while the tests ran was
    tested in part or not at all, and a record under the later fingerprint
    would let a publish skip the tests for code that never passed them."""
    return bool(start) and bool(end) and all(
        start.get(k) == end.get(k) for k in ("all", "ab", "interpreter"))


def record_if_unchanged(start: dict | None, *, repo: Path = REPO_ROOT, **fields):
    """Record a passing run only when the working tree is the one it started
    on (``start`` is the fingerprint taken before the first test).  Returns the
    record, or None when the files changed or no start was taken."""
    end = fingerprint(repo)
    if not same_tree(start, end):
        return None
    return record_run(fp=end, **fields)


def plan(repo: Path = REPO_ROOT, path: Path = RUNS_FILE, now: float | None = None,
         fp: dict | None = None) -> dict:
    """What the gate may reuse for the working tree as it is now:
    {"whole": record or None, "ab": record or None, "fingerprint": fp}."""
    now = now if now is not None else time.time()
    fp = fp or fingerprint(repo)
    whole = ab = None
    for rec in reversed(_load(path)):
        if not _usable(rec, fp, now):
            continue
        # The whole suite: nothing missing, and A/B tests that ran in this run
        # or in the one it names, no longer ago than a record may be old.
        if (whole is None and not rec["missing"] and rec.get("all") == fp["all"]
                and (rec.get("ab_covered") or _young(rec.get("ab_evidence_at"), now))):
            whole = rec
        if ab is None and rec.get("ab_covered") and rec.get("ab") == fp["ab"]:
            ab = rec
        if whole and ab:
            break
    return {"whole": whole, "ab": ab, "fingerprint": fp}


def _young(at, now: float) -> bool:
    try:
        return 0 <= now - float(at) <= MAX_AGE_S
    except (TypeError, ValueError):
        return False


def _usable(rec, fp: dict, now: float) -> bool:
    """A record of this interpreter, young enough, that passed and says what
    ran (``missing`` present; it may still name a part)."""
    return (isinstance(rec, dict) and rec.get("interpreter") == fp.get("interpreter")
            and _young(rec.get("finished"), now) and not int(rec.get("failed") or 0)
            and isinstance(rec.get("missing"), dict))


def ab_evidence(at, fp: dict | None, path: Path = RUNS_FILE, now: float | None = None):
    """The finish time of the recorded run that really ran the A/B tests on
    the A/B files of ``fp``, when ``at`` names one; else None.

    ``at`` is what the gate hands to the run it starts without the A/B tests.
    It is looked up, never believed: a run that left them out by hand names no
    run, and a record that itself left them out is not proof for another."""
    try:
        at = float(at)
    except (TypeError, ValueError):
        return None
    now = now if now is not None else time.time()
    fp = fp or {}
    for rec in _load(path):
        if (_usable(rec, fp, now) and rec.get("finished") == at and rec.get("ab_covered")
                and rec.get("ab") == fp.get("ab")):
            return at
    return None


def when_label(ts: float, now: float | None = None) -> str:
    """'20:41' today, else 'Nov 2 20:41'."""
    now = now if now is not None else time.time()
    t = time.localtime(ts)
    if time.localtime(now)[:3] == t[:3]:
        return time.strftime("%H:%M", t)
    return time.strftime("%b %d %H:%M", t).replace(" 0", " ")
