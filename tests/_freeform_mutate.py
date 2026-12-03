"""A pytest plugin that breaks the implementation on purpose.

``tests/test_freeform_mutations.py`` runs chosen tests in a child pytest with
``-p tests._freeform_mutate`` and ``VN_FREEFORM_MUTATE=<name>``.  A test that
claims to enforce a rule must FAIL under the mutation that removes the rule;
one that passes proves nothing.  Nothing here is imported by normal runs.
"""

import os

_applied = False


def _apply(name: str) -> None:
    from engine import freeform_rules as ff
    from engine import handoff_rules as hr
    from shared import freeform as sw

    if name == "length-rules-off":                 # the length exemption's mirror: no card is ever too long
        hr.length_problems = lambda card: []
    elif name == "governance-only-when-on":        # the old gap: no truth or hand-off rule outside an ON session
        real = ff.governance_problems
        ff.governance_problems = lambda card, value, facts, state: real(card, value, facts, state) if state.on else []
        real_unproven = ff.unproven_claims
        ff.unproven_claims = lambda card, value, facts, state: real_unproven(card, value, facts, state) if state.on else []
    elif name == "strip-nothing":                  # no example, fence or quotation is ever excused
        ff.strip_non_claims = lambda text, hypothetical=False: text
    elif name == "no-hypothetical-rule":           # sentences framed as examples are scanned like any other
        real_strip = ff.strip_non_claims
        ff.strip_non_claims = lambda text, hypothetical=False: real_strip(text, False)
    elif name == "remap-hook-off":                 # the id remap forgets the capture record
        sw.copy_record = lambda old_id, new_id: None
    elif name == "stray-key-ungoverned":           # an OFF session's stray text is held to nothing
        ff.stray_governance = lambda card, facts=None: []
        ff.stray_unproven_claims = lambda card, facts, state: []
    elif name == "observe-raises":                 # the observation writer fails (never-raise is then proven)
        def boom(*a, **k):
            raise OSError("log not writable")
        sw.append_line = boom
    elif name == "observation-off":                # nothing is ever observed
        ff.observe = lambda *a, **k: None
    else:
        raise SystemExit("unknown mutation: " + name)


def pytest_runtest_call(item):
    """"writes-to-real-data": undo the autouse sandbox after it was set up, pointing Freeform's files at
    the folder named by VN_FREEFORM_REAL_DATA (a stand-in for the real data folder), as a test that
    forgot the sandbox would."""
    if os.environ.get("VN_FREEFORM_MUTATE") == "writes-to-real-data":
        from pathlib import Path
        from shared import freeform as sw
        folder = Path(os.environ["VN_FREEFORM_REAL_DATA"])
        folder.mkdir(parents=True, exist_ok=True)
        sw.STORE_PATH = folder / "session_freeform.json"
        sw.OBSERVATION_PATH = folder / "freeform_observation.jsonl"
        sw.TAB_USE_PATH = folder / "summary_tab_use.jsonl"


def pytest_runtest_setup(item):
    global _applied
    name = os.environ.get("VN_FREEFORM_MUTATE", "")
    if name == "writes-to-real-data":
        return
    if name and not _applied:
        _applied = True
        _apply(name)
