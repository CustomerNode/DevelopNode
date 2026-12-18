"""A session writes its end-of-turn summary once.

A passing card is stored and the session ends on a pointer to it
(``shared/card_refs.py``); after a failed check only the changed fields are
piped in (``handoff_check --patch``).  Every rule still runs on the whole
card, and every reader gets the stored card back.
"""
import json

import pytest

from engine import eta_watch
from engine import handoff_check as hc
from engine import handoff_rules as rules
from engine import smart_termination as st
from shared import card_refs as refs
from shared import handoff_status

from tests.test_handoff_check import GOOD

SID = "session-one"


@pytest.fixture
def on(monkeypatch, tmp_path):
    """Summaries by reference on, the self-check required, everything in tmp."""
    monkeypatch.setenv("VIBENODE_HANDOFF_SELF_CHECK", "1")
    monkeypatch.setenv("VIBENODE_CARD_STORE", str(tmp_path / "cards"))
    monkeypatch.setattr(st, "stamp_dir", lambda: tmp_path / "checked")
    monkeypatch.setattr(refs, "enabled", lambda: True)
    monkeypatch.setattr(hc, "_state_dir", lambda: tmp_path / "state")
    return tmp_path


def _fenced(card):
    return "```handoff\n" + json.dumps(card) + "\n```"


# ── the store ────────────────────────────────────────────────────────────

def test_the_digest_is_the_stamp_digest():
    for card in (GOOD, {"a": "é…", "b": [1, {"c": None}]}, {"t": "\ud800"}):
        assert refs.digest(card) == st.card_digest(card)


def test_a_stored_card_comes_back_exactly(on):
    name = refs.store(GOOD)
    assert name == refs.digest(GOOD)
    assert refs.load(name) == GOOD
    assert refs.store(GOOD) == name   # storing twice is the same record


def test_a_damaged_record_is_not_served(on):
    name = refs.store(GOOD)
    path = refs.store_dir() / (name + ".json")
    path.write_text(json.dumps(dict(GOOD, headline="Something else entirely.")), "utf-8")
    assert refs.load(name) is None
    path.write_text("{not json", "utf-8")
    assert refs.load(name) is None


def test_only_a_digest_names_a_record(on):
    refs.store(GOOD)
    for bad in ("", "../" + "a" * 29, "A" * 32, "a" * 31, None, 7):
        assert refs.load(bad) is None
    assert not refs.is_ref({"ref": "../../secrets"})
    assert not refs.is_ref({"ref": refs.digest(GOOD), "type": "done"})


# ── every reader gets the card back ──────────────────────────────────────

def test_the_pointer_expands_to_the_card_in_text(on):
    name = refs.store(GOOD)
    text = "Some words.\n\n" + refs.ref_block(name)
    out = refs.expand_text(text)
    assert out.startswith("Some words.")
    assert rules.extract(out)[0] == GOOD
    assert refs.expand_text(_fenced(GOOD)) == _fenced(GOOD)   # a full card is left alone
    unknown = refs.ref_block("0" * 32)
    assert refs.expand_text(unknown) == unknown


def test_the_rules_read_the_stored_card(on):
    name = refs.store(GOOD)
    card, prose, err = rules.extract(refs.ref_block(name))
    assert err is None and card == GOOD and not prose.strip()


def test_a_pointer_to_nothing_is_an_error_not_a_card(on):
    card, _prose, err = rules.extract(refs.ref_block("0" * 32))
    assert card is None and "not on record" in err


def test_the_sidebar_status_and_the_estimate_watch_read_the_stored_card(on):
    name = refs.store(GOOD)
    assert handoff_status.last_card(refs.ref_block(name)) == GOOD
    assert eta_watch.card_of(refs.ref_block(name)) == GOOD


def test_timeline_entries_and_pushed_events_are_expanded(on):
    name = refs.store(GOOD)
    block = refs.ref_block(name)
    entries = [{"kind": "user", "text": block}, {"kind": "asst", "text": block}]
    refs.expand_entries(entries)
    assert entries[0]["text"] == block                      # only what the session wrote
    assert rules.extract(entries[1]["text"])[0] == GOOD
    event = {"session_id": "s", "entry": {"kind": "asst", "text": block}, "index": 3}
    refs.expand_event(event)
    assert rules.extract(event["entry"]["text"])[0] == GOOD
    refs.expand_event(None)
    refs.expand_event({"entry": "not an entry"})


def test_the_webs_transcript_reader_expands_it(on):
    from web.routes.ws_events import _parse_raw_line
    name = refs.store(GOOD)
    line = json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": refs.ref_block(name)}]}})
    rows = [r for r in _parse_raw_line(line) if r.get("kind") == "asst"]
    assert rows and rules.extract(rows[0]["text"])[0] == GOOD


# ── the check hands out the pointer, and the stop accepts it ─────────────

def test_a_passing_check_stores_the_card_and_gives_the_pointer(on):
    res = hc.check(json.dumps(GOOD), session_id=SID)
    assert res["ok"] and res["ref"] == refs.digest(GOOD)
    assert refs.load(res["ref"]) == GOOD
    told = hc.ok_text(res, patched=False)
    assert refs.ref_block(res["ref"]) in told and "do NOT write the card again" in told


def test_the_stop_lets_the_pointer_through_for_the_session_that_checked(on):
    res = hc.check(json.dumps(GOOD), session_id=SID)
    final = refs.ref_block(res["ref"])
    assert st.review(final, continued=False, sendbacks=0, session_id=SID) is None
    other = st.review(final, continued=False, sendbacks=0, session_id="session-two")
    assert other and "another session" in other


def test_the_stop_refuses_a_pointer_the_check_never_gave(on):
    name = refs.store(GOOD)   # on record, but never passed this session's check
    reason = st.review(refs.ref_block(name), continued=False, sendbacks=0, session_id=SID)
    assert reason and "Not checked" in reason
    reason = st.review(refs.ref_block("0" * 32), continued=False, sendbacks=0, session_id=SID)
    assert reason and "not on record" in reason


def test_a_failing_card_gets_no_pointer(on):
    res = hc.check(json.dumps(dict(GOOD, explained="short")), session_id=SID)
    assert not res["ok"] and res["ref"] is None
    assert not list((on / "cards").glob("*.json")) if (on / "cards").exists() else True


def test_off_means_the_full_card_as_before(on, monkeypatch):
    monkeypatch.setattr(refs, "enabled", lambda: False)
    res = hc.check(json.dumps(GOOD), session_id=SID)
    assert res["ok"] and res["ref"] is None
    assert hc.ok_text(res, patched=False) == "OK: the stop would let this summary through."
    assert st.review(_fenced(GOOD), continued=False, sendbacks=0, session_id=SID) is None


def test_no_pointer_when_the_card_cannot_be_kept(on, monkeypatch):
    def broken(_card):
        raise OSError("disk full")
    monkeypatch.setattr(refs, "store", broken)
    res = hc.check(json.dumps(GOOD), session_id=SID)
    assert res["ok"] and res["ref"] is None   # the session sends the full card instead


# ── fix only what failed ─────────────────────────────────────────────────

def test_merge_changes_only_what_is_named():
    base = {"a": 1, "needs": {"kind": "none", "why": "w", "next": "n"}, "links": [1, 2], "gone": "x"}
    out = hc.merge(base, {"needs": {"next": "later"}, "links": [3], "gone": None, "new": True})
    assert out == {"a": 1, "needs": {"kind": "none", "why": "w", "next": "later"}, "links": [3], "new": True}
    assert base["needs"]["next"] == "n"   # the draft itself is not changed


def test_a_patch_fixes_the_failed_line_and_the_whole_card_is_checked(on):
    bad = dict(GOOD, title="Why the window opens")
    first = hc.check(json.dumps(bad), session_id=SID)
    assert not first["ok"]
    merged, problem = hc.patched_draft(json.dumps({"title": GOOD["title"]}), SID)
    assert problem is None and json.loads(merged) == GOOD
    second = hc.check(merged, session_id=SID)
    assert second["ok"] and second["ref"] == refs.digest(GOOD)


def test_a_patch_cannot_slip_a_bad_line_past_the_rules(on):
    assert hc.check(json.dumps(GOOD), session_id=SID)["ok"]
    merged, _ = hc.patched_draft(json.dumps({"explained": "short"}), SID)
    assert not hc.check(merged, session_id=SID)["ok"]


def test_a_patch_needs_a_draft_from_this_session_and_an_object(on):
    assert hc.patched_draft("{}", SID) == (None, hc.PATCH_NO_DRAFT)
    assert hc.patched_draft("{}", "") == (None, hc.PATCH_NO_DRAFT)
    hc.check(json.dumps(GOOD), session_id=SID)
    assert hc.patched_draft("{}", "session-two") == (None, hc.PATCH_NO_DRAFT)   # drafts are per session
    assert hc.patched_draft("[1]", SID)[1] == hc.PATCH_NOT_OBJECT
    assert "not valid JSON" in hc.patched_draft("{oops", SID)[1]
    fenced, problem = hc.patched_draft("```handoff\n{\"title\": \"Second window\"}\n```", SID)
    assert problem is None and json.loads(fenced)["title"] == "Second window"


def test_without_pointers_a_patched_pass_prints_the_whole_card(on, monkeypatch):
    monkeypatch.setattr(refs, "enabled", lambda: False)
    hc.check(json.dumps(dict(GOOD, title="Why the window opens")), session_id=SID)
    merged, _ = hc.patched_draft(json.dumps({"title": GOOD["title"]}), SID)
    res = hc.check(merged, session_id=SID)
    told = hc.ok_text(res, patched=True)
    assert rules.extract(told[told.index("```handoff"):])[0] == GOOD


def test_a_failed_check_says_to_patch(on):
    assert "--patch" in hc.retry_hint(SID)
    assert hc.retry_hint("") == ""


def test_sessions_are_told_to_end_on_what_the_check_prints():
    assert "END YOUR TURN ON EXACTLY WHAT IT PRINTS" in st.INSTRUCTIONS
    assert "--patch" in st.INSTRUCTIONS


# ── the skeleton arrives with the user's message ─────────────────────────

def test_the_template_note_is_hidden_and_counts_as_the_skeleton():
    from engine import handoff_evidence as ev
    from shared.transcripts import CLI_SYSTEM_MARKERS, is_system_content
    typed = "why does the page open twice?"
    note = hc.template_note("", typed)
    assert note.startswith("⟦VN-NOTE⟧") and note.endswith("⟦/VN-NOTE⟧") and hc.TEMPLATE_MARK in note
    assert '"type": "explain"' in note            # a question gets the answer card
    sent = typed + "\n\n" + note
    assert ev.clean_request(sent) == typed        # never read as the user's words
    assert not is_system_content(sent, CLI_SYSTEM_MARKERS)
    rows = [{"kind": "user", "text": sent}, {"kind": "asst", "text": "on it"}]
    assert hc.started_this_turn(rows)
    assert not hc.started_this_turn([{"kind": "user", "text": typed}])
    # A later message without the note needs its own skeleton again.
    assert not hc.started_this_turn(rows + [{"kind": "user", "text": "and the other page?"}])


def test_the_title_reader_drops_the_template_note():
    from web import titling
    typed = "rename the export button"
    sent = typed + "\n\n" + hc.template_note("", typed)
    assert titling._INJECTED_BLOCK.sub("", sent).strip() == typed


def test_the_web_adds_the_template_only_when_switched_on(monkeypatch):
    from shared import config as shared_config
    from web.routes import ws_events
    typed = "fix the export button"
    monkeypatch.setattr(shared_config, "get_kanban_config", lambda: {"smart_termination": True})
    assert ws_events._with_card_template(typed) == typed
    monkeypatch.setattr(shared_config, "get_kanban_config",
                        lambda: {"smart_termination": True, "summary_template_with_message": True})
    out = ws_events._with_card_template(typed)
    assert out.startswith(typed + "\n\n⟦VN-NOTE⟧") and hc.TEMPLATE_MARK in out
    monkeypatch.setattr(hc, "template_note", lambda *a, **k: 1 / 0)
    assert ws_events._with_card_template(typed) == typed   # never fails a send
    assert ws_events._with_card_template("") == ""


def test_a_new_sessions_first_template_carries_freeform(monkeypatch):
    """The first message of a new session is built before the engine records
    the session's Freeform switch, so the note follows what that record will
    say (the configured default), not a lookup that finds nothing yet."""
    from shared import config as shared_config
    from shared import freeform as ff
    from web.routes import ws_events
    seen = []
    monkeypatch.setattr(hc, "template_note",
                        lambda sid, text, cwd="", freeform=False: seen.append(freeform) or "⟦VN-NOTE⟧x")
    monkeypatch.setattr(ff, "lookup", lambda sid: None)   # nothing captured yet
    base = {"smart_termination": True, "summary_template_with_message": True}
    for cfg, new, want in [
        ({**base, "freeform_default": True}, True, True),
        ({**base, "freeform_default": False}, True, False),
        ({**base, "freeform_default": True, "freeform_emergency_disable": True}, True, False),
        ({**base, "freeform_default": True}, False, False),   # a resume with no record stays off
    ]:
        monkeypatch.setattr(shared_config, "get_kanban_config", lambda c=cfg: c)
        monkeypatch.setattr(ff, "_config", lambda c=cfg: c)
        seen.clear()
        ws_events._with_card_template("fix it", "", "", new_session=new)
        assert seen == [want], (cfg, new)
