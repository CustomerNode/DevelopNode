"""Freeform review findings, each with a covering test.

* ff-claim-bypass: markup must not hide a claim or a hand-back in freeform.
* ff-capture-unpersisted: a capture that could not be stored is not silently ON.
* ff-resume-instructions-drift: a session captured ON always gets the Freeform instructions.
* ff-selfcheck-advisory: the self-check reads an environment variable a session can
  clear; the stop judges from the engine's own record (not a defect, proven here).

Made-up data throughout."""

import asyncio
import json
import uuid
from pathlib import Path

import pytest

from engine import freeform_rules as ff
from engine import handoff_check as hc
from engine import smart_termination as st
from engine.session_manager import SessionInfo, SessionManager
from shared import freeform as sw
from tests._freeform_helpers import card, config, facts, msg, review, tool, user


def _no_run():
    return facts(user("explain the restart"), tool("Read", "src/web/x.py", "text"))


def _claims(text):
    return ff.claim_problems({"type": "done"}, text, _no_run())


# ── ff-claim-bypass ──────────────────────────────────────────────────────

@pytest.mark.parametrize("text", [
    "> All tests pass.",                                   # a blockquote with nothing that frames it
    "\"All tests pass.\"",                                 # quote marks alone
    "```\nAll tests pass.",                                # an opened fence that never closes
    "~~~\nAll tests pass.\nand more words",
    "Intro line.\n> All tests pass.\n> Everything is green.",
    "```\n```\nAll tests pass.",                           # an empty closed fence does not cover what follows
])
def test_ff_claim_bypass_markup_does_not_hide_a_claim(text):
    assert _claims(text), text


@pytest.mark.parametrize("text", [
    "Want me to push it?\n```\nsome code",                 # an opened fence hides no hand-back
    "> Want me to push it? Say go.",
    "\"Want me to push it?\"",
])
def test_ff_claim_bypass_markup_does_not_hide_a_hand_back(text):
    problems = ff.governance_problems({"type": "done"}, text, None, ff.State(on=True))
    assert any("handing the job back" in p for p in problems), text


def test_ff_claim_bypass_an_unclosed_fence_does_not_hide_what_follows():
    assert "All tests pass." in ff.strip_non_claims("```\nAll tests pass.")
    assert "Want me to" in ff.strip_non_claims("```python\nx = 1\nWant me to push it?")


@pytest.mark.parametrize("text", [
    "Sample output from the old log:\n```python\nprint('all the tests pass')\n```\nThat is an example only.",   # closed code fence
    "The old report said \"all the tests pass\" and nothing else.",                              # framed quote
    "The old log read:\n> all the tests pass\nThat line is a quotation.",                         # framed blockquote
    "For example: \"all the tests pass\" is the kind of line a log prints.",
    "If the tests pass later, I will push it.",
])
def test_ff_claim_bypass_a_real_example_or_quotation_is_still_ignored(text):
    assert _claims(text) == [], text


def test_ff_claim_bypass_the_rule_is_deterministic_and_documented():
    assert "framing" in (ff.strip_non_claims.__doc__ or "").lower()
    a = ff.strip_non_claims("Example:\n> all tests pass\nx")
    assert a == ff.strip_non_claims("Example:\n> all tests pass\nx")


def test_ff_claim_bypass_end_to_end_in_the_stop():
    reason = review(card(freeform="> All tests pass."), freeform=True, facts=_no_run()) or ""
    assert "Your freeform says tests pass" in reason


# ── ff-capture-unpersisted ───────────────────────────────────────────────

def test_ff_capture_unpersisted_a_failed_write_is_not_silently_on(monkeypatch, tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setattr(sw, "STORE_PATH", blocker / "store.json")
    sw._warned.clear()
    assert sw.capture("sess-x", True, "launch") is False       # fail closed: consistent with what a resume will read
    assert sw.lookup("sess-x") is None
    assert SessionManager._capture_freeform(None, "sess-x", False, True, "") is False
    assert SessionManager._capture_freeform(None, "sess-x", True, None, "") is False   # and a resume agrees


def test_ff_capture_unpersisted_the_failure_is_logged(monkeypatch, tmp_path, caplog):
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setattr(sw, "STORE_PATH", blocker / "store.json")
    sw._warned.clear()
    with caplog.at_level("WARNING"):
        sw.capture("sess-y", True, "launch")
    assert any("not on" in r.getMessage() or "OFF" in r.getMessage() for r in caplog.records)


def test_ff_capture_unpersisted_a_working_store_still_captures_on():
    assert sw.capture("sess-z", True, "launch") is True and sw.lookup("sess-z") is True
    assert sw.capture("sess-off", False, "launch") is False


# ── ff-resume-instructions-drift ─────────────────────────────────────────

@pytest.fixture
def sm(monkeypatch):
    m = SessionManager()
    monkeypatch.setattr(SessionManager, "_smart_termination_on", staticmethod(lambda: True))
    return m


def test_ff_resume_instructions_drift_a_captured_on_session_is_always_taught(sm, monkeypatch):
    on = sm._smart_termination_prompt("", True)
    assert ff.INSTRUCTION_BLOCK in on
    config(monkeypatch, freeform_emergency_disable=True)
    during = sm._smart_termination_prompt("", True)          # a resume while the disable is set
    assert ff.INSTRUCTION_BLOCK in during and during == on
    config(monkeypatch)                                       # cleared: the same session is judged ON again
    assert sm._smart_termination_prompt("", True) == on
    # While the disable is set the stop tolerates the key, so the session is never trapped.
    config(monkeypatch, freeform_emergency_disable=True)
    assert review(card(freeform="x " * 3000), freeform=True) is None


def test_ff_resume_instructions_drift_a_session_captured_off_is_never_taught(sm):
    assert sm._smart_termination_prompt("", False) == st.INSTRUCTIONS


# ── ff-selfcheck-advisory (accepted limit, not a defect) ─────────────────

def test_ff_selfcheck_advisory_clearing_the_variable_does_not_change_the_stop(monkeypatch):
    monkeypatch.setenv(sw.ENV_SESSION, "1")
    missing = json.dumps(card())                              # no freeform
    assert hc.check(missing)["ok"] is False                   # honest check, variable set
    monkeypatch.delenv(sw.ENV_SESSION)                        # the session clears it
    assert hc.check(missing)["ok"] is True                    # the advisory check now passes
    # The stop judges from the engine's record (the captured switch), not the environment.
    m = SessionManager()
    monkeypatch.setattr(SessionManager, "_smart_termination_on", staticmethod(lambda: True))
    info = SessionInfo(session_id="sid-adv")
    info.freeform = True
    with m._lock:
        m._sessions["sid-adv"] = info
    reason = asyncio.run(m._make_turn_end_callback("sid-adv")(message=msg(card()), continued=False))
    assert reason and "Freeform is missing" in reason


# ── ff-fence-hides-claims ────────────────────────────────────────────────

@pytest.mark.parametrize("text", [
    "```\nAll tests pass. Pushed to origin main.\n```",           # untagged: prose
    "```text\nAll tests pass.\n```",
    "```markdown\nAll tests pass.\n```",
    "```log\nAll tests pass.\n```",
    "~~~\nAll tests pass.\n~~~",                                    # tilde fence
    "   ```\n   All tests pass.\n   ```",                           # indented fence
    "```\nWant me to push it? Say go.\n```",
])
def test_ff_fence_hides_claims_a_fence_around_prose_hides_nothing(text):
    from engine import handoff_evidence as ev
    problems = ff.governance_problems({"type": "done"}, text, _no_run(), ff.State(on=True))
    assert problems, text


@pytest.mark.parametrize("text", [
    "Output:\n```python\nprint('all tests pass')\n```\n",
    "Config:\n```json\n{\"status\": \"all tests pass\"}\n```",
    "Run:\n~~~bash\necho 'Want me to push it?'\n~~~",
    "```sh\necho pushed to origin main\n```",
])
def test_ff_fence_hides_claims_a_real_code_block_is_not_a_claim(text):
    assert ff.governance_problems({"type": "done"}, text, _no_run(), ff.State(on=True)) == [], text


def test_ff_fence_hides_claims_the_rule_is_in_the_docstring():
    doc = ff.strip_non_claims.__doc__.lower()
    assert "language" in doc and "untagged" in doc


# ── ff-frame-too-broad ───────────────────────────────────────────────────

@pytest.mark.parametrize("text", [
    "I can say \"all tests pass\" and it is \"pushed to origin\".",
    "Status report:\n> All tests pass.",
    "The message is \"all tests pass\".",
    "Like this: \"all tests pass\".",
])
def test_ff_frame_too_broad_generic_words_do_not_excuse_a_claim(text):
    assert _claims(text), text


@pytest.mark.parametrize("text", [
    "For example, \"all tests pass\" is what a log prints.",
    "He wrote \"all tests pass\" in the old note.",
    "The old log read:\n> all tests pass",
    "The user said \"all tests pass\" last week.",
    "Suppose the report says \"all tests pass\".",
])
def test_ff_frame_too_broad_explicit_quotation_markers_still_excuse(text):
    assert _claims(text) == [], text


# ── ff-store-loss-trap ───────────────────────────────────────────────────

def test_ff_store_loss_trap_an_off_session_with_a_freeform_key_is_told_why():
    reason = review(card(freeform="x " * 400)) or ""            # judged OFF: the key is counted and refused
    assert "words" in reason or "limit" in reason
    assert "Freeform setting is off or could not be read" in reason
    assert "Remove the \"freeform\" field" in reason
    assert reason.count("Freeform setting is off") == 1
    # The same through the real stop with the switch explicitly off.
    assert "Freeform setting is off" in (review(card(freeform="x " * 400), freeform=False) or "")


def test_ff_store_loss_trap_the_message_only_appears_for_that_case():
    assert review(card()) is None                                # no key, off: unchanged
    assert "Freeform setting" not in (review(card(headline="word " * 200)) or "")   # off, no key
    assert "Freeform setting" not in (review(card(needs={**card()["needs"], "freeform": "x " * 400})) or "")
    assert review(card(freeform="short")) is None                # a harmless stray key still passes as before
    # On and retired never get it.
    assert "Freeform setting" not in (review(card(freeform="x " * 400), freeform=True) or "")
    assert "Freeform setting" not in (review(card(freeform=5, headline="word " * 200), freeform=True) or "")


# ── obs-surrogate ────────────────────────────────────────────────────────

def _records():
    try:
        with open(sw.OBSERVATION_PATH, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]
    except FileNotFoundError:
        return []


def test_obs_surrogate_a_lone_surrogate_still_writes_the_observation():
    from tests._freeform_helpers import done
    text = "This is deferred \ud800 and untested, for later \udfff."
    c = done(freeform=text)
    assert st.review(msg(c), continued=False, sendbacks=0, freeform=True, session_id="s\ud800id") is None   # never sends back
    recs = _records()
    assert {r["group"] for r in recs if r["kind"] == "observed"} >= {"unfinished"}
    assert any(r["kind"] == "metrics" for r in recs)


def test_obs_surrogate_the_appender_and_the_store_never_raise_on_one(tmp_path):
    assert sw.append_line(sw.OBSERVATION_PATH, {"ctx": "a \ud800 b", "phrase": "\udc00"})
    assert _records()[-1]["ctx"].startswith("a ")
    assert sw.capture("sess\ud800", True, "launch") is True
    assert sw.lookup("sess\ud800") is True


def test_obs_surrogate_the_check_and_the_stop_survive_one_in_every_field():
    c = card(freeform="x \ud800 y")
    assert review(c, freeform=True) is None
    assert hc.check(json.dumps(c, ensure_ascii=True), freeform=True)["ok"]
    # The surrogate path reaches the governance rules: the claim around it is still found.
    problems = ff.governance_problems(c, "all the tests pass \ud800 now", _no_run(), ff.State(on=True))
    assert any("Your freeform says tests pass" in p for p in problems), problems


# ── ff-surrogate-stamp ───────────────────────────────────────────────────

def test_ff_surrogate_stamp_a_card_with_a_lone_surrogate_has_a_digest_and_passes(monkeypatch):
    c = card(freeform="odd \ud800 text")
    assert len(st.card_digest(c)) == 32 and st.card_digest(c) == st.card_digest(json.loads(json.dumps(c)))
    monkeypatch.setenv("VIBENODE_HANDOFF_SELF_CHECK", "1")
    monkeypatch.setenv(sw.ENV_SESSION, "1")
    sid = "surrogate-session"
    draft = json.dumps(c)                                    # ASCII escapes, as a session writes it
    res = hc.check(draft, session_id=sid)
    assert res["ok"], res["reason"]
    # The stop agrees: it finds the self-check's stamp, so the card goes through.
    assert st.review(msg(c, ensure_ascii=True), continued=False, sendbacks=0, session_id=sid, freeform=True) is None
    # A changed card is still refused.
    other = card(freeform="odd \ud800 text, changed")
    assert "Not checked" in (st.review(msg(other, ensure_ascii=True), continued=False, sendbacks=0,
                                       session_id=sid, freeform=True) or "")


def test_ff_surrogate_stamp_existing_digests_do_not_change():
    import hashlib
    for c in (card(), card(freeform="caf\u00e9 \u65e5\u672c\u8a9e \u2192"), {"a": [1, 2, {"b": "\u2713"}]}):
        raw = json.dumps(c, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        assert st.card_digest(c) == hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def test_ff_surrogate_stamp_the_check_never_fails_printing_a_surrogate(capsys):
    from engine import handoff_check
    handoff_check._safe_stdout()
    print("tests pass \ud800 now")
    assert "tests pass" in capsys.readouterr().out


# ── ff-programmatic-asks ─────────────────────────────────────────────────

def _issued(tmp_path):
    from features.pipeline import cards, decisions
    run = tmp_path / "docs" / "plans" / "runs" / "r1"
    run.mkdir(parents=True)
    (run / "run.json").write_text(json.dumps({"run_id": "r1"}), encoding="utf-8")
    op = {"cmd": "pytest -q", "criterion": "tests", "baseline": False}
    return decisions.issue(run, "check", op, build=lambda n: cards.permission_card(op, n, "Add a helper"),
                           policy="manual")["card"]


def test_ff_programmatic_asks_the_agent_may_add_its_three_keys(tmp_path):
    c = _issued(tmp_path)
    added = json.loads(json.dumps(c))
    added["asks"] = [{"ask": "run the tests", "state": "needs_you"}]
    added["links"] = [{"label": "The run", "kind": "link", "url": "/static/x.html"}]
    added["back_to"] = {"label": "Earlier work", "status": "waiting", "reply": "Go back"}
    f = facts(user("run it"), tool("Bash", "cd src/features && python -m pipeline.run_check authorize docs/plans/runs/r1 t-1",
                                  "```handoff\n" + json.dumps(c) + "\n```"))
    f.cwd = str(tmp_path)
    assert ff.is_programmatic(c, str(tmp_path), f)
    assert ff.is_programmatic(added, str(tmp_path), f)
    assert "Freeform is missing" not in (review(added, freeform=True, facts=f) or "")


def test_ff_programmatic_asks_anything_else_still_voids_the_exemption(tmp_path):
    c = _issued(tmp_path)
    for key, value in (("headline", "Changed words"), ("answer", "x"), ("type", "done"), ("title", "Other"),
                       ("what_was_done", "Edited"), ("freeform_note", "new key")):
        bad = json.loads(json.dumps(c))
        bad[key] = value
        assert not ff.is_programmatic(bad, str(tmp_path)), key
    bad = json.loads(json.dumps(c))
    bad["needs"]["replies"][0]["label"] = "Edited button"
    assert not ff.is_programmatic(bad, str(tmp_path))
    gone = json.loads(json.dumps(c))
    del gone["headline"]
    assert not ff.is_programmatic(gone, str(tmp_path))


def test_ff_programmatic_asks_the_mirrored_list_matches_the_pipelines():
    from features.pipeline import decisions
    assert tuple(ff.AGENT_MAY_ADD) == tuple(decisions.AGENT_MAY_ADD)


# ── ff-error-stop-window ─────────────────────────────────────────────────

LIMIT_TEXT = "You've hit your weekly usage limit. It resets Friday at 5pm (America/New_York)."


def test_ff_error_stop_window_freeform_imitating_an_error_does_not_skip_the_review():
    bad = card()
    bad.pop("answer")                                          # an invalid card: it must still be sent back
    bad = {"freeform": LIMIT_TEXT + " More words follow.", **bad}   # freeform is the FIRST key, inside the 400-character window
    assert review(bad, freeform=True), "freeform text switched the review off"
    assert review(bad, freeform=True, sendbacks=2)
    assert st.released_faults(msg(bad), st.HARD_CEILING, freeform=True)
    # Off-session stray key: the same.
    assert review(bad)


def test_ff_error_stop_window_real_error_stops_are_still_recognised():
    for text in ("API Error: 529 overloaded", "Error: connection reset", LIMIT_TEXT,
                 "Claude usage limit reached. Your limit resets at 5pm."):
        assert review(text, freeform=True) is None, text
        assert review(text) is None, text
    # A real stop is still recognised when a card with freeform follows it.
    assert review(LIMIT_TEXT + "\n\n" + msg(card(freeform="x"))) is None


def test_ff_error_stop_window_messages_without_freeform_are_unchanged():
    # No freeform key: the window is read exactly as before.
    for text in ("Plain prose with no card.", msg(card()), msg(card(answer=""))):
        assert st._error_stop(text) is (st._ERROR_STOP.search(text[:400]) is not None), text
    assert st._error_stop(LIMIT_TEXT) and st._error_stop("API Error: 529 overloaded")
    assert not st._error_stop(msg(card()))
    # The window text with a freeform value removed is what is read.
    assert not st._error_stop(msg({"freeform": LIMIT_TEXT, **card()}))


# ── ff-programmatic-forged-record ────────────────────────────────────────

def _issued2(tmp_path):
    from features.pipeline import cards, decisions
    run = tmp_path / "docs" / "plans" / "runs" / "r1"
    run.mkdir(parents=True)
    (run / "run.json").write_text(json.dumps({"run_id": "r1"}), encoding="utf-8")
    op = {"cmd": "pytest -q", "criterion": "tests", "baseline": False}
    c = decisions.issue(run, "check", op, build=lambda n: cards.permission_card(op, n, "Add a helper"),
                        policy="manual")["card"]
    return c, run


def _printed(c):
    return "run_check: the user must allow this command. End your turn with the card above, alone\n" + msg(c)


def _f(tmp_path, *parts):
    f = facts(user("run it"), *parts)
    f.cwd = str(tmp_path)
    return f


PIPE_CMD = "cd src/features && python -m pipeline.run_check authorize docs/plans/runs/r1 t-1"


def test_ff_programmatic_forged_record_a_genuine_pipeline_card_is_exempt(tmp_path):
    c, _ = _issued2(tmp_path)
    f = _f(tmp_path, tool("Bash", PIPE_CMD, _printed(c)))
    assert ff.is_programmatic(c, str(tmp_path), f)
    added = json.loads(json.dumps(c))
    added["asks"] = [{"ask": "run it", "state": "needs_you"}]
    assert ff.is_programmatic(added, str(tmp_path), f)
    assert "Freeform is missing" not in (review(added, freeform=True, facts=f) or "")


def test_ff_programmatic_forged_record_a_record_alone_does_not_exempt(tmp_path):
    c, _ = _issued2(tmp_path)
    assert not ff.is_programmatic(c, str(tmp_path), _f(tmp_path))                 # no transcript evidence
    assert not ff.is_programmatic(c, str(tmp_path), None)
    assert "Freeform is missing" in (review(c, freeform=True, facts=_f(tmp_path)) or "")
    # A forged file for a card the session wrote itself, nothing printed by the pipeline.
    mine = card(type="needs_you", needs={"kind": "approve", "ask": "OK?", "why": "x",
                                         "replies": [{"label": "Yes", "reply": "Yes (0a1b2c3d)"}]})
    forged = tmp_path / "docs" / "plans" / "runs" / "r2" / "decisions"
    forged.mkdir(parents=True)
    (forged / "0a1b2c3d.json").write_text(json.dumps({"nonce": "0a1b2c3d", "card": mine}), encoding="utf-8")
    assert not ff.is_programmatic(mine, str(tmp_path), _f(tmp_path))


def test_ff_programmatic_forged_record_an_echoed_card_does_not_exempt(tmp_path):
    c, _ = _issued2(tmp_path)
    echoed = tool("Bash", "echo '" + json.dumps(c) + "'", _printed(c))
    cat = tool("Read", "docs/plans/runs/r1/decisions/x.json", _printed(c))
    assert not ff.is_programmatic(c, str(tmp_path), _f(tmp_path, echoed))
    assert not ff.is_programmatic(c, str(tmp_path), _f(tmp_path, cat))


def test_ff_programmatic_forged_record_extra_differences_do_not_exempt(tmp_path):
    c, _ = _issued2(tmp_path)
    f = _f(tmp_path, tool("Bash", PIPE_CMD, _printed(c)))
    for key, value in (("headline", "Changed"), ("answer", "x"), ("extra_key", "x")):
        bad = json.loads(json.dumps(c))
        bad[key] = value
        assert not ff.is_programmatic(bad, str(tmp_path), f), key


# ── ff-off-session-stray-key-ungoverned ──────────────────────────────────

def test_ff_off_stray_key_governance_runs_on_a_stray_freeform_text():
    f = facts(user("explain the restart"), tool("Read", "src/web/x.py", "text"))
    r = review(card(freeform="All the tests pass. Want me to push it?"), facts=f) or ""
    assert "Your freeform says tests pass" in r and "handing the job back" in r
    assert "handing the job back" in (review(card(freeform="Say go and I will ship it.")) or "")
    assert "leaves the user a job" in (review(card(freeform="You can run `git clean -fd` yourself.")) or "")
    # Ceiling: an unproven claim keeps going back, as in an ON session.
    assert review(card(freeform="All the tests pass."), facts=f, sendbacks=st.MAX_SENDBACKS)


def test_ff_off_stray_key_no_communication_rules_and_nothing_changes_without_the_key():
    # No communication exemption: in an OFF session the stray text is held to the old word budget.
    long_reason = review(card(freeform="x " * 800)) or ""
    assert "freeform is 800 words" in long_reason and "Too long" in long_reason
    assert "Freeform setting is off or could not be read" in long_reason
    # No requirement and no new refusal for a harmless one, and nothing changes without the key.
    assert review(card()) is None
    assert review(card(freeform="short and harmless")) is None
    plain = review(card(headline="Want me to ship it? Say go.")) or ""
    assert "handing the job back" in plain and "Freeform" not in plain      # an ordinary field, ordinary text
    for text in (msg(card()), msg(card(answer=""))):
        assert "Freeform" not in (review(text) or "")


def test_ff_off_stray_key_the_unfinished_work_is_observed(monkeypatch):
    from tests._freeform_helpers import done
    c = done(freeform="This is deferred and still untested.")
    st.review(msg(c), continued=False, sendbacks=0)    # the ordinary rules already refuse it; the log still records it
    recs = _records()
    assert any(r["kind"] == "observed" and r["group"] == "unfinished" for r in recs)


# ── rv-retired-ungoverned ────────────────────────────────────────────────

_CLAIM_AND_HAND_BACK = "All the tests pass. Want me to push it? Say go."


def _state_review(state, text=_CLAIM_AND_HAND_BACK, sendbacks=0, monkeypatch=None):
    """The stop's verdict for a card with this freeform, in the named state."""
    f = _no_run()
    if state == "off":
        return review(card(freeform=text), facts=f, sendbacks=sendbacks) or ""
    if state == "retired":
        config(monkeypatch, freeform_emergency_disable=True)
    return review(card(freeform=text), freeform=True, facts=f, sendbacks=sendbacks) or ""


@pytest.mark.parametrize("state", ["off", "on", "retired"])
def test_rv_retired_ungoverned_truth_and_hand_off_rules_hold_in_every_state(state, monkeypatch):
    reason = _state_review(state, monkeypatch=monkeypatch)
    assert "Your freeform says tests pass" in reason, state
    assert "handing the job back" in reason, state


@pytest.mark.parametrize("state", ["off", "on", "retired"])
def test_rv_retired_ungoverned_an_unproven_claim_keeps_going_back_in_every_state(state, monkeypatch):
    assert _state_review(state, "All the tests pass.", sendbacks=st.MAX_SENDBACKS, monkeypatch=monkeypatch), state


def test_rv_retired_ungoverned_only_the_requirement_and_shape_stop_when_retired(monkeypatch):
    config(monkeypatch, freeform_emergency_disable=True)
    assert review(card(), freeform=True) is None                          # not required
    assert review(card(freeform="x " * 4000), freeform=True) is None      # no budget trap
    assert review(card(freeform=5), freeform=True) is None                # no shape check
    assert review(card(freeform="A harmless reply."), freeform=True, facts=_no_run()) is None


# ── rv-claim-hypothetical ────────────────────────────────────────────────

@pytest.mark.parametrize("text", [
    "For example, all the tests pass would be a claim.",
    "For instance, the work is pushed to main in that case.",
    "E.g. all tests pass is the kind of line a log prints.",
    "Suppose the work is pushed to main.",
    "Imagine all the tests pass.",
    "Hypothetically, all the tests pass.",
    "Say a case where all the tests pass.",
])
def test_rv_claim_hypothetical_an_explicit_example_is_not_a_claim(text):
    from engine import handoff_evidence as ev
    # Non-vacuous: without the sentence rule the same text IS read as a claim.
    assert ev.claim_problems({"checked": text}, _no_run()), text
    assert ff.claim_problems({"type": "done"}, text, _no_run()) == [], text


def test_rv_claim_hypothetical_only_the_framed_sentence_is_excused():
    f = _no_run()
    assert ff.claim_problems({"type": "done"}, "All the tests pass. For example, a log line.", f)
    assert ff.claim_problems({"type": "done"}, "For example, a log line. All the tests pass.", f)
    assert ff.claim_problems({"type": "done"}, "That is for example purposes. All the tests pass.", f)
    assert ff.claim_problems({"type": "done"}, "All the tests pass, for example.", f)   # not opening the sentence


def test_rv_claim_hypothetical_the_rule_is_in_the_docstring():
    doc = ff.strip_non_claims.__doc__.lower()
    assert "hypothetical" in doc and "accepted limit" in doc


# ── retired-enforce-loosens ──────────────────────────────────────────────

_DEFERRED = "This part is deferred and still untested."


def _unfinished_verdict(state, mode, monkeypatch):
    """The stop's reason for a done card whose freeform admits unfinished work, in the named state."""
    from tests._freeform_helpers import done
    cfg = {"freeform_unfinished_mode": mode}
    if state == "retired":
        cfg["freeform_emergency_disable"] = True
    config(monkeypatch, **cfg)
    c = done(freeform=_DEFERRED)
    return (review(c) if state == "off" else review(c, freeform=True)) or ""


@pytest.mark.parametrize("state", ["on", "retired", "off"])
def test_retired_enforce_loosens_enforce_mode_applies_in_every_state(state, monkeypatch):
    reason = _unfinished_verdict(state, "enforce", monkeypatch)
    assert "unfinished" in reason.lower(), (state, reason[:300])


@pytest.mark.parametrize("state", ["on", "retired"])
def test_retired_enforce_loosens_observe_mode_never_sends_back_a_freeform_session(state, monkeypatch):
    assert _unfinished_verdict(state, "observe", monkeypatch) == ""


def test_retired_enforce_loosens_a_judged_off_card_is_never_held_to_less(monkeypatch):
    # Off, the key is an ordinary field, so its unfinished work is refused by the ordinary rules in either mode:
    # stricter than an ON session in observe mode, never looser.
    for mode in ("observe", "enforce"):
        assert "unfinished work" in _unfinished_verdict("off", mode, monkeypatch)


# ── rv-hypothetical-semicolon ────────────────────────────────────────────

def test_rv_hypothetical_semicolon_only_the_framed_clause_is_excused():
    f = _no_run()
    assert ff.claim_problems({"type": "done"}, "For example, a log line; all the tests pass.", f)
    assert ff.claim_problems({"type": "done"}, "Suppose it is pushed to main; the work is pushed to main.", f)
    assert ff.claim_problems({"type": "done"}, "For example, all the tests pass; that is only a sample.", f) == []
    doc = ff.strip_non_claims.__doc__.lower()
    assert "semicolon" in doc and "unfinished" in doc


# ── ff-pipeline-exempt-form ──────────────────────────────────────────────

def _pipeline_exempt(tmp_path, command, *, printed=True, card_changes=None):
    """Whether a card is exempt when the session's own call ``command`` printed it (or printed nothing)."""
    base = tmp_path / uuid.uuid4().hex[:8]
    base.mkdir()
    c, _ = _issued2(base)
    if callable(command):
        command = command(c)
    f = _f(base, tool("Bash", command, _printed(c) if printed else "nothing to show"))
    card_ = json.loads(json.dumps(c))
    card_.update(card_changes or {})
    return ff.is_programmatic(card_, str(base), f)


@pytest.mark.parametrize("command", [
    # the form the harness credits: from the features folder, the bare module
    "cd C:/Users/example/proj/src/features && C:/Users/example/proj/.venv/Scripts/python.exe -m pipeline.run_check authorize docs/plans/runs/r1 t-1",
    "cd src/features && python -m pipeline.run_check execute docs/plans/runs/r1 t-1 --decision 0a1b2c3d",
    "cd src/features && python -m pipeline.deliver docs/plans/runs/r1 --request-acceptance commit",
    "cd src/features && python3 -m pipeline.deliver docs/plans/runs/r1 --decision 0a1b2c3d",
    # from the features folder, the bare module (the form the harness credits)
    "cd src/features && python -m pipeline.run_check authorize docs/plans/runs/r1 t-1",
    "cd src/features; python -m pipeline.deliver docs/plans/runs/r1",
    # the spelling the guide documents: from src, the package form (the grader credits it too)
    "cd src && python -m features.pipeline.run_check authorize docs/plans/runs/r1 t-1",
    "cd src && python -m features.pipeline.deliver docs/plans/runs/r1 --request-acceptance commit",
    # quoted interpreter, the PowerShell call operator, a leading Set-Location, an environment prefix, a pipe
    '"C:/Users/example/proj/.venv/Scripts/python.exe" -m pipeline.run_check authorize docs/plans/runs/r1 t-1',
    r'Set-Location C:\Users\example\proj\src\features; & "C:\Users\example\proj\.venv\Scripts\python.exe" -m pipeline.run_check authorize docs/plans/runs/r1 t-1',
])
def test_ff_pipeline_exempt_form_every_way_of_running_a_card_printing_program_counts(tmp_path, command):
    assert _pipeline_exempt(tmp_path, command), command


@pytest.mark.parametrize("command", [
    'echo "python -m pipeline.run_check authorize docs/plans/runs/r1 t-1"',      # a mention in a string
    "echo python -m pipeline.run_check authorize x",
    "python -c \"print('-m pipeline.run_check')\"",
    "grep -rn -m pipeline.run_check src",
    "python my_script.py -m pipeline.run_check",                                  # an argument of another script
    "cat src/features/pipeline/run_check.py",
    "python -m pipeline.attest docs/plans/runs/r1",                               # a pipeline program that prints no card
    "python -m pipeline.decisions",
    "python -m pipelines.run_check authorize x",
    "python -m not_pipeline.run_check authorize x",
    # as strict as the harness: ONE program call, nothing chained, no interpreter flags, no environment prefix
    "cat <<'EOF'\npython -m pipeline.run_check authorize docs/plans/runs/r1 t-1\nEOF",          # a heredoc body
    "cat <<EOF > note.txt\ncd src/features && python -m pipeline.deliver x\nEOF",
    "true || python -m pipeline.run_check authorize docs/plans/runs/r1 t-1; cat card.txt",   # never ran
    "false && python -m pipeline.run_check authorize docs/plans/runs/r1 t-1",
    "cd src/features && python -m pipeline.run_check authorize x t-1 | tail -5",               # a pipe
    "cd src/features && python -m pipeline.run_check authorize x t-1; python forge.py",        # a second program
    "cd src/features && python -m pipeline.run_check authorize x t-1 && cat card.txt",
    "python -m pipeline.run_check authorize x t-1 &",
    "cd src/features && python -m pipeline.run_check authorize x t-1 `cat card.txt`",
    "cd src/features && python -m pipeline.run_check authorize x $(cat card.txt)",
    "PYTHONUTF8=1 python -m pipeline.run_check authorize x t-1",                               # an environment prefix
    "cd src/features && PYTHONUTF8=1 python -u -m pipeline.run_check authorize x t-1",
    "python -u -m pipeline.run_check authorize x t-1",                                         # interpreter flags
    "python src/features/pipeline/run_check.py authorize x t-1",                               # a script path: not credited
    "cp src/features/pipeline/run_check.py /tmp/mine.py && python /tmp/mine.py authorize x t-1",   # a copied script
    "echo hi && cd src/features && python -m pipeline.run_check authorize x t-1",               # something before the cd
    "python -m xfeatures.pipeline.run_check authorize x t-1",                                  # not the features package
    "python -m features.pipeline.run_check authorize x t-1 | tail -3",                         # the package form is no looser
    "PYTHONUTF8=1 python -m features.pipeline.run_check authorize x t-1",
])
def test_ff_pipeline_exempt_form_a_mention_or_another_program_is_not_an_invocation(tmp_path, command):
    assert not _pipeline_exempt(tmp_path, command), command


def test_ff_pipeline_exempt_form_the_proof_stays_tight(tmp_path):
    good = "cd src/features && python -m pipeline.run_check authorize docs/plans/runs/r1 t-1"
    assert _pipeline_exempt(tmp_path, good)
    assert not _pipeline_exempt(tmp_path, good, printed=False)                        # the card must be in that call's output
    assert not _pipeline_exempt(tmp_path, lambda c: "echo '" + json.dumps(c) + "'")   # an echo that prints it is no call
    assert not _pipeline_exempt(tmp_path, good, card_changes={"headline": "Changed"})  # extra differences
    assert not _pipeline_exempt(tmp_path, good, card_changes={"title": "Other"})
    # A call that failed proves nothing.
    failed = tmp_path / "failed"
    failed.mkdir()
    c, _ = _issued2(failed)
    f = _f(failed, tool("Bash", good, _printed(c), error=True))
    assert not ff.is_programmatic(c, str(failed), f)


def test_ff_pipeline_exempt_form_the_list_of_card_printing_programs_matches_the_pipeline():
    """Read-only: the programs in src/features/pipeline that print a card and can be run."""
    pipe = Path(__file__).resolve().parents[1] / "src" / "features" / "pipeline"
    printing = sorted(p.stem for p in pipe.glob("*.py")
                      if "cards.fenced(" in p.read_text(encoding="utf-8") and '__name__ == "__main__"' in p.read_text(encoding="utf-8"))
    assert printing == sorted(ff.CARD_PRINTING_PROGRAMS)


# A corpus the pipeline's own rule judges: the two implementations must never drift apart.
_CORPUS = [
    "cd C:/Users/example/proj/src/features && C:/Users/example/proj/.venv/Scripts/python.exe -m pipeline.run_check authorize d t-1",
    "cd src/features && python -m pipeline.run_check execute d t-1 --decision 0a1b2c3d",
    "cd src/features && python -m pipeline.deliver d --request-acceptance commit",
    "cd src/features; python -m pipeline.deliver d",
    "python -m features.pipeline.run_check authorize d t-1",
    '"C:/p/python.exe" -m pipeline.run_check authorize d t-1',
    "& 'C:/p/python.exe' -m pipeline.run_check authorize d t-1",
    "Set-Location C:/p/src/features; & python -m pipeline.run_check authorize d t-1",
    "python -m pipeline.attest d", "python -m pipeline.decisions", "python -m pipelines.run_check x",
    "echo python -m pipeline.run_check x", 'echo "python -m pipeline.run_check x"',
    "python -c \"print('-m pipeline.run_check')\"", "grep -rn pipeline.run_check src",
    "cat <<'EOF'\npython -m pipeline.run_check x\nEOF",
    "true || python -m pipeline.run_check x; cat card.txt", "false && python -m pipeline.run_check x",
    "python -m pipeline.run_check x | tail -3", "python -m pipeline.run_check x; python forge.py",
    "python -m pipeline.run_check x && cat card.txt", "python -m pipeline.run_check x &",
    "python -m pipeline.run_check x `cat c`", "python -m pipeline.run_check x $(cat c)",
    "PYTHONUTF8=1 python -m pipeline.run_check x", "python -u -m pipeline.run_check x",
    "python src/features/pipeline/run_check.py x", "python /tmp/mine.py x",
    "echo hi && cd src/features && python -m pipeline.run_check x",
    "cd a && cd b && python -m pipeline.run_check x", "cd 'my dir' && python -m pipeline.run_check x",
    "cd $HOME && python -m pipeline.run_check x", "env X=1 python -m pipeline.run_check x",
    "python -m pipeline.run_check", "python -m pipeline.run_check x 2>&1", "python -m pipeline.run_check x > out.txt",
]


@pytest.mark.parametrize("command", _CORPUS)
def test_ff_pipeline_exempt_form_agrees_with_the_pipelines_own_rule(command):
    """Read-only: the pipeline's own judgement of the same command (imported inside the test only)."""
    from features.pipeline import transcripts
    theirs = any(transcripts.is_pipeline_call(command, m) for m in ff.CARD_PRINTING_PROGRAMS)
    assert ff.is_pipeline_invocation(command) is theirs, command
