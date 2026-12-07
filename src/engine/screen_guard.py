"""Screen guard: a session never drives the owner's visible desktop.

Sessions run beside the person using the machine.  A command that clicks or
types into his programs, switches his windows or tabs, opens dialogs in them
or starts a visible browser takes the screen out of his hands mid-task, and
nothing at the end of the turn can undo that.  So the tool-call hook
(``src/engine/tool_guards``) asks this guard before every shell command runs,
and before a script file that command runs.

Refused: Windows UI Automation, simulated keys or mouse (SendKeys, SendInput,
keybd_event, mouse_event, SetCursorPos), bringing a window forward
(SetForegroundWindow, AppActivate), desktop-automation libraries (pyautogui,
pywinauto, AutoHotkey, nircmd, xdotool, AppleScript keystrokes), starting a
browser without ``--headless`` and a Playwright or Selenium browser started
with ``headless=False``.  Reading the screen (a screenshot) is allowed: it moves
nothing.  An operating-system consent prompt (``-Verb RunAs``) is allowed: the
person asked for it and answers it himself.

``VIBENODE_SCREEN_GUARD=0`` turns it off.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

NAME = "screen guard"

_SHELL_TOOLS = ("Bash", "PowerShell")

_DRIVES = re.compile(
    r"System\.Windows\.Automation|UIAutomationClient|\bInvokePattern\b|\bTogglePattern\b|\bSelectionItemPattern\b"
    r"|\bSendKeys\b|\bSendWait\b|\bSendInput\b|\bkeybd_event\b|\bmouse_event\b|\bSetCursorPos\b"
    r"|\bSetForegroundWindow\b|\bAppActivate\b|\bBringWindowToTop\b"
    r"|\bpyautogui\b|\bpywinauto\b|\bimport\s+uiautomation\b|\bAutoHotkey\b|\.ahk\b|\bnircmd\b|\bxdotool\b"
    r"|\bkeystroke\s+\"|\bSystem\s+Events\"\s+to\s+(?:click|keystroke)", re.I)
_BROWSER = r"(?:chrome|msedge|firefox|brave|opera|chromium|google-chrome)(?:\.exe)?"
_LAUNCH_BROWSER = re.compile(
    r"(?:Start-Process|\bstart\s+(?:\"\"\s+)?|&\s*)\s*['\"]?[^'\"\s|;]*" + _BROWSER + r"['\"]?(?!\S)"
    r"|(?:^|[;&|]\s*)['\"]?[^'\"\s|;]*[\\/]" + _BROWSER + r"['\"]?\s+-"
    r"|(?:^|[;&|]\s*)(?:&\s*)?['\"][^'\"\n]*[\\/]" + _BROWSER + r"['\"]\s+(?:-|https?:)", re.I)
_HEADED_DRIVER = re.compile(r"headless\s*[=:]\s*(?:False|false|0)\b|--headed\b|\bheadless\s*=\s*None\b")
_SCRIPT = re.compile(r"['\"]?([A-Za-z]:[\\/][^'\"|;&<>\n]+?\.(?:ps1|py|js|mjs|ts|vbs|ahk|bat|cmd|sh))['\"]?"
                     r"|(?:^|\s)['\"]?([^\s'\"|;&<>]+\.(?:ps1|py|js|mjs|ts|vbs|ahk|bat|cmd|sh))['\"]?", re.I)
_MAX_SCRIPT = 400_000


def _scripts(command: str, cwd: str) -> list:
    out = []
    for m in _SCRIPT.finditer(command or ""):
        raw = (m.group(1) or m.group(2) or "").strip()
        if not raw:
            continue
        p = Path(raw.replace("/c/", "C:/", 1) if raw.startswith("/c/") else raw)
        if not p.is_absolute() and cwd:
            p = Path(cwd) / p
        try:
            if p.is_file() and p.stat().st_size <= _MAX_SCRIPT:
                out.append((p, p.read_text(encoding="utf-8", errors="replace")))
        except OSError:
            continue
    return out


def _judge(text: str, launch_check: bool) -> str:
    m = _DRIVES.search(text)
    if m:
        return f"it drives the desktop (\"{m.group(0)}\")"
    if launch_check:
        for lm in _LAUNCH_BROWSER.finditer(text):
            tail = text[lm.start(): lm.start() + 600]
            if "headless" not in tail.lower():
                return "it starts a visible browser window"
    m = _HEADED_DRIVER.search(text)
    if m:
        return f"it starts a visible browser (\"{m.group(0)}\")"
    return ""


def decide(tool_name: str, tool_input, cwd: str = ""):
    if os.environ.get("VIBENODE_SCREEN_GUARD", "1") == "0":
        return None
    if str(tool_name) not in _SHELL_TOOLS or not isinstance(tool_input, dict):
        return None
    command = str(tool_input.get("command") or "")
    why = _judge(command, launch_check=True)
    where = "this command"
    if not why:
        for path, text in _scripts(command, cwd):
            why = _judge(text, launch_check=path.suffix.lower() in (".ps1", ".bat", ".cmd", ".sh", ".vbs"))
            if why:
                where = f"the script {path.name}"
                break
    if not why:
        return None
    return (f"Refused: {where} would take over the user's screen ({why}). The user works on this machine while "
            "you run, so a session never clicks, types, switches windows or tabs, opens dialogs or starts a "
            "visible browser there. Do it without the screen: the program's own files, settings, command line "
            "or API, an install policy, or a headless browser (--headless, headless=True).")
