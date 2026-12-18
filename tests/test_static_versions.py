"""Temporary probe: which /api paths an idle page asks for by itself."""

from __future__ import annotations

import collections
import json
import time

import pytest

from tests._browser import shared_browser_scope
from tests._fake_app import FakeApp, fake_sessions, init_script


@pytest.fixture(scope="module")
def browser():
    with shared_browser_scope() as b:
        yield b


@pytest.mark.parametrize("view", ["sessions", "homepage"])
def test_probe(browser, view, tmp_path_factory):
    rows = fake_sessions(6, base_ts=int(time.time()))
    wait = None if view == "sessions" else "document.querySelector('#homepage-container .homepage') !== null"
    app = FakeApp(browser, rows, init=init_script(view_mode=view), clock=True, wait_for=wait)
    try:
        app.advance(5000)
        first = list(app.requests)
        app.requests.clear()
        app.advance(300000)
        counts = collections.Counter(r.split("?")[0] for r in app.requests)
        out = {"view": view, "load": sorted(set(r.split("?")[0] for r in first)),
               "idle_5min": dict(sorted(counts.items(), key=lambda kv: -kv[1]))}
        with open("/tmp/vn-poll-probe-%s.json" % view, "w") as fh:
            json.dump(out, fh, indent=1)
    finally:
        app.close()
