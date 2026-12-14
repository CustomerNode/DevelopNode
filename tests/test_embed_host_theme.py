"""Embed mode draws in the host page's theme, and never changes the user's own.

CustomerNode's Ops Node shows DevelopNode's sessions inside its page. The embed always drew
DevelopNode's saved theme (dark by default), so a light page carried a black box in it.
``?theme=light|dark`` makes the embed read that theme; the saved one is never overwritten,
so the user's own DevelopNode window keeps its theme. ``?bare=1`` drops the page background.

Runs the real embed script under Node with a stub page, so it needs no browser.
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

EMBED = Path(__file__).resolve().parents[1] / "src" / "web" / "static" / "js" / "embed.js"

_HARNESS = r"""
const fs = require('fs');
const [search, saved] = JSON.parse(process.argv[1]);
const store = new Map(saved === null ? [] : [['theme', saved]]);
function Storage() {}
Storage.prototype.getItem = function (k) { return store.has(k) ? store.get(k) : null; };
Storage.prototype.setItem = function (k, v) { store.set(k, String(v)); };
const classes = (set) => ({ add: (c) => set.add(c), contains: (c) => set.has(c) });
const body = new Set(), html = new Set();
globalThis.window = globalThis;
globalThis.location = { search };
globalThis.localStorage = new Storage();
const vars = {};
globalThis.document = { readyState: 'complete', body: { classList: classes(body) },
  documentElement: { classList: classes(html), style: { setProperty: (k, v) => { vars[k] = v; } } }, addEventListener() {} };
eval(fs.readFileSync(process.argv[2], 'utf8'));
const read = localStorage.getItem('theme');
localStorage.setItem('theme', 'light-from-embed');
console.log(JSON.stringify({ read, stored: store.get('theme') ?? null,
  body: [...body].sort(), html: [...html].sort(), vars }));
"""


def _run(search, saved):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    out = subprocess.run([node, "-e", _HARNESS, json.dumps([search, saved]), str(EMBED)],
                         capture_output=True, text=True, timeout=20, check=True)
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_the_embed_reads_the_host_theme_and_keeps_the_saved_one():
    got = _run("?embed=1&theme=light", "dark")
    assert got["read"] == "light"
    assert got["stored"] == "dark", "the embed overwrote the user's own theme"
    assert "vn-embed-host-theme" in got["body"]


def test_bare_drops_the_background_on_both_roots():
    got = _run("?embed=1&theme=dark&bare=1", None)
    assert got["read"] == "dark"
    assert "vn-embed-bare" in got["body"] and "vn-embed-bare" in got["html"]


def test_without_a_host_theme_the_saved_theme_is_read_and_saved_as_before():
    got = _run("?embed=1", "dark")
    assert got["read"] == "dark"
    assert got["stored"] == "light-from-embed"
    assert "vn-embed-host-theme" not in got["body"] and "vn-embed-bare" not in got["body"]


def test_a_theme_that_is_not_light_or_dark_is_ignored():
    got = _run("?embed=1&theme=<script>", "dark")
    assert got["read"] == "dark"


def test_normal_pages_are_untouched():
    got = _run("?theme=light", "dark")
    assert got["read"] == "dark" and got["body"] == []

