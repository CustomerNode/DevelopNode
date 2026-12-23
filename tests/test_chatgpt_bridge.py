"""Safe-failure tests for app.chatgpt_bridge.

The browser automation itself can't be unit-tested without launching real
Chrome (Cloudflare blocks headless), and we deliberately do NOT attempt it
here.  What we CAN pin — and what the hardening goal "the browser bridge
must fail safely" demands — is the contract that every public entry point
returns a structured ``{"ok": False, "error": ...}`` dict instead of raising,
and that all input validation / busy-state guards fire BEFORE any Playwright
call is made.

Every test below stops at a guard that runs before ``sync_playwright`` is
imported, so none of them touch a browser.  The pure helpers
(``_has_session_cookie``, ``_cloudflare_present``, ``_wait_cloudflare_clear``)
are exercised with fake page/context objects.
"""

import threading
import types

import pytest

from web import chatgpt_bridge as cg


# ---------------------------------------------------------------------------
# Global-state isolation
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _fresh_module_state(monkeypatch):
    """Give every test a clean profile lock and a cleared login flag.

    ``_PROFILE_LOCK`` and ``_login_active`` are module globals shared across
    the whole process.  A test that leaves either set would corrupt the next
    one, so we swap in fresh instances per test (monkeypatch restores them).
    """
    monkeypatch.setattr(cg, "_PROFILE_LOCK", threading.Lock())
    monkeypatch.setattr(cg, "_login_active", threading.Event())
    monkeypatch.setattr(cg, "_status_cache", {"at": 0.0, "value": None})
    monkeypatch.setattr(cg, "_current_view", 0)
    yield


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------

class FakeLocator:
    def __init__(self, count=0):
        self._count = count

    def count(self):
        return self._count


class FakePage:
    """Minimal page stub for the Cloudflare helpers."""

    def __init__(self, url="https://chatgpt.com/", hint_counts=None):
        self.url = url
        # Map selector → count for locator() lookups.
        self._hits = hint_counts or {}

    def locator(self, sel):
        return FakeLocator(self._hits.get(sel, 0))


class FakeContext:
    """Stub for a Playwright browser context — only cookies() is used."""

    def __init__(self, cookies=None, raises=False):
        self._cookies = cookies or []
        self._raises = raises

    def cookies(self, url):
        if self._raises:
            raise RuntimeError("cookie read boom")
        return self._cookies


# ---------------------------------------------------------------------------
# ask() — input validation (all return safe dicts, no browser)
# ---------------------------------------------------------------------------

class TestAskValidation:

    def test_empty_prompt(self):
        r = cg.ask("")
        # ask() always returns chat_url ("" when no conversation was used) and
        # says whether the message was sent, so a caller never sends twice.
        assert r == {"ok": False, "result": None, "error": "Empty prompt.",
                     "chat_url": "", "sent": "no"}

    def test_whitespace_prompt(self):
        r = cg.ask("   \n\t ")
        assert r["ok"] is False
        assert r["error"] == "Empty prompt."

    def test_too_many_files(self):
        files = [f"/no/such/f{i}.txt" for i in range(cg.MAX_FILES + 1)]
        r = cg.ask("hello", files=files)
        assert r["ok"] is False
        assert "Too many files" in r["error"]
        # The count guard must fire before the existence check.
        assert str(cg.MAX_FILES) in r["error"]

    def test_missing_files(self):
        r = cg.ask("hello", files=["/definitely/not/here.txt"])
        assert r["ok"] is False
        assert "not found" in r["error"]
        assert "here.txt" in r["error"]

    def test_existing_file_passes_validation_then_blocks_on_login(self, tmp_path):
        # A real file clears the existence guard; with a login window flagged
        # open, ask must refuse BEFORE launching a browser.
        f = tmp_path / "real.txt"
        f.write_text("data", encoding="utf-8")
        cg._login_active.set()
        r = cg.ask("hello", files=[str(f)])
        assert r["ok"] is False
        assert "login" in r["error"].lower()


class TestAskBusyGuards:

    def test_login_active_blocks(self):
        cg._login_active.set()
        r = cg.ask("hello")
        assert r["ok"] is False
        assert "login" in r["error"].lower()

    def test_profile_busy_returns_safe_dict(self, monkeypatch):
        # Hold the lock and shrink the acquire timeout so ask() reports busy
        # quickly instead of blocking for the full 300s.
        monkeypatch.setattr(cg, "_LOCK_ACQUIRE_TIMEOUT", 0.05)
        acquired = cg._PROFILE_LOCK.acquire()
        assert acquired
        try:
            r = cg.ask("hello")
        finally:
            cg._PROFILE_LOCK.release()
        assert r["ok"] is False
        assert "busy" in r["error"].lower()


# ---------------------------------------------------------------------------
# status() — busy reporting without a browser
# ---------------------------------------------------------------------------

class TestStatus:

    def test_login_active_reports_busy(self):
        cg._login_active.set()
        r = cg.status()
        assert r == {"ok": True, "logged_in": False, "busy": True,
                     "state": "login_open", "error": None}

    def test_profile_locked_reports_busy(self, monkeypatch):
        # A fake lock that refuses acquisition exercises the lock-contention
        # branch without the real 10s wait or a Playwright launch.
        class Locked:
            def acquire(self, timeout=0):
                return False

            def release(self):
                pass

        monkeypatch.setattr(cg, "_PROFILE_LOCK", Locked())
        r = cg.status()
        assert r["ok"] is True
        assert r["busy"] is True
        assert r["logged_in"] is False
        assert r["state"] == "busy"

    def test_a_message_being_sent_is_told_apart_from_a_sign_in(self, monkeypatch):
        # Busy has several causes; the page must not read "sending" as
        # "not signed in".
        class Locked:
            def acquire(self, timeout=0):
                return False

            def release(self):
                pass

        monkeypatch.setattr(cg, "_PROFILE_LOCK", Locked())
        monkeypatch.setattr(cg, "_ask_active", threading.Event())
        cg._ask_active.set()
        assert cg.status()["state"] == "asking"


# ---------------------------------------------------------------------------
# open_login() — idempotent when already open
# ---------------------------------------------------------------------------

class TestOpenLogin:

    def test_returns_message_when_already_open(self):
        cg._login_active.set()
        r = cg.open_login()
        assert r["ok"] is True
        assert "already open" in r["message"].lower()

    def test_a_busy_browser_opens_no_window_and_says_so(self, monkeypatch):
        # The profile is taken before the window counts as open, in one step,
        # so a send in progress is never shown as a sign-in.
        started = []
        monkeypatch.setattr(cg.threading, "Thread", lambda **kw: started.append(kw))

        class Locked:
            def acquire(self, timeout=0):
                return False

            def release(self):
                pass

        monkeypatch.setattr(cg, "_PROFILE_LOCK", Locked())
        r = cg.open_login()
        assert r["ok"] is False and "busy" in r["message"].lower()
        assert started == [] and not cg._login_active.is_set()

    def test_two_requests_at_once_open_one_window(self, monkeypatch):
        started = []

        class FakeThread:
            def __init__(self, **kw):
                started.append(kw)

            def start(self):
                pass

        real_thread = threading.Thread
        monkeypatch.setattr(cg.threading, "Thread", FakeThread)
        results = []
        threads = [real_thread(target=lambda: results.append(cg.open_login())) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert len(started) == 1, "exactly one sign-in window"
        assert sum("already open" in r["message"].lower() for r in results) == 7
        assert cg._login_active.is_set() and cg._login["id"]
        cg._login.update(id="", queue=None, deadline=0.0)
        cg._PROFILE_LOCK.release()


# ---------------------------------------------------------------------------
# _check_reply: an answer counts only if it is this message's, whole
# ---------------------------------------------------------------------------

class _Msgs:
    def __init__(self, texts):
        self.texts = texts

    def count(self):
        return len(self.texts)

    @property
    def last(self):
        return types.SimpleNamespace(inner_text=lambda **kw: self.texts[-1])


class ReplyPage:
    def __init__(self, answers, users, stop=False, answer_last=True):
        self.answers, self.users, self.stop = answers, users, stop
        self.answer_last = answer_last      # the newest answer stands after the newest message

    def evaluate(self, js, arg=None):
        assert js == cg._ORDER_JS, "the only thing these checks ask the page"
        return self.answer_last if (self.users and self.answers) else None

    def locator(self, sel):
        if sel == cg.SEL_ASSISTANT_MSG:
            return _Msgs(self.answers)
        if sel == cg.SEL_USER_MSG:
            return _Msgs(self.users)
        if sel == cg.SEL_STOP_BUTTON:
            return FakeLocator(1 if self.stop else 0)
        return FakeLocator(0)


PROMPT = "Review this change to the made-up widget sorter and say where it fails.\n\nMore text."


class TestCheckReply:

    def test_a_new_finished_answer_to_this_message_is_read(self):
        page = ReplyPage(["old answer", "new answer"], ["old ask", PROMPT])
        assert cg._check_reply(page, "old answer", "old ask", PROMPT, True) == ("", "new answer")

    def test_a_long_chat_showing_only_its_latest_turns_still_reads_the_answer(self):
        # ChatGPT keeps only the latest turns on the page: after the send the
        # count of answers is unchanged, but the newest one is new
        page = ReplyPage(["round two answer", "round three answer"],
                         ["round two ask", PROMPT])
        before = ReplyPage(["round one answer", "round two answer"],
                           ["round one ask", "round two ask"])
        assert len(page.answers) == len(before.answers)
        assert cg._check_reply(page, "round two answer", "round two ask",
                               PROMPT, True) == ("", "round three answer")

    def test_no_new_answer_means_the_old_one_is_never_returned(self):
        # An existing chat already holds an answer: without a new one the
        # bridge must not hand the old one back as this message's.
        page = ReplyPage(["the previous answer"], ["old ask", PROMPT])
        problem, text = cg._check_reply(page, "the previous answer", "old ask", PROMPT, True)
        assert "no new answer" in problem and text == ""

    def test_a_message_that_never_appeared_has_no_answer(self):
        # the chat's newest message is still the one from before the send
        page = ReplyPage(["old", "new"], ["old ask"])
        problem, _ = cg._check_reply(page, "old", "old ask", PROMPT, True)
        assert "never appeared" in problem

    def test_the_new_message_mark_is_recognised(self):
        assert "data-user-message-bubble" in cg.SEL_USER_MSG

    def test_the_message_box_is_never_a_code_box_in_an_answer(self):
        assert ':not([aria-label="Edit code"])' in cg.SEL_COMPOSER

    def test_the_new_send_button_is_recognised_but_never_the_stop_button(self):
        # the composer's main button reads Send, or Stop while an answer is written
        assert 'button[data-composer-primary-action][aria-label="Send"]' in cg.SEL_SEND_BUTTON
        assert "Stop" not in cg.SEL_SEND_BUTTON

    def test_an_answer_under_someone_elses_newest_message_is_refused(self):
        page = ReplyPage(["old", "new"], ["a different message entirely"])
        problem, _ = cg._check_reply(page, "old", "old ask", PROMPT, True)
        assert "not the one just sent" in problem

    def test_a_reply_still_being_written_is_reported_unfinished(self):
        page = ReplyPage(["old", "half of an ans"], [PROMPT], stop=True)
        problem, text = cg._check_reply(page, "old", "old ask", PROMPT, True)
        assert "had not finished" in problem and text == "half of an ans"

    def test_a_settle_wait_that_ran_out_is_not_silent(self):
        page = ReplyPage(["old", "still growing"], [PROMPT])
        problem, text = cg._check_reply(page, "old", "old ask", PROMPT, False)
        assert "had not finished" in problem and text == "still growing"

    def test_a_long_message_shown_folded_still_matches_by_its_opening(self):
        shown = PROMPT[:80].replace(" ", "\n  ") + " … Show more"
        page = ReplyPage(["old", "new"], [shown])
        assert cg._check_reply(page, "old", "old ask", PROMPT, True) == ("", "new")

    def test_an_answer_standing_above_the_message_is_an_earlier_messages(self):
        # the newest answer changed (it was redrawn), but it stands before the
        # message just sent: this message has no answer yet
        page = ReplyPage(["old, redrawn"], ["old ask", PROMPT], answer_last=False)
        problem, text = cg._check_reply(page, "old", "old ask", PROMPT, True)
        assert "has not answered this message yet" in problem and text == ""

    def test_nothing_of_another_messages_answer_is_handed_over(self):
        for page, old_user in ((ReplyPage(["old", "new"], ["old ask"]), "old ask"),
                               (ReplyPage(["old", "new"], ["a different message entirely"]), "old ask")):
            assert cg._check_reply(page, "old", old_user, PROMPT, True)[1] == ""

    def test_a_page_that_marks_no_message_as_the_persons_is_read_only_by_a_closing_mark(self):
        mark = "DONE-7c1e22"
        plain = ReplyPage(["old", "new"], [])
        problem, text = cg._check_reply(plain, "old", "", PROMPT, True)
        assert "could not be tied to this message" in problem and text == ""
        ended = "new\n" + mark
        marked = ReplyPage(["old", ended], [])
        assert cg._check_reply(marked, "old", "", PROMPT, True, mark, ended) == ("", ended)
        problem, text = cg._check_reply(ReplyPage(["old", "new, no mark"], []), "old", "", PROMPT, True, mark, "")
        assert "could not be tied to this message" in problem and text == ""



# ---------------------------------------------------------------------------
# _has_session_cookie
# ---------------------------------------------------------------------------

class TestSessionCookie:

    def test_detects_session_token(self):
        ctx = FakeContext(cookies=[{"name": "__Secure-next-auth.session-token"}])
        assert cg._has_session_cookie(ctx) is True

    def test_absent_when_no_auth_cookie(self):
        ctx = FakeContext(cookies=[{"name": "cf_clearance"}])
        assert cg._has_session_cookie(ctx) is False

    def test_empty_cookies(self):
        assert cg._has_session_cookie(FakeContext(cookies=[])) is False

    def test_cookie_read_error_is_safe(self):
        # A throwing context must not propagate — treated as logged out.
        assert cg._has_session_cookie(FakeContext(raises=True)) is False


# ---------------------------------------------------------------------------
# _cloudflare_present
# ---------------------------------------------------------------------------

class TestCloudflarePresent:

    def test_detected_via_challenge_url(self):
        page = FakePage(url="https://chatgpt.com/?__cf_chl_tk=abc")
        assert cg._cloudflare_present(page) is True

    def test_detected_via_hint_selector(self):
        # First hint selector matches one element.
        page = FakePage(hint_counts={cg.SEL_CLOUDFLARE_HINTS[0]: 1})
        assert cg._cloudflare_present(page) is True

    def test_absent_when_clean(self):
        page = FakePage(url="https://chatgpt.com/")
        assert cg._cloudflare_present(page) is False


# ---------------------------------------------------------------------------
# _wait_cloudflare_clear
# ---------------------------------------------------------------------------

class TestWaitCloudflareClear:

    def test_returns_true_when_already_clear(self):
        page = FakePage(url="https://chatgpt.com/")
        assert cg._wait_cloudflare_clear(page) is True

    def test_returns_false_when_blocked(self, monkeypatch):
        # Zero the clear-timeout so the poll loop exits immediately on a page
        # that never clears — no real waiting.
        monkeypatch.setattr(cg, "_CF_CLEAR_TIMEOUT", 0)
        page = FakePage(url="https://chatgpt.com/?__cf_chl_tk=stuck")
        assert cg._wait_cloudflare_clear(page) is False


class TestDraftInTheMessageBox:

    def test_an_empty_box_is_fine(self):
        assert cg._draft_is_ours("", PROMPT)
        assert cg._draft_is_ours("  \n ", PROMPT)

    def test_this_messages_own_leftover_is_cleared(self):
        assert cg._draft_is_ours(PROMPT.replace(" ", "\n"), PROMPT)

    def test_the_persons_own_draft_is_never_overwritten(self):
        assert not cg._draft_is_ours("Notes for the made-up garden planner, half written", PROMPT)
