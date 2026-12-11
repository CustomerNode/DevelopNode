"""Idle conversations are kept in the model's memory (watchdog job 8).

The model service keeps a conversation it has read for an hour.  After that,
a session's next message pays to have all of it written again.  An awake,
idle session with a large conversation is read by a short separate process
shortly before each hour is up (``src/engine/keep_warm.py``,
``src/engine/backends/claude_touch.py``).

What these tests hold: a read is only ever sent inside the hour; it is
launched with the session's own settings and none of its callbacks; a read
that did not come from memory is the last one; and the job switches itself
off when it is not working.  No test starts the real CLI.
"""
import asyncio
import json
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from engine import health_monitor as hm
from engine import keep_warm as kw
from engine.backends import claude_touch as reads
from engine.backends.base import SessionOptions
from engine.backends.claude import ClaudeAgentSDK

MIN = 60.0
BIG = 400_000
T0 = 1_800_000_000.0


# ── The decision ─────────────────────────────────────────────────────────

def _last(at=T0, tokens=BIG, model="model-a"):
    return {"at": at, "tokens": tokens, "model": model, "read": tokens, "written": 0}


def test_a_read_is_due_only_shortly_before_the_hour_is_up():
    last = _last()
    assert kw.decide(None, last, T0 + 10 * MIN) == ("wait", "fresh")
    assert kw.decide(None, last, T0 + 51.9 * MIN) == ("wait", "fresh")
    assert kw.decide(None, last, T0 + 52 * MIN) == ("touch", "")
    assert kw.decide(None, last, T0 + 56.9 * MIN) == ("touch", "")


def test_past_the_hour_no_read_is_sent():
    """The conversation is gone by then: a read would pay for the whole
    write itself."""
    action, why = kw.decide(None, _last(), T0 + 57 * MIN)
    assert action == "stop" and "hour" in why
    assert kw.decide(None, _last(), T0 + 3 * 3600)[0] == "stop"


def test_the_clock_runs_from_the_last_read():
    entry = {"call_at": T0, "touched_at": T0 + 52 * MIN, "touches": 1}
    assert kw.decide(entry, _last(), T0 + 60 * MIN) == ("wait", "fresh")
    assert kw.decide(entry, _last(), T0 + 104 * MIN) == ("touch", "")


def test_small_conversations_and_long_idle_ones_are_left_alone():
    assert kw.decide(None, _last(tokens=kw.MIN_TOKENS - 1), T0 + 53 * MIN) == ("wait", "small")
    entry = {"call_at": T0, "touched_at": T0 + 12 * 3600 - 10 * MIN, "touches": 13}
    assert kw.decide(entry, _last(), T0 + kw.KEEP_FOR_S + 1)[0] == "stop"
    assert kw.decide({"stopped": "x"}, _last(), T0 + 53 * MIN) == ("skip", "x")


def test_production_keeps_its_values():
    assert (kw.MIN_TOKENS, kw.TOUCH_AFTER_S, kw.LAPSED_AFTER_S, kw.KEEP_FOR_S) == \
        (300_000, 52 * 60, 57 * 60, 12 * 3600)
    assert kw.LAPSED_AFTER_S < 3600 and kw.TOUCH_AFTER_S < kw.LAPSED_AFTER_S


def test_a_read_from_memory_is_told_from_a_write():
    assert kw.judge_touch({"ok": True, "read": BIG, "written": 2_000}, BIG) == "read"
    assert kw.judge_touch({"ok": True, "read": 25_000, "written": BIG}, BIG) == "wrote"
    assert kw.judge_touch({"ok": False, "error": "x"}, BIG) == "failed"
    assert kw.judge_touch(None, BIG) == "failed"


def test_a_return_is_judged_only_when_it_says_something_about_the_reads():
    entry = {"touches": 2, "touched_at": T0, "tokens": BIG, "model": "model-a"}
    back = {"at": T0 + 20 * MIN, "tokens": BIG, "model": "model-a", "read": BIG, "written": 900}
    assert kw.judge_return(back, entry) == "read"
    assert kw.judge_return(dict(back, read=20_000, written=BIG), entry) == "rewrote"
    assert kw.judge_return(dict(back, model="model-b"), entry) is None           # another model
    assert kw.judge_return(dict(back, tokens=40_000), entry) is None             # shortened
    assert kw.judge_return(dict(back, at=T0 + 3 * 3600), entry) is None          # reads had stopped
    assert kw.judge_return(back, dict(entry, touches=0)) is None


def test_the_job_switches_itself_off_when_it_is_not_working():
    assert kw._breaker({"read": 0, "wrote": 2}) and kw._breaker({"read": 8, "wrote": 2})
    assert kw._breaker({"read": 9, "wrote": 2}) is None       # under one in five
    assert kw._breaker({"read": 3, "wrote": 1}) is None       # one write alone never does
    assert kw._breaker({"failed_in_a_row": 5})
    assert kw._breaker({"failed_in_a_row": 4}) is None
    assert kw._breaker({"returns_read": 2, "returns_rewrote": 2})
    assert kw._breaker({"returns_read": 3, "returns_rewrote": 2}) is None


# ── The keeper, on a fake clock ──────────────────────────────────────────

class World:
    """A fake clock, one transcript file per session and a fake read."""

    def __init__(self, tmp_path):
        self.tmp, self.now = tmp_path, T0
        self.calls = {}             # path -> last own call
        self.firsts = {}            # path -> first call after a moment
        self.touched = []           # (fields, cli id, model, effort)
        self.result = lambda: {"ok": True, "read": BIG, "written": 1_500, "cost": 0.2,
                               "sent_at": self.now}
        self.keeper = self.new_keeper()

    def new_keeper(self):
        return kw.Keeper(last_call=lambda p: self.calls.get(str(p)),
                         first_call_after=lambda p, m: self.firsts.get(str(p)),
                         touch=self._touch, clock=lambda: self.now,
                         path=self.tmp / "state.json", log=self.tmp / "log.jsonl", threaded=False)

    def _touch(self, fields, cli_id, model, effort):
        self.touched.append((fields, cli_id, model, effort))
        return self.result()

    def session(self, name="s1", tokens=BIG, model="model-a"):
        path = self.tmp / (name + "-cli.jsonl")
        path.write_text("{}\n", "utf-8")
        self.own_call(path, tokens, model)
        return path

    def own_call(self, path, tokens=BIG, model="model-a"):
        self.calls[str(path)] = _last(self.now, tokens, model)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("{}\n")
        os.utime(path, (self.now, self.now))

    def look(self, sid, path, idle=True, model="model-a", effort="high", fields=None):
        return self.keeper.consider(sid, idle=idle, path=path, model=model, effort=effort,
                                    fields=fields or (lambda: {"cwd": "x"}))

    def run(self, sid, path, minutes, step=0.5, **kw_):
        end = self.now + minutes * MIN
        while self.now < end:
            self.now += step * MIN
            self.look(sid, path, **kw_)

    def log(self):
        p = self.tmp / "log.jsonl"
        return [json.loads(x) for x in p.read_text("utf-8").splitlines()] if p.exists() else []


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def test_an_idle_session_is_read_each_time_the_hour_nears_for_twelve_hours(world):
    path = world.session()
    world.run("s1", path, 51)
    assert world.touched == []                              # never early
    world.run("s1", path, 2)
    assert len(world.touched) == 1
    fields, cli_id, model, effort = world.touched[0]
    assert (fields, cli_id, model, effort) == ({"cwd": "x"}, "s1-cli", "model-a", "high")
    world.run("s1", path, 24 * 60)
    gaps = [b["at"] - a["at"] for a, b in zip(world.log(), world.log()[1:])
            if a["event"] == b["event"] == "touch"]
    assert gaps and all(kw.TOUCH_AFTER_S <= g < kw.LAPSED_AFTER_S for g in gaps)
    assert len(world.touched) == 13                         # 12 hours, one every 52.5 minutes
    assert world.log()[-1]["event"] == "stop"
    assert world.keeper.state["totals"]["read"] == 13


def test_a_working_session_is_never_read(world):
    path = world.session()
    world.run("s1", path, 120, idle=False)
    assert world.touched == []


def test_a_machine_that_slept_past_the_hour_sends_nothing(world):
    path = world.session()
    world.run("s1", path, 30)
    world.now += 45 * MIN                                   # the lid was closed
    assert world.look("s1", path) == "stop"
    world.run("s1", path, 180)
    assert world.touched == []


def test_a_read_that_waited_past_the_hour_is_dropped(world):
    path = world.session()
    world.now += 53 * MIN
    world.keeper._threaded = True
    world.keeper._kick = lambda: None                       # the queue does not run yet
    assert world.look("s1", path) == "queued"
    world.now += 10 * MIN
    world.keeper._drain()
    assert world.touched == []
    assert world.keeper.state["sessions"]["s1"]["stopped"]


def test_a_read_that_wrote_is_the_last_one_until_the_session_works_again(world):
    path = world.session()
    world.result = lambda: {"ok": True, "read": 20_000, "written": BIG, "sent_at": world.now}
    world.run("s1", path, 300)
    assert len(world.touched) == 1
    assert "wrote" in world.keeper.state["sessions"]["s1"]["stopped"]
    world.result = lambda: {"ok": True, "read": BIG, "written": 0, "sent_at": world.now}
    world.own_call(path)                                    # the person came back
    world.run("s1", path, 60)
    assert len(world.touched) == 2


def test_two_reads_that_wrote_switch_the_job_off_for_good(world):
    world.result = lambda: {"ok": True, "read": 0, "written": BIG, "sent_at": world.now}
    a, b, c = world.session("a"), world.session("b"), world.session("c")
    for _ in range(120):
        world.now += 0.5 * MIN
        for sid, p in (("a", a), ("b", b), ("c", c)):
            world.look(sid, p)
    assert len(world.touched) == 2                          # the third is never sent
    assert world.keeper.off and "wrote" in world.keeper.off["why"]
    again = world.new_keeper()                              # an engine restart, a hot reload
    assert again.off
    assert again.consider("c", idle=True, path=c, model="model-a") == "off"


def test_reads_that_keep_failing_switch_the_job_off(world):
    world.result = lambda: {"ok": False, "error": "no reading"}
    paths = {s: world.session(s) for s in "abcdef"}
    for _ in range(120):
        world.now += 0.5 * MIN
        for sid, p in paths.items():
            world.look(sid, p)
    assert len(world.touched) == 5
    assert world.keeper.off and "failing" in world.keeper.off["why"]


def test_a_session_whose_settings_are_not_known_is_not_read(world):
    path = world.session()
    world.run("s1", path, 120, fields=lambda: None)
    assert world.touched == []
    assert "settings" in world.keeper.state["sessions"]["s1"]["stopped"]


def test_a_model_changed_while_idle_stops_the_reads(world):
    path = world.session()
    world.run("s1", path, 120, model="model-b[1m]")
    assert world.touched == []
    world2 = World(world.tmp / "..")                        # the same model with a size mark is the same
    world2.tmp = world.tmp
    p2 = world2.session("s2")
    world2.run("s2", p2, 60, model="model-a[1m]")
    assert len(world2.touched) == 1


def test_small_and_fresh_sessions_cost_no_transcript_read(world):
    path = world.session(tokens=50_000)
    seen = []
    world.keeper._last_call = lambda p: seen.append(p) or world.calls[str(p)]
    world.run("s1", path, 40)
    assert seen == []                                       # written to lately: not even parsed
    world.run("s1", path, 300)
    assert len(seen) == 1 and world.touched == []           # parsed once, then cached


def test_what_was_read_survives_a_new_keeper(world):
    path = world.session()
    world.run("s1", path, 54)
    assert len(world.touched) == 1
    world.keeper = world.new_keeper()
    world.run("s1", path, 40)
    assert len(world.touched) == 1                          # not read again early
    world.run("s1", path, 20)
    assert len(world.touched) == 2


def test_a_return_that_read_from_memory_is_counted(world):
    path = world.session()
    world.run("s1", path, 54)
    assert world.keeper.watching("s1")
    world.now += 20 * MIN
    world.own_call(path)
    world.firsts[str(path)] = {"at": world.now, "tokens": BIG, "model": "model-a",
                               "read": BIG, "written": 800}
    assert world.look("s1", path, idle=False) == "busy"
    assert world.keeper.state["totals"]["returns_read"] == 1
    assert not world.keeper.watching("s1")
    assert [x["verdict"] for x in world.log() if x["event"] == "return"] == ["read"]


def test_returns_that_still_rewrote_switch_the_job_off(world):
    for name in ("a", "b"):
        path = world.session(name)
        world.run(name, path, 54)
        world.now += 10 * MIN
        world.own_call(path)
        world.firsts[str(path)] = {"at": world.now, "tokens": BIG, "model": "model-a",
                                   "read": 10_000, "written": BIG}
        world.look(name, path, idle=False)
    assert world.keeper.off and "written again" in world.keeper.off["why"]


def test_the_record_holds_sizes_and_counts_only(world):
    path = world.session()
    world.run("s1", path, 54)
    allowed = {"at", "event", "sid", "verdict", "tokens", "read", "written", "cost", "seconds",
               "n", "error", "why", "touches"}
    for line in world.log():
        assert set(line) <= allowed, line
        assert len(line["sid"]) <= 8
    world.keeper.forget(set())
    assert world.keeper.state["sessions"] == {}


def test_reads_run_one_at_a_time_on_their_own_thread(world):
    gate, running, peak = threading.Event(), [0], [0]

    def slow(fields, cli_id, model, effort):
        running[0] += 1
        peak[0] = max(peak[0], running[0])
        gate.wait(5)
        running[0] -= 1
        return {"ok": True, "read": BIG, "written": 0, "sent_at": world.now}
    world.keeper._touch = slow
    world.keeper._threaded = True
    a, b = world.session("a"), world.session("b")
    world.now += 53 * MIN
    assert world.look("a", a) == "queued" and world.look("b", b) == "queued"
    assert world.look("a", a) == "queued"
    gate.set()
    world.keeper._worker.join(10)
    assert peak[0] == 1
    assert world.keeper.state["totals"]["read"] == 2


# ── The switch ───────────────────────────────────────────────────────────

def test_it_is_off_unless_switched_on(monkeypatch):
    from shared import config
    monkeypatch.delenv("VIBENODE_KEEP_WARM", raising=False)
    monkeypatch.setattr(config, "get_kanban_config", lambda: {})
    assert kw.enabled() is False
    monkeypatch.setattr(config, "get_kanban_config", lambda: {kw.PREF: True})
    assert kw.enabled() is True
    monkeypatch.setenv("VIBENODE_KEEP_WARM", "0")
    assert kw.enabled() is False
    monkeypatch.setattr(config, "get_kanban_config", lambda: {})
    monkeypatch.setenv("VIBENODE_KEEP_WARM", "1")
    assert kw.enabled() is True


# ── Launch settings kept across an engine restart ────────────────────────

def test_launch_settings_are_kept_moved_and_forgotten():
    fields = {"cwd": "x", "system_prompt": "a", "append_system_prompt": "b", "extra_args": {"effort": "high"}}
    assert kw.save_launch("temp-1", fields) is True
    assert kw.load_launch("temp-1") == fields
    kw.rename_launch("temp-1", "real-1")
    assert kw.load_launch("temp-1") is None and kw.load_launch("real-1") == fields
    kw.forget_launch("real-1")
    assert kw.load_launch("real-1") is None
    for bad in ("", "../x", "a/b", None, "x" * 200):
        assert kw.save_launch(bad, fields) is False
        assert kw.load_launch(bad) is None
    assert kw.save_launch("ok", "not a dict") is False


def test_old_launch_settings_of_gone_sessions_are_swept():
    for sid in ("live", "gone-old", "gone-new"):
        kw.save_launch(sid, {"cwd": "x"})
    old = time.time() - kw.LAUNCH_KEEP_S - 60
    for sid in ("live", "gone-old"):
        os.utime(kw.LAUNCH_DIR / (sid + ".json"), (old, old))
    assert kw.sweep_launch({"live"}) == 1
    assert kw.load_launch("live") and kw.load_launch("gone-new") and kw.load_launch("gone-old") is None


# ── The read itself: the session's settings, none of its callbacks ───────

def _session_client(**extra):
    async def never(*_a, **_k):
        raise AssertionError("a session callback was reached by a read")
    opts = SessionOptions(cwd=str(Path.cwd()), system_prompt="SYS", append_system_prompt="RULES",
                          model="model-a", permission_mode="acceptEdits", allowed_tools=["Read"],
                          extra_args={"effort": "high", "chrome": None},
                          permission_callback=never, pre_compact_callback=never,
                          turn_end_callback=never, check_end_callback=never, **extra)
    return asyncio.run(ClaudeAgentSDK().create_session(opts))


def test_a_read_is_launched_with_the_sessions_settings_as_an_unsaved_fork():
    client = _session_client()
    fields = reads.fields_of(client.options)
    assert json.loads(json.dumps(fields)) == fields          # plain values: it can be kept on disk
    o = reads.build_options(fields, resume="cli-id", model="model-b[1m]", effort="max")
    live = client.options
    assert (o.system_prompt, o.append_system_prompt) == (live.system_prompt, live.append_system_prompt)
    assert (o.allowed_tools, o.permission_mode, str(o.cwd)) == \
        (live.allowed_tools, live.permission_mode, str(live.cwd))
    # The session's own environment, plus the mark that says this process is
    # not a session a person talks to.
    assert o.env == {**live.env, reads.ENV_MARK: "1"}
    assert o.resume == "cli-id" and o.model == "model-b[1m]" and o.max_turns == 1
    assert o.extra_args == {"chrome": None, "effort": "max", "fork-session": None,
                            "no-session-persistence": None}
    # The level in force now, not the one at launch; none means the model's own.
    assert "effort" not in reads.build_options(fields, resume="x", model="m", effort=None).extra_args


def test_a_read_carries_none_of_the_sessions_callbacks_and_runs_no_tool():
    client = _session_client()
    o = reads.build_options(reads.fields_of(client.options), resume="cli-id", model="m", effort=None)
    assert o.can_use_tool is not client.options.can_use_tool
    assert list(o.hooks) == ["PreToolUse"]
    for matcher in o.hooks["PreToolUse"]:
        for hook in matcher.hooks:
            assert all(hook is not h for ms in client.options.hooks.values() for m in ms for h in m.hooks)
    refused = asyncio.run(o.can_use_tool("Bash", {"command": "x"}, None))
    assert type(refused).__name__ == "PermissionResultDeny"
    out = asyncio.run(o.hooks["PreToolUse"][0].hooks[0]({"tool_name": "Bash"}, "t1", None))
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"


class FakeClient:
    def __init__(self, messages=(), hang=False, fail=None):
        self.messages, self.hang, self.fail = list(messages), hang, fail
        self.sent, self.closed = [], False

    async def connect(self):
        if self.fail:
            raise self.fail

    async def query(self, prompt):
        self.sent.append(prompt)

    async def receive_response(self):
        for m in self.messages:
            yield m
        if self.hang:
            await asyncio.sleep(3600)

    async def disconnect(self):
        self.closed = True


def _start(read, written):
    return SimpleNamespace(event={"type": "message_start", "message": {"usage": {
        "cache_read_input_tokens": read, "cache_creation_input_tokens": written,
        "input_tokens": 3, "output_tokens": 1}}})


def test_a_read_reports_what_the_first_model_call_read_and_wrote(monkeypatch):
    result = SimpleNamespace(total_cost_usd=0.21, usage={"cache_read_input_tokens": 9}, subtype="success",
                             result="OK")
    fake = FakeClient([_start(BIG, 1200), _start(5, 5), result])
    monkeypatch.setattr(reads, "_client", lambda options: fake)
    out = reads.touch({"cwd": None}, "cli-id", "model-a", "high")
    assert (out["ok"], out["read"], out["written"], out["cost"]) == (True, BIG, 1200, 0.21)
    assert out["sent_at"] > 0 and fake.sent == [reads.PROMPT] and fake.closed


def test_long_prompts_reach_a_read_as_files_the_way_the_sessions_own_process_got_them(monkeypatch):
    """A real session's prompts are longer than a command line may be.  Its
    own process is launched with them as files past a set length; a read
    launched any other way either cannot start or does not match."""
    from engine import session_host
    from engine.backends.claude_host import launch_spec_from_options
    long_sys, long_rules = "S\u00e9 \r\n" * 3000, "R\n" * (session_host.ARGV_FILE_THRESHOLD // 2)
    seen = {}

    def client(options):
        argv = launch_spec_from_options(options, cli_path="claude")["argv"]
        seen["argv"], seen["options"] = argv, options
        for flag in ("system-prompt", "append-system-prompt"):
            path = Path(argv[argv.index("--" + flag + "-file") + 1])
            seen[flag] = path.read_bytes()
            seen[flag + " path"] = path
        return FakeClient([_start(BIG, 0)])

    monkeypatch.setattr(reads, "_client", client)
    fields = {"cwd": None, "system_prompt": long_sys, "append_system_prompt": long_rules,
              "extra_args": {"chrome": None}}
    assert reads.touch(fields, "cli-id", "model-a")["ok"] is True
    # Each prompt exactly as given, byte for byte, and neither on the command line.
    assert seen["system-prompt"] == long_sys.encode("utf-8")
    assert seen["append-system-prompt"] == long_rules.encode("utf-8")
    assert "--system-prompt" not in seen["argv"] and "--append-system-prompt" not in seen["argv"]
    assert sum(len(a) + 3 for a in seen["argv"]) < session_host.ARGV_FILE_THRESHOLD
    assert (seen["options"].system_prompt, seen["options"].append_system_prompt) == (None, None)
    assert seen["options"].extra_args["fork-session"] is None and "chrome" in seen["options"].extra_args
    # Gone again once the read has ended, with the folder that held them.
    assert not seen["system-prompt path"].exists() and not seen["system-prompt path"].parent.exists()


def test_short_prompts_stay_on_the_command_line_and_the_rule_is_the_hosts_own(monkeypatch, tmp_path):
    from engine import session_host
    from engine.backends.claude_host import launch_spec_from_options
    short = reads.build_options({"cwd": None, "system_prompt": "SYS", "append_system_prompt": "RULES"},
                                resume="cli-id", model="model-a", effort=None)
    assert reads.prompts_to_files(short, tmp_path / "a") == [] and not (tmp_path / "a").exists()
    assert (short.system_prompt, short.append_system_prompt) == ("SYS", "RULES")
    # One rule decides for the session's process and for a read of it.
    calls = []
    real = session_host.argv_with_prompt_files
    monkeypatch.setattr(session_host, "argv_with_prompt_files",
                        lambda argv, folder, stem: calls.append(list(argv)) or real(argv, folder, stem))
    big = reads.build_options({"cwd": None, "system_prompt": "x" * (session_host.ARGV_FILE_THRESHOLD + 1)},
                              resume="cli-id", model="model-a", effort=None)
    files = reads.prompts_to_files(big, tmp_path / "b")
    assert len(calls) == 1 and len(files) == 1 and big.system_prompt is None
    assert big.append_system_prompt is None and "append-system-prompt-file" not in big.extra_args
    assert launch_spec_from_options(big, cli_path="claude")["argv"].count("--system-prompt-file") == 1


def test_a_read_that_cannot_be_prepared_is_reported_and_leaves_nothing_behind(monkeypatch):
    made = []
    real = reads.tempfile.mkdtemp
    monkeypatch.setattr(reads.tempfile, "mkdtemp", lambda **kw: made.append(real(**kw)) or made[-1])

    def broken(options, folder):
        raise OSError("disk full")
    monkeypatch.setattr(reads, "prompts_to_files", broken)
    monkeypatch.setattr(reads, "_client", lambda options: (_ for _ in ()).throw(AssertionError("launched")))
    out = reads.touch({"cwd": None}, "cli-id", "model-a")
    assert out["ok"] is False and "disk full" in out["error"]
    assert made and not Path(made[0]).exists()


def test_a_read_that_fails_or_hangs_is_reported_and_its_process_closed(monkeypatch):
    fake = FakeClient(fail=RuntimeError("no cli"))
    monkeypatch.setattr(reads, "_client", lambda options: fake)
    out = reads.touch({"cwd": None}, "cli-id", "model-a")
    assert out["ok"] is False and "no cli" in out["error"] and fake.closed
    fake = FakeClient(hang=True)
    out = reads.touch({"cwd": None}, "cli-id", "model-a", timeout=0.2)
    assert out["ok"] is False and out["error"] == "timed out" and fake.closed
    refused = SimpleNamespace(total_cost_usd=0, usage={}, subtype="error_during_execution", result="limit reached")
    fake = FakeClient([refused])
    out = reads.touch({"cwd": None}, "cli-id", "model-a")
    assert out["ok"] is False and out["error"] == "limit reached"


# ── Reading a transcript's last model calls ──────────────────────────────

def _iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + ".000Z"


def _line(kind, t, **extra):
    return {"type": kind, "timestamp": _iso(t), **extra}


def _reply(t, mid, read, written, model="model-a", **extra):
    return _line("assistant", t, message={"id": mid, "model": model, "usage": {
        "input_tokens": 2, "cache_read_input_tokens": read, "cache_creation_input_tokens": written,
        "output_tokens": 50}}, **extra)


def _transcript(tmp_path, lines):
    p = tmp_path / "t.jsonl"
    p.write_text("\n".join(json.dumps(x) for x in lines) + "\n", "utf-8")
    return p


def test_the_last_call_is_read_from_the_transcripts_end(tmp_path):
    t = 1_700_000_000
    p = _transcript(tmp_path, [
        _line("user", t), _reply(t + 5, "m1", 100_000, 500),
        _line("user", t + 60),                                  # the request is sent here
        _reply(t + 200, "m2", 300_000, 9_000), _reply(t + 230, "m2", 300_000, 9_000),   # one reply, two lines
        _reply(t + 240, "side", 10, 10, isSidechain=True),      # a sub-agent's call
        _reply(t + 250, "err", 0, 0, model="<synthetic>"),      # a line the CLI wrote itself
        _line("system", t + 260),
    ])
    last = reads.last_call(p)
    assert (last["tokens"], last["read"], last["written"], last["model"]) == (309_002, 300_000, 9_000, "model-a")
    assert last["at"] == t + 60 and last["ended"] == t + 230
    assert reads.last_call(tmp_path / "missing.jsonl") is None
    assert reads.last_call(_transcript(tmp_path, [_line("user", t)])) is None


def test_the_first_call_after_a_moment(tmp_path):
    t = 1_700_000_000
    p = _transcript(tmp_path, [
        _line("user", t), _reply(t + 5, "m1", 100_000, 500),
        _line("user", t + 4000), _reply(t + 4010, "m2", 20_000, 380_000),
        _line("user", t + 4020), _reply(t + 4030, "m3", 400_000, 300),
    ])
    first = reads.first_call_after(p, t + 3000)
    assert (first["at"], first["written"]) == (t + 4000, 380_000)
    assert reads.first_call_after(p, t + 5000) is None


# ── The watchdog's side ──────────────────────────────────────────────────

class _SM:
    VALID_EFFORTS = ("low", "high")

    def __init__(self):
        self._lock = threading.Lock()
        self._sessions = {}
        self._health_monitor = None

    @staticmethod
    def _cli_model_id(model):
        return model


def _monitor(monkeypatch, tmp_path, on=True):
    monkeypatch.setenv("VIBENODE_KEEP_WARM", "1" if on else "0")
    sm = _SM()
    m = hm.HealthMonitor(sm)
    for job in ("_check_stranded_workers", "_check_silent_wait", "_check_eta"):
        monkeypatch.setattr(m, job, lambda info, now: None)
    monkeypatch.setattr(m, "_limit_backstop", lambda now, sessions: None)
    return sm, m


def test_the_watchdog_builds_nothing_while_the_job_is_off(monkeypatch, tmp_path):
    sm, m = _monitor(monkeypatch, tmp_path, on=False)
    sm._sessions["a"] = SimpleNamespace(session_id="a", state="idle")
    m.tick()
    assert m._keeper is None


def test_the_watchdog_hands_idle_sessions_to_the_keeper(monkeypatch, tmp_path):
    sm, m = _monitor(monkeypatch, tmp_path)
    path = tmp_path / "cli-a.jsonl"
    path.write_text("{}\n", "utf-8")
    live = SimpleNamespace(options=SimpleNamespace(cwd="x", system_prompt="S", append_system_prompt="R",
                                                   allowed_tools=[], permission_mode="default",
                                                   extra_args={}, env={}))
    sm._sessions = {
        "a": SimpleNamespace(session_id="a", state="idle", model="model-a", effort="high", client=live),
        "b": SimpleNamespace(session_id="b", state="working", model="model-a", effort="", client=live),
        "t": SimpleNamespace(session_id="t", state="idle", session_type="title", client=live),
    }
    monkeypatch.setattr(m, "_transcript_path", lambda info: path)
    seen = []

    class Spy:
        off = None

        def watching(self, sid):
            return False

        def consider(self, sid, **kw_):
            seen.append((sid, kw_["idle"], kw_["model"], kw_["effort"], kw_["fields"]()))

        def forget(self, live_ids):
            seen.append(("forget", sorted(live_ids)))
    m._keeper = Spy()
    m._keep_idle_warm(time.time(), list(sm._sessions.values()))
    assert seen[0] == ("a", True, "model-a", "high", reads.fields_of(live.options))
    assert [s[0] for s in seen] == ["a", "forget"]              # the working and the title session: not looked at


def test_the_job_runs_last_in_a_tick_and_its_failure_stops_nothing(monkeypatch, tmp_path):
    sm, m = _monitor(monkeypatch, tmp_path)
    sm._sessions["a"] = SimpleNamespace(session_id="a", state="idle")
    order = []
    monkeypatch.setattr(m, "_limit_backstop", lambda now, sessions: order.append("limits"))

    def broken(now, sessions):
        order.append("keep")
        raise RuntimeError("x")
    monkeypatch.setattr(m, "_keep_idle_warm", broken)
    m.tick()
    assert order == ["limits", "keep"]


def test_a_process_an_earlier_engine_launched_is_read_with_the_settings_kept_at_launch(monkeypatch, tmp_path):
    sm, m = _monitor(monkeypatch, tmp_path)
    attached = SimpleNamespace(_attach_record={"sid": "a"},
                               options=SimpleNamespace(cwd="x", system_prompt=None))
    info = SimpleNamespace(session_id="a", client=attached)
    assert m._launch_fields(info) is None                       # nothing kept: not read
    kw.save_launch("a", {"cwd": "x", "system_prompt": "the one it was launched with"})
    assert m._launch_fields(info)["system_prompt"] == "the one it was launched with"


def test_the_job_reloads_with_the_watchdog():
    names = hm.HOT_RELOAD_MODULES
    assert "engine.keep_warm" in names and "engine.backends.claude_touch" in names
    assert names[-1] == "engine.health_monitor"                 # after what it imports
    assert "_keeper" in hm.HealthMonitor._NOT_ADOPTED
    for name in ("engine.keep_warm", "engine.backends.claude_touch"):
        assert (hm._REPO_ROOT / hm._module_rel_path(name)).is_file()


# ── The engine keeps the launch settings ─────────────────────────────────

def _wait_for(fn, seconds=5.0):
    end = time.time() + seconds
    while time.time() < end:
        got = fn()
        if got:
            return got
        time.sleep(0.02)
    return fn()


def test_the_engine_keeps_what_a_process_was_launched_with():
    from engine.session_manager import SessionInfo, SessionManager
    m = SessionManager()
    m._sdk = ClaudeAgentSDK()
    info = SessionInfo(session_id="sid-launch")
    client = _session_client()
    m._mark_hosted(info, client)
    kept = _wait_for(lambda: kw.load_launch("sid-launch"))
    assert kept == reads.fields_of(client.options)
    assert kept["system_prompt"] == "SYS" and kept["append_system_prompt"] == "RULES"


def test_attaching_to_a_running_process_keeps_what_its_launch_kept():
    from engine.session_manager import SessionInfo, SessionManager
    m = SessionManager()
    m._sdk = ClaudeAgentSDK()
    kw.save_launch("sid-att", {"system_prompt": "from the launch"})
    attached = SimpleNamespace(_attach_record={"sid": "sid-att"}, options=SimpleNamespace(system_prompt=None))
    assert m._sdk.launch_fields(attached) is None
    m._note_launch(SessionInfo(session_id="sid-att"), attached)
    time.sleep(0.1)
    assert kw.load_launch("sid-att") == {"system_prompt": "from the launch"}
