"""One "Needs you" queue across every project.

The sidebar and the project picker count "Needs you" one project at a time.
This module lists every session that waits on the person, in every project
the picker lists, longest wait first, with what each one asks and the
answers its summary offers.  ``src/web/morning_brief.py`` reads the same
pass for what finished and what is still working.

Which sessions wait on the person is NOT decided here.  It is
``project_status.group_of`` (the server twin of ``display()`` / ``shown()``
in ``src/web/static/js/session-verb.js``): live engine state first, then
the person's own hold (Standby, a marked Done), then the session's last
summary card.  This module only names the fine verb and the kind for a
session that rule already put under Needs you.

Cost.  Listing every project on each call would read every project's
folder and build every row again.  Three layers keep a call cheap:

- per project, the reduced rows are kept with a signature of the folder
  taken in ONE ``os.scandir`` pass (how many transcripts, the newest
  transcript's mtime, and each transcript's and bookkeeping file's name,
  mtime and size).  A folder whose signature is unchanged is not listed
  again, and inside a changed folder ``web.sessions`` opens only the
  transcripts that changed (its summary cache);
- the assembled result is kept for ``TTL_S`` seconds under a key made of
  every folder's signature and a digest of the engine's live states, so a
  change on disk or in a session's state is seen at once and an unchanged
  world costs the scandir pass and nothing else;
- the engine's states come through the 2 s cache in
  ``session_awareness`` (never a direct IPC call per request).

Nothing here writes.  A fault in one project is logged once and that
project is left out; it never fails the rest.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path

log = logging.getLogger(__name__)

# How long the assembled queue and the project list are reused.
TTL_S = 20.0
ASK_MAX = 200
REPLIES_MAX = 4

# What a queue item can be.  The first six are the Needs-you verbs of
# session-verb.js; ``kind`` splits two of them further.
NEEDS_VERBS = ("decide", "unblock", "approve", "review", "read", "send")
KINDS = ("decide", "approve", "unblock", "review", "read", "send", "permission", "question")
# Summary types that say the work is over (the brief's "finished").
FINISHED_TYPES = ("done", "deliverable", "explain")

_CARD_VERBS = ("decide", "unblock", "review", "read", "send")
# The tool a session asks the person a question with; any other tool
# waiting for an answer is a permission.
_QUESTION_TOOL = "AskUserQuestion"
# Bookkeeping that changes on every click and changes no row this module
# reads (it only feeds the sidebar's "recent" sort).
_IGNORED_SIDE_FILES = ("_session_access.json",)

_lock = threading.RLock()
_project_cache: dict = {}      # str(folder) -> (signature, records)
_projects_cache: dict = {}     # {"root", "at", "rows"}
_built: dict = {}              # {"key", "at", "snapshot"}
_logged: set = set()


def _log_once(key: str, message: str, *args) -> None:
    if key in _logged:
        return
    _logged.add(key)
    log.warning(message, *args, exc_info=True)


def reset_caches() -> None:
    """Forget everything kept in memory (tests, and a caller that knows the
    world changed in a way no file shows)."""
    with _lock:
        _project_cache.clear()
        _projects_cache.clear()
        _built.clear()


# ── Projects ────────────────────────────────────────────────────────────

def _root() -> Path:
    # Read at call time: tests and the sandbox point the projects folder
    # elsewhere by setting the attribute on web.config.
    from . import config as _cfg
    return Path(_cfg._CLAUDE_PROJECTS)


def _system_project() -> str:
    from . import config as _cfg
    return _cfg._encode_cwd(_cfg._SYSTEM_UTILITY_CWD)


def _plain_projects(root: Path) -> list:
    """Every project folder except the hidden utility project, as picker-like
    rows.  Used only where the picker's own list cannot be asked (no Flask
    application context)."""
    system = _system_project()
    rows = []
    try:
        names = sorted(d.name for d in root.iterdir() if d.is_dir())
    except OSError:
        return rows
    for name in names:
        if name == system or name.startswith(("_", "subagents")):
            continue
        rows.append({"encoded": name, "display": "", "custom_name": ""})
    return rows


def listed_projects() -> list:
    """The projects the picker lists now (``/api/projects`` rows), so the
    queue never holds a session of a project the person cannot open: the
    hidden utility project, a folder outside the home folder and a leftover
    stub are all left out by the picker's own rules.  Kept for ``TTL_S``."""
    root = _root()
    now = time.monotonic()
    with _lock:
        hit = _projects_cache
        if hit.get("root") == str(root) and now - hit.get("at", float("-inf")) < TTL_S:
            return hit["rows"]
    try:
        from .routes.project_api import _listed_projects
        rows = [r for r in _listed_projects() if isinstance(r, dict) and r.get("encoded")]
    except RuntimeError:
        # No application context: the picker's route cannot build its reply.
        rows = _plain_projects(root)
    except Exception:
        _log_once("projects", "needs-you: the project list could not be read")
        rows = _plain_projects(root)
    system = _system_project()
    rows = [r for r in rows if r["encoded"] != system]
    with _lock:
        _projects_cache.clear()
        _projects_cache.update({"root": str(root), "at": now, "rows": rows})
    return rows


def project_name(row: dict) -> str:
    """The project's name as the picker says it, without the parent folder."""
    from .project_order import project_name as _name
    name = _name(row)
    if name and name != row.get("encoded"):
        return name
    # No folder known (a direct call): the last part of the encoded name.
    parts = [p for p in str(row.get("encoded") or "").split("-") if p]
    return parts[-1] if parts else ""


# ── One project's rows ──────────────────────────────────────────────────

def folder_signature(folder: Path) -> tuple:
    """What one ``os.scandir`` pass says about a project folder:
    ``(transcripts, newest transcript mtime, digest of every transcript's
    name + mtime + size, digest of the bookkeeping files)``.

    One stat per entry and no file is opened.  The per-file digest catches
    what the newest mtime alone would miss: a transcript restored with its
    old date, or one swapped for another of the same count."""
    count = 0
    newest = 0
    transcripts = 0
    side = 0
    try:
        with os.scandir(folder) as it:
            for de in it:
                name = de.name
                is_transcript = name.endswith(".jsonl")
                if not is_transcript:
                    if not (name.startswith("_") and name.endswith(".json")):
                        continue
                    if name in _IGNORED_SIDE_FILES:
                        continue
                try:
                    st = de.stat()
                except OSError:
                    continue
                digest = hash((name, st.st_mtime_ns, st.st_size))
                if is_transcript:
                    count += 1
                    newest = max(newest, st.st_mtime_ns)
                    transcripts ^= digest
                else:
                    side ^= digest
    except OSError:
        return (0, 0, 0, 0)
    return (count, newest, transcripts, side)


def _aliases_stamp() -> tuple:
    """The engine's id-alias index is read under every project's remaps
    (``session_store._load_remaps_cached``), so a change to it can rename a
    row in any project."""
    try:
        from shared import session_names as _sn
        st = os.stat(_sn.ENGINE_ALIASES_PATH)
        return (st.st_mtime_ns, st.st_size)
    except Exception:
        return (0, 0)


def _clean_replies(card: dict) -> list:
    """``needs.replies`` as ``[{key, label, reply, recommended}]``, at most
    ``REPLIES_MAX``.  ``reply`` is the text the answer is sent as."""
    needs = card.get("needs") if isinstance(card.get("needs"), dict) else {}
    raw = needs.get("replies") if isinstance(needs.get("replies"), list) else []
    out = []
    for r in raw:
        if not isinstance(r, dict):
            continue
        label = str(r.get("label") or "").strip()
        reply = str(r.get("reply") or "").strip()
        if not (label or reply):
            continue
        out.append({"key": str(r.get("key") or "")[:16],
                    "label": (label or reply)[:ASK_MAX],
                    "reply": (reply or label)[:2000],
                    "recommended": r.get("recommended") is True})
        if len(out) >= REPLIES_MAX:
            break
    return out


def _records(encoded: str, folder: Path) -> list:
    """Every listed session of one project, reduced to what the queue and the
    brief read.  Built on the sidebar's own listing (``all_sessions``: no
    trashed, utility or renamed-away transcript, holds applied), then the
    same id and hold handling ``project_status.project_counts`` does."""
    from .sessions import all_sessions, session_card
    from .session_store import _load_remaps_cached
    from . import session_holds, session_pins

    rows = all_sessions(summary_only=True, project=encoded)
    aliases = {old: e.get("new_id") for old, e in _load_remaps_cached(encoded).items()
               if isinstance(e, dict) and e.get("new_id")}
    files = {}
    for r in rows:
        own = r.get("id")
        if own in aliases:
            # A hold is saved under the id the app shows; the transcript may
            # still sit under its launch id.
            r["id"] = aliases[own]
        files.setdefault(r.get("id"), own)
    if aliases:
        session_holds.overlay(rows, folder)
    try:
        session_pins.overlay(rows, folder, aliases)
    except Exception:
        _log_once("pins:" + encoded, "needs-you: pins of %s could not be read", encoded)

    out, seen = [], set()
    for r in rows:
        sid = r.get("id")
        if not sid or sid in seen:
            continue
        seen.add(sid)
        step = r.get("next_step") if isinstance(r.get("next_step"), dict) else None
        card = None
        if step:
            # One stat, no open: the card was parsed with the summary.
            try:
                card = session_card(encoded, files.get(sid) or sid)
            except Exception:
                card = None
        needs = card.get("needs") if isinstance(card, dict) and isinstance(card.get("needs"), dict) else {}
        try:
            ts = float(r.get("last_activity_ts") or 0)
        except (TypeError, ValueError):
            ts = 0.0
        summary = {"next_step": step, "message_count": r.get("message_count") or 0}
        if r.get("hold"):
            summary["hold"] = r["hold"]
        out.append({
            "id": sid,
            "title": str(r.get("display_title") or r.get("custom_title") or ""),
            "ts": ts,
            "summary": summary,
            "pinned": bool(r.get("pinned")),
            "card_type": str(card.get("type") or "").lower() if isinstance(card, dict) else "",
            "headline": str(card.get("headline") or "")[:ASK_MAX] if isinstance(card, dict) else "",
            "needs_kind": str(needs.get("kind") or "").lower(),
            "replies": _clean_replies(card) if isinstance(card, dict) else [],
        })
    return out


def _project_records(encoded: str, folder: Path, signature: tuple) -> list:
    key = str(folder)
    with _lock:
        hit = _project_cache.get(key)
        if hit is not None and hit[0] == signature:
            return hit[1]
    records = _records(encoded, folder)
    with _lock:
        _project_cache[key] = (signature, records)
    return records


# ── Live state ──────────────────────────────────────────────────────────

def live_states(session_manager) -> list:
    """The engine's states for sessions a person can see, through the 2 s
    cache every listing shares.  A test app asks directly, as
    ``sessions_api._listing_states`` does: the module-level cache would hand
    one test's states to the next."""
    if session_manager is None:
        return []
    try:
        from flask import current_app
        testing = bool(current_app.testing)
    except Exception:
        testing = False
    try:
        if testing:
            states = session_manager.get_all_states()
        else:
            from .session_awareness import _get_all_states_cached
            states = _get_all_states_cached(session_manager)
    except Exception:
        _log_once("states", "needs-you: the Session Engine's states could not be read")
        states = []
    out = []
    for s in states or []:
        if not isinstance(s, dict):
            continue
        sid = str(s.get("session_id") or "")
        if not sid or sid.startswith("_") or s.get("session_type") in ("planner", "title"):
            continue
        out.append(s)
    return out


def _permission_of(state: dict) -> dict:
    perm = state.get("permission") if isinstance(state, dict) else None
    return perm if isinstance(perm, dict) else {}


def _one_line(text, limit: int = ASK_MAX) -> str:
    return " ".join(str(text or "").split())[:limit]


def _permission_line(perm: dict) -> str:
    """What an open prompt asks, in one line."""
    tool = str(perm.get("tool_name") or "")
    tool_input = perm.get("tool_input") if isinstance(perm.get("tool_input"), dict) else {}
    if tool == _QUESTION_TOOL:
        questions = tool_input.get("questions")
        first = questions[0] if isinstance(questions, list) and questions else {}
        text = first.get("question") if isinstance(first, dict) else ""
        return _one_line(text or tool_input.get("question") or "A question is waiting for your answer")
    line = ("Permission to use " + tool) if tool else "A permission is waiting for your OK"
    for key in ("description", "command", "file_path", "path", "url", "pattern"):
        value = tool_input.get(key)
        if isinstance(value, str) and value.strip():
            line += ": " + value
            break
    return _one_line(line)


def _live_digest(states: list) -> tuple:
    """What of the live states can change the result, in a stable order."""
    rows = []
    for s in states:
        try:
            retry = float(s.get("retry_at") or 0) > 0
        except (TypeError, ValueError):
            retry = False
        perm = _permission_of(s)
        try:
            cost = round(float(s.get("cost_usd") or 0), 2)
        except (TypeError, ValueError):
            cost = 0.0
        rows.append((str(s.get("session_id")), str(s.get("state") or ""), str(s.get("substatus") or ""),
                     retry, str(perm.get("tool_name") or ""), _permission_line(perm) if perm else "",
                     str(s.get("cwd") or ""), str(s.get("name") or ""), cost))
    return tuple(sorted(rows))


# ── The pass ────────────────────────────────────────────────────────────

def _needs_item(rec: dict, encoded: str, pname: str, state: dict | None, now: float) -> dict:
    """The queue item for a session ``group_of`` put under Needs you."""
    if ((state or {}).get("state") or "") == "waiting":
        perm = _permission_of(state)
        verb = "approve"
        kind = "question" if str(perm.get("tool_name") or "") == _QUESTION_TOOL else "permission"
        ask = _permission_line(perm)
        # An open prompt is answered in the session, not by a chat reply.
        replies = []
    else:
        step = rec["summary"].get("next_step") or {}
        verb = step.get("verb") if step.get("verb") in _CARD_VERBS else "review"
        kind = "approve" if (verb == "decide" and rec["needs_kind"] == "approve") else verb
        ask = _one_line(step.get("line") or "")
        replies = [dict(r) for r in rec["replies"]]
    return {
        "session_id": rec["id"],
        "project": encoded,
        "project_name": pname,
        "title": rec["title"],
        "verb": verb,
        "kind": kind,
        "ask": ask,
        "waiting_since": rec["ts"] or now,
        "replies": replies,
        "pinned": rec["pinned"],
    }


def _stub_record(state: dict, now: float) -> dict:
    """A live session with no transcript listed yet (its first turn)."""
    try:
        created = float(state.get("created_ts") or 0)
    except (TypeError, ValueError):
        created = 0.0
    return {"id": str(state.get("session_id")), "title": str(state.get("name") or ""),
            "ts": created if 0 < created <= now else now,
            "summary": {"next_step": None, "message_count": 0}, "pinned": False,
            "card_type": "", "headline": "", "needs_kind": "", "replies": []}


def _hidden_ids(encoded: str) -> set:
    from .session_store import _get_deleted_ids, _get_utility_ids, _get_remapped_ids
    try:
        return _get_deleted_ids(encoded) | _get_utility_ids(encoded) | _get_remapped_ids(encoded)
    except Exception:
        return set()


def _assemble(projects: list, per_project: dict, states: list, now: float) -> dict:
    from . import config as _cfg
    from .project_status import group_of

    by_sid = {str(s.get("session_id")): s for s in states}
    needs, working, finished = [], [], []
    standby = 0
    names = {}
    listed_ids = set()
    for row in projects:
        enc = row["encoded"]
        pname = names[enc] = project_name(row)
        for rec in per_project.get(enc, ()):
            listed_ids.add(rec["id"])
            state = by_sid.get(rec["id"])
            group = group_of(rec["summary"], state)
            if group == "needs":
                needs.append(_needs_item(rec, enc, pname, state, now))
            elif group == "working":
                working.append({"session_id": rec["id"], "project": enc, "project_name": pname,
                                "title": rec["title"]})
            elif group == "standby":
                standby += 1
            if rec["card_type"] in FINISHED_TYPES and group != "working":
                done = {"session_id": rec["id"], "project": enc, "project_name": pname,
                        "title": rec["title"], "headline": rec["headline"], "at": rec["ts"]}
                if rec["summary"].get("hold"):
                    done["hold"] = rec["summary"]["hold"]
                finished.append(done)

    # Live sessions whose transcript is not listed yet: filed by the folder
    # they run in, when that folder is one of the listed projects.
    by_folder = {row["encoded"].lower(): row["encoded"] for row in projects}
    system_cwd = str(_cfg._SYSTEM_UTILITY_CWD).replace("\\", "/").lower()
    hidden = {}
    for sid, state in by_sid.items():
        if sid in listed_ids or (state.get("state") or "") in ("", "stopped"):
            continue
        cwd = str(state.get("cwd") or "")
        if not cwd or cwd.replace("\\", "/").lower() == system_cwd:
            continue
        enc = by_folder.get(_cfg._encode_cwd(cwd).lower())
        if not enc:
            continue
        if enc not in hidden:
            hidden[enc] = _hidden_ids(enc)
        if sid in hidden[enc]:
            continue
        rec = _stub_record(state, now)
        group = group_of(rec["summary"], state)
        if group == "needs":
            needs.append(_needs_item(rec, enc, names[enc], state, now))
        elif group == "working":
            working.append({"session_id": sid, "project": enc, "project_name": names[enc],
                            "title": rec["title"]})

    needs.sort(key=lambda it: (it["waiting_since"], it["project"], it["session_id"]))
    working.sort(key=lambda it: (it["project_name"].lower(), it["title"].lower(), it["session_id"]))
    finished.sort(key=lambda it: (-it["at"], it["session_id"]))
    return {"needs": needs, "working": working, "finished": finished, "standby": standby,
            "projects": names}


def _copy(snapshot: dict) -> dict:
    """Callers decorate what they get; the kept result must not change."""
    return {
        "needs": [dict(it, replies=[dict(r) for r in it["replies"]]) for it in snapshot["needs"]],
        "working": [dict(it) for it in snapshot["working"]],
        "finished": [dict(it) for it in snapshot["finished"]],
        "standby": snapshot["standby"],
        "projects": dict(snapshot["projects"]),
    }


def snapshot(session_manager=None, now: float | None = None) -> dict:
    """One pass over every listed project: ``{"needs": the queue, "working":
    sessions busy by themselves, "finished": every session whose last
    summary says the work is over (newest first), "standby": how many are
    set aside, "projects": {encoded: name}}``."""
    now = time.time() if now is None else float(now)
    projects = listed_projects()
    root = _root()
    states = live_states(session_manager)
    signatures = {}
    for row in projects:
        signatures[row["encoded"]] = folder_signature(root / row["encoded"])
    key = (str(root), tuple(sorted(signatures.items())), _aliases_stamp(), _live_digest(states),
           tuple((r["encoded"], r.get("custom_name") or "", r.get("display") or "") for r in projects))
    mono = time.monotonic()
    with _lock:
        if _built.get("key") == key and mono - _built.get("at", float("-inf")) < TTL_S:
            return _copy(_built["snapshot"])

    aliases = key[2]
    per_project = {}
    for row in projects:
        enc = row["encoded"]
        try:
            per_project[enc] = _project_records(enc, root / enc, (signatures[enc], aliases))
        except Exception:
            _log_once("project:" + enc, "needs-you: project %s could not be listed", enc)
    result = _assemble(projects, per_project, states, now)
    with _lock:
        # Folders no longer listed are not kept for the life of the process.
        live_keys = {str(root / row["encoded"]) for row in projects}
        for stale in [k for k in _project_cache if k.startswith(str(root)) and k not in live_keys]:
            _project_cache.pop(stale, None)
        _built.clear()
        _built.update({"key": key, "at": mono, "snapshot": result})
    return _copy(result)


def queue(session_manager=None, now: float | None = None) -> list:
    """Every session waiting on the person, in every listed project, longest
    wait first.  Each item:

    ``{session_id, project, project_name, title, verb, kind, ask,
    waiting_since, replies, pinned}``

    ``verb`` is the sidebar's (decide, unblock, approve, review, read, send);
    ``kind`` says more where the verb covers two things: an open permission
    (``permission``) or question (``question``) of a running session, and a
    summary that asks for a yes (``approve``) against a pick (``decide``).
    ``ask`` is the summary's ask, else its headline, else for an open prompt
    what it wants to do.  ``waiting_since`` is the epoch of the session's
    newest message.  ``replies`` are the summary's own answers, at most
    four, empty when it offers none.

    Left out: the hidden utility project, utility and trashed sessions, and
    any session the person set aside (Standby) or marked Done, until a newer
    message ends that hold.  A sleeping session that still needs a decision
    stays in.  Without *session_manager* only summaries and holds count."""
    return snapshot(session_manager, now)["needs"]


def by_project(items: list) -> dict:
    """``{project name: how many}`` for a list of queue items."""
    out: dict = {}
    for it in items:
        name = it.get("project_name") or it.get("project") or ""
        out[name] = out.get(name, 0) + 1
    return out
