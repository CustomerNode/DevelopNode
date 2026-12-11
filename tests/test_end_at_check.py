"""A turn ends at its summary's passing check.

With summaries sent by reference, the reply after a passing check only
repeats the pointer the check printed.  The Session Engine runs the stop's
review at the check instead and ends the turn at that tool result
(``SessionManager._make_check_end_callback``).  The summary is the same one,
judged by the same review; every reader of the timeline draws it right after
the result that closed the turn (``shared/card_refs.closing_text``).  Any
doubt leaves the turn alone, to end at the stop as it always has.
"""
import asyncio
import json

import pytest

from engine import handoff_check as hc
from engine import handoff_rules as rules
from engine import smart_termination as st
from engine.backends.base import SessionOptions
from engine.backends.claude import ClaudeAgentSDK
from engine.backends.messages import BlockKind, MessageKind, VibeNodeMessage
from engine.session_manager import LogEntry, SessionInfo, SessionManager
from shared import card_refs as refs

from tests.test_handoff_check import GOOD

SID = "sid-1"
TOOL = "toolu_01AbCdEfGhIjKlMnOpQrStUv"
CHECK = 'python "src/engine/handoff_check.py" <<\'CARD\'\n{...}\nCARD'


@pytest.fixture
def on(monkeypatch, tmp_path):
    """Pointers on, ending at the check on, the self-check required, all in tmp."""
    monkeypatch.setenv("VIBENODE_HANDOFF_SELF_CHECK", "1")
    monkeypatch.setenv("VIBENODE_CARD_STORE", str(tmp_path / "cards"))
    monkeypatch.setenv("VIBENODE_END_AT_CHECK", "1")
    monkeypatch.setattr(st, "stamp_dir", lambda: tmp_path / "checked")
    monkeypatch.setattr(refs, "enabled", lambda: True)
    monkeypatch.setattr(hc, "_state_dir", lambda: tmp_path / "state")
    return tmp_path


@pytest.fixture
def sm(on, monkeypatch):
    m = SessionManager()
    info = SessionInfo(session_id=SID)
    info.entries.append(LogEntry(kind="user", text="Fix the sidebar count and show me."))
    info.entries.append(LogEntry(kind="tool_use", name="Bash", desc=CHECK, id=TOOL))
    with m._lock:
        m._sessions[SID] = info
    monkeypatch.setattr(SessionManager, "_smart_termination_on", staticmethod(lambda: True))
    # The engine asks for the rules as they are on disk; its first call reloads
    # them, which would undo this test's temp folders.
    from engine import smart_termination_live as live
    monkeypatch.setattr(live, "module", lambda: st)
    m._emitted = []
    m._emit_entry = lambda sid, entry, idx: m._emitted.append(entry)
    return m, info


def _passed(card=GOOD, session_id=SID) -> dict:
    """The tool result of a real passing check, as the CLI reports a shell call."""
    res = hc.check(json.dumps(card), session_id=session_id)
    assert res["ok"] and res["ref"], res
    return {"stdout": "Words: 96 of 120\n" + hc.ok_text(res, patched=False), "stderr": "", "interrupted": False}


def _fire(m, response, **kw):
    kw.setdefault("tool_input", {"command": CHECK})
    kw.setdefault("tool_use_id", TOOL)
    return asyncio.run(m._make_check_end_callback(SID)(tool_response=response, **kw))


# ── the switch ───────────────────────────────────────────────────────────

def test_it_is_off_unless_switched_on_and_needs_pointers(monkeypatch):
    monkeypatch.delenv("VIBENODE_END_AT_CHECK", raising=False)
    monkeypatch.setattr(refs, "enabled", lambda: True)
    from shared import config
    monkeypatch.setattr(config, "get_kanban_config", lambda: {})
    assert refs.end_at_check_enabled() is False
    monkeypatch.setattr(config, "get_kanban_config", lambda: {refs.CLOSING_PREF: True})
    assert refs.end_at_check_enabled() is True
    monkeypatch.setenv("VIBENODE_END_AT_CHECK", "0")
    assert refs.end_at_check_enabled() is False
    monkeypatch.setenv("VIBENODE_END_AT_CHECK", "1")
    monkeypatch.setattr(refs, "enabled", lambda: False)
    assert refs.end_at_check_enabled() is False   # nothing to end on without a pointer


# ── reading the check's own output ───────────────────────────────────────

def test_the_pointer_is_read_from_a_passing_checks_output(on):
    out = _passed()
    name = refs.digest(GOOD)
    assert refs.passed_ref(out) == name
    assert refs.passed_ref(out["stdout"]) == name
    assert refs.passed_ref([{"type": "text", "text": out["stdout"]}]) == name


def test_other_output_names_no_pointer(on):
    name = refs.store(GOOD)
    for other in ("", None, 7, {"stdout": "Words: 140 of 120\nSENT BACK: too long"},
                  refs.ref_block(name),                       # the block alone, without the check's words
                  "OK: the stop would let this summary through."):
        assert refs.passed_ref(other) is None


# ── the engine ends the turn at a pass ───────────────────────────────────

def test_a_passing_check_ends_the_turn_and_is_recorded(sm):
    m, info = sm
    told = _fire(m, _passed())
    assert told == SessionManager.CHECK_END_NOTE
    assert refs.closing_ref(TOOL) == refs.digest(GOOD)


def test_the_stored_summary_follows_the_result_that_closed_the_turn(sm):
    m, info = sm
    out = _passed()
    assert _fire(m, out)
    result = VibeNodeMessage(kind=MessageKind.USER, blocks=[{
        "kind": BlockKind.TOOL_RESULT.value, "text": out["stdout"], "tool_use_id": TOOL, "is_error": False}])
    asyncio.run(m._process_message(SID, result))
    kinds = [e.kind for e in info.entries]
    assert kinds[-2:] == ["tool_result", "asst"]
    assert rules.extract(info.entries[-1].text)[0] == GOOD          # the pointer reads as the summary
    assert [e.kind for e in m._emitted][-2:] == ["tool_result", "asst"]


def test_an_ordinary_result_gets_no_summary(sm):
    m, info = sm
    result = VibeNodeMessage(kind=MessageKind.USER, blocks=[{
        "kind": BlockKind.TOOL_RESULT.value, "text": "3 passed", "tool_use_id": TOOL, "is_error": False}])
    asyncio.run(m._process_message(SID, result))
    assert [e.kind for e in info.entries][-1] == "tool_result"


def test_the_words_alone_end_nothing(sm):
    """Printing the check's words is not passing it: the stop's review accepts
    only a summary this session's own check stamped."""
    m, info = sm
    name = refs.store(GOOD)   # on record, never passed this session's check
    forged = {"stdout": "OK: this summary passed and is on record.\n" + refs.ref_block(name)}
    assert _fire(m, forged) is None
    assert refs.closing_ref(TOOL) is None
    other = _passed(session_id="another-session")   # a real pass, in another session
    assert _fire(m, other) is None
    assert refs.closing_ref(TOOL) is None


def test_a_call_that_is_not_the_check_is_left_alone(sm):
    m, info = sm
    out = _passed()
    assert _fire(m, out, tool_input={"command": "echo done"}) is None
    assert _fire(m, out, tool_use_id="") is None
    assert _fire(m, out, in_agent=True) is None
    assert refs.closing_ref(TOOL) is None


@pytest.mark.parametrize("why", ["switched off", "smart termination off", "stopped by the user",
                                 "a queued message", "a wake-up is out", "a planner session",
                                 "another call is still running"])
def test_any_doubt_leaves_the_turn_to_the_stop(sm, monkeypatch, why):
    m, info = sm
    out = _passed()
    if why == "switched off":
        monkeypatch.setenv("VIBENODE_END_AT_CHECK", "0")
    elif why == "smart termination off":
        monkeypatch.setattr(SessionManager, "_smart_termination_on", staticmethod(lambda: False))
    elif why == "stopped by the user":
        info._interrupted = True
    elif why == "a queued message":
        m._mq._queues[SID] = ["actually, do it the other way"]
    elif why == "a wake-up is out":
        info._wakeup_pending = True
    elif why == "a planner session":
        info.session_type = "planner"
    elif why == "another call is still running":
        info.entries.append(LogEntry(kind="tool_use", name="Task", desc="review it", id="toolu_other"))
    try:
        assert _fire(m, out) is None
        assert refs.closing_ref(TOOL) is None
    finally:
        m._mq._queues.pop(SID, None)


def test_a_summary_that_says_work_is_still_running_ends_at_the_stop(sm):
    m, info = sm
    working = dict(GOOD, type="working")
    name = refs.store(working)
    st.stamp_card(working, SID)
    out = {"stdout": "OK: this summary passed and is on record.\n" + refs.ref_block(name)}
    assert _fire(m, out) is None
    assert refs.closing_ref(TOOL) is None


def test_a_fault_the_review_finds_changes_nothing(sm, monkeypatch):
    """A refusal at the check is silent: nothing counted, nothing recorded.
    The turn goes on and the stop reports it."""
    m, info = sm
    out = _passed()
    monkeypatch.setattr(st, "_review", lambda *a, **k: "Smart termination: sent back.")
    assert _fire(m, out) is None
    assert getattr(info, "_st_sendbacks", 0) == 0
    assert refs.closing_ref(TOOL) is None


def test_nothing_ends_when_the_record_cannot_be_written(sm, monkeypatch):
    m, info = sm
    out = _passed()
    monkeypatch.setattr(refs, "mark_closing", lambda *_a: False)
    assert _fire(m, out) is None


def test_a_turn_the_stop_sent_back_is_reviewed_as_one(sm, monkeypatch):
    m, info = sm
    out = _passed()
    seen = {}
    real = st.passes_at_check

    def spy(message, **kw):
        seen.update(kw)
        return real(message, **kw)
    monkeypatch.setattr(st, "passes_at_check", spy)
    info._st_sent_back, info._st_sendbacks = True, 1
    assert _fire(m, out)
    assert seen["continued"] is True and seen["sendbacks"] == 1
    assert info._st_sent_back is False and info._st_sendbacks == 0


def test_a_finished_turn_is_no_longer_a_sent_back_turn(sm):
    m, info = sm
    info._st_sent_back = True
    asyncio.run(m._process_message(SID, VibeNodeMessage(kind=MessageKind.RESULT)))
    assert info._st_sent_back is False


def test_the_stop_marks_and_clears_a_sent_back_turn(sm):
    m, info = sm
    stop = m._make_turn_end_callback(SID)
    assert asyncio.run(stop(message="done", continued=False))          # no card: sent back
    assert info._st_sent_back is True
    res = hc.check(json.dumps(GOOD), session_id=SID)
    assert asyncio.run(stop(message=refs.ref_block(res["ref"]), continued=True, cli_session_id=SID)) is None
    assert info._st_sent_back is False


# ── the same verdict as the stop ─────────────────────────────────────────

def test_the_check_time_review_is_the_stops_review(on):
    res = hc.check(json.dumps(GOOD), session_id=SID)
    final = refs.ref_block(res["ref"])
    assert st.passes_at_check(final, continued=False, sendbacks=0, session_id=SID) is True
    assert st.review(final, continued=False, sendbacks=0, session_id=SID) is None
    assert st.passes_at_check(final, continued=False, sendbacks=0, session_id="session-two") is False
    assert st.passes_at_check(refs.ref_block("0" * 32), continued=False, sendbacks=0, session_id=SID) is False
    assert st.passes_at_check("", continued=False, sendbacks=0, session_id=SID) is False


def test_at_the_ceiling_the_stop_decides(on):
    res = hc.check(json.dumps(GOOD), session_id=SID)
    final = refs.ref_block(res["ref"])
    assert st.passes_at_check(final, continued=True, sendbacks=st.HARD_CEILING, session_id=SID) is False


# ── the record ───────────────────────────────────────────────────────────

def test_a_closing_is_kept_only_for_a_stored_summary_and_a_plain_id(on):
    name = refs.store(GOOD)
    assert refs.mark_closing(TOOL, name) is True
    assert refs.closing_ref(TOOL) == name
    assert refs.mark_closing(TOOL, "0" * 32) is False          # nothing on record under that name
    for bad in ("", "../x", "a/b", "x" * 200, None, 7):
        assert refs.mark_closing(bad, name) is False
        assert refs.closing_ref(bad) is None


def test_only_a_passing_checks_result_is_looked_up(on, monkeypatch):
    name = refs.store(GOOD)
    refs.mark_closing(TOOL, name)
    out = "OK: this summary passed and is on record.\n" + refs.ref_block(name)
    assert refs.closing_text(TOOL, out) == refs.ref_block(name)
    assert refs.closing_text("toolu_unknown", out) is None
    looked = []
    monkeypatch.setattr(refs, "closing_ref", lambda t: looked.append(t))
    assert refs.closing_text(TOOL, "3 passed in 2.1s") is None
    assert refs.closing_text(TOOL, None) is None
    assert looked == []                                        # an ordinary result costs no file read


# ── every reader draws the summary after the result ──────────────────────

def _result_line(text, tool=TOOL, **extra):
    return json.dumps({"type": "user", "timestamp": "2026-01-05T10:00:00Z", "uuid": "u-2",
                       "message": {"content": [{"type": "tool_result", "tool_use_id": tool, "content": text}]},
                       **extra})


def _closed_turn(on):
    name = refs.store(GOOD)
    refs.mark_closing(TOOL, name)
    return name, "Words: 96 of 120\nOK: this summary passed and is on record.\n" + refs.ref_block(name)


def test_the_webs_transcript_reader_draws_it(on):
    from web.routes.ws_events import _parse_raw_line
    _name, out = _closed_turn(on)
    rows = _parse_raw_line(_result_line(out))
    assert [r["kind"] for r in rows] == ["tool_result", "asst"]
    assert rules.extract(rows[1]["text"])[0] == GOOD
    assert [r["kind"] for r in _parse_raw_line(_result_line("3 passed"))] == ["tool_result"]
    assert [r["kind"] for r in _parse_raw_line(_result_line(out, isSidechain=True))] == ["tool_result"]


def test_the_engines_transcript_reader_draws_it(on, tmp_path, monkeypatch):
    from engine.backends.claude_store import ClaudeJsonlStore
    _name, out = _closed_turn(on)
    path = tmp_path / "s.jsonl"
    ask = json.dumps({"type": "user", "timestamp": "2026-01-05T09:59:00Z", "uuid": "u-1",
                      "message": {"content": "Fix the sidebar count."}})
    path.write_text(ask + "\n" + _result_line(out) + "\n", "utf-8")
    store = ClaudeJsonlStore()
    monkeypatch.setattr(store, "find_session_path", lambda sid, cwd="": path)
    rows = store.read_log_entries("s")
    assert [r["kind"] for r in rows] == ["user", "tool_result", "asst"]
    assert rules.extract(rows[-1]["text"])[0] == GOOD


def test_the_sidebar_status_reads_it(on, tmp_path):
    from web import sessions as web_sessions
    _name, out = _closed_turn(on)
    scan = web_sessions._fresh_scan()
    web_sessions._scan_line(scan, _result_line(out).encode("utf-8"))
    card = web_sessions._card_of(scan["last_asst_content"])
    assert card == GOOD
    scan = web_sessions._fresh_scan()
    web_sessions._scan_line(scan, _result_line("3 passed").encode("utf-8"))
    assert scan["last_asst_content"] is None


def test_a_carried_session_reads_it(on, tmp_path):
    from web import session_carry
    _name, out = _closed_turn(on)
    path = tmp_path / "s.jsonl"
    ask = json.dumps({"type": "user", "message": {"content": "Fix the sidebar count and show me."}})
    said = json.dumps({"type": "assistant", "message": {"content": [
        {"type": "text", "text": "Checking the summary."},
        {"type": "tool_use", "id": TOOL, "name": "Bash", "input": {"command": CHECK}}]}})
    path.write_text("\n".join([ask, said, _result_line(out)]) + "\n", "utf-8")
    src = session_carry.read_source(path)
    assert len(src["exchanges"]) == 1
    assert src["exchanges"][0]["card"] == GOOD


# ── the backend hook ─────────────────────────────────────────────────────

def _hooks(**opts):
    client = asyncio.run(ClaudeAgentSDK().create_session(SessionOptions(**opts)))
    return client.options.hooks


def test_the_hook_is_registered_last_and_only_for_shell_calls():
    async def never(**_kw):
        return None

    async def stop(**_kw):
        return None
    hooks = _hooks(turn_end_callback=stop, check_end_callback=never, pre_compact_callback=never)
    assert list(hooks) == ["PreCompact", "Stop", "PreToolUse", "PostToolUse"]
    assert hooks["PostToolUse"][0].matcher == "Bash|PowerShell"
    assert "PostToolUse" not in _hooks(turn_end_callback=stop)


def test_the_hook_ends_the_turn_only_on_words_from_the_engine():
    seen = {}

    async def end(**kw):
        seen.update(kw)
        return "The summary passed its check."

    async def leave(**_kw):
        return None

    async def boom(**_kw):
        raise RuntimeError("x")
    data = {"tool_input": {"command": CHECK}, "tool_response": {"stdout": "x"}, "tool_use_id": TOOL,
            "session_id": "cli-id"}
    hook = _hooks(check_end_callback=end)["PostToolUse"][0].hooks[0]
    assert asyncio.run(hook(data, None, None)) == {"continue": False, "stopReason": "The summary passed its check."}
    assert seen == {"tool_input": {"command": CHECK}, "tool_response": {"stdout": "x"}, "tool_use_id": TOOL,
                    "cli_session_id": "cli-id", "in_agent": False}
    asyncio.run(hook(dict(data, agent_id="a1"), None, None))
    assert seen["in_agent"] is True
    for cb in (leave, boom):
        hook = _hooks(check_end_callback=cb)["PostToolUse"][0].hooks[0]
        assert asyncio.run(hook(data, None, None)) == {}
