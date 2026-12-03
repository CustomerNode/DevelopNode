"""Which Summary tab people open: the data behind "is Freeform used?".

The card's Summary band (``src/web/static/js/last-card.js``) reports three kinds
of event, in small batches, with a beacon the browser never waits for:

* ``impression``: a card with a Summary switch was on screen (at least half
  visible for a second).  The DENOMINATOR for every rate below.
* ``tab``: the person clicked a tab.  The tab a card opens on (Short) is never
  counted as a choice.
* ``copy``: the person pressed Copy with that tab open.

Nothing in an event can carry content: the fields are an enum, a boolean, a
12-character card digest, an 8-character session hash and a timestamp, every
string is at most ``MAX_STRING`` characters, and an event with any other key is
refused.  Nothing reads this file when a turn ends or a card is judged: it is
for a person measuring use.  Stored append-only in ``data/summary_tab_use.jsonl``
(gitignored, rotated at 1 MB).

``python -m web.summary_tab_use`` prints the report.
"""

from __future__ import annotations

import json
import re
import sys

from shared import freeform as _sw

KINDS = ("impression", "tab", "copy")
TABS = ("short", "plain", "full", "freeform")
MAX_STRING = 16
MAX_BATCH = 50
_ALLOWED = {"k", "tab", "ff", "card", "sid", "ts"}
_HEX12 = re.compile(r"^[0-9a-f]{12}$")
_HEX8 = re.compile(r"^[0-9a-f]{8}$")


def clean(ev) -> dict:
    """The event as it will be stored, or ValueError.  Whitelisted by key and by
    value shape, so free text can never be recorded."""
    if not isinstance(ev, dict):
        raise ValueError("event must be an object")
    extra = set(ev) - _ALLOWED
    if extra:
        raise ValueError("unknown field: " + ", ".join(sorted(extra))[:40])
    for k, v in ev.items():
        if isinstance(v, str) and len(v) > MAX_STRING:
            raise ValueError(f"{k} is too long")
    kind = ev.get("k")
    if kind not in KINDS:
        raise ValueError("k must be one of: " + ", ".join(KINDS))
    tab = ev.get("tab", "")
    if tab not in TABS and not (kind == "impression" and tab == ""):
        raise ValueError("tab must be one of: " + ", ".join(TABS))
    if kind in ("tab", "copy") and tab == "":
        raise ValueError("tab is required")
    ff = ev.get("ff", False)
    if not isinstance(ff, bool):
        raise ValueError("ff must be true or false")
    card = ev.get("card", "")
    if not isinstance(card, str) or not _HEX12.match(card):
        raise ValueError("card must be a 12-character digest")
    sid = ev.get("sid", "")
    if not isinstance(sid, str) or (sid and not _HEX8.match(sid)):
        raise ValueError("sid must be an 8-character hash")
    ts = ev.get("ts", 0)
    if isinstance(ts, bool) or not isinstance(ts, int) or ts < 0 or ts > 4_000_000_000_000:
        raise ValueError("ts must be an integer")
    return {"k": kind, "tab": tab, "ff": ff, "card": card, "sid": sid, "ts": ts}


def record(body) -> dict:
    """Store one event or ``{"events": [...]}``.  All or nothing: a batch with
    one refused event stores none of it.  A write that fails is not an error to
    the page (it never waits on this)."""
    events = body.get("events") if isinstance(body, dict) and "events" in body else [body]
    if not isinstance(events, list) or not events or len(events) > MAX_BATCH:
        raise ValueError(f"send 1 to {MAX_BATCH} events")
    cleaned = [clean(e) for e in events]
    for ev in cleaned:
        _sw.append_line(_sw.TAB_USE_PATH, ev)
    return {"ok": True, "accepted": len(cleaned)}


def _read() -> list:
    out = []
    for p in (_sw.TAB_USE_PATH.with_name(_sw.TAB_USE_PATH.name + ".1"), _sw.TAB_USE_PATH):
        try:
            with open(p, encoding="utf-8") as fh:
                for line in fh:
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        continue
        except OSError:
            continue
    return out


def report(events=None) -> dict:
    """Counts per tab and the Freeform rates.  ``freeform_open_rate`` is
    Freeform tab opens divided by impressions of cards that HAVE freeform."""
    events = _read() if events is None else events
    imp = [e for e in events if e.get("k") == "impression"]
    imp_ff = [e for e in imp if e.get("ff")]
    tabs = {t: {"opens": 0, "copies": 0} for t in TABS}
    for e in events:
        if e.get("tab") in tabs:
            if e.get("k") == "tab":
                tabs[e["tab"]]["opens"] += 1
            elif e.get("k") == "copy":
                tabs[e["tab"]]["copies"] += 1
    ff_opens = tabs["freeform"]["opens"]
    ff_copies = tabs["freeform"]["copies"]
    return {
        "impressions": len(imp), "impressions_with_freeform": len(imp_ff), "tabs": tabs,
        "freeform_open_rate": (round(ff_opens / len(imp_ff), 4) if imp_ff else None),
        "freeform_copy_rate": (round(ff_copies / len(imp_ff), 4) if imp_ff else None),
    }


def main() -> int:
    r = report()
    print(f"Impressions: {r['impressions']} (cards with Freeform: {r['impressions_with_freeform']})")
    for t, v in r["tabs"].items():
        print(f"  {t:9s} opens {v['opens']:5d}  copies {v['copies']:5d}")
    for k in ("freeform_open_rate", "freeform_copy_rate"):
        v = r[k]
        print(f"{k}: " + ("n/a (no impressions of cards with Freeform)" if v is None else f"{v:.1%}"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
