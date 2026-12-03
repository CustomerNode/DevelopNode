"""Freeform changes nothing for anything but the freeform field.

* With the switch OFF, the stop, the instructions, the skeleton, the self-check
  and the word table are byte for byte what the committed rules produce (the
  committed tree is extracted from git and run on the same corpus).
* With it ON, benign freeform text changes no verdict about any other field:
  the existing review sees the card without the key.
* Secondary structures, historical cards and Code Pipeline cards are untouched.
"""

import copy
import io
import json
import subprocess
import sys
import tarfile
import textwrap
from pathlib import Path

import pytest

from engine import freeform_rules as ff
from engine import handoff_check as hc
from engine import handoff_rules as hr
from engine import smart_termination as st
from engine import smart_termination_live as live
from tests._freeform_helpers import GOOD, LONG_FREEFORM, card, config, done, msg, review

ROOT = Path(__file__).resolve().parents[1]


def _corpus() -> list:
    """Real-shape cards: passing, long, thin, each kind, with and without a stray freeform key."""
    # A card with a top-level freeform key is left out: on an off session it now gets one extra
    # sentence naming the cause (tests/test_freeform_hardening.py), the only OFF difference by design.
    cards = [card(), done(),
             card(headline=LONG_FREEFORM), card(answer=""), card(explained="short"), done(watch_for=["one caveat: untested"]),
             card(type="working", needs={"kind": "none", "why": "A job runs.", "next": "I report back.",
                                         "eta_minutes": 5}),
             card(type="needs_you", needs={"kind": "decision", "why": "Pick one."}),
             card(type="needs_you", needs={"kind": "approve", "ask": "Approve the change?", "why": "It ships.",
                                           "replies": [{"label": "Approve", "reply": "Approve"}]}),
             card(type="blocked", needs={"kind": "none", "why": "Blocked by a missing login.", "next": "Wait."}),
             card(type="deliverable", deliverable={"kind": "email", "title": "Note", "body": "Hello there."}),
             card(headline="Want me to ship it? Say go."), card(type="nonsense"), {"type": "done"}]
    popup = card()
    popup["finding"] = {"what": "A thing", "risk": "A risk", "recommend": "Look", "answer": "Short.",
                        "explained": "Plain.", "full_answer": "Full.", "freeform": "not a tab"}
    cards.append(popup)
    return cards


_SCRIPT = textwrap.dedent(r"""
    import json, os, pathlib, sys
    sys.path.insert(0, sys.argv[1])
    # This child is not covered by the test run's sandbox: Freeform's local files go to a scratch folder.
    try:
        from shared import freeform as _sw
        _sw.STORE_PATH = pathlib.Path(sys.argv[3]) / "session_freeform.json"
        _sw.OBSERVATION_PATH = pathlib.Path(sys.argv[3]) / "freeform_observation.jsonl"
        _sw.TAB_USE_PATH = pathlib.Path(sys.argv[3]) / "summary_tab_use.jsonl"
    except ImportError:      # the committed rules before Freeform existed
        pass
    from engine import smart_termination as st, handoff_check as hc, handoff_rules as rules
    cards = json.load(open(sys.argv[2], encoding="utf-8"))
    def message(c): return "```handoff\n" + json.dumps(c) + "\n```"
    out = {"instructions": st.INSTRUCTIONS, "rules_instructions": rules.INSTRUCTIONS}
    out["skeleton"] = {k: hc.skeleton(k) for k in ("done", "explain", "needs_you", "working", "blocked", "deliverable")}
    out["start_text"] = {k: hc.start_text(k) for k in ("done", "explain", "needs_you")}
    out["reviews"] = [[st.review(message(c), continued=False, sendbacks=n, self_check=False) for n in (0, 2, 4, 5)] for c in cards]
    out["stop"] = [st.review(message(c), continued=False, sendbacks=0) for c in cards]
    out["checks"] = []
    for c in cards:
        r = hc.check(json.dumps(c))
        out["checks"].append({k: r[k] for k in ("ok", "words", "limit", "reason", "table")})
    out["words"] = [[rules.word_table(c), rules.card_words(c)] for c in cards]
    out["tabs"] = [[st.tab_problems(c), st.released_faults(message(c), 5)] for c in cards]
    out["no_card"] = [st.review(t, continued=False, sendbacks=0, self_check=False) for t in ("no card", "```handoff\n{bad\n```")]
    print(json.dumps(out, sort_keys=True))
""")

_ENV = {"VIBENODE_LINK_CHECK": "0", "VIBENODE_SIGNIN_CHECK": "0", "VIBENODE_CARD_PICTURES": "0",
        "VIBENODE_HANDOFF_SELF_CHECK": "0"}


def _run(src: Path, corpus: Path, work: Path) -> str:
    script = work / "corpus_run.py"
    script.write_text(_SCRIPT, encoding="utf-8")
    import os
    env = {**os.environ, **_ENV}
    for k in ("VIBENODE_FREEFORM_SESSION", "VIBENODE_FREEFORM_DISABLE"):
        env.pop(k, None)
    scratch = work / "freeform-data"
    scratch.mkdir(exist_ok=True)
    r = subprocess.run([sys.executable, str(script), str(src), str(corpus), str(scratch)], capture_output=True, text=True,
                       cwd=str(work), env=env, timeout=300, encoding="utf-8")
    assert r.returncode == 0, r.stderr[-3000:]
    text = r.stdout.strip()
    # The self-check command carries the tree's own path: compare the rest.
    for form in (str(src), str(src).replace("\\", "/"), json.dumps(str(src))[1:-1]):
        text = text.replace(form, "<SRC>")
    return text


def _committed_tree(into: Path) -> Path:
    r = subprocess.run(["git", "-C", str(ROOT), "archive", "--format=tar", "HEAD", "src/engine", "src/shared"],
                       capture_output=True, timeout=120)
    if r.returncode != 0:
        pytest.skip("git archive is not available here: " + r.stderr.decode("utf-8", "replace")[:200])
    with tarfile.open(fileobj=io.BytesIO(r.stdout)) as tf:
        tf.extractall(into)
    return into / "src"


def test_scenario_off_identical_to_the_committed_rules_over_a_corpus(tmp_path):
    old = _committed_tree(tmp_path / "head")
    if (old / "engine" / "freeform_rules.py").exists():
        pytest.skip("the committed rules already hold Freeform: nothing older to compare with")
    corpus = tmp_path / "corpus.json"
    corpus.write_text(json.dumps(_corpus()), encoding="utf-8")
    before = _run(old, corpus, tmp_path)
    after = _run(ROOT / "src", corpus, tmp_path)
    assert json.loads(after).keys() == json.loads(before).keys()
    for key in json.loads(before):
        assert json.loads(after)[key] == json.loads(before)[key], f"{key} changed with the switch off"
    assert after == before


def test_scenario_off_identical_a_stray_key_is_an_ordinary_unknown_key():
    # Off, "freeform" is judged exactly as any other extra key with the same text, and a refusal
    # carries one extra closing sentence naming the cause.
    from engine.freeform_rules import STRAY_NOTICE
    for text in ("a stray key", LONG_FREEFORM):
        a = review(card(freeform=text))
        b = review(card(zzz_note=text))
        if b is None:
            assert a is None
            continue
        assert a.endswith("\n\n" + STRAY_NOTICE)
        assert a[:-len("\n\n" + STRAY_NOTICE)].replace("freeform", "zzz_note") == b
    assert review(card(freeform="x")) is None
    # Nested freeform keys are ordinary even when the session has the switch on.
    nested = card(freeform="fine", needs={**GOOD["needs"], "freeform": "a stray inside needs"})
    assert review(nested, freeform=True) == review(card(freeform="fine", needs={**GOOD["needs"], "zzz": "a stray inside needs"}),
                                                   freeform=True)


def test_scenario_off_identical_nothing_is_added_to_the_text_a_session_sees():
    assert st.instructions_for(False) is st.INSTRUCTIONS or st.instructions_for(False) == st.INSTRUCTIONS
    assert "FREEFORM" not in st.INSTRUCTIONS and "freeform" not in st.INSTRUCTIONS
    assert "freeform" not in json.dumps(hc.skeleton("explain")) and "freeform" not in hc.start_text("done")
    assert "freeform" not in hr.INSTRUCTIONS


def test_scenario_off_identical_the_off_check_is_the_stop():
    for c in _corpus():
        draft = json.dumps(c)
        assert hc.check(draft)["reason"] == st.review(hc.as_message(draft), continued=False, sendbacks=0,
                                                      self_check=False)


# ── ON: benign freeform changes no verdict about any other field ─────────

def test_on_with_benign_freeform_every_existing_verdict_is_the_off_verdict_on_the_rest_of_the_card():
    benign = "A plain chat reply. It says what happened and what it means, in a few lines."
    for c in _corpus():
        if not isinstance(c, dict) or c.get("type") == "working":
            continue
        plain = {k: v for k, v in c.items() if k != "freeform"}
        with_ff = dict(plain, freeform=benign)
        off = review(plain)
        on = review(with_ff, freeform=True)
        assert on == off, (c.get("type"), on, off)
        for n in (2, 4):
            assert review(with_ff, freeform=True, sendbacks=n) == review(plain, sendbacks=n)


def test_on_the_word_table_and_length_rules_are_those_of_the_card_without_the_key():
    c = card(freeform=LONG_FREEFORM)
    rest, value = ff.split(c, ff.State(on=True))
    assert value == LONG_FREEFORM and "freeform" not in rest
    assert hr.length_problems(rest) == hr.length_problems(card())
    assert hr.word_table(rest) == hr.word_table(card())


def test_split_leaves_other_states_and_non_cards_alone():
    c = card(freeform="x")
    assert ff.split(c, ff.OFF) == (c, ff.ABSENT)
    rest, value = ff.split(c, ff.State(retired=True))
    assert "freeform" not in rest and value == "x"
    assert ff.split("not a card", ff.State(on=True)) == ("not a card", ff.ABSENT)
    assert ff.split({"type": "done"}, ff.State(on=True)) == ({"type": "done"}, ff.ABSENT)
    before = copy.deepcopy(c)
    ff.split(c, ff.State(on=True))
    assert c == before                                   # the card itself is never mutated


# ── Secondary structures, historical cards, Code Pipeline ────────────────

def test_scenario_compat_cards_a_card_without_freeform_still_passes_for_a_working_and_a_historical_card():
    working = card(type="working", needs={"kind": "none", "why": "A job runs.", "next": "I report back.",
                                          "eta_minutes": 5})
    for freeform in (None, True):
        kw = {} if freeform is None else {"freeform": freeform}
        assert (review(working, **kw) or "").count("Freeform") == 0
    # Historical cards were written before the switch: with it off they are judged exactly as always.
    assert review(card()) is None and review(done()) is None


def test_scenario_compat_cards_the_info_popups_stay_three_tabs_in_the_rules():
    # A freeform key inside finding / offer_info / approval is an ordinary key of that object.
    f = {"what": "A thing", "risk": "A risk", "recommend": "Look", "freeform": "x"}
    assert hr.finding_problems(dict(card(), finding=f)) == hr.finding_problems(dict(card(), finding={**f, "zzz": "x"}))


def test_scenario_compat_cards_code_pipeline_cards_validate_as_before():
    # The pipeline's own fixed-table cards pass the same validators with or without the switch.
    from features.pipeline import cards as pc
    op = {"cmd": "pytest -q", "criterion": "tests", "baseline": False}
    c, _replies = pc.permission_card(op, "0a1b2c3d", "Add a helper")
    assert review(c) == review(c, freeform=ff.OFF)


# ── The rule files reload together; the settings-file copy is inert ──────

def test_the_reload_order_puts_freeform_rules_before_their_importers():
    files = live.FILES
    assert files.index("freeform_rules.py") < min(files.index("handoff_rules.py"), files.index("smart_termination.py"))


def test_the_settings_file_hook_is_inert_without_the_sessions_environment(monkeypatch):
    from engine import smart_termination_hook as hook
    assert hook._freeform() is False
    assert hook._instructions() == st.INSTRUCTIONS


def test_the_exact_instructions_text_is_a_substring_of_the_on_text():
    on = st.instructions_for(True)
    assert on != st.INSTRUCTIONS
    before, after = on.split(ff.INSTRUCTION_BLOCK + "\n\n")
    assert before + after == st.INSTRUCTIONS


def test_no_acceptance_target_or_measurement_word_reaches_a_session():
    texts = [ff.INSTRUCTION_BLOCK, ff.missing_text(), ff.missing_text("empty"), ff.missing_text("type", 3),
             ff.PARSE_HINT, ff.PREAMBLE_LINE, ff.SKELETON_PLACEHOLDER]
    for t in texts:
        for word in ("1.5", "10%", "5%", "median", "A/B", "observation", "observe", "tab use", "instrument"):
            assert word not in t, word
