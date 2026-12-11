"""Sub-projects: one project shown under another in the project list.

A project is a sub-project of the nearest listed project whose folder
contains its own, so a folder made inside a project is that project's
sub-project with nothing to set up.  The person can change it: a move in the
picker saves a link (``_project_parents.json`` beside the project names, in
Claude's projects folder), and a saved link wins over the folders.  A link
never moves a folder: a session is tied to the folder it started in, so
moving one would cut the project off from its own sessions.

Two levels below a project, at most (``MAX_DEPTH``): a project, its
sub-projects, and theirs.  A project found deeper than that hangs off the
deepest ancestor that still fits, and a move that would push a project or
anything under it past that depth is refused.  The picker indents once per
level and a folded project shows one total for everything under it; past two
indents a name no longer fits on a phone.
"""

import json
import re

from .config import _CLAUDE_PROJECTS

_PARENTS_FILE = _CLAUDE_PROJECTS / "_project_parents.json"
_MAX_LINKS = 2000
# How many levels may sit under a top-level project.
MAX_DEPTH = 2
# The folder inside a project that holds the sub-projects made from the picker.
SUBPROJECTS_DIR = "subprojects"


def _norm(path: str) -> str:
    return (path or "").replace("\\", "/").rstrip("/").casefold()


def load_links() -> dict:
    """Saved links: ``{child: parent}``; ``""`` as the parent means "top
    level", which overrides a parent the folders would give."""
    try:
        data = json.loads(_PARENTS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}
    links = data.get("parents") if isinstance(data, dict) else None
    if not isinstance(links, dict):
        return {}
    return {k: v for k, v in links.items() if isinstance(k, str) and isinstance(v, str)}


def _save_links(links: dict) -> None:
    clean = dict(list(links.items())[:_MAX_LINKS])
    if clean:
        _PARENTS_FILE.write_text(json.dumps({"parents": clean}, indent=2), encoding="utf-8")
    else:
        try:
            _PARENTS_FILE.unlink()
        except FileNotFoundError:
            pass


def folder_parents(rows: list) -> dict:
    """``{child: parent}`` from the folders alone: the nearest listed project
    whose folder contains the child's."""
    paths = [(r.get("encoded"), _norm(r.get("display"))) for r in rows]
    out = {}
    for enc, path in paths:
        best = None
        for other, base in paths:
            if other != enc and base and path.startswith(base + "/"):
                if best is None or len(base) > len(best[1]):
                    best = (other, base)
        if best:
            out[enc] = best[0]
    return out


def parents(rows: list, links: dict | None = None) -> dict:
    """``{child: parent}`` as the picker shows it: saved links over the
    folders, every chain cut to one level, projects a friend phoned you about
    left out of it (that list is not the person's to arrange)."""
    links = load_links() if links is None else links
    known = {r.get("encoded") for r in rows}
    phoned = {r.get("encoded") for r in rows if r.get("phoned")}
    raw = folder_parents(rows)
    for child, parent in links.items():
        if child not in known:
            continue
        if parent and parent in known and parent != child:
            raw[child] = parent
        else:
            raw.pop(child, None)   # "" (top level), or a parent that is gone
    # A phoned project is neither a child nor a parent, so it never carries a
    # chain on to the project its folder happens to sit in.
    raw = {c: p for c, p in raw.items() if c not in phoned and p not in phoned}
    out = {}
    for child in raw:
        chain, seen = [raw[child]], {child}
        while chain[-1] in raw and chain[-1] not in seen:   # a loop in a hand-edited file ends here
            seen.add(chain[-1])
            chain.append(raw[chain[-1]])
        if chain[-1] in seen:
            continue
        # chain: parent, grandparent, ..., top.  Too deep: hang it off the
        # deepest ancestor that still leaves it within MAX_DEPTH.
        out[child] = chain[0] if len(chain) <= MAX_DEPTH else chain[-MAX_DEPTH]
    return out


def depth(tree: dict, encoded: str) -> int:
    """Levels above ``encoded`` in ``tree`` (0 for a top-level project)."""
    n, seen = 0, set()
    while encoded in tree and encoded not in seen:
        seen.add(encoded)
        encoded = tree[encoded]
        n += 1
    return n


def height(tree: dict, encoded: str) -> int:
    """Levels below ``encoded`` in ``tree`` (0 when nothing is under it)."""
    kids = [c for c, p in tree.items() if p == encoded]
    return 1 + max(height(tree, c) for c in kids) if kids else 0


def under(tree: dict, encoded: str) -> set:
    """Every project below ``encoded`` in ``tree``."""
    out, todo = set(), [encoded]
    while todo:
        cur = todo.pop()
        for c, p in tree.items():
            if p == cur and c not in out:
                out.add(c)
                todo.append(c)
    return out


def apply(rows: list, links: dict | None = None) -> list:
    """``rows`` with ``parent`` set on each sub-project and every sub-project
    placed right after its parent, the given order otherwise kept."""
    tree = parents(rows, links)
    kids = {}
    for r in rows:
        r.pop("parent", None)
        p = tree.get(r.get("encoded"))
        if p:
            r["parent"] = p
            kids.setdefault(p, []).append(r)
    out = []

    def place(r):
        out.append(r)
        for k in kids.get(r.get("encoded"), []):
            place(k)

    for r in rows:
        if "parent" not in r:
            place(r)
    return out


def set_parent(rows: list, child: str, parent: str) -> str:
    """Move ``child`` under ``parent`` (``""``: back to the top level) and
    save it.  Returns ``""`` on success, else why it was refused."""
    known = {r.get("encoded"): r for r in rows}
    if child not in known:
        return "Project not found"
    if known[child].get("phoned"):
        return "A project a friend phoned you about stays where it is"
    tree = parents(rows)
    if parent:
        if parent not in known:
            return "Project not found"
        if parent == child:
            return "A project cannot go into itself"
        if known[parent].get("phoned"):
            return "A project a friend phoned you about takes no sub-projects"
        if parent in under(tree, child):
            return "A project cannot go into its own sub-project"
        if depth(tree, parent) >= MAX_DEPTH:
            return "Sub-projects go two levels deep"
        if depth(tree, parent) + 1 + height(tree, child) > MAX_DEPTH:
            return "Too deep with its sub-projects: move some out first"
    links = {k: v for k, v in load_links().items() if k in known}
    links[child] = parent
    # A link that only repeats what the folders say is not kept.
    if folder_parents(rows).get(child, "") == parent:
        links.pop(child, None)
    _save_links(links)
    return ""


def forget(encoded: str) -> None:
    """Drop every saved link of a project that is being deleted."""
    links = load_links()
    kept = {k: v for k, v in links.items() if encoded not in (k, v)}
    if kept != links:
        _save_links(kept)


def clean_name(name: str) -> str:
    """A sub-project's folder name from what the person typed: one folder,
    never a path.  ``""`` when nothing usable is left."""
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", name or "")
    name = re.sub(r"\s+", " ", name).strip(" .")
    return name[:80].strip(" .")
