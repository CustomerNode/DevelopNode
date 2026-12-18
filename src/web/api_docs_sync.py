"""Add the API-docs entries that routes are missing.

``tests/test_api_docs_coverage.py`` fails Publish when a route, or one of its
methods, has no entry in ``docs/api/openapi.yaml``.  The session that added the
route is the one that knows what it does, but the miss was only reported at
Publish, to whoever pressed the button.  This writes the missing entries at the
moment the route is added:

    cd src && python -m web.api_docs_sync            # list what is missing
    cd src && python -m web.api_docs_sync --write    # add the entries

Each entry is built from the route itself: the path and its parameters, the
method, the first line of the view function's docstring as the summary, and
the tag of the documented path that shares the longest prefix with it.  The
wording is a starting point the author can sharpen; it is never a placeholder.

The file is edited as text, never re-serialised: its comments, order and
hand-written descriptions stay exactly as they are.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SPEC = ROOT / "docs" / "api" / "openapi.yaml"
_AUTO = frozenset({"HEAD", "OPTIONS"})
_VERBS = ("get", "post", "put", "delete", "patch")
# Routes the coverage test leaves out on purpose.
_IGNORED = frozenset({"/static/<path:filename>", "/api/docs/<path:filename>"})
_PARAM = re.compile(r"<([^>]+)>")
_PATH_LINE = re.compile(r"^  (/\S*):\s*$")


def to_openapi(rule: str) -> str:
    """``/a/<int:n>`` as the docs write it: ``/a/{int:n}`` (converter kept)."""
    return _PARAM.sub(lambda m: "{" + m.group(1) + "}", rule)


def _routes(app) -> dict:
    """``{rule: {"methods": set, "view": function}}`` for every real route."""
    out = {}
    for r in app.url_map.iter_rules():
        if r.endpoint == "static" or r.rule in _IGNORED:
            continue
        rec = out.setdefault(r.rule, {"methods": set(), "view": None, "endpoint": r.endpoint})
        rec["methods"] |= {m for m in r.methods if m not in _AUTO}
        rec["view"] = rec["view"] or app.view_functions.get(r.endpoint)
    return out


def documented(spec_text: str) -> dict:
    """``{openapi path: set of UPPER methods}``: what YAML itself reads (so a
    quoted path key counts), else the file's own lines."""
    try:
        import yaml
        paths = (yaml.safe_load(spec_text) or {}).get("paths") or {}
        return {str(k): {m.upper() for m in (v or {}) if str(m).lower() in _VERBS}
                for k, v in paths.items() if isinstance(v, dict) or v is None}
    except Exception:   # noqa: BLE001 - a file YAML cannot read: the lines decide
        pass
    out, current = {}, None
    in_paths = False
    for line in spec_text.splitlines():
        if re.match(r"^[A-Za-z]", line):
            in_paths = line.startswith("paths:")
            current = None
            continue
        if not in_paths:
            continue
        m = _PATH_LINE.match(line)
        if m:
            current = m.group(1)
            out.setdefault(current, set())
            continue
        m = re.match(r"^    (%s):\s*$" % "|".join(_VERBS), line)
        if m and current is not None:
            out[current].add(m.group(1).upper())
    return out


def missing(app, spec_text: str) -> dict:
    """``{flask rule: sorted methods with no entry}`` ({} = nothing missing)."""
    have = documented(spec_text)
    out = {}
    for rule, rec in sorted(_routes(app).items()):
        lacking = sorted(rec["methods"] - have.get(to_openapi(rule), set()))
        if lacking:
            out[rule] = lacking
    return out


def _tags(spec_text: str) -> dict:
    """``{openapi path: its first tag}`` for every documented path."""
    out, current = {}, None
    for line in spec_text.splitlines():
        m = _PATH_LINE.match(line)
        if m:
            current = m.group(1)
            continue
        m = re.match(r"^      tags:\s*\[\s*([^\],]+)", line)
        if m and current and current not in out:
            out[current] = m.group(1).strip().strip("'\"")
    return out


def tag_for(path: str, tags: dict) -> str:
    """The tag of the documented path sharing the longest run of segments."""
    want = path.strip("/").split("/")
    best, best_len = "", 0
    for other, tag in tags.items():
        have = other.strip("/").split("/")
        n = 0
        for a, b in zip(want, have):
            if a != b:
                break
            n += 1
        if n > best_len:
            best, best_len = tag, n
    # One shared segment is only "/api": not a neighbour.
    return best if best_len >= 2 else "App"


def _summary(view, rule: str, method: str) -> str:
    doc = (getattr(view, "__doc__", "") or "").strip()
    first = re.split(r"(?<=[.!?])\s|\n", doc, maxsplit=1)[0].strip().rstrip(".") if doc else ""
    if not first:
        words = [w for w in re.split(r"[/_\-]", _PARAM.sub("", rule)) if w and w != "api"]
        first = (method.capitalize() + " " + " ".join(words)).strip()
    first = re.sub(r"\s+", " ", first)
    if len(first) > 110:
        first = first[:110].rsplit(" ", 1)[0]
    return first


def _operation_id(endpoint: str, method: str, multi: bool) -> str:
    parts = [p for p in re.split(r"[._\-]", endpoint) if p]
    name = parts[0] + "".join(p[:1].upper() + p[1:] for p in parts[1:]) if parts else "route"
    return name + (method.capitalize() if multi else "")


def _params(rule: str) -> list:
    out = []
    for raw in _PARAM.findall(rule):
        conv, _, name = raw.rpartition(":")
        kind = "integer" if conv in ("int",) else ("number" if conv == "float" else "string")
        out.append((raw, kind, name))
    return out


def _quote(text: str) -> str:
    """A YAML single-quoted scalar: no escapes inside, a quote is doubled, so a
    backslash in a docstring stays a backslash."""
    return "'" + text.replace("'", "''") + "'"


def method_block(rule: str, method: str, rec: dict, tag: str) -> str:
    """One method's entry, indented as the file indents them."""
    multi = len(rec["methods"]) > 1
    lines = [f"    {method.lower()}:",
             f"      tags: [{tag}]",
             "      summary: " + _quote(_summary(rec['view'], rule, method)),
             f"      operationId: {_operation_id(rec['endpoint'], method, multi)}"]
    params = _params(rule)
    if params:
        lines.append("      parameters:")
        for _raw, kind, name in params:
            lines += [f"        - name: {name}", "          in: path", "          required: true",
                      "          schema:", f"            type: {kind}"]
    lines += ["      responses:", "        \"200\":", "          description: OK"]
    return "\n".join(lines)


def rules_in(app, files) -> set:
    """The rules whose view function is defined in one of ``files`` (paths
    relative to ``src/`` or absolute)."""
    want = set()
    for f in files or ():
        p = Path(f)
        want.add(str((p if p.is_absolute() else ROOT / "src" / p).resolve()))
    out = set()
    for rule, rec in _routes(app).items():
        code = getattr(rec["view"], "__code__", None)
        if code is not None and str(Path(code.co_filename).resolve()) in want:
            out.add(rule)
    return out


def apply(spec_text: str, app, only=None) -> tuple:
    """``(new text, [what was added])``.  Text in, text out: nothing else moves."""
    lacking = missing(app, spec_text)
    if only is not None:
        lacking = {r: m for r, m in lacking.items() if r in only}
    if not lacking:
        return spec_text, []
    routes = _routes(app)
    tags = _tags(spec_text)
    have = documented(spec_text)
    lines = spec_text.split("\n")
    added = []

    def path_end(start: int) -> int:
        """Index of the line after a path block that starts at ``start``."""
        i = start + 1
        while i < len(lines) and not _PATH_LINE.match(lines[i]) and not re.match(r"^[A-Za-z]", lines[i]):
            i += 1
        while i > start + 1 and not lines[i - 1].strip():
            i -= 1
        return i

    # A method missing on a path that is already documented: into that block.
    for rule in list(lacking):
        path = to_openapi(rule)
        if path not in have:
            continue
        start = next((i for i, ln in enumerate(lines)
                      if ln.rstrip() in (f"  {path}:", f"  '{path}':", f'  "{path}":')), None)
        if start is None:
            continue                     # left for the final check to report
        tag = tags.get(path) or tag_for(path, tags)
        block = [method_block(rule, m, routes[rule], tag) for m in lacking.pop(rule)]
        at = path_end(start)
        lines[at:at] = "\n".join(block).split("\n")
        added += [f"{b.split(':')[0].strip().upper()} {path}" for b in block]

    # A path with no entry at all: a new block at the end of ``paths:``.
    if lacking:
        try:
            end = next(i for i, ln in enumerate(lines) if ln.startswith("components:"))
        except StopIteration:
            end = len(lines)
        while end > 0 and not lines[end - 1].strip():
            end -= 1
        new = []
        for rule, methods in sorted(lacking.items()):
            path = to_openapi(rule)
            tag = tag_for(path, tags)
            new += ["", f"  {path}:"]
            for m in methods:
                new += method_block(rule, m, routes[rule], tag).split("\n")
                added.append(f"{m} {path}")
        lines[end:end] = new
    return "\n".join(lines), added


def build_app():
    from web import create_app
    return create_app(testing=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Add the API-docs entries that routes are missing.")
    ap.add_argument("--write", action="store_true", help="add the entries (default: only list them)")
    ap.add_argument("--spec", default=str(SPEC))
    ap.add_argument("--only", action="append", default=None,
                    help="only routes defined in this file (relative to src/); repeatable")
    args = ap.parse_args(argv)
    spec = Path(args.spec)
    text = spec.read_text(encoding="utf-8")
    app = build_app()
    only = rules_in(app, args.only) if args.only else None
    lacking = missing(app, text)
    if only is not None:
        lacking = {r: m for r, m in lacking.items() if r in only}
    if not lacking:
        print("API docs: every route and method has an entry.")
        return 0
    if not args.write:
        for rule, methods in lacking.items():
            print(f"missing: {', '.join(methods)} {to_openapi(rule)}")
        print(f"{sum(len(m) for m in lacking.values())} entr(y/ies) missing. Add them with --write.")
        return 1
    # Read the file again just before writing: another session may have
    # changed it while the app was built.
    text = spec.read_text(encoding="utf-8")
    new_text, added = apply(text, app, only)
    import yaml
    yaml.safe_load(new_text)            # never write a file that no longer parses
    still = missing(app, new_text)
    if only is not None:
        still = {r: m for r, m in still.items() if r in only}
    if still:
        print("API docs: could not place " + ", ".join(sorted(still)), file=sys.stderr)
        return 2
    spec.write_text(new_text, encoding="utf-8")
    for a in added:
        print("added: " + a)
    print(f"API docs: {len(added)} entr(y/ies) added to {spec.name}. Sharpen their wording if needed.")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    raise SystemExit(main())
