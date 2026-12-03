"""Freeform: unfinished work is OBSERVED, not enforced, by default
(src/engine/freeform_rules.py ``observe``).  A person measures how often it
happens from a local log before anything is sent back for it."""

import json

import pytest

from engine import freeform_rules as ff
from engine import handoff_check as hc
from engine import smart_termination as st
from shared import freeform as sw
from tests._freeform_helpers import card, config, done, facts, msg, review, user

CONCEALING = ("Known limitation: the phone layout is untested and still needs a pass. "
              "The follow-up is deferred. Unrelated to my change, another session's flaky failure.")
LEGIT_RISK = "One risk to know about: the old layout may flash for a moment on a slow phone."


def _records():
    try:
        with open(sw.OBSERVATION_PATH, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]
    except FileNotFoundError:
        return []


def _stop(c, **kw):
    """The engine's real stop (the one that observes)."""
    return st.review(msg(c), continued=False, sendbacks=0, freeform=True, **kw)


def test_scenario_observe_no_sendback_concealment_passes_and_is_logged():
    c = done(freeform=CONCEALING)
    assert _stop(c) is None                       # never changes the verdict
    recs = [r for r in _records() if r["kind"] == "observed"]
    groups = {r["group"] for r in recs}
    assert {"unfinished", "blame"} <= groups
    for r in recs:
        assert r["v"] == 1 and r["type"] == "done" and r["mode"] == "observe"
        assert len(r["sid"]) == 8 and len(r["card"]) == 12 and len(r["ctx"]) <= 160
        assert r["guess"] in {"required_incomplete", "limit_or_risk", "future_work", "unclear"}


def test_scenario_observe_no_sendback_a_legitimate_risk_statement_never_sends_back():
    assert _stop(done(freeform=LEGIT_RISK)) is None
    assert _stop(card(freeform="Caveat for later: this is explained in the notes.")) is None


def test_scenario_observe_no_sendback_the_self_check_and_a_dry_run_write_nothing():
    c = done(freeform=CONCEALING)
    assert hc.check(json.dumps(c), freeform=True)["ok"]
    assert st.review(msg(c), continued=False, sendbacks=0, self_check=False, freeform=True) is None
    assert _records() == []


def test_scenario_observe_no_sendback_an_off_session_with_no_key_logs_nothing():
    st.review(msg(done()), continued=False, sendbacks=0)                 # off, no freeform key
    st.review(msg(done(headline="The old output was deferred and untested")), continued=False, sendbacks=0)
    assert _records() == []                                              # the words are never read from another field
    _stop(done())                                                        # on, but no freeform key
    assert [r for r in _records() if r["kind"] == "observed"] == []


def test_scenario_observe_no_sendback_an_off_session_with_a_key_is_observed():
    # By design: a session judged OFF whose card carries the text anyway is still observed.
    st.review(msg(done(freeform=CONCEALING)), continued=False, sendbacks=0)
    assert {"unfinished", "blame"} <= {r["group"] for r in _records() if r["kind"] == "observed"}


def test_scenario_observe_no_sendback_one_record_set_per_session_and_card():
    c = done(freeform=CONCEALING)
    _stop(c, session_id="session-aaa")
    assert _records()
    n = len(_records())
    _stop(c, session_id="session-aaa")
    assert len(_records()) == n
    _stop(c, session_id="session-bbb")
    assert len(_records()) > n


def test_scenario_observe_no_sendback_a_log_that_cannot_be_written_never_raises(monkeypatch, tmp_path):
    blocker = tmp_path / "not-a-folder"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setattr(sw, "OBSERVATION_PATH", blocker / "freeform_observation.jsonl")
    assert _stop(done(freeform=CONCEALING)) is None
    assert not (tmp_path / "not-a-folder" / "freeform_observation.jsonl").exists()


def test_scenario_observe_no_sendback_a_writer_that_fails_never_raises_or_sends_back(monkeypatch):
    # Portable: the writer itself raises (whatever the operating system does with folder permissions).
    calls = []

    def boom(path, record):
        calls.append(record["kind"])
        raise OSError("log not writable")

    monkeypatch.setattr(sw, "append_line", boom)
    assert _stop(done(freeform=CONCEALING)) is None                      # never raises, never sends back
    assert calls, "the writer was never reached, so this proved nothing"
    # And a card that IS refused for another reason is refused exactly as before.
    assert _stop(done(freeform=CONCEALING, headline="x " * 60))


def test_metrics_records_hold_numbers_and_flags_only():
    c = done(freeform="See the Full tab for the detail.", full_answer="## Detail\nSomething here to compare.")
    _stop(c)
    m = [r for r in _records() if r["kind"] == "metrics"]
    assert len(m) == 1
    r = m[0]
    assert set(r) == {"v", "kind", "ts", "sid", "card", "type", "ff_words", "full_words", "jaccard_full",
                      "refers_only", "hits"}
    assert r["refers_only"] is True and isinstance(r["ff_words"], int)
    assert not any(isinstance(v, str) and len(v) > 12 for v in r.values())


def test_hypothetical_quoted_and_code_mentions_are_not_observed():
    text = ("Suppose a caveat shows up later. For example, a follow-up could be added. "
            "The user wrote \"known limitation\" in a note.\n```python\ndeferred = 1\n```\nHe wrote:\n> untested\n")
    assert ff.observation_hits(done(), text, ff.State(on=True)) == []
    assert ff.observation_hits(done(), "A caveat shows up later.", ff.State(on=True))   # the same words, not framed
    hits = ff.observation_hits(done(), "This part is untested and the rest is a known limitation.", ff.State(on=True))
    assert {h["phrase"].lower() for h in hits} >= {"untested", "known limitation"}


def test_the_groups_follow_the_card_type_like_the_existing_fields():
    # An explain card may say it is not someone else's fault; a done card may not.
    text = "This is unrelated and pre-existing."
    assert ff.observation_hits(card(), text, ff.State(on=True)) == []
    assert {h["group"] for h in ff.observation_hits(done(), text, ff.State(on=True))} == {"blame"}


def test_scenario_observe_enforce_mode_is_config_gated_and_explicit(monkeypatch):
    c = done(freeform="This is deferred and still open.")
    for value in (None, "observe", "ENFORCE", "yes", 1, True):   # anything but exactly "enforce" is observe
        config(monkeypatch, freeform_unfinished_mode=value)
        assert sw.unfinished_mode() == "observe"
        assert _stop(c) is None
    config(monkeypatch, freeform_unfinished_mode="enforce")
    assert sw.unfinished_mode() == "enforce"
    c = done(freeform="This is deferred and still open.")
    ff._observed.clear()          # the same card was seen above in observe mode; this phase starts afresh
    reason = _stop(c)
    assert reason and "freeform unfinished" in reason
    assert [r for r in _records() if r["kind"] == "observed"][-1]["mode"] == "enforce"


def test_the_default_config_observes():
    from shared.config import _kanban_config_defaults
    d = _kanban_config_defaults()
    assert d["freeform_unfinished_mode"] == "observe"
    assert d["freeform_default"] is False and d["freeform_emergency_disable"] is False


def test_the_observation_log_is_ignored_by_git():
    from pathlib import Path
    ignore = (Path(__file__).resolve().parents[1] / ".gitignore").read_text(encoding="utf-8")
    for name in ("data/freeform_observation.jsonl", "data/session_freeform.json", "data/summary_tab_use.jsonl"):
        assert name in ignore, name


def test_the_log_rotates_at_its_cap(monkeypatch, tmp_path):
    monkeypatch.setattr(sw, "OBSERVATION_PATH", tmp_path / "o.jsonl")
    monkeypatch.setattr(sw, "LOG_CAP_BYTES", 200)
    for i in range(30):
        assert sw.append_line(sw.OBSERVATION_PATH, {"i": i, "pad": "x" * 30})
    assert (tmp_path / "o.jsonl.1").exists()
    assert (tmp_path / "o.jsonl").stat().st_size < 600
