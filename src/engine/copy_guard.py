"""Private working copies: a session may not write to the shared folder itself.

In a project with working copies switched on (``working_copy_projects`` in
the preferences), a session changes code in its own copy and only a land
writes to the shared folder (``src/shared/working_copy.py``).  A land is the
one writer that holds the lock, runs the checks on the integrated code and
compares the folder before and after; a direct write skips all three, so the
other sessions and the running app would see a change nothing checked.

What is refused: Edit, Write, MultiEdit and NotebookEdit on a file inside such
a project that git does not ignore.  Ignored files stay writable: notes,
scratch pages and runtime state are not code and never land.  A new file git
does not ignore is refused too: the fingerprint a land compares covers every
file git does not ignore, so one more file there makes a land in progress
build and check again.

A shell command is refused when its text shows it writing such a file: a
redirect, ``tee``, ``sed -i``, ``rm``, ``mv``, ``cp``, ``ln``, ``install``,
``find -delete``, or git changing the folder's files or branch.  A path is
read the way the shell would: given in full, or against the session's folder,
following each ``cd`` in the command.  What the text does not say is let
through: a path held in a variable, a write made inside a script, a shell left
in a subfolder by an earlier command.  The comparison a land makes after it
writes is what shows such a change.  This guard is the rule made hard to break
by accident, not a wall.

It fails open: an error here lets the call run.
"""
from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

NAME = "private working copies"

_FILE_TOOLS = {"Edit": "file_path", "Write": "file_path", "MultiEdit": "file_path",
               "NotebookEdit": "notebook_path"}
# Commands that write to their operands: which ones, and whether the target may be new.
_WRITES = {"rm": ("all", False), "rmdir": ("all", False), "unlink": ("all", False),
           "mv": ("all", True), "tee": ("all", True),
           "cp": ("last", True), "install": ("last", True), "ln": ("last", True)}
_WRAPPERS = ("sudo", "command", "env", "time", "nohup", "exec")
_REDIRECTS = (">", ">>", "&>", "&>>", ">|")
_GIT_CHANGES_FILES = ("apply", "checkout", "restore", "reset", "stash", "merge", "rebase", "pull",
                      "clean", "rm", "mv", "cherry-pick", "revert", "am", "switch")
_HEREDOC = re.compile(r"(?<!<)<<(?!<)-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")
_UNREADABLE = re.compile(r"[$`]")       # a variable or a substitution: its value is not in the text
_GLOB = re.compile(r"[*?\[]")
_MSYS_DRIVE = re.compile(r"^/([A-Za-z])(?=/|$)")   # Git Bash on Windows writes C:\ as /c
_TIMEOUT_S = 10


def _as_path(word: str) -> str:
    """A shell word as this system names the place: ``~`` expanded and, on
    Windows, Git Bash's ``/c/...`` read as ``C:/...`` (else ``/c`` would be a
    folder on the current drive)."""
    word = os.path.expanduser(word)
    if os.name == "nt":
        word = _MSYS_DRIVE.sub(lambda m: m.group(1).upper() + ":", word, count=1)
    return word


def _root_of(path: Path):
    """``(project root, repo-relative path)`` when ``path`` is a file git does
    not ignore inside a project with copies on, else None."""
    from shared import working_copy
    real = Path(os.path.realpath(path))
    root = working_copy.on_for(real)
    if root is None:
        return None
    try:
        rel = real.relative_to(Path(os.path.realpath(root))).as_posix()
    except ValueError:
        return None
    if not rel or rel == "." or rel.split("/", 1)[0] == ".git":
        return None
    r = subprocess.run(["git", "-C", str(root), "check-ignore", "-q", "--", rel],
                       capture_output=True, timeout=_TIMEOUT_S)
    if r.returncode == 0:          # ignored: private state, not code
        return None
    return root, rel


def _why(root: Path, rel: str = "") -> str:
    from shared import working_copy
    tool = f'"{sys.executable}" "{Path(working_copy.__file__).resolve()}"'
    what = f"{rel} is in" if rel else "That git command changes files in"
    return (f"{what} the shared folder of a project that uses private working copies, so a "
            f"session may not write there. Change code in your own copy: run {tool} mine --repo "
            f'"{root}" (it prints your copy\'s folder, and makes the copy the first time), then edit '
            f"the same path inside that folder and run your tests there. When the work is ready, "
            f'{tool} land --repo "{root}" --check "<a command that proves it>" runs the check on '
            "the shared folder's code plus yours and, if it passes, writes your changes in. "
            "Output that is not code goes to a temp folder or a folder git ignores.")


# ── reading a shell command ──────────────────────────────────────────────

def _without_here_documents(command: str) -> str:
    """The command with each here-document's body removed: a body is data."""
    kept, ends = [], []
    for line in command.split("\n"):
        if ends:
            if line.strip() == ends[0]:
                ends.pop(0)
            continue
        kept.append(line)
        ends = [m.group(2) for m in _HEREDOC.finditer(line)]
    return "\n".join(kept)


def _one_command_per_line(command: str) -> str:
    """A line break outside quotes ends a command, as ``;`` does."""
    out, quote, i = [], "", 0
    while i < len(command):
        ch = command[i]
        if ch == "\\" and quote != "'" and i + 1 < len(command):
            if command[i + 1] != "\n":           # a backslash at a line's end joins the lines
                out.append(command[i:i + 2])
            i += 2
            continue
        if quote:
            quote = "" if ch == quote else quote
        elif ch in "'\"":
            quote = ch
        out.append("\n; " if ch == "\n" and not quote else ch)
        i += 1
    return "".join(out)


def _resolve(word: str, here, new_ok: bool = False):
    """The full path a word names, or None when the text does not say.  A
    relative word counts only when it names something in the session's folder."""
    if not word or _UNREADABLE.search(word):
        return None
    word = _as_path(word)
    if os.path.isabs(word):
        return Path(word)
    if here is None:
        return None
    path = Path(os.path.normpath(os.path.join(here, word)))
    try:
        if path.exists() or ((new_ok or _GLOB.search(word)) and path.parent.is_dir()):
            return path
    except (OSError, ValueError):      # a word too long to be a file name, such as a script
        pass
    return None


def _git_writes(sub: str, args: list) -> bool:
    """Does this git subcommand change the folder's files or its branch?"""
    if sub not in _GIT_CHANGES_FILES:
        return False
    if sub == "stash":                 # these leave the folder's files as they are
        return not (args and args[0] in ("list", "show", "create", "store", "drop", "clear"))
    if sub == "restore":
        return not ("--staged" in args and "--worktree" not in args)
    if sub == "rm":
        return "--cached" not in args
    if sub == "reset":
        return any(a in ("--hard", "--merge", "--keep") for a in args)
    if sub == "clean":
        return not any(a == "--dry-run" or (a.startswith("-") and not a.startswith("--") and "n" in a)
                       for a in args)
    if sub == "apply":
        return not any(a in ("--check", "--stat", "--numstat", "--summary", "--cached") for a in args)
    return True


def _part_targets(part: list, here):
    """``(what one simple command writes to, the folder the shell is in after it)``."""
    targets, words, i = [], [], 0
    while i < len(part):                       # redirections first: they are not operands
        w = part[i]
        nxt = part[i + 1] if i + 1 < len(part) else ""
        if w in _REDIRECTS or w in ("<", "<<", "<<<", ">&", "<&", "<>"):
            if words and words[-1].isdigit():
                words.pop()                    # the descriptor number in ``2> file``
            if w in _REDIRECTS or (w == ">&" and nxt and not nxt.isdigit() and nxt != "-"):
                path = _resolve(nxt, here, new_ok=True)
                if path is not None:
                    targets.append(("file", path))
            i += 2
            continue
        words.append(w)
        i += 1
    while words and (words[0] in _WRAPPERS
                     or ("=" in words[0] and not words[0].startswith(("/", "-", ".")))):
        words = words[1:]
    if not words:
        return targets, here
    name, args = os.path.basename(words[0]), words[1:]
    operands = [a for a in args if not a.startswith("-")]
    if name in ("cd", "pushd"):
        if not operands:
            return targets, Path.home()
        word = _as_path(operands[0])
        if _UNREADABLE.search(word) or (here is None and not os.path.isabs(word)):
            return targets, None
        return targets, Path(os.path.normpath(os.path.join(here or "/", word)))
    if name == "popd":
        return targets, None
    if name == "git":
        folder, rest = here, list(args)
        while rest and rest[0].startswith("-"):
            if rest[0] == "-C" and len(rest) > 1:
                word = _as_path(rest[1])
                known = not _UNREADABLE.search(word) and (folder is not None or os.path.isabs(word))
                folder = Path(os.path.normpath(os.path.join(folder or "/", word))) if known else None
                rest = rest[2:]
            else:
                rest = rest[2:] if rest[0] == "-c" else rest[1:]
        if folder is not None and rest and _git_writes(rest[0], rest[1:]):
            targets.append(("git", folder))
        return targets, here
    if name == "sed" and any(a == "--in-place" or (a.startswith("-i") and not a.startswith("--")) for a in args):
        which, new_ok = "all", False
    elif name == "find" and "-delete" in args:
        which, new_ok = "all", False       # find's folders come before its first test
        operands = args[:next(n for n, a in enumerate(args) if a.startswith("-"))]
    elif name in _WRITES:
        which, new_ok = _WRITES[name]
    else:
        return targets, here
    for word in (operands[-1:] if which == "last" else operands):
        path = _resolve(word, here, new_ok=new_ok)
        if path is not None:
            targets.append(("file", path))
    return targets, here


def _shell_targets(command: str, cwd: str = "") -> list:
    """What the command's text shows it writing to: ``("file", path)`` for a
    file, ``("git", folder)`` for git changing a folder's files."""
    here = Path(cwd) if cwd else None
    try:
        lexer = shlex.shlex(_one_command_per_line(_without_here_documents(command)),
                            posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        words = list(lexer)
    except ValueError:                          # quotes that never close: not readable
        return []
    targets, part, stack = [], [], []
    for word in words + [";"]:
        if not word or word.strip(";|&()"):     # a word, an empty quoted one included
            part.append(word)
            continue
        found, here = _part_targets(part, here)
        targets += found
        part = []
        for ch in word:                         # a subshell's ``cd`` ends with it
            if ch == "(":
                stack.append(here)
            elif ch == ")" and stack:
                here = stack.pop()
    return targets


def decide(tool_name: str, tool_input, cwd: str = ""):
    """A reason to refuse this call, or None."""
    tool_input = tool_input if isinstance(tool_input, dict) else {}
    key = _FILE_TOOLS.get(str(tool_name))
    if key:
        raw = tool_input.get(key) or ""
        if not raw:
            return None
        path = Path(raw)
        if not path.is_absolute():
            path = Path(cwd or os.getcwd()) / path
        hit = _root_of(path)
        return _why(*hit) if hit else None
    if str(tool_name) == "Bash":
        command = tool_input.get("command")
        if not isinstance(command, str) or not command.strip():
            return None
        for kind, target in _shell_targets(command, cwd):
            if kind == "git":
                from shared import working_copy
                root = working_copy.on_for(target)
                if root is not None:
                    return _why(root)
                continue
            hit = _root_of(target)
            if hit:
                return _why(*hit)
    return None
