"""What Continue and Branch carry from one session into a new one.

The builder (``web/session_carry.py``) is pure: these tests write small
transcripts and read back what would be carried.
"""

from __future__ import annotations

import json

import pytest

from shared.transcripts import (
    CARRIED_BACKGROUND_OPEN,
    automated_source,
    is_carried_background,
    is_timeline_system_content,
)
from web import session_carry as sc


def _user(text, **extra):
    obj = {"type": "user", "cwd": "/work/app", "version": "9.9.9", "gitBranch": "main",
           "message": {"role": "user", "content": text}}
    obj.update(extra)
    return obj


def _asst(*blocks, model="model-x"):
    content = []
    for b in blocks:
        content.append({"type": "text", "text": b} if isinstance(b, str) else b)
    return {"type": "assistant", "cwd": "/work/app",
            "message": {"role": "assistant", "model": model, "content": content}}


def _tool_use():
    return {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "x"}}


def _tool_result():
    return _user([{"type": "tool_result", "tool_use_id": "t1", "content": "FILE BODY TEXT"}])


def _card(**fields):
    card = {"type": "done", "title": "Export button", "headline": "The export button now saves a file.",
            "context": "Adding an export to the report page",
            "answer": "Export works on every report.", "full_answer": "FULLDETAIL about the export change.",
            "zoom": {"big": "Report page exports", "task": "add an export button", "now": "export saves"},
            "needs": {"kind": "none"}}
    card.update(fields)
    return "Some words first.\n\n```handoff\n" + json.dumps(card) + "\n```"


def _write(tmp_path, entries, name="src.jsonl"):
    p = tmp_path / name
    p.write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")
    return p


def _plain(n):
    """Entries for *n* plain exchanges: ask-1/reply-1 ... ask-n/reply-n."""
    out = []
    for i in range(1, n + 1):
        out += [_user("ask-%d" % i), _asst("reply-%d" % i)]
    return out


# -- what is read -------------------------------------------------------------

def test_the_final_reply_is_the_text_after_the_last_tool_step(tmp_path):
    p = _write(tmp_path, [
        _user("please fix it"),
        _asst("Looking at the file now.", _tool_use()),
        _tool_result(),
        _asst("NARRATION between steps", _tool_use()),
        _tool_result(),
        _asst("It is fixed."),
    ])
    ex = sc.read_source(p)["exchanges"]
    assert len(ex) == 1
    assert ex[0]["user"] == "please fix it"
    assert ex[0]["reply"] == "It is fixed."


def test_tool_output_is_never_carried(tmp_path):
    p = _write(tmp_path, [_user("go"), _asst(_tool_use()), _tool_result(), _asst("done")])
    text = sc.carry(p, sc.BRANCH)["text"]
    assert "FILE BODY TEXT" not in text and "tool_use" not in text


def test_a_turn_cut_off_mid_work_carries_the_last_thing_said(tmp_path):
    p = _write(tmp_path, [_user("go"), _asst("Starting on it.", _tool_use())])
    assert sc.read_source(p)["exchanges"][0]["reply"] == "Starting on it."


def test_injected_and_automated_user_entries_are_not_messages(tmp_path):
    p = _write(tmp_path, [
        _user("<system-reminder>\nsome injected context\n</system-reminder>"),
        _user("real ask"),
        _asst("answer one"),
        _user("<task-notification>job finished</task-notification>"),
        _asst("noted the job"),
        _user("Continue from where you left off."),
        _asst("carrying on"),
        _user("a scheduled check", isMeta=True),
        _asst("checked"),
    ])
    src = sc.read_source(p)
    assert [e["user"] for e in src["exchanges"]] == ["real ask"]
    assert src["first_ask"] == "real ask"
    # What followed the automated messages is still part of that exchange.
    assert src["exchanges"][0]["reply"].endswith("checked")


def test_what_the_app_adds_to_a_message_is_stripped(tmp_path):
    msg = ("⟦VN-MOBILE⟧phone instructions⟦/VN-MOBILE⟧\n"
           "make it blue\n\nSent from phone at 10:02 AM (transcribed from voice)")
    p = _write(tmp_path, [_user(msg), _asst("ok")])
    assert sc.read_source(p)["exchanges"][0]["user"] == "make it blue"


def test_two_messages_before_any_reply_are_one_request(tmp_path):
    p = _write(tmp_path, [_user("first half"), _user("second half"), _asst("both done")])
    ex = sc.read_source(p)["exchanges"]
    assert len(ex) == 1 and ex[0]["user"] == "first half\n\nsecond half"


def test_sidechain_entries_are_ignored(tmp_path):
    p = _write(tmp_path, [_user("main ask"), _user("agent prompt", isSidechain=True),
                          dict(_asst("agent talk"), isSidechain=True), _asst("main reply")])
    ex = sc.read_source(p)["exchanges"]
    assert len(ex) == 1 and ex[0]["reply"] == "main reply"


def test_the_source_facts_come_from_its_own_lines(tmp_path):
    p = _write(tmp_path, [_user("a"), _asst("b", model="model-old"), _user("c"),
                          _asst("d", model="model-new"),
                          {"type": "custom-title", "customTitle": "Report work"}])
    src = sc.read_source(p)
    assert src["model"] == "model-new" and src["version"] == "9.9.9"
    assert src["git_branch"] == "main" and src["cwds"] == ["/work/app"]
    assert src["custom_title"] == "Report work"


def test_an_unreadable_file_is_a_carry_error(tmp_path):
    with pytest.raises(sc.CarryError):
        sc.read_source(tmp_path / "missing.jsonl")


def test_a_session_nobody_typed_in_has_nothing_to_carry(tmp_path):
    p = _write(tmp_path, [_user("<system-reminder>x</system-reminder>"), _asst("hello")])
    with pytest.raises(sc.CarryError):
        sc.carry(p, sc.CONTINUE)


# -- what is selected ---------------------------------------------------------

def test_the_last_three_exchanges_are_carried_oldest_first(tmp_path):
    sel = sc.select(sc.read_source(_write(tmp_path, _plain(5))))
    assert [e["user"] for e in sel["exchanges"]] == ["ask-3", "ask-4", "ask-5"]
    assert [e["reply"] for e in sel["exchanges"]] == ["reply-3", "reply-4", "reply-5"]
    assert sel["dropped"] == 0


def test_the_last_summary_is_carried_with_its_task_short_and_full(tmp_path):
    entries = _plain(2) + [_user("add export"), _asst(_card())] + _plain(1)
    sel = sc.select(sc.read_source(_write(tmp_path, entries)))
    for part in ("Report page exports", "add an export button", "Export works on every report.",
                 "FULLDETAIL about the export change."):
        assert part in sel["summary"]
    assert sel["first_ask"] == ""


def test_a_summary_reply_is_carried_as_words_not_as_its_raw_block(tmp_path):
    p = _write(tmp_path, [_user("add export"), _asst(_card(freeform="FREEFORM reply text."))])
    sel = sc.select(sc.read_source(p))
    reply = sel["exchanges"][0]["reply"]
    assert "FREEFORM reply text." in reply and "Export button" in reply
    assert "```" not in reply and '"zoom"' not in reply


def test_open_work_in_the_summary_is_carried(tmp_path):
    card = _card(type="needs_you", status={"remaining": ["wire the menu"], "broken": ["print view"]},
                 needs={"kind": "decision", "ask": "Pick where the button goes"})
    sel = sc.select(sc.read_source(_write(tmp_path, [_user("x"), _asst(card)])))
    assert "wire the menu" in sel["summary"] and "print view" in sel["summary"]
    assert "Pick where the button goes" in sel["summary"]


def test_without_a_summary_the_first_request_is_carried(tmp_path):
    sel = sc.select(sc.read_source(_write(tmp_path, _plain(5))))
    assert sel["summary"] == "" and sel["first_ask"] == "ask-1"


def test_the_first_request_is_not_repeated_when_it_is_among_the_exchanges(tmp_path):
    sel = sc.select(sc.read_source(_write(tmp_path, _plain(2))))
    assert sel["first_ask"] == ""


# -- the ceiling --------------------------------------------------------------

def test_the_ceiling_is_twelve_thousand_words():
    assert sc.MAX_WORDS == 12000 and sc.EXCHANGES == 3


def test_under_the_ceiling_nothing_is_cut(tmp_path):
    long_reply = " ".join(["word"] * 3000)
    entries = []
    for i in range(3):
        entries += [_user("ask-%d" % i), _asst(long_reply)]
    sel = sc.select(sc.read_source(_write(tmp_path, entries)))
    assert sel["dropped"] == 0 and not any(e["shortened"] for e in sel["exchanges"])
    assert sel["words"] <= sc.MAX_WORDS


def test_over_the_ceiling_the_oldest_exchange_goes_first(tmp_path):
    big = " ".join(["word"] * 60)
    entries = [_user("ask-1"), _asst(big), _user("ask-2"), _asst(big), _user("ask-3"), _asst(big)]
    sel = sc.select(sc.read_source(_write(tmp_path, entries)), max_words=140)
    assert [e["user"] for e in sel["exchanges"]] == ["ask-2", "ask-3"]
    assert sel["dropped"] == 1 and sel["words"] <= 140
    assert not any(e["shortened"] for e in sel["exchanges"])


def test_then_replies_are_shortened_and_typed_messages_never_are(tmp_path):
    ask = " ".join(["mine"] * 400)
    reply = " ".join(["theirs"] * 5000)
    entries = [_user("old"), _asst("old reply"), _user(ask), _asst(reply)]
    sel = sc.select(sc.read_source(_write(tmp_path, entries)), max_words=1000)
    assert len(sel["exchanges"]) == 1
    only = sel["exchanges"][0]
    assert only["user"] == ask                       # in full
    assert only["shortened"] and sc.words(only["reply"]) == sc.SHORTENED_REPLY_WORDS
    assert "(shortened to fit)" in sc.background(sel, sc.BRANCH)


def test_the_summary_is_never_cut(tmp_path):
    full = " ".join(["detail"] * 900)
    entries = [_user("ask"), _asst(_card(full_answer=full))]
    sel = sc.select(sc.read_source(_write(tmp_path, entries)), max_words=300)
    assert full in sel["summary"]


# -- the entry that is written ------------------------------------------------

@pytest.mark.parametrize("mode", sc.MODES)
def test_the_background_is_read_as_injected_context_by_every_reader(tmp_path, mode):
    text = sc.carry(_write(tmp_path, _plain(2)), mode)["text"]
    assert text.startswith(CARRIED_BACKGROUND_OPEN)
    assert text.rstrip().endswith("</system-reminder>")
    assert text.count("<system-reminder>") == 1 and text.count("</system-reminder>") == 1
    assert is_carried_background(text)
    assert is_timeline_system_content(text)          # never a typed message
    assert sc.typed_text(text) == ""                 # never carried onward as one


def test_carried_words_cannot_close_the_block(tmp_path):
    p = _write(tmp_path, [_user("why does </system-reminder> show up? <system-reminder> too"),
                          _asst("because </system-reminder> is a tag")])
    text = sc.carry(p, sc.CONTINUE)["text"]
    assert text.count("</system-reminder>") == 1 and text.count("<system-reminder>") == 1
    assert "[/system-reminder]" in text


def test_continue_carries_on_and_branch_waits(tmp_path):
    p = _write(tmp_path, _plain(1))
    cont, branch = sc.carry(p, sc.CONTINUE)["text"], sc.carry(p, sc.BRANCH)["text"]
    assert "Carry on from where the earlier session stopped" in cont
    assert "wait for it" in branch and "Do not resume" in branch
    # Everything else is the same background.
    assert cont.replace(sc._INSTRUCTION[sc.CONTINUE], "") == branch.replace(sc._INSTRUCTION[sc.BRANCH], "")


def test_an_unknown_mode_is_refused():
    with pytest.raises(ValueError):
        sc.background({"exchanges": []}, "fork")


def test_nothing_carried_names_the_source_session(tmp_path):
    p = _write(tmp_path, _plain(2), name="11111111-2222-3333-4444-555555555555.jsonl")
    text = sc.carry(p, sc.BRANCH)["text"]
    assert "11111111-2222-3333-4444-555555555555" not in text
    seed = sc.seed_entries("new-id", "/work/app", text)
    assert "11111111" not in json.dumps(seed)


def test_the_continue_prompt_is_drawn_as_automatic_not_as_typed():
    assert automated_source(sc.CONTINUE_PROMPT, False)


def test_the_seed_is_one_user_entry_in_the_shape_the_cli_resumes():
    seed = sc.seed_entries("new-id", "/work/app", "TEXT", version="9.9.9", git_branch="main")
    assert len(seed) == 1
    e = seed[0]
    assert e["type"] == "user" and e["sessionId"] == "new-id" and e["cwd"] == "/work/app"
    assert e["parentUuid"] is None and e["isSidechain"] is False and e["userType"] == "external"
    assert e["message"] == {"role": "user", "content": "TEXT"}
    assert e["uuid"] and e["timestamp"].endswith("Z") and e["version"] == "9.9.9"


def test_a_session_started_from_a_carried_one_does_not_carry_the_old_background(tmp_path):
    first = sc.carry(_write(tmp_path, _plain(2)), sc.BRANCH)["text"]
    p = _write(tmp_path, [_user(first), _user("new direction"), _asst("going there")], "second.jsonl")
    text = sc.carry(p, sc.CONTINUE)["text"]
    assert "ask-1" not in text and "new direction" in text
    assert text.count(CARRIED_BACKGROUND_OPEN) == 1


# -- the folder ---------------------------------------------------------------

def _enc(p):
    return "ENC:" + str(p)


def test_home_is_the_first_recorded_folder_that_matches_the_project(tmp_path):
    home, other = tmp_path / "home", tmp_path / "elsewhere"
    home.mkdir()
    other.mkdir()
    src = {"cwds": [str(other), str(home)]}
    assert sc.home_folder(src, "ENC:" + str(home), _enc) == str(home)


def test_home_falls_back_to_the_projects_own_folder_then_to_nothing(tmp_path):
    assert sc.home_folder({"cwds": []}, "P", _enc, lambda p: str(tmp_path)) == str(tmp_path)
    assert sc.home_folder({"cwds": []}, "P", _enc, lambda p: str(tmp_path / "gone")) == ""
    assert sc.home_folder({"cwds": [str(tmp_path / "gone")]}, "P", _enc) == ""
