"""Safeguards: a correction given once becomes a check (src/engine/safeguards.py).

A session that gets a Problem reply or a flag proposes one safeguard for its
project: a tool guard, a stop check or a test.  The proposal is tried first,
enforces nothing until the user's own Approve message, and after that is
counted: how often it stops something, how often the user lets it through.
Silence never lists a serious safeguard for review, three let-throughs list
any as noisy, and a project's notes cannot grow past their limit once that
rule enforces.

Every project, sentence and fault here is made up.
"""
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from engine import handoff_check as hc
from engine import handoff_rules as rules
from engine import safeguards as sg
from engine import smart_termination as st
from engine import tool_guards
from engine.handoff_evidence import Action

SID = "made-up-session"
OTHER = "another-made-up-session"
PASSED = "======== 3 passed in 0.20s ========"
FAILED = "======== 1 failed, 2 passed in 0.31s ========"

GUARD = '''
def decide(tool_name, tool_input, cwd):
    if tool_name == "Bash" and "drop table orders" in str(tool_input.get("command", "")).lower():
        return "This would delete the orders table."
    return None
'''
GUARD_CASE = {"fault": {"tool": "Bash", "input": {"command": "psql -c 'DROP TABLE orders'"}},
              "clean": {"tool": "Bash", "input": {"command": "psql -c 'SELECT count(*) FROM orders'"}}}
CHECK = '''
def problems(card, message, facts):
    if card.get("type") == "done" and "export" in str(card.get("title", "")).lower() \\
            and not any("row count" in str(v.get("check", "")).lower() for v in card.get("verified") or []):
        return ["An export summary must show the row count was compared."]
    return []
'''
CHECK_CASE = {"fault": {"card": {"type": "done", "title": "Order export", "verified": []}},
              "clean": {"card": {"type": "done", "title": "Order export",
                                 "verified": [{"check": "Row count compared", "result": "412 of 412"}]}}}
WHAT_GUARD = "Refuse a step that deletes the orders table"
WHAT_CHECK = "An export summary must show the row count was compared"
WHAT_TEST = "The export keeps the last row of every page"

GOOD = {
    "type": "done",
    "stands": "applied",
    "path": ["Orders"],
    "title": "Order export",
    "headline": "The shop's order export keeps the last row of every page again.",
    "context": "The export dropped the last row of a page.",
    "answer": "The export now writes every row, and a check was proposed so the same fault is caught next time.",
    "explained": ("## What happened\nThe order export left out the last row of each page. The page loop "
                  "stopped one row early. It now runs to the end of the page, and the export of the sample "
                  "month holds every order. A check for this project is proposed further down, for you to approve."),
    "full_answer": "## Detail\nThe page loop ran one row short; it now runs to the end.",
    "what_was_done": "Changed the page loop of the export",
    "checked": "Ran the export tests: 3 passed",
    "zoom": {"big": "Order export", "task": "Export drops the last row", "now": "Every row is exported"},
    "status": {"done": ["Export writes every row"], "remaining": [], "broken": []},
    "verified": [{"check": "Row count compared", "result": "412 of 412", "ok": True}],
    "links": [{"label": "Export page", "kind": "link", "url": "http://127.0.0.1:8000/export"}],
    "validate": {"how": "Export a month and count the rows.", "url": "http://127.0.0.1:8000/export"},
    "needs": {"kind": "none", "why": "The export is fixed and checked.", "next": "Nothing follows."},
}


class History:
    """A session's history file, written one line per block as the CLI does."""

    def __init__(self, path: Path):
        self.path = path
        self.n = 0
        path.write_text("", encoding="utf-8")

    def _add(self, row: dict) -> "History":
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")
        return self

    def says(self, text: str) -> "History":
        return self._add({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}})

    def user(self, text: str, **extra) -> "History":
        return self._add({"type": "user", "message": {"content": text}, **extra})

    def call(self, name: str, result: str = "ok", error: bool = False, **inp) -> "History":
        self.n += 1
        tid = f"toolu_{self.n:04d}"
        self._add({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": tid, "name": name, "input": inp}]}})
        return self._add({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": tid,
                                                                   "content": result, "is_error": error}]}})

    def run(self, command: str, result: str = PASSED, **kw) -> "History":
        return self.call("Bash", result=result, command=command, **kw)


@pytest.fixture
def box(monkeypatch, tmp_path):
    """Safeguards switched on against a folder of their own, a made-up
    project, and one session's history file."""
    project = tmp_path / "shop"
    (project / "src").mkdir(parents=True)
    modes = {sg.PREF_PROPOSE: "observe", sg.PREF_NOTES: "observe"}
    history = History(tmp_path / "session.jsonl")
    monkeypatch.setenv("VIBENODE_SAFEGUARDS", "1")
    monkeypatch.setenv("VIBENODE_SAFEGUARDS_DIR", str(tmp_path / "record"))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    monkeypatch.setattr(sg, "mode", lambda pref: modes[pref])
    monkeypatch.setattr(sg, "history_path", lambda sid, cwd="": history.path)
    monkeypatch.setattr(sg, "histories_dir", lambda: tmp_path / "histories")
    monkeypatch.chdir(project)
    sg.reset_caches()
    sg._watched.clear()
    sg._notes_seen.clear()
    sg._timing.clear()
    files = tmp_path / "work"
    files.mkdir()

    def write(name: str, text) -> str:
        p = files / name
        p.write_text(text if isinstance(text, str) else json.dumps(text), encoding="utf-8")
        return str(p)

    def propose_guard(session=SID, klass="ordinary", what=WHAT_GUARD, body=GUARD, case=GUARD_CASE, **kw):
        return sg.propose(project, kind="tool_guard", klass=klass, what=what, session_id=session,
                          file=write("guard.py", body), case=case, **kw)

    def propose_check(session=SID, klass="ordinary", what=WHAT_CHECK, body=CHECK, case=CHECK_CASE, **kw):
        return sg.propose(project, kind="stop_check", klass=klass, what=what, session_id=session,
                          file=write("check.py", body), case=case, **kw)

    def approve(rec_or_id, session=SID, now=None):
        aid = rec_or_id if isinstance(rec_or_id, str) else rec_or_id["id"]
        return sg.apply_approvals(project, [aid], session, now=now)

    def facts(last_user="", actions=(), session=SID):
        return SimpleNamespace(cwd=str(project), session_id=session, last_user=last_user,
                               turn_actions=list(actions), actions=list(actions), requests=[], history=[])

    out = SimpleNamespace(project=project, history=history, modes=modes, write=write, tmp=tmp_path,
                          guard=propose_guard, check=propose_check, approve=approve, facts=facts,
                          reg=lambda: sg.load(project), events=lambda: sg.events(project))
    yield out
    sg.reset_caches()


def fault_call():
    return "Bash", {"command": "psql -c 'DROP TABLE orders'"}


def clean_call():
    return "Bash", {"command": "ls src"}


# ── Done when 1: a Problem reply yields one proposed check with its Approve ──

def test_a_problem_reply_yields_one_proposed_check_with_its_approve(box):
    box.history.user("Problem: the cleanup step deleted the orders table")
    lines = []
    code = sg.main(["propose", "--kind", "tool_guard", "--class", "serious", "--what", WHAT_GUARD,
                    "--file", box.write("guard.py", GUARD), "--case", box.write("case.json", GUARD_CASE)], out=lines.append)
    assert code == 0 and "enforces nothing yet" in lines[0]
    recs = list(box.reg()["safeguards"].values())
    assert len(recs) == 1 and recs[0]["state"] == "proposed" and recs[0]["origin"] == "problem"
    card = sg.attach_for(dict(GOOD), SID, str(box.project))
    band = card["approval"]
    assert band["id"] == recs[0]["id"] and band["id"].startswith("sg-")
    assert "serious safeguard" in band["what"] and "shop" in band["what"] and WHAT_GUARD in band["what"]
    assert "Nothing enforces it until you approve" in band["answer"]
    # The person's words stay in the private record, beside the case.
    case = json.loads((sg.data_dir() / sg.key_of(box.project) / "cases" / (band["id"] + ".json")).read_text())
    assert case["words"].startswith("Problem: the cleanup step")


def test_a_flag_counts_as_sending_work_back_and_a_plain_message_does_not(box):
    assert sg.came_back("Flagged summary: too long") == "flag"
    assert sg.came_back("⟦VN-NOTE⟧\nhidden\n⟦/VN-NOTE⟧\n\nProblem: wrong total") == "problem"
    assert sg.came_back("There is a problem: the total is wrong") == ""
    assert sg.came_back("") == ""


def test_one_proposal_waits_per_session(box):
    first = box.guard()
    second = box.check()
    states = {r["id"]: r["state"] for r in box.reg()["safeguards"].values()}
    assert states == {first["id"]: "withdrawn", second["id"]: "proposed"}
    assert sg.band_for(SID, str(box.project))["id"] == second["id"]
    assert sg.band_for(OTHER, str(box.project)) is None         # another session's summary carries no button for it


def test_the_band_the_check_writes_passes_the_summary_rules(box):
    box.guard()
    card = sg.attach_for(dict(GOOD), SID, str(box.project))
    with_band = "```handoff\n" + json.dumps(card) + "\n```"
    plain = "```handoff\n" + json.dumps(GOOD) + "\n```"
    assert rules.review(plain) is None, rules.review(plain)
    assert rules.review(with_band) is None, rules.review(with_band)
    assert rules.card_words(card) == rules.card_words(GOOD)      # the band is outside the word count


def test_a_band_that_differs_from_the_record_is_refused(box):
    rec = box.guard()
    forged = dict(GOOD, approval={"id": rec["id"], "what": "Something harmless", "answer": "Fine."})
    said = sg.problems(box.facts(), forged, SID)
    assert len(said) == 1 and "differs from the record" in said[0]
    true = sg.attach_for(dict(GOOD), SID, str(box.project))
    assert sg.problems(box.facts(), true, SID) == []
    # Another rule's band (not ours) is left alone, and so is a card with none.
    assert sg.problems(box.facts(), dict(GOOD, approval={"id": "bar-0a1b2c3d", "what": "x"}), SID) == []
    assert sg.attach_for(dict(GOOD, approval={"id": "bar-0a1b2c3d", "what": "x"}), SID, str(box.project))["approval"]["id"] == "bar-0a1b2c3d"


def test_the_band_is_held_to_the_record_when_the_folder_is_not_known(box):
    """A stop that cannot tell which folder a summary came from still knows
    the record: the true band passes and a retold one goes back."""
    rec = box.guard()
    true = sg.attach_for(dict(GOOD), SID, str(box.project))
    retold = dict(GOOD, approval=dict(true["approval"], what="Add an ordinary safeguard to shop: something harmless"))
    for facts in (None, SimpleNamespace(cwd="", session_id=SID), SimpleNamespace(cwd=str(box.tmp), session_id=OTHER)):
        assert sg.problems(facts, true, SID) == []
        assert len(sg.problems(facts, retold, SID)) == 1
    box.approve(rec)                                    # answered: the band no longer stands for anything
    assert len(sg.problems(None, true, SID)) == 1


def test_a_project_reached_through_a_link_is_the_same_project(box):
    link = box.tmp / "shop-link"
    try:
        link.symlink_to(box.project, target_is_directory=True)
    except OSError:                       # Windows without the symlink privilege: a junction is a link too
        import _winapi
        _winapi.CreateJunction(str(box.project), str(link))
    rec = sg.propose(link, kind="tool_guard", klass="ordinary", what=WHAT_GUARD, session_id=SID,
                     file=box.write("guard.py", GUARD), case=GUARD_CASE)
    assert sg.apply_approvals(link, [rec["id"]], SID) == [(rec["id"], "active")]
    assert [p.name for p in sg.data_dir().iterdir() if p.is_dir()] == [sg.key_of(box.project)]     # one record
    assert sg.guard_decide(*fault_call(), str(box.project)) is not None
    assert sg.guard_decide(*fault_call(), str(link / "src")) is not None


def test_the_summary_check_puts_the_band_on_the_summary(box, monkeypatch):
    from shared import card_refs
    monkeypatch.setattr(card_refs, "enabled", lambda: True)
    rec = box.guard()
    card = hc._with_bar(dict(GOOD), SID, SimpleNamespace(cwd=str(box.project)))
    assert card["approval"]["id"] == rec["id"]


# ── What a proposal must show before it is put in front of the user ────────

def test_a_guard_that_misses_its_own_fault_is_refused(box):
    with pytest.raises(sg.Refused, match="did not catch the fault"):
        box.guard(body="def decide(tool_name, tool_input, cwd):\n    return None\n")
    assert box.reg()["safeguards"] == {}


def test_a_guard_that_stops_the_correct_case_is_refused(box):
    with pytest.raises(sg.Refused, match="also stopped the correct case"):
        box.guard(body="def decide(tool_name, tool_input, cwd):\n    return 'no'\n")


def test_a_file_that_does_not_load_or_lacks_its_function_is_refused(box):
    with pytest.raises(sg.Refused, match="does not load"):
        box.guard(body="def decide(:\n")
    with pytest.raises(sg.Refused, match="must define decide"):
        box.guard(body="x = 1\n")
    with pytest.raises(sg.Refused, match="two parts"):
        box.guard(case={"fault": {}})


@pytest.mark.parametrize("what", ["Guard it", "Refuse `rm` in the orders folder", "Refuse writes to src/orders",
                                  "Stop the drop_orders step from running", "x " * 120])
def test_the_sentence_the_user_approves_is_plain_words(box, what):
    with pytest.raises(sg.Refused):
        box.guard(what=what)


def test_the_class_and_kind_are_from_the_two_lists(box):
    with pytest.raises(sg.Refused, match="serious"):
        box.guard(klass="important")
    with pytest.raises(sg.Refused, match="kind"):
        sg.propose(box.project, kind="reminder", klass="ordinary", what=WHAT_GUARD, session_id=SID)


def test_the_proposal_is_counted_against_the_projects_past_before_the_user_is_asked(box):
    folder = box.tmp / "histories" / sg.key_of(box.project)
    folder.mkdir(parents=True)
    past = History(folder / "older.jsonl")
    past.run("ls src").run("psql -c 'DROP TABLE orders'").run("git status").call("Read", file_path="/x/y")
    rec = box.guard()
    assert rec["qualified"]["replay"] == {"seen": 4, "hits": 1, "unit": "tool calls"}
    assert "last 4 tool calls in this project it would have stopped 1" in sg.band_for(SID, str(box.project))["answer"]


# ── Done when 2: once approved, the seeded fault fails that check ──────────

def test_nothing_enforces_itself_before_the_users_tap(box):
    box.guard()
    assert sg.guard_decide(*fault_call(), str(box.project)) is None
    assert tool_guards.decide(*fault_call(), str(box.project)) is None


def test_once_approved_the_seeded_fault_fails_the_check(box):
    rec = box.guard()
    box.history.user(f"Approve {rec['id']}: Add an ordinary safeguard to shop: {WHAT_GUARD}")
    assert sg.sync(SID, str(box.project)) == [(rec["id"], "active")]
    why = sg.guard_decide(*fault_call(), str(box.project))
    assert why.startswith(f"[safeguard {rec['id']}] This would delete the orders table.")
    assert "override " + rec["id"] in why
    assert sg.guard_decide(*clean_call(), str(box.project)) is None
    # Through the hook every session's tool calls pass, and from a subfolder of the project.
    assert tool_guards.decide(*fault_call(), str(box.project / "src")).startswith(f"[safeguard {rec['id']}]")
    assert tool_guards.decide(*clean_call(), str(box.project)) is None
    assert sg.band_for(SID, str(box.project)) is None           # nothing left to approve


def test_another_project_is_never_asked(box):
    box.approve(box.guard())
    for name in ("bakery", "shop-old"):                 # a neighbour whose name only starts the same
        elsewhere = box.tmp / name
        elsewhere.mkdir()
        assert sg.guard_decide(*fault_call(), str(elsewhere)) is None
    assert sg.guard_decide(*fault_call(), "") is None


def test_the_stop_itself_sends_back_what_an_approved_safeguard_holds(box):
    """Through the stop's own review, past the tries it gives to polish:
    what a safeguard holds keeps going back."""
    from engine.handoff_evidence import TurnFacts
    rec = box.check()
    box.approve(rec)
    facts = TurnFacts(cwd=str(box.project), session_id=SID)
    faulty = "```handoff\n" + json.dumps(dict(GOOD, verified=[])) + "\n```"
    clean = "```handoff\n" + json.dumps(GOOD) + "\n```"
    reason = st.review(faulty, continued=False, sendbacks=st.MAX_SENDBACKS, facts=facts, self_check=False,
                       session_id=SID)
    assert reason and f"[safeguard {rec['id']}]" in reason and "row count" in reason
    passing = st.review(clean, continued=False, sendbacks=st.MAX_SENDBACKS, facts=facts, self_check=False,
                        session_id=SID)
    assert "[safeguard" not in (passing or "")           # a summary that shows the row count is not held by it


def test_the_bands_words_are_the_records_not_the_sessions(box):
    """A safeguard may be about the very words a summary must not use for its
    own work; the band states the record, so the wording rules leave it alone."""
    what = "Hold a release while any change is still untested"
    box.guard(what=what)
    card = sg.attach_for(dict(GOOD), SID, str(box.project))
    assert what in card["approval"]["what"]
    assert rules.review("```handoff\n" + json.dumps(card) + "\n```") is None
    said = rules.review("```handoff\n" + json.dumps(dict(GOOD, context="One change is still untested.")) + "\n```")
    assert said and "untested" in said                  # the same word in the session's own line goes back


def test_only_the_persons_own_message_approves(box):
    rec = box.guard()
    line = f"Approve {rec['id']}: {WHAT_GUARD}"
    box.history.says(line)                                              # the session's own words
    box.history.run("echo x", result=line)                              # a tool's output
    box.history.user(line, isMeta=True)                                 # a scheduled check-in
    box.history.user("[VibeNode watchdog] " + line)                     # an automated nudge
    box.history.user("Stop hook feedback: " + line)                     # the stop's own message
    box.history.user("please " + line)                                  # not the button's message
    box.history.user("Approve sg-00000000: something else")             # another safeguard
    assert sg.sync(SID, str(box.project)) == []
    assert sg.guard_decide(*fault_call(), str(box.project)) is None
    box.history.user("⟦VN-MOBILE⟧\nshown on a phone\n⟦/VN-MOBILE⟧\n" + line + "\n\nSent from a phone at 10:00")
    assert sg.sync(SID, str(box.project)) == [(rec["id"], "active")]
    assert sg.sync(SID, str(box.project)) == []                         # an approval acts once


def test_a_file_changed_after_it_was_proposed_is_not_what_was_approved(box):
    rec = box.guard()
    path = sg.data_dir() / sg.key_of(box.project) / (rec["id"] + ".py")
    path.write_text(GUARD + "\n# changed after the proposal\n", encoding="utf-8")
    assert box.approve(rec) == [(rec["id"], "changed")]
    assert box.reg()["safeguards"][rec["id"]]["state"] == "changed"
    assert sg.guard_decide(*fault_call(), str(box.project)) is None


def test_an_approved_stop_check_sends_the_faulty_summary_back(box):
    rec = box.check()
    faulty = dict(GOOD, verified=[])
    assert sg.problems(box.facts(), faulty, SID) == []          # proposed: it judges nothing yet
    box.approve(rec)
    said = sg.problems(box.facts(), faulty, SID)
    assert len(said) == 1 and said[0].startswith(f"[safeguard {rec['id']}] An export summary must show the row count")
    assert sg.problems(box.facts(), dict(GOOD), SID) == []
    # The stop itself: the reason is among what goes back, and a correct summary passes as before.
    assert any(rec["id"] in p for p in st.learned_problems(box.facts(), faulty, SID, ""))
    assert st.learned_problems(box.facts(), dict(GOOD), SID, "") == []


def _test_project(box):
    """A made-up project whose export has a fault a one-line check can see."""
    (box.project / "src" / "export.py").write_text("ROWS_PER_PAGE = 9\n", encoding="utf-8")       # the fault
    check = box.project / "check_export.py"
    check.write_text("import sys\nsys.path.insert(0, 'src')\nimport export\n"
                     "sys.exit(0 if export.ROWS_PER_PAGE == 10 else 1)\n", encoding="utf-8")
    return f'"{Path(sys.executable).as_posix()}" check_export.py'


def test_a_test_safeguard_must_have_been_seen_failing_and_pass_now(box):
    cmd = _test_project(box)
    make = lambda: sg.propose(box.project, kind="test", klass="ordinary", what=WHAT_TEST, session_id=SID,  # noqa: E731
                              cmd=cmd, covers=["src/export.py"], history=box.history.path)
    with pytest.raises(sg.Refused, match="never seen failing"):
        make()
    box.history.run(cmd, result="exit 1", error=True)                 # red, on the fault
    with pytest.raises(sg.Refused, match="does not pass now"):
        make()
    (box.project / "src" / "export.py").write_text("ROWS_PER_PAGE = 10\n", encoding="utf-8")      # the fix
    rec = make()
    assert rec["command"] == cmd and rec["qualified"]["clean"] == "passes now"
    with pytest.raises(sg.Refused, match="--covers"):
        sg.propose(box.project, kind="test", klass="ordinary", what=WHAT_TEST, session_id=SID, cmd=cmd,
                   history=box.history.path)


def test_an_approved_test_fails_on_the_seeded_fault_and_holds_a_done(box):
    cmd = _test_project(box)
    box.history.run(cmd, result="exit 1", error=True)
    (box.project / "src" / "export.py").write_text("ROWS_PER_PAGE = 10\n", encoding="utf-8")
    rec = sg.propose(box.project, kind="test", klass="ordinary", what=WHAT_TEST, session_id=SID, cmd=cmd,
                     covers=["src/export.py"], history=box.history.path)
    box.approve(rec)
    said = []
    assert sg.main(["run", rec["id"]], out=said.append) == 0 and said[-1].endswith("passes")
    (box.project / "src" / "export.py").write_text("ROWS_PER_PAGE = 9\n", encoding="utf-8")       # the fault again
    assert sg.main(["run", rec["id"]], out=said.append) == 1 and said[-1].endswith("FAILS")

    edit = Action("Edit", str(box.project / "src" / "export.py"), True)
    ran = Action("Bash", cmd, True, PASSED)
    failed = Action("Bash", cmd, True, FAILED)
    held = sg.problems(box.facts(actions=[edit]), dict(GOOD), SID)
    assert len(held) == 1 and "not shown passing after that edit" in held[0] and cmd in held[0]
    assert len(sg.problems(box.facts(actions=[ran, edit]), dict(GOOD), SID)) == 1      # the run came before the edit
    assert len(sg.problems(box.facts(actions=[edit, failed]), dict(GOOD), SID)) == 1   # run, and failing
    assert sg.problems(box.facts(actions=[edit, ran]), dict(GOOD), SID) == []
    other = Action("Edit", str(box.project / "src" / "prices.py"), True)
    assert sg.problems(box.facts(actions=[other]), dict(GOOD), SID) == []              # a file it does not cover
    assert sg.problems(box.facts(actions=[edit]), dict(GOOD, type="needs_you"), SID) == []   # not a claim of done


# ── Done when 3 and 4: the review list ─────────────────────────────────────

YEAR = 365 * 86400


def test_a_serious_safeguard_silent_for_a_year_is_on_no_list(box):
    rec = box.guard(klass="serious")
    box.approve(rec, now=time.time() - YEAR)
    assert sg.review(box.project) == []


def test_an_ordinary_safeguard_that_stays_silent_is_listed_for_review_only(box):
    rec = box.guard()
    box.approve(rec, now=time.time() - YEAR)
    listed = sg.review(box.project)
    assert [(r["id"], [k for k, _ in r["reasons"]]) for r in listed] == [(rec["id"], ["silent"])]
    assert sg.guard_decide(*fault_call(), str(box.project)) is not None         # listed, still enforcing
    assert sg.review(box.project) == []                                         # and it just stopped something


def test_a_young_ordinary_safeguard_is_not_listed_for_silence(box):
    box.approve(box.guard(), now=time.time() - 30 * 86400)
    assert sg.review(box.project) == []


def _let_through(box, rec, why="The table is a scratch copy here"):
    req = sg.request_override(box.project, rec["id"], SID, why)
    band = sg.band_for(SID, str(box.project))
    assert band["id"] == req["id"] and band["id"].startswith("so-") and why in band["answer"]
    box.history.user(f"Approve {req['id']}: {band['what']}")
    assert sg.sync(SID, str(box.project)) == [(req["id"], "override")]
    return req


def test_letting_one_through_is_the_users_tap_one_use_in_the_asking_session(box, monkeypatch):
    rec = box.guard()
    box.approve(rec)
    assert sg.guard_decide(*fault_call(), str(box.project), SID) is not None
    sg.request_override(box.project, rec["id"], SID, "The table is a scratch copy here")
    assert sg.guard_decide(*fault_call(), str(box.project), SID) is not None    # asking changes nothing
    sg.update(box.project, lambda reg: reg["overrides"].clear())
    req = _let_through(box, rec)
    assert sg.guard_decide(*fault_call(), str(box.project), "another-session") is not None   # not its grant
    assert sg.guard_decide(*fault_call(), str(box.project)) is not None                       # no session named
    assert sg.guard_decide(*fault_call(), str(box.project), SID) is None                      # its one use
    assert sg.load(box.project)["overrides"][req["id"]]["state"] == "used"
    assert sg.guard_decide(*fault_call(), str(box.project), SID) is not None                  # used up
    assert any(e.get("event") == "override_used" and e.get("request") == req["id"]
               for e in sg.events(box.project))


def test_an_unused_grant_lapses(box, monkeypatch):
    rec = box.guard()
    box.approve(rec)
    _let_through(box, rec)
    real = time.time
    monkeypatch.setattr(sg.time, "time", lambda: real() + sg.OVERRIDE_SECONDS + 5)
    assert sg.guard_decide(*fault_call(), str(box.project), SID) is not None


def test_the_band_promises_one_use_in_this_session(box):
    rec = box.guard()
    box.approve(rec)
    sg.request_override(box.project, rec["id"], SID, "The table is a scratch copy here")
    band = sg.band_for(SID, str(box.project))
    assert "once" in band["answer"] and "this session" in band["answer"]
    assert "sets it aside" not in band["answer"] and "steps aside for" not in band["explained"]


def test_the_tool_guard_slot_passes_the_session_on(box):
    from engine import tool_guards
    rec = box.guard()
    box.approve(rec)
    _let_through(box, rec)
    assert tool_guards.decide(*fault_call(), str(box.project), session_id="another-session") is not None
    assert tool_guards.decide(*fault_call(), str(box.project), session_id=SID) is None


def test_a_safeguard_let_through_three_times_is_listed_as_noisy(box):
    rec = box.guard(klass="serious")
    box.approve(rec)
    for n in range(3):
        assert not any("noisy" in [k for k, _ in r["reasons"]] for r in sg.review(box.project))
        _let_through(box, rec, why=f"Scratch copy number {n} of the table")
    listed = sg.review(box.project)
    assert [(r["id"], r["reasons"][0][0]) for r in listed] == [(rec["id"], "noisy")]
    assert listed[0]["reasons"][0][1] == "you let it through 3 times; it caught something 0 times"
    assert sg.guard_decide("Bash", {"command": "psql -c 'DROP TABLE orders' --again"}, str(box.project), SID) is None   # one grant used
    assert sg.review(box.project)[0]["reasons"][0][1] == "you let it through 3 times; it caught something once"


def test_only_an_active_safeguard_can_be_let_through(box):
    rec = box.guard()
    with pytest.raises(sg.Refused, match="not an active safeguard"):
        sg.request_override(box.project, rec["id"], SID, "It is in the way here")
    box.approve(rec)
    with pytest.raises(sg.Refused, match="reason"):
        sg.request_override(box.project, rec["id"], SID, "no")


def test_a_safeguard_another_always_covers_is_listed_as_redundant(box):
    first = box.guard()
    box.approve(first)
    second = box.guard(session=OTHER, what="Refuse any step that drops a table",
                       body=GUARD.replace("drop table orders", "drop table"))
    box.approve(second, session=OTHER)
    for n in range(3):
        assert sg.guard_decide("Bash", {"command": f"psql -c 'DROP TABLE orders' --try {n}"}, str(box.project))
    listed = {r["id"]: [k for k, _ in r["reasons"]] for r in sg.review(box.project)}
    assert listed[first["id"]] == ["redundant"]
    # The wider one also fired alone, so nothing covers every case of it.
    assert sg.guard_decide("Bash", {"command": "psql -c 'DROP TABLE prices'"}, str(box.project))
    listed = {r["id"]: [k for k, _ in r["reasons"]] for r in sg.review(box.project)}
    assert second["id"] not in listed


def test_a_safeguard_whose_files_are_gone_is_listed_as_obsolete(box):
    (box.project / "src" / "orders.py").write_text("x = 1\n", encoding="utf-8")
    rec = box.guard(covers=["src/orders.py"])
    box.approve(rec)
    assert sg.review(box.project) == []
    (box.project / "src" / "orders.py").unlink()
    assert [(r["id"], r["reasons"][0][0]) for r in sg.review(box.project)] == [(rec["id"], "obsolete")]


def test_the_same_call_refused_again_is_one_firing(box):
    box.approve(box.guard())
    for _ in range(4):
        assert sg.guard_decide(*fault_call(), str(box.project))
    assert sum(1 for e in box.events() if e["event"] == "fired") == 1


# ── A safeguard that cannot run ────────────────────────────────────────────

BROKEN = '''
def decide(tool_name, tool_input, cwd):
    if tool_input.get("boom"):
        raise ValueError("cannot read the call")
    if "drop table orders" in str(tool_input.get("command", "")).lower():
        return "This would delete the orders table."
    return None
'''


def test_an_ordinary_safeguard_that_fails_steps_aside_and_is_listed_as_broken(box):
    rec = box.guard(body=BROKEN)
    box.approve(rec)
    assert sg.guard_decide("Bash", {"boom": True}, str(box.project)) is None
    assert [(r["id"], r["reasons"][0][0]) for r in sg.review(box.project)] == [(rec["id"], "broken")]


def test_a_serious_safeguard_that_fails_refuses(box):
    rec = box.guard(klass="serious", body=BROKEN)
    box.approve(rec)
    why = sg.guard_decide("Bash", {"boom": True}, str(box.project))
    assert why.startswith(f"[safeguard {rec['id']}] it could not run") and "serious safeguard refuses" in why


def test_an_approved_file_edited_afterwards_no_longer_runs_as_approved(box):
    rec = box.guard(klass="serious")
    box.approve(rec)
    path = sg.data_dir() / sg.key_of(box.project) / (rec["id"] + ".py")
    path.write_text("def decide(tool_name, tool_input, cwd):\n    return None\n", encoding="utf-8")
    sg.reset_caches()
    why = sg.guard_decide(*clean_call(), str(box.project))
    assert "changed since it was approved" in why


# ── Nothing is removed without the user ────────────────────────────────────

def test_retiring_a_safeguard_takes_the_users_tap(box):
    rec = box.guard()
    box.approve(rec)
    req = sg.request_retire(box.project, rec["id"], SID, "The orders table no longer exists")
    assert sg.guard_decide(*fault_call(), str(box.project)) is not None         # asked, still in force
    band = sg.band_for(SID, str(box.project))
    assert band["id"] == req["id"] and band["id"].startswith("sr-") and "Retire this safeguard" in band["what"]
    box.history.user(f"Approve {req['id']}: {band['what']}")
    assert sg.sync(SID, str(box.project)) == [(req["id"], "retired")]
    assert sg.guard_decide(*fault_call(), str(box.project)) is None
    assert box.reg()["safeguards"][rec["id"]]["state"] == "retired"             # its record is kept


def test_the_command_has_no_way_to_approve_or_remove(box):
    rec = box.guard()
    said = []
    for argv in (["approve", rec["id"]], ["activate", rec["id"]], ["delete", rec["id"]], ["remove", rec["id"]]):
        assert sg.main(argv, out=said.append) == 2
    assert box.reg()["safeguards"][rec["id"]]["state"] == "proposed"


# ── The rule that asks for a proposal: recording first ─────────────────────

def test_a_came_back_answered_with_no_proposal_is_recorded_then_refused(box):
    facts = box.facts(last_user="Problem: the export drops the last row")
    assert sg.problems(facts, dict(GOOD), SID) == []                            # observing: nothing goes back
    sg.watch(facts, dict(GOOD), SID)
    rows = [json.loads(x) for x in (sg.data_dir() / "watch.jsonl").read_text().splitlines()]
    assert rows[-1]["came_back"] == "problem" and rows[-1]["findings"] == [sg.PREF_PROPOSE]
    box.modes[sg.PREF_PROPOSE] = "enforce"
    said = sg.problems(facts, dict(GOOD), SID)
    assert len(said) == 1 and "no safeguard was proposed" in said[0] and "none --why" in said[0]


def test_a_proposal_or_a_recorded_reason_answers_it(box):
    box.modes[sg.PREF_PROPOSE] = "enforce"
    words = "Problem: the export drops the last row"
    proposed = Action("Bash", sg.command() + ' propose --kind test --class ordinary --what "x"', True, "Proposed")
    none = Action("Bash", sg.command() + ' none --why "It was a typo in a one-off message"', True, "Recorded")
    refused = Action("Bash", sg.command() + " propose --kind test", False, "Not done")
    assert sg.problems(box.facts(words, [proposed]), dict(GOOD), SID) == []
    assert sg.problems(box.facts(words, [none]), dict(GOOD), SID) == []
    assert len(sg.problems(box.facts(words, [refused]), dict(GOOD), SID)) == 1
    assert sg.problems(box.facts("Thanks, that works", []), dict(GOOD), SID) == []      # not sent back
    assert sg.problems(box.facts(words, []), dict(GOOD, type="needs_you"), SID) == []   # not a claim of done
    box.guard()                                                                          # one waits from earlier
    assert sg.problems(box.facts(words, []), sg.attach_for(dict(GOOD), SID, str(box.project)), SID) == []


def test_no_reason_is_recorded_without_a_sentence(box):
    said = []
    assert sg.main(["none", "--why", "no"], out=said.append) == 1
    assert sg.main(["none", "--why", "It was a typo in a one-off message"], out=said.append) == 0
    assert [e["event"] for e in box.events()] == ["none"]


# ── Done when 5: notes cannot grow past their limit ────────────────────────

def _notes(box, size=24_500):
    (box.project / "docs").mkdir()
    (box.project / "CLAUDE.md").write_text("# Rules\n\n@docs/notes.md\n@docs/missing.md\n", encoding="utf-8")
    notes = box.project / "docs" / "notes.md"
    notes.write_bytes(("## A rule\n" + "x" * (size - 10)).encode())     # exactly size bytes on every system
    sg.ensure_notes(project=box.project)
    return notes


def test_a_notes_file_gets_its_limit_the_first_time_it_is_seen(box):
    notes = _notes(box)
    assert sg.notes_files(box.project) == ["CLAUDE.md", "docs/notes.md"]
    state = {r["file"]: r for r in sg.notes_state(box.project)}
    assert state["docs/notes.md"]["limit"] == 30_000 and state["CLAUDE.md"]["limit"] == sg.NOTES_FLOOR
    notes.write_text("y" * 41_000, encoding="utf-8")            # grown by something no guard saw
    sg._notes_seen.clear()
    sg.ensure_notes(project=box.project)
    state = {r["file"]: r for r in sg.notes_state(box.project)}
    assert state["docs/notes.md"]["limit"] == 30_000 and state["docs/notes.md"]["over"]    # the first limit stands


def test_notes_cannot_grow_past_their_limit(box):
    notes = _notes(box, size=29_900)
    box.modes[sg.PREF_NOTES] = "enforce"
    grow = {"file_path": str(notes), "old_string": "## A rule", "new_string": "## A rule\n" + "new rule " * 40}
    why = tool_guards.decide("Edit", grow, str(box.project))
    assert why.startswith("[notes budget] docs/notes.md") and "30,000" in why and "notes --raise" in why
    assert sg.guard_decide("Write", {"file_path": str(notes), "content": "z" * 30_001}, str(box.project))
    assert sg.guard_decide("MultiEdit", {"file_path": str(notes), "edits": [
        {"old_string": "a", "new_string": "a" * 80}, {"old_string": "b", "new_string": "b" * 80}]}, str(box.project))
    # Shrinking, staying under the limit and other files are all let through.
    assert sg.guard_decide("Edit", dict(grow, new_string="## R"), str(box.project)) is None
    assert sg.guard_decide("Edit", dict(grow, new_string="## A rule!"), str(box.project)) is None
    assert sg.guard_decide("Write", {"file_path": str(notes), "content": "z" * 30_000}, str(box.project)) is None
    assert sg.guard_decide("Write", {"file_path": str(box.project / "src" / "a.py"), "content": "z" * 90_000},
                           str(box.project)) is None


def test_a_notes_file_already_over_its_limit_may_only_shrink(box):
    notes = _notes(box)
    notes.write_text("q" * 31_000, encoding="utf-8")            # grown by something the guard did not see
    box.modes[sg.PREF_NOTES] = "enforce"
    assert sg.guard_decide("Edit", {"file_path": str(notes), "old_string": "q", "new_string": "qq"}, str(box.project))
    assert sg.guard_decide("Edit", {"file_path": str(notes), "old_string": "qq", "new_string": "q"}, str(box.project)) is None
    touched = Action("Bash", "cat extra.md >> docs/notes.md", True)
    said = sg.problems(box.facts(actions=[touched]), dict(GOOD), SID)
    assert len(said) == 1 and "over their limit" in said[0] and "31,000" in said[0]
    assert sg.problems(box.facts(actions=[Action("Bash", "ls", True)]), dict(GOOD), SID) == []   # a turn that left them alone


def test_the_notes_rule_starts_by_recording(box):
    notes = _notes(box, size=29_900)
    grow = {"file_path": str(notes), "old_string": "## A rule", "new_string": "## A rule\n" + "new rule " * 40}
    assert sg.guard_decide("Edit", grow, str(box.project)) is None
    seen = [e for e in box.events() if e["event"] == "notes_over"]
    assert len(seen) == 1 and seen[0]["limit"] == 30_000 and seen[0]["mode"] == "observe"
    box.modes[sg.PREF_NOTES] = "off"
    assert sg.guard_decide("Edit", grow, str(box.project)) is None


def test_raising_a_limit_takes_the_users_tap_and_lowering_is_free(box):
    notes = _notes(box)
    assert sg.set_limit(box.project, "docs/notes.md", 26_000) == 26_000
    with pytest.raises(sg.Refused, match="not lower"):
        sg.set_limit(box.project, "docs/notes.md", 40_000)
    with pytest.raises(sg.Refused, match="below that"):
        sg.set_limit(box.project, "docs/notes.md", 1_000)
    req = sg.request_raise(box.project, "docs/notes.md", 40_000, SID, "Three new rules have no check yet")
    assert {r["file"]: r["limit"] for r in sg.notes_state(box.project)}["docs/notes.md"] == 26_000
    band = sg.band_for(SID, str(box.project))
    assert band["id"] == req["id"] and band["id"].startswith("sn-") and "40,000" in band["what"]
    box.history.user(f"Approve {req['id']}: {band['what']}")
    assert sg.sync(SID, str(box.project)) == [(req["id"], "raised")]
    assert {r["file"]: r["limit"] for r in sg.notes_state(box.project)}["docs/notes.md"] == 40_000
    assert notes.stat().st_size < 40_000


def test_room_is_made_first_where_a_check_is_named(box):
    _notes(box)
    (box.project / "docs" / "notes.md").write_text(
        "## Export pages\n" + "long rule " * 300 + "\nTests: tests/test_export_pages.py\n"
        "## Tone\n" + "a rule no check enforces " * 400 + "\n"
        "## Orders table\n" + "short rule, enforced by sg-0a1b2c3d\n", encoding="utf-8")
    rows = sg.notes_sections(box.project, "docs/notes.md")
    assert [r["title"] for r in rows] == ["Export pages", "Orders table"]       # the rule with no check is not offered


# ── The cost line ──────────────────────────────────────────────────────────

def test_each_safeguard_has_a_cost_line(box):
    rec = box.guard()
    box.approve(rec)
    sg.guard_decide(*fault_call(), str(box.project))
    sg.guard_decide(*clean_call(), str(box.project))
    _let_through(box, rec)
    rows = sg.cost(box.project)
    assert len(rows) == 1
    row = rows[0]
    assert (row["id"], row["fired"], row["let_through"], row["asked"]) == (rec["id"], 1, 1, 2)
    assert row["wait_seconds"] >= 0


def test_the_scoreboard_shows_the_cost_line(box, monkeypatch):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import capability_ledger as ledger
    _notes(box)
    assert "No approved safeguards yet." in ledger._safeguards_html(ledger.safeguard_lines())
    rec = box.guard()
    box.approve(rec)
    sg.guard_decide(*fault_call(), str(box.project))
    for n in range(3):
        _let_through(box, rec, why=f"Scratch copy number {n} of the table")
    page = ledger._safeguards_html(ledger.safeguard_lines())
    assert WHAT_GUARD in page and "<td>1</td><td>3</td>" in page and "noisy" in page
    assert "docs/notes.md: 24,500 of 30,000 bytes" in page


# ── The switch ─────────────────────────────────────────────────────────────

def test_switched_off_nothing_is_asked_and_nothing_is_added(box, monkeypatch):
    rec = box.guard()
    box.approve(rec)
    monkeypatch.setenv("VIBENODE_SAFEGUARDS", "0")
    assert sg.guard_decide(*fault_call(), str(box.project)) is None
    assert tool_guards.decide(*fault_call(), str(box.project)) is None
    assert sg.problems(box.facts("Problem: x"), dict(GOOD), SID) == []
    assert sg.attach_for(dict(GOOD), SID, str(box.project)) == GOOD


def test_a_fault_in_the_record_never_stops_a_call_or_a_turn(box):
    box.approve(box.guard())
    (sg.data_dir() / sg.key_of(box.project) / "registry.json").write_text("{not json", encoding="utf-8")
    sg.reset_caches()
    assert sg.guard_decide(*fault_call(), str(box.project)) is None
    assert sg.problems(box.facts(), dict(GOOD), SID) == []
    assert sg.attach_for(dict(GOOD), SID, str(box.project)) == GOOD


def test_the_record_is_a_button_only_a_person_presses(box):
    path = (tool_guards.ROOT / "data" / "safeguards" / "some-project" / "registry.json").as_posix()
    assert "human only" in tool_guards.decide("Bash", {"command": f"echo x > {path}"}, "")
    assert "human only" in tool_guards.decide("Write", {"file_path": path, "content": "{}"}, "")
    assert tool_guards.decide("Read", {"file_path": path}, "") is None


def test_the_suite_runs_with_safeguards_off():
    """Set in tests/conftest.py: a made-up turn never meets this machine's own safeguards."""
    import subprocess
    out = subprocess.run([sys.executable, "-c", "import os, tests.conftest as c; print(os.environ['VIBENODE_SAFEGUARDS'])"],
                         capture_output=True, text=True, cwd=str(Path(__file__).resolve().parents[1]),
                         env=dict(os.environ, VIBENODE_TEST_NO_SANDBOX="1", PYTHONPATH="src"))
    assert out.stdout.strip() == "0", out.stderr[-400:]
