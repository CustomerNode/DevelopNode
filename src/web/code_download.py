"""One zip of this app's own code, built at the moment it is asked for.

The files are the ones git would publish from this repository: every tracked
file plus every new file the ignore rules do not cover.  ``.gitignore`` is the
one definition of what is not public, so local state, logs, databases and
private notes never enter the zip, and a file that exists only on this machine
because it is ignored stays here.

Nothing is cached: a download is the code as it is on disk when the request
arrives.  A symlink is skipped (its target can sit outside the repository), and
so is a path git still lists but the disk no longer has (a tracked file that
was removed and not committed yet).
"""

from __future__ import annotations

import os
import subprocess
import threading
import zipfile
from pathlib import Path

from .platform_utils import NO_WINDOW as _NO_WINDOW

TOP_FOLDER = "DevelopNode"
DOWNLOAD_NAME = "DevelopNode-code.zip"
LIST_TIMEOUT_S = 30
_COMPRESS_LEVEL = 6

# One build at a time: two taps in a row would otherwise read and compress the
# whole tree twice at once.
_build_lock = threading.Lock()


class CodeDownloadError(Exception):
    """The code could not be listed; ``str()`` is a sentence a person can read."""


def list_files(root) -> list[str]:
    """Repository-relative paths (forward slashes) of the code files, sorted.

    Raises ``CodeDownloadError`` when git cannot list them, so a caller never
    hands over an empty or partial zip as if it were the code.
    """
    root = Path(root)
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-c", "-o", "--exclude-standard", "-z"],
            capture_output=True, timeout=LIST_TIMEOUT_S, creationflags=_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError) as e:
        raise CodeDownloadError("Could not list the code files.") from e
    if out.returncode != 0:
        raise CodeDownloadError("Could not list the code files.")
    names = {n for n in out.stdout.decode("utf-8", "surrogateescape").split("\0") if n}
    files = sorted(n for n in names if _is_plain_file(root, n))
    if not files:
        raise CodeDownloadError("No code files were found.")
    return files


def _is_plain_file(root: Path, name: str) -> bool:
    """A regular file inside ``root`` that is not a symlink."""
    if name.startswith("/") or ".." in name.split("/"):
        return False
    path = root / name
    try:
        return path.is_file() and not path.is_symlink()
    except OSError:
        return False


def build_zip(root, out) -> dict:
    """Write the code under ``root`` into ``out`` (a writable binary file) as a
    zip whose single top folder is ``TOP_FOLDER``.  Returns ``{"files": n}``.

    A file that disappears or cannot be read between the listing and the write
    is left out: the zip is the code that could be read, never a failed build.
    """
    root = Path(root)
    with _build_lock:
        names = list_files(root)
        written = 0
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=_COMPRESS_LEVEL) as zf:
            for name in names:
                try:
                    zf.write(os.path.join(root, name), TOP_FOLDER + "/" + name)
                except OSError:
                    continue
                written += 1
    if not written:
        raise CodeDownloadError("No code files could be read.")
    return {"files": written}
