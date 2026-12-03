"""What the emergency disable does is stated the same way everywhere, and it matches the code.

The code: the requirement, the shape check, the word budgets and the observation stop; the truth and
hand-off rules and the configured unfinished-work mode keep running on any freeform text; a session
captured ON still receives the Freeform instructions; a launch while it is set is captured OFF.
"""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RULES = ROOT / "src" / "engine" / "freeform_rules.py"
KNOBS = ROOT / "src" / "web" / "engine_knobs.py"
CONFIG = ROOT / "src" / "shared" / "config.py"
SPEC = ROOT / "docs" / "plans" / "freeform-spec.md"      # a private working document: absent on a clean checkout

STALE = ("nothing about it is required, validated or observed",
         "it stops being required, validated or observed",
         "validate nothing", "instruction-driven validation", "never sent back, not validated",
         "no code runs", "no freeform code runs")


def _text(path):
    return path.read_text(encoding="utf-8")


def test_no_source_says_the_emergency_disable_stops_the_truth_rules():
    for path in (RULES, KNOBS, CONFIG):
        low = _text(path).lower()
        for phrase in STALE:
            assert phrase not in low, f"{path.name} still says {phrase!r}"


def test_the_header_and_the_knob_say_what_stops_and_what_keeps_running():
    header = " ".join(_text(RULES).split('"""')[1].lower().split())     # one line, so wrapped phrases match
    for needle in ("truth and hand-off rules", "keeps running", "still receives", "captured off"):
        assert needle in header, needle
    knob = _text(KNOBS).split('"VIBENODE_FREEFORM_DISABLE"')[1].split('("VIBENODE_FREEFORM_SESSION"')[0].lower()
    for needle in ("truth and hand-off rules", "keep"):
        assert needle in knob, needle


def test_the_spec_states_the_same_and_lists_the_accepted_limits():
    if not SPEC.exists():
        pytest.skip("the working spec is not part of a checkout")
    spec = _text(SPEC)
    low = spec.lower()
    for phrase in STALE + ("excluded from budgets, never sent back",):
        assert phrase not in low, phrase
    assert "## Accepted limits" in spec
    limits = spec.split("## Accepted limits")[1].lower()
    for needle in ("language-tagged fences", "example and quotation framing", "programmatic-card proof",
                   "same user", "emergency-disable window", "error-stop window"):
        assert needle in limits, needle
