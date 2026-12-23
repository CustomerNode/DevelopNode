"""
Project picker routes -- list, switch, rename, delete, add, find, chat, new-session.
"""

import os
import re
import shutil
import sys
import uuid as uuid_mod
from pathlib import Path

from flask import Blueprint, current_app, jsonify, request

from ..mobile_auth import local_only  # renames files on this computer

from shared.paths import long_path

from ..platform_utils import native_folder_picker, default_project_roots

from ..config import (
    _CLAUDE_PROJECTS,
    _SYSTEM_UTILITY_CWD,
    _decode_project,
    _encode_cwd,
    transcript_elsewhere,
    _save_name,
    _sessions_dir,
    get_active_project,
    get_shared_project,
    set_active_project,
    _load_project_names,
    _save_project_names,
)

bp = Blueprint('project_api', __name__)


@bp.route("/api/repo-project")
def api_repo_project():
    """The VibeNode repo itself, as a project: its path and encoded id.

    The Publish gate's "Fix errors" / "Fix with AI" sessions work on THIS
    repo's tests and scan results, so they must be created in this repo's
    project no matter which project the browser happens to be showing.
    ``registered`` says whether the repo already appears in the project list,
    so the client knows it can switch to it.
    """
    from ..config import _VIBENODE_DIR
    root = str(_VIBENODE_DIR)
    encoded = _encode_cwd(root)
    own = _CLAUDE_PROJECTS / encoded
    home = None if encoded in _load_project_names() else _clone_project(root, encoded)
    if home:
        # Another copy of this repository is the person's project: the session
        # is listed there (it starts in that folder) and works on ``root``.
        project, cwd = home
        return jsonify({"ok": True, "root": root, "project": project, "cwd": cwd,
                        "registered": True})
    return jsonify({
        "ok": True,
        "root": root,
        "project": encoded,
        "cwd": root,
        "registered": own.is_dir(),
    })


def _origin_url(folder: str) -> str:
    """The ``origin`` remote of the git repository at ``folder``, or ''.
    Read from ``.git/config`` directly: no git process per project."""
    try:
        text = (Path(folder) / ".git" / "config").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    m = re.search(r'\[remote "origin"\][^\[]*?\burl\s*=\s*(\S+)', text)
    return m.group(1).strip() if m else ""


def _clone_project(root: str, own: str):
    """``(encoded, folder)`` of a listed project that is another copy of the
    repository at ``root``, or None.

    The CLI files a session under the folder it starts in, so a session
    started in a folder with no project adds a project to the list.  When the
    running copy has no project of its own but another copy of the same
    repository does (or the same folder under another name, through a link),
    that project is where the app's own sessions go.  A named project wins over
    an unnamed one, then the same folder, then the one with most sessions."""
    origin = _origin_url(root)
    if not _CLAUDE_PROJECTS.is_dir():
        return None
    names = _load_project_names()
    best = None
    for d in _CLAUDE_PROJECTS.iterdir():
        if d.name == own or not d.is_dir():
            continue
        folder = _decode_project(d.name)
        if not folder or not Path(folder).is_dir():
            continue
        same = Path(folder).resolve() == Path(root).resolve()   # one folder, two names
        if not same and (not origin or _origin_url(folder) != origin):
            continue
        count = sum(1 for _ in d.glob("*.jsonl"))
        if not count and d.name not in names:
            continue
        rank = (d.name in names, same, count)
        if best is None or rank > best[0]:
            best = (rank, d.name, folder)
    return (best[1], best[2]) if best else None


# Written into a project's folder under ~/.claude/projects when the person adds
# it here (Add project, New sub-project).  The CLI makes such a folder wherever
# any Claude program runs, even a probe with persistence off, so a folder with
# no session is listed only when the person added it, named it or placed it.
ADDED_MARK = "_added_by_person.json"


def _mark_added(encoded):
    import json as _json
    import time as _time
    target = _CLAUDE_PROJECTS / encoded
    long_path(target).mkdir(parents=True, exist_ok=True)
    long_path(target / ADDED_MARK).write_text(_json.dumps({"added": _time.time()}), encoding="utf-8")


def _person_added(d, names):
    if d.name in names or long_path(d / ADDED_MARK).is_file():
        return True
    from ..project_tree import load_links
    try:
        return d.name in load_links()
    except Exception:
        return False


def _temp_dir():
    import tempfile
    return tempfile.gettempdir()


def _in_temp(encoded, display):
    """Whether a project's folder is inside the system temp folder.  Checked
    on the encoded name too, because decoding a name with dashes is lossy."""
    temp = _temp_dir()
    enc = _encode_cwd(temp)
    if encoded == enc or encoded.startswith(enc + "-"):
        return True
    norm = temp.replace("\\", "/").rstrip("/").lower()
    shown = display.replace("\\", "/").lower()
    return shown == norm or shown.startswith(norm + "/")


@bp.route("/api/projects")
def api_projects():
    # Show all projects under the user's home directory on every platform.
    filter_base = str(Path.home()).replace("\\", "/").lower()
    # Utility sessions (title gen, AI planner) live here — never show as a user project.
    system_utility_norm = _SYSTEM_UTILITY_CWD.replace("\\", "/").lower()
    system_utility_encoded = _encode_cwd(_SYSTEM_UTILITY_CWD)
    active_project = get_active_project()
    project_names = _load_project_names()
    results = []
    if not _CLAUDE_PROJECTS.is_dir():
        return jsonify(results)
    for d in sorted(_CLAUDE_PROJECTS.iterdir()):
        if not d.is_dir() or d.name.startswith("subagents"):
            continue
        if d.name == system_utility_encoded:
            continue
        display = _decode_project(d.name)
        if display.replace("\\", "/").lower() == system_utility_norm:
            continue
        # Only show projects that live under the platform-appropriate base
        if not display.replace("\\", "/").lower().startswith(filter_base + "/"):
            continue
        from shared.paths import is_sync_conflict_copy
        count = sum(1 for f in d.glob("*.jsonl") if not is_sync_conflict_copy(f.name))
        # A project with no session whose folder does not exist is a stub the
        # CLI or this app left behind (e.g. "<project>.<hash>", holding only
        # a connector-downloads folder and bookkeeping files): never shown.
        # A real project just added has its folder on disk, so it still shows.
        if count == 0 and not Path(display).is_dir():
            continue
        # A project with no session in the temp folder is what a test run of
        # Claude leaves behind (the CLI makes a project folder wherever it
        # runs, even with persistence off): never shown.
        if count == 0 and _in_temp(d.name, display):
            continue
        # A project with no session the person never added is a folder some
        # Claude program run left behind: never shown.
        if count == 0 and not _person_added(d, project_names):
            continue
        results.append({
            "encoded": d.name,
            "display": display,
            "custom_name": project_names.get(d.name, ""),
            "session_count": count,
            "active": d.name == active_project,
        })
    # Friends who phoned you (src/web/orgs/mirror.py) come first.
    from ..orgs import mirror
    from ..project_order import sort_projects
    pre = mirror.project_prefix()
    # A phoned project with no session left is never shown.
    results = [r for r in results if not (r["encoded"].startswith(pre) and r["session_count"] == 0)]
    from ..project_descriptions import load as _descriptions
    described = _descriptions()
    for r in results:
        if r["encoded"].startswith(pre):
            r["phoned"] = True
        # What the person works on there, for the hover (src/web/project_descriptions.py).
        d = described.get(r["encoded"])
        if d and d.get("text"):
            r["description"] = d["text"]
            r["description_by"] = d.get("by", "auto")
    # By name, or in the order the person dragged them (src/web/project_order.py);
    # each sub-project right after its parent (src/web/project_tree.py).
    from ..project_tree import apply as with_sub_projects
    return jsonify(with_sub_projects(sort_projects(results)))


def _listed_projects():
    """The rows ``/api/projects`` returns now."""
    return api_projects().get_json() or []


@bp.route("/api/project-parent", methods=["POST"])
def api_project_parent():
    """Move a project under another, or back to the top level:
    ``{"encoded": <project>, "parent": <project> | ""}`` (src/web/project_tree.py).
    Saves a link; no folder is moved."""
    from .. import project_tree
    data = request.get_json(silent=True) or {}
    child, parent = data.get("encoded"), data.get("parent", "")
    if not isinstance(child, str) or not child.strip() or not isinstance(parent, str):
        return jsonify({"ok": False, "error": "Missing project"}), 400
    why = project_tree.set_parent(_listed_projects(), child.strip(), parent.strip())
    if why:
        return jsonify({"ok": False, "error": why}), 409
    return jsonify({"ok": True, "projects": _listed_projects()})


@bp.route("/api/sub-project", methods=["POST"])
def api_sub_project():
    """Create a sub-project: ``{"parent": <project>, "name": <name>}`` makes
    ``<parent folder>/subprojects/<name>`` and lists it.  Being inside the
    parent's folder is what makes it that project's sub-project."""
    from .. import project_tree
    data = request.get_json(silent=True) or {}
    parent = data.get("parent") if isinstance(data.get("parent"), str) else ""
    name = project_tree.clean_name(data.get("name") if isinstance(data.get("name"), str) else "")
    listed = _listed_projects()
    rows = {r["encoded"]: r for r in listed}
    row = rows.get(parent.strip())
    if not row:
        return jsonify({"ok": False, "error": "Project not found"}), 404
    if not name:
        return jsonify({"ok": False, "error": "Give the sub-project a name"}), 400
    tree = {r["encoded"]: r["parent"] for r in listed if r.get("parent")}
    if row.get("phoned") or project_tree.depth(tree, row["encoded"]) >= project_tree.MAX_DEPTH:
        return jsonify({"ok": False, "error": "Sub-projects go two levels deep"}), 409
    base = Path(row["display"])
    if not base.is_dir():
        return jsonify({"ok": False, "error": "The project's folder is missing"}), 409
    path = base / project_tree.SUBPROJECTS_DIR / name
    encoded = _encode_cwd(str(path))
    if path.exists() or (_CLAUDE_PROJECTS / encoded).is_dir():
        return jsonify({"ok": False, "error": "A sub-project with that name already exists"}), 409
    path.mkdir(parents=True)
    _mark_added(encoded)
    # The list shows the name the person typed, not the folder's path
    # ("subprojects/<name>"), so save it as the project's name.
    names = _load_project_names()
    names[encoded] = name
    _save_project_names(names)
    return jsonify({"ok": True, "encoded": encoded, "path": str(path), "projects": _listed_projects()})


@bp.route("/api/project-order", methods=["POST"])
def api_project_order():
    """Save the project list's order: ``{"order": [<encoded>, ...]}``, first
    on top.  An empty list goes back to sorting by name."""
    from ..project_order import save_order
    order = (request.get_json(silent=True) or {}).get("order")
    if not isinstance(order, list):
        return jsonify({"ok": False, "error": "order must be a list"}), 400
    # Other tabs and devices refetch the list each time the picker opens.
    return jsonify({"ok": True, "order": save_order(order)})


@bp.route("/api/project-status")
def api_project_status():
    """Needs you / Working / Standby counts for the projects named in
    ``?projects=<encoded>,<encoded>`` (src/web/project_status.py).  The picker
    asks for this after drawing its rows: the first call reads every
    transcript of those projects once."""
    from ..project_status import project_counts
    from ..session_awareness import _get_all_states_cached
    wanted = [p for p in (request.args.get("projects") or "").split(",") if p]
    # ?detail=1 (the Home screen's preview): also the sessions in each group,
    # the newest activity and a 7-day count (project_status.project_counts).
    detail = request.args.get("detail") == "1"
    sm = getattr(current_app, "session_manager", None)
    try:
        states = (sm.get_all_states() if current_app.testing else _get_all_states_cached(sm)) if sm else []
    except Exception:
        states = []
    states = [s for s in (states or []) if isinstance(s, dict)
              and s.get("session_type") not in ("planner", "title")
              and not str(s.get("session_id", "")).startswith("_")]
    out = {}
    for enc in wanted[:200]:
        d = _CLAUDE_PROJECTS / enc
        if "/" in enc or "\\" in enc or enc in (".", "..") or not d.is_dir():
            continue
        # A session the engine holds without a folder (a resume whose
        # transcript names no folder of this machine) belongs to the project
        # its transcript lives in: without this its live state was missed and
        # a working session counted as Needs you.
        mine = [s for s in states
                if ((_encode_cwd(s["cwd"]).lower() == enc.lower()) if s.get("cwd")
                    else (d / f"{s.get('session_id', '')}.jsonl").is_file())
                and not transcript_elsewhere(s.get("session_id", ""), enc)]
        try:
            out[enc] = project_counts(enc, mine, d, detail=detail)
        except Exception:
            continue
    return jsonify(out)


@bp.route("/api/set-project", methods=["POST"])
def api_set_project():
    encoded = (request.get_json() or {}).get("project", "").strip()
    target = _CLAUDE_PROJECTS / encoded
    if not target.is_dir():
        return jsonify({"error": "Not found"}), 404
    set_active_project(encoded)
    return jsonify({"ok": True, "project": encoded, "display": _decode_project(encoded)})


@bp.route("/api/rename-project", methods=["POST"])
def api_rename_project():
    data = request.get_json() or {}
    encoded = data.get("encoded", "").strip()
    name = data.get("name", "").strip()
    if not encoded:
        return jsonify({"ok": False, "error": "Missing project"}), 400
    names = _load_project_names()
    if name:
        names[encoded] = name
    else:
        names.pop(encoded, None)
    _save_project_names(names)
    return jsonify({"ok": True})


@bp.route("/api/project-description", methods=["POST"])
def api_project_description():
    """The person's own one-line description of a project:
    ``{"encoded": <project>, "text": <line>}``.  It is never replaced by the
    written one; an empty ``text`` hands the project back to the writer,
    which writes a fresh line within a minute (src/web/project_descriptions.py)."""
    from .. import project_descriptions
    data = request.get_json(silent=True) or {}
    encoded, text = data.get("encoded"), data.get("text", "")
    if not isinstance(encoded, str) or not encoded.strip() or not isinstance(text, str):
        return jsonify({"ok": False, "error": "Missing project"}), 400
    encoded = encoded.strip()
    if "/" in encoded or "\\" in encoded or encoded in (".", "..") or not (_CLAUDE_PROJECTS / encoded).is_dir():
        return jsonify({"ok": False, "error": "Project not found"}), 404
    rec = project_descriptions.set_by_person(encoded, text)
    return jsonify({"ok": True, "description": rec.get("text", ""), "by": rec.get("by", "")})


@bp.route("/api/project-description/suggest", methods=["POST"])
def api_project_description_suggest():
    """Help me write it: ``{"encoded", "ask", "current", "name", "turns"}``
    (``turns``: the conversation so far, ``[{"ask", "suggestions"}]``; an
    older page sends ``previous`` instead) gives a line worded to the
    person's request: up to three takes in ``suggestions``, the first also
    as ``suggestion``; nothing is saved."""
    from .. import project_descriptions
    data = request.get_json(silent=True) or {}
    encoded = data.get("encoded")
    if not isinstance(encoded, str) or not encoded.strip():
        return jsonify({"ok": False, "error": "Missing project"}), 400
    encoded = encoded.strip()
    if "/" in encoded or "\\" in encoded or encoded in (".", "..") or not (_CLAUDE_PROJECTS / encoded).is_dir():
        return jsonify({"ok": False, "error": "Project not found"}), 404
    text = lambda k: data.get(k) if isinstance(data.get(k), str) else ""
    try:
        turns = data.get("turns") if isinstance(data.get("turns"), list) else None
        lines = project_descriptions.suggest_lines(encoded, text("ask"), current=text("current"),
                                                   previous=text("previous"), shown_name=text("name")[:80], turns=turns)
    except Exception:
        lines = []
    if not lines:
        return jsonify({"ok": False, "error": "No suggestion came back. Try again or word it differently."}), 502
    return jsonify({"ok": True, "suggestion": lines[0], "suggestions": lines})


@bp.route("/api/rebrand")
def api_rebrand_status():
    """What on this computer still shows the old name (src/web/rebrand.py),
    and whether the one-time rename notice should show."""
    from .. import rebrand
    return jsonify(rebrand.status())


@bp.route("/api/rebrand/apply", methods=["POST"])
@local_only
def api_rebrand_apply():
    """Rename this computer's shortcuts, icons and the project's name."""
    from .. import rebrand
    return jsonify(rebrand.apply())


@bp.route("/api/rebrand/later", methods=["POST"])
def api_rebrand_later():
    from .. import rebrand
    return jsonify({"ok": True, **rebrand.later()})


@bp.route("/api/delete-project", methods=["POST"])
def api_delete_project():
    data = request.get_json() or {}
    encoded = data.get("encoded", "").strip()
    target = _CLAUDE_PROJECTS / encoded
    if not target.is_dir():
        return jsonify({"ok": False, "error": "Project not found"}), 404
    try:
        shutil.rmtree(target)
    except Exception as e:
        return jsonify({"ok": False, "error": "Could not delete: " + str(e)}), 500
    # If we deleted the project every page shares, reset it (the shared value
    # itself: the page that asked may name another project as its own).
    if get_shared_project() == encoded:
        set_active_project("")
    # Clean up project name
    names = _load_project_names()
    names.pop(encoded, None)
    _save_project_names(names)
    from ..project_tree import forget
    forget(encoded)
    return jsonify({"ok": True})


@bp.route("/api/add-project", methods=["POST"])
def api_add_project():
    """Add a project via browse (folder picker), path, or create new."""
    data = request.get_json() or {}
    mode = data.get("mode", "browse")

    if mode == "browse":
        chosen, err = native_folder_picker()
        if err == "cancelled" or (err is None and chosen is None):
            return jsonify({"ok": False, "cancelled": True})
        if err:
            # "No folder picker available" is a client env issue, not a server error
            status = 400 if "No folder picker" in err else 500
            return jsonify({"ok": False, "error": err}), status
        path = chosen

    elif mode == "path":
        path = data.get("path", "").strip()
        if not path or not Path(path).is_dir():
            return jsonify({"ok": False, "error": "Invalid path"}), 400

    elif mode == "create":
        name = data.get("name", "").strip()
        if not name:
            return jsonify({"ok": False, "error": "No name provided"}), 400
        if sys.platform == "linux":
            path = str(Path.home() / name)
        else:
            path = str(Path.home() / "Documents" / name)
        Path(path).mkdir(parents=True, exist_ok=True)

    else:
        return jsonify({"ok": False, "error": "Unknown mode"}), 400

    encoded = _encode_cwd(path)
    _mark_added(encoded)
    if mode == "create":
        # Keep the name the user typed as the project's name. Without it the
        # list falls back to the last two folders of the path, so a project
        # created in the home folder read "<user>/<name>".
        names = _load_project_names()
        if not names.get(encoded):
            names[encoded] = name
            _save_project_names(names)
    return jsonify({"ok": True, "encoded": encoded, "path": path})


@bp.route("/api/find-projects")
def api_find_projects():
    """Scan common directories for code projects not yet registered."""
    existing = {d.name for d in _CLAUDE_PROJECTS.iterdir() if d.is_dir()} if _CLAUDE_PROJECTS.is_dir() else set()
    indicators = [".git", "package.json", "Cargo.toml", "go.mod", "pyproject.toml",
                  "requirements.txt", "pom.xml", "build.gradle", "Makefile",
                  ".sln", ".csproj", "CMakeLists.txt", "Gemfile", "composer.json"]
    scan_roots = default_project_roots()
    found = []
    seen_paths = set()
    for root in scan_roots:
        if not root.is_dir():
            continue
        try:
            for child in sorted(root.iterdir()):
                if not child.is_dir() or child.name.startswith("."):
                    continue
                encoded = _encode_cwd(str(child))
                if encoded in existing or str(child) in seen_paths:
                    continue
                # Check for code project indicators
                detected = []
                for ind in indicators:
                    if (child / ind).exists():
                        detected.append(ind)
                if detected:
                    proj_type = detected[0].replace(".", "").replace("_", " ").title()
                    if ".git" in detected:
                        proj_type = "Git repo"
                    found.append({
                        "path": str(child),
                        "name": child.name,
                        "encoded": encoded,
                        "type": proj_type,
                        "indicators": detected,
                    })
                    seen_paths.add(str(child))
        except PermissionError:
            continue
    return jsonify({"projects": found})


@bp.route("/api/project-chat", methods=["POST"])
def api_project_chat():
    """AI-assisted project finder. Searches filesystem based on user description."""
    data = request.get_json() or {}
    user_msg = data.get("message", "").strip().lower()
    if not user_msg:
        return jsonify({"content": "Tell me what kind of project you're looking for.", "suggestions": []})

    # Search for projects matching the description
    search_roots = default_project_roots() + [Path.home()]
    indicators = {
        ".git": "Git",
        "package.json": "Node.js",
        "pyproject.toml": "Python",
        "requirements.txt": "Python",
        "Cargo.toml": "Rust",
        "go.mod": "Go",
        "pom.xml": "Java/Maven",
        "build.gradle": "Java/Gradle",
        ".sln": ".NET",
        "Gemfile": "Ruby",
        "composer.json": "PHP",
        "CMakeLists.txt": "C/C++",
    }
    # Keywords to match against directory names
    keywords = [w for w in re.split(r'\W+', user_msg) if len(w) > 2]

    existing = {d.name for d in _CLAUDE_PROJECTS.iterdir() if d.is_dir()} if _CLAUDE_PROJECTS.is_dir() else set()
    matches = []
    max_depth = 2
    # Home holds the default roots (Documents, ...): a folder already reached
    # through one of them is neither listed nor scanned a second time.
    visited: set = set()

    def _scan(root, depth=0):
        if depth > max_depth or len(matches) >= 15:
            return
        try:
            for child in sorted(root.iterdir()):
                if not child.is_dir() or child.name.startswith(".") or child.name in ("node_modules", "__pycache__", ".git", "venv", ".venv"):
                    continue
                key = os.path.realpath(child)
                if key in visited:
                    continue
                visited.add(key)
                name_lower = child.name.lower()
                # Check if directory name matches any keyword
                name_match = any(kw in name_lower for kw in keywords)
                # Check for project indicators
                detected = [ind for ind, label in indicators.items() if (child / ind).exists()]
                encoded = _encode_cwd(str(child))

                if (name_match or detected) and encoded not in existing:
                    tech = ", ".join(indicators[d] for d in detected if d in indicators) or "Folder"
                    score = (2 if name_match else 0) + len(detected)
                    matches.append({"path": str(child), "name": child.name, "type": tech, "encoded": encoded, "score": score})

                if depth < max_depth:
                    _scan(child, depth + 1)
        except PermissionError:
            pass

    for root in search_roots:
        if root.is_dir():
            _scan(root)

    matches.sort(key=lambda x: x["score"], reverse=True)
    matches = matches[:10]

    if matches:
        lines = ["I found these projects that might match:\n"]
        for i, m in enumerate(matches):
            lines.append(f"**{m['name']}** ({m['type']})")
            lines.append(f"`{m['path']}`\n")
        content = "\n".join(lines) + "\nClick a suggestion below to add one, or describe more specifically what you're looking for."
        suggestions = [m["name"] + " \u2014 Add" for m in matches[:5]]
    else:
        content = "I couldn't find any projects matching that description. Try different keywords, or use **Browse** to pick a folder manually."
        suggestions = ["Browse for folder"]

    return jsonify({
        "content": content,
        "suggestions": suggestions,
        "matches": matches,
    })


@bp.route("/api/new-session", methods=["POST"])
def api_new_session():
    """Launch a Claude SDK session. If resume_id is provided, resume that session."""
    try:
        data = request.get_json() or {}
        name = (data.get("name") or "").strip()
        resume_id = (data.get("resume_id") or "").strip()
        if resume_id:
            from ..orgs import mirror
            if mirror.is_mirror(resume_id):
                return jsonify({"error": "This session belongs to the friend who phoned you; reply in it instead."}), 409
        # The prompt is passed through exactly: AI Compare may be comparing
        # prompts that differ only in spacing. Only a prompt that
        # is all whitespace counts as no prompt.
        prompt = data.get("prompt") or ""
        if not isinstance(prompt, str) or not prompt.strip():
            prompt = ""
        # Optional model for a NEW session (an A/B test runs each variant on
        # its own model).  A model id is short and plain; anything else is
        # refused rather than handed to the CLI as an argument.
        model = (data.get("model") or "").strip() or None
        if model and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._\-\[\]]{0,63}", model):
            return jsonify({"error": "Invalid model"}), 400
        # Optional, for AI Compare and Controlled A/B Test:
        #  - ``cwd``: an existing absolute folder the NEW session runs in (an
        #    experiment's isolated copy of the code). Its project is the folder's
        #    own, so its transcript lives there, not in the active project.
        #  - ``permission_mode``: only "plan" (read-only: the CLI refuses edits
        #    and commands) or "default". Anything else is refused, so this can
        #    never be used to loosen VibeNode's permission policy.
        # The reply's ``applied`` says what was used, so a caller can refuse to
        # call a run read-only or isolated when this server did not apply it.
        req_cwd = (data.get("cwd") or "").strip()
        perm = (data.get("permission_mode") or "").strip() or None
        if perm and perm not in ("plan", "default"):
            return jsonify({"error": "Invalid permission_mode (plan or default)"}), 400
        # Optional, for experiment arms: set the NEW session's Freeform switch
        # (captured once, fixed for its life).  Only a real boolean is accepted;
        # absent means the configured default.  It never applies to a resume.
        freeform = data.get("freeform") if "freeform" in data else None
        if "freeform" in data and not isinstance(freeform, bool):
            return jsonify({"error": "freeform must be true or false"}), 400
        if freeform is not None and resume_id:
            return jsonify({"error": "freeform applies to a new session only"}), 400
        if req_cwd:
            if resume_id:
                return jsonify({"error": "cwd applies to a new session only"}), 400
            cp = Path(req_cwd)
            if not cp.is_absolute() or not cp.is_dir():
                return jsonify({"error": "cwd must be an existing absolute folder"}), 400
            req_cwd = str(cp.resolve())
        active_project = get_active_project()

        # Find the actual project directory
        proj_dir = str(Path.home())
        if active_project:
            decoded = _decode_project(active_project)
            if Path(decoded).is_dir():
                proj_dir = decoded
            else:
                for scan_root in default_project_roots():
                    found = False
                    for p in scan_root.iterdir():
                        if not p.is_dir():
                            continue
                        enc = _encode_cwd(str(p))
                        if enc == active_project:
                            proj_dir = str(p)
                            found = True
                            break
                        for sub in p.iterdir():
                            if not sub.is_dir():
                                continue
                            enc2 = _encode_cwd(str(sub))
                            if enc2 == active_project:
                                proj_dir = str(sub)
                                found = True
                                break
                        if found:
                            break
                    if found:
                        break

        if not Path(proj_dir).is_dir():
            return jsonify({"error": f"Project directory not found: {proj_dir}"}), 400

        sm = current_app.session_manager

        if resume_id:
            # Resume existing session via SDK
            result = sm.start_session(
                session_id=resume_id,
                prompt=prompt,
                cwd=proj_dir,
                name=name,
                resume=True,
            )
            if result.get("ok"):
                return jsonify({"ok": True, "new_id": resume_id})
            return jsonify({"error": result.get("error", "Failed to resume")}), 500

        # New session: generate a new UUID
        new_id = str(uuid_mod.uuid4())

        session_project = active_project
        if req_cwd:
            from .. import config as _cfg
            proj_dir = req_cwd
            session_project = _encode_cwd(req_cwd)
            (Path(_cfg._CLAUDE_PROJECTS) / session_project).mkdir(parents=True, exist_ok=True)

        # Create the .jsonl so it shows in our session list
        jsonl_path = _sessions_dir(project=session_project) / f"{new_id}.jsonl"
        if not jsonl_path.exists():
            jsonl_path.write_text("", encoding="utf-8")

        # Write the user-provided name if given
        if name:
            _save_name(new_id, name, project=session_project)

        # Start SDK session
        start_kwargs = dict(
            session_id=new_id,
            prompt=prompt,
            cwd=proj_dir,
            name=name,
            resume=False,
            model=model,
        )
        if perm:
            start_kwargs["permission_mode"] = perm
        if freeform is not None:
            start_kwargs["freeform"] = freeform
        result = sm.start_session(**start_kwargs)

        if result.get("ok"):
            applied = {"cwd": proj_dir, "project": session_project,
                       "permission_mode": perm or "", "model": model or ""}
            # What the engine captured; absent when it predates the field, so
            # an arm that needs it is refused rather than assumed.
            if isinstance(result.get("freeform"), bool):
                applied["freeform"] = result["freeform"]
            return jsonify({"ok": True, "new_id": new_id, "applied": applied})
        return jsonify({"error": result.get("error", "Failed to start session")}), 500

    except Exception as e:
        return jsonify({"error": str(e)}), 500
