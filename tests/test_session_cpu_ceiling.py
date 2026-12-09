"""All sessions' work together stays under a processor ceiling when one is
set: the CLI and whatever it starts sit in one shared, capped job."""

import asyncio
import os
import sys
import uuid

import pytest

from engine import session_cpu_ceiling as cc
from engine import session_host as sh


def test_the_setting_is_a_share_of_the_machine_and_off_by_default():
    assert cc.ceiling_percent({}, {}) == 0
    assert cc.ceiling_percent({}, {"session_cpu_ceiling": 50}) == 50
    assert cc.ceiling_percent({}, {"session_cpu_ceiling": "33%"}) == 33
    assert cc.ceiling_percent({}, {"session_cpu_ceiling": 100}) == 0
    assert cc.ceiling_percent({}, {"session_cpu_ceiling": "half"}) == 0
    assert cc.ceiling_percent({}, {"session_cpu_ceiling": 1}) == cc.MIN_PERCENT


def test_the_environment_overrides_the_settings_file():
    assert cc.ceiling_percent({"VIBENODE_SESSION_CPU_CEILING": "40"}, {"session_cpu_ceiling": 70}) == 40
    assert cc.ceiling_percent({"VIBENODE_SESSION_CPU_CEILING": "0"}, {"session_cpu_ceiling": 70}) == 0


def test_the_default_settings_carry_no_ceiling():
    from shared.config import _kanban_config_defaults
    assert _kanban_config_defaults()["session_cpu_ceiling"] == 0


PROBE = (
    "import subprocess, sys, time\n"
    "if len(sys.argv) > 1:\n"
    "    time.sleep(30); sys.exit(0)\n"
    "child = subprocess.Popen([sys.executable, __file__, 'child'])\n"
    "print(child.pid, flush=True)\n"
    "sys.stdin.readline()\n"
    "child.kill()\n"
)


def _start_cli(tmp_path, monkeypatch, setting):
    """A stand-in CLI that starts a child and reports its pid: the child
    proves the ceiling covers whatever the session runs."""
    name = "VibeNodeSessionWorkTest-" + uuid.uuid4().hex
    monkeypatch.setattr(cc, "JOB_NAME", name)
    if setting is None:
        monkeypatch.delenv("VIBENODE_SESSION_CPU_CEILING", raising=False)
        monkeypatch.setattr(cc, "ceiling_percent", lambda env=None, config=None: 0)
    else:
        monkeypatch.setenv("VIBENODE_SESSION_CPU_CEILING", setting)
    script = tmp_path / "probe.py"
    script.write_text(PROBE)

    async def run():
        cli = sh.CLIProcess({"argv": [sys.executable, str(script)], "sid": "ceil", "test_cli": True}, folder=tmp_path)
        await cli.start()
        child = int((await asyncio.wait_for(cli.proc.stdout.readline(), 60)).decode().strip())
        seen = (cc.in_job(cli.pid, name), cc.in_job(child, name), cc.current_rate(name))
        cli.proc.stdin.write(b"\n")
        await cli.proc.stdin.drain()
        await cli.proc.wait()
        return seen

    return asyncio.run(run())


@pytest.mark.skipif(os.name != "nt", reason="the ceiling is a Windows job object")
def test_the_cli_and_what_it_starts_run_under_the_ceiling(tmp_path, monkeypatch):
    cli_in, child_in, rate = _start_cli(tmp_path, monkeypatch, "40")
    assert cli_in and child_in
    assert rate == 40


@pytest.mark.skipif(os.name != "nt", reason="the ceiling is a Windows job object")
def test_no_setting_means_no_job(tmp_path, monkeypatch):
    cli_in, child_in, rate = _start_cli(tmp_path, monkeypatch, None)
    assert not cli_in and not child_in
    assert rate == 0


@pytest.mark.skipif(os.name != "nt", reason="the ceiling is a Windows job object")
def test_a_new_value_reaches_the_shared_job_and_zero_lifts_the_cap(monkeypatch):
    import subprocess
    name = "VibeNodeSessionWorkTest-" + uuid.uuid4().hex
    a = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    b = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        assert cc.apply(a.pid, 50, name) is True
        assert cc.current_rate(name) == 50
        assert cc.apply(b.pid, 25, name) is True
        assert cc.in_job(a.pid, name) and cc.in_job(b.pid, name)
        assert cc.current_rate(name) == 25
        assert cc.apply(b.pid, 0, name) is False
        assert cc.current_rate(name) == 0
    finally:
        a.kill()
        b.kill()
