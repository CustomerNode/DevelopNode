"""Durable Jobs: the three ways a job could be launched when it must not be.

1. The irreversible marker is found wherever it is in the log, and kept on the
   record once seen: a job that keeps writing pushes the marker out of the
   log's tail, and a relaunch past it repeats work that must never repeat.
2. A process list that comes back empty is "cannot tell", not "nothing runs".
3. The record is saved before the process starts, so a registry that cannot be
   written never leaves a process nothing knows about.
"""

from __future__ import annotations

import re
import types

import pytest

from engine import durable_jobs as dj
from engine import job_supervisor as js
from tests.test_job_supervisor import World


@pytest.fixture
def w(tmp_path, monkeypatch):
    monkeypatch.setattr(js, "find_session", lambda rec: None)
    return World(tmp_path)


MARKER = "rebuild launched on builder\n"


def test_a_marker_far_behind_the_tail_still_stops_the_relaunch(w):
    w.register()
    w.write(MARKER)
    w.write("cells 1/200\n" * ((dj.TAIL_BYTES // 12) + 2000))    # well past the tail
    assert MARKER.strip() not in dj.read_tail(str(w.log())), "the marker must be out of the tail"
    w.procs = []
    d = w.supervisor().tick()
    assert [x["action"] for x in d] == ["needs_person"]
    assert len(w.launches) == 1, "never launched again past an irreversible step"
    assert w.job()["state"] == "needs_person" and w.job()["irreversible_seen_at"]


def test_a_marker_seen_while_the_job_runs_is_kept_for_good(w):
    w.register()
    w.write(MARKER)
    w.procs = ["python -u indexing.py --workers 30"]
    sup = w.supervisor()
    assert sup.tick()[0]["action"] == "alive"
    seen_at = w.job()["irreversible_seen_at"]
    assert seen_at, "kept on the record the moment it shows"
    # A person relaunches it, naming the step: a new log, with no marker in it.
    dj.relaunch_job("auth", by="user", launch=w.launch, path=w.reg, past_step=MARKER.strip())
    assert MARKER.strip() not in w.log().read_text()
    w.procs = []
    w.now += 600
    assert [x["action"] for x in sup.tick()] == ["needs_person"]
    assert len(w.launches) == 2, "only the person's own relaunch"
    assert w.job()["irreversible_seen_at"] == seen_at, "never cleared"


def test_a_job_that_never_reached_the_marker_is_still_relaunched(w):
    w.register()
    w.write("cells 5/200\n" * 50000)
    w.procs = []
    assert [x["action"] for x in w.supervisor().tick()] == ["relaunch"]
    assert not w.job().get("irreversible_seen_at")


def test_whole_file_search_reads_in_pieces_and_keeps_line_anchors(tmp_path, monkeypatch):
    monkeypatch.setattr(dj, "WHOLE_CHUNK", 64)
    monkeypatch.setattr(dj, "WHOLE_OVERLAP", 32)
    f = tmp_path / "job.log"
    rx = re.compile(r"^STEP DONE$", re.MULTILINE)
    # Lines that only look like the marker when cut in the wrong place.
    f.write_bytes(b"xx STEP DONE yy\r\n" * 40 + b"NOT A STEP DONE\n" * 40)
    assert dj.search_whole(str(f), rx) is False
    f.write_bytes(b"filler line\n" * 37 + b"STEP DONE\r\n" + b"more output \xc3\xa9\n" * 200)
    assert dj.search_whole(str(f), rx) is True
    # A match that spans two lines survives a read boundary between them.
    two = re.compile(r"phase one ok\nphase two started")
    for pad in range(60, 70):
        f.write_bytes(b"x" * pad + b"\nphase one ok\nphase two started\n" + b"tail\n" * 50)
        assert dj.search_whole(str(f), two) is True, pad
    assert dj.search_whole(str(tmp_path / "missing.log"), rx) is False


def test_an_empty_process_list_is_cannot_tell(monkeypatch):
    monkeypatch.setattr(dj.subprocess, "run",
                        lambda *a, **k: types.SimpleNamespace(stdout="", returncode=1))
    assert dj.list_command_lines() is None
    monkeypatch.setattr(dj.subprocess, "run",
                        lambda *a, **k: types.SimpleNamespace(stdout="ps -eo args\n", returncode=0))
    assert dj.list_command_lines() == ["ps -eo args"]


def test_an_empty_process_list_relaunches_nothing(w, monkeypatch):
    w.register()
    monkeypatch.setattr(dj.subprocess, "run",
                        lambda *a, **k: types.SimpleNamespace(stdout="", returncode=1))
    sup = js.JobSupervisor(w.sm, launch=w.launch, path=w.reg, clock=lambda: w.now)
    assert [x["action"] for x in sup.tick()] == ["unknown"]
    assert len(w.launches) == 1 and w.job()["state"] == "running"


def test_a_registry_that_cannot_be_saved_launches_nothing(w, monkeypatch):
    def refuse(data, path=None):
        raise OSError("disk full")
    monkeypatch.setattr(dj, "save_registry", refuse)
    with pytest.raises(OSError):
        w.register()
    assert w.launches == [], "nothing may start without a record"


def test_a_failed_save_after_the_launch_leaves_a_record_to_settle(w, monkeypatch):
    real, calls = dj.save_registry, []

    def second_fails(data, path=None):
        calls.append(1)
        if len(calls) == 2:
            raise OSError("disk full")
        return real(data, path)
    monkeypatch.setattr(dj, "save_registry", second_fails)
    with pytest.raises(OSError):
        w.register()
    monkeypatch.setattr(dj, "save_registry", real)
    assert len(w.launches) == 1
    rec = w.job()
    assert rec is not None and rec["state"] == "running" and rec["launch_pending"] is True
    # The supervisor settles it against the process list.
    w.procs = ["python -u indexing.py --workers 30"]
    assert w.supervisor().tick()[0]["action"] == "alive"


def test_a_normal_launch_leaves_no_pending_mark(w):
    w.register()
    assert "launch_pending" not in w.job() and w.job()["state"] == "running"
