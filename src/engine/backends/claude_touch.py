"""A read of a conversation that adds nothing to it: the Claude side of
``engine/keep_warm.py``.

The model service keeps a conversation it has read for an hour.  A session
that sits idle longer pays to have the whole conversation written again on its
next message, and that message starts slower.  A touch is a separate, short
CLI process that resumes the session's transcript as a fork that is never
saved, sends one line, and exits.  The service reads the conversation for it
and keeps it another hour; the session, its process and its transcript are
not involved.

A touch only reads from memory when its request begins with exactly what the
session's own requests begin with: the same system prompts, tools, model and
thinking level.  So it is built from the settings the session's CLI was
launched with (``fields_of``), with the session's current model and thinking
level, and nothing else changed.

Nothing here knows about sessions or policy: ``engine/keep_warm.py`` decides
when to touch and what a result means.  Tests never start the real CLI; they
replace ``_client``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

#: What the fork is sent.  It is never saved and no person reads it.
PROMPT = ("Automatic keep-alive from the app, not a message from the user. "
          "Reply with only: OK. Use no tools and write no summary.")
#: A touch that takes longer than this is abandoned (its process is closed).
TIMEOUT_S = 240.0
DENIED = "A keep-alive read runs no tools."

#: The launch settings that decide what a request begins with.
FIELDS = ("cwd", "system_prompt", "append_system_prompt", "allowed_tools",
          "permission_mode", "extra_args", "env")
#: Added to a touch's own launch: a fork that is never written to disk.
FORK_ARGS = {"fork-session": None, "no-session-persistence": None}
#: Set in a touch's environment: tells the settings-file copy of the
#: end-of-turn rules that this process is not a session a person talks to.
ENV_MARK = "VIBENODE_KEEP_ALIVE_READ"


def fields_of(options) -> Optional[dict]:
    """The launch settings of a client's options as plain JSON values, or
    None when they cannot be read."""
    if options is None:
        return None
    out = {}
    for name in FIELDS:
        value = getattr(options, name, None)
        if name == "cwd" and value is not None:
            value = str(value)
        out[name] = value
    try:
        return json.loads(json.dumps(out))
    except (TypeError, ValueError):
        return None


def build_options(fields: dict, *, resume: str, model: str, effort: Optional[str]):
    """The options of one touch: the session's launch settings, as a fork
    that is never saved, limited to one reply, with every tool refused.

    None of the session's own callbacks are carried over: a touch must never
    reach the session's permission prompt or its end-of-turn review."""
    from claude_code_sdk import ClaudeCodeOptions
    from claude_code_sdk.types import HookMatcher, PermissionResultDeny

    async def refuse(tool_name, tool_input, context):
        return PermissionResultDeny(message=DENIED, interrupt=True)

    async def refuse_hook(input_data, tool_use_id, context):
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                       "permissionDecisionReason": DENIED}}

    extra = dict(fields.get("extra_args") or {})
    # The thinking level can change while a session runs; the one in force
    # now is part of what its next request begins with.
    extra.pop("effort", None)
    if effort:
        extra["effort"] = effort
    extra.update(FORK_ARGS)
    return ClaudeCodeOptions(
        cwd=fields.get("cwd") or None,
        resume=resume,
        can_use_tool=refuse,
        model=model or None,
        system_prompt=fields.get("system_prompt"),
        append_system_prompt=fields.get("append_system_prompt"),
        max_turns=1,
        allowed_tools=list(fields.get("allowed_tools") or []),
        permission_mode=fields.get("permission_mode") or "default",
        include_partial_messages=True,
        extra_args=extra,
        hooks={"PreToolUse": [HookMatcher(matcher=None, hooks=[refuse_hook])]},
        env={**(fields.get("env") or {}), ENV_MARK: "1"},
    )


#: (launch flag, option) of the two prompts a command line can be too long for.
_PROMPTS = (("system-prompt", "system_prompt"), ("append-system-prompt", "append_system_prompt"))


def prompts_to_files(options, folder) -> list:
    """Move long prompts off the command line, by the rule the session's own
    process was launched with (``argv_with_prompt_files`` in
    ``engine/session_host.py``): a command line over the same length gets each
    prompt as a file holding it exactly.  The operating system refuses a longer
    command line, and the prompts of a real session pass its limit by
    themselves.  Changes *options* in place; returns the files written."""
    from engine.backends.claude_host import launch_spec_from_options
    from engine.session_host import argv_with_prompt_files
    cli = shutil.which("claude") or "claude"       # only its length matters here
    argv = launch_spec_from_options(options, cli_path=cli)["argv"]
    moved, files = argv_with_prompt_files(argv, folder, "read")
    for flag, name in _PROMPTS:
        as_file = "--" + flag + "-file"
        if as_file in moved:
            options.extra_args[flag + "-file"] = moved[moved.index(as_file) + 1]
            setattr(options, name, None)
    return files


def _client(options):
    from claude_code_sdk import ClaudeSDKClient
    return ClaudeSDKClient(options=options)


def _usage(u) -> dict:
    u = u if isinstance(u, dict) else {}
    n = lambda k: int(u.get(k) or 0)   # noqa: E731
    return {"read": n("cache_read_input_tokens"), "written": n("cache_creation_input_tokens"),
            "input": n("input_tokens"), "output": n("output_tokens")}


async def _run(options, prompt: str, timeout: float) -> dict:
    out = {"ok": False, "read": 0, "written": 0, "input": 0, "output": 0,
           "cost": 0.0, "sent_at": 0.0, "error": ""}
    client = _client(options)
    try:
        async with asyncio.timeout(timeout):
            await client.connect()
            out["sent_at"] = time.time()
            await client.query(prompt)
            seen = False
            async for message in client.receive_response():
                event = getattr(message, "event", None)
                if isinstance(event, dict):
                    # The first model call's own reading: what was read from
                    # memory and what had to be written.
                    if not seen and event.get("type") == "message_start":
                        usage = (event.get("message") or {}).get("usage")
                        if isinstance(usage, dict):
                            out.update(_usage(usage))
                            out["ok"] = seen = True
                    continue
                if hasattr(message, "total_cost_usd"):      # the result
                    out["cost"] = float(getattr(message, "total_cost_usd", 0) or 0)
                    if not seen:
                        usage = _usage(getattr(message, "usage", None))
                        if usage["read"] or usage["written"] or usage["input"]:
                            out.update(usage)
                            out["ok"] = True
                    if not out["ok"]:
                        out["error"] = str(getattr(message, "result", "") or
                                           getattr(message, "subtype", "") or "no reading")[:200]
    except TimeoutError:
        out["ok"] = False
        out["error"] = "timed out"
    except Exception as e:   # noqa: BLE001 - a failed touch is reported, never raised
        out["ok"] = False
        out["error"] = (type(e).__name__ + ": " + str(e))[:200]
    finally:
        try:
            async with asyncio.timeout(30):
                await client.disconnect()
        except Exception:   # noqa: BLE001
            pass
    return out


def touch(fields: dict, cli_session_id: str, model: str, effort: Optional[str] = None,
          timeout: float = TIMEOUT_S) -> dict:
    """Read one session's conversation without adding to it.  Blocks; call it
    off the event loop.  Returns ``{ok, read, written, input, output, cost,
    sent_at, error}``: the tokens the service read from memory and wrote."""
    folder = None
    try:
        options = build_options(fields, resume=cli_session_id, model=model, effort=effort)
        # Its own folder, readable by this account only: the prompts are the
        # session's, and they are gone again when the read ends.
        folder = tempfile.mkdtemp(prefix="keep-alive-read-")
        prompts_to_files(options, Path(folder))
        return asyncio.run(_run(options, PROMPT, timeout))
    except Exception as e:   # noqa: BLE001 - a read that cannot start is reported, never raised
        return {"ok": False, "read": 0, "written": 0, "input": 0, "output": 0, "cost": 0.0,
                "sent_at": 0.0, "error": (type(e).__name__ + ": " + str(e))[:200]}
    finally:
        if folder:
            shutil.rmtree(folder, ignore_errors=True)


# ── Reading a transcript's last model calls ──────────────────────────────

_TAILS = (512 * 1024, 4 * 1024 * 1024, 32 * 1024 * 1024)


def _epoch(ts) -> float:
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return 0.0


def _tail_lines(path: Path, size: int) -> list:
    with open(path, "rb") as fh:
        fh.seek(0, os.SEEK_END)
        end = fh.tell()
        start = max(0, end - size)
        fh.seek(start)
        data = fh.read()
    lines = data.split(b"\n")
    if start > 0:
        lines = lines[1:]     # the first one is cut
    out = []
    for raw in lines:
        if not raw.strip():
            continue
        try:
            out.append(json.loads(raw))
        except ValueError:
            continue
    return out


def _call(line) -> Optional[dict]:
    """A main-thread model call's reading from one transcript line, or None."""
    if not isinstance(line, dict) or line.get("type") != "assistant" or line.get("isSidechain"):
        return None
    msg = line.get("message")
    if not isinstance(msg, dict):
        return None
    model = str(msg.get("model") or "")
    usage = _usage(msg.get("usage"))
    tokens = usage["read"] + usage["written"] + usage["input"]
    if not model or model.startswith("<") or tokens <= 0:
        return None       # a line the CLI wrote itself (an error, a notice)
    return {"id": str(msg.get("id") or ""), "model": model, "tokens": tokens,
            "read": usage["read"], "written": usage["written"], "ended": _epoch(line.get("timestamp"))}


def _calls(lines: list) -> list:
    """The main-thread model calls in *lines*, oldest first, each once, with
    ``at``: when its request was sent.  A reply is written when it ends; the
    service read the conversation when the request began, which is when the
    line before the reply was written."""
    out, before = [], 0.0
    for line in lines:
        call = _call(line)
        if call is None:
            if isinstance(line, dict) and not line.get("isSidechain"):
                before = _epoch(line.get("timestamp")) or before
            continue
        if out and call["id"] and out[-1]["id"] == call["id"]:
            out[-1]["ended"] = max(out[-1]["ended"], call["ended"])
            continue          # one reply is written as several lines
        ended = call["ended"]
        call["at"] = before if 0 < before <= ended and ended - before < 1800 else ended
        out.append(call)
    return out


def last_call(path) -> Optional[dict]:
    """The session's last model call: ``{at, ended, tokens, model, read,
    written}`` (``tokens``: the size of the conversation it read), or None."""
    path = Path(path)
    for size in _TAILS:
        try:
            calls = _calls(_tail_lines(path, size))
        except OSError:
            return None
        if calls:
            return calls[-1]
        if path.stat().st_size <= size:
            return None
    return None


def first_call_after(path, moment: float) -> Optional[dict]:
    """The first model call whose request was sent after *moment*, or None
    when there is none yet (or it is further back than the tail read)."""
    path = Path(path)
    for size in _TAILS:
        try:
            calls = _calls(_tail_lines(path, size))
            whole = path.stat().st_size <= size
        except OSError:
            return None
        later = [c for c in calls if c["at"] > moment]
        if later and (whole or len(later) < len(calls)):
            return later[0]     # an earlier call is in view, so this is the first
        if whole:
            return None
    return None
