"""The tests that guard what a turn changed, before the turn may say it is done.

Publish runs the whole suite, but long after the session that broke a test has
moved on, and in front of whoever pressed the button.  This moves the part of
that gate a session can answer for to the end of its own turn:

    python src/engine/turn_tests.py            # run by the session itself

- **Which files:** this turn's Write / Edit / MultiEdit / NotebookEdit targets
  inside this repository that git does not ignore.
- **Which tests:** the guards for the area a file is in (the API docs for a
  route, the vocabulary scan for page code, the layering and knob scans for
  Python), the test files named after the file, and the test files that mention
  it, up to a cap.  Publish still runs everything.
- **API docs first:** when a route file changed, the missing entries are
  written before the tests run (``web/api_docs_sync.py``).
- **Whose failure:** the working tree is shared by every session, so a failing
  test is run again in a clean copy of the last commit, without and then with
  only this turn's files.  Only a test that passes at the last commit and
  fails with this turn's files is held against the turn.
- **The stamp:** a run that does not fail leaves a stamp bound to the session
  and to the exact content of the files.  ``problems()`` is what the stop asks:
  a summary that says the work is finished needs that stamp.  Change a file
  after the run and the stamp no longer fits.

It fails OPEN everywhere: no session id, no git, a timeout or a fault in this
file lets the turn end as before and says so in the run's own output.

Preference ``tests_before_done``: ``off`` (default), ``observe`` (record what
would have been asked in ``data/turn_tests_watch.jsonl``, refuse nothing) or
``enforce``.  Kill switch: ``VIBENODE_TURN_TESTS=0``.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_EDIT_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})
# What counts as a change the tests can speak to.
_CODE = re.compile(r"^(?:src/|tests/|scripts/|docs/api/|[^/]+\.py$)")
_MAX_TESTS = 14          # test files in one run
_PER_FILE = 4            # test files picked for one changed file
_MAX_DIFFERENTIAL = 25   # failing tests run again in the clean copy
_GIT_TIMEOUT_S = 30
_FAILED = re.compile(r"^(?:FAILED|ERROR) (\S+?)(?: - .*)?$", re.M)
_COUNTS = re.compile(r"(\d+) (passed|failed|error|errors|skipped)")
MODES = ("off", "observe", "enforce")

# The guards of each area (src/shared/test_guards.py): fast scans that Publish
# fails on and that say exactly what to fix.
# Run as a script (the way a session runs it), only this file's folder is on
# the path; the packages live one level up.
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shared.test_guards import GUARDS as _GUARDS, NEVER as _NEVER, ROUTES as _ROUTES  # noqa: E402


def mode() -> str:
    """``off`` / ``observe`` / ``enforce``: the ``tests_before_done`` preference."""
    if os.environ.get("VIBENODE_TURN_TESTS", "1") == "0":
        return "off"
    try:
        from shared.config import get_kanban_config
        m = get_kanban_config().get("tests_before_done", "off")
    except Exception:   # noqa: BLE001 - no preference file reads as off
        return "off"
    return m if m in MODES else "off"


def _git(root: Path, *args, stdin: str = None) -> str:
    r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=_GIT_TIMEOUT_S, input=stdin)
    return r.stdout if r.returncode in (0, 1) else ""


def _rel(raw: str, root: Path, cwd: str):
    p = Path(raw)
    if not p.is_absolute():
        p = Path(cwd or root) / p
    try:
        return Path(os.path.realpath(p)).relative_to(os.path.realpath(root)).as_posix()
    except (ValueError, OSError):
        return None


def edited(actions, root: Path, cwd: str = "") -> list:
    """This turn's edit targets inside the repository: code, not ignored.

    A file the turn removed stays in the list (its tests still speak to it)."""
    picked = []
    for a in actions or ():
        if (getattr(a, "tool", "") or "") not in _EDIT_TOOLS:
            continue
        detail = (getattr(a, "detail", "") or "").strip()
        if not detail:
            continue
        # The bare path, with the size note a Write carries; an older reader
        # wrote "file_path: <path>".
        raw = re.sub(r"^(?:file_path|notebook_path):\s*", "", detail)
        rel = _rel(re.sub(r"\s+\(write \d+ chars\)$", "", raw), root, cwd)
        if rel and _CODE.match(rel) and rel not in picked:
            picked.append(rel)
    if not picked:
        return []
    ignored = set(_git(root, "check-ignore", "--stdin", stdin="\n".join(picked)).split("\n"))
    return [p for p in picked if p not in ignored]


_mentions_cache = {"at": 0.0, "root": None, "texts": {}}


def _test_texts(root: Path) -> dict:
    """``{tests/test_x.py: its text}``, re-read at most once a minute."""
    c = _mentions_cache
    if c["root"] == str(root) and time.time() - c["at"] < 60:
        return c["texts"]
    texts = {}
    for p in sorted((root / "tests").glob("test_*.py")):
        try:
            texts["tests/" + p.name] = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
    c.update(at=time.time(), root=str(root), texts=texts)
    return texts


def select(files: list, root: Path) -> list:
    """The test files to run for these changed files, most telling first."""
    texts = _test_texts(root)
    out = []

    def add(t: str) -> None:
        if t in texts and t not in out and not _NEVER.match(t):
            out.append(t)

    for f in files:                      # a changed test file is its own test
        if f.startswith("tests/test_") and f.endswith(".py"):
            add(f)
    for pattern, guards in _GUARDS:      # the guards of the area
        if any(pattern.match(f) for f in files):
            for g in guards:
                add(g)
    for f in files:                      # named after the file, then mentioning it
        if f.startswith("tests/"):
            continue
        base = f.rsplit("/", 1)[-1]
        stem = re.sub(r"[^a-z0-9]+", "_", base.rsplit(".", 1)[0].lower()).strip("_")
        if not stem or stem in ("__init__", "init"):
            continue
        mine = [t for t in texts if t == f"tests/test_{stem}.py"]
        mine += sorted(t for t in texts if t.startswith(f"tests/test_{stem}_"))
        word = re.compile(r"(?<![\w.-])" + re.escape(base) + r"(?![\w-])")
        counts = {t: len(word.findall(text)) for t, text in texts.items() if t not in mine}
        mine += [t for t, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])) if n]
        for t in [t for t in mine if not _NEVER.match(t)][:_PER_FILE]:
            add(t)
    return out[:_MAX_TESTS]


def fingerprint(files: list, root: Path) -> str:
    """The exact content of the turn's files: any later edit changes it."""
    h = hashlib.sha256()
    for f in sorted(files):
        h.update(f.encode("utf-8") + b"\0")
        try:
            h.update(hashlib.sha256((root / f).read_bytes()).digest())
        except OSError:
            h.update(b"absent")
    return h.hexdigest()


# ── The stamp ────────────────────────────────────────────────────────────

def stamp_dir() -> Path:
    return Path(tempfile.gettempdir()) / "vibenode-smart-termination" / "turn_tests"


def _stamp_path(session_id: str) -> Path:
    return stamp_dir() / (re.sub(r"[^A-Za-z0-9_.-]", "_", session_id) + ".json")


def read_stamp(session_id: str):
    try:
        st = json.loads(_stamp_path(session_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return st if isinstance(st, dict) else None


def write_stamp(session_id: str, record: dict) -> None:
    path = _stamp_path(session_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp%d" % os.getpid())
    tmp.write_text(json.dumps(record), encoding="utf-8")
    os.replace(tmp, path)


# ── What the stop asks ───────────────────────────────────────────────────

def command() -> str:
    return f'"{sys.executable}" "{Path(__file__).resolve()}"'


def _says_finished(card) -> bool:
    return isinstance(card, dict) and (card.get("type") == "done" or card.get("stands") == "applied")


def watch_path() -> Path:
    override = os.environ.get("VIBENODE_TURN_TESTS_WATCH_FILE")
    return Path(override) if override else ROOT / "data" / "turn_tests_watch.jsonl"


def _watch(session_id: str, files: list, tests: list, why: str) -> None:
    try:
        path = watch_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": round(time.time(), 1), "session": session_id,
                                 "files": files, "tests": tests, "why": why}) + "\n")
    except OSError:
        pass


def problems(facts, card=None, root: Path = None, session_id: str = "") -> list:
    """Reasons to send the turn back ([] = let it end).  Never raises.

    ``session_id`` is the id the session's own tools run under (the CLI's),
    which is what the run stamped; the engine may know the same session by
    the id it was launched with, so a stamp under either one counts."""
    try:
        m = mode()
        if m == "off" or facts is None or not _says_finished(card):
            return []
        ids = [i for i in dict.fromkeys((session_id, getattr(facts, "session_id", "") or "")) if i]
        sid = ids[0] if ids else ""
        actions = getattr(facts, "turn_actions", None)
        if not sid or not actions:
            return []
        root = Path(root or ROOT)
        files = edited(actions, root, getattr(facts, "cwd", "") or "")
        if not files:
            return []
        tests = select(files, root)
        if not tests:
            return []
        now = fingerprint(files, root)
        stamps = [st for st in (read_stamp(i) for i in ids) if st]
        stamp = next((st for st in stamps if st.get("fingerprint") == now), stamps[0] if stamps else {})
        current = stamp.get("fingerprint") == now
        if current and stamp.get("verdict") != "failed":
            return []
        shown = ", ".join(files[:4]) + (f" and {len(files) - 4} more" if len(files) > 4 else "")
        if current:
            broke = stamp.get("yours") or []
            why = (f"{len(broke)} test(s) this turn's files break still fail: "
                   + ", ".join(broke[:5]) + ("..." if len(broke) > 5 else ""))
        elif stamp:
            why = "the files changed after the tests last ran"
        else:
            why = "the tests that guard them have not run"
        if m == "observe":
            _watch(sid, files, tests, why)
            return []
        return [f"This turn changed {len(files)} file(s) of this repository ({shown}) and {why}. "
                f"Run {command()} (it runs only the tests for those files and holds only the "
                "failures those files cause against you), fix what it lists as yours, run it "
                "again until it passes, then check the summary again."]
    except Exception:   # noqa: BLE001 - the gate never traps a turn
        return []


# ── The run ──────────────────────────────────────────────────────────────

def _pytest(tree: Path, targets: list, seconds: float, src: Path = None) -> tuple:
    """``(exit code or None on timeout, output)`` of one serial pytest run."""
    env = dict(os.environ)
    env["VIBENODE_TEST_SOURCE"] = "turn-tests"
    env["VIBENODE_TEST_REUSE"] = "0"
    # No bytecode files: in the clean copy a file laid over within the same
    # second and of the same size as the one it replaces would otherwise run
    # from the replaced file's cached bytecode, and a broken change would pass.
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    # No -q of its own: the project's settings already pass one, and a second
    # one drops the closing line that says how many passed.
    cmd = [sys.executable, "-m", "pytest", *targets, "--no-header", "--tb=short",
           "-rfE", "-p", "no:cacheprovider"]
    try:
        r = subprocess.run(cmd, cwd=str(tree), env=env, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=seconds)
    except subprocess.TimeoutExpired as e:
        return None, (e.stdout or "") if isinstance(e.stdout, str) else ""
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def failing(output: str) -> list:
    """Node ids of the tests a pytest summary lists as failed or in error."""
    out = []
    for m in _FAILED.finditer(output or ""):
        if m.group(1) not in out:
            out.append(m.group(1))
    return out


def _counts(output: str) -> dict:
    tail = "\n".join((output or "").strip().splitlines()[-3:])
    out = {}
    for n, word in _COUNTS.findall(tail):
        out[word.rstrip("s") if word.startswith("error") else word] = int(n)
    return out


def clean_copy(root: Path, into: Path) -> bool:
    """A checkout of the last commit in ``into``; nothing in ``root`` changes.

    ``--shared`` borrows the repository's objects instead of hard-linking or
    copying them: a hard link fails when the temp folder is on another disk,
    and a copy of the whole history takes longer than the tests."""
    head = _git(root, "rev-parse", "HEAD").strip()
    if not head:
        return False
    r = subprocess.run(["git", "clone", "-q", "--shared", "--no-checkout", str(root), str(into)],
                       capture_output=True, timeout=120)
    if r.returncode != 0:
        return False
    r = subprocess.run(["git", "-C", str(into), "checkout", "-q", "--detach", head],
                       capture_output=True, timeout=120)
    return r.returncode == 0


def lay_over(root: Path, copy: Path, files: list) -> None:
    """Put this turn's files, as they are now, into the clean copy."""
    for f in files:
        src, dst = root / f, copy / f
        if src.is_file():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        elif dst.exists():
            dst.unlink()


def whose(failures: list, files: list, root: Path, seconds: float, run=_pytest) -> dict:
    """Sort failing tests: ``yours`` (pass at the last commit, fail with only
    this turn's files), ``before`` (already failing at the last commit) and
    ``others`` (pass with only this turn's files: something else in the shared
    tree breaks them).  A test file this turn wrote is always the turn's own."""
    picked = failures[:_MAX_DIFFERENTIAL]
    own_files = {f for f in files if f.startswith("tests/")}
    tmp = Path(tempfile.mkdtemp(prefix="vn-turn-tests-"))
    try:
        copy = tmp / "copy"
        if not clean_copy(root, copy):
            return {"yours": list(failures), "before": [], "others": [], "sorted": False}
        at_head = [t for t in picked if (copy / t.split("::", 1)[0]).is_file()
                   and t.split("::", 1)[0] not in own_files]
        before = set()
        if at_head:
            code, out = run(copy, at_head, seconds)
            before = set(failing(out)) if code is not None else set()
        lay_over(root, copy, files)
        code, out = run(copy, picked, seconds)
        with_mine = set(failing(out)) if code is not None else set(picked)
        yours = [t for t in picked if t in with_mine and t not in before]
        return {"yours": yours + failures[_MAX_DIFFERENTIAL:],
                "before": [t for t in picked if t in before],
                "others": [t for t in picked if t not in with_mine and t not in before],
                "sorted": True}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def sync_api_docs(root: Path) -> str:
    """Write the API-docs entries new routes lack; what it did, in a line."""
    try:
        r = subprocess.run([sys.executable, "-m", "web.api_docs_sync", "--write"],
                           cwd=str(root / "src"), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    lines = [ln for ln in (r.stdout or "").splitlines() if ln.startswith(("added:", "API docs:"))]
    return "\n".join(lines)


def run_for(session_id: str, facts, root: Path = None, seconds: float = None,
            run=_pytest, out=print) -> int:
    """Run the turn's tests and leave the stamp.  0 = nothing held against the
    turn, 1 = tests this turn's files break, 2 = nothing to run."""
    root = Path(root or ROOT)
    seconds = seconds or float(os.environ.get("VIBENODE_TURN_TESTS_SECONDS", "300") or 300)
    actions = getattr(facts, "turn_actions", None) if facts is not None else None
    files = edited(actions, root, getattr(facts, "cwd", "") or "") if actions else []
    if not files:
        out("Turn tests: this turn changed no code file of this repository with an edit tool. Nothing to run.")
        return 2
    record = {"at": round(time.time(), 1), "files": files, "tests": [], "yours": [],
              "verdict": "no_tests"}
    docs = sync_api_docs(root) if any(_ROUTES.match(f) for f in files) else ""
    if docs:
        out(docs)
    extra = ["docs/api/openapi.yaml"] if "added:" in docs else []
    tests = select(files, root)
    record["tests"] = tests
    if not tests:
        out("Turn tests: no test guards " + ", ".join(files) + ". Publish still runs the whole suite.")
    else:
        out(f"Turn tests: {len(files)} changed file(s) -> {len(tests)} test file(s): " + " ".join(tests))
        code, text = run(root, tests, seconds)
        if code is None:
            record["verdict"] = "timeout"
            out(f"Turn tests: no result within {int(seconds)} s. NOT proven; the turn is not held. "
                "Do not write that the tests passed.")
        elif code == 0:
            record["verdict"] = "passed"
            record["counts"] = _counts(text)
            out("Turn tests: " + (text.strip().splitlines() or ["passed"])[-1].strip("= "))
        else:
            fails = failing(text)
            if not fails:
                record["verdict"] = "error"
                out(text[-3000:])
                out("Turn tests: pytest could not run these files (see above). NOT proven; the turn is not held.")
            else:
                out("\n".join(text.strip().splitlines()[-(len(fails) + 12):]))
                sorted_out = whose(fails, files + extra, root, seconds, run)
                record["yours"] = sorted_out["yours"]
                record["verdict"] = "failed" if sorted_out["yours"] else "passed_yours"
                for key, label in (("yours", "Yours to fix (pass at the last commit, fail with your files)"),
                                   ("before", "Already failing at the last commit (not held against you)"),
                                   ("others", "Pass with only your files: broken by other changes in the shared tree (not held against you)")):
                    if sorted_out.get(key):
                        out(f"{label}:\n  " + "\n  ".join(sorted_out[key]))
                if not sorted_out.get("sorted"):
                    out("Could not make a clean copy to sort the failures, so all are listed as yours.")
    # The fingerprint is taken last: the API-docs step may have written a file.
    record["fingerprint"] = fingerprint(files, root)
    if session_id:
        write_stamp(session_id, record)
    if record["verdict"] == "failed":
        out(f"Turn tests: FAILED. Fix the {len(record['yours'])} test(s) listed as yours and run this again.")
        return 1
    out("Turn tests: OK for these files as they are now. Editing one of them again needs a new run.")
    return 0


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    sid = os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    if "--session" in argv:
        i = argv.index("--session")
        sid = argv[i + 1] if i + 1 < len(argv) else ""
    try:
        from engine import handoff_check
        facts = handoff_check.facts_for(sid, os.getcwd())
    except Exception:   # noqa: BLE001
        facts = None
    if facts is None:
        print("Turn tests: this session's history was not found, so there is nothing to judge. The turn is not held.")
        return 2
    return run_for(sid, facts)


if __name__ == "__main__":
    raise SystemExit(main())
