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
``data/chatgpt-debug/`` to make re-discovering current selectors fast.
"""

import logging
import math
import queue
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from .config import _VIBENODE_DIR

logger = logging.getLogger(__name__)

# --- Paths -----------------------------------------------------------------
_PROFILE_DIR = _VIBENODE_DIR / "data" / "chatgpt-profile"
_DEBUG_DIR = _VIBENODE_DIR / "data" / "chatgpt-debug"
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
# Hidden <input type=file> behind the "+"/attach control and drag-drop zone.
SEL_FILE_INPUT = 'input[type="file"]'
# An attachment chip/thumbnail in the composer once a file is added.
SEL_ATTACHMENT = '[data-testid$="attachment"], .group\\/attachment, div[class*="attachment"]'
# A Cloudflare interstitial is present if any of these match.
SEL_CLOUDFLARE_HINTS = ["text=Verifying", "text=Just a moment", "#challenge-running"]

# --- Limits ----------------------------------------------------------------
MAX_FILES = 20                  # ChatGPT's per-message attachment cap

# --- Timeouts (ms unless noted) --------------------------------------------
_NAV_TIMEOUT = 40_000
_COMPOSER_TIMEOUT = 25_000      # wait for composer after Cloudflare clears
_CF_CLEAR_TIMEOUT = 30          # seconds to let Cloudflare auto-clear (headed)
_GEN_START_TIMEOUT = 20_000     # wait for generation to start (stop btn appears)
_GEN_FINISH_TIMEOUT = 240_000   # wait for generation to finish (stop btn gone)
_UPLOAD_TIMEOUT = 180           # seconds to wait for file upload+processing
_LOGIN_WAIT_SECONDS = 600       # max lifetime of the login window
_LOCK_ACQUIRE_TIMEOUT = 300     # seconds ask() will wait for the profile lock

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


def _wait_until_settled(page, old_answer: str) -> bool:
    """Wait for the newest reply to stop changing; True once it has.

    A reply counts as finished when no stop button shows and its text has
    not changed for _SETTLED_SECONDS.  After _SETTLE_LIMIT_SECONDS it returns
    False, and the caller reports the reply as unfinished."""
    deadline = time.monotonic() + _SETTLE_LIMIT_SECONDS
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


def _ensure_dirs() -> None:
    _PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    _DEBUG_DIR.mkdir(parents=True, exist_ok=True)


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


def _wait_cloudflare_clear(page) -> bool:
    """Poll until the Cloudflare interstitial clears.  Returns True if cleared."""
    deadline = time.monotonic() + _CF_CLEAR_TIMEOUT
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


def _upload_files(page, files: list) -> None:
    """Attach ``files`` to the composer via the hidden <input type=file>, then
    wait until ChatGPT finishes processing them.

    Uses ``set_input_files`` (more reliable than simulating drag-drop).  The
    completion signal is the send button becoming enabled: ChatGPT keeps it
    disabled while attachments are still processing.
    """

    file_input = page.locator(SEL_FILE_INPUT).first
    # The input exists in the DOM but is hidden; set_input_files works anyway.
    file_input.set_input_files(files, timeout=30_000)

    # Wait for each file to register as an attachment chip.
    deadline = time.monotonic() + _UPLOAD_TIMEOUT
    want = len(files)
    while time.monotonic() < deadline:
        try:
            if page.locator(SEL_ATTACHMENT).count() >= want:
                break
        except Exception:
            pass
        time.sleep(1.0)

    # Wait for processing to finish: send button enabled means uploads are done.
    # (We type the prompt before calling this, so empty-composer is not the
    # reason the button would be disabled.)
    while time.monotonic() < deadline:
        try:
            if page.locator(SEL_SEND_BUTTON).first.is_enabled(timeout=1_000):
                break
        except Exception:
            pass
        time.sleep(1.0)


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
        chat_url: str = "") -> dict:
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

    Returns ``{"ok", "result", "error", "chat_url"}``.  ``chat_url`` is the
    conversation's canonical URL after the reply lands, which the caller can
    persist and pass back on the next call to keep the thread going.
    """
    prompt = (prompt or "").strip()
    if not prompt:
        return {"ok": False, "result": None, "error": "Empty prompt.",
                "chat_url": ""}

    files = list(files or [])
    if len(files) > MAX_FILES:
        return {"ok": False, "result": None, "chat_url": "",
                "error": f"Too many files ({len(files)}); ChatGPT allows "
                         f"at most {MAX_FILES} per message."}
    missing = [f for f in files if not Path(f).is_file()]
    if missing:
        return {"ok": False, "result": None, "chat_url": "",
                "error": "File(s) not found: " + ", ".join(missing)}

    # Validate chat_url up front so we fail cleanly before launching Chrome.
    target_url = CHATGPT_URL
    if chat_url:
        if not _is_chatgpt_url(chat_url):
            return {"ok": False, "result": None, "chat_url": "",
                    "error": f"chat_url must be an https://chatgpt.com URL; "
                             f"got: {chat_url}"}
        target_url = chat_url

    if _login_active.is_set():
        return {"ok": False, "result": None, "chat_url": "",
                "error": "A login window is open — finish logging in first."}
    if not _PROFILE_LOCK.acquire(timeout=_LOCK_ACQUIRE_TIMEOUT):
        return {"ok": False, "result": None, "chat_url": "",
                "error": "ChatGPT browser is busy with another request."}
    if _login_active.is_set():          # a sign-in window took it meanwhile
        _PROFILE_LOCK.release()
        return {"ok": False, "result": None, "chat_url": "",
                "error": "A login window is open — finish logging in first."}
    _ask_active.set()
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            # Headed always: Cloudflare blocks headless regardless of channel.
            ctx = _launch_context(p, headless=False)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            try:
                if not _has_session_cookie(ctx):
                    return {"ok": False, "result": None, "chat_url": "",
                            "error": "Not logged in to ChatGPT. Click "
                                     "'Log in to ChatGPT' first."}

                page.goto(target_url, timeout=_NAV_TIMEOUT,
                          wait_until="domcontentloaded")
                if not _wait_cloudflare_clear(page):
                    _dump_debug(page, "cloudflare-blocked")
                    return {"ok": False, "result": None, "chat_url": "",
                            "error": "Cloudflare blocked the request. Try again, "
                                     "or re-run the login to refresh clearance."}

                page.wait_for_selector(SEL_COMPOSER, timeout=_COMPOSER_TIMEOUT)

                # Type the prompt.  insert_text avoids accidental newline-sends
                # and is far faster than per-key typing.
                composer = page.locator(SEL_COMPOSER).last
                composer.click()
                # ChatGPT keeps an unsent draft.  This message's own leftover
                # from a send that did not go out is emptied, or it would go
                # out twice; anything else is the person's own draft, which is
                # never deleted, so nothing is sent.
                draft = composer.inner_text()
                if not _draft_is_ours(draft, prompt):
                    return {"ok": False, "result": None, "chat_url": _url_of(page),
                            "error": "The chat's message box holds a draft of yours, so "
                                     "nothing was sent: send or clear it in ChatGPT first."}
                if _squash(draft):
                    page.keyboard.press("ControlOrMeta+a")
                    page.keyboard.press("Delete")
                page.keyboard.insert_text(prompt)

                # Attach files (after typing, so send-enabled is a pure
                # upload-done signal) and wait for processing to complete.
                if files:
                    try:
                        _upload_files(page, files)
                    except Exception as e:
                        _dump_debug(page, "upload-error")
                        return {"ok": False, "result": None, "chat_url": "",
                                "error": f"File upload failed: {e}"}

                # Read before sending: an answer only counts as this message's
                # if it differs from the newest answer already in the chat.
                # (Counting answers does not work: a long chat keeps only its
                # latest turns on the page, so the count stops growing.)
                old_answer = _newest_text(page.locator(SEL_ASSISTANT_MSG))
                old_user = _newest_text(page.locator(SEL_USER_MSG))

                try:
                    page.locator(SEL_SEND_BUTTON).first.click(timeout=5_000)
                except Exception:
                    page.keyboard.press("Enter")

                # Track generation via the stop button (appears, then disappears).
                try:
                    page.wait_for_selector(SEL_STOP_BUTTON, timeout=_GEN_START_TIMEOUT)
                    page.wait_for_selector(SEL_STOP_BUTTON, state="hidden",
                                           timeout=_GEN_FINISH_TIMEOUT)
                except Exception:
                    pass

                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    if _newest_text(page.locator(SEL_ASSISTANT_MSG)) not in ("", old_answer):
                        break
                    time.sleep(0.5)

                # The stop button is how the end of a reply is noticed, and its
                # name has changed before.  So the reply is also read only once
                # it has stopped growing for _SETTLED_SECONDS: a renamed button
                # then costs a short wait, never half an answer.
                settled = _wait_until_settled(page, old_answer)
                problem, text = _check_reply(page, old_answer, old_user, prompt, settled)
                if problem:
                    _dump_debug(page, "ask-incomplete")
                    return {"ok": False, "result": None, "partial": text or None,
                            "chat_url": _url_of(page), "error": problem}
                # Capture the resulting chat URL so the caller can persist it
                # and thread the conversation across future calls.  For a fresh
                # chat this is the newly-minted /c/<uuid>; for a resumed chat
                # it's the same URL we navigated to.
                return {"ok": True, "result": text, "error": None,
                        "chat_url": _url_of(page)}
            except Exception as e:
                _dump_debug(page, "ask-error")
                logger.warning("chatgpt ask failed: %s", e)
                return {"ok": False, "result": None, "chat_url": "",
                        "error": str(e)}
            finally:
                try:
                    ctx.close()
                except Exception:
                    pass
    except Exception as e:
        logger.exception("chatgpt ask launch failed")
        return {"ok": False, "result": None, "chat_url": "", "error": str(e)}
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

    Anything else is the person's own draft, which is never deleted."""
    draft = _squash(draft)
    if not draft:
        return True
    return _squash(prompt).startswith(draft[:_PROMPT_HEAD_CHARS])


def _newest_text(loc) -> str:
    """The text of the last match, or "" when there is none."""
    try:
        return (loc.last.inner_text(timeout=2_000) or "").strip() if loc.count() else ""
    except Exception:
        return ""


def _check_reply(page, old_answer: str, old_user: str, prompt: str, settled: bool):
    """Whether the newest answer is this message's, whole.  Returns
    ``(problem, text)``: ``problem`` is "" when it is, else what is wrong,
    with whatever text is there.

    The newest answer must differ from the newest one before the send; the
    person's newest message must differ from theirs before the send and open
    with this prompt; and the answer must have finished: no stop button, and
    settled."""
    text = _newest_text(page.locator(SEL_ASSISTANT_MSG))
    if not text or text == old_answer:
        return ("ChatGPT gave no new answer to this message, so nothing was "
                "read. Look at the chat before sending again.", "")
    users = page.locator(SEL_USER_MSG)
    if users.count():
        newest = _newest_text(users)
        if newest == old_user:
            return ("This message never appeared in the chat, so the answer there "
                    "is not this message's.", text)
        head = _squash(prompt)[:_PROMPT_HEAD_CHARS]
        if not _squash(newest).startswith(head):
            return ("The newest message in the chat is not the one just sent, "
                    "so its answer is not this message's.", text)
    else:
        logger.warning("chatgpt: no message marked as the person's; the answer "
                       "is tied to this send by its being new only")
    if page.locator(SEL_STOP_BUTTON).count() or not settled:
        return ("ChatGPT's answer had not finished when the wait ran out. "
                "What was there is under 'partial'.", text)
    if not text:
        return ("ChatGPT's answer was empty.", "")
    return "", text


def _dump_debug(page, tag: str) -> None:
    """Save a screenshot + HTML so selectors can be re-discovered after a break."""
    try:
        _ensure_dirs()
        stamp = time.strftime("%Y%m%d-%H%M%S")
        page.screenshot(path=str(_DEBUG_DIR / f"{tag}-{stamp}.png"), full_page=True)
        (_DEBUG_DIR / f"{tag}-{stamp}.html").write_text(
            page.content(), encoding="utf-8", errors="replace")
    except Exception:
        pass
