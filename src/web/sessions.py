"""
Session loading -- summary parser and full session parser.
"""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from .session_store import _is_auto_name
from shared.transcripts import is_carried_background as _is_carried_background
from .config import (
    _sessions_dir,
    _load_names,
    _load_names_cached,
    _format_size,
    _summary_cache,
    _summary_cache_index,
    _get_deleted_ids,
    _get_utility_ids,
    _get_remapped_ids,
    _load_remaps_cached,
    _is_aititle_only_orphan,
    _load_session_access_cached,
)


def _overlay_access_ts(summary: dict, path: Path, access_map: dict | None = None) -> dict:
    """Return *summary* with ``effective_ts`` bumped by the project's
    recorded last-access time for this session if it is newer.

    Access timestamps live in ``_session_access.json`` and are updated by
    UI hooks (session open, send_message, etc).  They are NOT part of the
    file-content cache key, so we must overlay them on every call rather
    than baking them into the cached summary dict.

    *access_map* lets ``all_sessions()`` load the project's map ONCE and
    reuse it for every row; without it each summary resolved the project
    directory and stat'ed the access file again (two stats per session,
    ~170 ms of a 1,009-session listing).
    """
    try:
        if access_map is None:
            project = path.parent.name
            access_map = _load_session_access_cached(project)
        access_ts = access_map.get(path.stem, 0)
    except Exception:
        return summary
    if access_ts <= summary.get("effective_ts", 0):
        return summary
    return {**summary, "effective_ts": access_ts}


# ai-title-orphan verdicts, one entry per path: str(path) -> (mtime_ns, size,
# verdict).  ``_is_aititle_only_orphan`` stats AND fully reads every file under
# 100 KB; doing that on every listing cost ~210 ms for 1,009 transcripts.  A
# verdict can only change when the file changes, so it is keyed like the
# summary cache.  One entry per path means the cache cannot leak across turns.
_orphan_cache: dict = {}


def _is_orphan_cached(path: Path, st: os.stat_result) -> bool:
    key = (st.st_mtime_ns, st.st_size)
    hit = _orphan_cache.get(str(path))
    if hit is not None and hit[0] == key[0] and hit[1] == key[1]:
        return hit[2]
    # Mirrors the size cap inside _is_aititle_only_orphan: a real session
    # with even one turn is well past 100 KB, so skip the read entirely.
    verdict = False if st.st_size > 100_000 else _is_aititle_only_orphan(path)
    _orphan_cache[str(path)] = (key[0], key[1], verdict)
    return verdict


def _card_of(content) -> dict | None:
    """The handoff card in the final assistant message's content, parsed, or
    None.  *content* is the raw message content (a string or text blocks)."""
    if content is None:
        return None
    if isinstance(content, list):
        content = "\n".join(b.get("text", "") for b in content
                            if isinstance(b, dict) and b.get("type") == "text")
    if "handoff" not in content:
        return None
    from shared.handoff_status import last_card
    return last_card(content)


def _closing_of(blocks: list) -> str | None:
    """The pointer to the stored summary when one of these tool results
    closed its turn, else None.  One substring test for an ordinary result."""
    try:
        from shared.card_refs import closing_of_block
    except Exception:
        return None
    for b in blocks:
        closing = closing_of_block(b)
        if closing:
            return closing
    return None


def _next_step_of(card: dict | None) -> dict | None:
    """``{"verb", "line"}`` from the final assistant message's handoff card."""
    from shared.handoff_status import next_step_of_card
    return next_step_of_card(card)


# The newest handoff card of each transcript, for the Workflow feed
# (``src/web/feed.py``).  ``load_session_summary`` already reads every line
# and parses the final card for ``next_step``; this keeps the parsed card
# beside the summary instead of throwing it away, keyed by (project, session)
# and stamped with the summary cache key it was read with, so a transcript
# that grew since is never served its old card.  It lives apart from
# ``_summary_cache`` so ``GET /api/sessions`` rows stay exactly as they were
# (the sidebar never needs the card itself).
_card_cache: dict = {}


def session_card(project: str, sid: str) -> dict | None:
    """The newest handoff card of session *sid* in *project*, or None when
    the transcript has none, is missing, or its final message is the
    user's (a newer turn began).  Served from ``_card_cache``; a cold or
    stale entry is filled by ``load_session_summary``, which is itself cached
    by file mtime and size."""
    path = _sessions_dir(project) / f"{sid}.jsonl"
    try:
        st = path.stat()
    except OSError:
        return None
    key = _summary_cache_key(path, st)
    hit = _card_cache.get((project, sid))
    if hit is None or hit[0] != key:
        load_session_summary(path, st)
        hit = _card_cache.get((project, sid))
    return hit[1] if hit and hit[0] == key else None


def _summary_cache_key(path: Path, st: os.stat_result) -> tuple:
    return (str(path), st.st_mtime, st.st_size)


# Incremental scan of growing transcripts.  A working session appends to its
# transcript many times a minute, and every append changes the summary cache
# key, so a plain re-read parses the WHOLE file again each time: a 139 MB
# transcript kept the web server above one CPU core and made /api/ping slow
# enough to flash the "Server Unreachable" overlay.  Transcripts are
# append-only, so for a large file the totals of the lines read so far are
# kept with the byte offset they end at, and the next read parses only what
# was appended.  ``_scan_state``: str(path) -> state dict (see _fresh_scan).
#
# The state is trusted only while the file still holds the same bytes up to
# that offset: the size has not dropped below it and the first
# ``_SCAN_SIG_BYTES`` bytes and the ``_SCAN_SIG_BYTES`` bytes before the offset
# are unchanged.  Anything else (truncation, a rewrite, a new file at the same
# path) gets a full read.  Small files are always read whole: cheap, and it
# keeps the state's memory bounded to the few transcripts that are large.
_scan_state: dict = {}
_SCAN_STATE_MIN_BYTES = 1_000_000
_SCAN_SIG_BYTES = 4096


def _fresh_scan() -> dict:
    return {"offset": 0, "head": b"", "tail": b"", "custom_title": None,
            "first_user_content": "", "first_ts": None, "last_ts": None,
            "message_count": 0, "last_asst_content": None}


def _scan_line(s: dict, raw: bytes) -> None:
    """Fold one transcript line into the scan totals *s*."""
    line = raw.decode("utf-8", errors="replace").strip()
    if not line:
        return
    try:
        obj = json.loads(line)
    except Exception:
        return
    if not isinstance(obj, dict):
        return

    t = obj.get("type", "")

    if t == "custom-title":
        # Always overwrite — last one wins
        s["custom_title"] = obj.get("customTitle", "")

    elif t in ("user", "assistant"):
        s["message_count"] += 1
        # The final message's handoff card (sidebar status, see
        # src/shared/handoff_status.py).  Kept by reference; parsed once
        # below.  Any user text after it means a newer turn began.
        if not obj.get("isSidechain"):
            _c = (obj.get("message") or {}).get("content", "")
            _has_text = isinstance(_c, str) and bool(_c.strip()) or (
                isinstance(_c, list) and any(
                    isinstance(b, dict) and b.get("type") == "text" for b in _c))
            if _has_text:
                s["last_asst_content"] = _c if t == "assistant" else None
            elif t == "user" and isinstance(_c, list):
                # A turn that ended at its summary's passing check has no
                # final message: the stored summary stands in for it
                # (shared/card_refs.py closing_text).
                _closing = _closing_of(_c)
                if _closing:
                    s["last_asst_content"] = _closing
        ts_str = obj.get("timestamp", "")
        if ts_str:
            try:
                ts = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
                if s["first_ts"] is None:
                    s["first_ts"] = ts
                s["last_ts"] = ts
            except Exception:
                pass
        if t == "user" and not s["first_user_content"]:
            msg = obj.get("message", {})
            raw_c = msg.get("content", "")
            if isinstance(raw_c, str):
                first = raw_c.strip()
            elif isinstance(raw_c, list):
                parts = [b.get("text", "") for b in raw_c
                         if isinstance(b, dict) and b.get("type") == "text"]
                first = " ".join(parts).strip()
            else:
                first = ""
            # The background Continue or Branch wrote is context, never the
            # session's first message: it must not become a preview or title.
            if _is_carried_background(first):
                s["carried"] = True
            else:
                s["first_user_content"] = first


def _scan_transcript(path: Path, size: int) -> dict:
    """Scan totals for the whole transcript, reading only what was appended
    since the last scan when the saved state still matches the file."""
    path_str = str(path)
    prev = _scan_state.get(path_str)
    with open(path, "rb") as f:
        s = None
        if prev is not None and size >= prev["offset"]:
            off = prev["offset"]
            head = f.read(len(prev["head"]))
            tail_len = len(prev["tail"])
            f.seek(off - tail_len)
            tail = f.read(tail_len)
            if head == prev["head"] and tail == prev["tail"]:
                s = dict(prev)
        if s is None:
            s = _fresh_scan()
        f.seek(s["offset"])
        data = f.read()
        if not s["head"]:
            f.seek(0)
            s["head"] = f.read(_SCAN_SIG_BYTES)

    # Only complete (newline-terminated) lines are folded into the saved
    # state; a line still being written is parsed into this result only, and
    # read again once it is finished.
    cut = data.rfind(b"\n") + 1
    for raw in data[:cut].split(b"\n"):
        _scan_line(s, raw)
    s["offset"] += cut
    if s["offset"]:
        sig_from = max(0, s["offset"] - _SCAN_SIG_BYTES)
        if cut >= s["offset"] - sig_from:
            s["tail"] = data[cut - (s["offset"] - sig_from):cut]
        else:
            with open(path, "rb") as f:
                f.seek(sig_from)
                s["tail"] = f.read(s["offset"] - sig_from)
    if size >= _SCAN_STATE_MIN_BYTES:
        _scan_state[path_str] = dict(s)
    else:
        _scan_state.pop(path_str, None)
    if cut < len(data):
        _scan_line(s, data[cut:])
    return s


def load_session_summary(path: Path, st: os.stat_result | None = None,
                         access_map: dict | None = None) -> dict:
    """Cached summary — reads the whole file, no head/tail tricks.

    *st* is an optional pre-fetched ``stat`` result (``all_sessions`` gets it
    for free from ``os.scandir`` on Windows); *access_map* is an optional
    pre-loaded ``_session_access.json`` dict (see ``_overlay_access_ts``).
    """
    _err = {"id": path.stem, "error": "", "custom_title": None,
            "display_title": path.stem, "date": "", "last_activity": "", "preview": "",
            "last_activity_ts": 0, "effective_ts": 0, "sort_ts": 0,
            "size": "0 B", "file_bytes": 0, "message_count": 0}
    if st is None:
        try:
            st = path.stat()
        except Exception:
            return _err

    cache_key = _summary_cache_key(path, st)
    cached = _summary_cache.get(cache_key)
    if cached is not None:
        # Even on cache hit, overlay access_ts: access can update without
        # invalidating the file-content cache (clicking a session in the
        # sidebar doesn't change mtime/size), and the sort needs the live
        # value.  See _overlay_access_ts below.
        # Return a COPY, never the cached dict itself.  Callers decorate the
        # summary in place (/api/sessions stamps ``last_state``, ``model``,
        # ``inbox_dirty``...).  Handing out the cached object made those
        # per-request decorations permanent: a session tagged
        # ``last_state="idle"`` kept that tag for the life of the web
        # process, so a session the user slept came back "idle" on the next
        # list load (project switch / refresh) — the "Sleep won't stick
        # across a project switch" bug.
        return dict(_overlay_access_ts(cached, path, access_map))

    try:
        scan = _scan_transcript(path, st.st_size)
    except Exception:
        return _err
    custom_title = scan["custom_title"]
    first_user_content = scan["first_user_content"]
    first_ts = scan["first_ts"]
    last_ts = scan["last_ts"]
    message_count = scan["message_count"]
    last_asst_content = scan["last_asst_content"]

    if first_ts:
        local_ts = first_ts.astimezone() if first_ts.tzinfo else first_ts
        date_str = local_ts.strftime("%b %d, %Y  %I:%M %p")
    else:
        date_str = datetime.fromtimestamp(st.st_mtime).strftime("%b %d, %Y  %I:%M %p")
        first_ts = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc)

    if last_ts is None:
        last_ts = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc)
    local_last = last_ts.astimezone() if last_ts.tzinfo else last_ts
    last_activity_str = local_last.strftime("%b %d, %Y  %I:%M %p")

    preview = first_user_content[:120] + ("\u2026" if len(first_user_content) > 120 else "")

    _proj = path.parent.name  # encoded project name from path
    names = _load_names_cached(project=_proj)
    user_set_name = names.get(path.stem)
    effective_title = user_set_name or custom_title

    last_activity_ts = last_ts.timestamp() if last_ts else 0
    # effective_ts seeds from the last real conversation message.  We do
    # NOT max with file mtime — the Claude SDK appends untimestamped
    # state entries (ai-title, mode, last-prompt, file-history-snapshot)
    # to sessions in the background, which bumps mtime without any
    # actual user interaction.  Maxing with mtime made those background
    # writes bubble unrelated sessions to the top of the sidebar and
    # push genuinely recent conversations down.  Non-message user interactions bubble via the
    # access_ts overlay (see _overlay_access_ts) which is fed by
    # explicit UI hooks: click, send_message, rename, touch.
    effective_ts = last_activity_ts
    card = _card_of(last_asst_content)
    result = {
        "id": path.stem,
        "custom_title": effective_title,
        "user_named": bool(user_set_name) and not _is_auto_name(path.stem, user_set_name, _proj),
        "display_title": effective_title if effective_title else (first_user_content[:60] + ("\u2026" if len(first_user_content) > 60 else "")) or ("New Session" if scan.get("carried") else path.stem),
        "date": date_str,
        "last_activity": last_activity_str,
        "last_activity_ts": last_activity_ts,
        "effective_ts": effective_ts,
        "sort_ts": first_ts.timestamp() if first_ts else 0,
        "file_bytes": st.st_size,
        "size": _format_size(st.st_size),
        "preview": preview,
        "message_count": message_count,
        "next_step": _next_step_of(card),
    }
    # Drop the key this path held before (previous mtime/size) so a transcript
    # that grows every turn keeps exactly ONE entry in the cache.
    path_str = str(path)
    old_key = _summary_cache_index.get(path_str)
    if old_key is not None and old_key != cache_key:
        _summary_cache.pop(old_key, None)
    _summary_cache_index[path_str] = cache_key
    _summary_cache[cache_key] = result
    # The card beside the summary, for the Workflow feed (see session_card).
    _card_cache[(_proj, path.stem)] = (cache_key, card)
    # Copy for the same reason as the cache-hit path above: the caller must
    # never be able to mutate the cached summary.
    return dict(_overlay_access_ts(result, path, access_map))


def load_session(path: Path) -> dict:
    """Parse a .jsonl session file and return a summary dict."""
    messages = []
    carried = False
    custom_title = None
    first_ts = None

    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue   # skip partial/corrupt lines (e.g. mid-write)
                t = obj.get("type", "")

                if t == "custom-title":
                    custom_title = obj.get("customTitle", "")

                elif t in ("user", "assistant"):
                    role = t
                    content = ""
                    block_type = ""
                    msg = obj.get("message", {})
                    raw = msg.get("content", "")
                    if isinstance(raw, str):
                        content = raw
                    elif isinstance(raw, list):
                        text_parts = []
                        tool_names = []
                        for block in raw:
                            if not isinstance(block, dict):
                                continue
                            bt = block.get("type", "")
                            if bt == "text":
                                text_parts.append(block.get("text", ""))
                            elif bt == "tool_use":
                                tool_names.append(block.get("name", "tool"))
                            elif bt == "tool_result":
                                block_type = "tool_result"
                                tr_content = block.get("content", "")
                                if isinstance(tr_content, str) and tr_content.strip():
                                    text_parts.append(tr_content)
                                elif isinstance(tr_content, list):
                                    for sub in tr_content:
                                        if isinstance(sub, dict) and sub.get("type") == "text":
                                            text_parts.append(sub.get("text", ""))
                        content = " ".join(text_parts)
                        if not content and tool_names:
                            content = "[" + ", ".join(tool_names) + "]"
                            block_type = "tool"
                        elif tool_names and not block_type:
                            block_type = "tool"
                        # User messages with only tool_results are system output
                        if role == "user" and block_type == "tool_result":
                            block_type = "tool_result"

                    ts_str = obj.get("timestamp", "")
                    ts = None
                    if ts_str:
                        try:
                            ts = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
                        except Exception:
                            pass

                    if ts and first_ts is None:
                        first_ts = ts

                    # Background carried in by Continue or Branch is context,
                    # not a message of this session.
                    if role == "user" and _is_carried_background(content):
                        carried = True
                        continue
                    # Skip empty thinking-only messages
                    if content.strip():
                        msg_data = {"role": role, "content": content.strip(), "ts": ts_str}
                        if block_type:
                            msg_data["type"] = block_type
                        messages.append(msg_data)

    except Exception as e:
        return {"id": path.stem, "error": str(e), "messages": [], "custom_title": None,
                "display_title": path.stem, "date": "", "last_activity": "", "preview": "",
                "last_activity_ts": 0, "effective_ts": 0, "sort_ts": 0,
                "size": "0 B", "file_bytes": 0, "message_count": 0}

    # Date: prefer first message timestamp, fall back to file mtime
    if first_ts:
        date_str = first_ts.strftime("%b %d, %Y  %I:%M %p")
    else:
        mtime = path.stat().st_mtime
        date_str = datetime.fromtimestamp(mtime).strftime("%b %d, %Y  %I:%M %p")
        first_ts = datetime.fromtimestamp(mtime, tz=timezone.utc)

    first_user = next((m["content"] for m in messages if m["role"] == "user" and m["content"]), "")
    preview = first_user[:120] + ("\u2026" if len(first_user) > 120 else "")

    # Last activity: latest message timestamp or file mtime
    last_ts = None
    for m in reversed(messages):
        ts_str = m.get("ts", "")
        if ts_str:
            try:
                last_ts = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
                break
            except Exception:
                pass
    if last_ts is None:
        last_ts = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
    local_last = last_ts.astimezone() if last_ts.tzinfo else last_ts
    last_activity_str = local_last.strftime("%b %d, %Y  %I:%M %p")

    # File size (bytes of the .jsonl file only)
    file_bytes = path.stat().st_size
    if file_bytes < 1024:
        size_str = f"{file_bytes} B"
    elif file_bytes < 1024 * 1024:
        size_str = f"{file_bytes / 1024:.0f} KB"
    else:
        size_str = f"{file_bytes / (1024*1024):.0f} MB"

    # User-set names in _session_names.json always win over anything in the .jsonl
    _proj = path.parent.name  # encoded project name from path
    user_set_name = _load_names(project=_proj).get(path.stem)
    effective_title = user_set_name or custom_title

    last_activity_ts = last_ts.timestamp() if last_ts else 0
    # See load_session_summary for the rationale: mtime is too noisy
    # because the SDK appends untimestamped state entries in the
    # background.  Non-message interactions reach the sort via the
    # access_ts overlay applied below.
    effective_ts = last_activity_ts
    payload = {
        "id": path.stem,
        "custom_title": effective_title,
        "display_title": effective_title if effective_title else (first_user[:60] + ("\u2026" if len(first_user) > 60 else "")) or ("New Session" if carried else path.stem),
        "date": date_str,
        "last_activity": last_activity_str,
        "last_activity_ts": last_activity_ts,
        "effective_ts": effective_ts,
        "sort_ts": first_ts.timestamp() if first_ts else 0,
        "file_bytes": file_bytes,
        "size": size_str,
        "preview": preview,
        "message_count": len(messages),
        "messages": messages,
    }
    return _overlay_access_ts(payload, path)


def load_session_timeline(path: Path) -> dict:
    """Parse a .jsonl session for the message timeline picker.

    Returns a lightweight list of user/assistant messages with metadata
    (preview, timestamp, change counts) for the fork/rewind UI.
    """
    messages = []
    snapshots = {}
    has_any_snapshot = False
    line_num = 0
    custom_title = None

    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line_num += 1
                raw = line.strip()
                if not raw:
                    continue
                try:
                    obj = json.loads(raw)
                except Exception:
                    continue

                t = obj.get("type", "")

                if t == "custom-title":
                    custom_title = obj.get("customTitle", "")

                elif t == "file-history-snapshot":
                    snap = obj.get("snapshot", {})
                    mid = obj.get("messageId", "")
                    if mid:
                        snapshots[mid] = snap
                    # Also index by inner snapshot.messageId (handles isSnapshotUpdate
                    # entries where outer and inner messageIds differ)
                    inner_mid = snap.get("messageId", "")
                    if inner_mid and inner_mid != mid:
                        snapshots[inner_mid] = snap
                    # Only count as a valid snapshot if at least one backup has
                    # a non-null backupFileName (null means file wasn't backed up)
                    backups = snap.get("trackedFileBackups", {})
                    if backups and any(
                        (v.get("backupFileName") if isinstance(v, dict) else v)
                        for v in backups.values()
                    ):
                        has_any_snapshot = True

                elif t in ("user", "assistant"):
                    role = t
                    msg = obj.get("message", {})
                    raw_c = msg.get("content", "")
                    content = ""
                    block_type = ""
                    added = 0
                    removed = 0
                    changed_files = []

                    if isinstance(raw_c, str):
                        content = raw_c
                    elif isinstance(raw_c, list):
                        text_parts = []
                        tool_names = []
                        for block in raw_c:
                            if not isinstance(block, dict):
                                continue
                            bt = block.get("type", "")
                            if bt == "text":
                                text_parts.append(block.get("text", ""))
                            elif bt == "tool_use":
                                tname = block.get("name", "tool")
                                tool_names.append(tname)
                                inp = block.get("input", {})
                                if tname in ("Edit", "MultiEdit"):
                                    fp = inp.get("file_path", "")
                                    if fp:
                                        fname = fp.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
                                        if fname not in changed_files:
                                            changed_files.append(fname)
                                    old_s = inp.get("old_string", "")
                                    new_s = inp.get("new_string", "")
                                    if old_s or new_s:
                                        ol = old_s.count("\n") + (1 if old_s else 0)
                                        nl = new_s.count("\n") + (1 if new_s else 0)
                                        added += max(0, nl - ol)
                                        removed += max(0, ol - nl)
                                elif tname == "Write":
                                    fp = inp.get("file_path", "")
                                    if fp:
                                        fname = fp.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
                                        if fname not in changed_files:
                                            changed_files.append(fname)
                                    wc = inp.get("content", "")
                                    if wc:
                                        added += wc.count("\n") + 1
                            elif bt == "tool_result":
                                block_type = "tool_result"
                                tr_content = block.get("content", "")
                                if isinstance(tr_content, str) and tr_content.strip():
                                    text_parts.append(tr_content)
                                elif isinstance(tr_content, list):
                                    for sub in tr_content:
                                        if isinstance(sub, dict) and sub.get("type") == "text":
                                            text_parts.append(sub.get("text", ""))
                        content = " ".join(text_parts)
                        if not content and tool_names:
                            content = "[" + ", ".join(tool_names) + "]"
                            block_type = "tool"
                        elif tool_names and not block_type:
                            block_type = "tool"
                        if role == "user" and block_type == "tool_result":
                            block_type = "tool_result"

                    # Skip user tool_result messages (system feedback)
                    if role == "user" and block_type == "tool_result":
                        continue
                    # For assistant messages: keep if they have text or changes,
                    # even if they also have tool_use blocks
                    cleaned = content.strip()
                    if not cleaned and block_type == "tool":
                        continue
                    if not cleaned:
                        continue
                    if role == "user" and _is_system_content(cleaned):
                        continue

                    ts_str = obj.get("timestamp", "")
                    uuid = obj.get("uuid", "")

                    messages.append({
                        "index": len(messages),
                        "line_number": line_num,
                        "role": role,
                        "preview": cleaned[:140],
                        "ts": ts_str,
                        "uuid": uuid,
                        "has_snapshot": False,  # filled in post-pass below
                        "changes": {
                            "added": added,
                            "removed": removed,
                            "files": changed_files[:5],
                        },
                    })

    except Exception:
        return {"messages": [], "has_snapshots": False, "title": path.stem}

    # Post-pass: mark messages that have an associated file-history snapshot.
    # Snapshots appear AFTER the message they reference in the JSONL, so the
    # single-pass lookup above always misses them.  Fix up now that all
    # snapshot entries have been collected.
    if snapshots:
        for m in messages:
            if m["uuid"] and m["uuid"] in snapshots:
                snap = snapshots[m["uuid"]]
                backups = snap.get("trackedFileBackups", {})
                m["has_snapshot"] = bool(backups and any(
                    (v.get("backupFileName") if isinstance(v, dict) else v)
                    for v in backups.values()
                ))

    # Fallback: if no explicit snapshots exist but there ARE Edit/Write
    # tool uses, check file-history directories for backup files created
    # by the daemon (which may not have flushed JSONL entries due to
    # session ID remap timing).  If backups exist, mark the first user
    # message as having a snapshot so the rewind UI is available.
    if not has_any_snapshot:
        has_edits = any(
            m.get("changes", {}).get("files")
            for m in messages
        )
        if has_edits:
            # Check if ANY file-history directory has backups for this session.
            # The session ID is the JSONL filename stem.
            sid = path.stem
            history_base = Path.home() / ".claude" / "file-history"
            # Check primary dir and scan for backup files
            found_backups = False
            for candidate_sid in [sid]:
                hdir = history_base / candidate_sid
                if hdir.is_dir() and any(hdir.iterdir()):
                    found_backups = True
                    break
            # Also check all history dirs for files matching our edited files
            if not found_backups and history_base.is_dir():
                for hdir in history_base.iterdir():
                    if hdir.is_dir() and any(hdir.iterdir()):
                        # Check if any backup in this dir could belong to our session
                        # by looking at recently modified dirs
                        try:
                            mtime = hdir.stat().st_mtime
                            # If this dir was modified within 60s of the JSONL
                            jsonl_mtime = path.stat().st_mtime
                            if abs(mtime - jsonl_mtime) < 60:
                                found_backups = True
                                break
                        except Exception:
                            pass
            if found_backups:
                has_any_snapshot = True
                # Mark the first user message as having a snapshot
                for m in messages:
                    if m["role"] == "user":
                        m["has_snapshot"] = True
                        break

    return {
        "messages": messages,
        "has_snapshots": has_any_snapshot,
        "title": custom_title or path.stem,
    }


# The timeline's "starts like injected context" test, shared via src/shared/ (the
# engine's live-stream test is a different question; see src/shared/transcripts.py).
from shared.transcripts import is_timeline_system_content as _is_system_content  # noqa: E402
from shared.paths import is_sync_conflict_copy  # noqa: E402
import time  # noqa: E402

# An empty transcript older than this is a launch placeholder whose first
# message never landed under it (see all_sessions).
_EMPTY_PLACEHOLDER_AGE = 86400


def all_sessions(summary_only: bool = False, project: str = "") -> list:
    # Filter out tombstoned (recently deleted) sessions so zombie .jsonl files
    # recreated by dying claude.exe processes never appear in the UI.
    # Also drop ai-title-only orphans — the CLI eagerly writes an ai-title
    # record on session start, and if the conversation never lands under that
    # filename (CLI dying post-delete; SDK remap edge cases) the leftover
    # 100-byte stub would surface as a bare-UUID empty chat.  The startup
    # sweep in src/web/__init__.py deletes them on disk; this filter is the
    # in-flight guard for orphans created between sweeps.  The check is a
    # stat() + 1-line read — only fires when the file is <500 bytes, so it
    # adds no cost on real chats.
    #
    # Listing cost (measured on a 1,009-transcript project): the
    # directory is read ONCE with os.scandir, whose DirEntry.stat() is free on
    # Windows (the listing carries the data), and that one stat feeds the
    # orphan check, the summary-cache key and the summary itself.  Summary
    # cache hits are served inline; only misses go to the thread pool, so a
    # fully warm listing spins up no threads at all.
    deleted_ids = _get_deleted_ids(project)
    utility_ids = _get_utility_ids(project)
    remapped_ids = _get_remapped_ids(project)
    # An EMPTY file under a launch id that was handed a real id is only the
    # placeholder /api/new-session writes; it never holds a conversation, so
    # it stays hidden for good.  The 24 h window above is for non-empty old
    # files (a resume's earlier transcript).  Without this, every launch-id
    # placeholder came back as a nameless "New" session a day later.
    every_remap = _load_remaps_cached(project)
    # The remap record is not enough on its own: the engine's alias index
    # prunes entries after a week, so placeholders it alone knew about came
    # back as nameless "New" rows in the middle of the list.  An empty file a
    # day old never received a first message; it is never a conversation.
    now = time.time()
    sdir = _sessions_dir(project)
    hidden = deleted_ids | utility_ids | remapped_ids
    entries = []  # (Path, stat_result)
    try:
        with os.scandir(sdir) as it:
            for de in it:
                name = de.name
                if not name.endswith(".jsonl") or name.startswith("_"):
                    continue
                stem = name[:-6]
                if stem in hidden or is_sync_conflict_copy(name):
                    continue
                try:
                    if not de.is_file():
                        continue
                    st = de.stat()
                except OSError:
                    continue
                if st.st_size == 0 and (stem in every_remap
                                        or now - st.st_mtime > _EMPTY_PLACEHOLDER_AGE):
                    continue
                p = sdir / name
                if _is_orphan_cached(p, st):
                    continue
                entries.append((p, st))
    except OSError:
        entries = []

    if not summary_only:
        sessions = [load_session(p) for p, _ in entries]
        sessions.sort(key=lambda x: x["sort_ts"], reverse=True)
        return sessions

    access_map = _load_session_access_cached(sdir.name)
    sessions = []
    misses = []
    for p, st in entries:
        cached = _summary_cache.get(_summary_cache_key(p, st))
        if cached is not None:
            sessions.append(dict(_overlay_access_ts(cached, p, access_map)))
        else:
            misses.append((p, st))
    if misses:
        def _load(item):
            return load_session_summary(item[0], item[1], access_map)
        if len(misses) > 10:
            with ThreadPoolExecutor(max_workers=min(16, len(misses))) as pool:
                sessions.extend(pool.map(_load, misses))
        else:
            sessions.extend(_load(m) for m in misses)
    # Standby / marked Done (src/web/session_holds.py): only rows that have one
    # get a "hold" key, so a project without holds lists exactly as before.
    from .session_holds import overlay as _hold_overlay, backfill_reviewed as _backfill
    # Done is the person's verdict, not sleep: the backlog is marked once per
    # project (session_holds.backfill_reviewed).  Never under pytest's app.
    try:
        from flask import current_app
        _testing = bool(current_app.testing)
    except Exception:
        _testing = False
    if not _testing:
        try:
            _backfill(sessions, sdir)
        except Exception:
            pass
    _hold_overlay(sessions, sdir)
    sessions.sort(key=lambda x: x["sort_ts"], reverse=True)
    return sessions
