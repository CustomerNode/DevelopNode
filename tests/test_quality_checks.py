"""A finished summary accounts for everything asked, and fixed is shown.

Three checks (``handoff_evidence.quality_findings``) that start in observe
mode: the stop records what they would report and refuses nothing.  Plus the
two things the skeleton tells a session up front: the parts of the user's
last message, and what that session's own drafts were sent back for.
"""
import json

import pytest

from engine import handoff_check as hc
from engine import handoff_evidence as ev
from engine import smart_termination as st

from tests.test_handoff_check import GOOD

DONE = dict(GOOD, type="done", headline="The orders page export button saves the file.",
            status={"done": ["Export button saves the file"], "remaining": [], "broken": []})


def _facts(*requests, actions=None):
    return ev.TurnFacts(requests=list(requests), last_user=requests[-1] if requests else "",
                        turn_actions=list(actions or []))


def _msg(card):
    return "```handoff\n" + json.dumps(card) + "\n```"


# ── the parts of a message ───────────────────────────────────────────────

def test_a_message_asking_one_thing_has_no_parts():
    assert ev.asked_items("fix the export button on the orders page") == []
    assert ev.asked_items("ok") == []


def test_orders_and_questions_are_the_parts_and_statements_are_not():
    said = ("I am on the train with bad signal. Make the weekly report and put it in my downloads. "
            "Also tell me which sheet feeds it. Did the import finish?")
    assert ev.asked_items(said) == ["Make the weekly report and put it in my downloads",
                                    "Also tell me which sheet feeds it", "Did the import finish?"]


def test_joined_nouns_stay_one_part():
    assert ev.asked_items("can you sort the ledger as well as the inventory, also draft a brief note about it") == [
        "can you sort the ledger as well as the inventory", "draft a brief note about it"]


def test_a_pasted_document_is_not_a_list_of_asks():
    assert ev.asked_items("Make the report. " * 200) == []


def test_counts_of_things_and_not_measures_or_labels():
    assert ev.asked_counts("give me the top 10 ideas and make three charts") == [(10, "ideas"), (3, "charts")]
    assert ev.asked_counts("write 500 words in 5 minutes for phase 3 items") == []
    assert ev.asked_counts("it failed 4 times in the last 2 days") == []
    assert ev.asked_counts("make one chart") == []


# ── each thing asked for ─────────────────────────────────────────────────

TWO = "Make the weekly report and put it in my downloads. Also tell me which sheet feeds it."


def test_a_done_card_that_skips_a_part_is_reported():
    card = dict(DONE, status={"done": ["Weekly report is in your downloads"], "remaining": [], "broken": []})
    found = ev.item_problems(card, _facts(TWO))
    assert found and "which sheet feeds it" in found[0] and "weekly report" not in found[0].split("\n", 1)[1]
    assert ("each thing asked for", found[0]) in ev.quality_findings(card, _facts(TWO))


def test_a_done_card_that_covers_every_part_passes():
    card = dict(DONE, status={"done": ["Weekly report is in your downloads", "The Orders sheet feeds it"],
                              "remaining": [], "broken": []})
    assert ev.item_problems(card, _facts(TWO)) == []


def test_only_a_finished_card_is_held_to_the_parts():
    assert ev.item_problems(dict(DONE, type="explain"), _facts(TWO)) == []
    assert ev.item_problems(DONE, _facts("fix the export button on the orders page")) == []


# ── the count delivered ──────────────────────────────────────────────────

def test_a_named_number_must_show_in_a_done_card():
    said = "make the 10 charts for the board deck"
    found = ev.count_problems(DONE, _facts(said))
    assert found and "10 of 10 charts" in found[0]
    ok = dict(DONE, status={"done": ["10 of 10 charts are in the deck"], "remaining": [], "broken": []})
    assert ev.count_problems(ok, _facts(said)) == []
    worded = dict(DONE, answer="All ten charts are in the deck.")
    assert ev.count_problems(worded, _facts(said)) == []
    assert ev.count_problems(dict(DONE, type="explain"), _facts(said)) == []


def test_another_number_does_not_stand_in_for_the_one_asked():
    said = "make the 10 charts for the board deck"
    partly = dict(DONE, status={"done": ["7 charts are in the deck, 110 rows each"], "remaining": [], "broken": []})
    assert ev.count_problems(partly, _facts(said))


# ── fixed is shown ───────────────────────────────────────────────────────

FIRST = "the export button saves an empty file"
AGAIN = "the export button still saves an empty file, I told you this already"
FIXED = dict(DONE, headline="The export button on the orders page is fixed.")


def _act(tool, detail="", ok=True):
    return ev.Action(tool=tool, detail=detail, ok=ok)


def test_fixed_without_proof_on_a_repeated_report_is_reported():
    found = ev.repeat_fix_problems(FIXED, _facts(FIRST, AGAIN, actions=[_act("Edit", "orders.py")]))
    assert found and "reported this 2 times" in found[0]


def test_fixed_with_a_named_check_after_the_change_passes():
    card = dict(FIXED, verified=[{"check": "Export on the orders page", "result": "File holds 40 rows, not empty", "ok": True}])
    acts = [_act("Edit", "orders.py"), _act("Bash", "python run_export.py")]
    assert ev.repeat_fix_problems(card, _facts(FIRST, AGAIN, actions=acts)) == []


def test_a_check_before_the_last_change_is_not_proof():
    card = dict(FIXED, verified=[{"check": "Export on the orders page", "result": "File holds 40 rows", "ok": True}])
    acts = [_act("Bash", "python run_export.py"), _act("Edit", "orders.py")]
    found = ev.repeat_fix_problems(card, _facts(FIRST, AGAIN, actions=acts))
    assert found and "after the last change" in found[0]


def test_a_verified_line_about_something_else_is_not_proof():
    card = dict(FIXED, verified=[{"check": "Unit suite", "result": "212 passed", "ok": True}])
    acts = [_act("Edit", "orders.py"), _act("Bash", "pytest")]
    found = ev.repeat_fix_problems(card, _facts(FIRST, AGAIN, actions=acts))
    assert found and "names what the user reported" in found[0]


def test_writing_the_summary_is_not_the_check_after_the_change():
    card = dict(FIXED, verified=[{"check": "Export on the orders page", "result": "File holds 40 rows", "ok": True}])
    acts = [_act("Edit", "orders.py"), _act("Bash", '"python" "engine/handoff_check.py" <<\'CARD\'')]
    assert ev.repeat_fix_problems(card, _facts(FIRST, AGAIN, actions=acts))


def test_a_first_report_or_no_claim_is_left_alone():
    assert ev.repeat_fix_problems(FIXED, _facts(FIRST, actions=[_act("Edit", "orders.py")])) == []
    assert ev.repeat_fix_problems(DONE, _facts(FIRST, AGAIN, actions=[_act("Edit", "orders.py")])) == []


# ── observe first ────────────────────────────────────────────────────────

def test_observe_is_the_default_and_refuses_nothing(monkeypatch):
    monkeypatch.setattr(ev, "quality_mode", lambda: "observe")
    facts = _facts("make the 10 charts for the board deck")
    assert ev.quality_findings(DONE, facts)
    assert not any("10 of 10" in p for p in ev.problems(DONE, facts))


def test_enforce_adds_them_to_the_problems(monkeypatch):
    monkeypatch.setattr(ev, "quality_mode", lambda: "enforce")
    facts = _facts("make the 10 charts for the board deck")
    assert any("10 of 10" in p for p in ev.problems(DONE, facts))


def test_an_unknown_mode_falls_back_to_observe(monkeypatch):
    from shared import config
    monkeypatch.setattr(config, "get_kanban_config", lambda: {"summary_quality_mode": "loud"})
    assert ev.quality_mode() == "observe"
    monkeypatch.setattr(config, "get_kanban_config", lambda: {"summary_quality_mode": "enforce"})
    assert ev.quality_mode() == "enforce"


def test_a_check_that_raises_says_nothing(monkeypatch):
    def boom(_card, _facts):
        raise RuntimeError("bad rule")
    monkeypatch.setattr(ev, "QUALITY_RULES", (("broken", boom), ("count delivered", ev.count_problems)))
    found = ev.quality_findings(DONE, _facts("make the 10 charts for the board deck"))
    assert [name for name, _p in found] == ["count delivered"]


@pytest.fixture
def watch(monkeypatch, tmp_path):
    path = tmp_path / "watch.jsonl"
    monkeypatch.setenv("VIBENODE_QUALITY_WATCH", "1")
    monkeypatch.setenv("VIBENODE_QUALITY_WATCH_FILE", str(path))
    monkeypatch.setattr(ev, "quality_mode", lambda: "observe")
    monkeypatch.setattr(st, "_watched", {})
    return path


def test_the_stop_records_what_the_checks_would_say(watch):
    facts = _facts("make the 10 charts for the board deck")
    card = dict(DONE, stands="applied", you_asked="Make the charts for the board deck")
    st._watch_quality(_msg(card), facts, "session-one")
    st._watch_quality(_msg(card), facts, "session-one")          # the same summary is recorded once
    rows = [json.loads(ln) for ln in watch.read_text("utf-8").splitlines()]
    assert len(rows) == 1 and rows[0]["type"] == "done" and rows[0]["session"] == "session-one"
    assert [f["rule"] for f in rows[0]["findings"]] == ["count delivered"]


def test_a_clean_summary_is_recorded_with_no_findings(watch):
    clean = dict(DONE, stands="applied", you_asked="Fix the export button on the orders page")
    st._watch_quality(_msg(clean), _facts("fix the export button on the orders page"), "session-one")
    rows = [json.loads(ln) for ln in watch.read_text("utf-8").splitlines()]
    assert len(rows) == 1 and rows[0]["findings"] == []


def test_nothing_is_recorded_when_switched_off_or_enforcing(watch, monkeypatch):
    facts = _facts("make the 10 charts for the board deck")
    monkeypatch.setenv("VIBENODE_QUALITY_WATCH", "0")
    st._watch_quality(_msg(DONE), facts, "s")
    monkeypatch.setenv("VIBENODE_QUALITY_WATCH", "1")
    monkeypatch.setattr(ev, "quality_mode", lambda: "enforce")
    st._watch_quality(_msg(DONE), facts, "s")
    st._watch_quality(_msg(DONE), None, "s")
    assert not watch.exists()


# ── what the skeleton says up front ──────────────────────────────────────

def test_the_skeleton_lists_the_parts_and_the_number():
    facts = _facts("Make the 10 charts for the board deck. Also tell me which sheet feeds them.")
    text = hc.start_text("done", facts)
    assert "ASKS FOR 2 SEPARATE THINGS" in text and "2. Also tell me which sheet feeds them" in text
    assert "THE USER NAMED A NUMBER: 10 charts" in text
    plain = hc.start_text("done", _facts("fix the export button on the orders page"))
    assert "SEPARATE THINGS" not in plain and "NAMED A NUMBER" not in plain


def test_a_session_is_shown_what_its_own_drafts_failed_on(monkeypatch, tmp_path):
    monkeypatch.setattr(hc, "_state_dir", lambda: tmp_path)
    long = ("Summary check: the draft was returned.\n\nFormat:\n"
            "- Too long: the card is 140 words; the limit is 120. Cut the short lines.\n"
            "- headline is 23 words (limit 20)\n\n"
            "Not allowed in a \"done\" card, file names in the text: \"orders.py\" (answer). Put files in links.")
    again = long.replace("140", "131").replace("orders.py", "report.py").replace("- headline is 23 words (limit 20)\n", "")
    hc.note_misses("session-one", long)
    assert hc.top_misses("session-one") == []                    # once is not a habit
    hc.note_misses("session-one", again)
    rows = hc.top_misses("session-one")
    assert [n for n, _t in rows] == [2, 2] and rows[0][1].startswith("Too long: the card is 131 words")
    assert hc.top_misses("session-two") == [] and hc.top_misses("") == []
    facts = _facts("fix the export button on the orders page")
    facts.session_id = "session-one"
    text = hc.start_text("done", facts)
    assert "THIS SESSION'S DRAFTS WERE SENT BACK MOST FOR" in text and "2x  Too long" in text
    facts.session_id = "session-two"
    assert "SENT BACK MOST FOR" not in hc.start_text("done", facts)


def test_a_failed_check_is_counted_for_its_session(monkeypatch, tmp_path):
    monkeypatch.setattr(hc, "_state_dir", lambda: tmp_path)
    bad = json.dumps(dict(GOOD, explained="short"))
    hc.check(bad, session_id="session-one")
    hc.check(bad, session_id="session-one")
    assert hc.top_misses("session-one")
    hc.check(json.dumps(GOOD), session_id="session-three")
    assert hc.top_misses("session-three") == []


def test_sessions_are_told_both_rules():
    from engine import handoff_rules as rules
    assert "10 of 10" in rules.INSTRUCTIONS and "never called fixed without" in rules.INSTRUCTIONS


# ── one word for where it stands ─────────────────────────────────────────

def test_the_word_is_one_of_three_and_agrees_with_the_status_lists():
    from engine import handoff_rules as rules
    assert rules.stands_format_problems(DONE) == []                       # a card without it is not refused
    for word in rules.STANDS:
        left = {"done": [], "remaining": ["Yearly export: how to split it"], "broken": []}
        card = dict(GOOD, type="needs_you", stands=word, status=left if word == "partly" else DONE["status"])
        assert rules.stands_format_problems(card) == [], word
    assert rules.stands_format_problems(dict(DONE, stands="finished")) == [rules.STANDS_HELP]
    assert rules.stands_format_problems(dict(DONE, stands=True)) == [rules.STANDS_HELP]
    behind = dict(GOOD, type="needs_you", stands="applied",
                  status={"done": ["Monthly export"], "remaining": ["Yearly export"], "broken": []})
    assert "says applied" in rules.stands_format_problems(behind)[0]
    assert "on a \"done\" card" in rules.stands_format_problems(dict(DONE, stands="partly"))[0]
    vague = dict(GOOD, type="needs_you", stands="partly", status={"done": ["Monthly export"], "remaining": [], "broken": []})
    assert "status.remaining" in rules.stands_format_problems(vague)[0]


def test_the_word_is_not_counted_or_read_as_text():
    from engine import handoff_rules as rules
    assert rules.card_words(dict(DONE, stands="applied")) == rules.card_words(DONE)
    assert "applied" not in [t for _p, t in rules._strings(dict(DONE, stands="applied"))]


def test_a_missing_word_is_only_watched_for():
    found = ev.stands_problems(DONE, _facts("fix the export button on the orders page"))
    assert found and "does not say where things stand" in found[0]
    assert ev.stands_problems(dict(DONE, type="working"), _facts("x y z")) == []
    assert ev.stands_problems(dict(DONE, stands="applied"), _facts("x y z")) == []
    assert ("where it stands", found[0]) in ev.quality_findings(DONE, _facts("fix the export button on the orders page"))


def test_proposed_after_changing_the_users_files_is_watched_for():
    card = dict(DONE, stands="proposed")
    own = [_act("Write", "file_path: C:/work/app/static/scratch/mock.html"), _act("Edit", "file_path: C:/work/docs/plans/notes.md")]
    assert ev.stands_problems(card, _facts("propose a plan for the export", actions=own)) == []
    theirs = own + [_act("Edit", "file_path: C:/work/app/orders.py")]
    found = ev.stands_problems(card, _facts("propose a plan for the export", actions=theirs))
    assert found and "changed 1 file" in found[0] and "orders.py" in found[0]
    failed = own + [_act("Edit", "file_path: C:/work/app/orders.py", ok=False)]
    assert ev.stands_problems(card, _facts("propose a plan for the export", actions=failed)) == []


def test_the_skeleton_asks_for_the_word_right_after_the_type():
    for kind in ("done", "explain", "needs_you", "blocked", "deliverable"):
        keys = list(hc.skeleton(kind))
        assert keys[:2] == ["type", "stands"], kind
    assert "stands" not in hc.skeleton("working")


def test_sessions_are_told_about_the_word():
    from engine import handoff_rules as rules
    assert '"stands": "applied | partly | proposed"' in rules.INSTRUCTIONS
    assert "Every card but a working" in rules.INSTRUCTIONS


def test_the_word_is_drawn_right_after_the_status():
    import shutil
    import subprocess
    from tests.test_six_sections import LAST_CARD, SCRIPT
    if shutil.which("node") is None:
        pytest.skip("node not installed")
    base = dict(GOOD, type="done")
    cards = {"applied": dict(base, stands="applied"), "partly": dict(base, type="needs_you", stands="partly"),
             "proposed": dict(base, type="explain", stands="proposed"), "none": base,
             "unknown": dict(base, stands="finished"), "proto": dict(base, stands="constructor")}
    r = subprocess.run(["node", "-e", SCRIPT, str(LAST_CARD), json.dumps(cards)],
                       capture_output=True, text=True, timeout=30, check=True)
    out = json.loads(r.stdout)
    for key, word in (("applied", "Applied"), ("partly", "Partly"), ("proposed", "Proposed")):
        assert '</span><span class="lm-stands">' + word + '</span>' in out[key], key
        assert out[key].index('class="lm-pill"') < out[key].index('class="lm-stands"') < out[key].index('class="lm-flag"')
    for key in ("none", "unknown", "proto"):
        assert "lm-stands" not in out[key], key


def test_the_word_has_no_box_or_colour_of_its_own():
    from tests.test_six_sections import LAST_CARD
    css = (LAST_CARD.parents[1] / "css" / "last-card.css").read_text("utf-8")
    rule = css[css.index(".lm .lm-pillrow .lm-stands {"):]
    rule = rule[:rule.index("}")]
    assert "var(--text-secondary)" in rule
    assert "background" not in rule and "border" not in rule
