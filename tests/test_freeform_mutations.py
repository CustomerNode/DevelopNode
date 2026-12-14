"""Mutation guard: the Freeform tests must be able to fail.

A test that passes whether or not the rule it names is enforced proves nothing.
For each rule below, the implementation is broken on purpose in a child pytest
(``tests/_freeform_mutate.py``, or an altered copy of ``last-card.js``) and the
tests that claim to enforce the rule must fail.  The same tests are run first
without the mutation and must pass, so a failure is caused by the break.
Static checks keep waits on conditions and tautologies out of the Freeform tests.
"""

import ast
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "src" / "web" / "static" / "js" / "last-card.js"

V = "tests/test_freeform_validation.py::"
H = "tests/test_freeform_hardening.py::"
S = "tests/test_freeform_switch.py::"
O = "tests/test_freeform_observation.py::"
T = "tests/test_freeform_tab_use.py::"

#: mutation name -> the tests that must fail under it
PYTHON_MUTATIONS = {
    "length-rules-off": [
        V + "test_scenario_exclusion_isolated_a_long_other_field_is_refused[headline]",
        V + "test_scenario_exclusion_isolated_a_long_other_field_is_refused[answer]",
        V + "test_scenario_exclusion_isolated_a_long_other_field_is_refused[context]",
        V + "test_scenario_exclusion_isolated_nested_freeform_is_counted",
        V + "test_scenario_exclusion_isolated_full_answer_keeps_its_cap",
        V + "test_scenario_exclusion_isolated_finding_freeform_is_not_the_field",
    ],
    "governance-only-when-on": [
        H + "test_rv_retired_ungoverned_truth_and_hand_off_rules_hold_in_every_state[retired]",
        H + "test_rv_retired_ungoverned_an_unproven_claim_keeps_going_back_in_every_state[retired]",
    ],
    "strip-nothing": [
        H + "test_rv_claim_hypothetical_an_explicit_example_is_not_a_claim[Suppose the work is pushed to main.]",
    ],
    "no-hypothetical-rule": [
        H + "test_rv_claim_hypothetical_an_explicit_example_is_not_a_claim[Suppose the work is pushed to main.]",
        H + "test_rv_claim_hypothetical_an_explicit_example_is_not_a_claim[Imagine all the tests pass.]",
        H + "test_rv_claim_hypothetical_an_explicit_example_is_not_a_claim[Hypothetically, all the tests pass.]",
    ],
    "remap-hook-off": [
        S + "test_scenario_capture_fixed_the_remap_hook_copies_the_record",
    ],
    "stray-key-ungoverned": [
        H + "test_ff_off_stray_key_governance_runs_on_a_stray_freeform_text",
    ],
    "observation-off": [
        O + "test_scenario_observe_no_sendback_concealment_passes_and_is_logged",
        O + "test_scenario_observe_no_sendback_an_off_session_with_a_key_is_observed",
    ],
    "observe-raises": [
        O + "test_scenario_observe_no_sendback_concealment_passes_and_is_logged",
    ],
}

JS_MUTATIONS = {
    # a card far below the fold counts as seen
    "visibility-rule-removed": ("if (visible(en)) {", "if (true) {",
                                [T + "test_scenario_tab_use_no_content_a_card_below_the_fold_is_not_an_impression"]),
    # the one-second dwell is gone: a card that flashed past counts
    "dwell-removed": ("}, 1000);\n            } else if (card._vnImpT)", "}, 0);\n            } else if (card._vnImpT)",
                      [T + "test_scenario_tab_use_no_content_a_card_scrolled_away_before_a_second_is_not_an_impression"]),
}


def _child(node_ids, mutation="", js=None, timeout=240, extra_env=None):
    env = {**os.environ, "VIBENODE_TEST_SERIAL": "1", **(extra_env or {})}
    env.pop("VN_FREEFORM_MUTATE", None)
    env.pop("VN_LASTCARD_JS", None)
    if mutation:
        env["VN_FREEFORM_MUTATE"] = mutation
    if js:
        env["VN_LASTCARD_JS"] = str(js)
    cmd = [sys.executable, "-m", "pytest", "-p", "tests._freeform_mutate", "-rfEs", "--no-header", "-q", *node_ids]
    r = subprocess.run(cmd, cwd=str(ROOT), env=env, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout)
    return r.stdout + r.stderr


def _all_skipped(out: str, count: int) -> str:
    """The first skip reason when the child run skipped all ``count`` tests it was given, else ''.
    The child prints no totals line, so count its ``SKIPPED [n]`` report lines (-rs)."""
    lines = out.splitlines()
    if any(line.startswith(("FAILED ", "ERROR ", "PASSED ")) for line in lines):
        return ""
    reasons = [line for line in lines if line.startswith("SKIPPED [")]
    n = sum(int(m.group(1)) for m in (re.match(r"SKIPPED \[(\d+)\]", line) for line in reasons) if m)
    return reasons[0] if reasons and n >= count else ""


def _failed(out: str, node_id: str) -> bool:
    return any(line.startswith(("FAILED " + node_id, "ERROR " + node_id)) for line in out.splitlines())


def _unique(groups):
    seen = []
    for ids in groups:
        for i in ids:
            if i not in seen:
                seen.append(i)
    return seen


@pytest.fixture(scope="module")
def unmutated():
    """The same tests with nothing broken: they must all pass, or a failure below proves nothing."""
    ids = _unique(list(PYTHON_MUTATIONS.values()) + [v[2] for v in JS_MUTATIONS.values()])
    return _child(ids)


@pytest.mark.parametrize("mutation", sorted(PYTHON_MUTATIONS))
def test_the_tests_fail_when_the_rule_is_broken(mutation, unmutated):
    for node in PYTHON_MUTATIONS[mutation]:
        assert not _failed(unmutated, node), f"{node} fails even with nothing broken:\n{unmutated[-1500:]}"
        assert "not found" not in unmutated.lower(), f"a test named here does not exist:\n{unmutated[-1500:]}"
    out = _child(PYTHON_MUTATIONS[mutation], mutation)
    for node in PYTHON_MUTATIONS[mutation]:
        assert _failed(out, node), f"{node} still passes with the rule broken ({mutation}); it proves nothing:\n{out[-1500:]}"


@pytest.mark.parametrize("mutation", sorted(JS_MUTATIONS))
def test_the_tab_use_tests_fail_when_the_card_script_is_broken(mutation, tmp_path, unmutated):
    old, new, nodes = JS_MUTATIONS[mutation]
    src = JS.read_text(encoding="utf-8")
    src = src.replace("\r\n", "\n")
    assert src.count(old) == 1, f"the script no longer holds the line this mutation breaks: {old!r}"
    broken = tmp_path / "last-card-broken.js"
    broken.write_text(src.replace(old, new), encoding="utf-8")
    for node in nodes:
        assert not _failed(unmutated, node), node
    out = _child(nodes, js=broken)
    skipped = _all_skipped(out, len(nodes))
    if skipped:  # no browser on this machine: the tab use tests could not run, so they prove nothing either way
        pytest.skip(f"the tab use tests were skipped here: {skipped[:120]}")
    for node in nodes:
        assert _failed(out, node), f"{node} still passes with the script broken ({mutation}):\n{out[-1500:]}"


def test_the_residue_guard_fails_when_a_test_writes_to_the_real_data_folder(tmp_path):
    """The stand-in for the real data folder is a scratch folder, so nothing real is touched."""
    stand_in = tmp_path / "data"
    nodes = ["tests/test_freeform_residue.py::test_the_freeform_files_are_sandboxed_for_every_test",
             "tests/test_freeform_residue.py::test_the_writers_leave_the_real_data_folder_alone"]
    env = {"VN_FREEFORM_REAL_DATA": str(stand_in)}
    control = _child(nodes, extra_env=env)
    assert not any(_failed(control, n) for n in nodes), control[-1500:]
    out = _child(nodes, "writes-to-real-data", extra_env=env)
    for node in nodes:
        assert _failed(out, node), f"{node} still passes when Freeform's files are in the real data folder:\n{out[-1500:]}"
    assert any(stand_in.iterdir()), "the mutation wrote nothing, so it simulated nothing"


# ── Static guards on the Freeform tests themselves ───────────────────────

FREEFORM_TESTS = sorted((ROOT / "tests").glob("test_freeform_*.py"))


def test_the_tab_use_tests_never_wait_on_a_clock():
    """The beacon stub answers asynchronously: a fixed wait is a race under load."""
    tree = ast.parse((ROOT / "tests" / "test_freeform_tab_use.py").read_text(encoding="utf-8"))
    bad = [n.lineno for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
           and n.func.attr in ("wait_for_timeout", "sleep")]
    assert not bad, f"fixed waits at lines {bad}: wait_for_function on a condition instead"


def test_no_freeform_test_asserts_something_that_cannot_fail():
    """``assert x or True``, ``assert a is None or <anything that also returns None>`` and a comparison
    of a value with itself accept every outcome."""
    problems = []
    for path in FREEFORM_TESTS:
        if path.name == "test_freeform_mutations.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Assert):
                continue
            test = node.test
            if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.Or):
                if any(isinstance(v, ast.Constant) and v.value is True for v in test.values):
                    problems.append(f"{path.name}:{node.lineno}: `or True`")
                if any(isinstance(v, ast.Compare) and isinstance(v.ops[0], ast.Is) and
                       isinstance(v.comparators[0], ast.Constant) and v.comparators[0].value is None
                       for v in test.values):
                    problems.append(f"{path.name}:{node.lineno}: `is None or ...` accepts both outcomes")
            if isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.ops[0], ast.Eq):
                if ast.dump(test.left) == ast.dump(test.comparators[0]):
                    problems.append(f"{path.name}:{node.lineno}: a value compared with itself")
            if (isinstance(test, ast.Compare) and isinstance(test.ops[0], ast.IsNot)
                    and isinstance(test.comparators[0], ast.Constant) and test.comparators[0].value is None
                    and isinstance(test.left, ast.Call) and ast.unparse(test.left.func).endswith("governance_problems")):
                problems.append(f"{path.name}:{node.lineno}: governance_problems always returns a list")
    assert not problems, "\n".join(problems)


def test_every_observation_test_starts_from_an_empty_cache():
    """The observation cache is process-global: the autouse fixture must clear it."""
    text = (ROOT / "tests" / "conftest.py").read_text(encoding="utf-8")
    assert "_observed" in text and "clear()" in text.split("def _isolate_freeform")[1].split("@pytest.fixture")[0]
