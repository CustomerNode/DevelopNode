"""Smart termination refuses a session handing the user its job.

The failure shape: a session cannot see an easy way to finish (install
something into a program, change a setting in an app), so it hands the user
click-steps, lists "looked for a tool" as an attempt, offers choices that cost
the user money or screen time after the user ruled them out, ignores "you do
it", and leaves its own window open on the user's screen.  A separate guard
refuses commands that drive the visible desktop before they run.  Every case
is written in made-up words.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from engine import handoff_evidence as ev
from engine import handoff_rules as rules
from engine import screen_guard
from engine import smart_termination as st


def _e(kind, text="", name="", id="", tool_use_id="", is_error=False, desc=""):
    return SimpleNamespace(kind=kind, text=text, auto="", name=name, id=id, tool_use_id=tool_use_id,
                           is_error=is_error, desc=desc)


def _facts(user_msgs, attempts=0):
    entries = []
    for m in user_msgs:
        entries.append(_e("user", m))
    for i in range(attempts):
        entries.append(_e("tool_use", name="Bash", id=f"t{i}", desc=f"try route {i}"))
        entries.append(_e("tool_result", "Access is denied.", tool_use_id=f"t{i}", is_error=True))
    return ev.facts_from_entries(entries)


ACTION = {
    "type": "needs_you", "title": "Gadget plugin", "headline": "Install the gadget plugin in the editor.",
    "needs": {"kind": "action", "ask": "Install the gadget plugin.",
              "steps": [{"text": "Open the editor's plugin page"}, {"text": "Click Add from folder"}],
              "replies": [{"key": "A", "label": "Installed", "reply": "It is installed."}]},
}


# ── Clicks are never the user's ─────────────────────────────────────────────

def test_click_steps_are_refused():
    assert rules.click_step_problems(ACTION)


@pytest.mark.parametrize("step", ["Type your password into the prompt", "Approve the Windows admin prompt",
                                  "Enter the one-time code from your phone", "Plug the drive back in",
                                  "Pull the jammed paper out of the printer"])
def test_only_person_steps_pass(step):
    card = json.loads(json.dumps(ACTION))
    card["needs"]["steps"] = [{"text": step}]
    assert rules.click_step_problems(card) == []


def test_steps_on_the_sessions_own_review_page_pass():
    card = json.loads(json.dumps(ACTION))
    card["needs"]["look"] = [{"label": "Pick rows", "kind": "link", "url": "/static/scratch/pick-rows.html"}]
    assert rules.click_step_problems(card) == []


def test_an_excuse_in_only_you_does_not_rescue_click_steps():
    card = json.loads(json.dumps(ACTION))
    card["needs"]["only_you"] = "Needs a click in your editor."
    assert rules.click_step_problems(card)


# ── Attempts must be real ───────────────────────────────────────────────────

def test_looking_for_a_tool_is_not_an_attempt():
    card = json.loads(json.dumps(ACTION))
    card["needs"]["steps"] = [{"text": "Approve the admin prompt"}]
    card["needs"]["tried"] = [{"what": "A tool to click in your editor", "result": "None here"},
                              {"what": "The editor's debug port", "result": "Refused"}]
    probs = ev.attempt_problems(card, _facts(["install the gadget plugin please"], attempts=3))
    assert any("looking for a tool" in p for p in probs)


def test_too_few_real_attempts_is_refused_and_enough_pass():
    card = json.loads(json.dumps(ACTION))
    card["needs"]["steps"] = [{"text": "Approve the admin prompt"}]
    card["needs"]["tried"] = [{"what": "Wrote the setting", "result": "Denied"},
                              {"what": "Ran the installer silently", "result": "Denied"}]
    assert ev.attempt_problems(card, _facts(["install the gadget plugin please"], attempts=1))
    assert ev.attempt_problems(card, _facts(["install the gadget plugin please"], attempts=2)) == []


def test_a_plain_sign_in_request_needs_no_attempts():
    card = json.loads(json.dumps(ACTION))
    card["needs"]["steps"] = [{"text": "Sign in to the mail account"}]
    assert ev.attempt_problems(card, _facts(["send the weekly mail for me"])) == []


# ── The user's refusals stick ───────────────────────────────────────────────

DECIDE = {
    "type": "needs_you", "title": "Gadget plugin", "headline": "Pick how the gadget plugin gets installed.",
    "needs": {"kind": "decision", "ask": "How should the gadget plugin get in?",
              "replies": [{"key": "A", "label": "Hosted catalog", "reply": "Use the catalog.",
                           "what": "List it in the hosted catalog for a $5 fee"},
                          {"key": "B", "label": "Quick pass", "reply": "Do the two-second pass on my screen.",
                           "what": "A two-second pass on your open editor"}]},
}


def test_a_ruled_out_screen_takeover_cannot_come_back():
    probs = ev.refusal_problems(DECIDE, _facts(["please do not take over my screen, do it headlessly"]))
    assert any("screen" in p for p in probs)


def test_a_ruled_out_cost_cannot_come_back():
    probs = ev.refusal_problems(DECIDE, _facts(["install the plugin", "i am not spending money on this"]))
    assert any("money" in p for p in probs)


def test_a_lifted_refusal_no_longer_applies():
    facts = _facts(["please do not take over my screen", "ok you can use my screen for this one"])
    assert not any("screen" in p for p in ev.refusal_problems(DECIDE, facts))


def test_a_card_saying_what_it_avoided_is_not_a_proposal():
    card = json.loads(json.dumps(DECIDE))
    card["needs"]["replies"][1]["what"] = "Installs it without touching your screen"
    card["needs"]["replies"][1]["reply"] = "Use the install setting."
    card["needs"]["replies"][0]["what"] = "Install setting, no fee"
    assert ev.refusal_problems(card, _facts(["please do not take over my screen"])) == []


def test_you_do_it_refuses_a_choice_that_puts_the_work_on_the_user():
    card = json.loads(json.dumps(DECIDE))
    card["needs"]["replies"][1]["what"] = "You click Add from folder once"
    probs = ev.refusal_problems(card, _facts(["install it", "you do it, stop telling me to do it"]))
    assert any("puts the work on the user" in p for p in probs)


# ── Nothing left open on the user's screen ──────────────────────────────────

def test_a_window_left_open_for_the_user_is_refused():
    card = dict(ACTION, full_answer="The folder box I opened earlier is still open, so I left it for you.")
    assert ev.mess_problems(card)


def test_telling_the_user_a_session_can_be_closed_is_fine():
    assert ev.mess_problems({"type": "explain", "headline": "Yes, you can close this session now."}) == []


# ── The lock: these keep going back past the polish tries ───────────────────

def test_hand_offs_keep_going_back_after_the_polish_tries(monkeypatch):
    facts = _facts(["install it", "you do it, stop telling me to do it"], attempts=0)
    msg = "```handoff\n" + json.dumps(ACTION) + "\n```"
    reason = st.review(msg, continued=False, sendbacks=st.MAX_SENDBACKS, facts=facts, self_check=False)
    assert reason and "only the user can do" in reason


# ── The screen guard refuses desktop driving before it runs ─────────────────

@pytest.mark.parametrize("cmd", [
    "powershell -Command \"[System.Windows.Forms.SendKeys]::SendWait('{ENTER}')\"",
    "powershell -Command \"Add-Type -AssemblyName UIAutomationClient; $x = 1\"",
    "python -c \"import pyautogui; pyautogui.click(10, 10)\"",
    "Start-Process chrome.exe https://example.test",
    "\"/c/Program Files/Browser/chrome.exe\" --new-window https://example.test",
])
def test_screen_guard_refuses_desktop_driving(cmd):
    assert screen_guard.decide("Bash", {"command": cmd})


@pytest.mark.parametrize("cmd", [
    "powershell -Command \"$g.CopyFromScreen(0, 0, 0, 0, $size)\"",
    "\"/c/Program Files/Browser/chrome.exe\" --headless=new --dump-dom https://example.test",
    "test -f \"/c/Program Files/Browser/chrome.exe\" && echo ok",
    "powershell -Command \"Start-Process powershell -Verb RunAs -ArgumentList '-File','x.ps1'\"",
    "git status",
])
def test_screen_guard_lets_harmless_commands_run(cmd):
    assert screen_guard.decide("Bash", {"command": cmd}) is None


def test_screen_guard_reads_the_script_a_command_runs(tmp_path):
    script = tmp_path / "drive.py"
    script.write_text("import pywinauto\n", encoding="utf-8")
    assert screen_guard.decide("Bash", {"command": f"python {script.as_posix()}"})
    headed = tmp_path / "shot.py"
    headed.write_text("browser = p.chromium.launch(headless=False)\n", encoding="utf-8")
    assert screen_guard.decide("Bash", {"command": f"python {headed.as_posix()}"})


def test_screen_guard_can_be_turned_off(monkeypatch):
    monkeypatch.setenv("VIBENODE_SCREEN_GUARD", "0")
    assert screen_guard.decide("Bash", {"command": "python -c \"import pyautogui\""}) is None


def test_screen_guard_runs_inside_the_tool_hook():
    from engine import tool_guards
    why = tool_guards.decide("Bash", {"command": "python -c \"import pyautogui\""}, "", config="__none__.json")
    assert why and why.startswith("[screen guard]")
