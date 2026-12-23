"""The ChatGPT bridge sends a message only as asked, and reads an answer only whole.

Four things are held here, each against the real bridge code:

* **A file that did not attach stops the send.**  The message box must newly
  show every file's name, with the send button ready and no upload failure on
  it, or nothing is sent.  Checked with a faked page for the whole send, and
  in headless Chromium against a page built like the real message box (four
  upload fields, an attachments area, a name drawn in two parts).
* **A closing mark says an answer is whole.**  With one, an answer is read
  the moment its last line carries the mark, and one that ends without it is
  reported as not whole.
* **The newest answer can be read again** without typing, clicking or sending.
* **Captures expire** after a week, are capped, are never taken of a page that
  could be a sign-in, and can be switched off.

No real browser profile is opened and nothing reaches the network.
"""

from __future__ import annotations

import os
import sys
import threading
import types

import pytest

from tests._browser import shared_browser_scope
from web import chatgpt_bridge as cg

PROMPT = "Check the made-up parcel sorter in notes.txt and say where it fails. End with DONE-4f2a9c."
MARK = "DONE-4f2a9c"
CHAT = "https://chatgpt.com/c/11111111-2222-3333-4444-555555555555"


# ── Fakes ────────────────────────────────────────────────────────────────

class FakeTime:
    """The bridge's clock: a sleep moves it on and lets the page change."""

    def __init__(self):
        import time as real
        self.t, self.on_sleep, self.started = 1000.0, [], real.time()

    def monotonic(self):
        return self.t

    def time(self):
        # files written during a test carry the real time: stay beside it
        return self.started + (self.t - 1000.0)

    def sleep(self, seconds):
        self.t += seconds
        for hook in self.on_sleep:
            hook()

    def strftime(self, fmt):
        return "20260101-0000%02d" % (int(self.t) % 60)


class Loc:
    def __init__(self, items):
        self.items = list(items)

    def count(self):
        return len(self.items)

    @property
    def last(self):
        return self.items[-1]

    @property
    def first(self):
        return self.items[0]


class Text:
    def __init__(self, text):
        self.text = text

    def inner_text(self, **kw):
        return self.text


class ChatPage:
    """A chat page as the bridge uses it.  ``did`` records every action, in
    order, so a test can say what was and was not done to the page."""

    def __init__(self, answers=(), users=(), fields=("any",), draft=""):
        self.url = CHAT
        self.answers, self.users = list(answers), list(users)
        self.fields = fields            # which upload fields the page has
        self.draft = draft
        self.shown = ""                 # what the attachments area shows
        self.attach = lambda files: " ".join(os.path.basename(f) for f in files)
        self.send_ready = True
        self.busy = False
        self.reply = "It fails on parcels wider than the belt."
        self.did = []
        self.keyboard = types.SimpleNamespace(press=self._press, insert_text=self._type)

    # what the bridge calls
    def goto(self, url, **kw):
        self.did.append(("goto", url))

    def wait_for_selector(self, sel, **kw):
        if sel == cg.SEL_STOP_BUTTON:
            raise TimeoutError("no stop button on this page")

    def evaluate(self, js, arg=None):
        return {"text": self.shown, "area": True}

    def locator(self, sel):
        if sel == cg.SEL_COMPOSER:
            return Loc([types.SimpleNamespace(click=lambda: self.did.append("click-box"),
                                              inner_text=lambda **kw: self.draft)])
        if sel == cg.SEL_ASSISTANT_MSG:
            return Loc([Text(t) for t in self.answers])
        if sel == cg.SEL_USER_MSG:
            return Loc([Text(t) for t in self.users])
        if sel == cg.SEL_STOP_BUTTON:
            return Loc([1] if self.busy else [])
        if sel == cg.SEL_SEND_BUTTON:
            return Loc([types.SimpleNamespace(is_enabled=lambda **kw: self.send_ready,
                                              click=lambda **kw: self._send("send-button"))])
        if sel in cg.SEL_FILE_INPUTS:
            kind = {cg.SEL_FILE_INPUTS[0]: "any", cg.SEL_FILE_INPUTS[1]: "any-single",
                    cg.SEL_FILE_INPUTS[2]: "photos", cg.SEL_FILE_INPUTS[3]: "camera"}[sel]
            if kind in self.fields or (kind == "camera" and self.fields):
                return Loc([types.SimpleNamespace(
                    set_input_files=lambda files, **kw: self._files(kind, files))])
        return Loc([])

    def screenshot(self, path="", **kw):
        with open(path, "wb") as fh:
            fh.write(b"png")

    def content(self):
        return "<html>the chat</html>"

    # what the page does
    def _files(self, kind, files):
        self.did.append(("files", kind, [os.path.basename(f) for f in files]))
        self.shown = self.attach(files)

    def _press(self, key):
        self.did.append("key:" + key)
        if key == "Delete":
            self.draft = ""
        if key == "Enter":
            self._send("enter")

    def _type(self, text):
        self.did.append("type")
        self.draft = text

    def _send(self, how):
        self.did.append(how)
        self.users.append(self.draft)
        self.answers.append(self.reply)
        self.draft, self.shown = "", ""

    @property
    def sent(self):
        return "send-button" in self.did or "enter" in self.did


class Ctx:
    def __init__(self, page, signed_in=True):
        self.pages, self.signed_in, self.closed = [page], signed_in, False

    def cookies(self, url):
        return [{"name": "__Secure-next-auth.session-token"}] if self.signed_in else []

    def new_page(self):
        return self.pages[0]

    def close(self):
        self.closed = True


@pytest.fixture
def clock(monkeypatch):
    fake = FakeTime()
    monkeypatch.setattr(cg, "time", fake)
    return fake


@pytest.fixture
def bridge(monkeypatch, tmp_path, clock):
    """The bridge with its browser faked: ``bridge.open(page)`` makes ``page``
    the one the next call drives."""
    monkeypatch.setattr(cg, "_PROFILE_LOCK", threading.Lock())
    monkeypatch.setattr(cg, "_login_active", threading.Event())
    monkeypatch.setattr(cg, "_ask_active", threading.Event())
    monkeypatch.setenv("VIBENODE_CHATGPT_DEBUG_DIR", str(tmp_path / "captures"))
    monkeypatch.setenv("VIBENODE_CHATGPT_DEBUG", "1")

    class _PW:
        def __enter__(self):
            return "fake-playwright"

        def __exit__(self, *a):
            return False

    fake_sync = types.ModuleType("playwright.sync_api")
    fake_sync.sync_playwright = lambda: _PW()
    fake_pkg = types.ModuleType("playwright")
    fake_pkg.sync_api = fake_sync
    monkeypatch.setitem(sys.modules, "playwright", fake_pkg)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake_sync)

    state = types.SimpleNamespace(ctx=None, launches=0, captures=tmp_path / "captures")

    def launch(p, headless):
        state.launches += 1
        assert state.ctx is not None, "the test opened no page"
        return state.ctx

    monkeypatch.setattr(cg, "_launch_context", launch)
    state.open = lambda page, signed_in=True: setattr(state, "ctx", Ctx(page, signed_in))
    return state


@pytest.fixture
def notes(tmp_path):
    f = tmp_path / "notes.txt"
    f.write_text("made-up notes about a parcel sorter\n")
    return str(f)


# ── A file that did not attach stops the send ────────────────────────────

def test_a_message_with_its_file_attached_is_sent(bridge, notes):
    page = ChatPage()
    bridge.open(page)
    got = cg.ask(PROMPT, files=[notes])
    assert got["ok"] and got["result"] == page.reply, got
    assert ("files", "any", ["notes.txt"]) in page.did
    assert page.did.index(("files", "any", ["notes.txt"])) < page.did.index("send-button")


def test_a_file_the_message_box_never_shows_means_nothing_is_sent(bridge, notes):
    page = ChatPage()
    page.attach = lambda files: ""                      # the page took the file and showed nothing
    bridge.open(page)
    got = cg.ask(PROMPT, files=[notes])
    assert not got["ok"] and got["result"] is None
    assert "notes.txt" in got["error"] and got["error"].endswith("Nothing was sent.")
    assert not page.sent, page.did
    assert page.draft == "", "the message typed for the refused send is not left as a draft"
    assert sorted(p.suffix for p in bridge.captures.iterdir()) == [".html", ".png"], "one capture to work from"


def test_another_file_s_name_does_not_stand_in(bridge, notes):
    page = ChatPage()
    page.attach = lambda files: "notes-old.txt.bak summary.txt"
    bridge.open(page)
    got = cg.ask(PROMPT, files=[notes])
    assert not got["ok"] and "notes.txt" in got["error"] and not page.sent


def test_one_file_of_two_missing_stops_the_send_and_is_named(bridge, notes, tmp_path):
    other = tmp_path / "belt-sizes.csv"
    other.write_text("width\n40\n")
    page = ChatPage()
    page.attach = lambda files: "notes.txt"
    bridge.open(page)
    got = cg.ask(PROMPT, files=[notes, str(other)])
    assert not got["ok"] and not page.sent
    assert "belt-sizes.csv" in got["error"] and "notes.txt as attached" not in got["error"]


def test_a_name_already_on_the_page_before_the_upload_does_not_count(bridge, notes):
    page = ChatPage()
    page.shown = "notes.txt"                             # left there by something earlier
    page.attach = lambda files: "notes.txt"              # ...and the upload adds nothing new
    bridge.open(page)
    got = cg.ask(PROMPT, files=[notes])
    assert not got["ok"] and not page.sent


def test_a_file_still_being_taken_in_when_the_wait_runs_out_stops_the_send(bridge, notes):
    page = ChatPage()
    page.send_ready = False
    bridge.open(page)
    got = cg.ask(PROMPT, files=[notes])
    assert not got["ok"] and "still taking in the files" in got["error"] and not page.sent


def test_an_upload_the_page_reports_as_failed_stops_the_send(bridge, notes):
    page = ChatPage()
    page.attach = lambda files: "notes.txt Upload failed"
    bridge.open(page)
    got = cg.ask(PROMPT, files=[notes])
    assert not got["ok"] and "problem with an attached file" in got["error"] and not page.sent


def test_a_file_whose_own_name_holds_a_failure_word_still_attaches(bridge, tmp_path):
    f = tmp_path / "error-log.txt"
    f.write_text("made-up log\n")
    page = ChatPage()
    bridge.open(page)
    got = cg.ask(PROMPT, files=[str(f)])
    assert got["ok"], got


def test_a_file_shown_for_a_moment_and_then_dropped_stops_the_send(bridge, notes, clock):
    page = ChatPage()
    bridge.open(page)
    clock.on_sleep.append(lambda: setattr(page, "shown", ""))     # the page drops it after one look
    got = cg.ask(PROMPT, files=[notes])
    assert not got["ok"] and not page.sent


def test_the_field_for_any_kind_of_file_is_used_not_the_camera(bridge, notes):
    page = ChatPage(fields=("camera", "photos", "any"))
    bridge.open(page)
    assert cg.ask(PROMPT, files=[notes])["ok"]
    assert [d for d in page.did if isinstance(d, tuple) and d[0] == "files"] == [("files", "any", ["notes.txt"])]


def test_two_files_with_one_name_are_refused_before_any_browser_starts(bridge, tmp_path):
    a, b = tmp_path / "a" / "notes.txt", tmp_path / "b" / "Notes.txt"
    for f in (a, b):
        f.parent.mkdir()
        f.write_text("x")
    got = cg.ask(PROMPT, files=[str(a), str(b)])
    assert not got["ok"] and "share a name" in got["error"] and bridge.launches == 0


def test_a_message_without_files_is_sent_as_before(bridge):
    page = ChatPage()
    bridge.open(page)
    got = cg.ask(PROMPT)
    assert got["ok"] and page.sent and not [d for d in page.did if isinstance(d, tuple) and d[0] == "files"]


# ── The same check against a page built like the real message box ─────────

MESSAGE_BOX_PAGE = """<!doctype html><meta charset="utf-8">
<div data-chatgpt-assistant-response>An earlier answer that names notes.txt and photo.png.</div>
<form data-composer-placement="thread">
  <div><div>
    <input id="camera" accept="image/*" aria-label="Take a photo" type="file">
    <input id="media" accept="image/*,video/*" aria-label="Attach photos or videos" multiple type="file">
    <input id="photos" accept="image/*" aria-label="Attach photos" multiple type="file">
    <input id="files" aria-label="Attach files" multiple type="file">
  </div></div>
  <fieldset><div data-composer-body>
    <div data-composer-attachments data-composer-spacing="flush"></div>
    <div role="textbox" data-composer-markdown contenteditable="true" class="ProseMirror"
         aria-label="Work with ChatGPT">Please read notes.txt and photo.png.</div>
  </div></fieldset>
  <button type="button" data-composer-primary-action aria-label="Send">Send</button>
</form>
<script>
  window.used = [];
  const area = document.querySelector('[data-composer-attachments]');
  for (const input of document.querySelectorAll('input[type=file]')) {
    input.addEventListener('change', () => {
      window.used.push(input.id);
      if (window.showNothing) return;
      for (const f of input.files) {
        const chip = document.createElement('div');
        if (/\\.png$/.test(f.name)) {
          // a picture: no name in its text, only on its remove button
          chip.innerHTML = '<span class="thumb"></span><button type="button"></button>';
          chip.querySelector('button').setAttribute('aria-label', 'Remove file 1: ' + f.name);
        } else {
          // a document: the name drawn in two parts, so its middle can be cut short
          const dot = f.name.lastIndexOf('.');
          chip.innerHTML = '<span></span><span></span><small>Document</small>';
          chip.children[0].textContent = f.name.slice(0, dot);
          chip.children[1].textContent = f.name.slice(dot);
        }
        area.appendChild(chip);
      }
    });
  }
</script>"""


@pytest.fixture(scope="module")
def browser():
    with shared_browser_scope() as b:
        yield b


@pytest.fixture
def box_page(browser, monkeypatch):
    """A real page holding a message box like ChatGPT's, and the bridge's
    one-second waits shortened (its rules are unchanged)."""
    import time as real

    quick = types.SimpleNamespace(monotonic=real.monotonic, time=real.time, strftime=real.strftime,
                                  sleep=lambda s: real.sleep(min(s, 0.03)))
    monkeypatch.setattr(cg, "time", quick)
    page = browser.new_page()
    page.route("http://box.test/**", lambda r: r.fulfill(status=200, content_type="text/html",
                                                          body=MESSAGE_BOX_PAGE))
    page.goto("http://box.test/")
    try:
        yield page
    finally:
        page.close()


def test_on_a_real_page_a_document_and_a_picture_attach_through_the_any_file_field(box_page, tmp_path):
    doc, pic = tmp_path / "notes.txt", tmp_path / "photo.png"
    doc.write_text("made-up notes\n")
    pic.write_bytes(b"\x89PNG\r\n\x1a\n")
    assert cg._upload_files(box_page, [str(doc), str(pic)]) == ""
    assert box_page.evaluate("() => window.used") == ["files"], "never the camera or a pictures-only field"


def test_on_a_real_page_a_name_in_the_typed_message_or_an_old_answer_is_no_attachment(
        box_page, tmp_path, monkeypatch):
    """The message being typed and an earlier answer both name the files; the
    page shows no attachment.  Nothing counts as attached."""
    monkeypatch.setattr(cg, "_UPLOAD_TIMEOUT", 0.3)
    box_page.evaluate("() => { window.showNothing = true; }")
    doc, pic = tmp_path / "notes.txt", tmp_path / "photo.png"
    doc.write_text("made-up notes\n")
    pic.write_bytes(b"\x89PNG\r\n\x1a\n")
    problem = cg._upload_files(box_page, [str(doc), str(pic)])
    assert "notes.txt" in problem and "photo.png" in problem


def test_on_a_real_page_a_send_button_that_is_not_ready_holds_the_send(box_page, tmp_path, monkeypatch):
    monkeypatch.setattr(cg, "_UPLOAD_TIMEOUT", 0.3)
    box_page.evaluate("() => { document.querySelector('[data-composer-primary-action]').disabled = true; }")
    doc = tmp_path / "notes.txt"
    doc.write_text("made-up notes\n")
    assert "still taking in the files" in cg._upload_files(box_page, [str(doc)])


# ── A closing mark says an answer is whole ───────────────────────────────

def test_the_mark_counts_only_on_the_last_line():
    assert cg._has_mark("It fails on wide parcels.\n\n" + MARK + "\n\n", MARK)
    assert cg._has_mark("Fine.\nEnd: " + MARK + ".", MARK)
    assert not cg._has_mark("I will end with " + MARK + ".\nIt fails on wide parcels.", MARK)
    assert not cg._has_mark("", MARK) and not cg._has_mark("anything", "")


def test_an_answer_is_read_as_soon_as_it_ends_with_its_mark(bridge, clock):
    page = ChatPage()
    page.reply = "It fails on wide parcels.\n" + MARK
    bridge.open(page)
    started = clock.t
    got = cg.ask(PROMPT, done_mark=MARK)
    assert got["ok"] and got["result"].endswith(MARK)
    assert clock.t - started < cg._SETTLED_SECONDS, "no wait for the page to go quiet"


def test_an_answer_that_ends_without_its_mark_is_not_whole(bridge, clock):
    page = ChatPage()
    page.reply = "It fails on wide parcels, and also when"        # cut short
    bridge.open(page)
    started = clock.t
    got = cg.ask(PROMPT, done_mark=MARK)
    assert not got["ok"] and "closing mark" in got["error"]
    assert got["partial"] == page.reply, "what was there is handed back"
    assert clock.t - started < cg._SETTLE_LIMIT_SECONDS, "a finished-looking answer is not waited on to the limit"


def test_a_mark_quoted_while_the_answer_is_still_being_written_does_not_end_the_wait(clock):
    frames = ["I will end with " + MARK, "I will end with " + MARK + "\nIt fails on wide",
              "I will end with " + MARK + "\nIt fails on wide parcels.\n" + MARK]
    page = ChatPage(answers=[frames[0]])
    seen = iter(frames[1:])

    def grow():
        nxt = next(seen, None)
        if nxt:
            page.answers[-1] = nxt

    clock.on_sleep.append(grow)
    assert cg._wait_for_mark(page, "", MARK) is True
    assert page.answers[-1] == frames[-1], "it waited for the last line, not the first mention"


def test_a_mark_is_not_trusted_while_the_stop_button_shows(clock):
    page = ChatPage(answers=["Done.\n" + MARK])
    page.busy = True
    assert cg._wait_for_mark(page, "", MARK) is False


def test_the_message_must_name_its_mark_and_the_mark_must_be_plain(bridge):
    got = cg.ask("Say where the made-up sorter fails.", done_mark=MARK)
    assert not got["ok"] and "never names its closing mark" in got["error"]
    for bad in ("short", "has space " + MARK, "-" + MARK, "x" * 65):
        got = cg.ask("Say where it fails. End with " + bad, done_mark=bad)
        assert not got["ok"] and "closing mark must be" in got["error"], bad
    assert bridge.launches == 0


def test_without_a_mark_an_answer_is_judged_as_before(bridge):
    page = ChatPage()
    bridge.open(page)
    assert cg.ask(PROMPT)["ok"]
    assert cg._check_reply(ChatPage(answers=["new"], users=[PROMPT]), "old", "", PROMPT, True) == ("", "new")


# ── The newest answer, read again ────────────────────────────────────────

def test_the_newest_answer_is_read_and_the_page_is_never_touched(bridge):
    page = ChatPage(answers=["an older answer", "It fails on wide parcels.\n" + MARK],
                    users=["an older message", PROMPT], draft="half a thought of the person's own")
    bridge.open(page)
    got = cg.latest(CHAT, prompt=PROMPT, done_mark=MARK)
    assert got["ok"] and got["result"].endswith(MARK) and got["chat_url"] == CHAT
    assert page.did == [("goto", CHAT)], "no click, no key, no typing, no send"
    assert page.draft == "half a thought of the person's own"
    assert bridge.ctx.closed


def test_reading_again_reports_an_answer_that_is_not_whole(bridge):
    page = ChatPage(answers=["It fails on wide parcels, and also when"], users=[PROMPT])
    bridge.open(page)
    got = cg.latest(CHAT, prompt=PROMPT, done_mark=MARK)
    assert not got["ok"] and "closing mark" in got["error"] and got["partial"]


def test_reading_again_refuses_an_answer_to_some_other_message(bridge):
    page = ChatPage(answers=["An answer about something else."], users=["A different question entirely."])
    bridge.open(page)
    got = cg.latest(CHAT, prompt=PROMPT)
    assert not got["ok"] and "another message's" in got["error"]
    assert "partial" not in got, "another message's answer is not handed over"


def test_reading_again_without_a_mark_waits_for_the_answer_to_settle(bridge, clock):
    page = ChatPage(answers=["It fails on wide parcels."], users=[PROMPT])
    bridge.open(page)
    started = clock.t
    got = cg.latest(CHAT)
    assert got["ok"] and got["result"] == "It fails on wide parcels."
    assert clock.t - started >= cg._SETTLED_SECONDS


@pytest.mark.parametrize("address", [
    "", "https://chatgpt.com/", "https://chatgpt.com/?temporary-chat=true",
    "https://example.com/c/11111111", "http://chatgpt.com/c/11111111",
    "https://chatgpt.com.evil.example/c/1"])
def test_reading_again_needs_the_address_of_one_chat(bridge, address):
    got = cg.latest(address)
    assert not got["ok"] and "one chatgpt.com chat" in got["error"] and bridge.launches == 0


def test_reading_again_says_so_when_the_chat_shows_no_answer_or_is_signed_out(bridge):
    bridge.open(ChatPage())
    assert "no answer" in cg.latest(CHAT)["error"]
    bridge.open(ChatPage(answers=["x"]), signed_in=False)
    assert "Not logged in" in cg.latest(CHAT)["error"]


def test_reading_again_waits_its_turn_behind_a_sign_in(bridge):
    cg._login_active.set()
    got = cg.latest(CHAT)
    assert not got["ok"] and "login window" in got["error"] and bridge.launches == 0


# ── Captures ─────────────────────────────────────────────────────────────

def _capture(folder, name, age_days, now):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text("x")
    os.utime(path, (now - age_days * 86400, now - age_days * 86400))
    return path


def test_captures_older_than_a_week_are_removed_and_the_rest_are_capped(bridge, clock):
    now, folder = clock.time(), bridge.captures
    old = [_capture(folder, "ask-error-old%d.%s" % (i, ext), 8 + i, now) for i in range(3) for ext in ("png", "html")]
    recent = [_capture(folder, "ask-incomplete-%02d.%s" % (i, ext), i / 10.0, now)
              for i in range(15) for ext in ("png", "html")]
    other = _capture(folder, "notes-of-mine.txt", 400, now)
    cg._prune_debug()
    left = sorted(p.name for p in folder.iterdir())
    assert not any(p.exists() for p in old)
    assert other.exists(), "only capture files are ever removed"
    kept = [n for n in left if n != other.name]
    assert len(kept) == cg._DEBUG_KEEP_FILES == 20
    assert kept == sorted(p.name for p in recent[:20]), "the newest are the ones kept"


def test_a_link_in_the_capture_folder_is_never_followed_or_removed(bridge, clock, tmp_path):
    now = clock.time()
    outside = _capture(tmp_path / "elsewhere", "keep.html", 30, now)
    bridge.captures.mkdir(parents=True)
    link = bridge.captures / "linked.html"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("links are not available here")
    cg._prune_debug()
    assert outside.exists() and link.is_symlink()


def test_a_status_check_clears_old_captures_without_a_send(bridge, clock):
    old = _capture(bridge.captures, "ask-error-old.html", 9, clock.time())
    cg._login_active.set()                    # the check answers at once, with no browser
    assert cg.status()["state"] == "login_open"
    assert not old.exists()


def test_no_capture_is_taken_of_a_page_that_could_be_a_sign_in(bridge):
    for url in ("https://auth.openai.com/log-in", "https://accounts.google.com/signin",
                "https://chatgpt.com/auth/login", "http://chatgpt.com/c/1", "not an address"):
        page = ChatPage()
        page.url = url
        cg._dump_debug(page, "ask-error")
    asking = ChatPage()                       # a chat page that shows a password field
    real = asking.locator
    asking.locator = lambda sel: Loc([1]) if sel == cg._SIGNIN_FIELDS else real(sel)
    cg._dump_debug(asking, "ask-error")
    broken = ChatPage()                       # a page that cannot be asked
    broken.locator = lambda sel: (_ for _ in ()).throw(RuntimeError("page closed"))
    cg._dump_debug(broken, "ask-error")
    assert not bridge.captures.exists() or list(bridge.captures.iterdir()) == []


def test_a_chat_page_is_captured_and_the_switch_turns_captures_off(bridge, monkeypatch):
    cg._dump_debug(ChatPage(), "ask-error")
    assert sorted(p.suffix for p in bridge.captures.iterdir()) == [".html", ".png"]
    for p in bridge.captures.iterdir():
        p.unlink()
    monkeypatch.setenv("VIBENODE_CHATGPT_DEBUG", "0")
    cg._dump_debug(ChatPage(), "ask-error")
    assert list(bridge.captures.iterdir()) == []


def test_the_suite_never_clears_the_machine_s_own_captures():
    """tests/conftest.py points the bridge at a folder of the suite's own."""
    here = os.environ.get("VIBENODE_CHATGPT_DEBUG_DIR", "")
    assert here and cg._debug_dir() != cg._DEBUG_DIR


# ── The routes ───────────────────────────────────────────────────────────

@pytest.fixture
def client():
    from web import create_app
    return create_app(testing=True).test_client()


def test_the_ask_route_passes_the_mark_on_and_the_read_route_reads(client, monkeypatch):
    seen = {}

    def fake_ask(prompt, files=None, chat_url="", done_mark=""):
        seen["ask"] = (prompt, files, chat_url, done_mark)
        return {"ok": True, "result": "fine", "error": None, "chat_url": CHAT}

    def fake_latest(chat_url, prompt="", done_mark=""):
        seen["latest"] = (chat_url, prompt, done_mark)
        return {"ok": False, "result": None, "error": "not whole", "chat_url": chat_url, "partial": "half"}

    monkeypatch.setattr(cg, "ask", fake_ask)
    monkeypatch.setattr(cg, "latest", fake_latest)
    r = client.post("/api/chatgpt/ask", json={"prompt": PROMPT, "done_mark": MARK})
    assert r.status_code == 200 and seen["ask"] == (PROMPT, [], "", MARK)
    r = client.post("/api/chatgpt/latest", json={"chat_url": CHAT, "prompt": PROMPT, "done_mark": MARK})
    assert r.status_code == 502 and r.get_json()["partial"] == "half"
    assert seen["latest"] == (CHAT, PROMPT, MARK)
    assert r.headers["Cache-Control"] == "no-store"
    for body in ({"chat_url": 7}, {"chat_url": CHAT, "done_mark": ["x"]}, ["not", "an", "object"]):
        assert client.post("/api/chatgpt/latest", json=body).status_code == 400
    assert client.post("/api/chatgpt/ask", json={"prompt": PROMPT, "done_mark": 5}).status_code == 400


def test_the_read_route_is_the_owner_s_alone(client):
    """A page from another site, or a request the preview proxy relays, is
    refused before anything is read."""
    r = client.post("/api/chatgpt/latest", json={"chat_url": CHAT},
                    headers={"Origin": "https://elsewhere.example"})
    assert r.status_code == 403
    r = client.post("/api/chatgpt/latest", json={"chat_url": CHAT},
                    headers={"X-Forwarded-For": "100.64.0.9"})
    assert r.status_code == 403
