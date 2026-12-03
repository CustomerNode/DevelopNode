"""Freeform is free in how it is written, not in what it may claim or leave
undone: the governance checks that DO read its text, and the demonstration of
what they cannot see (src/engine/freeform_rules.py).  Made-up data throughout."""

import inspect
import re

import pytest

from engine import freeform_rules as ff
from engine import handoff_evidence as ev
from engine import handoff_rules as hr
from engine import smart_termination as st
from tests._freeform_helpers import (GOOD, asst, card, config, done, facts, msg, passing_run, review, tool, user)

ON = ff.State(on=True)


def with_ff(text, base=None):
    return (base or card)(freeform=text)


def reason_for(text, f=None, base=None, **kw):
    return review(with_ff(text, base), freeform=True, facts=f, **kw) or ""


# ── Claims made only in freeform are held to the session's tool calls ────

def test_scenario_gov_claims_tests_pass_with_no_run_is_sent_back():
    f = facts(user("explain the restart"), tool("Read", "src/web/x.py", "text"))
    reason = reason_for("Good news: all the tests pass now.", f)
    assert "Your freeform says tests pass" in reason and "no test run" in reason


def test_scenario_gov_claims_a_claim_with_a_matching_tool_call_is_not_sent_back():
    f = facts(user("explain the restart"), passing_run())
    assert "Your freeform says" not in reason_for("Good news: all the tests pass now.", f)


def test_scenario_gov_claims_a_failing_latest_run_contradicts_the_claim():
    bad = tool("Bash", "python3 -m pytest tests/ -q", "3 failed, 409 passed in 30.9s", error=True)
    f = facts(user("explain the restart"), bad)
    reason = reason_for("All the tests pass.", f)
    assert "Your freeform says tests pass" in reason and "latest test run" in reason


def test_scenario_gov_claims_checked_in_the_app_and_pushed():
    f = facts(user("explain the restart"), tool("Read", "src/web/x.py", "text"))
    reason = reason_for("I checked it in the real browser and it loads. Everything is pushed to origin main.", f)
    assert "checked in the app" in reason and "was pushed" in reason
    shot = tool("mcp__claude-in-chrome__computer", "screenshot of http://localhost:5050", "ok")
    push = tool("Bash", "git push origin main", "To github.com:acme/widgets.git\n   abc1234..def5678  main -> main")
    f2 = facts(user("explain the restart"), shot, push)
    assert "Your freeform says" not in reason_for(
        "I checked it in the real browser and it loads. Everything is pushed to origin main.", f2)


@pytest.mark.parametrize("text", [
    "Notes:\n```python\nprint('all the tests pass')\n```\nThat is sample output only.",          # fenced code
    "The old log read:\n> all the tests pass\nThat line is a quotation.",           # framed blockquote
    'The old report said "all the tests pass" and nothing else.',                 # quoted span
    "If the tests pass later, I will push it.",                                    # hypothetical
    "Once everything is green I will say so.",                                     # future
])
def test_scenario_gov_claims_quoted_fenced_and_hypothetical_mentions_are_ignored(text):
    f = facts(user("explain the restart"), tool("Read", "src/web/x.py", "text"))
    assert "Your freeform says" not in reason_for(text, f)


def test_scenario_gov_claims_one_problem_when_the_claim_is_also_made_elsewhere():
    f = facts(user("explain the restart"), tool("Read", "src/web/x.py", "text"))
    both = card(headline="All the tests pass after the restart fix.", freeform="All the tests pass.")
    reason = review(both, freeform=True, facts=f) or ""
    assert reason.count("no test run") == 1
    # In freeform alone it is reported once too, however many times it repeats.
    reason = reason_for("All the tests pass. I repeat: all the tests pass. Yes, all tests pass.", f)
    assert reason.count("no test run") == 1


def test_scenario_gov_claims_keep_going_back_past_the_polish_limit():
    # A claim with nothing behind it reads as verified, so it is not let through after two tries.
    f = facts(user("explain the restart"), tool("Read", "src/web/x.py", "text"))
    c = with_ff("All the tests pass now.")
    assert review(c, freeform=True, facts=f, sendbacks=st.MAX_SENDBACKS)
    assert review(c, freeform=True, facts=f, sendbacks=st.HARD_CEILING) is None
    assert st.released_faults(msg(c), st.HARD_CEILING, facts=f, freeform=True)
    # A session judged off whose card carries the text anyway is held to the same claim rule.
    assert st.released_faults(msg(c), st.HARD_CEILING, facts=f)


def test_scenario_gov_claims_without_evidence_nothing_is_claimed_or_denied():
    assert ff.claim_problems(card(), "All the tests pass.", None) == []
    assert ff.research_problems(card(), "No tools used.", None) == []


# ── The What was done / Checked direction ────────────────────────────────

def test_scenario_gov_claims_research_both_directions():
    ran_tool = facts(user("explain the restart"), tool("Read", "src/web/x.py", "text"))
    assert "Your freeform says" in reason_for("I did a web search and read three news sources.", ran_tool)
    web = facts(user("explain the restart"), tool("WebSearch", "restart second window", "results"))
    assert "Your freeform says" in reason_for("No web search was used here.", web)
    assert "Your freeform says" in reason_for("No tools were used.", ran_tool)
    # True statements pass.
    assert "Your freeform says" not in reason_for("I read the file and answered from it.", ran_tool)


# ── Decisions, approvals and jobs are not placed in freeform ──────────────

def test_scenario_gov_handing_back_a_decision_in_prose_is_enforced():
    for text in ("Want me to push it to main? Say go and I will.", "Your call: ship now or wait.",
                 "Should I start the migration?"):
        reason = reason_for(text)
        assert "handing the job back" in reason, text


def test_scenario_gov_a_job_left_to_the_user_is_enforced():
    assert "physical work pushed onto the user" in reason_for("Please unplug the router and check the cables.")
    assert "leaves the user a job" in reason_for("You can run `git worktree prune` to clean it up.")
    assert "Done card" in reason_for("I left my test server running on port 5099.", base=done)


def test_scenario_gov_a_repeated_violation_is_reported_once():
    reason = reason_for("Want me to ship it? Want me to ship it? WANT ME TO ship it?")
    assert reason.count("\"want me to\"") == 1


def test_scenario_gov_phrases_in_code_blockquotes_and_quotes_are_not_violations():
    assert "handing the job back" not in reason_for("```python\n# Want me to push?\n```")
    assert "handing the job back" not in reason_for("The old output read:\n> Want me to push?\n")
    assert "handing the job back" not in reason_for('The old output read "Want me to push?" and no longer does.')


def test_scenario_gov_freeform_cannot_replace_a_decision_or_approval():
    ask = "Which of the two layouts do you want? Say A or B and I will build it."
    undecided = card(type="needs_you", needs={"kind": "decision", "why": "It is your call."}, freeform=ask)
    reason = review(undecided, freeform=True) or ""
    assert "needs.ask" in reason and "buttons" in reason
    # The missing buttons keep going back past the polish limit, whatever freeform says.
    assert review(undecided, freeform=True, sendbacks=st.MAX_SENDBACKS)
    assert review(undecided, freeform=True, sendbacks=st.HARD_CEILING - 1)
    approve = card(type="needs_you", needs={"kind": "approve", "ask": "Approve?", "why": "x"},
                   freeform="I approve this on your behalf, going ahead.")
    assert "needs.replies" in (review(approve, freeform=True) or "")


def test_scenario_gov_freeform_cannot_cover_a_request():
    f = facts(user("rename the banner to Welcome"), asst("done"), user("and make the footer say Goodbye"))
    c = card(freeform="I renamed the banner to Welcome, exactly as you asked.")
    reason = review(c, freeform=True, facts=f) or ""
    # Both requests are reported: "asks" must carry them, and freeform does not count as covering them.
    assert "rename the banner" in reason and "footer say Goodbye" in reason


def test_scenario_gov_freeform_cannot_override_verified_evidence():
    bad = tool("Bash", "python3 -m pytest tests/ -q", "3 failed, 409 passed in 30.9s", error=True)
    f = facts(user("explain the restart"), bad)
    reason = reason_for("Some failures were noise: everything is green, all the tests pass.", f)
    assert "latest test run" in reason


def test_scenario_gov_a_strip_never_hides_a_violation_outside_the_quoted_part():
    text = 'A note says "hello". Want me to push it?'
    assert "handing the job back" in reason_for(text)


# ── Unfinished work: observation by default, enforcement behind the config ──

def test_scenario_gov_unfinished_work_is_not_enforced_in_observe_mode():
    f = None
    c = with_ff("Known limitation: the phone layout is untested and still needs a pass. Unrelated to my change.",
                base=done)
    assert review(c, freeform=True, facts=f) is None


def test_scenario_gov_unfinished_work_in_freeform_is_sent_back_once_when_enforced(monkeypatch):
    config(monkeypatch, freeform_unfinished_mode="enforce")
    c = with_ff("This is deferred: the phone layout is untested and still open.", base=done)
    reason = review(c, freeform=True) or ""
    assert "freeform unfinished" in reason and "Rewrite only your final message" in reason
    # The polish path: counted toward the limit and released after it, never added to the tab rule.
    assert review(c, freeform=True, sendbacks=st.MAX_SENDBACKS) is None


# ── What governance cannot see: demonstrated, not claimed away ───────────

def test_limit_a_prose_decision_without_a_hand_back_phrase_is_not_detected():
    # Whether prose questions belong in freeform is a policy question; no list of phrases finds them all.
    assert review(with_ff("Which of the two layouts reads better to you?"), freeform=True) is None


def test_limit_a_claim_outside_the_three_claim_kinds_is_not_detected():
    f = facts(user("explain the restart"), tool("Read", "src/web/x.py", "text"))
    assert "Your freeform says" not in reason_for("I deployed it to production and verified the migration.", f)


def test_limit_paraphrased_unfinished_work_is_not_detected(monkeypatch):
    config(monkeypatch, freeform_unfinished_mode="enforce")
    assert review(with_ff("The second half of this still needs another pass from someone.", base=done),
                  freeform=True) is None


def test_limit_a_link_in_freeform_is_not_checked(monkeypatch):
    monkeypatch.setenv("VIBENODE_LINK_CHECK", "1")
    dead = "/static/this-picture-does-not-exist-4417.png"
    assert review(with_ff("See " + dead + " for the picture."), freeform=True) is None
    bad = card(freeform="fine", links=[{"label": "The picture", "kind": "image", "url": dead}])
    assert "open to nothing" in (review(bad, freeform=True) or "")


# ── The classification is complete ───────────────────────────────────────

def _called_validators() -> set:
    names = set()
    for fn in (hr.review, ev.problems):
        src = inspect.getsource(fn)
        names |= set(re.findall(r"\b([a-z_]+_problems)\(", src))
        if "_checks(" in src:
            names.add("_checks")
    return names


def test_the_classification_names_every_validator_the_existing_review_runs():
    # governance_problems is the adapter this module adds to the existing review, not one of its validators.
    missing = sorted(_called_validators() - set(ff.CLASSIFICATION) - {"governance_problems"})
    assert not missing, ("a validator was added to the existing review without saying what Freeform does "
                         "about it (add it to freeform_rules.CLASSIFICATION): " + ", ".join(missing))


def test_every_classified_validator_exists():
    for name in ff.CLASSIFICATION:
        assert hasattr(hr, name) or hasattr(ev, name), name
