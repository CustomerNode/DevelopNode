"""
ChatGPT bridge — drives a logged-in ChatGPT web session via Playwright.

This lets VibeNode reuse your existing ChatGPT subscription (no API key /
per-token billing) by automating the chatgpt.com web UI in a Chromium browser.

Why it works the way it does
--------------------------------------------------------------
ChatGPT fronts every request with Cloudflare bot detection. Empirically:

  * Bundled Playwright Chromium  -> BLOCKED (stuck on Cloudflare "Verifying").
  * Real Chrome, headless        -> BLOCKED (headless is the tell).
  * Real Chrome, HEADED, with --disable-blink-features=AutomationControlled
                                 -> PASSES cleanly.

So the bridge uses your real installed Chrome (``channel="chrome"``), runs
**headed** (a visible window — there is no working hidden mode against
Cloudflare), and sets the anti-automation blink flag.  A persistent profile at
``data/chatgpt-profile/`` (gitignored) keeps you logged in between calls.

Login detection reads the auth COOKIE, not the DOM.  The logged-out landing
page shows a chat composer too, so "composer visible" is NOT a login signal.
Reading cookies needs no navigation, so it never trips Cloudflare and is fast.

Concurrency
-----------
A persistent profile dir can be opened by only one browser at a time.
``_PROFILE_LOCK`` serializes every launch in this process.  The login window
holds the lock for its whole lifetime; ``ask``/``status`` block with a timeout
and report "busy" rather than crashing on the profile lock.

FRAGILITY WARNING
-----------------
This automates ChatGPT's web DOM, which OpenAI changes without notice.  The CSS
selectors are centralized in the ``SEL_*`` constants for easy updating.  On any
failure during :func:`ask` a screenshot + HTML snapshot is written to
``data/chatgpt-debug/`` to make re-discovering current selectors fast.  A
capture holds the chat on the page, so it is kept ``_DEBUG_KEEP_DAYS`` days
and ``_DEBUG_KEEP_FILES`` files at most, never taken of a page that may be a
sign-in, and switched off with ``VIBENODE_CHATGPT_DEBUG=0``.
"""

import json
import logging
import math
import mimetypes
import os
import queue
import re
import secrets
import stat
import threading
import time
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .config import _VIBENODE_DIR

logger = logging.getLogger(__name__)

# --- Paths -----------------------------------------------------------------
_PROFILE_DIR = _VIBENODE_DIR / "data" / "chatgpt-profile"
_DEBUG_DIR = _VIBENODE_DIR / "data" / "chatgpt-debug"
# Which chat each send went to, by its closing mark, kept across a restart.
_SENDS_FILE = _VIBENODE_DIR / "data" / "chatgpt-sends.json"
CHATGPT_URL = "https://chatgpt.com/"

# Real Chrome passes Cloudflare; bundled Chromium does not.  We try this channel
# first and fall back to bundled Chromium only if Chrome isn't installed.
_PREFERRED_CHANNEL = "chrome"

# --- Selectors (UPDATE HERE if ChatGPT changes its DOM) --------------------
# The composer is a contenteditable ProseMirror div, not a real <textarea>.
# ChatGPT renamed its message box: the old textarea id is gone and the box is
# now an editable region labelled "Ask ChatGPT".  Both are accepted.
# Answers hold editable code boxes too (role textbox, labelled "Edit code"), so
# those are left out, and the box used is the LAST match: the message box sits
# below the conversation.
SEL_COMPOSER = ('#prompt-textarea, div[data-composer-markdown][contenteditable="true"], '
                'div[contenteditable="true"][role="textbox"]:not([aria-label="Edit code"]):not([data-language]), '
                'div.ProseMirror[contenteditable="true"]:not([aria-label="Edit code"]):not([data-language])')
# The send button: the old test id, or the newer composer action labelled Send
# (the same spot shows Stop while an answer is written, so the label counts).
SEL_SEND_BUTTON = ('button[data-testid="send-button"], '
                   'button[data-composer-primary-action][aria-label="Send"]')
SEL_STOP_BUTTON = ('button[data-testid="stop-button"], button[aria-label^="Stop"], '
                   'button[aria-label*="stop streaming" i]')
# ChatGPT's answer: the old author-role mark, or the newer response mark.
SEL_ASSISTANT_MSG = ('div[data-message-author-role="assistant"], '
                     'div[data-chatgpt-assistant-response]')
# The person's own messages: the newest must be the one just sent.
SEL_USER_MSG = ('div[data-message-author-role="user"], '
                'div[data-user-message-bubble]')
_PROMPT_HEAD_CHARS = 60         # how much of the prompt must open that message
# The hidden upload fields behind the "+" control.  The page has several: a
# camera field and photo fields that take pictures only, and one for files of
# any kind; the first field in the page is the camera.  The one used is chosen
# by what each says it takes (``_file_input``), never by its place in the page.
SEL_FILE_INPUT = 'input[type="file"]'
# Where the message box shows the files added to it.  It is in the page, empty,
# while nothing is attached.
SEL_ATTACH_AREA = '[data-composer-attachments]'
# The control on an attached file that takes it out of the message box again.
SEL_ATTACH_REMOVE = 'button[aria-label^="Remove" i]'
# What the page carries only for an account that is signed in: the control
# that opens the account's own menu.  ChatGPT gives a visitor with no account
# a message box too, and a sign-in that ran out can leave its cookie behind,
# so neither the box nor the cookie says whose chat the page is.
SEL_SIGNED_IN = 'button[aria-label="Open profile menu"]'
# A Cloudflare interstitial is present if any of these match.
SEL_CLOUDFLARE_HINTS = ["text=Verifying", "text=Just a moment", "#challenge-running"]

# --- Limits ----------------------------------------------------------------
MAX_FILES = 20                  # ChatGPT's per-message attachment cap

# --- Timeouts (ms unless noted) --------------------------------------------
_NAV_TIMEOUT = 40_000
_COMPOSER_TIMEOUT = 25_000      # wait for composer after Cloudflare clears
_SIGNED_IN_TIMEOUT = 15_000     # wait for the account's control, drawn after the composer
_CF_CLEAR_TIMEOUT = 30          # seconds to let Cloudflare auto-clear (headed)
_GEN_START_TIMEOUT = 20_000     # wait for generation to start (stop btn appears)
_GEN_FINISH_TIMEOUT = 240_000   # wait for generation to finish (stop btn gone)
_UPLOAD_TIMEOUT = 180           # seconds to wait for file upload+processing
_LOGIN_WAIT_SECONDS = 600       # max lifetime of the login window
_LOCK_ACQUIRE_TIMEOUT = 300     # seconds ask() will wait for the profile lock
_ATTACH_SEEN_TWICE = 2          # reads in a row that must show every file attached
_DEBUG_KEEP_DAYS = 7            # a capture older than this is removed
_DEBUG_KEEP_FILES = 20          # and no more than this many files are kept
_KEEPER_EVERY_SECONDS = 3600        # how often old captures are cleared with nothing sent
# One send, from the call to its answer.  The sessions that call this give up
# after 570 seconds, so every wait this module chooses is cut to what is left
# of this, and a call that sent a message answers in time to say which chat it
# is in.  Starting and closing the browser, and tidying up after a failure,
# are outside it: each has a short limit of its own, and nothing here can stop
# a browser call that hangs.
_ASK_BUDGET_SECONDS = 540
_SENT_CHECK_SECONDS = 10        # how long the chat is watched after an unclear press of Send
_SEND_READY_SECONDS = 5         # how long the send button may take to become ready
_SENDS_KEPT = 200               # sends remembered, by closing mark, to be read again

_LAUNCH_ARGS = [
    "--disable-blink-features=AutomationControlled",
    "--no-first-run",
    "--no-default-browser-check",
]

# Serializes all access to the persistent profile across threads.
_PROFILE_LOCK = threading.Lock()
# True while a headed login window is open (so status/ask can report nicely).
_login_active = threading.Event()


_SETTLED_SECONDS = 12           # a reply unchanged this long, no stop button: done
_SETTLE_LIMIT_SECONDS = 180     # longest extra wait for a reply to settle
_MARK_QUIET_SECONDS = 36        # a finished-looking reply without its mark: stop waiting
# A closing mark the caller asked ChatGPT to end its answer with.
_DONE_MARK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{5,63}$")


# What may stand around a mark on its line: how the page draws emphasis or
# code, and a full stop.  None of it can be part of a mark.
_MARK_WRAP = " \t`*\"'.,;:!()[]"


def _has_mark(text: str, mark: str) -> bool:
    """Whether the answer ends with the mark: the last line that has any text
    is the mark, alone.  A mark quoted earlier in the answer does not count,
    and neither does a last line that only mentions it ("I will end with …")."""
    lines = [ln for ln in (text or "").splitlines() if ln.strip()]
    return bool(mark) and bool(lines) and lines[-1].strip(_MARK_WRAP) == mark


def _wait_limit(limit) -> float:
    """How long a wait for an answer may run: _SETTLE_LIMIT_SECONDS, or less
    when the call has less time left."""
    return _SETTLE_LIMIT_SECONDS if limit is None else max(0.0, min(_SETTLE_LIMIT_SECONDS, limit))


def _wait_for_mark(page, old_answer: str, mark: str, limit=None) -> str:
    """Wait for the newest reply to end with ``mark``.  Returns the answer as
    it was read then, or "" when it never ended with the mark.

    The mark is the answer's own word that it is whole, so nothing is
    inferred from silence: it must be the last line, with no stop button, on
    two reads a second apart (a line still being written moves on).  What is
    returned is the text those two reads saw, so the caller hands on the
    answer that was checked and no later one.  A reply that has looked
    finished for _MARK_QUIET_SECONDS without the mark is not waited on
    further; the caller reports it as not whole."""
    deadline = time.monotonic() + _wait_limit(limit)
    last, since, marked = None, time.monotonic(), None
    while time.monotonic() < deadline:
        try:
            text = _newest_text(page.locator(SEL_ASSISTANT_MSG))
            text = "" if text == old_answer else text
            busy = page.locator(SEL_STOP_BUTTON).count() > 0
        except Exception:
            text, busy = last, True
        if text and not busy and _has_mark(text, mark):
            if marked == text:
                return text
            marked = text
        else:
            marked = None
        if text != last or busy or not text:
            last, since = text, time.monotonic()
        elif time.monotonic() - since >= _MARK_QUIET_SECONDS:
            return ""
        time.sleep(1.0)
    return ""


def _wait_until_settled(page, old_answer: str, limit=None) -> bool:
    """Wait for the newest reply to stop changing; True once it has.

    A reply counts as finished when no stop button shows and its text has
    not changed for _SETTLED_SECONDS.  After _SETTLE_LIMIT_SECONDS it returns
    False, and the caller reports the reply as unfinished.

    This is a reading of silence, not the answer's own word: with the stop
    button renamed, a pause of _SETTLED_SECONDS in the middle of an answer
    reads as its end.  An answer judged this way is handed back marked
    ``whole_by: "quiet"``; a caller that must know an answer is whole gives a
    closing mark."""
    deadline = time.monotonic() + _wait_limit(limit)
    last, since = None, time.monotonic()
    while time.monotonic() < deadline:
        try:
            msgs = page.locator(SEL_ASSISTANT_MSG)
            text = _newest_text(msgs)
            text = "" if text == old_answer else text
            busy = page.locator(SEL_STOP_BUTTON).count() > 0
        except Exception:
            text, busy = last, True
        if text != last or busy or not text:
            last, since = text, time.monotonic()
        elif time.monotonic() - since >= _SETTLED_SECONDS:
            return True
        time.sleep(1.0)
    return False


def _debug_dir() -> Path:
    """Where captures are kept (``VIBENODE_CHATGPT_DEBUG_DIR`` moves it)."""
    return Path(os.environ.get("VIBENODE_CHATGPT_DEBUG_DIR") or _DEBUG_DIR)


def _ensure_dirs() -> None:
    _PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    _debug_dir().mkdir(parents=True, exist_ok=True)


def _launch_context(p, headless: bool):
    """Open the persistent context with real Chrome, falling back to bundled
    Chromium.  Caller must hold ``_PROFILE_LOCK``."""
    _ensure_dirs()
    common = dict(
        user_data_dir=str(_PROFILE_DIR),
        headless=headless,
        args=_LAUNCH_ARGS,
        viewport={"width": 1280, "height": 900},
    )
    try:
        return p.chromium.launch_persistent_context(channel=_PREFERRED_CHANNEL, **common)
    except Exception as e:
        logger.warning("chatgpt: real Chrome unavailable (%s); using bundled Chromium "
                       "(Cloudflare may block it)", e)
        return p.chromium.launch_persistent_context(**common)


def _has_session_cookie(ctx) -> bool:
    """Logged in iff a ChatGPT auth session-token cookie is present.
    Reads from the profile without navigating, so Cloudflare is never involved."""
    try:
        for c in ctx.cookies("https://chatgpt.com"):
            if "session-token" in c.get("name", ""):
                return True
    except Exception as e:
        logger.warning("chatgpt: cookie read failed: %s", e)
    return False


def _cloudflare_present(page) -> bool:
    if "__cf_chl" in (page.url or ""):
        return True
    for sel in SEL_CLOUDFLARE_HINTS:
        try:
            if page.locator(sel).count() > 0:
                return True
        except Exception:
            continue
    return False


def _wait_cloudflare_clear(page, limit=None) -> bool:
    """Poll until the Cloudflare interstitial clears.  Returns True if cleared.
    Waits _CF_CLEAR_TIMEOUT seconds, or ``limit`` when that is less."""
    wait = _CF_CLEAR_TIMEOUT if limit is None else max(0.0, min(_CF_CLEAR_TIMEOUT, limit))
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if not _cloudflare_present(page):
            return True
        time.sleep(1.0)
    return not _cloudflare_present(page)


# ---------------------------------------------------------------------------
# Signing in from another device
# ---------------------------------------------------------------------------
# ChatGPT refuses hidden browsers, so the sign-in page runs in a real window on
# this machine, which a person at another device cannot reach.  While the window
# is open, the login
# worker serves a picture of it and carries out taps, scrolls and typing
# relayed from the bridge page.  Playwright's sync objects belong to the worker
# thread, so every action goes through a queue the worker drains.  What is
# typed is passed to the page and nowhere else: never logged, never stored.
#
# Each action names the window (``session``) and the picture (``view``) it was
# made on.  The worker carries it out on the page that picture shows, and only
# while that picture is still the current one: a new page, a new address or a
# scroll makes a new picture number, and an action made on an older picture is
# refused.  It also runs only on a secure sign-in site.  So a late tap never
# lands on a page the person has not seen, and typing never reaches a page
# outside the sign-in.  The request waits for the worker's answer, so the page
# knows each action was done before it sends the next.
#
# The picture and everything that identifies it are published together as one
# dict that is replaced, never changed, so a reader always gets a matching set.
_REMOTE_VIEWPORT = {"width": 430, "height": 820}   # a phone-width sign-in page
_REMOTE_WATCH_SECONDS = 6.0     # a viewer counts as watching this long after a view
_REMOTE_SHOT_EVERY = 0.8        # seconds between pictures while watched
_REMOTE_TEXT_MAX = 500
_REMOTE_KEYS = frozenset({"Enter", "Tab", "Backspace", "Escape"})
_REMOTE_SCROLL_MAX = 2000       # pixels one scroll may move the page
_REMOTE_QUEUE_MAX = 16          # actions waiting at once, per window
_REMOTE_ACK_SECONDS = 8.0       # how long a request waits for its action
_REMOTE_ACK_MORE_SECONDS = 4.0  # and how much longer once the action has started
# The sites a ChatGPT sign-in passes through (and their subdomains).
_SIGNIN_HOSTS = ("chatgpt.com", "openai.com", "accounts.google.com",
                 "appleid.apple.com", "login.live.com", "login.microsoftonline.com")

# Guards opening a window, closing it, and letting an action into its queue,
# so an action can never enter a window's queue after that window closed.
_login_start = threading.Lock()
_login = {"id": "", "queue": None, "deadline": 0.0}
_BLANK_SHOT = {"jpeg": None, "at": 0.0, "w": 0, "h": 0, "view": 0, "page": None, "where": ""}
_login_shot = dict(_BLANK_SHOT)     # replaced whole, never changed in place
_current_view = 0                   # the newest picture number; older ones are refused
_login_viewer_at = 0.0
_ask_active = threading.Event()     # set while ask() drives the browser
_STATUS_KEEP_SECONDS = 5.0          # a sign-in check is reused this long
_status_cache = {"at": 0.0, "value": None}


def _where(page) -> str:
    """The page's address without its query or fragment: what a picture of
    it is bound to."""
    try:
        parts = urlsplit(page.url or "")
        port = parts.port
    except Exception:
        return ""
    return f"{parts.scheme}://{parts.hostname or ''}{f':{port}' if port else ''}{parts.path}"


def _signin_site(where: str) -> bool:
    """A secure page of a sign-in site, on the standard port."""
    try:
        parts = urlsplit(where)
        port = parts.port
    except ValueError:
        return False
    if parts.scheme != "https" or port not in (None, 443):
        return False
    host = (parts.hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in _SIGNIN_HOSTS)


def _login_page(ctx):
    """The page a person is signing in on: the newest open one, because
    "Continue with Google" opens its form as a popup."""
    try:
        pages = [pg for pg in ctx.pages if not pg.is_closed()]
    except Exception:
        return None
    return pages[-1] if pages else None


class _Action:
    """One relayed action and its answer.  ``lock`` decides, once, whether
    the worker runs it or the waiting request gives up on it."""
    __slots__ = ("kind", "args", "session", "view", "lock", "state", "done", "error", "partial")

    def __init__(self, kind, args, session, view):
        self.kind, self.args, self.session, self.view = kind, args, session, view
        # waiting -> running -> (answered) ; waiting -> abandoned (never runs);
        # running -> unknown (the request stopped waiting while it ran)
        self.lock, self.state, self.done, self.error = threading.Lock(), "waiting", threading.Event(), ""
        self.partial = False        # it failed after it began: part of it may have happened

    def answer(self, error: str = "") -> None:
        self.error = error
        self.done.set()


def _fail_waiting(q, why: str) -> None:
    while q is not None:
        try:
            q.get_nowait().answer(why)
        except queue.Empty:
            return


def _reset_remote() -> None:
    global _login_shot
    _login_shot = dict(_BLANK_SHOT)


def _new_view() -> None:
    """Whatever picture the person has is out of date from now on."""
    global _current_view
    _current_view += 1


def _carry_out(act: "_Action", session: str, deadline: float) -> bool:
    """Run one action on the page its picture showed.  Returns True when it
    ran.  Runs in the worker."""
    with act.lock:
        if act.state != "waiting":
            return False                  # the request already gave up on it
        act.state = "running"
    if act.session != session or time.monotonic() > deadline:
        _finish(act, "This sign-in window has closed. Open it again.")
        return False
    shot = _login_shot
    page = shot["page"]
    if act.view != shot["view"] or act.view != _current_view or page is None:
        _finish(act, _CHANGED)
        return False
    try:
        closed = page.is_closed()
    except Exception:
        closed = True
    if closed or _where(page) != shot["where"]:
        _new_view()
        _finish(act, _CHANGED)
        return False
    if not _signin_site(shot["where"]):
        _finish(act, "This page is not a secure part of the ChatGPT sign-in, so nothing is passed to it.")
        return False
    if act.kind == "text" and not _typing_target(page):
        _finish(act, "No text box has the cursor, so nothing was typed. Tap the box first.")
        return False
    try:
        if act.kind == "click":
            page.mouse.click(*act.args)
        elif act.kind == "scroll":
            page.mouse.move(_REMOTE_VIEWPORT["width"] / 2, _REMOTE_VIEWPORT["height"] / 2)
            page.mouse.wheel(0, act.args[0])
        elif act.kind == "text":
            page.keyboard.type(act.args[0])
        elif act.kind == "key":
            page.keyboard.press(act.args[0])
    except Exception as e:
        # The error's own text can quote what was typed: name its type only.
        logger.warning("chatgpt remote sign-in: %s failed (%s)", act.kind, type(e).__name__)
        _new_view()                 # it may have done part of it
        if act.kind == "text":
            why = ("Typing stopped partway, so part of it may be in the box. Clear the box "
                   "before typing again.")
        else:
            why = "Whether the window took it is unclear. Look at the picture again before retrying."
        _finish(act, why, partial=True)
        return False
    if act.kind == "scroll":
        _new_view()                 # every position in the old picture is now wrong
    _finish(act)
    return True


def _finish(act: "_Action", error: str = "", partial: bool = False) -> None:
    """Answer a run action.  When its request already stopped waiting, its
    result was never seen, so the picture it was made on is retired: nothing
    made on it runs until the person has looked again.

    The state, the error and the done mark are set together under the lock,
    so a request giving up at that moment never reads "answered" without its
    error."""
    with act.lock:
        if act.state == "unknown":
            _new_view()
        act.partial = partial
        act.state = "answered"
        act.answer(error)


_TYPING_TARGET_JS = """() => {
  let el = document.activeElement;
  while (el && el.shadowRoot && el.shadowRoot.activeElement) el = el.shadowRoot.activeElement;
  if (!el) return false;
  if (el.isContentEditable || el.tagName === 'TEXTAREA') return true;
  if (el.tagName !== 'INPUT') return false;
  const t = (el.type || 'text').toLowerCase();
  return !['button','submit','reset','checkbox','radio','file','image','range','color','hidden'].includes(t);
}"""


def _typing_target(page) -> bool:
    """Whether a text box has the cursor, so typing has somewhere to go.

    Which box the person meant is theirs to see in the picture; this only
    stops typing that would land on no box at all (page shortcuts, a button)."""
    try:
        return bool(page.evaluate(_TYPING_TARGET_JS))
    except Exception:
        return False


def _serve_remote(ctx, session: str, q, deadline: float) -> bool:
    """Carry out relayed actions, in the order they came, and refresh the
    picture.  Returns True while someone is watching, so the worker polls
    faster.  Runs in the worker."""
    acted = False
    while True:
        try:
            act = q.get_nowait()
        except queue.Empty:
            break
        acted = _carry_out(act, session, deadline) or acted
    if time.monotonic() - _login_viewer_at > _REMOTE_WATCH_SECONDS:
        return False
    page = _login_page(ctx)
    if page is None:
        return True
    if acted or time.monotonic() - _login_shot["at"] > _REMOTE_SHOT_EVERY:
        try:
            if (page.viewport_size or {}) != _REMOTE_VIEWPORT:
                page.set_viewport_size(_REMOTE_VIEWPORT)
            if acted:
                time.sleep(0.25)    # let the page draw the result of the action
            where = _where(page)
            jpeg = page.screenshot(type="jpeg", quality=55, timeout=4_000)
            # A new page, or the same page at a new address, is a new picture:
            # actions made on the old one are refused from here on.
            shot = _login_shot
            if page is not shot["page"] or where != shot["where"]:
                _new_view()
            _publish(jpeg, page, where)
        except Exception:
            pass                    # mid-navigation: the next pass draws it
    return True


def _publish(jpeg, page, where) -> None:
    global _login_shot
    _login_shot = {"jpeg": jpeg, "at": time.monotonic(), "view": _current_view,
                   "page": page, "where": where,
                   "w": _REMOTE_VIEWPORT["width"], "h": _REMOTE_VIEWPORT["height"]}


_CHANGED = "The sign-in page changed since your picture. Look again, then tap or send once more."


def login_view() -> dict:
    """The newest picture of the open login window, for the bridge page, with
    the window and picture an action on it must name.  Asking for it is what
    marks a viewer as watching."""
    global _login_viewer_at
    if not _login_active.is_set():
        return {"open": False, "jpeg": None, "w": 0, "h": 0, "session": "", "view": 0}
    _login_viewer_at = time.monotonic()
    shot, session = _login_shot, _login["id"]
    return {"open": True, "jpeg": shot["jpeg"], "w": shot["w"],
            "h": shot["h"], "session": session, "view": shot["view"]}


def login_input(kind: str, session: str = "", view=0, x=0, y=0, dy=0,
                text: str = "", key: str = "") -> dict:
    """Carry out one tap, scroll, piece of typing or key in the open login
    window and say whether it was done."""
    if kind == "click":
        if isinstance(x, bool) or isinstance(y, bool):
            return {"ok": False, "error": "A tap needs a position."}
        try:
            x, y = float(x), float(y)
        except (TypeError, ValueError, OverflowError):
            return {"ok": False, "error": "A tap needs a position."}
        if not (math.isfinite(x) and math.isfinite(y)):
            return {"ok": False, "error": "A tap needs a position."}
        if not (0 <= x <= _REMOTE_VIEWPORT["width"] and 0 <= y <= _REMOTE_VIEWPORT["height"]):
            return {"ok": False, "error": "That tap is outside the window."}
        args = (x, y)
    elif kind == "scroll":
        # the size is checked before any conversion: a huge whole number
        # cannot be turned into a float, and must be refused, not crash
        if isinstance(dy, bool) or not isinstance(dy, (int, float)) or not dy \
                or not abs(dy) <= _REMOTE_SCROLL_MAX:
            return {"ok": False, "error": "A scroll needs a distance."}
        args = (float(dy),)
    elif kind == "text":
        if not isinstance(text, str) or not text or len(text) > _REMOTE_TEXT_MAX:
            return {"ok": False, "error": "Nothing to type, or too long."}
        args = (text,)
    elif kind == "key":
        if not isinstance(key, str) or key not in _REMOTE_KEYS:
            return {"ok": False, "error": "That key is not available."}
        args = (key,)
    else:
        return {"ok": False, "error": "Unknown action."}
    if not isinstance(view, int) or isinstance(view, bool):
        return {"ok": False, "error": "An action must name the picture it was made on."}
    act = _Action(kind, args, session, view)
    # Admitted under the same lock that closes a window, so it can never sit
    # in the queue of a window that has already closed.
    with _login_start:
        q = _login["queue"]
        if not _login_active.is_set() or q is None or not session or session != _login["id"] \
                or time.monotonic() > _login["deadline"]:
            return {"ok": False, "error": "This sign-in window has closed. Open it again."}
        try:
            q.put_nowait(act)
        except queue.Full:
            return {"ok": False, "error": "Too many taps are waiting. Wait a moment, then try again."}
    if not act.done.wait(_REMOTE_ACK_SECONDS):
        with act.lock:
            if act.state == "waiting":          # never started: it never will
                act.state = "abandoned"
                return {"ok": False, "error": "The sign-in window did not get to that in time. "
                                              "Nothing was done; try again."}
        if not act.done.wait(_REMOTE_ACK_MORE_SECONDS):
            with act.lock:
                if act.state == "running":      # still running: its result is unknown
                    act.state = "unknown"
                    return {"ok": False, "unknown": True,
                            "error": "The sign-in window is still working on that, so it may "
                                     "have gone through. Look at the picture before trying again."}
    if act.partial:
        return {"ok": False, "unknown": True, "error": act.error}
    return {"ok": not act.error, **({"error": act.error} if act.error else {})}


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
def status() -> dict:
    """Check login state by reading the auth cookie (no navigation, headless).

    Returns ``{"ok", "logged_in", "busy", "state", "error"}``.  ``state`` says
    why: ``login_open`` (the sign-in window is open), ``asking`` (a message is
    being sent), ``busy`` (the browser is in use otherwise), ``signed_in``,
    ``signed_out`` or ``error``.  ``logged_in`` is only meaningful when
    ``busy`` is false.
    """
    def busy(state):
        return {"ok": True, "logged_in": False, "busy": True, "state": state, "error": None}

    def kept():
        value = _status_cache["value"]
        if value is not None and time.monotonic() - _status_cache["at"] < _STATUS_KEEP_SECONDS:
            return dict(value)
        return None

    _prune_debug()      # a capture's week runs out whether or not anything is sent
    # What the browser is doing now comes before any answer kept from earlier.
    if _login_active.is_set():
        return busy("login_open")
    if _ask_active.is_set():
        return busy("asking")
    # A check starts a browser, so an answer is reused for a few seconds:
    # asking again and again costs one browser, not one each time.
    if (value := kept()) is not None:
        return value
    if not _PROFILE_LOCK.acquire(timeout=10):
        return busy("login_open" if _login_active.is_set()
                    else "asking" if _ask_active.is_set() else "busy")
    try:
        # Checks that waited for the browser while another one ran use its
        # answer instead of starting a browser each.
        if _login_active.is_set():
            return busy("login_open")
        if (value := kept()) is not None:
            return value
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            ctx = _launch_context(p, headless=True)
            try:
                signed_in = _has_session_cookie(ctx)
                value = {"ok": True, "logged_in": signed_in, "busy": False,
                         "state": "signed_in" if signed_in else "signed_out", "error": None}
                _status_cache.update(at=time.monotonic(), value=dict(value))
                return value
            finally:
                ctx.close()
    except Exception as e:
        logger.warning("chatgpt status check failed: %s", e)
        return {"ok": False, "logged_in": False, "busy": False, "state": "error",
                "error": str(e)}
    finally:
        _PROFILE_LOCK.release()


def open_login() -> dict:
    """Open a visible Chrome window for manual ChatGPT login.

    Returns immediately.  A daemon thread holds the window open until you close
    it yourself (or ``_LOGIN_WAIT_SECONDS`` elapses).  Closing the window flushes
    cookies to the profile.  While open, ``ask``/``status`` report ``busy``.

    Checking for an open window, taking the browser profile and marking the
    window open happen as one step, so two requests never open two windows.
    """
    with _login_start:
        if _login_active.is_set():
            return {"ok": True, "message": "Login window is already open."}
        if not _PROFILE_LOCK.acquire(timeout=5):
            return {"ok": False, "message": "ChatGPT's browser is busy sending a "
                                            "message. Try again in a minute."}
        session = secrets.token_urlsafe(12)
        q = queue.Queue(maxsize=_REMOTE_QUEUE_MAX)
        deadline = time.monotonic() + _LOGIN_WAIT_SECONDS
        _reset_remote()
        _new_view()
        _login.update(id=session, queue=q, deadline=deadline)
        _status_cache.update(at=0.0, value=None)
        _login_active.set()

    def _worker():
        try:
            from playwright.sync_api import sync_playwright
            with sync_playwright() as p:
                ctx = _launch_context(p, headless=False)
                try:
                    page = ctx.pages[0] if ctx.pages else ctx.new_page()
                    page.goto(CHATGPT_URL, timeout=_NAV_TIMEOUT,
                              wait_until="domcontentloaded")
                    # Stay open until the user closes every window, or until we
                    # detect a saved session cookie, or the cap elapses.
                    #
                    # Robustness notes:
                    #  * "Login with Google" opens a POPUP — a second page in
                    #    ctx.pages.  We must keep running while ANY page is open,
                    #    not just pages[0], or we tear the popup down mid-OAuth.
                    #  * During the OAuth redirect chain the page navigates
                    #    constantly; calls like title() throw transient errors.
                    #    We use is_closed() (no navigation, never throws on a live
                    #    page) and only exit when all pages report closed.
                    while time.monotonic() < deadline:
                        try:
                            open_pages = [pg for pg in ctx.pages if not pg.is_closed()]
                        except Exception:
                            open_pages = []
                        if not open_pages:
                            break  # user closed the window(s) — done
                        if _has_session_cookie(ctx):
                            # Logged in.  Give cookies a beat to flush, then keep
                            # the window open so the user can confirm/close it.
                            time.sleep(2)
                            break
                        time.sleep(0.2 if _serve_remote(ctx, session, q, deadline) else 1.0)
                finally:
                    try:
                        ctx.close()
                    except Exception:
                        pass
        except Exception as e:
            logger.warning("chatgpt login window error: %s", e)
        finally:
            with _login_start:
                _login.update(id="", queue=None, deadline=0.0)
                _login_active.clear()
                _reset_remote()
                _status_cache.update(at=0.0, value=None)
                _fail_waiting(q, "This sign-in window has closed. Open it again.")
            _PROFILE_LOCK.release()

    try:
        threading.Thread(target=_worker, name="chatgpt-login", daemon=True).start()
    except Exception:
        with _login_start:
            _login.update(id="", queue=None, deadline=0.0)
            _login_active.clear()
        _PROFILE_LOCK.release()
        raise
    return {
        "ok": True,
        "message": "A Chrome window is opening on the computer. Log in to "
                   "ChatGPT there; the window closes by itself once the "
                   "login is saved.",
    }


# What the message box shows of the files added to it: the text and labels of
# its attachments area, leaving out what is typed in the box itself, which may
# name a file too.  A page with no attachments area gives nothing: the rest of
# the form is no evidence that a file attached.  The pieces of text are joined
# by _PIECE, a character no file name holds, so a name the page draws in two
# parts still reads whole and it is still known where each piece began.
_PIECE = "\x01"
_ATTACH_MARKS_JS = """([boxSel, areaSel]) => {
  const boxes = document.querySelectorAll(boxSel);
  const box = boxes.length ? boxes[boxes.length - 1] : null;
  const form = box ? box.closest('form') : null;
  const areas = (form || document).querySelectorAll(areaSel);
  if (!areas.length) return null;
  const root = areas[areas.length - 1];
  const parts = [];
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    if (box && box.contains(n)) continue;
    if (n.nodeValue.trim()) parts.push(n.nodeValue);
  }
  for (const el of root.querySelectorAll('[aria-label], [title], [alt]')) {
    if (box && box.contains(el)) continue;
    for (const a of ['aria-label', 'title', 'alt']) {
      const v = el.getAttribute(a);
      if (v && v.trim()) parts.push(' ' + v + ' ');
    }
  }
  return {text: parts.join('\\u0001'), area: true};
}"""
# Words an attachment shows when its upload went wrong.
_UPLOAD_TROUBLE = re.compile(r"fail|error|couldn.t|could not|can.t|cannot|unable|too large|too big|"
                             r"exceed|limit|invalid|not allowed|unsupported|not supported|"
                             r"went wrong|problem|try again", re.IGNORECASE)
# What each upload field of the page says it takes.
_FILE_FIELDS_JS = """(sel) => Array.from(document.querySelectorAll(sel)).map(
  (el, i) => ({index: i, accept: el.getAttribute('accept') || '', multiple: !!el.multiple}))"""


def _shown(name: str) -> str:
    """A file name as it is looked for in the message box."""
    return _squash(name).lower()


def _attach_marks(page) -> str | None:
    """The text the message box shows for its attachments, lower-cased with
    spaces squeezed: "" while nothing is attached, None when the page has no
    attachments area or it could not be read."""
    try:
        got = page.evaluate(_ATTACH_MARKS_JS, [SEL_COMPOSER, SEL_ATTACH_AREA])
    except Exception:
        return None
    if not isinstance(got, dict) or not got.get("area"):
        return None
    return _squash(str(got.get("text") or "")).lower()


def _takes(accept: str, path: str) -> bool:
    """Whether an upload field that says it takes ``accept`` takes the file."""
    wants = [w.strip().lower() for w in (accept or "").split(",") if w.strip()]
    if not wants:
        return True
    name = Path(path).name.lower()
    kind = (mimetypes.guess_type(name)[0] or "").lower()
    for want in wants:
        if want.startswith("."):
            if name.endswith(want):
                return True
        elif want.endswith("/*"):
            if kind.startswith(want[:-1]):
                return True
        elif want == kind:
            return True
    return False


def _file_input(page, files: list):
    """The upload field to use, or None when the page has none that takes
    every one of ``files``.

    The field for any kind of file comes first; a field that names what it
    takes is used only when every file is of a kind it names (pictures may go
    in through a pictures field).  A field is never used on the hope that it
    takes a file it does not name."""
    try:
        fields = page.evaluate(_FILE_FIELDS_JS, SEL_FILE_INPUT)
    except Exception:
        return None
    fits = [f for f in (fields or []) if isinstance(f, dict)
            and (f.get("multiple") or len(files) == 1)
            and all(_takes(str(f.get("accept") or ""), p) for p in files)]
    if not fits:
        return None
    fits.sort(key=lambda f: (bool(f.get("accept")), not f.get("multiple"), f.get("index", 0)))
    return page.locator(SEL_FILE_INPUT).nth(int(fits[0].get("index", 0)))


def _name_pattern(name: str):
    """A file name as the attachments text shows it when it is a file of its
    own, and not a piece of a longer name.

    The name may be drawn in several pieces (a _PIECE between any two of its
    characters).  It must begin where a piece begins or after a character no
    file name is written with, so "final-notes.txt" is never "notes.txt".  It
    must not run on in the same piece of text, so "notes.txt-old" and
    "notes.txtx" are longer names; and it must not run on into a further
    ending, in the same piece or the next, so "notes.txt.bak" is not it
    either.  What a new piece holds after the name, other than an ending, is
    read as a label of the page's own (the kind of file, its size): where a
    name stops inside one piece of text can be told, across two it cannot."""
    piece = re.escape(_PIECE)
    body = (piece + "?").join(re.escape(ch) for ch in name)
    return re.compile(rf"(?:(?<={piece})|(?<![\w.{piece}-])){body}"
                      rf"(?![\w-])(?!{piece}?\.\w)")


def _name_counts(names: list, text: str) -> dict:
    """How often ``text`` shows each of ``names`` as a file of its own.

    The longest names are counted first and each place in the text counts
    for one name only, so one attachment never stands for two files."""
    counts, rest = {}, text or ""
    for name in sorted(set(names), key=lambda n: (-len(n), n)):
        pattern = _name_pattern(name)
        counts[name] = len(pattern.findall(rest))
        rest = pattern.sub("\x00", rest)
    return counts


def _missing_files(names: list, before: str, now: str | None) -> list:
    """The names the message box does not show as newly attached."""
    if now is None:
        return list(names)
    shown = [_shown(n) for n in names]
    was, has = _name_counts(shown, before), _name_counts(shown, now)
    return [n for n in names if has[_shown(n)] <= was[_shown(n)]]


def _attach_state(page, names: list, before: str):
    """One look at the message box: ``(missing, trouble, ready)``: the names it
    does not show as newly attached, a word there that reports a failed
    upload, and whether the send button is enabled."""
    now = _attach_marks(page)
    missing = _missing_files(names, before, now)
    # A file's own name may hold a word that reads as a failure ("error-log"):
    # the names are taken out before the rest is read for one.
    rest = now or ""
    for name in sorted({_shown(n) for n in names}, key=len, reverse=True):
        rest = _name_pattern(name).sub(" ", rest)
    found = _UPLOAD_TROUBLE.search(_squash(rest.replace(_PIECE, " ")))
    try:
        ready = bool(page.locator(SEL_SEND_BUTTON).first.is_enabled(timeout=1_000))
    except Exception:
        ready = False
    return missing, (found.group(0) if found else ""), ready


def _attach_problem(missing: list, trouble: str, ready: bool) -> str:
    """What is wrong with the attachments, in words, or "" when nothing is."""
    if missing:
        return ("ChatGPT's message box does not show " + ", ".join(missing) +
                " as attached.")
    if trouble:
        return f"ChatGPT reports a problem with an attached file (it says \"{trouble}\")."
    if not ready:
        return "ChatGPT was still taking in the files when the wait ran out."
    return ""


def _upload_files(page, files: list, before: str = "", limit=None) -> str:
    """Attach ``files`` to the message box and wait until ChatGPT has taken
    them.  Returns "" when every file is attached, else what is wrong; the
    caller then sends nothing.

    ``before`` is what the attachments area showed before the upload.  A file
    counts as attached when the area newly shows its name, the send button is
    enabled (ChatGPT keeps it disabled while a file is still being taken in)
    and nothing there reports a failed upload, on _ATTACH_SEEN_TWICE reads in
    a row.  When that cannot be seen within _UPLOAD_TIMEOUT (or ``limit``
    seconds, when that is less) the files are reported as not attached: a
    message is never sent on the hope that they went along.
    """
    names = [Path(f).name for f in files]
    field = _file_input(page, files)
    if field is None:
        return ("ChatGPT's page has no upload field that takes " + ", ".join(names) + ".")
    # The time starts before the files are handed to the page: putting them in
    # is part of the wait, and never longer than what the call has left.
    wait = _UPLOAD_TIMEOUT if limit is None else max(0.0, min(_UPLOAD_TIMEOUT, limit))
    deadline = time.monotonic() + wait
    field.set_input_files(files, timeout=int(max(1, min(30_000, wait * 1000))))
    state, seen = (list(names), "", False), 0
    while time.monotonic() < deadline:
        state = _attach_state(page, names, before)
        seen = seen + 1 if not _attach_problem(*state) else 0
        if seen >= _ATTACH_SEEN_TWICE:
            return ""
        time.sleep(1.0)
    return _attach_problem(*state) or "ChatGPT was still taking in the files when the wait ran out."


def _clear_attached(page) -> bool:
    """Take the files this call attached out of the message box again, by the
    page's own remove control on each.  Only ever called for a box whose
    attachments area was empty before this call's upload, so what is there
    is this call's.  True when the area is empty afterwards."""
    try:
        for _ in range(MAX_FILES + 1):
            buttons = page.locator(f"{SEL_ATTACH_AREA} {SEL_ATTACH_REMOVE}")
            if not buttons.count():
                break
            buttons.first.click(timeout=2_000)
    except Exception:
        pass
    return _attach_marks(page) == ""


def _take_back(page, prompt: str, typed: bool, attached: bool) -> str:
    """After a send that will not happen: take what this call put into the
    message box out again.  Returns "" when nothing of it is left there, else
    a sentence that says what is.

    The text goes first.  The files are taken out only when the box holds no
    text that is not this message's: a box somebody has typed into since is
    theirs, and nothing in it is removed."""
    left_text = typed and not _clear_typed(page, prompt)
    left_files = attached and (left_text or not _clear_attached(page))
    if not (left_text or left_files):
        return ""
    what = " and ".join(w for w, on in (("text", left_text), ("files", left_files)) if on)
    return f" This message's {what} could not be taken out of the chat's message box again."


# Said in place of _take_back when the page is no longer on the chat this call
# typed into: the box now showing belongs to another chat or page, so nothing
# in it is this call's to remove.
_NOT_OUR_BOX = " The page had left the chat, so the message box now showing was left as it is."


def _send_ready(page, limit=None) -> bool:
    """Whether the page's send button is ready to be pressed, waiting up to
    _SEND_READY_SECONDS (or ``limit``) for it.  A press of a button that is
    not ready does nothing, so it is never tried."""
    wait = _SEND_READY_SECONDS if limit is None else max(0.0, min(_SEND_READY_SECONDS, limit))
    deadline = time.monotonic() + wait
    while True:
        try:
            if page.locator(SEL_SEND_BUTTON).first.is_enabled(timeout=1_000):
                return True
        except Exception:
            pass
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.5)


def _chat_id(url: str) -> str:
    """The id of the one ChatGPT conversation an address names (what follows
    ``/c/``), or "" when it names none.  The same chat may be shown under a
    longer address (inside a project, with a query); its id stays.  An
    address on any other site names no chat, whatever its path says."""
    if not _is_chatgpt_url(url):
        return ""
    try:
        path = urlsplit(url.strip()).path
    except (ValueError, AttributeError):
        return ""
    found = re.search(r"/c/([^/?#]+)", path or "")
    return found.group(1) if found else ""


def _placeholder_id(chat_id: str) -> bool:
    """Whether a chat id is the placeholder a new chat shows before it has an
    id of its own (``local-...``, as in ``local-chatgpt:<id>`` with the colon
    written out or as ``%3A``).

    Right after the first message of a new chat the page's address names the
    placeholder, and a moment later the chat's own id takes its place.  The
    placeholder is the same chat, not another one; and it is no address of
    the chat, because nothing can be opened under it afterwards."""
    if not isinstance(chat_id, str) or not chat_id:
        return False
    try:
        return unquote(chat_id).lower().startswith("local-")
    except Exception:
        return False


def _elsewhere(page, want_url: str) -> str:
    """Where the page is, when it is not where the call works: "" when it is
    on ChatGPT's own site and, if ``want_url`` names one chat, on that chat.
    Otherwise a few words for the error.  Nothing is typed, read, sent or
    taken out of a message box on a page this names."""
    here = _url_of(page)
    if not _is_chatgpt_url(here):
        return "a page that is not ChatGPT's"
    want = _chat_id(want_url)
    if want and _chat_id(here) != want:
        return "another chat than the one given"
    return ""


def _account_shown(page, wait_ms: int) -> bool:
    """Whether the page shows an account as signed in (``SEL_SIGNED_IN``).

    The control is waited for, because it is drawn after the message box, and
    it is looked for in the page, not on screen: a folded sidebar hides it and
    the account is signed in all the same.  A page that cannot be asked shows
    nothing."""
    try:
        page.wait_for_selector(SEL_SIGNED_IN, state="attached", timeout=wait_ms)
    except Exception:
        pass        # the look below decides
    try:
        return page.locator(SEL_SIGNED_IN).count() > 0
    except Exception:
        return False


def _is_chatgpt_url(url: str) -> bool:
    """True iff ``url`` is a chatgpt.com URL we're willing to navigate to.

    Guards against open redirects: the external-AI connector accepts a
    caller-supplied ``chat_url`` (or ``project_url``), and we do NOT want to
    hand Playwright an arbitrary URL that a caller could point at, e.g., a
    credential-harvest page.  Only chatgpt.com over https is allowed.
    """
    if not isinstance(url, str) or not url:
        return False
    low = url.strip().lower()
    return low.startswith("https://chatgpt.com/") or low == "https://chatgpt.com"


def ask(prompt: str, files=None, headless: bool = False,
        chat_url: str = "", done_mark: str = "") -> dict:
    """Send ``prompt`` (and optional ``files``) to ChatGPT and return the reply.

    ``chat_url`` (optional) targets a specific ChatGPT conversation or a
    project's "new chat" landing page:
      * If it's a ``/c/<uuid>`` chat URL, the message is appended there —
        a natural continuation of that thread.
      * If it's a project landing URL (``/g/g-p-...``), a new chat is opened
        inside that project.
      * If empty, a fresh chat is opened at the ChatGPT root (v1 behavior).

    ``files`` is an optional list of absolute paths (max ``MAX_FILES``) attached
    to the message exactly as a drag-and-drop would.  Runs HEADED (visible) —
    Cloudflare blocks headless, so ``headless`` is accepted for API
    compatibility but ignored.

    ``done_mark`` (optional) is a closing mark the prompt asks ChatGPT to end
    its answer with.  With it, an answer is whole when its last line carries
    the mark, and one that ends without it is reported as not whole (with
    what was there under ``partial``); nothing is inferred from the page
    going quiet.

    A file that the message box does not show as attached means nothing is
    sent (``_upload_files``).

    Returns ``{"ok", "result", "error", "chat_url", "sent"}``.  ``chat_url``
    is the conversation's canonical URL after the reply lands, which the
    caller can persist and pass back on the next call to keep the thread
    going.

    ``sent`` says where the message stands, so a caller never has to guess
    whether sending again would send it twice: ``"no"`` (the one action that
    submits was never made; sending again is safe), ``"yes"`` (the chat shows
    it) or ``"unknown"`` (the action was made and the chat does not show the
    message: it cannot be told whether it went out, whatever the message box
    still holds).  After ``"yes"`` or ``"unknown"`` the answer is read with
    :func:`latest`, never by sending again; ``chat_url`` then names the chat
    whatever else went wrong.

    A closing mark names one message: a mark whose message was sent, or may
    have been, is not used for another (the answer says where the first one
    stands).  That is kept in a record of the newest ``_SENDS_KEPT`` sends,
    which is written before a marked message goes: when it cannot be written,
    or the record that is there cannot be read, a marked message is not sent.
    A mark older than the record reaches is no longer known.

    The page must be on ChatGPT's own site and, when a chat was given, on
    that chat: before anything is typed, again right before the one action
    that sends, and after it.  Before anything is typed it must also show an
    account as signed in (``_account_shown``): a visitor's page has a message
    box too, and nothing is typed, clicked or read in that one.  An answer is
    never read, and nothing is taken
    out of a message box, on a page that has left the message's chat.  A
    message with files is sent only by a send button that is ready, which is
    looked at together with the files as the last thing before the press.

    Every wait the call chooses is cut to what is left of
    ``_ASK_BUDGET_SECONDS``, the press of Send included.  Starting and
    closing the browser and tidying up after a failure are outside that:
    each has its own short limit.

    An answer handed back says how it was known to be whole: ``whole_by`` is
    ``"mark"`` (it ended with its closing mark) or ``"quiet"`` (the page
    stopped changing, which is a reading of silence and no more).
    """
    prompt = (prompt or "").strip()
    if not prompt:
        return {"ok": False, "result": None, "error": "Empty prompt.",
                "chat_url": "", "sent": "no"}

    files = list(files or [])
    if len(files) > MAX_FILES:
        return {"ok": False, "result": None, "chat_url": "", "sent": "no",
                "error": f"Too many files ({len(files)}); ChatGPT allows "
                         f"at most {MAX_FILES} per message."}
    missing = [f for f in files if not Path(f).is_file()]
    if missing:
        return {"ok": False, "result": None, "chat_url": "", "sent": "no",
                "error": "File(s) not found: " + ", ".join(missing)}
    names = [_shown(Path(f).name) for f in files]
    if len(set(names)) != len(names):
        # A file is told to be attached by its name showing in the message
        # box; two that read the same there cannot be told apart.
        return {"ok": False, "result": None, "chat_url": "", "sent": "no",
                "error": "Two of the files share a name, so it could not be told "
                         "whether both attached. Rename one."}
    done_mark = done_mark or ""
    if done_mark:
        if not isinstance(done_mark, str) or not _DONE_MARK.fullmatch(done_mark):
            return {"ok": False, "result": None, "chat_url": "", "sent": "no",
                    "error": "The closing mark must be 6 to 64 letters, digits, "
                             "hyphens or underscores."}
        if done_mark not in prompt:
            return {"ok": False, "result": None, "chat_url": "", "sent": "no",
                    "error": "The message never names its closing mark, so no "
                             "answer could end with it."}

    # Validate chat_url up front so we fail cleanly before launching Chrome.
    target_url = CHATGPT_URL
    if chat_url:
        if not _is_chatgpt_url(chat_url):
            return {"ok": False, "result": None, "chat_url": "", "sent": "no",
                    "error": f"chat_url must be an https://chatgpt.com URL; "
                             f"got: {chat_url}"}
        if _placeholder_id(_chat_id(chat_url)):
            return {"ok": False, "result": None, "chat_url": "", "sent": "no",
                    "error": "chat_url is the placeholder address a new chat shows for a "
                             "moment, not the address of a chat. Nothing was sent."}
        target_url = chat_url

    started = time.monotonic()

    def left() -> float:
        """Seconds of this call's time that remain."""
        return _ASK_BUDGET_SECONDS - (time.monotonic() - started)

    def ms(most: int) -> int:
        """A page wait in milliseconds: ``most``, or what is left when less."""
        return int(max(1, min(most, left() * 1000)))

    # Where the send stands, kept outside the browser block so that whatever
    # goes wrong after the message was submitted still reports which chat it
    # is in.  "no": nothing was submitted.  "unknown": the one action that
    # submits was tried and it cannot be told whether it went out.  "yes":
    # the message is in the chat.  "typed" and "attached": what this call has
    # put into the message box so far, which a failure takes out again.
    state = {"sent": "no", "url": "", "typed": False, "attached": False, "reserved": False}

    def refuse(error: str, **more) -> dict:
        """An answer for a call that sent nothing.  A mark this call had put
        on record for the send that did not happen is free again."""
        if state["reserved"]:
            state["reserved"] = False
            _note_send(done_mark, "", "no")
        return {"ok": False, "result": None, "chat_url": "", "sent": "no",
                "error": error, **more}

    def after_send(error: str, **more) -> dict:
        """An answer for a call whose message was, or may have been, sent:
        it always says which chat, so the answer can be read there later."""
        _note_send(done_mark, state["url"], state["sent"])
        return {"ok": False, "result": None, "chat_url": state["url"],
                "sent": state["sent"], "error": error, **more}

    if _login_active.is_set():
        return refuse("A login window is open — finish logging in first.")
    if not _PROFILE_LOCK.acquire(timeout=max(0.0, min(_LOCK_ACQUIRE_TIMEOUT, left()))):
        return refuse("ChatGPT browser is busy with another request.")
    if _login_active.is_set():          # a sign-in window took it meanwhile
        _PROFILE_LOCK.release()
        return refuse("A login window is open — finish logging in first.")
    _ask_active.set()
    try:
        # A mark names one message.  It is looked up now, with the turn taken,
        # so a send still at work under this mark has finished its record.
        try:
            used = _sent_record(done_mark) if done_mark else None
        except _SendsUnreadable as e:
            # The marks in a record that cannot be read may have been used.
            return refuse(f"The record of sends cannot be read ({e}), so it cannot be told "
                          "whether this closing mark was used before. Nothing was sent.")
        if used and used["sent"] != "no":
            return {"ok": False, "result": None, "chat_url": used["chat_url"],
                    "sent": used["sent"],
                    "error": "A message with this closing mark was already sent, or may "
                             "have been, so nothing was sent now. Read its answer instead "
                             "of sending again, or give a new message a mark of its own."}
        _prune_debug()
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            # Headed always: Cloudflare blocks headless regardless of channel.
            ctx = _launch_context(p, headless=False)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            # The chat the message is in, once it is out: the one given, or for
            # a new chat the first address the page shows after the send.  A
            # new chat shows a placeholder first and its own id a moment later
            # (``_placeholder_id``): the id that takes a placeholder's place is
            # that same chat's, and from then on the chat is held to it.
            went_to = {"id": _chat_id(target_url)}

            def moved() -> bool:
                """After the send: whether the page has left the message's chat."""
                here = _url_of(page)
                if not _is_chatgpt_url(here):
                    return True
                now, was = _chat_id(here), went_to["id"]
                if not was or (_placeholder_id(was) and now and not _placeholder_id(now)):
                    went_to["id"] = was = now or was
                return now != was

            def address() -> str:
                """The page's address as it may be kept for the chat: "" for
                a placeholder, which cannot be opened again."""
                here = _url_of(page)
                return "" if _placeholder_id(_chat_id(here)) else here

            def note_url() -> None:
                """Keep the chat's address, while the page is still on it."""
                if not moved():
                    state["url"] = address() or state["url"]

            try:
                if not _has_session_cookie(ctx):
                    return refuse("Not logged in to ChatGPT. Click "
                                  "'Log in to ChatGPT' first.")

                page.goto(target_url, timeout=ms(_NAV_TIMEOUT),
                          wait_until="domcontentloaded")
                if not _wait_cloudflare_clear(page, limit=left()):
                    _dump_debug(page, "cloudflare-blocked")
                    return refuse("Cloudflare blocked the request. Try again, "
                                  "or re-run the login to refresh clearance.")

                page.wait_for_selector(SEL_COMPOSER, timeout=ms(_COMPOSER_TIMEOUT))
                where = _elsewhere(page, target_url)
                if where:
                    # ChatGPT may open another chat when the one given is gone.
                    return refuse(f"The browser is on {where}, so nothing was sent.",
                                  chat_url=_url_of(page))
                if not _account_shown(page, ms(_SIGNED_IN_TIMEOUT)):
                    # A visitor's page has a message box too.  Nothing is
                    # typed, clicked or read in it: what is typed there would
                    # go to a chat that is not the account's.
                    _dump_debug(page, "ask-error")
                    return refuse("ChatGPT's page does not show your account as signed in, "
                                  "so nothing was typed. Nothing was sent. Log in to "
                                  "ChatGPT again, then send.")

                # Type the prompt.  insert_text avoids accidental newline-sends
                # and is far faster than per-key typing.
                composer = page.locator(SEL_COMPOSER).last
                composer.click(timeout=ms(10_000))
                # ChatGPT keeps an unsent draft.  This message's own leftover
                # from a send that did not go out is emptied, or it would go
                # out twice; anything else is the person's own draft, which is
                # never deleted, so nothing is sent.
                draft = composer.inner_text()
                if not _draft_is_ours(draft, prompt):
                    return refuse("The chat's message box holds a draft of yours, so "
                                  "nothing was sent: send or clear it in ChatGPT first.",
                                  chat_url=_url_of(page))
                # A file already in the box is the person's too: it is never
                # sent along with this message and never removed.
                held = _attach_marks(page)
                if held:
                    return refuse("The chat's message box already holds an attached file, "
                                  "so nothing was sent: send or remove it in ChatGPT first.",
                                  chat_url=_url_of(page))
                if files and held is None:
                    return refuse("ChatGPT's page shows no place for attached files, so the "
                                  "files could not be seen to attach. Nothing was sent.")
                if _squash(draft):
                    page.keyboard.press("ControlOrMeta+a")
                    page.keyboard.press("Delete")
                state["typed"] = True
                page.keyboard.insert_text(prompt)

                def give_up(tag: str, error: str) -> dict:
                    """Nothing is sent: keep a capture, take this call's text
                    and files out of the box again, and say what is left.  On
                    a page that has left the chat, the box now showing is not
                    the one this call typed into, and is not touched."""
                    _dump_debug(page, tag)
                    if _elsewhere(page, target_url):
                        return refuse(error + _NOT_OUR_BOX, chat_url=_url_of(page))
                    return refuse(error + _take_back(page, prompt, state["typed"],
                                                     state["attached"]))

                # Attach files (after typing, so send-enabled is a pure
                # upload-done signal) and wait for processing to complete.
                if files:
                    state["attached"] = True
                    try:
                        not_attached = _upload_files(page, files, held or "", limit=left())
                    except Exception as e:
                        return give_up("upload-error", f"File upload failed: {e} Nothing was sent.")
                    if not_attached:
                        return give_up("upload-unconfirmed", not_attached + " Nothing was sent.")

                # Read before sending: an answer only counts as this message's
                # if it differs from the newest answer already in the chat.
                # (Counting answers does not work: a long chat keeps only its
                # latest turns on the page, so the count stops growing.)
                old_answer = _newest_text(page.locator(SEL_ASSISTANT_MSG))
                old_user = _newest_text(page.locator(SEL_USER_MSG))

                # ONE action sends the message, and it is never followed by a
                # second: a press that fails may still have sent, and a second
                # press could then send the message twice.  The send button is
                # pressed when the page has one; Enter is the action only on a
                # page with no send button at all (its name has changed).
                #
                # Everything that can be known beforehand is looked at first,
                # while nothing has been tried and "nothing was sent" is still
                # a fact.  What takes time comes first: the wait for the
                # button, then the record of this send, which must be kept
                # before the message goes (it is what stops a second message
                # under the same mark after the app restarted).
                button = page.locator(SEL_SEND_BUTTON)
                has_button = button.count() > 0
                if has_button and not _send_ready(page, limit=left()):
                    return give_up("ask-error", "ChatGPT's send button was not ready, so it "
                                                "was not pressed. Nothing was sent.")
                if done_mark and not _reserve_send(done_mark, address()):
                    return give_up("ask-error", "The record of sends could not be written, so "
                                                "this message's closing mark could not be kept "
                                                "from a second use. Nothing was sent.")
                state["reserved"] = bool(done_mark)

                # The last looks, with nothing slow between them and the
                # action: the page is still on the chat given, the call has
                # time left, and every file is still in the box (with files,
                # only a ready send button says so: such a message is never
                # sent by Enter).
                stop = None
                if _elsewhere(page, target_url):
                    stop = ("ask-error", f"The browser moved to {_elsewhere(page, target_url)} "
                                         "before the message was sent. Nothing was sent.")
                elif left() <= 0:
                    stop = ("ask-incomplete", "The time for one send ran out before the "
                                              "message could be sent. Nothing was sent.")
                elif files:
                    gone = _attach_problem(*_attach_state(
                        page, [Path(f).name for f in files], held or ""))
                    if gone:
                        stop = ("upload-unconfirmed", gone + " Nothing was sent.")
                if stop:
                    return give_up(*stop)
                state["sent"], state["url"], state["reserved"] = "unknown", address(), False
                # A page already on one chat when the message goes is that
                # message's chat, whether or not a chat was given.
                went_to["id"] = went_to["id"] or _chat_id(state["url"])
                unclear = ""
                try:
                    if has_button:
                        button.first.click(timeout=ms(5_000))
                    else:
                        page.keyboard.press("Enter")
                except Exception as e:
                    unclear = str(e)
                if unclear:
                    # The action was made and reported a failure.  Only the
                    # chat showing the message says where it stands: a message
                    # still in the box, or gone from it, proves nothing, so
                    # the box is left as it is and nothing more is pressed.
                    if moved() or not _went_out(page, old_user, prompt, limit=left()):
                        note_url()
                        _dump_debug(page, "ask-error")
                        return after_send(
                            f"The press of Send reported a failure ({unclear}) and the chat "
                            "does not show the message, so it cannot be told whether it went "
                            "out. Nothing more was pressed and the message box was left as "
                            "it is. Read the chat again before sending anything.")
                    state["sent"] = "yes"
                    note_url()
                    _note_send(done_mark, state["url"], "yes")

                # Track generation via the stop button (appears, then disappears).
                try:
                    page.wait_for_selector(SEL_STOP_BUTTON, timeout=ms(_GEN_START_TIMEOUT))
                    note_url()
                    _note_send(done_mark, state["url"], state["sent"])
                    page.wait_for_selector(SEL_STOP_BUTTON, state="hidden",
                                           timeout=ms(_GEN_FINISH_TIMEOUT))
                except Exception:
                    pass
                # While the page is still on the message's chat: its address,
                # and whether the chat shows the message.  Later the page may
                # be somewhere else, and nothing there says anything about it.
                note_url()
                if not moved() and _message_appeared(page, old_user, prompt):
                    state["sent"] = "yes"

                deadline = time.monotonic() + max(0.0, min(15, left()))
                while time.monotonic() < deadline:
                    if _newest_text(page.locator(SEL_ASSISTANT_MSG)) not in ("", old_answer):
                        break
                    time.sleep(0.5)

                # With a closing mark the answer says itself that it is whole.
                # Without one the end of a reply is read from the page: no stop
                # button, and no change for _SETTLED_SECONDS.
                verified = _wait_for_mark(page, old_answer, done_mark, limit=left()) if done_mark else ""
                settled = bool(verified) if done_mark else _wait_until_settled(page, old_answer,
                                                                               limit=left())
                # The address is looked at right before the answer is read and
                # again right after.  By now a new chat's own id has taken its
                # placeholder's place; looked at only afterwards, an id the
                # page went on to during the read would pass for the chat's.
                note_url()
                problem, text = _check_reply(page, old_answer, old_user, prompt, settled,
                                             done_mark, verified)
                if moved():
                    # What the page shows now is not this message's chat: no
                    # answer and no part of one is handed over from it.
                    _dump_debug(page, "ask-incomplete")
                    return after_send("The browser moved to another chat or page after the "
                                      "message was sent, so no answer was read from it. Read "
                                      "the answer again from the message's own chat.")
                note_url()
                if _message_appeared(page, old_user, prompt):
                    state["sent"] = "yes"
                if problem:
                    _dump_debug(page, "ask-incomplete")
                    return after_send(problem, partial=text or None)
                # Capture the resulting chat URL so the caller can persist it
                # and thread the conversation across future calls.  For a fresh
                # chat this is the newly-minted /c/<uuid>; for a resumed chat
                # it's the same URL we navigated to.
                state["sent"] = "yes"
                _note_send(done_mark, state["url"], "yes")
                return {"ok": True, "result": text, "error": None,
                        "chat_url": state["url"], "sent": "yes",
                        "whole_by": "mark" if done_mark else "quiet"}
            except Exception as e:
                _dump_debug(page, "ask-error")
                logger.warning("chatgpt ask failed: %s", e)
                if state["sent"] == "no":
                    if _elsewhere(page, target_url):
                        return refuse(f"{e} Nothing was sent." + _NOT_OUR_BOX)
                    return refuse(f"{e} Nothing was sent." + _take_back(
                        page, prompt, state["typed"], state["attached"]))
                note_url()
                return after_send(str(e))
            finally:
                try:
                    ctx.close()
                except Exception:
                    pass
    except Exception as e:
        logger.exception("chatgpt ask launch failed")
        if state["sent"] == "no":
            return refuse(str(e))
        return after_send(str(e))
    finally:
        _ask_active.clear()
        _PROFILE_LOCK.release()


def _is_chat_url(url: str) -> bool:
    """A chatgpt.com address of one conversation (``/c/<id>``, also inside a
    project).  A new chat's placeholder is not one: nothing opens under it."""
    if not _is_chatgpt_url(url) or _placeholder_id(_chat_id(url)):
        return False
    try:
        return "/c/" in urlsplit(url.strip()).path
    except ValueError:
        return False


_LATEST_LOAD_SECONDS = 20       # how long a chat may take to show its answers


def latest(chat_url: str, prompt: str = "", done_mark: str = "") -> dict:
    """Read the newest answer in a chat.  Nothing is typed, clicked or sent.

    For an answer that was written but not read: a wait that ran out, a
    browser that closed.  ``prompt`` (optional) is the message the answer
    should belong to: the newest message of the person in that chat must open
    with it.  ``done_mark`` (optional) is the closing mark that message asked
    for; with it, ``chat_url`` may be left empty for a message this app sent,
    and the chat it went to is looked up by the mark (the record of sends is
    kept across a restart).

    The answer handed over is the newest one of the chat asked for (a page
    that is not ChatGPT's own, or shows another chat, is refused), and only
    when it comes after the person's newest message, looked at before the
    wait and again after it.  With a mark it is that message's own (the mark
    is its own); without one it is tied to a message only by where it stands
    and by the opening of ``prompt``, and ``whole_by`` says "quiet".  On a
    page that marks no message as the person's, nothing is read without a
    mark.  When the record of sends cannot be read, a chat is not looked up
    by its mark: the chat's address must be given.

    Returns ``{"ok", "result", "error", "chat_url"}`` as :func:`ask` does.
    When the answer is not whole, what was there is under ``partial``, and
    only when the page ties it to the message asked about: by the opening of
    ``prompt``, or, for a read by mark alone, by the person's newest message
    showing that mark (an answer that lacks the mark under a message that
    does not show it may be another message's).  As for a send, every wait
    the call chooses is cut to what is left of ``_ASK_BUDGET_SECONDS``.
    """
    def no(error, **more):
        return {"ok": False, "result": None, "error": error,
                "chat_url": chat_url if isinstance(chat_url, str) else "", **more}

    prompt = (prompt or "").strip()
    done_mark = done_mark or ""
    if done_mark and (not isinstance(done_mark, str) or not _DONE_MARK.fullmatch(done_mark)):
        return no("The closing mark must be 6 to 64 letters, digits, hyphens or underscores.")
    if chat_url and not _is_chat_url(chat_url) or not (chat_url or done_mark):
        return no("chat_url must be the address of one chatgpt.com chat.")
    if _login_active.is_set():
        return no("A login window is open — finish logging in first.")
    started = time.monotonic()

    def left() -> float:
        """Seconds of this call's time that remain (as for a send)."""
        return _ASK_BUDGET_SECONDS - (time.monotonic() - started)

    def ms(most: int) -> int:
        """A page wait in milliseconds: ``most``, or what is left when less."""
        return int(max(1, min(most, left() * 1000)))

    if not _PROFILE_LOCK.acquire(timeout=max(0.0, min(_LOCK_ACQUIRE_TIMEOUT, left()))):
        return no("ChatGPT browser is busy with another request.")
    if _login_active.is_set():          # a sign-in window took it meanwhile
        _PROFILE_LOCK.release()
        return no("A login window is open — finish logging in first.")
    _ask_active.set()
    try:
        if not chat_url:
            # A send whose caller never learned which chat it went to (it gave
            # up waiting, or was stopped) is found again by its closing mark.
            # Looked up now, with the turn taken: a send still at work when
            # this read arrived has finished its record.
            try:
                known = _sent_record(done_mark)
            except _SendsUnreadable as e:
                return no(f"The record of sends cannot be read ({e}), so the chat of that "
                          "closing mark could not be looked up. Give the chat's address.")
            if known is None:
                return no("No chat address was given, and no message with that closing "
                          "mark is on record as sent from here.")
            if known["sent"] == "no":
                return no("The message with that closing mark was not sent, so there is no "
                          "answer to read.", sent="no")
            if not _is_chat_url(known["chat_url"]):
                return no("The message with that closing mark went to a chat that has no "
                          "address of its own, so its answer cannot be read here.",
                          sent=known["sent"])
            chat_url = known["chat_url"]
        _prune_debug()
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            # Headed, as every visit to the chat page is: see the module's notes.
            ctx = _launch_context(p, False)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()

            def elsewhere() -> str:
                """Why nothing is read, when the page is not ChatGPT's own or
                shows another chat than the one asked for (ChatGPT may open
                another when that one is gone); "" when it is the chat."""
                where = _elsewhere(page, chat_url)
                return f"The browser is on {where}, so nothing was read." if where else ""

            try:
                if not _has_session_cookie(ctx):
                    return no("Not logged in to ChatGPT. Click 'Log in to ChatGPT' first.")
                page.goto(chat_url, timeout=ms(_NAV_TIMEOUT), wait_until="domcontentloaded")
                if not _wait_cloudflare_clear(page, limit=left()):
                    _dump_debug(page, "cloudflare-blocked")
                    return no("Cloudflare blocked the request. Try again, "
                              "or re-run the login to refresh clearance.")
                # Waited for, never touched: the box may hold the person's draft.
                page.wait_for_selector(SEL_COMPOSER, timeout=ms(_COMPOSER_TIMEOUT))
                if elsewhere():
                    return no(elsewhere())
                deadline = time.monotonic() + max(0.0, min(_LATEST_LOAD_SECONDS, left()))
                while (time.monotonic() < deadline
                       and not _newest_text(page.locator(SEL_ASSISTANT_MSG))):
                    time.sleep(0.5)
                if not _newest_text(page.locator(SEL_ASSISTANT_MSG)):
                    return no("That chat shows no answer.")
                not_tied = _not_tied(page, prompt, done_mark)
                if not_tied:
                    return no(not_tied)
                verified = _wait_for_mark(page, "", done_mark, limit=left()) if done_mark else ""
                settled = bool(verified) if done_mark else _wait_until_settled(page, "",
                                                                               limit=left())
                # The answer is read, and then the page is looked at again,
                # before anything is handed over, whole or in part: the chat
                # may have moved on during the wait, and what was read is
                # only this message's while the page still says so.
                text = _newest_text(page.locator(SEL_ASSISTANT_MSG))
                if elsewhere():
                    return no(elsewhere())
                if _not_tied(page, prompt, done_mark):
                    return no("A newer message appeared in that chat while its answer was "
                              "read, so the answer was not handed over.")
                # A part of an answer is handed over only when the page ties it
                # to the message asked about; an answer known by nothing but
                # the closing mark it lacks is nobody's.
                part = (text or None) if _part_is_tied(page, prompt, done_mark) else None
                if done_mark and (not verified or not _has_mark(text, done_mark)):
                    return no("ChatGPT's answer does not end with its closing mark, so it is "
                              "not whole." + (" What was there is under 'partial'." if part else ""),
                              **({"partial": part} if part else {}))
                if done_mark and text != verified:
                    return no("ChatGPT's answer changed after it ended with its closing mark, "
                              "so it was not read as whole." +
                              (" What is there now is under 'partial'." if part else ""),
                              **({"partial": part} if part else {}))
                if page.locator(SEL_STOP_BUTTON).count() or not settled:
                    return no("ChatGPT's answer had not finished when the wait ran out." +
                              (" What was there is under 'partial'." if part else ""),
                              **({"partial": part} if part else {}))
                return {"ok": True, "result": text, "error": None,
                        "chat_url": _url_of(page) or chat_url,
                        "whole_by": "mark" if done_mark else "quiet"}
            except Exception as e:
                logger.warning("chatgpt read of the newest answer failed: %s", e)
                return no(str(e))
            finally:
                try:
                    ctx.close()
                except Exception:
                    pass
    except Exception as e:
        logger.exception("chatgpt read launch failed")
        return no(str(e))
    finally:
        _ask_active.clear()
        _PROFILE_LOCK.release()


def _url_of(page) -> str:
    """The chat's address: for a fresh chat the newly made /c/<id>, for a
    continued chat the one it went to.  The caller keeps it to continue."""
    try:
        return page.url or ""
    except Exception:
        return ""


def _squash(s: str) -> str:
    return " ".join((s or "").split())


def _draft_is_ours(draft: str, prompt: str) -> bool:
    """Whether the message box is empty or holds this message's own leftover.

    A leftover is this message's when it is the message, whole, or at least
    _PROMPT_HEAD_CHARS long and opening exactly as the message does (the box
    redraws what is typed into it, so a long text is compared by its opening).
    Anything else is the person's own draft, which is never deleted: a few
    words that happen to open the message are theirs."""
    draft, whole = _squash(draft), _squash(prompt)
    if not draft:
        return True
    if len(draft) < _PROMPT_HEAD_CHARS:
        return draft == whole
    return whole.startswith(draft[:_PROMPT_HEAD_CHARS])


# Whether the newest answer on the page comes after the newest message of the
# person: true, false, or null when either is missing.
_ORDER_JS = """([userSel, answerSel]) => {
  const users = document.querySelectorAll(userSel), answers = document.querySelectorAll(answerSel);
  if (!users.length || !answers.length) return null;
  const user = users[users.length - 1], answer = answers[answers.length - 1];
  return !!(user.compareDocumentPosition(answer) & Node.DOCUMENT_POSITION_FOLLOWING);
}"""


def _answer_follows(page) -> bool:
    """Whether the newest answer comes after the person's newest message.
    True only when the page shows it; when it cannot be told, it is not."""
    try:
        return page.evaluate(_ORDER_JS, [SEL_USER_MSG, SEL_ASSISTANT_MSG]) is True
    except Exception:
        return False


def _message_appeared(page, old_user: str, prompt: str) -> bool:
    """Whether the chat shows this message as the person's newest: one that
    was not there before the send and opens as the prompt does."""
    try:
        users = page.locator(SEL_USER_MSG)
        if not users.count():
            return False
        newest = _newest_text(users)
        return (newest != old_user
                and _squash(newest).startswith(_squash(prompt)[:_PROMPT_HEAD_CHARS]))
    except Exception:
        return False


def _not_tied(page, prompt: str, done_mark: str) -> str:
    """For a read of a chat: why its newest answer cannot be tied to the
    message asked about, or "" when the page ties it.

    The person's newest message must open with ``prompt`` (when one is
    given), and the newest answer must come after it: an answer above it is
    an earlier message's.  On a page that marks no message as the person's,
    an answer is tied to a message only by its own closing mark, which the
    caller checks: without a mark nothing is read."""
    users = page.locator(SEL_USER_MSG)
    if not users.count():
        if done_mark:
            return ""
        return ("That chat shows no message marked as yours, so its newest answer could "
                "not be tied to a message and was not read.")
    if prompt and not _squash(_newest_text(users)).startswith(
            _squash(prompt)[:_PROMPT_HEAD_CHARS]):
        return ("The newest message in that chat is not the one given, "
                "so its answer is another message's.")
    if not _answer_follows(page):
        return ("The newest message in that chat has no answer yet: the "
                "answer there is an earlier message's.")
    return ""


def _part_is_tied(page, prompt: str, done_mark: str) -> bool:
    """For a read whose answer is not whole: whether what is there may be
    handed over as a part of the answer asked for.

    With ``prompt`` the person's newest message opens as it does (checked by
    _not_tied).  With neither a prompt nor a mark, the chat's newest answer
    is all that was asked for.  With a mark alone, the newest message must
    show the mark: otherwise the answer there may be a later message's, and
    lacking the mark is exactly what that would look like."""
    users = page.locator(SEL_USER_MSG)
    if not users.count():
        return False
    if prompt or not done_mark:
        return True
    return done_mark in _newest_text(users)


def _went_out(page, old_user: str, prompt: str, limit=None) -> bool:
    """After a press of Send that reported a failure: whether the chat comes
    to show the message, watched for _SENT_CHECK_SECONDS (or ``limit``).

    True is all it can establish.  A message still in the message box, or
    gone from it, says nothing about whether it went out (the page may not
    have redrawn), so neither is read as "not sent"."""
    wait = _SENT_CHECK_SECONDS if limit is None else max(0.0, min(_SENT_CHECK_SECONDS, limit))
    deadline = time.monotonic() + wait
    while True:
        if _message_appeared(page, old_user, prompt):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(1.0)


# Sends remembered by their closing mark: which chat each went to and whether
# it went out (addresses and states, never text), so a message whose caller
# stopped waiting can be read again without its chat address, and a mark is
# never used for a second message.  Read and written under one lock.  Kept in
# memory and, so that a restart of the app loses nothing, in _SENDS_FILE.
_sends: dict = {}
_SENDS_LOCK = threading.Lock()
_SENT_STATES = ("no", "yes", "unknown")


def _sends_file():
    """The file sends are kept in across a restart, or None when that is
    switched off (``VIBENODE_CHATGPT_SENDS_FILE`` names another file, or is
    ``0`` for none)."""
    where = os.environ.get("VIBENODE_CHATGPT_SENDS_FILE")
    if where == "0":
        return None
    return Path(where) if where else _SENDS_FILE


class _SendsUnreadable(Exception):
    """The file of sends is there and cannot be read as what this module
    writes.  What it held is then unknown, so nothing may be concluded from
    it: not "this mark was never used", and not "there is nothing to keep"."""


def _read_sends_file() -> dict:
    """What the file holds, leaving out any entry that is not a record.

    No file (or the file switched off) holds nothing.  A file that is there
    and cannot be read, is not JSON, or is not the object this module writes
    raises _SendsUnreadable: reading it as "no record" would let a mark that
    was used be used again."""
    path = _sends_file()
    if path is None:
        return {}
    try:
        text = path.read_text(encoding="utf-8")
    except (FileNotFoundError, NotADirectoryError):
        return {}
    except (OSError, ValueError) as e:
        raise _SendsUnreadable(type(e).__name__) from e
    try:
        data = json.loads(text)
    except ValueError as e:
        raise _SendsUnreadable("it is not what this app writes there") from e
    if not isinstance(data, dict):
        raise _SendsUnreadable("it is not what this app writes there")
    return {mark: {"chat_url": rec["chat_url"], "sent": rec["sent"], "at": rec["at"]}
            for mark, rec in data.items()
            if isinstance(mark, str) and isinstance(rec, dict)
            and isinstance(rec.get("chat_url"), str) and rec.get("sent") in _SENT_STATES
            and isinstance(rec.get("at"), (int, float)) and not isinstance(rec.get("at"), bool)}


def _write_sends_file(record: dict) -> bool:
    """Add ``record`` (one mark's) to the file, keeping the newest _SENDS_KEPT.
    Written to a file beside it and moved into place, so a reader never
    finds half a file.

    True when the record is in the file, or the file is switched off.  False
    (said in the log) when it could not be written, and when the file that
    is there cannot be read: that file is left exactly as it is, never
    written over, because what it holds is the only record of earlier sends."""
    path = _sends_file()
    if path is None:
        return True
    try:
        kept = _read_sends_file()
        for mark in record:
            kept.pop(mark, None)
        kept.update(record)
        newest = sorted(kept.items(), key=lambda item: item[1]["at"])[-_SENDS_KEPT:]
        path.parent.mkdir(parents=True, exist_ok=True)
        beside = path.with_name(path.name + ".part")
        beside.write_text(json.dumps(dict(newest)), encoding="utf-8")
        os.replace(beside, path)
        return True
    except _SendsUnreadable as e:
        logger.warning("chatgpt: the record of sends cannot be read (%s); it was left as it is", e)
    except OSError as e:
        logger.warning("chatgpt: the record of sends could not be written (%s)", e)
    return False


def _sent_record(mark: str):
    """What is on record for the message with this closing mark:
    ``{"chat_url", "sent", "at"}``, or None.  Memory first, then the file.
    Raises _SendsUnreadable when the file must be asked and cannot be read."""
    if not mark:
        return None
    with _SENDS_LOCK:
        found = _sends.get(mark)
        if found is None:
            found = _read_sends_file().get(mark)
            if found is not None:
                _sends[mark] = found
        return dict(found) if found else None


def _remember(mark: str, record: dict) -> None:
    """Keep ``record`` in memory as the newest (the caller holds the lock)."""
    _sends.pop(mark, None)
    _sends[mark] = record
    while len(_sends) > _SENDS_KEPT:
        _sends.pop(next(iter(_sends)), None)


def _reserve_send(mark: str, chat_url: str) -> bool:
    """Before the action that sends: put on record that the message with
    this mark may be on its way ("unknown").  The file comes first.  False
    when it could not be written, and then nothing is remembered either, so
    the caller sends nothing and the mark stays free.

    A send whose record cannot be kept is a send nobody could later tell
    from one that never happened, which is how a message gets sent twice."""
    if not mark:
        return True
    record = {"chat_url": chat_url or "", "sent": "unknown", "at": time.time()}
    with _SENDS_LOCK:
        if not _write_sends_file({mark: record}):
            return False
        _remember(mark, record)
        return True


def _note_send(mark: str, chat_url: str, sent: str) -> None:
    """Put on record where the message with this closing mark stands.  Memory
    always; the file when it can be written (a failure is in the log, and
    the reservation made before the send still stands there)."""
    if not mark:
        return
    record = {"chat_url": chat_url or "", "sent": sent, "at": time.time()}
    with _SENDS_LOCK:
        _remember(mark, record)
        _write_sends_file({mark: record})


def _newest_text(loc) -> str:
    """The text of the last match, or "" when there is none."""
    try:
        return (loc.last.inner_text(timeout=2_000) or "").strip() if loc.count() else ""
    except Exception:
        return ""


def _check_reply(page, old_answer: str, old_user: str, prompt: str, settled: bool,
                 done_mark: str = "", verified: str = ""):
    """Whether the newest answer is this message's, whole.  Returns
    ``(problem, text)``: ``problem`` is "" when it is, else what is wrong.
    ``text`` is this message's answer as far as it got; it is "" whenever the
    answer on the page could not be tied to this message, so another
    message's answer is never handed over, whole or in part.

    The newest answer must differ from the newest one before the send; the
    person's newest message must differ from theirs before the send and open
    with this prompt; the answer must come after that message; and it must
    have finished: no stop button, and settled.  With a closing mark,
    finished means it is the answer ``verified`` (what the wait for the mark
    read twice), unchanged, ending with the mark.

    On a page that shows no message as the person's (the mark for one has
    been renamed), the answer is this message's only by its own closing mark:
    without a mark nothing is read."""
    text = _newest_text(page.locator(SEL_ASSISTANT_MSG))
    if not text or text == old_answer:
        return ("ChatGPT gave no new answer to this message, so nothing was "
                "read. Look at the chat before sending again.", "")
    users = page.locator(SEL_USER_MSG)
    if users.count():
        newest = _newest_text(users)
        if newest == old_user:
            return ("This message never appeared in the chat, so the answer there "
                    "is not this message's.", "")
        head = _squash(prompt)[:_PROMPT_HEAD_CHARS]
        if not _squash(newest).startswith(head):
            return ("The newest message in the chat is not the one just sent, "
                    "so its answer is not this message's.", "")
        if not _answer_follows(page):
            return ("ChatGPT has not answered this message yet: the answer in the "
                    "chat is an earlier message's.", "")
    elif not done_mark or not _has_mark(text, done_mark):
        return ("The chat shows no message marked as yours, so the answer there could "
                "not be tied to this message and was not read. Look at the chat before "
                "sending again.", "")
    else:
        logger.warning("chatgpt: no message marked as the person's; the answer "
                       "is tied to this send by its closing mark only")
    if done_mark:
        if not verified or not _has_mark(text, done_mark):
            return ("ChatGPT's answer does not end with its closing mark, so it is not "
                    "whole. What was there is under 'partial'.", text)
        if text != verified:
            return ("ChatGPT's answer changed after it ended with its closing mark, so it "
                    "was not read as whole. What is there now is under 'partial'.", text)
    if page.locator(SEL_STOP_BUTTON).count() or not settled:
        return ("ChatGPT's answer had not finished when the wait ran out. "
                "What was there is under 'partial'.", text)
    return "", text


def _clear_typed(page, prompt: str) -> bool:
    """Empty the message box of the message this call typed, so a send that
    was refused leaves no draft behind.  The box is read first: it is emptied
    only while it still holds this message, never anything else that came to
    be there.  True when the box is empty afterwards."""
    try:
        box = page.locator(SEL_COMPOSER).last
        typed = _squash(box.inner_text())
        if not typed:
            return True
        if not _draft_is_ours(typed, prompt):
            return False
        box.click()
        page.keyboard.press("ControlOrMeta+a")
        page.keyboard.press("Delete")
        return not _squash(box.inner_text())
    except Exception:
        return False


def _debug_on() -> bool:
    return os.environ.get("VIBENODE_CHATGPT_DEBUG", "1") != "0"


_SIGNIN_FIELDS = ('input[type="password"], input[name="password"], '
                  'input[autocomplete="current-password"], input[autocomplete="one-time-code"], '
                  'input[type="email"], input[name="email"], input[name="username"], '
                  'input[autocomplete="username"], input[autocomplete="email"], input[type="tel"]')
# The same fields as they read in a copy of the page's HTML.
_SIGNIN_HTML = re.compile(
    r"<input\b[^>]*?\b(?:type|name|autocomplete)\s*=\s*[\"']?"
    r"(?:password|current-password|one-time-code|email|username|tel)\b", re.IGNORECASE)
# The kinds of capture this module takes: what went wrong.
_CAPTURE_TAGS = ("ask-error", "ask-incomplete", "cloudflare-blocked", "upload-error",
                 "upload-unconfirmed")
# A capture's file name: its kind, then when.  Only files named this way are
# ever counted or removed in the capture folder: a file of somebody's own that
# merely ends in a date and a time is not one.
_CAPTURE_NAME = re.compile(r"(?:%s)-\d{8}-\d{6}\.(?:png|html)"
                           % "|".join(re.escape(tag) for tag in _CAPTURE_TAGS))


def _maybe_signin_page(page) -> bool:
    """Whether the page could be a sign-in: anything but a chatgpt.com page
    outside its sign-in paths, or any page with a field for an email address,
    a user name, a phone number, a password or a code.
    When it cannot be told, it could be."""
    try:
        parts = urlsplit(page.url or "")
        host = (parts.hostname or "").lower()
        if parts.scheme != "https" or host != "chatgpt.com" or parts.path.startswith("/auth"):
            return True
        return page.locator(_SIGNIN_FIELDS).count() > 0
    except Exception:
        return True


def _prune_debug(now: float | None = None, room: int = 0) -> bool:
    """Remove captures that are, or before the next clearing would be, older
    than _DEBUG_KEEP_DAYS, then the oldest beyond _DEBUG_KEEP_FILES less
    ``room`` (the files about to be written).  Captures are cleared every
    _KEEPER_EVERY_SECONDS while the app runs, so one goes that much before
    its time is up and none is kept past it.

    Only files in the capture folder itself that are named as a capture is
    (``_CAPTURE_NAME``) are counted or removed: any other file there is
    somebody's, whatever its ending, and a link is never followed.  False
    when a capture that had to go could not be removed, or one could not be
    looked at, so the folder may hold more, or older, than it may."""
    now = time.time() if now is None else now
    kept, held = [], True
    try:
        entries = list(_debug_dir().iterdir())
    except FileNotFoundError:
        return True
    except OSError as e:
        logger.warning("chatgpt: the capture folder could not be read (%s)", e)
        return False
    for path in entries:
        if not _CAPTURE_NAME.fullmatch(path.name):
            continue
        try:
            info = path.lstat()                     # a link is looked at, never followed
        except FileNotFoundError:
            continue
        except OSError as e:
            logger.warning("chatgpt: a capture could not be looked at (%s: %s)", path.name, e)
            held = False
            continue
        if not stat.S_ISREG(info.st_mode):
            continue
        age = now - info.st_mtime
        if age > _DEBUG_KEEP_DAYS * 86400 - _KEEPER_EVERY_SECONDS:
            held = _remove(path) and held
        else:
            kept.append((age, path.name, path))
    kept.sort()
    for _, _, path in kept[max(0, _DEBUG_KEEP_FILES - room):]:
        held = _remove(path) and held
    return held


def _remove(path) -> bool:
    """Remove one capture.  False, with a warning, when it is still there."""
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return True
    except OSError as e:
        logger.warning("chatgpt: a capture could not be removed (%s: %s)", path.name, e)
        return False


def keep_captures_pruned(stop, every: float = _KEEPER_EVERY_SECONDS) -> None:
    """Clear old captures for as long as the app runs, whether or not ChatGPT
    is used: once now and then every ``every`` seconds, until ``stop`` (a
    threading.Event) is set.  The web server runs this on a thread of its
    own.  While the app is not running nothing clears them; its next start
    does."""
    while True:
        try:
            _prune_debug()
        except Exception:
            logger.exception("chatgpt: clearing old captures failed")
        if stop.wait(every):
            return


def _dump_debug(page, tag: str) -> None:
    """Save a screenshot + HTML so selectors can be re-discovered after a break.

    Nothing is saved while captures are switched off, of a page that could be
    a sign-in (a capture is a copy of everything on the page), of a kind this
    module does not list (``_CAPTURE_TAGS``: it could never be cleared), or
    while the folder holds captures that had to go and could not be removed.

    The copy is taken into memory first: the page's text, the picture, then
    the page's text once more.  It reaches the disk only when the page stood
    at the same address and showed no sign-in field before the picture and
    after it, and neither copy of its text shows one.  These are looks before
    and after, not one frozen moment: a sign-in that appears and is gone
    again within the taking of the picture is not seen.

    Room for the two files is made before they are written, so the folder
    never holds more than its cap.  Each is a new file of this call's own
    (never written over a file that is there, never through a link, readable
    by its owner only), and when the pair cannot be completed only the files
    this call created are taken out again."""
    if not _debug_on():
        return
    if tag not in _CAPTURE_TAGS:
        logger.warning("chatgpt: no capture for %s (not a kind of capture that is kept)", tag)
        return
    if _maybe_signin_page(page):
        logger.info("chatgpt: no capture for %s (the page could be a sign-in)", tag)
        return
    where = _url_of(page)
    try:
        html = page.content()
        shot = page.screenshot(full_page=True)
        after = page.content()
    except Exception as e:
        logger.info("chatgpt: no capture for %s (the page could not be copied: %s)", tag, e)
        return
    if (_maybe_signin_page(page) or _url_of(page) != where
            or not isinstance(html, str) or _SIGNIN_HTML.search(html)
            or not isinstance(after, str) or _SIGNIN_HTML.search(after)):
        logger.info("chatgpt: no capture for %s (the page changed, or could be a sign-in, "
                    "while it was being copied)", tag)
        return
    if not _prune_debug(room=2):
        logger.warning("chatgpt: no capture for %s (old captures could not be cleared)", tag)
        return
    made = []                                       # the files this call created, and no others
    try:
        _ensure_dirs()
        stamp = time.strftime("%Y%m%d-%H%M%S")
        folder = _debug_dir()
        for name, data in ((f"{tag}-{stamp}.png", shot if isinstance(shot, bytes) else b""),
                           (f"{tag}-{stamp}.html", html.encode("utf-8", errors="replace"))):
            _write_capture(folder / name, data)
            made.append(folder / name)
    except Exception as e:
        logger.warning("chatgpt: the capture for %s could not be written (%s)", tag, e)
        for path in made:
            _remove(path)


def _write_capture(path, data: bytes) -> None:
    """Write one file of a capture as a new file of this call's own.

    The file is created here or not at all: a file already under that name
    (two captures in one second share a name) is left as it is, and a link
    there is never followed, so nothing outside the folder can be written
    through one.  A capture is a copy of everything on the page, so the file
    is readable and writable by its owner only.  A file this call created and
    could not finish is taken out again before the failure is raised."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags | getattr(os, "O_BINARY", 0), 0o600)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
    except BaseException:
        _remove(Path(path))
        raise
