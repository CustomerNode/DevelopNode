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
import queue
import threading
import time
from pathlib import Path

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
SEL_COMPOSER = "#prompt-textarea"
SEL_SEND_BUTTON = 'button[data-testid="send-button"]'
SEL_STOP_BUTTON = 'button[data-testid="stop-button"]'
SEL_ASSISTANT_MSG = 'div[data-message-author-role="assistant"]'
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
# this machine, which a person at another device cannot reach.  For as long as
# that window exists, the login worker serves a picture of it and carries out taps and typing relayed from
# the bridge page.  Playwright's sync objects belong to the worker thread, so
# every action goes through a queue the worker drains.  What is typed is
# passed to the page and nowhere else: never logged, never stored.
_REMOTE_VIEWPORT = {"width": 430, "height": 820}   # a phone-width sign-in page
_REMOTE_WATCH_SECONDS = 6.0     # a viewer counts as watching this long after a view
_REMOTE_SHOT_EVERY = 0.8        # seconds between pictures while watched
_REMOTE_TEXT_MAX = 500
_REMOTE_KEYS = frozenset({"Enter", "Tab", "Backspace", "Escape"})
_login_cmds: "queue.Queue" = queue.Queue()
_login_shot = {"jpeg": None, "at": 0.0, "w": 0, "h": 0}
_login_viewer_at = 0.0


def _login_page(ctx):
    """The page a person is signing in on: the newest open one, because
    "Continue with Google" opens its form as a popup."""
    try:
        pages = [pg for pg in ctx.pages if not pg.is_closed()]
    except Exception:
        return None
    return pages[-1] if pages else None


def _reset_remote() -> None:
    _login_shot.update(jpeg=None, at=0.0, w=0, h=0)
    while True:
        try:
            _login_cmds.get_nowait()
        except queue.Empty:
            return


def _serve_remote(ctx) -> bool:
    """Carry out relayed actions and refresh the picture.  Returns True while
    someone is watching, so the worker polls faster.  Runs in the worker."""
    acted = False
    while True:
        try:
            cmd = _login_cmds.get_nowait()
        except queue.Empty:
            break
        page = _login_page(ctx)
        if page is None:
            continue
        try:
            if cmd[0] == "click":
                page.mouse.click(cmd[1], cmd[2])
            elif cmd[0] == "text":
                page.keyboard.type(cmd[1])
            elif cmd[0] == "key":
                page.keyboard.press(cmd[1])
            acted = True
        except Exception as e:
            # The error's own text can quote what was typed: name its type only.
            logger.warning("chatgpt remote sign-in: %s failed (%s)", cmd[0], type(e).__name__)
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
            jpeg = page.screenshot(type="jpeg", quality=55, timeout=4_000)
            _login_shot.update(jpeg=jpeg, at=time.monotonic(),
                               w=_REMOTE_VIEWPORT["width"], h=_REMOTE_VIEWPORT["height"])
        except Exception:
            pass                    # mid-navigation: the next pass draws it
    return True


def login_view() -> dict:
    """The newest picture of the open login window, for the bridge page.
    Asking for it is what marks a viewer as watching."""
    global _login_viewer_at
    if not _login_active.is_set():
        return {"open": False, "jpeg": None, "w": 0, "h": 0}
    _login_viewer_at = time.monotonic()
    return {"open": True, "jpeg": _login_shot["jpeg"],
            "w": _login_shot["w"], "h": _login_shot["h"]}


def login_input(kind: str, x=0, y=0, text: str = "", key: str = "") -> dict:
    """Queue one tap, some typing or one key for the open login window."""
    if not _login_active.is_set():
        return {"ok": False, "error": "The login window is not open."}
    if kind == "click":
        try:
            x, y = float(x), float(y)
        except (TypeError, ValueError):
            return {"ok": False, "error": "A tap needs a position."}
        if not (0 <= x <= _REMOTE_VIEWPORT["width"] and 0 <= y <= _REMOTE_VIEWPORT["height"]):
            return {"ok": False, "error": "That tap is outside the window."}
        _login_cmds.put(("click", x, y))
    elif kind == "text":
        if not isinstance(text, str) or not text or len(text) > _REMOTE_TEXT_MAX:
            return {"ok": False, "error": "Nothing to type, or too long."}
        _login_cmds.put(("text", text))
    elif kind == "key":
        if key not in _REMOTE_KEYS:
            return {"ok": False, "error": "That key is not available."}
        _login_cmds.put(("key", key))
    else:
        return {"ok": False, "error": "Unknown action."}
    return {"ok": True}


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
def status() -> dict:
    """Check login state by reading the auth cookie (no navigation, headless).

    Returns ``{"ok", "logged_in", "busy", "error"}``.
    """
    if _login_active.is_set():
        return {"ok": True, "logged_in": False, "busy": True, "error": None}
    if not _PROFILE_LOCK.acquire(timeout=10):
        return {"ok": True, "logged_in": False, "busy": True, "error": None}
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            ctx = _launch_context(p, headless=True)
            try:
                return {"ok": True, "logged_in": _has_session_cookie(ctx),
                        "busy": False, "error": None}
            finally:
                ctx.close()
    except Exception as e:
        logger.warning("chatgpt status check failed: %s", e)
        return {"ok": False, "logged_in": False, "busy": False, "error": str(e)}
    finally:
        _PROFILE_LOCK.release()


def open_login() -> dict:
    """Open a visible Chrome window for manual ChatGPT login.

    Returns immediately.  A daemon thread holds the window open until you close
    it yourself (or ``_LOGIN_WAIT_SECONDS`` elapses).  Closing the window flushes
    cookies to the profile.  While open, ``ask``/``status`` report ``busy``.
    """
    if _login_active.is_set():
        return {"ok": True, "message": "Login window is already open."}

    def _worker():
        if not _PROFILE_LOCK.acquire(timeout=5):
            logger.warning("chatgpt login: profile busy, aborting")
            return
        _login_active.set()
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
                    deadline = time.monotonic() + _LOGIN_WAIT_SECONDS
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
                        time.sleep(0.2 if _serve_remote(ctx) else 1.0)
                finally:
                    try:
                        ctx.close()
                    except Exception:
                        pass
        except Exception as e:
            logger.warning("chatgpt login window error: %s", e)
        finally:
            _login_active.clear()
            _reset_remote()
            _PROFILE_LOCK.release()

    threading.Thread(target=_worker, name="chatgpt-login", daemon=True).start()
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
                composer = page.locator(SEL_COMPOSER).first
                composer.click()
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

                before = page.locator(SEL_ASSISTANT_MSG).count()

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
                    if page.locator(SEL_ASSISTANT_MSG).count() > before:
                        break
                    time.sleep(0.5)

                msgs = page.locator(SEL_ASSISTANT_MSG)
                if msgs.count() == 0:
                    raise RuntimeError("No assistant reply found on the page.")
                text = msgs.last.inner_text().strip()
                if not text:
                    raise RuntimeError("Assistant reply was empty.")
                # Capture the resulting chat URL so the caller can persist it
                # and thread the conversation across future calls.  For a fresh
                # chat this is the newly-minted /c/<uuid>; for a resumed chat
                # it's the same URL we navigated to.
                result_url = ""
                try:
                    result_url = page.url or ""
                except Exception:
                    result_url = ""
                return {"ok": True, "result": text, "error": None,
                        "chat_url": result_url}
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
        _PROFILE_LOCK.release()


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
