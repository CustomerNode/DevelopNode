"""Sign in to Claude from any device.

``claude auth login`` prints a sign-in link and then waits for the code the
sign-in page shows. Run without a terminal it writes both as plain text, so
the web server runs it itself, hands the link to whichever browser asked, and
types the code the person pastes back. Nothing opens on the desktop, so a
phone can finish the whole sign-in.

One sign-in runs at a time; a new start replaces the old one. The process
works in ``~/.claude/_system`` so it never adds a project to the sidebar.
"""

import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid

_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*(?:\x07|\x1b\\)")
_LINK = re.compile(r"https://claude\.(?:ai|com)/oauth/authorize\?\S+")
_PROMPT = "Paste code here"
# How long a sign-in may wait for its code before it is stopped.
TIMEOUT_S = 15 * 60

_lock = threading.Lock()
_current = None


def _claude_bin():
    return shutil.which("claude") or "claude"


def _work_dir():
    d = os.path.join(os.path.expanduser("~"), ".claude", "_system")
    os.makedirs(d, exist_ok=True)
    return d


def clean(text):
    return _ANSI.sub("", text).replace("\r", "")


class Login:
    """One run of ``claude auth login``.

    States: ``starting`` (no link yet), ``link`` (waiting for the code),
    ``checking`` (code sent), ``done``, ``failed``, ``cancelled``.
    """

    def __init__(self, command=None):
        self.id = uuid.uuid4().hex[:12]
        self.state = "starting"
        self.url = ""
        self.message = ""
        self.started = time.time()
        self._out = ""
        self._after_code = None  # output length when the code was sent
        env = dict(os.environ)
        if sys.platform != "win32":
            env["BROWSER"] = "true"  # nothing to open: the link goes to the person's device
        flags = 0
        if sys.platform == "win32":
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.proc = subprocess.Popen(
            command or [_claude_bin(), "auth", "login"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            cwd=_work_dir(), env=env, creationflags=flags,
        )
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._expire, daemon=True).start()

    def _read(self):
        fd = self.proc.stdout.fileno()
        while True:
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            self._out += clean(chunk.decode("utf-8", "replace"))
            self._update()
        code = self.proc.wait()
        if self.state in ("cancelled", "failed"):
            return
        if code == 0 and self._after_code is not None:
            self.state = "done"
            self.message = "Signed in."
        elif self.state != "done":
            self.state = "failed"
            self.message = self._last_line() or "The sign-in stopped before it finished."

    def _update(self):
        if not self.url:
            m = _LINK.search(self._out)
            if m:
                self.url = m.group(0)
                self.state = "link"
        if self._after_code is not None:
            tail = self._out[self._after_code:]
            if _PROMPT in tail or "doesn't look like" in tail or "rror" in tail:
                # The CLI refused the code and asks again.
                self.state = "link"
                self.message = self._last_line(tail) or "That code was not accepted."
                self._after_code = None

    def _last_line(self, text=None):
        lines = [ln.strip() for ln in (text if text is not None else self._out).split("\n")]
        lines = [ln for ln in lines if ln and not ln.startswith(_PROMPT) and not _LINK.search(ln)]
        return lines[-1][:300] if lines else ""

    def _expire(self):
        deadline = self.started + TIMEOUT_S
        while self.proc.poll() is None:
            if time.time() > deadline:
                self.message = "The sign-in waited too long and was stopped. Start it again."
                self.cancel(state="failed")
                return
            time.sleep(2)

    def send_code(self, code):
        code = (code or "").strip()
        if not code:
            return "Paste the code the sign-in page showed."
        if self.state not in ("link",) or self.proc.poll() is not None:
            return "This sign-in is no longer waiting for a code. Start it again."
        self._after_code = len(self._out)
        self.state = "checking"
        self.message = ""
        try:
            self.proc.stdin.write((code + "\n").encode("utf-8"))
            self.proc.stdin.flush()
        except OSError:
            self.state = "failed"
            self.message = "The sign-in stopped before the code arrived. Start it again."
            return self.message
        return None

    def cancel(self, state="cancelled"):
        self.state = state
        if self.proc.poll() is None:
            try:
                self.proc.kill()
            except OSError:
                pass

    def public(self):
        return {"id": self.id, "state": self.state, "url": self.url, "message": self.message}


def start(command=None):
    global _current
    with _lock:
        if _current is not None and _current.proc.poll() is None:
            _current.cancel()
        _current = Login(command)
        return _current


def get(run_id):
    cur = _current
    if cur is not None and cur.id == run_id:
        return cur
    return None
