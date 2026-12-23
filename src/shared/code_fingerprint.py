"""The fingerprint of a folder's code: one hash over every file git would
publish from it.

Two things must agree on what "the same code" means: the publish gate, which
reuses a passing test run when the files are byte for byte the ones that run
passed on (``src/web/gate_reuse.py``), and a land from a private working copy,
whose evidence is only worth something if it names the code the checks ran on
(``src/shared/working_copy.py``).  Both use ``digest_of``, so a check that
passed on a fingerprint is a check that passed on those exact files, whoever
asks.

What is hashed: every tracked file plus every untracked file git does not
ignore, by path and content.  Ignored files (private notes, runtime data,
scratch pages) are never part of it.  File modes are not part of it.
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path

_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def listed_files(repo: Path) -> list[str]:
    """Every tracked file plus every untracked file git does not ignore,
    repo-relative with forward slashes, sorted; files that exist on disk."""
    repo = Path(repo)
    out: set[str] = set()
    for extra in ((), ("--others", "--exclude-standard")):
        r = subprocess.run(["git", "-C", str(repo), "ls-files", "-z", *extra],
                           capture_output=True, timeout=60, creationflags=_NO_WINDOW)
        if r.returncode != 0:
            raise RuntimeError("git ls-files failed: " + r.stderr.decode("utf-8", "replace").strip())
        for raw in r.stdout.split(b"\0"):
            if raw:
                out.add(raw.decode("utf-8", "surrogateescape"))
    return sorted(p for p in out if (repo / p).is_file())


_hash_cache: dict[str, tuple[tuple[int, int], str]] = {}


def file_hash(path: Path) -> str:
    st = path.stat()
    key = str(path)
    sig = (st.st_size, st.st_mtime_ns)
    hit = _hash_cache.get(key)
    if hit and hit[0] == sig:
        return hit[1]
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    digest = h.hexdigest()
    _hash_cache[key] = (sig, digest)
    return digest


def digest(repo: Path, rel_paths) -> str:
    """One hash over the given files of ``repo``, by path and content."""
    repo = Path(repo)
    h = hashlib.sha256()
    for rel in rel_paths:
        p = repo / rel
        if not p.is_file():
            continue
        h.update(rel.encode("utf-8", "surrogateescape"))
        h.update(b"\0")
        h.update(file_hash(p).encode())
        h.update(b"\n")
    return h.hexdigest()


def digest_of(repo: Path, skip=()) -> str:
    """The fingerprint of the code in ``repo`` as it stands on disk.  ``skip``
    names repo-relative paths left out (links into another checkout)."""
    skip = tuple(str(s).rstrip("/") for s in skip)
    files = [f for f in listed_files(repo)
             if not any(f == s or f.startswith(s + "/") for s in skip)]
    return digest(repo, files)
