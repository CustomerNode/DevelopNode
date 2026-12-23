"""The capability ledger counts the person's requests, keeps five counts
apart, and charges a redo to the request it redoes
(scripts/capability_ledger.py).  Every transcript here is made up."""

import datetime as dt
import hashlib
import json
import sqlite3
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

import capability_ledger as cl  # noqa: E402
from shared import card_refs  # noqa: E402

NOW = dt.datetime(2026, 12, 1, tzinfo=dt.timezone.utc)

# The rule set in the module's docstring, by version.  Changing a rule means
# bumping UNIT_VERSION and adding the new text's digest here, so a changed
# definition never passes for the old one.
RULES_DIGEST = {1: "a1a7cbb1ad89"}


@pytest.fixture(autouse=True)
def _own_card_store(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBENODE_CARD_STORE", str(tmp_path / "card-store"))
    monkeypatch.setattr(cl, "FLAGS_PATH", tmp_path / "no-flags.jsonl")
    monkeypatch.setattr(cl, "KANBAN_DB", tmp_path / "no-workflow.db")
    monkeypatch.setattr(cl, "WINDOW_PATH", tmp_path / "no-window.json")


def _summary(**over):
    card = {"type": "done", "title": "Export button", "headline": "Export works",
            "verified": [{"check": "export test", "result": "passed", "ok": True}]}
    card.update(over)
    return card


def _card(**over):
    return "Finished.\n```handoff\n" + json.dumps(_summary(**over)) + "\n```"


_n = iter(range(1, 10_000))


def _user(ts, text, **extra):
    return {"type": "user", "timestamp": ts, "uuid": f"u{next(_n)}",
            "message": {"role": "user", "content": text}, **extra}


def _bot(ts, text, **message):
    return {"type": "assistant", "timestamp": ts, "uuid": f"a{next(_n)}",
            "message": {"role": "assistant", "content": [{"type": "text", "text": text}], **message}}


def _reply(ts, mid, written, model="model-a", effort="high", fresh=100, reread=1000, text="working"):
    """A model reply with its token usage, as a transcript records it."""
    entry = _bot(ts, text, id=mid, model=model,
                 usage={"input_tokens": fresh, "cache_creation_input_tokens": 0,
                        "cache_read_input_tokens": reread, "output_tokens": written})
    entry["effort"] = effort
    return entry


def _write(root, project, sid, entries):
    d = root / project
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{sid}.jsonl").write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
    return d


def _delivered(ledger):
    return [r for r in ledger if r["delivered_at"]]


# ── The definition, as rules with examples ──────────────────────────────

def test_the_rule_set_is_the_one_its_version_names():
    rules = cl.__doc__.split("1. Whose words.")[1].split("Five counts are kept apart")[0]
    digest = hashlib.sha256(" ".join(rules.split()).encode("utf-8")).hexdigest()[:12]
    assert RULES_DIGEST.get(cl.UNIT_VERSION) == digest


def test_only_the_persons_own_messages_are_requests(tmp_path):
    _write(tmp_path, "P", "s", [
        _user("2026-11-01T10:00:00Z", "<task-notification>job 4 finished</task-notification>"),
        _user("2026-11-01T10:01:00Z", "[VibeNode watchdog] you stopped early"),
        _user("2026-11-01T10:02:00Z", "a summary of the earlier conversation", isCompactSummary=True),
        _user("2026-11-01T10:03:00Z", "a note from another session", origin={"kind": "peer"}),
        _user("2026-11-01T10:04:00Z", "check in on the job", isMeta=True),
        _user("2026-11-01T10:05:00Z", "Add a dark theme to the report"),
        _bot("2026-11-01T10:09:00Z", _card()),
    ])
    [row] = cl.build(tmp_path)
    assert row["request"] == "Add a dark theme to the report"
    assert row["interventions"] == 1


def test_a_session_a_program_started_is_no_request_and_its_cost_is_kept_apart(tmp_path):
    _write(tmp_path, "P", "run", [
        _user("2026-11-01T10:00:00Z", "summarise this file", entrypoint="sdk-cli"),
        _reply("2026-11-01T10:01:00Z", "m1", 50, text=_card()),
    ])
    _write(tmp_path, "P", "role", [
        _user("2026-11-01T11:00:00Z", "You are the drafting agent of a filing system. Draft section 2."),
        _reply("2026-11-01T11:01:00Z", "m2", 70, text=_card()),
    ])
    ledger = cl.build(tmp_path)
    assert list(ledger) == [] and ledger.program_sessions == 2
    assert ledger.loose_tokens == (100 + 1000 + 50) + (100 + 1000 + 70)


def test_a_copied_session_is_counted_once(tmp_path):
    first = [_user("2026-11-01T10:00:00Z", "add an export button"),
             _reply("2026-11-01T10:01:00Z", "m1", 40, text=_card())]
    _write(tmp_path, "P", "short", first)
    _write(tmp_path, "P", "long", first + [_user("2026-11-01T10:30:00Z", "now add an import button"),
                                           _reply("2026-11-01T10:31:00Z", "m2", 60, text=_card(title="Import"))])
    ledger = cl.build(tmp_path)
    assert [r["capability"] for r in ledger] == ["Export button", "Import"]
    assert {r["session"] for r in ledger} == {"long"}          # the file that holds all of it
    assert sum(r["tokens"]["written"] for r in ledger) == 100  # each reply once
    assert ledger.loose_tokens == 0                            # and the copy's reply is not counted apart either


def test_one_message_is_one_request_however_much_it_lists(tmp_path):
    _write(tmp_path, "P", "s", [
        _user("2026-11-01T10:00:00Z", "Here is the review:\n- the export fails on empty rows\n"
                                      "- the csv header is missing\n- the tab name is unclear"),
        _bot("2026-11-01T10:20:00Z", _card()),
    ])
    assert len(cl.build(tmp_path)) == 1


# ── Done when ───────────────────────────────────────────────────────────

FIVE = ["add a search box", "add a sort menu", "add a csv export", "add a print view", "add a dark theme"]


def _five(tmp_path, name, summaries):
    entries, minute = [], 0
    for i, ask in enumerate(FIVE):
        entries.append(_user(f"2026-11-01T10:{minute:02d}:00Z", ask))
        minute += 2
        if summaries == 5:
            entries.append(_bot(f"2026-11-01T10:{minute:02d}:00Z", _card(title=f"Item {i}")))
            minute += 2
    if summaries == 1:
        entries.append(_bot(f"2026-11-01T10:{minute:02d}:00Z", _card(title="All five")))
    _write(tmp_path / name, "P", "s", entries)
    return cl.build(tmp_path / name)


def test_five_enhancements_count_by_the_asks_not_by_the_summaries(tmp_path):
    # Asked for one at a time and delivered in five summaries: five.
    assert len(_delivered(_five(tmp_path, "five", 5))) == 5
    # The same five messages with the session answering in ONE summary: the
    # first opens a request and the other four steer it, so the session's
    # choice of how many summaries to write never changes what is counted
    # for a given set of asks made the same way.
    one = _five(tmp_path, "one", 1)
    assert len(_delivered(one)) == 1 and one[0]["interventions"] == 5

    # One message asking for all five is one request whether the session
    # closes it with one summary or goes on to write four more.
    ask = _user("2026-11-01T10:00:00Z", "; ".join(FIVE))
    _write(tmp_path / "a", "P", "s", [ask, _bot("2026-11-01T10:30:00Z", _card())])
    _write(tmp_path / "b", "P", "s", [ask] + [_bot(f"2026-11-01T10:{30 + i}:00Z", _card(title=f"Part {i}"))
                                              for i in range(5)])
    assert len(_delivered(cl.build(tmp_path / "a"))) == len(_delivered(cl.build(tmp_path / "b"))) == 1


def test_work_that_took_three_turns_is_one_capability(tmp_path):
    _write(tmp_path, "P", "s", [
        _user("2026-11-01T10:00:00Z", "rebuild the settings page"),
        _bot("2026-11-01T10:10:00Z", _card(type="needs_you", needs={"kind": "decision", "ask": "Tabs or one page?"})),
        _user("2026-11-01T10:12:00Z", "Tabs"),
        _bot("2026-11-01T10:30:00Z", _card(status={"done": ["tabs"], "remaining": ["the save button"]})),
        _user("2026-11-01T10:31:00Z", "keep going"),
        _bot("2026-11-01T10:50:00Z", _card(title="Settings page")),
    ])
    [row] = cl.build(tmp_path)
    assert row["capability"] == "Settings page" and row["summaries"] == 3
    assert row["interventions"] == 3
    # 10:12 comes twelve minutes after 10:00 (attention); 10:31 after a longer gap (one minute).
    assert row["starting_min"] == 1 and row["steering_min"] == 12 + 1 and row["reviewing_min"] == 0


def test_a_redo_after_problem_adds_no_capability_and_lands_on_the_original(tmp_path):
    _write(tmp_path, "P", "s", [
        _user("2026-11-01T10:00:00Z", "add an export button"),
        _reply("2026-11-01T10:01:00Z", "m1", 40),
        _bot("2026-11-01T10:05:00Z", _card()),
        _user("2026-11-01T10:08:00Z", "Problem: the file it writes is empty"),
        _reply("2026-11-01T10:09:00Z", "m2", 60),
        _user("2026-11-01T10:10:00Z", "it is the second sheet that matters"),
        _bot("2026-11-01T10:20:00Z", _card(title="Export fixed")),
        _user("2026-11-01T10:40:00Z", "now add an import button"),
        _bot("2026-11-01T10:45:00Z", _card(title="Import")),
    ])
    first, second = cl.build(tmp_path)
    assert first["capability"] == "Export button"        # counted once, under its first delivery
    assert first["came_back"] and first["came_back_how"] == "problem" and first["redos"] == 1
    assert first["delivered_at"].startswith("2026-11-01T10:05")
    assert first["interventions"] == 3
    # Attention runs from the person's previous message: the verdict at 10:08
    # carries eight minutes, the redo's steering at 10:10 two.  Both are reviewing.
    assert first["starting_min"] == 1 and first["steering_min"] == 0 and first["reviewing_min"] == 8 + 2
    assert first["tokens"]["written"] == 100                                  # the redo's reply is charged here
    assert second["capability"] == "Import" and not second["came_back"]


def test_a_capability_younger_than_the_window_is_in_no_rate(tmp_path):
    entries = []
    for i in range(25):
        entries += [_user(f"2026-11-{1 + i:02d}T10:00:00Z", f"build part {i}"),
                    _bot(f"2026-11-{1 + i:02d}T10:05:00Z", _card(title=f"Part {i}"))]
        if i in (0, 24):
            entries.append(_user(f"2026-11-{1 + i:02d}T10:06:00Z", "Problem: it does not open"))
            entries.append(_bot(f"2026-11-{1 + i:02d}T10:09:00Z", _card()))
    _write(tmp_path, "P", "s", entries)
    ledger = cl.build(tmp_path, window=14)
    now = dt.datetime(2026, 11, 26, tzinfo=dt.timezone.utc)
    total = cl.tally(ledger, now, 14)
    # Delivered Nov 1..25; on Nov 26 only Nov 1..12 are fourteen days old.
    assert total["delivered"] == 25 and total["came_back"] == 2
    assert total["matured"] == 11 and total["maturing"] == 14
    assert total["came_back_matured"] == 1          # the young comeback is in no rate
    assert total["came_back_rate"] is None          # and eleven is under the floor: no rate at all
    later = cl.tally(ledger, dt.datetime(2026, 12, 31, tzinfo=dt.timezone.utc), 14)
    assert later["matured"] == 25 and later["came_back_rate"] == round(2 / 25, 3)


def test_a_turn_that_ends_at_the_summary_check_is_read(tmp_path):
    name = card_refs.store(_summary(title="Ended at the check"))
    assert card_refs.mark_closing("toolu_closed1", name)
    passed = "OK: this summary passed and is on record.\n" + card_refs.ref_block(name)
    other = card_refs.store(_summary(title="Passing check, no record"))
    passed_other = "OK: this summary passed and is on record.\n" + card_refs.ref_block(other)

    def result(ts, tool_use_id, text):
        return _user(ts, [{"type": "tool_result", "tool_use_id": tool_use_id, "content": text}])

    _write(tmp_path, "P", "s", [
        _user("2026-11-01T10:00:00Z", "add an export button"),
        result("2026-11-01T10:05:00Z", "toolu_closed1", passed),     # no assistant message follows
        _user("2026-11-01T10:30:00Z", "now add an import button"),
        result("2026-11-01T10:35:00Z", "toolu_other", passed_other),
        _user("2026-11-01T10:50:00Z", "and a print view"),
        _bot("2026-11-01T10:55:00Z", "Done.\n" + card_refs.ref_block(card_refs.store(_summary(title="By pointer")))),
    ])
    assert [r["capability"] for r in cl.build(tmp_path)] == [
        "Ended at the check", "Passing check, no record", "By pointer"]


def test_a_summary_that_cannot_be_read_closes_nothing_and_is_reported(tmp_path):
    _write(tmp_path, "P", "s", [
        _user("2026-11-01T10:00:00Z", "add an export button"),
        _bot("2026-11-01T10:05:00Z", "Done.\n" + card_refs.ref_block("0" * 32)),
    ])
    ledger = cl.build(tmp_path)
    assert ledger[0]["status"] == "open" and ledger.unread_summaries == 1


def test_the_weekly_line_shows_the_five_counts_hours_cost_and_the_split(tmp_path):
    _write(tmp_path, "P", "s", [
        _user("2026-11-02T10:00:00Z", "add an export button"),
        _reply("2026-11-02T10:01:00Z", "m1", 400, fresh=1000, reread=5000),
        _bot("2026-11-02T10:05:00Z", _card()),
        _user("2026-11-02T10:07:00Z", "Done"),
        _user("2026-11-02T10:10:00Z", "why is the build slow"),
        _bot("2026-11-02T10:12:00Z", _card(type="explain", verified=[])),
        _user("2026-11-02T10:20:00Z", "tidy the header"),
        _bot("2026-11-02T10:25:00Z", _card(title="Header", verified=[])),
    ])
    ledger = cl.build(tmp_path)
    prices = {"model-a": {"fresh": 2.0, "reread": 0.5, "written": 10.0}}
    [line] = cl.lines(ledger, NOW, prices)
    assert line["week_of"] == "2026-11-02"
    assert (line["requested"], line["delivered"], line["verified"], line["accepted"], line["came_back"]) \
        == (3, 2, 1, 1, 0)
    assert line["answered"] == 1 and line["verified_meaning"] == 1
    # 10:00 one minute, 10:07 seven, 10:10 three (the question), 10:20 ten.
    assert line["active_hours"] == round((1 + 7 + 3 + 10) / 60, 1)
    assert (line["starting_min"], line["steering_min"], line["reviewing_min"]) == (1 + 10.0, 0.0, 7.0)
    assert line["tokens"] == {"fresh": 1000, "reread": 5000, "written": 400}
    assert line["dollars"] == round((1000 * 2.0 + 5000 * 0.5 + 400 * 10.0) / 1e6, 2)
    assert "dollars" not in cl.lines(ledger, NOW)[0]               # no price table: no dollars
    assert "dollars" not in cl.lines(ledger, NOW, {"other-model": {"written": 1}})[0]
    head = cl.headline(ledger, dt.datetime(2026, 11, 4, tzinfo=dt.timezone.utc))
    assert head["week"]["delivered"] == 2 and head["previous"] is None
    assert head["verified_means"] == cl.VERIFIED_WORDS[1]


def test_two_meanings_of_verified_are_never_added_together():
    def row(meaning):
        return {"delivered_at": "2026-11-02T10:00:00+00:00", "status": "delivered", "verified": True,
                "verified_meaning": meaning, "accepted": False, "came_back": False, "redos": 0,
                "starting_min": 0, "steering_min": 0, "reviewing_min": 0, "interventions": 1,
                "tokens": {"fresh": 0, "reread": 0, "written": 0}, "model": ""}
    total = cl.tally([row(1), row(1), row(2)], NOW)
    assert total["verified_by_meaning"] == {"1": 2, "2": 1}
    assert total["verified"] is None and total["verified_meaning"] is None


# ── What it costs, and whose minutes ────────────────────────────────────

def test_each_reply_is_counted_once_and_sub_agents_are_included(tmp_path):
    d = _write(tmp_path, "P", "s", [
        _user("2026-11-01T10:00:00Z", "add an export button"),
        _reply("2026-11-01T10:01:00Z", "m1", 10),
        _reply("2026-11-01T10:01:01Z", "m1", 40),          # the same reply, written again as it grew
        _reply("2026-11-01T10:02:00Z", "m2", 60, model="model-b", effort="low"),
        _bot("2026-11-01T10:05:00Z", _card()),
    ])
    agents = d / "s" / "subagents"
    agents.mkdir(parents=True)
    (agents / "agent-1.jsonl").write_text(
        json.dumps(_reply("2026-11-01T10:03:00Z", "m3", 500, model="model-b", effort="low")) + "\n",
        encoding="utf-8")
    [row] = cl.build(tmp_path)
    assert row["tokens"]["written"] == 40 + 60 + 500 and row["replies"] == 3
    assert (row["model"], row["effort"]) == ("model-b", "low")     # whoever wrote most of it
    assert list(cl.by_model(cl.build(tmp_path), NOW)) == ["model-b · low"]


def test_attention_is_one_timeline_across_parallel_sessions(tmp_path):
    _write(tmp_path, "P", "a", [
        _user("2026-11-01T10:00:00Z", "task a"),
        _user("2026-11-01T10:10:00Z", "more on a"),
        _bot("2026-11-01T10:11:00Z", _card(title="A")),
    ])
    _write(tmp_path, "P", "b", [
        _user("2026-11-01T10:05:00Z", "task b"),
        _bot("2026-11-01T10:06:00Z", _card(title="B")),
    ])
    ledger = cl.build(tmp_path)
    rows = {r["capability"]: r for r in ledger}
    # 10:00 first message (1 min), 10:05 in b (5 min), 10:10 in a (5 min):
    # eleven minutes in all, never the 10 + 5 of two separate clocks.
    assert rows["A"]["attention_min"] + rows["B"]["attention_min"] == 11
    assert rows["B"]["attention_min"] == 5
    assert ledger.active_min == {"2026-10-26": 11.0}


def test_refused_summaries_and_automated_messages_are_not_the_persons(tmp_path):
    _write(tmp_path, "C--Users-x-Documents-Proj", "s1", [
        _user("2026-11-01T10:00:00Z", "add an export button"),
        _bot("2026-11-01T10:05:00Z", _card(title="Too long version")),
        _user("2026-11-01T10:05:01Z", "Stop hook feedback: too long"),
        _user("2026-11-01T10:06:00Z", "[VibeNode watchdog] you stopped early"),
        _bot("2026-11-01T10:07:00Z", _card()),
        _user("2026-11-01T10:08:00Z", "Done"),
    ])
    [row] = cl.build(tmp_path)
    assert row["capability"] == "Export button"
    assert row["interventions"] == 2          # the request and the verdict; never the watchdog or the refusal
    assert row["accepted"] is True            # the next message said Done
    assert row["project"] == "Proj"


def test_a_session_with_no_summary_is_unread_not_delivered(tmp_path):
    _write(tmp_path, "P", "s", [
        _user("2026-11-01T10:00:00Z", "add an export button"),
        _bot("2026-11-01T10:05:00Z", "It is in.", stop_reason="end_turn"),
        _user("2026-11-01T10:30:00Z", "now add an import button"),
        _bot("2026-11-01T10:35:00Z", "Also in.", stop_reason="end_turn"),
    ])
    ledger = cl.build(tmp_path)
    assert [r["status"] for r in ledger] == ["unread", "unread"]
    total = cl.tally(ledger, NOW)
    assert (total["requested"], total["delivered"], total["unread"]) == (2, 0, 2)


# ── Verdicts on record beside the transcript ────────────────────────────

def test_the_done_mark_in_the_sidebar_counts_as_accepted(tmp_path):
    d = _write(tmp_path, "P", "s", [
        _user("2026-11-01T10:00:00Z", "fix it"),
        _bot("2026-11-01T10:01:00Z", _card()),
    ])
    (d / "_session_holds.json").write_text(json.dumps(
        {"s": {"state": "done", "at": 0, "set": 1793527380}}), encoding="utf-8")   # 10:03 that day
    [row] = cl.build(tmp_path)
    assert row["accepted"] is True and row["reviewing_min"] == 3


def test_a_flag_and_a_workflow_rework_mark_the_delivery_as_came_back(tmp_path):
    _write(tmp_path, "P", "flagged", [_user("2026-11-01T10:00:00Z", "fix the header"),
                                      _bot("2026-11-01T10:05:00Z", _card(title="Header"))])
    _write(tmp_path, "P", "reworked", [_user("2026-11-01T11:00:00Z", "fix the footer"),
                                       _bot("2026-11-01T11:05:00Z", _card(title="Footer"))])
    _write(tmp_path, "P", "fine", [_user("2026-11-01T12:00:00Z", "fix the sidebar"),
                                   _bot("2026-11-01T12:05:00Z", _card(title="Sidebar"))])
    flags = tmp_path / "flags.jsonl"
    flags.write_text(json.dumps({"session": "flagged", "at": "2026-11-02T09:00:00+0000"}) + "\n", encoding="utf-8")
    db = tmp_path / "workflow.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        "CREATE TABLE task_status_history (task_id TEXT, new_status TEXT, changed_at TEXT);"
        "CREATE TABLE task_sessions (task_id TEXT, session_id TEXT);"
        "INSERT INTO task_sessions VALUES ('t1', 'reworked');"
        "INSERT INTO task_status_history VALUES ('t1', 'validating', '2026-11-01T11:06:00+00:00');"
        "INSERT INTO task_status_history VALUES ('t1', 'remediating', '2026-11-03T08:00:00+00:00');")
    conn.commit()
    conn.close()
    rows = {r["capability"]: r for r in cl.build(tmp_path, flags=flags, kanban=db)}
    assert (rows["Header"]["came_back"], rows["Header"]["came_back_how"]) == (True, "flag")
    assert (rows["Footer"]["came_back"], rows["Footer"]["came_back_how"]) == (True, "workflow")
    assert rows["Footer"]["came_back_after_days"] == pytest.approx(1.87, abs=0.01)
    assert not rows["Sidebar"]["came_back"]


def test_the_window_is_fixed_once_history_holds_enough_comebacks():
    def rows(n, lag):
        return [{"came_back": True, "came_back_after_days": lag} for _ in range(n)]
    assert cl.window_from_history(rows(cl.RATE_FLOOR - 1, 1.0)) is None
    assert cl.window_from_history(rows(18, 0.2) + rows(2, 6.5)) == 1     # nine in ten were in by day one
    assert cl.window_from_history(rows(10, 0.2) + rows(10, 6.5)) == 7


# ── The page and the files ──────────────────────────────────────────────

def test_the_report_page_is_written(tmp_path):
    _write(tmp_path, "P", "s", [_user("2026-11-01T10:00:00Z", "add an export button"),
                                _bot("2026-11-01T10:01:00Z", _card())])
    out, page = tmp_path / "ledger.jsonl", tmp_path / "ledger.html"
    assert cl.main(["--projects", str(tmp_path), "--out", str(out), "--html", str(page)]) == 0
    row = json.loads(out.read_text(encoding="utf-8").splitlines()[0])
    assert row["capability"] == "Export button" and row["unit"] == cl.UNIT_VERSION
    text = page.read_text(encoding="utf-8")
    assert "1 delivered of 1 requested · 1 verified · 0 accepted · 0 came back" in text
    assert cl.VERIFIED_WORDS[1] in text and "By model and reasoning level" in text
    assert "no rate" in text or "none old enough" in text


def test_the_short_weekly_form_still_reads_as_before(tmp_path):
    _write(tmp_path, "P", "s", [_user("2026-11-01T10:00:00Z", "add an export button"),
                                _bot("2026-11-01T10:01:00Z", _card())])
    assert dict(cl.weekly(cl.build(tmp_path))) == {"2026-10-26": [1, 1.0, 1.0]}
    assert cl.is_capability(_summary()) and not cl.is_capability(_summary(type="explain"))
    assert not cl.is_capability(_summary(status={"remaining": ["wire it up"]}))
