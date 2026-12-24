"""Safeguards: a correction given once becomes a check, not a note to remember.

When the user answers a finished summary with a Problem reply, or flags it,
the session that gets the reply proposes ONE safeguard for its project, so the
same fault is caught by a rule the next time.  A safeguard is one of

    tool_guard    a file exposing  decide(tool_name, tool_input, cwd) -> reason or None
                  asked before every tool call of the project's sessions
    stop_check    a file exposing  problems(card, message, facts) -> [reasons]
                  asked when a turn ends on its summary
    test          a command and the files it covers: a summary that says done
                  after editing a covered file needs the command shown passing
                  by a run made after the last such edit

**Nothing new enforces itself.**  A proposal is tried first (it must catch the
fault and let a correct case through; a test must have been seen failing in
the session's own history and must pass now), then waits.  The summary check
puts an Approve band on the session's summary, written from the record in
fixed words, and only the user's own message ``Approve sg-<id>`` in that
session's history turns the safeguard on.  The id is made from the
safeguard's content, so an approval answers exactly what was shown, and a
file changed afterwards no longer matches it.

**Nothing is removed without the user either.**  Retiring a safeguard,
letting one through once and raising a notes limit are requests that wait for
the same kind of message (``sr-``, ``so-``, ``sn-`` ids).

**Two classes, set when it is approved.**  ``serious`` guards against a rare
failure with high damage (security, lost data, money, publishing);
``ordinary`` is everything else.  Silence is not a verdict: a serious
safeguard that never fires is on no list, and an ordinary one that stays
silent is only listed for review.  The review list also names a safeguard
that is noisy (let through three times, or wrong more often than right),
redundant (another caught every case it caught) or obsolete (the files it
protects are gone).  A serious safeguard that cannot run refuses; an ordinary
one steps aside and is listed as broken.

**A cost line.**  Every time a safeguard stops something, every time the user
lets it through, and the time its checks add are recorded, and shown on the
scoreboard (``scripts/capability_ledger.py``).

**A notes budget.**  A project's notes (its ``CLAUDE.md`` and the files that
file includes) each have a size limit, set the first time they are seen.  A
rule that a named check now enforces shrinks to one line pointing at the
check; the budget is on notes, never on checks.  Lowering a limit is free,
raising one waits for the user.

Where it lives.  The cases quote the user's words and the safeguard files may
name private things, so everything is kept in ``data/safeguards/`` on this
machine: ``<project key>/registry.json``, the safeguard files and their
cases beside it, and one ``events.jsonl``.

Two rules start by recording only (``data/safeguards/watch.jsonl``):
``learning_propose`` (a summary that answers a Problem reply or a flag with
no safeguard proposed and no reason recorded) and ``notes_budget`` (notes
growing past their limit).  Each is ``observe`` (the default), ``enforce`` or
``off``.  A safeguard the user approved enforces from that tap; that is what
the tap means.  Kill switch: ``VIBENODE_SAFEGUARDS=0``.

Stated limits: a tool guard is asked with the folder a call runs in, not the
session, so letting one through lasts fifteen minutes for the whole project;
a test is matched by its command's text; an edit made by a shell command is
not seen by the notes guard (the check at the end of the turn sees the size);
the history file belongs to the same user account, so an approval read from
it is a record, not a lock.
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import importlib.util
import json
import math
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Optional

ROOT = Path(__file__).resolve().parents[2]
KINDS = ("test", "stop_check", "tool_guard")
CLASSES = ("serious", "ordinary")
MODES = ("off", "observe", "enforce")
PREF_PROPOSE = "learning_propose"
PREF_NOTES = "notes_budget"
SG, SO, SR, SN = "sg-", "so-", "sr-", "sn-"
PREFIXES = (SG, SO, SR, SN)
CAME_BACK = (("Problem:", "problem"), ("Flagged summary:", "flag"))
EDIT_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})
SHELLS = frozenset({"Bash", "PowerShell"})
OVERRIDE_SECONDS = 15 * 60     # how long an unused "let it through once" stays available
NOISY_OVERRIDES = 3            # let through this often, it is listed as noisy
NOISY_MIN_FIRED = 5            # "wrong more often than right" needs this many firings
REDUNDANT_MIN_FIRED = 3
SILENT_DAYS = 90               # an ordinary safeguard silent this long is listed for review
NOTES_STEP = 10_000            # a first limit is the size rounded up to this many bytes
NOTES_FLOOR = 20_000
TEST_TIMEOUT_S = 600
REPLAY_FILES = 40              # a proposal is tried on this many of the project's recent histories
REPLAY_SECONDS = 15
WHAT_MAX_CHARS = 160
WHAT_MIN_WORDS = 4
SAME_FIRING_SECONDS = 600      # the same call refused again within this is one firing
_ID = re.compile(r"^s[gorn]-[0-9a-f]{8}$")
_APPROVE = re.compile(r"^\W*Approve\s+(s[gorn]-[0-9a-f]{8})\b")
_PROPOSE_RUN = re.compile(r"(?<![\w])safeguards(?:\.py)?[\"']?\s+(?:propose|none)\b")
_NOTE = re.compile(r"⟦VN-(?:MOBILE|NOTE)⟧.*?⟦/VN-(?:MOBILE|NOTE)⟧", re.S)


class Refused(Exception):
    """A proposal or request that does not meet the rules; the message says why."""


# ── Switches and places ────────────────────────────────────────────────────

def on() -> bool:
    return os.environ.get("VIBENODE_SAFEGUARDS", "1") != "0"


def mode(pref: str) -> str:
    """``off`` / ``observe`` / ``enforce`` for one of the two recording rules."""
    if not on():
        return "off"
    try:
        from shared.config import get_kanban_config
        m = get_kanban_config().get(pref, "observe")
    except Exception:   # noqa: BLE001 - no preference file reads as the starting mode
        return "observe"
    return m if m in MODES else "observe"


def data_dir() -> Path:
    override = os.environ.get("VIBENODE_SAFEGUARDS_DIR")
    return Path(override) if override else ROOT / "data" / "safeguards"


def command() -> str:
    """This file's command line with full paths: a session's shell may be in any folder."""
    exe = Path(sys.executable or "python")
    if exe.name.lower() == "pythonw.exe" and (exe.parent / "python.exe").exists():
        exe = exe.parent / "python.exe"
    return '"%s" "%s"' % (exe.as_posix(), Path(__file__).resolve().as_posix())


def key_of(project) -> str:
    from shared.paths import encode_cwd
    return encode_cwd(str(project))


def _git_top(folder: str) -> str:
    try:
        r = subprocess.run(["git", "-C", folder, "rev-parse", "--show-toplevel"], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def _home_of(cwd: str) -> str:
    """The folder a session's work belongs to: a private working copy is a
    checkout of its project, so work there is the project's."""
    home = os.path.realpath(cwd) if cwd else ""
    try:
        from shared import working_copy
        hit = working_copy.find(cwd) if cwd else None
        if hit and hit.get("repo"):
            home = os.path.realpath(hit["repo"])
    except Exception:   # noqa: BLE001
        pass
    return home


def project_root(cwd: str = "") -> Path:
    """The project a folder belongs to: the one already on record that holds
    it, else its repository's top folder, else the folder itself."""
    cwd = cwd or os.getcwd()
    found = _project_for(cwd)
    if found is not None:
        return found[0]
    home = _home_of(cwd)
    return Path(_git_top(home) or home)


# ── The record ─────────────────────────────────────────────────────────────

def _real(project) -> str:
    """One name per project: a folder reached through a link is the folder it leads to."""
    return os.path.realpath(str(project))


def _blank(project) -> dict:
    return {"project": _real(project), "safeguards": {}, "overrides": {}, "retires": {}, "raises": {}, "notes": {}}


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp%d" % os.getpid())
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


class _Lock:
    """One writer of a project's record at a time.  A folder is the lock:
    making one is atomic everywhere, and one left by a process that died is
    taken over after thirty seconds."""

    def __init__(self, path: Path):
        self.path = path

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + 10
        while True:
            try:
                os.mkdir(self.path)
                return self
            except FileExistsError:
                try:
                    if time.time() - os.stat(self.path).st_mtime > 30:
                        os.rmdir(self.path)
                        continue
                except OSError:
                    continue
                if time.monotonic() > deadline:
                    raise TimeoutError("the safeguards record is busy")
                time.sleep(0.02)

    def __exit__(self, *_exc):
        try:
            os.rmdir(self.path)
        except OSError:
            pass


def _folder(project) -> Path:
    return data_dir() / key_of(_real(project))


def load(project) -> dict:
    reg = _read_json(_folder(project) / "registry.json")
    if not isinstance(reg, dict):
        return _blank(project)
    for k, v in _blank(project).items():
        reg.setdefault(k, v)
    return reg


def update(project, change) -> dict:
    """Read the project's record, apply *change* to it and write it back, as one step."""
    folder = _folder(project)
    with _Lock(folder / ".lock"):
        reg = load(project)
        change(reg)
        _write_json(folder / "registry.json", reg)
    _idx["at"] = 0.0
    return reg


_idx = {"at": 0.0, "dir": "", "rows": []}
_reg_cache: dict = {}
_home_cache: dict = {}


def reset_caches() -> None:
    _idx.update(at=0.0, dir="", rows=[])
    _reg_cache.clear()
    _home_cache.clear()
    _mods.clear()
    _shas.clear()
    _recent_firings.clear()


def _index() -> list:
    """``[(project folder, record folder)]`` for every project with a record,
    listed again at most every five seconds: this is asked on every tool call."""
    now, d = time.monotonic(), str(data_dir())
    if now - _idx["at"] > 5 or _idx["dir"] != d:
        rows = []
        try:
            folders = [p for p in data_dir().iterdir() if p.is_dir()]
        except OSError:
            folders = []
        for p in folders:
            reg = _read_json(p / "registry.json")
            if isinstance(reg, dict) and reg.get("project"):
                rows.append((os.path.realpath(reg["project"]), p))
        _idx.update(at=now, dir=d, rows=rows)
    return _idx["rows"]


def _project_for(cwd: str):
    """``(project folder, its record)`` for the project that holds *cwd*, or None."""
    rows = _index()
    if not rows:
        return None
    key = cwd or ""
    if key not in _home_cache:
        if len(_home_cache) > 500:
            _home_cache.clear()
        _home_cache[key] = _home_of(key)
    home = _home_cache[key]
    best = None
    for proj, folder in rows:
        if (home == proj or home.startswith(proj + os.sep)) and (best is None or len(proj) > len(best[0])):
            best = (proj, folder)
    if best is None:
        return None
    path = best[1] / "registry.json"
    try:
        stamp = os.stat(path).st_mtime_ns
    except OSError:
        return None
    hit = _reg_cache.get(str(path))
    if not hit or hit[0] != stamp:
        reg = _read_json(path)
        if not isinstance(reg, dict):
            return None
        for k, v in _blank(best[0]).items():
            reg.setdefault(k, v)
        hit = _reg_cache[str(path)] = (stamp, reg)
    return Path(best[0]), hit[1]


def _all(project=None) -> list:
    if project is not None:
        return [(Path(project), load(project))]
    return [(Path(proj), load(proj)) for proj, _folder_ in _index()]


def log_event(project, sid: str, event: str, **more) -> None:
    """One line in the events file.  Never raises: a record never stops a call."""
    try:
        rec = {"ts": round(time.time(), 1), "project": str(project), "id": sid, "event": event}
        rec.update({k: v for k, v in more.items() if v not in (None, "", [], {})})
        path = data_dir() / "events.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8", errors="backslashreplace") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:   # noqa: BLE001
        pass


def events(project=None) -> list:
    out = []
    try:
        fh = open(data_dir() / "events.jsonl", encoding="utf-8", errors="replace")
    except OSError:
        return out
    want = os.path.realpath(str(project)) if project is not None else None
    with fh:
        for line in fh:
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict) and (want is None or os.path.realpath(str(rec.get("project") or "")) == want):
                out.append(rec)
    return out


# ── The session's own history ──────────────────────────────────────────────

def history_path(session_id: str, cwd: str = "") -> Optional[Path]:
    from engine import done_bar
    return done_bar.transcript_path(session_id, cwd)


def _said(row: dict) -> str:
    """The person's own words in one history line, or '' when the line is a
    tool's answer, an automated message or the stop's own feedback."""
    from engine import done_bar
    if row.get("type") != "user" or row.get("isSidechain"):
        return ""
    msg = row.get("message") if isinstance(row.get("message"), dict) else {}
    content = msg.get("content")
    if isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
        return ""
    said = done_bar._text_of(content)
    if not said.strip() or said.lstrip().startswith("Stop hook feedback") or done_bar._automated(said, row):
        return ""
    return done_bar._HIDDEN_NOTE.sub("", said).strip()


def approvals_in(path) -> list:
    """Every ``Approve s?-<id>`` the person sent in this history, in order.
    Lines that cannot hold one are skipped unread, so a long history costs
    one pass over its text."""
    out = []
    try:
        fh = open(path, encoding="utf-8", errors="replace")
    except (OSError, TypeError):
        return out
    with fh:
        for line in fh:
            if "Approve s" not in line or '"user"' not in line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            m = _APPROVE.match(_said(row)) if isinstance(row, dict) else None
            if m:
                out.append(m.group(1))
    return out


def turn(path) -> dict:
    """What the session's history shows since the person's latest message:
    ``{words, runs: [{detail, ok, output}], seen_failing: [commands]}``; the
    shell runs of the whole history are in ``all_runs``."""
    from engine import done_bar
    out = {"words": "", "runs": [], "all_runs": []}
    calls: dict = {}
    try:
        fh = open(path, encoding="utf-8", errors="replace")
    except (OSError, TypeError):
        return out
    with fh:
        for line in fh:
            if '"tool_result"' in line:
                ids = done_bar._TUID.findall(line)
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
            msg = row.get("message") if isinstance(row.get("message"), dict) else {}
            content = msg.get("content")
            if row.get("type") == "assistant":
                for b in content if isinstance(content, list) else ():
                    if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") in SHELLS and b.get("id"):
                        inp = b.get("input") if isinstance(b.get("input"), dict) else {}
                        calls[b["id"]] = str(inp.get("command") or "")
                continue
            for b in content if isinstance(content, list) else ():
                if isinstance(b, dict) and b.get("type") == "tool_result" and b.get("tool_use_id") in calls:
                    run = {"detail": calls.pop(b["tool_use_id"]), "ok": not b.get("is_error"),
                           "output": done_bar._text_of(b.get("content"))[-done_bar.OUTPUT_KEPT:]}
                    out["runs"].append(run)
                    out["all_runs"].append(run)
            said = _said(row)
            if said:
                out["words"], out["runs"] = said, []
    return out


def came_back(words: str) -> str:
    """``problem`` / ``flag`` when the person's message corrects finished work, else ''."""
    w = _NOTE.sub("", words or "").lstrip()
    for prefix, how in CAME_BACK:
        if w.startswith(prefix):
            return how
    return ""


# ── Trying a proposal before it is shown ───────────────────────────────────

_mods: dict = {}
_shas: dict = {}


def _sha(path) -> str:
    st = os.stat(path)
    key = (str(path), st.st_mtime_ns, st.st_size)
    if key not in _shas:
        if len(_shas) > 500:
            _shas.clear()
        _shas[key] = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    return _shas[key]


def _module(path, sha: str):
    key = (str(path), sha)
    if key not in _mods:
        spec = importlib.util.spec_from_file_location("vn_safeguard_" + sha[:16], path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _mods[key] = mod
    return _mods[key]


def _facts(spec, project) -> SimpleNamespace:
    """A case's facts as the stop gives them: the keys a case sets, over empty ones."""
    base = {"cwd": str(project), "session_id": "", "last_user": "", "requests": [], "history": [],
            "actions": [], "turn_actions": []}
    given = spec if isinstance(spec, dict) else {}
    for name in ("actions", "turn_actions"):
        if isinstance(given.get(name), list):
            given = dict(given, **{name: [SimpleNamespace(tool=str(a.get("tool") or ""), detail=str(a.get("detail") or ""),
                                                          ok=bool(a.get("ok", True)), output=str(a.get("output") or ""),
                                                          returned=True)
                                          for a in given[name] if isinstance(a, dict)]})
    base.update(given)
    return SimpleNamespace(**base)


def _ask_guard(mod, case: dict, project) -> str:
    inp = case.get("input") if isinstance(case.get("input"), dict) else {}
    return str(mod.decide(str(case.get("tool") or ""), inp, str(case.get("cwd") or project)) or "")


def _ask_check(mod, case: dict, project) -> list:
    card = case.get("card") if isinstance(case.get("card"), dict) else {}
    return [str(p) for p in (mod.problems(card, str(case.get("message") or ""), _facts(case.get("facts"), project)) or [])]


def _failed_output(output: str) -> bool:
    try:
        from engine import handoff_evidence
        return handoff_evidence._failed(output or "") is not None
    except Exception:   # noqa: BLE001
        return False


def qualify_file(kind: str, path, case: dict, project) -> dict:
    """Try a tool guard or stop check on its case: it must catch the fault
    and let the correct case through.  Raises ``Refused`` otherwise."""
    if not isinstance(case, dict) or not isinstance(case.get("fault"), dict) or not isinstance(case.get("clean"), dict):
        raise Refused('The case needs two parts: "fault" (what must be caught) and "clean" (what must pass).')
    try:
        mod = _module(path, _sha(path))
    except Exception as e:   # noqa: BLE001
        raise Refused(f"The file does not load ({type(e).__name__}: {e}).")
    need = "decide" if kind == "tool_guard" else "problems"
    if not callable(getattr(mod, need, None)):
        raise Refused(f"A {kind.replace('_', ' ')} file must define {need}(...).")
    ask = _ask_guard if kind == "tool_guard" else _ask_check
    try:
        caught, passed = ask(mod, case["fault"], project), ask(mod, case["clean"], project)
    except Exception as e:   # noqa: BLE001
        raise Refused(f"The file raised on its own case ({type(e).__name__}: {e}).")
    if not caught:
        raise Refused("It did not catch the fault in its own case, so it would not have caught what came back.")
    if passed:
        why = passed if isinstance(passed, str) else "; ".join(passed)
        raise Refused("It also stopped the correct case (" + why[:200] + "), so it would raise false alarms.")
    return {"fault": (caught if isinstance(caught, str) else "; ".join(caught))[:300], "clean": "let through"}


def qualify_test(cmd: str, folder, seen: list) -> dict:
    """A test safeguard: its command was seen failing in the session's own
    history (the fault), and passes now (the fix)."""
    red = any(cmd in " ".join(r["detail"].split()) and (not r["ok"] or _failed_output(r["output"])) for r in seen)
    if not red:
        raise Refused("This command was never seen failing in your history. Show it fail on the fault first "
                      "(run it against the code as it was when the problem came back), then fix, then propose.")
    started = time.monotonic()
    try:
        r = subprocess.run(cmd, shell=True, cwd=str(folder), capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=TEST_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        raise Refused(f"The command did not finish in {TEST_TIMEOUT_S} seconds.")
    took = round(time.monotonic() - started, 1)
    tail = (r.stdout or "")[-2000:] + (r.stderr or "")[-1000:]
    if r.returncode != 0 or _failed_output(tail):
        raise Refused("The command does not pass now:\n" + tail[-800:])
    return {"fault": "seen failing in this session's history", "clean": "passes now", "seconds": took}


def histories_dir() -> Path:
    """Where the sessions' history files are kept, one folder per project."""
    return Path.home() / ".claude" / "projects"


def replay(kind: str, path, project) -> Optional[dict]:
    """How often the proposal would have stopped something in the project's
    recent past: ``{seen, hits, unit}``, or None when there is no past to read.
    A count of false alarms before the user is asked, not a proof."""
    base = histories_dir() / key_of(project)
    try:
        files = sorted(base.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)[:REPLAY_FILES]
    except OSError:
        return None
    if not files:
        return None
    mod = _module(path, _sha(path))
    seen = hits = 0
    deadline = time.monotonic() + REPLAY_SECONDS
    want = '"tool_use"' if kind == "tool_guard" else "```handoff"
    for f in files:
        try:
            fh = open(f, encoding="utf-8", errors="replace")
        except OSError:
            continue
        with fh:
            for line in fh:
                if want not in line:
                    continue
                if time.monotonic() > deadline:
                    return {"seen": seen, "hits": hits, "unit": _UNIT[kind]}
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict) or row.get("type") != "assistant" or row.get("isSidechain"):
                    continue
                msg = row.get("message") if isinstance(row.get("message"), dict) else {}
                for b in msg.get("content") if isinstance(msg.get("content"), list) else ():
                    if not isinstance(b, dict):
                        continue
                    try:
                        if kind == "tool_guard" and b.get("type") == "tool_use":
                            seen += 1
                            inp = b.get("input") if isinstance(b.get("input"), dict) else {}
                            hits += bool(mod.decide(str(b.get("name") or ""), inp, str(project)))
                        elif kind == "stop_check" and b.get("type") == "text" and "```handoff" in str(b.get("text")):
                            from engine import done_bar
                            card = done_bar._card_of(b["text"])
                            if card is not None:
                                seen += 1
                                hits += bool(mod.problems(card, b["text"], _facts(None, project)))
                    except Exception:   # noqa: BLE001 - one odd line never ends the count
                        continue
    return {"seen": seen, "hits": hits, "unit": _UNIT[kind]}


_UNIT = {"tool_guard": "tool calls", "stop_check": "summaries"}


# ── Proposing ──────────────────────────────────────────────────────────────

def _what_problems(what: str) -> str:
    w = " ".join((what or "").split())
    if len(w.split()) < WHAT_MIN_WORDS:
        return f"Say what it does in one plain sentence of at least {WHAT_MIN_WORDS} words."
    if len(w) > WHAT_MAX_CHARS:
        return f"Keep the sentence under {WHAT_MAX_CHARS} characters; the user reads it on a button."
    if re.search(r"[`/\\{}<>|$]|\b\w+_\w+\b|\w\(\)", w):
        return "Say it in plain words: no code, paths, flags or names with underscores. The user approves this sentence."
    return ""


def _new_id(prefix: str, *parts) -> str:
    return prefix + hashlib.sha1("\n".join(str(p) for p in parts).encode("utf-8", "replace")).hexdigest()[:8]


def propose(project, *, kind: str, klass: str, what: str, session_id: str = "", file=None, case=None,
            cmd: str = "", covers=(), folder=None, history=None, words: str = "", how: str = "") -> dict:
    """Try a proposal and put it on record as waiting for the user.  Returns
    its record; raises ``Refused`` with the reason when it does not qualify."""
    if kind not in KINDS:
        raise Refused("The kind is one of: " + ", ".join(KINDS) + ".")
    if klass not in CLASSES:
        raise Refused("The class is serious (a rare failure with high damage: security, lost data, money, "
                      "publishing) or ordinary (everything else).")
    bad = _what_problems(what)
    if bad:
        raise Refused(bad)
    what = " ".join(what.split()).rstrip(".")
    covers = [str(c).strip() for c in covers if str(c).strip()]
    project = Path(project)
    body = b""
    if kind == "test":
        cmd = " ".join((cmd or "").split())
        if not cmd:
            raise Refused("A test safeguard needs --command: the command that runs it.")
        if not covers:
            raise Refused("A test safeguard needs --covers: the files it guards, as patterns from the project's top folder.")
        seen = turn(history)["all_runs"] if history else []
        qualified = qualify_test(cmd, folder or project, seen)
        sid = _new_id(SG, key_of(project), kind, cmd, "|".join(sorted(covers)), what)
    else:
        if not file or not Path(file).is_file():
            raise Refused("A stop check or tool guard needs --file: the Python file that holds it.")
        body = Path(file).read_bytes()
        qualified = qualify_file(kind, file, case if case is not None else {}, project)
        try:
            again = replay(kind, file, project)
        except Exception:   # noqa: BLE001 - no past to read is not a reason to refuse
            again = None
        if again:
            qualified["replay"] = again
        sid = _new_id(SG, key_of(project), kind, hashlib.sha256(body).hexdigest(), what)
    rec = {"id": sid, "kind": kind, "class": klass, "what": what, "state": "proposed",
           "proposed_at": round(time.time(), 1), "proposed_by": session_id, "qualified": qualified,
           "origin": how or "asked"}
    if covers:
        rec["covers"] = covers
    if kind == "test":
        rec["command"] = cmd
    else:
        rec["sha256"] = hashlib.sha256(body).hexdigest()
    target = _folder(project)
    target.mkdir(parents=True, exist_ok=True)
    if body:
        (target / f"{sid}.py").write_bytes(body)
    # The case quotes the person's words: it stays beside the record, on this machine.
    _write_json(target / "cases" / f"{sid}.json", {"words": words, "how": how or "asked", "case": case})

    def change(reg):
        for other in reg["safeguards"].values():     # one proposal waits per session
            if other["state"] == "proposed" and other.get("proposed_by") == session_id and other["id"] != sid:
                other["state"] = "withdrawn"
        had = reg["safeguards"].get(sid)
        if had and had.get("state") in ("active", "retired"):
            raise Refused(f"This safeguard is already on record as {had['state']} ({sid}).")
        reg["safeguards"][sid] = rec
    update(project, change)
    log_event(project, sid, "proposed", kind=kind, session=session_id)
    return rec


def record_none(project, session_id: str, why: str) -> None:
    """The session's reason that no check can catch what came back."""
    if len((why or "").split()) < 4:
        raise Refused("Say in a sentence why no test, stop check or tool guard can catch it.")
    log_event(project, "none", "none", session=session_id, why=" ".join(why.split())[:300])


def _request(project, bucket: str, prefix: str, session_id: str, why: str, **what) -> dict:
    if len((why or "").split()) < 3:
        raise Refused("Give the reason in a few words: the user reads it before deciding.")
    why = " ".join(why.split())[:300]
    rid = _new_id(prefix, key_of(project), session_id, why, json.dumps(what, sort_keys=True))
    req = dict(what, id=rid, session=session_id, why=why, asked_at=round(time.time(), 1), state="asked")

    def change(reg):
        for other in reg[bucket].values():           # one request of a kind waits per session
            if other["state"] == "asked" and other.get("session") == session_id and other["id"] != rid:
                other["state"] = "withdrawn"
        if reg[bucket].get(rid, {}).get("state") != "granted":
            reg[bucket][rid] = req
    update(project, change)
    return req


def request_override(project, sg_id: str, session_id: str, why: str) -> dict:
    rec = load(project)["safeguards"].get(sg_id)
    if not rec or rec["state"] != "active":
        raise Refused(f"{sg_id} is not an active safeguard of this project.")
    return _request(project, "overrides", SO, session_id, why, sg=sg_id)


def request_retire(project, sg_id: str, session_id: str, why: str) -> dict:
    rec = load(project)["safeguards"].get(sg_id)
    if not rec or rec["state"] != "active":
        raise Refused(f"{sg_id} is not an active safeguard of this project.")
    return _request(project, "retires", SR, session_id, why, sg=sg_id)


# ── The user's taps ────────────────────────────────────────────────────────

def apply_approvals(project, ids: list, session_id: str = "", now: float = None) -> list:
    """Turn the person's own ``Approve`` messages into what they approve.
    Each id acts once; the names of what changed come back."""
    now = time.time() if now is None else now
    wanted = [i for i in ids if _ID.match(i or "")]
    if not wanted:
        return []
    done = []
    folder = _folder(project)

    def change(reg):
        for aid in wanted:
            if aid.startswith(SG):
                rec = reg["safeguards"].get(aid)
                if not rec or rec["state"] != "proposed":
                    continue
                if rec["kind"] != "test":
                    try:
                        same = _sha(folder / f"{aid}.py") == rec.get("sha256")
                    except OSError:
                        same = False
                    if not same:      # what was approved is no longer what is on disk
                        rec["state"] = "changed"
                        done.append((aid, "changed"))
                        continue
                rec.update(state="active", approved_at=round(now, 1), approved_in=session_id)
                done.append((aid, "active"))
            elif aid.startswith(SO):
                req = reg["overrides"].get(aid)
                if req and req["state"] == "asked":
                    req.update(state="granted", granted_at=round(now, 1), until=round(now + OVERRIDE_SECONDS, 1))
                    done.append((aid, "override"))
            elif aid.startswith(SR):
                req = reg["retires"].get(aid)
                rec = reg["safeguards"].get(req["sg"]) if req else None
                if req and req["state"] == "asked" and rec and rec["state"] == "active":
                    req.update(state="granted", granted_at=round(now, 1))
                    rec.update(state="retired", retired_at=round(now, 1))
                    done.append((aid, "retired"))
            elif aid.startswith(SN):
                req = reg["raises"].get(aid)
                if req and req["state"] == "asked":
                    req.update(state="granted", granted_at=round(now, 1))
                    reg["notes"].setdefault(req["file"], {})["limit"] = int(req["limit"])
                    done.append((aid, "raised"))
    pending = load(project)
    if not any(i in pending["safeguards"] or i in pending["overrides"] or i in pending["retires"]
               or i in pending["raises"] for i in wanted):
        return []
    update(project, change)
    for aid, did in done:
        reg = load(project)
        target = aid if aid.startswith(SG) else (reg["overrides"].get(aid) or reg["retires"].get(aid) or {}).get("sg", "notes")
        log_event(project, target, {"active": "approved", "override": "override", "retired": "retired",
                                    "raised": "notes_raised", "changed": "changed_before_approval"}[did],
                  session=session_id, request=aid if not aid.startswith(SG) else None)
    return done


def _waiting(reg: dict) -> bool:
    return (any(r["state"] == "proposed" for r in reg["safeguards"].values())
            or any(r["state"] == "asked" for b in ("overrides", "retires", "raises") for r in reg[b].values()))


def sync(session_id: str, cwd: str = "", history=None) -> list:
    """Read the session's own history for the person's approvals and apply
    them.  Nothing is read while nothing waits."""
    if not on() or not session_id:
        return []
    found = _project_for(cwd)
    if found is None or not _waiting(found[1]):
        return []
    path = history if history is not None else history_path(session_id, cwd)
    if path is None:
        return []
    return apply_approvals(found[0], approvals_in(path), session_id)


# ── The Approve band, in fixed words ───────────────────────────────────────

_KIND_WORDS = {
    "tool_guard": "a guard that refuses a step before it runs",
    "stop_check": "a check on the summary a turn ends on",
    "test": "a test that must be shown passing before work on the files it covers is called done",
}
_CLASS_WORDS = {
    "serious": ("Serious: it guards against a rare failure with high damage (security, lost data, money, "
                "publishing). It is never listed for review only because it stays silent."),
    "ordinary": (f"Ordinary: if it catches nothing for {SILENT_DAYS} days it is listed for review. "
                 "It is never removed without your tap."),
}


def _tried(rec: dict) -> str:
    q = rec.get("qualified") or {}
    if rec["kind"] == "test":
        return "It was tried before asking: the test failed on the fault that came back and passes on the fix."
    text = "It was tried before asking: it caught the fault that came back and let a correct case through."
    again = q.get("replay")
    if isinstance(again, dict) and again.get("seen"):
        text += (f" On the last {again['seen']:,} {again.get('unit', 'steps')} in this project it would have "
                 f"stopped {again['hits']:,}.")
    return text


def _proposal_band(project, rec: dict) -> dict:
    name = Path(project).name
    article = "an" if rec["class"] == "ordinary" else "a"
    return {
        "id": rec["id"],
        "what": f"Add {article} {rec['class']} safeguard to {name}: {rec['what']}",
        "answer": (f"{name} would get {_KIND_WORDS[rec['kind']]}: {rec['what']}. Nothing enforces it until you "
                   f"approve. {_tried(rec)}"),
        "explained": ("## What this is\n\nYou sent this work back. So the same fault is caught by a rule next "
                      "time, the session proposes one safeguard for this project.\n\n## What it does\n\n"
                      f"{rec['what']}. It is {_KIND_WORDS[rec['kind']]}.\n\n## How sure it is\n\n{_tried(rec)}\n\n"
                      f"## Its class\n\n{_CLASS_WORDS[rec['class']]}\n\n## What approving does\n\nIt starts "
                      "enforcing in this project, for every session. Leave it unapproved and nothing changes."),
        "full_answer": (f"Kind: {rec['kind'].replace('_', ' ')}. Class: {rec['class']}. {_tried(rec)}\n\n"
                        "Every time it stops something, every time you let it through and the wait it adds "
                        "are counted and shown on the scoreboard. If it is wrong for a case, a session can ask "
                        "you to let it through once; three of those and it is listed for review as noisy. "
                        "Retiring it also takes your tap."),
    }


def _override_band(project, req: dict, rec: dict) -> dict:
    mins = OVERRIDE_SECONDS // 60
    return {
        "id": req["id"],
        "what": f"Let this through once: {rec['what']}",
        "answer": (f"A safeguard you approved stopped this session: {rec['what']}. The session says it is wrong "
                   f"here. Reason given: {req['why']}. Approving lets the next thing it stops in this session "
                   f"through, once; unused, it lapses after {mins} minutes."),
        "explained": ("## What this is\n\nA safeguard you approved earlier stopped something this session was "
                      f"doing.\n\n## The safeguard\n\n{rec['what']}.\n\n## Why the session asks\n\n{req['why']}\n\n"
                      "## What approving does\n\nThe next thing the safeguard stops in this session goes through, "
                      "once. Other sessions stay covered, and the one after that is stopped again. Unused, the "
                      f"permission lapses after {mins} minutes. Each time you let one through is counted; three "
                      "times and it is listed for review as noisy."),
        "full_answer": (f"Safeguard {rec['id']} ({rec['kind'].replace('_', ' ')}, {rec['class']}). The session "
                        f"gave this reason: {req['why']}. Leave it unapproved and the safeguard keeps holding."),
    }


def _retire_band(project, req: dict, rec: dict) -> dict:
    return {
        "id": req["id"],
        "what": f"Retire this safeguard in {Path(project).name}: {rec['what']}",
        "answer": (f"The session asks to switch this safeguard off for good: {rec['what']}. Reason given: "
                   f"{req['why']}. Nothing is removed until you approve."),
        "explained": ("## What this is\n\nA request to stop enforcing a safeguard you approved.\n\n"
                      f"## The safeguard\n\n{rec['what']}.\n\n## Why\n\n{req['why']}\n\n## What approving does\n\n"
                      "It stops enforcing in this project. Its record and its counts are kept."),
        "full_answer": (f"Safeguard {rec['id']} ({rec['kind'].replace('_', ' ')}, {rec['class']}). "
                        f"Reason given: {req['why']}."),
    }


def _raise_band(project, req: dict) -> dict:
    return {
        "id": req["id"],
        "what": f"Raise the notes limit in {Path(project).name} to {int(req['limit']):,} bytes",
        "answer": (f"The session asks for more room in this project's notes: {int(req['was']):,} bytes today, "
                   f"{int(req['limit']):,} asked. Reason given: {req['why']}. Every session reads the notes, so "
                   "a larger file costs every session."),
        "explained": ("## What this is\n\nThis project's notes have a size limit, so rules get turned into "
                      "checks instead of piling up as text.\n\n## What is asked\n\nA higher limit for one notes "
                      f"file: {int(req['was']):,} bytes today, {int(req['limit']):,} asked.\n\n## Why\n\n{req['why']}"
                      "\n\n## What approving does\n\nThe limit rises to that size. Leave it unapproved and the "
                      "session has to make room by shrinking a rule that a named check already enforces."),
        "full_answer": f"Notes file: {req['file']}. Reason given: {req['why']}.",
    }


def band_for(session_id: str, cwd: str = "") -> Optional[dict]:
    """The one Approve band this session's summary carries, from the record:
    a request to let a safeguard through, then its waiting proposal, then a
    request to retire one or to raise a notes limit."""
    found = _project_for(cwd)
    if found is None or not session_id:
        return None
    project, reg = found
    for req in reg["overrides"].values():
        rec = reg["safeguards"].get(req.get("sg"))
        if req["state"] == "asked" and req.get("session") == session_id and rec:
            return _override_band(project, req, rec)
    for rec in reg["safeguards"].values():
        if rec["state"] == "proposed" and rec.get("proposed_by") == session_id:
            return _proposal_band(project, rec)
    for req in reg["retires"].values():
        rec = reg["safeguards"].get(req.get("sg"))
        if req["state"] == "asked" and req.get("session") == session_id and rec:
            return _retire_band(project, req, rec)
    for req in reg["raises"].values():
        if req["state"] == "asked" and req.get("session") == session_id:
            return _raise_band(project, req)
    return None


def _mine(card) -> bool:
    band = card.get("approval") if isinstance(card, dict) else None
    return isinstance(band, dict) and str(band.get("id") or "").startswith(PREFIXES)


def attach_for(card: dict, session_id: str, cwd: str = "") -> dict:
    """*card* with the Approve band the record gives this session, for the
    summary check.  A band another rule put there is left alone; one of ours
    is always replaced by the record's, so it cannot be retold."""
    try:
        if not on() or not isinstance(card, dict) or not session_id:
            return card
        ensure_notes(cwd)
        sync(session_id, cwd)
        band = band_for(session_id, cwd)
        mine = _mine(card)
        if band is not None and (mine or "approval" not in card):
            return dict(card, approval=band)
        if band is None and mine:
            out = dict(card)
            out.pop("approval", None)
            return out
        return card
    except Exception:   # noqa: BLE001 - the band never fails a check
        return card


# ── Enforcing what the user approved ───────────────────────────────────────

_recent_firings: dict = {}
_timing: dict = {}
_timing_flushed = [0.0]


def _active(reg: dict, kind: str) -> list:
    return [r for r in reg["safeguards"].values() if r["state"] == "active" and r["kind"] == kind]


def _set_aside(reg: dict, sg_id: str, now: float, session_id: str = "") -> Optional[str]:
    """The id of a granted, unused override of *sg_id* for *session_id*, or
    None.  "Let it through once" is one use, in the session that asked, before
    it lapses (``OVERRIDE_SECONDS``); a call with no session is never let
    through."""
    if not session_id:
        return None
    for oid, o in reg["overrides"].items():
        if o.get("sg") == sg_id and o["state"] == "granted" and o.get("session") == session_id \
                and float(o.get("until") or 0) > now:
            return oid
    return None


def _let_through(project, reg: dict, rec_ids: list, now: float, session_id: str) -> bool:
    """True when every one of *rec_ids* has an override for this session, and
    then each is used up (recorded as ``used``), under the record's lock so
    two calls at once cannot both spend one."""
    oids = [_set_aside(reg, i, now, session_id) for i in rec_ids]
    if not rec_ids or not all(oids):
        return False
    spent = []

    def change(fresh):
        for oid in oids:
            o = fresh["overrides"].get(oid)
            if not o or o["state"] != "granted":
                return
        for oid in oids:
            fresh["overrides"][oid].update(state="used", used_at=round(now, 1))
            spent.append(oid)
    update(project, change)
    if len(spent) != len(oids):
        return False
    for oid in spent:
        log_event(project, reg["overrides"][oid].get("sg", ""), "override_used", session=session_id, request=oid)
    return True


def _timed(project, sg_id: str, seconds: float) -> None:
    slot = _timing.setdefault((str(project), sg_id), [0, 0.0])
    slot[0] += 1
    slot[1] += seconds
    if time.monotonic() - _timing_flushed[0] > 30:
        flush_timing()


def flush_timing() -> None:
    """Add the time the checks took, counted in memory, to each project's file."""
    _timing_flushed[0] = time.monotonic()
    by_project: dict = {}
    for (project, sg_id), (calls, seconds) in list(_timing.items()):
        by_project.setdefault(project, {})[sg_id] = (calls, seconds)
    _timing.clear()
    for project, rows in by_project.items():
        try:
            folder = _folder(project)
            with _Lock(folder / ".lock"):
                have = _read_json(folder / "timing.json") or {}
                for sg_id, (calls, seconds) in rows.items():
                    slot = have.setdefault(sg_id, {"calls": 0, "seconds": 0.0})
                    slot["calls"] += calls
                    slot["seconds"] = round(slot["seconds"] + seconds, 4)
                _write_json(folder / "timing.json", have)
        except Exception:   # noqa: BLE001 - a count never stops a call
            pass


def _fired(project, rec: dict, where: str, with_ids: list, mark: str, session: str = "") -> None:
    """Count one firing.  The same call or summary stopped again shortly after is the same firing."""
    now = time.time()
    key = (rec["id"], mark)
    if now - _recent_firings.get(key, 0) < SAME_FIRING_SECONDS:
        return
    if len(_recent_firings) > 2000:
        _recent_firings.clear()
    _recent_firings[key] = now
    log_event(project, rec["id"], "fired", where=where, session=session, **{"with": with_ids})


def _run(project, rec: dict, call):
    """Ask one safeguard file.  A serious one that cannot run refuses; an
    ordinary one steps aside, and the fault is recorded for the review list."""
    started = time.perf_counter()
    try:
        path = _folder(project) / f"{rec['id']}.py"
        if _sha(path) != rec.get("sha256"):
            raise RuntimeError("its file changed since it was approved")
        return call(_module(path, rec["sha256"]))
    except Exception as e:   # noqa: BLE001
        key = (rec["id"], "error")
        if time.time() - _recent_firings.get(key, 0) > SAME_FIRING_SECONDS:
            _recent_firings[key] = time.time()
            log_event(project, rec["id"], "error", why=f"{type(e).__name__}: {e}"[:200])
        if rec.get("class") == "serious":
            return f"it could not run ({type(e).__name__}: {e}), and a serious safeguard refuses until it is repaired"
        return None
    finally:
        _timed(project, rec["id"], time.perf_counter() - started)


def refusal_text(rec: dict, why: str) -> str:
    return (f"[safeguard {rec['id']}] {str(why).strip()} This is a check the user approved for this project "
            f"({rec['what']}). Do it another way. If the check is wrong for this case, ask the user to let it "
            f"through once: run {command()} override {rec['id']} --why \"<the reason>\" and end your turn; your "
            f"summary then carries the button. If the user already approved that, run {command()} sync and try again.")


def guard_decide(tool_name: str, tool_input, cwd: str = "", session_id: str = "") -> Optional[str]:
    """A reason to refuse this tool call, or None.  Asked on every call of
    every session, so a project with nothing on record costs one lookup.
    *session_id* is the calling session: only its own override lets a call
    through, once."""
    if not on():
        return None
    found = _project_for(cwd)
    if found is None:
        return None
    project, reg = found
    inp = tool_input if isinstance(tool_input, dict) else {}
    over = _notes_guard(project, reg, str(tool_name), inp)
    if over:
        return over
    recs = _active(reg, "tool_guard")
    if not recs:
        return None
    hits = []
    for rec in recs:
        why = _run(project, rec, lambda mod: mod.decide(str(tool_name), inp, cwd or str(project)))
        if why:
            hits.append((rec, str(why)))
    if not hits:
        return None
    try:
        mark = hashlib.sha1((str(tool_name) + json.dumps(inp, sort_keys=True, default=str)).encode()).hexdigest()[:12]
    except Exception:   # noqa: BLE001
        mark = str(tool_name)
    ids = [r["id"] for r, _w in hits]
    for rec, _why in hits:
        _fired(project, rec, "tool", [i for i in ids if i != rec["id"]], mark)
    if _let_through(project, reg, ids, time.time(), session_id):
        return None
    rec, why = hits[0]
    return refusal_text(rec, why)


def _rel(project, path: str) -> Optional[str]:
    """A file's path inside the project (a file in a private copy has its project's path)."""
    try:
        return Path(os.path.realpath(path)).relative_to(os.path.realpath(project)).as_posix()
    except (ValueError, OSError):
        pass
    try:
        from shared import working_copy
        return working_copy.project_path(path, repo=project)
    except Exception:   # noqa: BLE001
        return None


def _covers(rec: dict, rel: str) -> bool:
    return any(fnmatch.fnmatch(rel, g) or rel == g or rel.startswith(g.rstrip("/") + "/") for g in rec.get("covers") or [])


def _test_gap(project, rec: dict, facts) -> str:
    """Why a done summary may not stand against this test safeguard: a covered
    file was edited this turn and the command was not shown passing after it."""
    acts = getattr(facts, "turn_actions", None)
    if not acts:
        return ""
    last = -1
    for i, a in enumerate(acts):
        if getattr(a, "tool", "") in EDIT_TOOLS and getattr(a, "ok", True):
            rel = _rel(project, getattr(a, "detail", "") or "")
            if rel and _covers(rec, rel):
                last = i
    if last < 0:
        return ""
    cmd = rec.get("command") or ""
    for a in acts[last + 1:]:
        if getattr(a, "tool", "") in SHELLS and getattr(a, "ok", False) and getattr(a, "returned", True) \
                and cmd in " ".join((getattr(a, "detail", "") or "").split()) \
                and not _failed_output(getattr(a, "output", "") or ""):
            return ""
    return (f"this turn edited a file it covers, and its command was not shown passing after that edit. Run it "
            f"now and check it passes: {cmd}")


def stop_findings(card, message: str, facts, session_id: str = "") -> list:
    """What the project's approved safeguards hold against this summary."""
    if not on() or not isinstance(card, dict) or facts is None:
        return []
    found = _project_for(getattr(facts, "cwd", "") or "")
    if found is None:
        return []
    project, reg = found
    hits = []
    for rec in _active(reg, "stop_check"):
        found_ = _run(project, rec, lambda mod: [str(p) for p in (mod.problems(card, message, facts) or [])])
        if found_:
            hits.append((rec, found_ if isinstance(found_, str) else "; ".join(found_)))
    if str(card.get("type") or "").lower() == "done":
        for rec in _active(reg, "test"):
            gap = _test_gap(project, rec, facts)
            if gap:
                hits.append((rec, gap))
    if not hits:
        return []
    mark = (session_id or "") + "|" + str(card.get("title") or "") + "|" + str(card.get("headline") or "")
    ids = [r["id"] for r, _w in hits]
    for rec, _why in hits:
        _fired(project, rec, "stop", [i for i in ids if i != rec["id"]], mark, session_id)
    if _let_through(project, reg, ids, time.time(), session_id):
        return []
    return [refusal_text(rec, why) for rec, why in hits]


# ── The two rules that start by recording ──────────────────────────────────

def learning_finding(card, facts, session_id: str = "") -> str:
    """A summary that says done in answer to a Problem reply or a flag, with
    no safeguard proposed this turn and no reason recorded."""
    if not isinstance(card, dict) or str(card.get("type") or "").lower() != "done" or facts is None:
        return ""
    how = came_back(getattr(facts, "last_user", "") or "")
    acts = getattr(facts, "turn_actions", None)
    if not how or acts is None:
        return ""
    if any(getattr(a, "tool", "") in SHELLS and getattr(a, "ok", False)
           and _PROPOSE_RUN.search(getattr(a, "detail", "") or "") for a in acts):
        return ""
    found = _project_for(getattr(facts, "cwd", "") or "")
    if found and any(r["state"] == "proposed" and r.get("proposed_by") == session_id
                     for r in found[1]["safeguards"].values()):
        return ""
    return ("This summary answers work the user sent back, and no safeguard was proposed. Propose ONE check for "
            "this project that would have caught it (a test, a stop check or a tool guard): run "
            f"{command()} help for the three forms. If no check can catch it, record why: "
            f"{command()} none --why \"<the reason>\". Then run the summary check again.")


def notes_finding(card, facts) -> str:
    """A summary that says done while a notes file this turn touched is over its limit."""
    if not isinstance(card, dict) or str(card.get("type") or "").lower() != "done" or facts is None:
        return ""
    acts = getattr(facts, "turn_actions", None)
    found = _project_for(getattr(facts, "cwd", "") or "")
    if found is None or not acts:
        return ""
    project, _reg = found
    for row in notes_state(project):
        name = Path(row["file"]).name
        touched = any(getattr(a, "tool", "") in (EDIT_TOOLS | SHELLS) and name in (getattr(a, "detail", "") or "")
                      for a in acts)
        if row["over"] and touched:
            return (f"This project's notes are over their limit: {row['file']} is {row['size']:,} bytes and its "
                    f"limit is {row['limit']:,}. Make room before calling this done: shrink a rule that a named "
                    "check now enforces to one line pointing at that check (a rule with no check stays as it "
                    f"is); {command()} notes lists the largest such rules. To ask the user for a higher limit: "
                    f"{command()} notes --raise \"{row['file']}\" <bytes> --why \"<the reason>\".")
    return ""


def _band_of(band_id: str) -> Optional[dict]:
    """The band the record gives for one waiting id, whichever project holds
    it: the stop may not know the folder a summary came from."""
    for proj, reg in _all():
        if band_id.startswith(SG):
            rec = reg["safeguards"].get(band_id)
            if rec and rec["state"] == "proposed":
                return _proposal_band(proj, rec)
            continue
        for bucket, make in (("overrides", _override_band), ("retires", _retire_band)):
            req = reg[bucket].get(band_id)
            rec = reg["safeguards"].get(req.get("sg")) if req else None
            if req and req["state"] == "asked" and rec:
                return make(proj, req, rec)
        req = reg["raises"].get(band_id)
        if req and req["state"] == "asked":
            return _raise_band(proj, req)
    return None


def _forged_band(card) -> str:
    """The Approve band for a safeguard is evidence written from the record.
    One that differs could show the user other words than what the id approves."""
    if not _mine(card):
        return ""
    band = card.get("approval")
    if band == _band_of(str(band.get("id") or "")):
        return ""
    _idx["at"] = 0.0      # a record made seconds ago may not be listed yet: look again before refusing
    if band == _band_of(str(band.get("id") or "")):
        return ""
    return ("The Approve band on this summary is written by the summary check from the safeguards record, and "
            "the one here differs from the record. Take \"approval\" out of the card and run the check again.")


def problems(facts, card=None, session_id: str = "", message: str = "") -> list:
    """Reasons to send the summary back ([] = let it end).  Never raises."""
    try:
        if not on() or not isinstance(card, dict):
            return []
        cwd = getattr(facts, "cwd", "") or ""
        sid = session_id or getattr(facts, "session_id", "") or ""
        sync(sid, cwd)
        out = [p for p in (_forged_band(card),) if p]
        out += stop_findings(card, message, facts, sid)
        if mode(PREF_PROPOSE) == "enforce":
            out += [p for p in (learning_finding(card, facts, sid),) if p]
        if mode(PREF_NOTES) == "enforce":
            out += [p for p in (notes_finding(card, facts),) if p]
        return out
    except Exception:   # noqa: BLE001 - a rule never traps a turn
        return []


_watched: dict = {}


def watch(facts, card=None, session_id: str = "") -> None:
    """Record what the two recording rules see in a summary that was let
    through.  The rules' own words and sizes only."""
    try:
        if not on() or not isinstance(card, dict) or facts is None:
            return
        modes = {PREF_PROPOSE: mode(PREF_PROPOSE), PREF_NOTES: mode(PREF_NOTES)}
        if all(m == "off" for m in modes.values()):
            return
        sid = session_id or getattr(facts, "session_id", "") or ""
        how = came_back(getattr(facts, "last_user", "") or "")
        found = {PREF_PROPOSE: bool(learning_finding(card, facts, sid)) if modes[PREF_PROPOSE] != "off" else False,
                 PREF_NOTES: bool(notes_finding(card, facts)) if modes[PREF_NOTES] != "off" else False}
        if not how and not any(found.values()):
            return
        key = (sid, str(card.get("title") or ""), str(card.get("headline") or ""))
        if key in _watched:
            return
        if len(_watched) > 2000:
            _watched.clear()
        _watched[key] = True
        rec = {"ts": round(time.time(), 1), "session": sid, "type": str(card.get("type") or ""),
               "came_back": how, "modes": modes, "findings": [k for k, v in found.items() if v]}
        path = data_dir() / "watch.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec) + "\n")
    except Exception:   # noqa: BLE001 - watching never changes a verdict
        pass


# ── The review list and the cost line ──────────────────────────────────────

def _obsolete(project, rec: dict) -> str:
    """What it protects no longer exists: none of the files it covers is there."""
    globs = rec.get("covers") or []
    if not globs:
        return ""
    root = Path(project)
    for g in globs:
        try:
            if (root / g).exists() or next(root.glob(g), None) is not None:
                return ""
        except (OSError, ValueError, NotImplementedError):
            return ""
    return "none of the files it covers exists any more"


def _times(n: int) -> str:
    return "once" if n == 1 else f"{n} times"


def review(project=None, now: float = None) -> list:
    """Safeguards to look at again, each with its reasons.  Silence alone
    never lists a serious one."""
    now = time.time() if now is None else now
    out = []
    for proj, reg in _all(project):
        log = events(proj)
        active = [r for r in reg["safeguards"].values() if r["state"] == "active"]
        for rec in active:
            fired = [e for e in log if e.get("id") == rec["id"] and e.get("event") == "fired"]
            let = sum(1 for e in log if e.get("id") == rec["id"] and e.get("event") == "override")
            broke = [e for e in log if e.get("id") == rec["id"] and e.get("event") == "error"
                     and float(e.get("ts") or 0) >= float(rec.get("approved_at") or 0)]
            reasons = []
            if let >= NOISY_OVERRIDES or (len(fired) >= NOISY_MIN_FIRED and let * 2 > len(fired)):
                reasons.append(("noisy", f"you let it through {_times(let)}; it caught something {_times(len(fired))}"))
            if len(fired) >= REDUNDANT_MIN_FIRED:
                for other in active:
                    if other["id"] != rec["id"] and all(other["id"] in (e.get("with") or []) for e in fired):
                        reasons.append(("redundant", f"{other['id']} caught every case this one caught"))
                        break
            gone = _obsolete(proj, rec)
            if gone:
                reasons.append(("obsolete", gone))
            since = float(rec.get("approved_at") or 0)
            quiet = not any(float(e.get("ts") or 0) > now - SILENT_DAYS * 86400 for e in fired)
            if rec["class"] == "ordinary" and quiet and since <= now - SILENT_DAYS * 86400:
                reasons.append(("silent", f"it has caught nothing for {SILENT_DAYS} days"))
            if broke:
                reasons.append(("broken", str(broke[-1].get("why") or "it could not run")))
            if reasons:
                out.append({"project": str(proj), "id": rec["id"], "what": rec["what"], "class": rec["class"],
                            "kind": rec["kind"], "reasons": reasons})
    return out


def cost(project=None) -> list:
    """One line per approved safeguard: how often it caught something (a
    case it was set aside for is still caught), how often the user let it
    through (its false alarms) and the wait it added."""
    flush_timing()
    out = []
    for proj, reg in _all(project):
        log = events(proj)
        took = _read_json(_folder(proj) / "timing.json") or {}
        for rec in reg["safeguards"].values():
            if rec["state"] not in ("active", "retired"):
                continue
            t = took.get(rec["id"]) or {}
            row = {"project": str(proj), "id": rec["id"], "what": rec["what"], "class": rec["class"],
                   "kind": rec["kind"], "state": rec["state"],
                   "fired": sum(1 for e in log if e.get("id") == rec["id"] and e.get("event") == "fired"),
                   "let_through": sum(1 for e in log if e.get("id") == rec["id"] and e.get("event") == "override"),
                   "asked": int(t.get("calls") or 0), "wait_seconds": round(float(t.get("seconds") or 0), 3)}
            if rec["kind"] == "test":
                row["each_run_seconds"] = (rec.get("qualified") or {}).get("seconds")
            out.append(row)
    return out


# ── The notes budget ───────────────────────────────────────────────────────

_INCLUDE = re.compile(r"(?m)^@(\S+)[ \t]*$")


def notes_files(project) -> list:
    """The files every session of the project reads at its start: its
    ``CLAUDE.md`` and the files that file includes."""
    root = Path(project)
    main = root / "CLAUDE.md"
    if not main.is_file():
        return []
    out = ["CLAUDE.md"]
    try:
        text = main.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return out
    for m in _INCLUDE.finditer(text):
        rel = m.group(1).replace("\\", "/")
        if not rel.startswith(("/", "~")) and ".." not in rel.split("/") and (root / rel).is_file() and rel not in out:
            out.append(rel)
    return out


def first_limit(size: int) -> int:
    return max(NOTES_FLOOR, int(math.ceil(size / NOTES_STEP)) * NOTES_STEP)


_notes_seen: dict = {}


def ensure_notes(cwd: str = "", project=None) -> None:
    """Give each notes file of the project its limit the first time it is
    seen: its size then, rounded up.  Looked at once a minute at most."""
    if not on() or mode(PREF_NOTES) == "off":
        return
    try:
        if project is None:
            home = _home_of(cwd or os.getcwd())
            project = Path(_git_top(home) or home) if _project_for(cwd) is None else _project_for(cwd)[0]
        project = Path(project)
        key = str(project)
        if time.monotonic() - _notes_seen.get(key, -1e9) < 60:
            return
        _notes_seen[key] = time.monotonic()
        files = notes_files(project)
        have = load(project)["notes"]
        new = [f for f in files if "limit" not in (have.get(f) or {})]
        if not new:
            return

        def change(reg):
            for f in new:
                size = (project / f).stat().st_size
                reg["notes"].setdefault(f, {}).setdefault("limit", first_limit(size))
        update(project, change)
    except Exception:   # noqa: BLE001
        pass


def notes_state(project) -> list:
    project = Path(project)
    out = []
    for rel, slot in (load(project)["notes"] or {}).items():
        try:
            size = (project / rel).stat().st_size
        except OSError:
            continue
        limit = int(slot.get("limit") or 0)
        out.append({"file": rel, "size": size, "limit": limit, "over": bool(limit and size > limit)})
    return out


def _bytes(text) -> int:
    return len(str(text or "").encode("utf-8"))


def size_after(tool: str, inp: dict, real: str, size: int) -> Optional[int]:
    """The file's size once this edit call has run, from what the call says."""
    if tool == "Write":
        return _bytes(inp.get("content"))
    if tool == "Edit":
        n = 1
        if inp.get("replace_all") and inp.get("old_string"):
            try:
                n = max(1, Path(real).read_text(encoding="utf-8", errors="replace").count(str(inp["old_string"])))
            except OSError:
                n = 1
        return size + n * (_bytes(inp.get("new_string")) - _bytes(inp.get("old_string")))
    if tool == "MultiEdit":
        return size + sum(_bytes(e.get("new_string")) - _bytes(e.get("old_string"))
                          for e in inp.get("edits") or () if isinstance(e, dict))
    return None


def _notes_guard(project, reg: dict, tool: str, inp: dict) -> Optional[str]:
    """Refuse an edit that grows a notes file past its limit (recorded only,
    while the rule observes)."""
    if tool not in EDIT_TOOLS or not reg.get("notes"):
        return None
    path = str(inp.get("file_path") or "")
    m = mode(PREF_NOTES)
    if not path or m == "off":
        return None
    real = os.path.realpath(path)
    for rel, slot in reg["notes"].items():
        limit = int((slot or {}).get("limit") or 0)
        if not limit or os.path.realpath(Path(project) / rel) != real:
            continue
        try:
            size = os.path.getsize(real)
        except OSError:
            size = 0
        new = size_after(tool, inp, real, size)
        if new is None or new <= limit or new <= size:
            return None
        key = ("notes", rel)
        if time.time() - _recent_firings.get(key, 0) > 60:
            _recent_firings[key] = time.time()
            log_event(project, "notes", "notes_over", file=rel, size=size, would_be=new, limit=limit, mode=m)
        if m != "enforce":
            return None
        return (f"[notes budget] {rel} is {size:,} bytes and its limit is {limit:,}; this edit would make it "
                f"{new:,}. Notes are read by every session, so they have a budget. Make room first: shrink a rule "
                "that a named check now enforces to one line pointing at that check (a rule with no check stays as "
                f"it is); {command()} notes lists the largest such rules. To ask the user for a higher limit: "
                f"{command()} notes --raise \"{rel}\" <bytes> --why \"<the reason>\".")
    return None


def set_limit(project, rel: str, limit: int) -> int:
    """Lower a notes file's limit (never below its size).  Free: it only tightens."""
    project = Path(project)
    state = {r["file"]: r for r in notes_state(project)}
    if rel not in state:
        raise Refused(f"{rel} is not one of this project's notes files: " + (", ".join(state) or "none on record") + ".")
    if limit >= state[rel]["limit"]:
        raise Refused("That is not lower than the limit it has. Raising a limit takes the user's approval: use --raise.")
    if limit < state[rel]["size"]:
        raise Refused(f"The file is {state[rel]['size']:,} bytes; a limit below that could never be met by an edit that adds.")
    update(project, lambda reg: reg["notes"][rel].update(limit=int(limit)))
    return int(limit)


def request_raise(project, rel: str, limit: int, session_id: str, why: str) -> dict:
    state = {r["file"]: r for r in notes_state(Path(project))}
    if rel not in state:
        raise Refused(f"{rel} is not one of this project's notes files: " + (", ".join(state) or "none on record") + ".")
    if limit <= state[rel]["limit"]:
        raise Refused("That is not higher than the limit it has.")
    return _request(project, "raises", SN, session_id, why, file=rel, limit=int(limit), was=state[rel]["limit"])


_CHECK_NAMED = re.compile(r"\bsg-[0-9a-f]{8}\b|\btests?[/\\]test_\w+\.(?:py|js)\b")


def notes_sections(project, rel: str, top: int = 8) -> list:
    """The largest sections of a notes file that name the check enforcing
    them: where room is made first."""
    try:
        text = (Path(project) / rel).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    parts = re.split(r"(?m)^(?=## )", text)
    rows = [{"title": p.split("\n", 1)[0].lstrip("# ").strip()[:80], "bytes": _bytes(p),
             "checks": len(set(_CHECK_NAMED.findall(p)))} for p in parts if p.startswith("## ")]
    return sorted((r for r in rows if r["checks"]), key=lambda r: -r["bytes"])[:top]


# ── The command ────────────────────────────────────────────────────────────

HELP = """Safeguards: turn a correction into a check for this project.

Propose ONE safeguard after fixing work the user sent back. Nothing enforces it
until the user approves it on your summary (the summary check adds the button).

  A tool guard (refuses a step before it runs). The file defines
      decide(tool_name, tool_input, cwd) -> a reason to refuse, or None
  and the case is JSON: {"fault": {"tool": "Bash", "input": {"command": "..."}},
                         "clean": {"tool": "Bash", "input": {"command": "..."}}}
    %(cmd)s propose --kind tool_guard --class ordinary --what "<one plain sentence>" --file guard.py --case case.json

  A stop check (judges the summary a turn ends on). The file defines
      problems(card, message, facts) -> a list of reasons to send it back
  and the case is JSON: {"fault": {"card": {...}}, "clean": {"card": {...}}}
    %(cmd)s propose --kind stop_check --class ordinary --what "<one plain sentence>" --file check.py --case case.json

  A test (must be shown passing before work on the files it covers is called done).
  It must have been seen FAILING in your history first, on the fault, and pass now.
    %(cmd)s propose --kind test --class ordinary --what "<one plain sentence>" --command "<the command>" --covers "<files it guards>"

  --class serious only for a rare failure with high damage: security, lost data,
  money, publishing. Everything else is ordinary.
  --what is the sentence the user approves: plain words, no code or paths.
  Write the file and the case in a temporary folder; the command keeps its own copy.

Other commands:
  none --why "<reason>"                 no check can catch what came back; record why
  sync                                  apply the user's approvals from your history
  list | show <id> | run <id>           what this project has; one in full; run a test safeguard
  override <id> --why "<reason>"        ask the user to let an approved safeguard through once
  retire <id> --why "<reason>"          ask the user to retire one
  review | cost                         what to look at again; what each one costs
  notes [--limit <file> <bytes>] [--raise <file> <bytes> --why "<reason>"]
"""


def _show(rec: dict) -> str:
    return f"{rec['id']}  {rec['state']:9s} {rec['class']:8s} {rec['kind']:10s} {rec['what']}"


def main(argv=None, out=print) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("help", "-h", "--help"):
        out(HELP % {"cmd": command()})
        return 0
    ap = argparse.ArgumentParser(prog="safeguards.py", add_help=False)
    ap.add_argument("cmd")
    ap.add_argument("target", nargs="?")
    ap.add_argument("--project", default="")
    ap.add_argument("--kind", default="")
    ap.add_argument("--class", dest="klass", default="")
    ap.add_argument("--what", default="")
    ap.add_argument("--file", default="")
    ap.add_argument("--case", default="")
    ap.add_argument("--command", dest="check", default="")
    ap.add_argument("--covers", action="append", default=[])
    ap.add_argument("--in", dest="folder", default="")
    ap.add_argument("--why", default="")
    ap.add_argument("--limit", nargs=2, default=None)
    ap.add_argument("--raise", dest="raise_", nargs=2, default=None)
    try:
        a = ap.parse_args(argv)
    except SystemExit:
        out(HELP % {"cmd": command()})
        return 2
    session = os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    cwd = os.getcwd()
    project = Path(a.project) if a.project else project_root(cwd)
    try:
        if a.cmd == "propose":
            case = None
            if a.case:
                case = _read_json(Path(a.case))
                if case is None:
                    raise Refused(f"The case file {a.case} is not readable JSON.")
            path = history_path(session, cwd) if session else None
            seen = turn(path) if path else {"words": ""}
            how = came_back(seen.get("words", ""))
            rec = propose(project, kind=a.kind, klass=a.klass, what=a.what, session_id=session,
                          file=a.file or None, case=case, cmd=a.check, covers=a.covers,
                          folder=a.folder or cwd, history=path, words=seen.get("words", "")[:2000], how=how)
            out(f"Proposed {rec['id']} ({rec['class']} {rec['kind'].replace('_', ' ')}): {rec['what']}\n"
                + _tried(rec) + "\nIt enforces nothing yet. Write your summary and run the summary check: it adds "
                "the Approve button from this record (do not write an \"approval\" yourself). Say in the summary, "
                "in plain words, what the safeguard does.")
            return 0
        if a.cmd == "none":
            record_none(project, session, a.why)
            out("Recorded: no safeguard proposed, with your reason. Say so in your summary in one line.")
            return 0
        if a.cmd == "sync":
            done = sync(session, cwd) if _project_for(cwd) else []
            out("\n".join(f"{aid}: {did}" for aid, did in done) or "Nothing new to apply.")
            return 0
        if a.cmd in ("list", "show", "run"):
            reg = load(project)
            if a.cmd == "list":
                rows = [r for r in reg["safeguards"].values() if r["state"] in ("active", "proposed")]
                out("\n".join(_show(r) for r in rows) or f"No safeguards on record for {project.name}.")
                return 0
            rec = reg["safeguards"].get(a.target or "")
            if not rec:
                raise Refused(f"No safeguard {a.target} in {project.name}.")
            if a.cmd == "show":
                out(json.dumps(rec, indent=1, ensure_ascii=False))
                return 0
            if rec["kind"] != "test":
                raise Refused("Only a test safeguard is run by hand; the others are asked on every step or summary.")
            r = subprocess.run(rec["command"], shell=True, cwd=a.folder or cwd, timeout=TEST_TIMEOUT_S)
            out(f"{rec['id']}: {'passes' if r.returncode == 0 else 'FAILS'}")
            return 0 if r.returncode == 0 else 1
        if a.cmd in ("override", "retire"):
            ask = request_override if a.cmd == "override" else request_retire
            req = ask(project, a.target or "", session, a.why)
            out(f"Asked ({req['id']}). End your turn on a summary: the summary check adds the Approve button. "
                "Nothing changes until the user taps it" + ("; then run sync and try the step again."
                                                             if a.cmd == "override" else "."))
            return 0
        if a.cmd == "review":
            rows = review(project if a.project else None)
            out("\n".join(f"{r['id']}  {r['class']:8s} {r['what']}\n    " + "; ".join(f"{k}: {v}" for k, v in r["reasons"])
                          for r in rows) or "Nothing to review.")
            return 0
        if a.cmd == "cost":
            rows = cost(project if a.project else None)
            out("\n".join(f"{r['id']}  caught {r['fired']}  let through {r['let_through']}  "
                          f"asked {r['asked']}  wait {r['wait_seconds']}s  {r['what']}" for r in rows)
                or "No approved safeguards yet.")
            return 0
        if a.cmd == "notes":
            ensure_notes(project=project)
            if a.limit:
                out(f"Limit lowered to {set_limit(project, a.limit[0], int(a.limit[1])):,} bytes.")
                return 0
            if a.raise_:
                req = request_raise(project, a.raise_[0], int(a.raise_[1]), session, a.why)
                out(f"Asked ({req['id']}). End your turn on a summary: the summary check adds the Approve button.")
                return 0
            lines = []
            for row in notes_state(project):
                lines.append(f"{row['file']}: {row['size']:,} of {row['limit']:,} bytes"
                             + ("  OVER" if row["over"] else f"  ({row['limit'] - row['size']:,} free)"))
                for s in notes_sections(project, row["file"]):
                    lines.append(f"    {s['bytes']:>7,} bytes, names {s['checks']} check(s): {s['title']}")
            out("\n".join(lines) or "This project has no notes file on record.")
            return 0
    except Refused as e:
        out("Not done: " + str(e))
        return 1
    except (TimeoutError, OSError, ValueError) as e:
        out(f"Not done: {type(e).__name__}: {e}")
        return 3
    out(HELP % {"cmd": command()})
    return 2


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT / "src"))
    for stream in (sys.stdout, sys.stdin):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    sys.exit(main())
