"""Which session launched a durable job, so its card can name it and open it.

A job registered with ``--session`` (``vibenode job run`` fills it from the
launching CLI's ``CLAUDE_CODE_SESSION_ID``) names its session directly.  Older
records have none, so the session is found from the transcripts: the launch
prints the job's id (``<id>|<log>|<state>``), and the transcript that shows it
first, at or after the job was registered, is the one that launched it.  A
later session that merely read the id (a diagnosis, a search) shows it later.

The answer is the session id, the project folder name the app uses for it
(``encode_cwd`` of the folder the session runs in) and its saved name, if any.
"""

from __future__ import annotations

import json
import stat
from datetime import datetime
from pathlib import Path

from shared.paths import claude_projects_dir, encode_cwd
from shared.session_names import load_names_at, names_path

# The launch's output is written within seconds of the registration; a little
# slack covers a clock read before the record was stamped.
_SLACK_S = 120.0


def _ts(line: dict) -> float | None:
    raw = line.get("timestamp")
    if not isinstance(raw, str):
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _is_link(d: Path) -> bool:
    """A second name for another folder: a symbolic link, or on Windows a
    junction, which ``is_symlink`` does not report and which is the only
    folder link an account without extra privileges can make there."""
    if d.is_symlink():
        return True
    junction = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)
    return junction is not None and getattr(d.lstat(), "st_reparse_tag", 0) == junction


def _project_dirs(root: Path) -> list[Path]:
    """Real project folders only: a linked name points at one of them."""
    try:
        return [d for d in root.iterdir() if d.is_dir() and not _is_link(d)]
    except OSError:
        return []


def _encoded_for(root: Path, folder: Path, cwd: str) -> str:
    """The name the app lists the project under.  One folder can carry
    several names (a link per machine that shares the folder), so the name
    is the one this machine's home encodes to, then the transcript's own
    ``cwd``, then the folder's name."""
    names = [folder.name]
    try:
        real = folder.resolve()
        names += [d.name for d in root.iterdir() if _is_link(d) and d.resolve() == real]
    except OSError:
        pass
    home = encode_cwd(str(Path.home())) + "-"
    mine = [n for n in names if n.startswith(home)]
    enc = encode_cwd(cwd) if cwd else ""
    if enc in mine or (enc in names and not mine):
        return enc
    if mine:
        return min(mine, key=len)
    return folder.name


def _first_mention(path: Path, needle: bytes, since: float):
    """``(timestamp, cwd)`` of the first line at or after ``since`` that
    mentions ``needle``; None when the file never does."""
    try:
        with open(path, "rb") as fh:
            for raw in fh:
                if needle not in raw:
                    continue
                try:
                    line = json.loads(raw)
                except ValueError:
                    continue
                ts = _ts(line)
                if ts is None or ts < since:
                    continue
                return ts, str(line.get("cwd") or "")
    except OSError:
        return None
    return None


def _session_cwd(path: Path) -> str:
    try:
        with open(path, "rb") as fh:
            for i, raw in enumerate(fh):
                if i > 50:
                    break
                if b'"cwd"' in raw:
                    try:
                        return str(json.loads(raw).get("cwd") or "")
                    except ValueError:
                        continue
    except OSError:
        pass
    return ""


def _title(root: Path, encoded: str, folder: Path, sid: str) -> str:
    for d in (root / encoded, folder):
        name = load_names_at(names_path(d)).get(sid)
        if isinstance(name, str) and name.strip():
            return name.strip()
    return ""


def find_session(rec: dict, root: Path | None = None) -> dict | None:
    """``{session_id, project, title}`` of the session that launched ``rec``,
    or None when it cannot be told."""
    root = root or claude_projects_dir()
    sid = str(rec.get("session_id") or "")
    folders = _project_dirs(root)
    if sid:
        for folder in folders:
            path = folder / f"{sid}.jsonl"
            if path.is_file():
                enc = _encoded_for(root, folder, _session_cwd(path))
                return {"session_id": sid, "project": enc, "title": _title(root, enc, folder, sid)}
        return None
    job_id = str(rec.get("id") or "")
    if not job_id:
        return None
    since = float(rec.get("registered_at") or 0) - _SLACK_S
    needle = job_id.encode("utf-8")
    best = None
    for folder in folders:
        try:
            files = list(folder.glob("*.jsonl"))
        except OSError:
            continue
        for path in files:
            try:
                if path.stat().st_mtime < since:
                    continue
            except OSError:
                continue
            hit = _first_mention(path, needle, since)
            if hit and (best is None or hit[0] < best[0]):
                best = (hit[0], hit[1], folder, path.stem)
    if best is None:
        return None
    _, cwd, folder, found = best
    enc = _encoded_for(root, folder, cwd)
    return {"session_id": found, "project": enc, "title": _title(root, enc, folder, found)}
