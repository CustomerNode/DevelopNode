"""Shared pieces for the Freeform tests: a card that passes the stop, a way to
wrap it as a final message, evidence built from fake transcript entries, and the
switches (config) a test turns on.  Every name and sentence is made up."""

from __future__ import annotations

import json
from types import SimpleNamespace as E

from engine import handoff_evidence as ev

GOOD = {
    "type": "explain",
    "path": ["Restarts"],
    "title": "Second window",
    "headline": "A restart of VibeNode's sessions no longer opens a second window.",
    "context": "Restarting the sessions opened a second VibeNode window.",
    "answer": "The relaunch after a restart now opens no window, and your open tab reconnects by itself.",
    "explained": ("## What happened\nRestarting the part of VibeNode that runs your sessions used to "
                  "open a second window next to the one you had. Now every kind of restart leaves "
                  "your open tab as the only window, and the tab finds the server again by itself, "
                  "the same way it already did after a restart of the page."),
    "full_answer": "## Detail\nEvery restart now asks the relaunch not to open a window.",
    "what_was_done": "Answered from what this session already found",
    "checked": "Nothing new checked this turn",
    "zoom": {"big": "Second window on restart", "task": "Why a second window", "now": "Answered"},
    "needs": {"kind": "none", "why": "This answers the question.", "next": "Nothing follows."},
}

DONE = {
    "type": "done", "title": "Phone header", "path": ["Chat view"],
    "headline": "The phone header no longer covers the chat",
    "context": "the header overlapping the chat on phones.",
    "status": {"done": ["Header fixed on desktop and phone"]},
    "verified": [{"check": "Phone-size screenshot", "result": "Header clears the chat", "ok": True}],
    "links": [{"label": "The fixed header on a phone", "kind": "image", "url": "/api/preview/asset/abc"}],
    "needs": {"kind": "none", "why": "It is finished.", "next": "It ships with your next Update."},
    "validate": {"how": "Scroll up in the phone-width frame of a chat", "url": "/static/scratch/phone-header-demo.html"},
    "zoom": {"big": "Make the VibeNode chat usable on phones.", "task": "Stop the header covering the chat.",
             "now": "Fixed the header, checked on a phone."},
    "explained": ("## What this is about\nOn a phone, the bar at the top of a chat sat over the first "
                  "messages, so you could not read them.\n\n## What changed\nThe bar now takes its own "
                  "space and the chat starts below it.\n\n## What you do\nNothing. Open any chat on your "
                  "phone and scroll up to see it."),
    "answer": "The bar at the top of a phone chat now takes its own space.",
    "full_answer": "## What changed\nThe header is no longer fixed over the thread.",
    "what_was_done": "Moved the phone header out of the chat's way.",
    "checked": "Read the header's style rules.",
}

LONG_FREEFORM = ("Sure. Here is the longer version, written the way I would say it in chat.\n\n"
                 "## What changed\n\n- The relaunch no longer opens a window.\n- Your open tab reconnects.\n\n"
                 "| Restart | Window |\n|---|---|\n| web | none |\n| engine | none |\n\n"
                 "```python\nprint('no second window')\n```\n\n> a quoted line\n\n"
                 + "Another paragraph with more detail than the card would ever allow. " * 40)


def card(**over) -> dict:
    """A passing explain card with the given keys changed or added."""
    c = json.loads(json.dumps(GOOD))
    c.update(over)
    return c


def done(**over) -> dict:
    """A passing done card with the given keys changed or added."""
    c = json.loads(json.dumps(DONE))
    c.update(over)
    return c


def msg(c: dict, **json_kw) -> str:
    """The card as a final message: one fenced handoff block, nothing else."""
    return "```handoff\n" + json.dumps(c, **json_kw) + "\n```"


def user(text):
    return E(kind="user", text=text)


def asst(text):
    return E(kind="asst", text=text)


_n = iter(range(100_000))


def tool(name, desc, output="", error=False):
    i = f"ff{next(_n)}"
    return [E(kind="tool_use", name=name, desc=desc, id=i),
            E(kind="tool_result", tool_use_id=i, text=output, is_error=error)]


def facts(*parts):
    """Turn facts built from fake transcript entries (a list is a tool call's two entries)."""
    out = []
    for p in parts:
        out.extend(p if isinstance(p, list) else [p])
    return ev.facts_from_entries(out)


def passing_run():
    return tool("Bash", "python3 -m pytest tests/ -q", "412 passed in 31.2s")


def config(monkeypatch, **cfg):
    """Pretend kanban_config.json holds these freeform_* keys."""
    from shared import freeform as sw
    monkeypatch.setattr(sw, "_config", lambda: dict(cfg))
    return cfg


def review(c_or_msg, *, freeform=None, facts=None, sendbacks=0, self_check=False):
    """The stop's verdict (``smart_termination.review``) on a card or message."""
    from engine import smart_termination as st
    m = c_or_msg if isinstance(c_or_msg, str) else msg(c_or_msg)
    kw = {} if freeform is None else {"freeform": freeform}
    return st.review(m, continued=False, sendbacks=sendbacks, facts=facts, self_check=self_check, **kw)
