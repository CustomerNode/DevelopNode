"""shared/live_status.py: when a changed file is live, in one sentence."""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from shared import live_status as ls

REPO = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("path, kind", [
    ("src/web/static/js/app.js", "page"),
    ("src/web/static/css/last-card.css", "page"),
    ("src/web/static/style.css", "page"),
    ("src/web/templates/index.html", "page"),
    ("src/web/routes/main.py", "web"),
    ("web/routes/main.py", "web"),                # written from src
    ("src/shared/paths.py", "web"),
    ("src/features/pipeline/start.py", "web"),
    ("src/launcher/__init__.py", "web"),
    ("src/engine/handoff_rules.py", "engine_hot"),
    ("src/engine/handoff_evidence.py", "engine_hot"),
    ("src/engine/smart_termination.py", "engine_hot"),
    ("src/engine/turn_scan.py", "engine_hot"),
    ("src/engine/health_monitor.py", "engine_hot"),
    ("src/engine/silent_wait.py", "engine_hot"),
    ("src/engine/session_manager.py", "engine"),
    ("src/engine/backends/claude.py", "engine"),
    ("src/engine/session_host.py", "host"),
    ("src/engine/session_host_transport.py", "host"),
    ("src/engine/handoff_check.py", "tool"),
    ("scripts/ai_compare.py", "tool"),
    ("vibenode.py", "tool"),
    ("tests/test_live_status.py", "tests"),
    ("docs/api/openapi.yaml", "docs"),
    ("README.md", "docs"),
    ("src/features/workforce/second-opinion.md", "none"),
    (".gitignore", "none"),
    ("", "none"),
])
def test_classify(path, kind):
    assert ls.classify(path) == kind


def test_an_absolute_path_inside_the_repo_is_classified_by_its_place():
    assert ls.classify(str(REPO / "src/web/static/js/app.js")) == "page"


def test_the_hot_reload_list_matches_what_the_engine_reloads():
    """The engine's own lists are the authority; this module may not import
    them (it lives in shared), so its copy is held equal to them here."""
    from engine import health_monitor, smart_termination_live
    from web import engine_freshness
    want = {"src/engine/" + f for f in smart_termination_live.FILES}
    want |= {"src/" + m.replace(".", "/") + ".py" for m in health_monitor.HOT_RELOAD_MODULES}
    want |= set(engine_freshness.HOT_RELOAD_FILES)
    # Reloaded as they are on disk at each use by smart_termination.py.
    st = (REPO / "src/engine/smart_termination.py").read_text("utf-8")
    for name in ("turn_scan", "turn_tests", "risk_review"):
        if (REPO / "src/engine" / (name + ".py")).exists() and re.search(r"\b%s\b" % name, st):
            want.add("src/engine/%s.py" % name)
    assert set(ls.ENGINE_HOT) == want


def _touch(tmp_path, rel, mtime):
    p = tmp_path / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("x = 1\n", "utf-8")
    os.utime(p, (mtime, mtime))
    return p


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setattr(ls, "ROOT", tmp_path)
    monkeypatch.setattr(ls, "ENGINE_RECORD", tmp_path / "data" / "engine_code.json")
    return tmp_path


def test_nothing_waiting_is_live_now(repo):
    _touch(repo, "tests/test_x.py", 1000)
    _touch(repo, "docs/a.md", 1000)
    out = ls.report(["tests/test_x.py", "docs/a.md", "scripts/run.py"])
    assert out["line"] == "Live now."
    assert out["later"] == [] and len(out["live_now"]) == 3


def test_web_files_wait_for_the_restart_and_say_whether_it_is_automatic(repo):
    _touch(repo, "src/web/a.py", 2000)
    _touch(repo, "src/web/b.py", 2000)
    auto = ls.report(["src/web/a.py", "src/web/b.py"], web_started_at=1000, web_auto=True)
    assert auto["line"] == ("2 files go live when the web server next restarts "
                            "(it does that by itself when nothing is busy).")
    manual = ls.report(["src/web/a.py"], web_started_at=1000, web_auto=False)
    assert manual["line"] == "1 file needs a web server restart (it does not restart by itself)."
    unknown = ls.report(["src/web/a.py"], web_started_at=None, web_auto=None)
    assert unknown["line"] == "1 file goes live when the web server next restarts."
    assert unknown["later"][0]["kind"] == "web"


def test_a_file_older_than_the_process_that_loads_it_is_live(repo):
    _touch(repo, "src/web/a.py", 1000)
    _touch(repo, "src/engine/session_manager.py", 1000)
    out = ls.report(["src/web/a.py", "src/engine/session_manager.py"],
                    web_started_at=2000, engine_started_at=2000)
    assert out["line"] == "Live now."
    late = ls.report(["src/engine/session_manager.py"], engine_started_at=500)
    assert late["line"] == ("1 file goes live when the Session Engine next restarts "
                            "(it does that by itself when nothing is busy).")


def test_shared_code_waits_for_both_processes(repo):
    _touch(repo, "src/shared/x.py", 1500)
    out = ls.report(["src/shared/x.py"], web_started_at=2000, engine_started_at=1000)
    assert out["later"][0]["kind"] == "web"
    assert "Session Engine next restarts" in out["line"]
    assert ls.report(["src/shared/x.py"], web_started_at=2000, engine_started_at=2000)["line"] == "Live now."


def test_the_engines_own_record_decides_over_its_start_time(repo):
    p = _touch(repo, "src/engine/handoff_rules.py", 3000)
    loaded = {"src/engine/handoff_rules.py": os.stat(p).st_mtime_ns}
    assert ls.report(["src/engine/handoff_rules.py"], engine_started_at=1000,
                     engine_loaded=loaded)["line"] == "Live now."
    out = ls.report(["src/engine/handoff_rules.py"], engine_started_at=9999,
                    engine_loaded={"src/engine/handoff_rules.py": 1})
    assert out["later"][0]["kind"] == "engine_hot"
    assert "without a restart" in out["line"]


def test_mixed_changes_make_one_sentence(repo):
    _touch(repo, "src/web/a.py", 2000)
    _touch(repo, "tests/test_a.py", 2000)
    out = ls.report(["src/web/static/js/app.js", "src/web/a.py", "tests/test_a.py",
                     "src/engine/session_host.py"], web_started_at=1000, web_auto=True)
    line = out["line"]
    assert line.startswith("1 file is live now; ") and line.endswith(".")
    assert line.count(".") == 1 or line.endswith(").")
    assert "open tabs pick it up by themselves" in line
    assert "sessions started from now on" in line
    assert [i["kind"] for i in out["later"]] == ["page", "web", "host"]
    assert all(set(i) == {"path", "kind", "when"} for i in out["later"])


def test_cli_without_a_server_answers_from_the_kind(repo, monkeypatch, capsys):
    monkeypatch.setattr(ls, "_web_status", lambda timeout=1.5: None)   # no server
    _touch(repo, "src/web/a.py", 2000)
    assert ls.main(["src/web/a.py", "tests/test_a.py"]) == 0
    assert capsys.readouterr().out.strip() == (
        "1 file is live now; 1 file goes live when the web server next restarts.")


def test_cli_reads_the_engine_record_and_the_web_status(repo, monkeypatch, capsys):
    import json
    p = _touch(repo, "src/engine/session_manager.py", 2000)
    (repo / "data").mkdir()
    (repo / "data" / "engine_code.json").write_text(json.dumps(
        {"recorded_at": 3000, "loaded": {"src/engine/session_manager.py": os.stat(p).st_mtime_ns}}), "utf-8")
    monkeypatch.setattr(ls, "_web_status", lambda timeout=1.5: {"ok": True, "started_at": 1000, "enabled": True})
    _touch(repo, "src/web/a.py", 2000)
    assert ls.main(["src/engine/session_manager.py", "src/web/a.py"]) == 0
    assert capsys.readouterr().out.strip() == (
        "1 file is live now; 1 file goes live when the web server next restarts "
        "(it does that by itself when nothing is busy).")


def test_web_status_is_none_when_nothing_answers(monkeypatch):
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()                      # a port nothing listens on
    monkeypatch.setenv("VIBENODE_TEST_PORT", str(port))
    assert ls._web_status(timeout=0.5) is None


def test_cli_needs_a_path(capsys):
    assert ls.main([]) == 2


def test_imports_nothing_from_web_or_engine():
    src = (REPO / "src/shared/live_status.py").read_text("utf-8")
    assert not re.search(r"^\s*(from|import)\s+(web|engine)\b", src, re.M)
