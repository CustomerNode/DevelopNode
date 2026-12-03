"""Freeform: what is required, what is checked about its shape, and what the
send-back teaches (src/engine/freeform_rules.py).

Communication exemptions apply to the top-level ``freeform`` string and to
nothing else; everything here is made-up data.  Test names carry the scenario
they cover (``test_scenario_<id>_...``)."""

import json
import re

import pytest

from engine import freeform_rules
from engine import handoff_check as hc
from engine import handoff_rules as hr
from engine import smart_termination as st
from engine.freeform_rules import ABSENT, State
from tests._freeform_helpers import (GOOD, LONG_FREEFORM, card, config, done, facts, msg, review, tool, user)

ON = State(on=True)


def _words(text):
    return len(text.split())


# ── Communication rules never reach freeform, and only freeform ──────────

def _finding(**over):
    f = {"what": "A stale cache", "risk": "Old pages may show", "recommend": "Clear it",
         "answer": "A cache holds old pages and may show them to people.",
         "explained": ("## What it is\nA store of saved pages sits between the app and the people using it, and "
                       "it can keep showing an old page after the real one changed.\n\n## What to do\nClear it "
                       "once, and check that new pages show up as soon as they change."),
         "full_answer": "## Detail\nThe store keeps pages for a day."}
    f.update(over)
    return f


def _too_long(reason, where, whole_card=True):
    """The specific refusal: THIS field over its own cap, and (when the card as a whole is over
    too) the total.  A card that fits overall but has a line over its cap says so in other words."""
    lead = "Too long: the card is" if whole_card else "over their own cap"
    return lead in reason and re.search(rf"{re.escape(where)} is \d+ words \(limit \d+\)", reason) is not None


def test_scenario_exclusion_isolated_freeform_alone_may_be_long():
    assert _words(LONG_FREEFORM) > 120
    assert review(card(freeform=LONG_FREEFORM), freeform=True) is None
    assert review(done(freeform=LONG_FREEFORM), freeform=True) is None


@pytest.mark.parametrize("where", ["headline", "answer", "context"])
def test_scenario_exclusion_isolated_a_long_other_field_is_refused(where):
    # A valid freeform is present, so the refusal can only come from the length rules on the other field.
    reason = review(card(freeform="A short chat reply.", **{where: LONG_FREEFORM}), freeform=True) or ""
    assert "Freeform is missing" not in reason and "Freeform is empty" not in reason
    assert _too_long(reason, where), reason[:600]
    # Without the long field the same card passes: the freeform is not what is refused.
    assert review(card(freeform="A short chat reply."), freeform=True) is None


def test_scenario_exclusion_isolated_nested_freeform_is_counted():
    nested = card(freeform="A short chat reply.", needs={**GOOD["needs"], "freeform": LONG_FREEFORM})
    reason = review(nested, freeform=True) or ""
    assert _too_long(reason, "needs.freeform"), reason[:600]


def test_scenario_exclusion_isolated_full_answer_keeps_its_cap():
    big_full = " ".join(["word"] * 450)
    reason = review(card(freeform="A short chat reply.", full_answer=big_full), freeform=True) or ""
    assert "Full (full_answer) is 450 words; the limit is 400" in reason, reason[:600]


def test_scenario_exclusion_isolated_finding_freeform_is_not_the_field():
    base = done(freeform="A short chat reply.", finding=_finding())
    assert hr.finding_problems(base) == []                      # the finding itself is valid
    assert review(base, freeform=True) is None                  # and the card passes as it is
    leaky = done(freeform="A short chat reply.", finding=_finding(freeform=LONG_FREEFORM))
    reason = review(leaky, freeform=True) or ""
    assert _too_long(reason, "finding.freeform", whole_card=False), reason[:600]


def test_scenario_exclusion_isolated_freeform_is_in_no_budget():
    # 3,000 words in freeform: the card's total, line caps, list cap and Full cap all unchanged.
    huge = "A plain sentence of ordinary words. " * 600
    assert review(card(freeform=huge), freeform=True) is None
    assert review(done(freeform=huge), freeform=True) is None
    # The self-check prints the card's count without it and shows a "not counted" row.
    res = hc.check(json.dumps(card(freeform=huge)), freeform=True)
    assert res["ok"] and res["words"] == hr.card_words(card())
    assert ("freeform", _words(huge), False, None) in res["table"]


def test_scenario_exclusion_isolated_freeform_never_satisfies_another_requirement():
    # No Short, no Plain words, no Full, no ask: a long freeform fixes none of them.
    for missing, needle in (("answer", '"answer"'), ("full_answer", '"full_answer"'), ("explained", '"explained"')):
        c = card(freeform=LONG_FREEFORM)
        c.pop(missing)
        reason = review(c, freeform=True)
        assert reason and needle in reason, missing
    thin = card(freeform=LONG_FREEFORM, explained="too short")
    reason = review(thin, freeform=True)
    assert reason and "explained" in reason
    # A card with a long freeform and no type is still reported for its type.
    c = card(freeform=LONG_FREEFORM)
    c.pop("type")
    reason = review(c, freeform=True)
    assert reason and "type" in reason
    # And freeform is judged only by the stop's tab rule at the ceiling: a missing Short goes back.
    c = card(freeform=LONG_FREEFORM)
    c.pop("answer")
    assert review(c, freeform=True, sendbacks=st.MAX_SENDBACKS)


# ── The requirement table ────────────────────────────────────────────────

@pytest.mark.parametrize("kind", ["done", "needs_you", "blocked", "deliverable", "explain"])
def test_scenario_requirement_table_required_types(kind):
    assert freeform_rules.freeform_problems({"type": kind}, ABSENT, ON), kind
    assert freeform_rules.freeform_problems({"type": kind}, "hello", ON) == []


def test_scenario_requirement_table_working_missing_and_invalid_types_are_not_required():
    assert freeform_rules.freeform_problems({"type": "working"}, ABSENT, ON) == []
    assert freeform_rules.freeform_problems({"type": "nonsense"}, ABSENT, ON) == []
    assert freeform_rules.freeform_problems({}, ABSENT, ON) == []
    # Present on a working card: still shape-checked.
    assert freeform_rules.freeform_problems({"type": "working"}, "   ", ON)
    assert freeform_rules.freeform_problems({"type": "working"}, "fine", ON) == []


def test_scenario_requirement_table_off_and_retired_require_nothing():
    for state in (freeform_rules.OFF, State(retired=True)):
        assert freeform_rules.freeform_problems({"type": "done"}, ABSENT, state) == []
        assert freeform_rules.freeform_problems({"type": "done"}, 5, state) == []


def test_scenario_requirement_table_end_to_end_missing_is_sent_back_past_the_polish_limit():
    reason = review(card(), freeform=True)
    assert reason and "Freeform is missing" in reason
    # A missing tab keeps going back to the ceiling, like the other three.
    assert review(card(), freeform=True, sendbacks=st.MAX_SENDBACKS)
    assert review(card(), freeform=True, sendbacks=st.HARD_CEILING - 1)
    assert review(card(), freeform=True, sendbacks=st.HARD_CEILING) is None


@pytest.mark.parametrize("bad,first", [
    ("", "Freeform is empty"), ("  \n\t ", "Freeform is empty"),
    (None, "Freeform must be a JSON string (got null)"), (5, "(got number)"), (True, "(got boolean)"),
    (["a"], "(got list)"), ({"a": 1}, "(got object)"),
])
def test_scenario_requirement_table_shape(bad, first):
    reason = review(card(freeform=bad), freeform=True)
    assert reason and first in reason


def test_scenario_requirement_table_nothing_but_shape_is_checked():
    for ok in ("x", "one word", "Ünïcödé 日本語 \\ \"quoted\" `code` <b>html</b>", "- a\n- b", "{\"json\": true}"):
        assert freeform_rules.freeform_problems({"type": "done"}, ok, ON) == [], ok


def test_scenario_requirement_table_the_card_cannot_exempt_itself():
    # Nothing in the card's own content changes the requirement.
    c = card(note="freeform not required", needs={**GOOD["needs"], "freeform": "present here instead"})
    assert "Freeform is missing" in (review(c, freeform=True) or "")


# ── Code Pipeline cards (matched to the pipeline's own record) ───────────

def _pipeline_card(tmp_path):
    from features.pipeline import cards, decisions
    run = tmp_path / "docs" / "plans" / "runs" / "r1"
    run.mkdir(parents=True)
    (run / "run.json").write_text(json.dumps({"run_id": "r1"}), encoding="utf-8")
    op = {"cmd": "pytest -q", "criterion": "tests", "baseline": False}
    rec = decisions.issue(run, "check", op, build=lambda n: cards.permission_card(op, n, "Add a helper"),
                          policy="manual")
    return rec["card"]


def test_scenario_requirement_table_a_pipeline_card_matched_to_its_record_is_never_rejected(tmp_path):
    c = _pipeline_card(tmp_path)
    f = facts(user("run it"), tool("Bash", "cd src/features && python -m pipeline.run_check authorize docs/plans/runs/r1 t-1",
                                  "```handoff\n" + json.dumps(c) + "\n```"))
    f.cwd = str(tmp_path)
    assert freeform_rules.is_programmatic(c, str(tmp_path), f)
    assert "Freeform is missing" not in (review(c, freeform=True, facts=f) or "")
    # A look-alike with one word changed has no record and is not exempt.
    fake = json.loads(json.dumps(c))
    fake["headline"] = fake["headline"] + " (edited)"
    assert not freeform_rules.is_programmatic(fake, str(tmp_path), f)
    assert "Freeform is missing" in (review(fake, freeform=True, facts=f) or "")
    # The same replies with no record anywhere: not exempt.
    assert not freeform_rules.is_programmatic(c, str(tmp_path.parent / "elsewhere-with-no-runs"), f)
    # Unknown folder: not exempt.
    assert not freeform_rules.is_programmatic(c, "", f)
    # The record alone, with nothing printed by the pipeline in this session's transcript, is not enough.
    assert not freeform_rules.is_programmatic(c, str(tmp_path))


# ── Send-backs teach a session that never saw the instructions ───────────

@pytest.mark.parametrize("bad", [ABSENT, "", "  ", 7, None, ["x"]])
def test_scenario_sendback_teaches_every_variant(bad):
    c = card()
    if bad is not ABSENT:
        c["freeform"] = bad
    reason = review(c, freeform=True)
    assert reason
    low = reason.lower()
    # What it is, how to supply it, that the exceptions are for freeform only, what stays in force.
    assert "fourth version" in low and "after short, plain words and full" in low
    assert "first key" in low and "json string" in low and "\\n" in reason
    assert "in freeform alone" in low and "no length limit" in low
    assert "every other field keeps its limits" in low
    assert "whatever you say you did must be true" in low
    assert "unfinished work" in low and "decisions" in low and "approvals" in low and "authorization" in low
    assert "rewrite only your final message" in low


def test_scenario_sendback_teaches_in_the_instruction_block_too():
    block = freeform_rules.INSTRUCTION_BLOCK
    for needle in ("freeform only", "first key", "JSON string", "whatever you say you did must be true",
                   "unfinished work, decisions, approvals and authorization stay where the card's rules put them",
                   "not a second summary and not a longer Full"):
        assert needle in block, needle


def test_scenario_sendback_teaches_a_raw_line_break_gets_the_freeform_parse_hint():
    raw = '```handoff\n{"type": "explain", "freeform": "line one\nline two"}\n```'
    on = review(raw, freeform=True)
    assert on and "not valid JSON" in on and "written as \\n and \\\"" in on
    off = review(raw)
    assert off and "not valid JSON" in off and "written as \\n" not in off
    # A parse failure that never mentions freeform gets no hint, on or off.
    other = '```handoff\n{"type": "explain", "headline": "a\nb"}\n```'
    assert "freeform" not in (review(other, freeform=True) or "").split("\n\n")[0]
    # A raw fence line inside the string is reported with the same hint.
    fenced = '```handoff\n{"type": "explain", "freeform": "before\n```\nafter"}\n```'
    assert freeform_rules.PARSE_HINT in review(fenced, freeform=True)


def test_scenario_sendback_teaches_off_session_gets_none_of_it():
    # Off: a non-string freeform key is nothing to a session that never had the feature, and the
    # requirement text is never sent to it.
    assert review(card(freeform=5)) is None
    assert "Freeform is missing" not in (review(card(freeform=5, headline="word " * 200)) or "")   # only the stray-key notice


# ── Skeleton, instructions and the self-check ────────────────────────────

def test_scenario_skeleton_puts_freeform_first_and_only_when_on():
    on = hc.skeleton("explain", freeform=True)
    assert list(on)[0] == "freeform" and on["freeform"] == freeform_rules.SKELETON_PLACEHOLDER
    assert "freeform" not in hc.skeleton("explain")
    assert "freeform" not in hc.skeleton("explain", freeform=False)
    assert "freeform" not in hc.skeleton("working", freeform=True)   # working carries none
    assert {k: v for k, v in on.items() if k != "freeform"} == hc.skeleton("explain")
    text = hc.start_text("explain", freeform=True)
    assert freeform_rules.PREAMBLE_LINE in text
    assert freeform_rules.PREAMBLE_LINE not in hc.start_text("explain")


def test_scenario_instructions_put_the_block_before_the_schema_and_leave_the_rest_alone():
    base = st.INSTRUCTIONS
    on = st.instructions_for(True)
    assert st.instructions_for(False) == base
    assert on.replace(freeform_rules.INSTRUCTION_BLOCK + "\n\n", "") == base
    assert on.index(freeform_rules.INSTRUCTION_BLOCK) < on.index("```handoff\n")
    assert "freeform only" in on
    # No acceptance target ever reaches a session.
    for word in ("1.5", "10%", "5%", "median", "A/B", "observation", "observe"):
        assert word not in freeform_rules.INSTRUCTION_BLOCK, word


def test_scenario_check_and_hook_agree_self_check_equals_stop(monkeypatch):
    from shared import freeform as sw
    cases = [card(), card(freeform=LONG_FREEFORM), card(freeform=""), card(freeform="Want me to ship it?"),
             card(freeform=LONG_FREEFORM, answer=LONG_FREEFORM)]
    for c in cases:
        draft = json.dumps(c)
        stop = st.review(hc.as_message(draft), continued=False, sendbacks=0, self_check=False, freeform=True)
        assert hc.check(draft, freeform=True)["reason"] == stop
        # The CLI's environment is how the check learns the switch.
        monkeypatch.setenv(sw.ENV_SESSION, "1")
        assert hc.check(draft)["reason"] == stop
        monkeypatch.delenv(sw.ENV_SESSION)
        off = st.review(hc.as_message(draft), continued=False, sendbacks=0, self_check=False)
        assert hc.check(draft)["reason"] == off


def test_scenario_check_and_hook_agree_the_settings_file_hook(monkeypatch):
    from engine import smart_termination_hook as hook
    from shared import freeform as sw
    monkeypatch.setattr(hook, "_ours", lambda data: True)
    monkeypatch.setattr(hook, "_pref_on", lambda: True)
    monkeypatch.setattr(hook, "_engine_runs_it", lambda: False)
    monkeypatch.setattr(hook, "_has_queued", lambda sid: False)
    data = {"hook_event_name": "Stop", "last_assistant_message": msg(card()), "session_id": "hook-sid-1",
            "cwd": ""}
    # A CLI without the session's environment name judges exactly as before.
    assert hook.handle(dict(data)) is None
    # With it, the same rules as the stop.
    monkeypatch.setenv(sw.ENV_SESSION, "1")
    out = hook.handle(dict(data, session_id="hook-sid-2"))
    assert out and out["decision"] == "block" and "Freeform is missing" in out["reason"]
    # The emergency disable overrides it in the hook too.
    config(monkeypatch, freeform_emergency_disable=True)
    assert hook.handle(dict(data, session_id="hook-sid-3")) is None
    # And its start-of-session instructions follow the same switch.
    config(monkeypatch)
    assert "FREEFORM." in hook._instructions()
    monkeypatch.delenv(sw.ENV_SESSION)
    assert hook._instructions() == st.INSTRUCTIONS
