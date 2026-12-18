"""The tests that need Node really run.

Several hundred tests run the app's JavaScript under ``node`` and skip without
it, and the two ``tests/test_*.js`` files were started by nothing at all.  A
machine without Node therefore passed the suite without running any of them.
``tests/conftest.py`` falls back to the Node binary Playwright ships, and this
file runs the JavaScript test files as part of the suite.
"""

import importlib.util
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests import conftest as cf

HERE = Path(__file__).resolve().parent
JS_TESTS = sorted(p.name for p in HERE.glob("test_*.js"))


def _shipped_node():
    spec = importlib.util.find_spec("playwright")
    if spec is None or not spec.origin:
        return None
    node = Path(spec.origin).resolve().parent / "driver" / ("node.exe" if os.name == "nt" else "node")
    return node if node.is_file() else None


def test_node_is_found_whenever_playwright_ships_one():
    if _shipped_node() is None:
        pytest.skip("Playwright ships no Node binary here")
    assert shutil.which("node"), "the Node tests would all skip on this machine"


def test_an_installed_node_is_left_first(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: "/somewhere/node")
    before = os.environ["PATH"]
    assert cf._node_from_playwright() == ""
    assert os.environ["PATH"] == before


def test_the_shipped_node_goes_last_on_the_path(monkeypatch):
    node = _shipped_node()
    if node is None:
        pytest.skip("Playwright ships no Node binary here")
    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setenv("PATH", os.pathsep.join(["/first", "/second"]))
    assert cf._node_from_playwright() == str(node.parent)
    assert os.environ["PATH"].split(os.pathsep) == ["/first", "/second", str(node.parent)]


def test_there_are_javascript_test_files_to_run():
    assert JS_TESTS, "tests/test_*.js moved: point this file at them"


@pytest.mark.parametrize("name", JS_TESTS)
def test_a_javascript_test_file_passes(name):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    r = subprocess.run([node, str(HERE / name)], cwd=str(HERE.parent),
                       capture_output=True, text=True, timeout=50)
    assert r.returncode == 0, (r.stdout + r.stderr)[-3000:]
