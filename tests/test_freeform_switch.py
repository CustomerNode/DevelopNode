"""Freeform's per-session switch: captured once at launch, fixed for the
session's life, retired for everyone by one emergency setting, and inert on an
engine that predates it (src/shared/freeform.py, SessionManager, the backend).
Made-up ids and data throughout."""

import asyncio
import json
import os

import pytest

from shared import freeform
from engine import freeform_rules, handoff_check as hc
from engine import smart_termination as st
from engine.session_manager import SessionInfo, SessionManager
from tests._freeform_helpers import LONG_FREEFORM, card, config, msg, review

capture = SessionManager._capture_freeform


def _capture(sid, resume=False, requested=None, stype=""):
    return capture(None, sid, resume, requested, stype)


@pytest.fixture
def sm(monkeypatch):
    m = SessionManager()
    info = SessionInfo(session_id="sid-1")
    with m._lock:
        m._sessions["sid-1"] = info
    monkeypatch.setattr(SessionManager, "_smart_termination_on", staticmethod(lambda: True))
    return m, info


# ── Captured once, fixed for life ────────────────────────────────────────

def test_scenario_capture_fixed_default_is_off(monkeypatch):
    assert freeform.config_default() is False
    assert _capture("new-1") is False
    assert freeform.lookup("new-1") is False
    config(monkeypatch, freeform_default="yes")        # only exactly true is on
    assert freeform.config_default() is False


def test_scenario_capture_fixed_a_launch_choice_beats_the_default(monkeypatch):
    config(monkeypatch, freeform_default=True)
    assert _capture("arm-on", requested=True) is True
    assert _capture("arm-off", requested=False) is False
    assert _capture("arm-default") is True
    assert freeform.lookup("arm-on") is True and freeform.lookup("arm-off") is False


def test_scenario_capture_fixed_the_value_never_changes_when_the_config_does(monkeypatch):
    config(monkeypatch, freeform_default=True)
    assert _capture("sess-a") is True
    config(monkeypatch, freeform_default=False)
    assert _capture("sess-a", resume=True) is True          # a resume reads what was captured
    assert _capture("sess-a", resume=True, requested=False) is True   # and ignores a new request
    assert _capture("sess-b") is False                      # only NEW sessions see the new default
    config(monkeypatch, freeform_default=True)
    assert _capture("sess-b", resume=True) is False         # fixed off for life, too


def test_scenario_capture_fixed_first_write_wins():
    assert freeform.capture("one", True, "launch") is True
    assert freeform.capture("one", False, "launch") is True
    assert freeform.lookup("one") is True


def test_scenario_capture_fixed_a_session_with_no_record_is_off_for_life(monkeypatch):
    config(monkeypatch, freeform_default=True)
    assert _capture("predates-the-feature", resume=True) is False
    assert freeform.lookup("predates-the-feature") is None
    # A resume never creates a record (it would invent a past).
    assert freeform.lookup("predates-the-feature") is None


def test_scenario_capture_fixed_utility_sessions_are_never_captured(monkeypatch):
    config(monkeypatch, freeform_default=True)
    for stype in ("planner", "title"):
        assert _capture("util-" + stype, stype=stype) is False
        assert freeform.lookup("util-" + stype) is None


def test_scenario_capture_fixed_survives_sleep_remap_and_restart(monkeypatch):
    from engine import session_durable as sd
    config(monkeypatch, freeform_default=True)
    assert _capture("launch-id") is True
    sd.delete("launch-id")                                  # what Sleep does to the durable record
    assert freeform.lookup("launch-id") is True
    # The session adopts the CLI's id: the record follows it, and the alias finds it too.
    freeform.copy_record("launch-id", "cli-id")
    assert freeform.lookup("cli-id") is True
    from shared import session_names
    session_names.record_engine_alias("old-temp", "cli-id")
    assert freeform.lookup("old-temp") is True               # found through the alias, either direction
    # An engine restart is a fresh process reading the same file.
    freeform._warned.clear()
    assert json.loads(freeform.STORE_PATH.read_text(encoding="utf-8"))["cli-id"]["on"] is True
    assert freeform.lookup("cli-id") is True


def test_scenario_capture_fixed_the_remap_hook_copies_the_record(sm, monkeypatch):
    # The real remap, not a grep: the session adopts the CLI's id and its record follows it.
    m, info = sm
    config(monkeypatch, freeform_default=True)
    info.session_id = "temp-9"
    info.freeform = _capture("temp-9")
    assert info.freeform is True
    m._remap_session_id("temp-9", "cli-9", info)
    stored = json.loads(freeform.STORE_PATH.read_text(encoding="utf-8"))
    assert stored["cli-9"]["on"] is True                  # a record under the NEW id itself (not found by alias)
    assert info.session_id == "cli-9" and info.freeform is True
    assert freeform.lookup("cli-9") is True


def test_scenario_capture_fixed_a_corrupt_store_is_moved_aside_and_means_off():
    freeform.STORE_PATH.parent.mkdir(parents=True, exist_ok=True)
    freeform.STORE_PATH.write_text("{not json", encoding="utf-8")
    assert freeform.lookup("anything") is None
    assert freeform.STORE_PATH.with_name(freeform.STORE_PATH.name + ".corrupt").exists()
    assert _capture("after-corruption", resume=True) is False
    assert freeform.capture("fresh", True, "launch") is True       # and a new record can be written
    assert freeform.lookup("fresh") is True


def test_scenario_capture_fixed_an_unwritable_store_never_raises(monkeypatch, tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setattr(freeform, "STORE_PATH", blocker / "store.json")
    assert freeform.capture("s", True, "launch") is False    # not storable, so the session starts OFF, as a resume will read it
    assert freeform.lookup("s") is None


def test_scenario_capture_fixed_the_instructions_follow_the_captured_value(sm):
    m, info = sm
    assert m._smart_termination_prompt("", False) == st.INSTRUCTIONS
    on = m._smart_termination_prompt("", True)
    assert on != st.INSTRUCTIONS and freeform_rules.INSTRUCTION_BLOCK in on
    assert m._smart_termination_prompt("planner", True) is None


def test_scenario_capture_fixed_the_session_gets_its_value_in_the_cli_environment():
    from engine.backends.base import SessionOptions
    from engine.backends.claude import ClaudeAgentSDK

    async def hook(**kw):
        return None

    on = asyncio.run(ClaudeAgentSDK().create_session(SessionOptions(turn_end_callback=hook, freeform=True)))
    off = asyncio.run(ClaudeAgentSDK().create_session(SessionOptions(turn_end_callback=hook)))
    assert on.options.env[freeform.ENV_SESSION] == "1"
    assert freeform.ENV_SESSION not in off.options.env
    assert off.options.env == {"VIBENODE_SMART_TERMINATION_ENGINE": "1"}   # byte for byte as before
    # A hosted CLI is built from the same options, so it gets the same environment.
    from engine.backends.claude_host import launch_spec_from_options
    assert launch_spec_from_options(on.options)["env"][freeform.ENV_SESSION] == "1"
    assert freeform.ENV_SESSION not in launch_spec_from_options(off.options)["env"]


def test_scenario_capture_fixed_the_stop_uses_the_sessions_captured_value(sm):
    m, info = sm

    def fire(**kw):
        return asyncio.run(m._make_turn_end_callback("sid-1")(**kw))

    missing = msg(card())
    assert fire(message=missing, continued=False) is None            # off: exactly as before
    info.freeform = True
    reason = fire(message=missing, continued=False)
    assert reason and "Freeform is missing" in reason
    assert fire(message=msg(card(freeform=LONG_FREEFORM)), continued=False) is None


# ── The emergency disable ────────────────────────────────────────────────

def test_scenario_emergency_wins_over_a_captured_on_session(monkeypatch):
    assert "Freeform is missing" in (review(card(), freeform=True) or "")
    config(monkeypatch, freeform_emergency_disable=True)
    # No restart, code change or migration: the next stop is already retired.
    assert review(card(), freeform=True) is None                       # not required
    assert review(card(freeform="x " * 4000), freeform=True) is None   # tolerated, not a budget trap
    # The truth and hand-off rules still hold while retired (tests/test_freeform_hardening.py).
    assert "handing the job back" in (review(card(freeform="Want me to push it? Should I?"), freeform=True) or "")
    assert review(card(freeform=5), freeform=True) is None
    assert review(card(freeform=LONG_FREEFORM, answer="x " * 100), freeform=True)   # other fields still judged


def test_scenario_emergency_wins_the_environment_switch_too(monkeypatch):
    assert freeform.emergency_disabled() is False
    monkeypatch.setenv(freeform.ENV_DISABLE, "1")
    assert freeform.emergency_disabled() is True
    assert review(card(), freeform=True) is None
    monkeypatch.setenv(freeform.ENV_DISABLE, "0")
    assert freeform.emergency_disabled() is False


def test_scenario_emergency_wins_in_the_check_the_skeleton_and_the_launch(monkeypatch, sm):
    m, _info = sm
    config(monkeypatch, freeform_emergency_disable=True)
    monkeypatch.setenv(freeform.ENV_SESSION, "1")
    assert hc.check(json.dumps(card()))["ok"] is True            # the check agrees with the stop
    assert hc._freeform_for_skeleton() is False                  # and prints no Freeform skeleton
    assert freeform_rules.INSTRUCTION_BLOCK in m._smart_termination_prompt("", True)   # a session captured ON is always taught
    assert _capture("launched-during-emergency", requested=True) is False   # and is off for life
    config(monkeypatch)                                           # the emergency ends; that session stays off
    assert _capture("launched-during-emergency", resume=True) is False


def test_scenario_emergency_wins_state_names():
    assert freeform_rules.state_for(False) is freeform_rules.OFF
    assert freeform_rules.state_for(True).on and not freeform_rules.state_for(True).retired


def test_scenario_emergency_wins_a_retired_session_is_never_observed(monkeypatch):
    config(monkeypatch, freeform_emergency_disable=True)
    st.review(msg(card(freeform="Known limitation: untested.")), continued=False, sendbacks=0, freeform=True)
    assert not freeform.OBSERVATION_PATH.exists()


# ── An engine that predates Freeform ─────────────────────────────────────

def test_scenario_old_engine_inert_rules_without_a_switch_judge_as_before():
    # An engine that never passes the switch: freeform is an ordinary unknown key, as today.
    assert review(card()) is None
    reason = review(card(freeform=LONG_FREEFORM))
    assert reason and "freeform is " in reason and "limit" in reason     # counted like any other field
    assert st.review(msg(card()), continued=False, sendbacks=0) is None


def test_scenario_old_engine_inert_rules_older_than_the_switch_are_called_without_it(sm, monkeypatch):
    m, info = sm
    info.freeform = True
    seen = []

    class OldRules:
        MAX_SENDBACKS, HARD_CEILING = 2, 5

        @staticmethod
        def review(message, *, continued, sendbacks, background_in_flight=False, facts=None, session_id=""):
            seen.append("called")
            return "old rules reason"

    from engine import smart_termination_live
    monkeypatch.setattr(smart_termination_live, "module", lambda: OldRules)
    cb = m._make_turn_end_callback("sid-1")
    assert asyncio.run(cb(message="x", continued=False)) == "old rules reason"   # no TypeError escapes
    assert seen == ["called"]


def test_scenario_old_engine_inert_prompt_builder_without_instructions_for(sm, monkeypatch):
    m, _ = sm

    class Old:
        INSTRUCTIONS = "the old instructions"

    from engine import smart_termination_live
    monkeypatch.setattr(smart_termination_live, "module", lambda: Old)
    assert m._smart_termination_prompt("", True) == "the old instructions"


def test_scenario_old_engine_inert_web_server_asks_an_engine_that_cannot_answer(monkeypatch):
    from web import daemon_client
    sent = []

    def fake_send(self, method, params):
        sent.append((method, dict(params)))
        return {"ok": False, "error": "Unknown params: freeform"}

    monkeypatch.setattr(daemon_client.DaemonClient, "_send_request", fake_send, raising=False)
    client = daemon_client.DaemonClient.__new__(daemon_client.DaemonClient)
    plain = client.start_session("s1", prompt="hi")
    assert "freeform" not in sent[-1][1]
    arm = client.start_session("s2", prompt="hi", freeform=False)
    assert sent[-1][1]["freeform"] is False and arm["ok"] is False   # refused as is, never retried without it
    assert [m for m, _ in sent].count("start_session") == 2


# ── The launch route and the experiment arms ─────────────────────────────

from tests.test_project_api import project_app  # noqa: E402,F401  (the real app with isolated folders)


def test_scenario_ab_arms_route_passes_a_boolean_and_reports_what_the_engine_captured(project_app):
    app, client, _ = project_app
    app.session_manager.start_session.return_value = {"ok": True, "freeform": True}
    r = client.post("/api/new-session", json={"prompt": "hi", "freeform": True})
    assert r.status_code == 200 and r.get_json()["applied"]["freeform"] is True
    assert app.session_manager.start_session.call_args.kwargs["freeform"] is True
    app.session_manager.start_session.return_value = {"ok": True, "freeform": False}
    r = client.post("/api/new-session", json={"prompt": "hi", "freeform": False})
    assert r.get_json()["applied"]["freeform"] is False
    assert app.session_manager.start_session.call_args.kwargs["freeform"] is False


def test_scenario_ab_arms_route_without_the_field_is_unchanged(project_app):
    app, client, _ = project_app
    app.session_manager.start_session.return_value = {"ok": True}
    r = client.post("/api/new-session", json={"prompt": "hi"})
    assert "freeform" not in app.session_manager.start_session.call_args.kwargs
    assert "freeform" not in r.get_json()["applied"]       # an engine that predates it reports nothing


def test_scenario_ab_arms_route_refuses_a_non_boolean_and_a_resume(project_app):
    app, client, _ = project_app
    app.session_manager.start_session.reset_mock()
    for bad in ("true", 1, 0, None, [], {"a": 1}, "on"):
        r = client.post("/api/new-session", json={"prompt": "hi", "freeform": bad})
        assert r.status_code == 400, bad
    assert client.post("/api/new-session", json={"resume_id": "x", "freeform": True}).status_code == 400
    assert not app.session_manager.start_session.called


from tests.test_controlled_ab_test import GOOD, contestant, lab, run  # noqa: E402,F401
from features.experiments import controlled as X  # noqa: E402


def _arms(lab, **over):
    base = {"variants": [{"name": "plain", "prompt_template": "{assignment}", "freeform": False},
                         {"name": "careful", "prompt_template": "{assignment}", "freeform": True}],
            "differs": ["freeform"]}
    base.update(over)
    return lab["spec"](**base)


def test_scenario_ab_arms_a_spec_that_differs_only_by_freeform_is_sound(lab):
    assert X.validate(_arms(lab)) == []
    assert "freeform" in X.SPEC_FIELDS_COMPARED


def test_scenario_ab_arms_an_undeclared_or_malformed_difference_is_refused(lab):
    probs = X.validate(_arms(lab, differs=["prompt_template"]))
    assert any("uncontrolled difference: 'freeform'" in p for p in probs), probs
    bad = lab["spec"](variants=[{"name": "plain", "prompt_template": "{assignment}", "freeform": "yes"},
                                {"name": "careful", "prompt_template": "{assignment}", "freeform": True}],
                      differs=["freeform"])
    assert any("freeform must be true or false" in p for p in X.validate(bad))
    same = lab["spec"](variants=[{"name": "a", "prompt_template": "{assignment}", "freeform": True},
                                 {"name": "b", "prompt_template": "x {assignment}", "freeform": True}],
                       differs=["freeform"])
    assert any("listed as the difference but is the same" in p for p in X.validate(same))


def test_scenario_ab_arms_each_arm_is_launched_with_its_own_setting(lab):
    from tests._fake_sessions import FakeClient
    fake = FakeClient(lab["tmp"] / "sessions", contestant({"plain": GOOD, "careful": GOOD}))
    rec, _ = run(lab, _arms(lab), None, client=fake)
    assert sorted((l["name"].split(" · ")[1], l["freeform"]) for l in fake.launches) == [("careful", True), ("plain", False)]
    assert rec["summary"]["experiment_status"] == "completed"


@pytest.mark.parametrize("mode", ["ignore_freeform", "flip_freeform"])
def test_scenario_ab_arms_an_arm_the_server_did_not_confirm_is_stopped_and_refused(lab, mode):
    from tests._fake_sessions import FakeClient
    fake = FakeClient(lab["tmp"] / "sessions", contestant({"plain": GOOD, "careful": GOOD}), applied=mode)
    rec, _ = run(lab, _arms(lab), None, client=fake)
    assert len(set(fake.closed)) == 2                      # stopped at once, never left running as the wrong arm
    assert rec["summary"]["experiment_status"] == "invalid"
    assert any("freeform" in " ".join(t["isolation_problems"]) for t in rec["trials"])
