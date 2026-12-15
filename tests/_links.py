"""A second name for a folder, on every system the suite runs on.

Windows refuses a symbolic link to an account without the privilege
(WinError 1314), but lets any account make a folder junction, which is also
how a folder gets a second name there in practice.
"""

from __future__ import annotations

import os
from pathlib import Path


def link_folder(link: Path, target: Path) -> None:
    """Make ``link`` another name for the existing folder ``target``."""
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)
