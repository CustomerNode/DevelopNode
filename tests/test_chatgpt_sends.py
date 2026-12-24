"""The ChatGPT bridge sends a message only as asked, and reads an answer only whole.

What is held here, each against the real bridge code:

* **A file that did not attach stops the send.**  The message box must newly
  show every file's name as a file of its own, with the send button ready and
  no upload failure on it, right up to the send, or nothing is sent.  Checked
  with a faked page for the whole send, and in headless Chromium against a
  page built like the real message box (four upload fields, an attachments
  area, a name drawn in two parts).
* **One action sends a message.**  A press that fails is never followed by a
  second, and every answer says whether the message was sent.
* **Nothing of the person's is deleted or sent along:** a draft, or a file
  already in the box.
* **A closing mark says an answer is whole.**  It must be the answer's whole
  last line, and what is handed over is the text that was checked.
* **An answer is handed over only when it is this message's,** by where it
  stands in the chat and by its own mark.
* **The newest answer can be read again** without typing, clicking or sending.
* **A call answers within its time,** and names the chat once a message is out.
* **Captures expire** after a week whether or not ChatGPT is used, are capped,
  are never taken of a page that could be a sign-in, and can be switched off.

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

    def nth(self, i):
        return self.items[i]


# What each kind of upload field says it takes: (accept, takes several files).
FIELD_KINDS = {"camera": ("image/*", False), "media": ("image/*,video/*", True),
               "photos": ("image/*", True), "any": ("", True), "any-single": ("", False)}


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
        self.fields = fields            # which upload fields the page has, in page order
        self.draft = draft
        self.shown = ""                 # what the attachments area shows
        self.area = True                # whether the page has an attachments area
        self.removable = True           # whether an attached file's remove control works
        self.attach = lambda files: " ".join(os.path.basename(f) for f in files)
        self.send_ready = True
        self.send_button = True         # whether the page has a send button at all
        self.press = "works"            # or "fails-after-sending", "fails-unsent", "fails-and-vanishes"
        self.answered = True            # whether the newest answer comes after the newest message
        self.users_marked = True        # whether the page marks any message as the person's
        self.busy = False
        self.reply = "It fails on parcels wider than the belt."
        self.lands = None               # the address the page shows once it has loaded, when not the chat's
        self.account = True             # whether the page shows an account as signed in
        self.did, self.waits = [], []
        self.keyboard = types.SimpleNamespace(press=self._press, insert_text=self._type)

    # what the bridge calls
    def goto(self, url, **kw):
        self.did.append(("goto", url))
        if self.lands:
            self.url = self.lands

    def wait_for_selector(self, sel, **kw):
        self.waits.append((sel, kw))
        if sel == cg.SEL_STOP_BUTTON:
            raise TimeoutError("no stop button on this page")
        if sel == cg.SEL_SIGNED_IN and not self.account:
            raise TimeoutError("no account control on this page")

    def evaluate(self, js, arg=None):
        if js == cg._FILE_FIELDS_JS:
            return [{"index": i, "accept": FIELD_KINDS[k][0], "multiple": FIELD_KINDS[k][1]}
                    for i, k in enumerate(self.fields)]
        if js == cg._ORDER_JS:
            return self.answered if (self.users and self.users_marked and self.answers) else None
        return {"text": self.shown, "area": True} if self.area else None

    def locator(self, sel):
        if sel == cg.SEL_COMPOSER:
            return Loc([types.SimpleNamespace(click=lambda **kw: self.did.append("click-box"),
                                              inner_text=lambda **kw: self.draft)])
        if sel == cg.SEL_ASSISTANT_MSG:
            return Loc([Text(t) for t in self.answers])
        if sel == cg.SEL_USER_MSG:
            return Loc([Text(t) for t in self.users] if self.users_marked else [])
        if sel == cg.SEL_STOP_BUTTON:
            return Loc([1] if self.busy else [])
        if sel == cg.SEL_SIGNED_IN:
            return Loc([1] if self.account else [])
        if sel == cg.SEL_SEND_BUTTON:
            return Loc([types.SimpleNamespace(is_enabled=lambda **kw: self.send_ready,
                                              click=self._press_send)] if self.send_button else [])
        if sel == cg.SEL_FILE_INPUT:
            return Loc([types.SimpleNamespace(
                set_input_files=lambda files, kind=kind, **kw: self._files(kind, files))
                for kind in self.fields])
        if sel == f"{cg.SEL_ATTACH_AREA} {cg.SEL_ATTACH_REMOVE}":
            return Loc([types.SimpleNamespace(click=self._remove_file)]
                       if self.shown and self.removable else [])
        return Loc([])

    def _press_send(self, **kw):
        self.did.append("press-send")
        if self.press == "works":
            return self._send("send-button")
        if self.press == "fails-after-sending":
            self._send("send-button")
        if self.press == "fails-and-vanishes":
            self.draft = ""                      # gone from the box, and never in the chat
        raise TimeoutError("the press of Send was not acknowledged")

    def _remove_file(self, **kw):
        self.did.append("remove-file")
        self.shown = ""

    def screenshot(self, path="", **kw):
        if path:
            with open(path, "wb") as fh:
                fh.write(b"png")
        return b"png"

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
        self.draft, self.shown, self.answered = "", "", True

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
    monkeypatch.setenv("VIBENODE_CHATGPT_SENDS_FILE", "0")      # remembered in memory only
    monkeypatch.setattr(cg, "_sends", {})
    state = types.SimpleNamespace(ctx=None, launches=0, captures=tmp_path / "captures",
                                  on_exit=None)

    class _PW:
        def __enter__(self):
            return "fake-playwright"

        def __exit__(self, *a):
            if state.on_exit:
                raise state.on_exit      # the browser failed while it was shut down
            return False

    fake_sync = types.ModuleType("playwright.sync_api")
    fake_sync.sync_playwright = lambda: _PW()
    fake_pkg = types.ModuleType("playwright")
    fake_pkg.sync_api = fake_sync
    monkeypatch.setitem(sys.modules, "playwright", fake_pkg)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake_sync)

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


def test_a_name_already_on_the_page_before_the_upload_does_not_count(notes, clock, monkeypatch):
    monkeypatch.setattr(cg, "_UPLOAD_TIMEOUT", 5)
    page = ChatPage()
    page.attach = lambda files: "notes.txt"              # the upload adds nothing new
    assert "notes.txt" in cg._upload_files(page, [notes], before="notes.txt")
    page.attach = lambda files: "notes.txt notes.txt"    # one more than was there
    assert cg._upload_files(page, [notes], before="notes.txt") == ""


def test_a_box_that_already_holds_a_file_is_left_alone_and_nothing_is_sent(bridge, notes):
    """A file somebody attached and has not sent is theirs: it is never sent
    along with this message, and never taken out."""
    for files in ([], [notes]):
        page = ChatPage()
        page.shown = "holiday-plan.pdf"
        bridge.open(page)
        got = cg.ask(PROMPT, files=files)
        assert not got["ok"] and "already holds an attached file" in got["error"], got
        assert got["sent"] == "no" and not page.sent
        assert page.shown == "holiday-plan.pdf" and "remove-file" not in page.did
        assert "type" not in page.did, "nothing was typed into that box either"


def test_a_page_with_no_place_for_attached_files_sends_no_message_with_files(bridge, notes):
    """Without an attachments area nothing can be seen to attach: the rest of
    the page naming the file is no evidence."""
    page = ChatPage()
    page.area = False
    bridge.open(page)
    got = cg.ask(PROMPT, files=[notes])
    assert not got["ok"] and "no place for attached files" in got["error"] and got["sent"] == "no"
    assert not page.sent and "type" not in page.did
    plain = ChatPage()
    plain.area = False
    bridge.open(plain)
    assert cg.ask(PROMPT)["ok"], "a message without files does not need the area"


def test_a_longer_name_that_holds_the_file_s_name_does_not_stand_in(bridge, notes):
    """"final-notes.txt" and "notes.txt.bak" both hold "notes.txt"; neither is it."""
    for shown in ("final-notes.txt", "notes.txt.bak", "notes.txt.bak final-notes.txt"):
        page = ChatPage()
        page.attach = lambda files, shown=shown: shown
        bridge.open(page)
        got = cg.ask(PROMPT, files=[notes])
        assert not got["ok"] and "notes.txt" in got["error"] and not page.sent, shown


def test_one_attachment_never_counts_for_two_files(bridge, notes, tmp_path):
    longer = tmp_path / "final-notes.txt"
    longer.write_text("made-up final notes\n")
    page = ChatPage()
    page.attach = lambda files: "final-notes.txt"        # only the longer one attached
    bridge.open(page)
    got = cg.ask(PROMPT, files=[notes, str(longer)])
    assert not got["ok"] and not page.sent
    assert "show notes.txt as attached" in got["error"], got["error"]
    both = ChatPage()
    bridge.open(both)                                    # the page shows each of the two
    assert cg.ask(PROMPT, files=[notes, str(longer)])["ok"]
    spaced = tmp_path / "my notes.txt"                   # its name ends in the other file's whole name
    spaced.write_text("made-up notes of mine\n")
    page = ChatPage()
    page.attach = lambda files: "my notes.txt"
    bridge.open(page)
    got = cg.ask(PROMPT, files=[notes, str(spaced)])
    assert not got["ok"] and not page.sent and "show notes.txt as attached" in got["error"], got


def test_names_are_counted_each_in_its_own_place():
    count = cg._name_counts
    assert count(["notes.txt", "final-notes.txt"], "final-notes.txt") == {"final-notes.txt": 1, "notes.txt": 0}
    assert count(["notes.txt", "final-notes.txt"], "notes.txt final-notes.txt") == {
        "final-notes.txt": 1, "notes.txt": 1}
    # a name that runs on in the same piece of text is a longer name; a label of the
    # page's own, in a piece of its own, is not part of the name
    assert count(["notes.txt"], "notes.txt.bak notes.txt, notes.txtdocument") == {"notes.txt": 1}
    assert count(["notes.txt"], "notes.txt.bak notes.txt, notes.txt" + cg._PIECE + "document") == {"notes.txt": 2}
    assert count(["notes.txt"], "final-notes.txt my_notes.txt 2notes.txt x.notes.txt") == {"notes.txt": 0}
    # a name with a space in it ends in a shorter name that could be a file of its own:
    # each place on the page is one file, the longest name first
    assert count(["notes.txt", "my notes.txt"], "my notes.txt") == {"my notes.txt": 1, "notes.txt": 0}
    assert count(["notes.txt", "my notes.txt"], "my notes.txt notes.txt") == {"my notes.txt": 1, "notes.txt": 1}
    assert count(["a.txt"], "") == {"a.txt": 0}
    # the page draws a name in pieces: it reads whole, and each piece's start is known
    p = cg._PIECE
    drawn = p.join(["final-notes", ".txt", "document", "notes", ".txt", "document"])
    assert count(["notes.txt"], drawn) == {"notes.txt": 1}, "after another file's label, a name of its own"
    assert count(["notes.txt", "final-notes.txt"], drawn) == {"final-notes.txt": 1, "notes.txt": 1}
    assert count(["notes.txt"], p.join(["final-notes", ".txt", "document"])) == {"notes.txt": 0}
    assert count(["notes.txt"], p.join(["notes.txt", ".bak"])) == {"notes.txt": 0}
    assert count(["my notes.txt"], p.join(["my notes", ".txt"])) == {"my notes.txt": 1}


def test_a_file_dropped_between_the_check_and_the_send_stops_the_send(bridge, notes, clock, monkeypatch):
    """The box showed the file on two reads; by the time the message is to go
    it has dropped it.  The look right before sending catches that."""
    page = ChatPage()
    bridge.open(page)
    real = cg._upload_files

    def attach_then_lose(p, files, before="", limit=None):
        out = real(p, files, before, limit=limit)
        p.shown = ""                                     # dropped after it was confirmed
        return out

    monkeypatch.setattr(cg, "_upload_files", attach_then_lose)
    got = cg.ask(PROMPT, files=[notes])
    assert not got["ok"] and "notes.txt" in got["error"] and got["error"].endswith("Nothing was sent.")
    assert not page.sent and got["sent"] == "no" and page.draft == ""


def test_a_failure_reported_between_the_check_and_the_send_stops_the_send(bridge, notes, monkeypatch):
    page = ChatPage()
    bridge.open(page)
    real = cg._upload_files

    def attach_then_fail(p, files, before="", limit=None):
        out = real(p, files, before, limit=limit)
        p.shown = "notes.txt This file exceeds the size limit"
        return out

    monkeypatch.setattr(cg, "_upload_files", attach_then_fail)
    got = cg.ask(PROMPT, files=[notes])
    assert not got["ok"] and "problem with an attached file" in got["error"] and not page.sent


@pytest.mark.parametrize("words", [
    "Upload failed", "You can't upload this type of file", "File exceeds the limit",
    "Something went wrong", "Invalid file", "This file is not allowed", "Unsupported file type"])
def test_the_ways_a_page_says_an_upload_went_wrong(bridge, notes, words):
    page = ChatPage()
    page.attach = lambda files: "notes.txt " + words
    bridge.open(page)
    got = cg.ask(PROMPT, files=[notes])
    assert not got["ok"] and "problem with an attached file" in got["error"] and not page.sent


def test_a_refused_send_takes_its_own_files_out_of_the_box_again(bridge, notes):
    page = ChatPage()
    page.attach = lambda files: "notes.txt Upload failed"
    bridge.open(page)
    got = cg.ask(PROMPT, files=[notes])
    assert not got["ok"] and not page.sent
    assert "remove-file" in page.did and page.shown == "" and page.draft == ""
    assert "could not be taken out" not in got["error"]


def test_a_file_that_cannot_be_taken_out_again_is_said_so(bridge, notes):
    page = ChatPage()
    page.attach = lambda files: "notes.txt Upload failed"
    page.removable = False
    bridge.open(page)
    got = cg.ask(PROMPT, files=[notes])
    assert not got["ok"] and not page.sent
    assert "This message's files could not be taken out" in got["error"], got["error"]
    assert "Nothing was sent." in got["error"]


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


def test_a_document_is_never_put_into_a_field_for_pictures(bridge, notes, clock):
    """A page with no field for any kind of file: nothing is uploaded on the
    hope that a pictures field takes a document, and the long wait is not spent."""
    page = ChatPage(fields=("camera", "media", "photos"))
    bridge.open(page)
    started = clock.t
    got = cg.ask(PROMPT, files=[notes])
    assert not got["ok"] and "no upload field that takes notes.txt" in got["error"], got
    assert got["error"].endswith("Nothing was sent.") and got["sent"] == "no" and not page.sent
    assert not [d for d in page.did if isinstance(d, tuple) and d[0] == "files"]
    assert clock.t - started < 30, "refused at once, not after the wait for an upload"


def test_a_picture_may_go_in_through_a_field_for_several_pictures(bridge, tmp_path):
    pic = tmp_path / "belt.png"
    pic.write_bytes(b"\x89PNG\r\n\x1a\n")
    page = ChatPage(fields=("camera", "media", "photos"))
    bridge.open(page)
    assert cg.ask(PROMPT, files=[str(pic)])["ok"]
    used = [d[1] for d in page.did if isinstance(d, tuple) and d[0] == "files"]
    assert used == ["media"], "a field that takes several pictures, never the camera"


def test_two_files_are_never_put_into_a_field_that_takes_one(bridge, notes, tmp_path):
    other = tmp_path / "belt-sizes.csv"
    other.write_text("width\n40\n")
    page = ChatPage(fields=("camera", "any-single"))
    bridge.open(page)
    got = cg.ask(PROMPT, files=[notes, str(other)])
    assert not got["ok"] and "no upload field that takes" in got["error"] and not page.sent
    one = ChatPage(fields=("camera", "any-single"))
    bridge.open(one)
    assert cg.ask(PROMPT, files=[notes])["ok"], "one file fits it"


def test_what_a_field_says_it_takes_is_read_as_the_browser_reads_it():
    takes = cg._takes
    assert takes("", "/x/notes.txt") and takes("  ", "/x/photo.png")
    assert takes("image/*", "/x/photo.PNG") and not takes("image/*", "/x/notes.txt")
    assert takes("image/*,video/*", "/x/clip.mp4") and not takes("image/*,video/*", "/x/data.csv")
    assert takes(".csv,.txt", "/x/data.CSV") and not takes(".csv", "/x/data.csv.bak")
    assert takes("text/plain", "/x/notes.txt") and not takes("text/plain", "/x/noname")


def test_two_files_with_one_name_are_refused_before_any_browser_starts(bridge, tmp_path):
    a, b = tmp_path / "a" / "notes.txt", tmp_path / "b" / "Notes.txt"
    for f in (a, b):
        f.parent.mkdir()
        f.write_text("x")
    got = cg.ask(PROMPT, files=[str(a), str(b)])
    assert not got["ok"] and "share a name" in got["error"] and bridge.launches == 0
    assert got["sent"] == "no"


def test_two_names_that_read_the_same_in_the_message_box_are_refused(bridge, tmp_path):
    """The box squeezes spaces: "my  notes.txt" and "my notes.txt" read alike there."""
    a, b = tmp_path / "my  notes.txt", tmp_path / "my notes.txt"
    for f in (a, b):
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
          chip.innerHTML = '<span></span><span></span><small>Document</small><button type="button"></button>';
          chip.children[0].textContent = f.name.slice(0, dot);
          chip.children[1].textContent = f.name.slice(dot);
          chip.querySelector('button').setAttribute('aria-label', window.removeLabel || 'Remove file');
        }
        chip.querySelector('button').addEventListener('click', () => chip.remove());
        area.appendChild(chip);
      }
    });
  }
</script>"""

# A chat as the page orders it: each message of the person, then its answer.
CHAT_ORDER_PAGE = """<!doctype html><meta charset="utf-8">
<main>
  <article><div data-message-author-role="user"><div data-user-message-bubble>First question</div></div></article>
  <article><div data-message-author-role="assistant"><div data-chatgpt-assistant-response>First answer</div></div></article>
  <article><div data-message-author-role="user"><div data-user-message-bubble>Second question</div></div></article>
  <article id="last"><div data-message-author-role="assistant"><div data-chatgpt-assistant-response>Second answer</div></div></article>
</main>"""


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


def test_on_a_real_page_an_empty_box_reads_as_empty_and_a_page_without_the_area_as_unknown(box_page):
    assert cg._attach_marks(box_page) == "", "the area is there and holds nothing"
    box_page.evaluate("() => document.querySelector('[data-composer-attachments]').remove()")
    assert cg._attach_marks(box_page) is None, "the typed message naming a file is no attachments area"


def test_on_a_real_page_a_document_goes_to_no_pictures_field_and_a_picture_may(box_page, tmp_path):
    doc, pic = tmp_path / "notes.txt", tmp_path / "photo.png"
    doc.write_text("made-up notes\n")
    pic.write_bytes(b"\x89PNG\r\n\x1a\n")
    box_page.evaluate("() => document.querySelector('#files').remove()")
    assert "no upload field that takes notes.txt" in cg._upload_files(box_page, [str(doc)])
    assert box_page.evaluate("() => window.used") == [], "nothing was put into a pictures field"
    assert cg._upload_files(box_page, [str(pic)]) == ""
    assert box_page.evaluate("() => window.used") == ["media"], "several pictures at once, not the camera"


def test_on_a_real_page_one_attachment_is_not_two_files(box_page, tmp_path, monkeypatch):
    monkeypatch.setattr(cg, "_UPLOAD_TIMEOUT", 0.3)
    longer = tmp_path / "final-notes.txt"
    longer.write_text("made-up final notes\n")
    # the page takes in one file and is asked whether it shows two
    cg._file_input(box_page, [str(longer)]).set_input_files([str(longer)])
    state = cg._attach_state(box_page, ["notes.txt", "final-notes.txt"], "")
    assert state[0] == ["notes.txt"], state


def test_on_a_real_page_the_files_of_a_refused_send_are_taken_out_again(box_page, tmp_path):
    doc, pic = tmp_path / "notes.txt", tmp_path / "photo.png"
    doc.write_text("made-up notes\n")
    pic.write_bytes(b"\x89PNG\r\n\x1a\n")
    assert cg._upload_files(box_page, [str(doc), str(pic)]) == ""
    assert cg._clear_attached(box_page) is True
    assert cg._attach_marks(box_page) == ""
    # a page whose remove control is named some other way: the files stay, and that is known
    box_page.evaluate("() => { window.removeLabel = 'Take out'; }")
    assert cg._upload_files(box_page, [str(doc)]) == ""
    assert cg._clear_attached(box_page) is False
    assert cg._name_counts(["notes.txt"], cg._attach_marks(box_page)) == {"notes.txt": 1}


def test_on_a_real_page_an_answer_is_tied_to_a_message_by_where_it_stands(browser):
    page = browser.new_page()
    try:
        page.route("http://order.test/**", lambda r: r.fulfill(status=200, content_type="text/html",
                                                                body=CHAT_ORDER_PAGE))
        page.goto("http://order.test/")
        assert cg._answer_follows(page) is True
        page.evaluate("() => document.querySelector('#last').remove()")       # the newest is unanswered
        assert cg._answer_follows(page) is False
        page.evaluate("() => document.querySelectorAll('[data-message-author-role=user]')"
                      ".forEach(e => e.parentElement.remove())")
        assert cg._answer_follows(page) is False, "no message of the person: it cannot be told"
    finally:
        page.close()


# ── A closing mark says an answer is whole ───────────────────────────────

def test_the_mark_counts_only_as_the_whole_last_line():
    assert cg._has_mark("It fails on wide parcels.\n\n" + MARK + "\n\n", MARK)
    for drawn in ("`%s`", "**%s**", "%s.", "  %s  ", "(%s)"):
        assert cg._has_mark("Fine.\n" + drawn % MARK, MARK), drawn
    assert not cg._has_mark("I will end with " + MARK + ".\nIt fails on wide parcels.", MARK)
    # a last line that only mentions the mark, or holds a longer word, is not the mark
    assert not cg._has_mark("Fine.\nEnd: " + MARK + ".", MARK)
    assert not cg._has_mark("Fine.\nI will end with " + MARK, MARK)
    assert not cg._has_mark("Fine.\n" + MARK + "-and-more", MARK)
    assert not cg._has_mark("Fine.\nX" + MARK, MARK)
    assert not cg._has_mark("", MARK) and not cg._has_mark("anything", "")


def test_an_answer_is_read_as_soon_as_it_ends_with_its_mark(bridge, clock):
    page = ChatPage()
    page.reply = "It fails on wide parcels.\n" + MARK
    bridge.open(page)
    started = clock.t
    got = cg.ask(PROMPT, done_mark=MARK)
    assert got["ok"] and got["result"] == page.reply
    assert got["whole_by"] == "mark" and got["sent"] == "yes"
    assert clock.t - started < cg._SETTLED_SECONDS, "no wait for the page to go quiet"


def test_an_answer_whose_last_line_only_mentions_the_mark_is_not_whole(bridge):
    page = ChatPage()
    page.reply = "It fails on wide parcels, and I will end with " + MARK
    bridge.open(page)
    got = cg.ask(PROMPT, done_mark=MARK)
    assert not got["ok"] and "closing mark" in got["error"] and got["partial"] == page.reply
    assert got["sent"] == "yes" and got["chat_url"] == CHAT


def test_an_answer_that_changes_after_its_mark_was_read_is_not_handed_over_as_whole(bridge, monkeypatch):
    """What is handed over is the text that was checked, and no later one."""
    page = ChatPage()
    page.reply = "It fails on wide parcels.\n" + MARK
    bridge.open(page)
    real = cg._wait_for_mark

    def then_it_goes_on(p, old, mark, limit=None):
        text = real(p, old, mark, limit=limit)
        p.answers[-1] = text + "\nOne more thing: also on narrow ones.\n" + MARK
        return text

    monkeypatch.setattr(cg, "_wait_for_mark", then_it_goes_on)
    got = cg.ask(PROMPT, done_mark=MARK)
    assert not got["ok"] and "changed after" in got["error"], got
    assert got["sent"] == "yes" and got["partial"].endswith(MARK)


def test_a_mark_shown_for_one_read_and_then_written_past_does_not_end_the_wait(clock):
    frames = ["It fails on wide parcels.\n" + MARK,
              "It fails on wide parcels.\n" + MARK + " is what I will end with. Also:",
              "It fails on wide parcels.\n" + MARK + " is what I will end with. Also: narrow ones.\n" + MARK]
    page = ChatPage(answers=[frames[0]])
    seen = iter(frames[1:])
    clock.on_sleep.append(lambda: page.answers.__setitem__(-1, next(seen, page.answers[-1])))
    assert cg._wait_for_mark(page, "", MARK) == frames[-1]


def test_a_mark_with_a_line_break_after_it_is_not_a_mark(bridge):
    for call in (lambda m: cg.ask("Say where it fails. End with " + MARK, done_mark=m),
                 lambda m: cg.latest(CHAT, done_mark=m)):
        got = call(MARK + "\n")
        assert not got["ok"] and "closing mark must be" in got["error"]
    assert bridge.launches == 0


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
    assert cg._wait_for_mark(page, "", MARK) == frames[-1], "the last line, not the first mention"


def test_a_mark_is_not_trusted_while_the_stop_button_shows(clock):
    page = ChatPage(answers=["Done.\n" + MARK])
    page.busy = True
    started = clock.t
    assert cg._wait_for_mark(page, "", MARK) == ""
    assert clock.t - started >= cg._SETTLE_LIMIT_SECONDS, "held on every read, for the whole wait"


def test_a_wait_never_runs_past_the_time_the_call_has_left(clock):
    page = ChatPage(answers=["Still writing"])
    page.busy = True
    for wait in (cg._wait_for_mark, cg._wait_until_settled):
        started = clock.t
        args = (page, "", MARK) if wait is cg._wait_for_mark else (page, "")
        assert not wait(*args, limit=7)
        assert clock.t - started <= 8
        started = clock.t
        assert not wait(*args, limit=-5)
        assert clock.t == started, "no time left: no wait at all"


def test_the_message_must_name_its_mark_and_the_mark_must_be_plain(bridge):
    got = cg.ask("Say where the made-up sorter fails.", done_mark=MARK)
    assert not got["ok"] and "never names its closing mark" in got["error"]
    for bad in ("short", "has space " + MARK, "-" + MARK, "x" * 65):
        got = cg.ask("Say where it fails. End with " + bad, done_mark=bad)
        assert not got["ok"] and "closing mark must be" in got["error"], bad
    assert bridge.launches == 0


def test_without_a_mark_an_answer_is_judged_by_the_page_going_quiet_and_says_so(bridge):
    page = ChatPage()
    bridge.open(page)
    got = cg.ask(PROMPT)
    assert got["ok"] and got["whole_by"] == "quiet" and got["sent"] == "yes"
    assert cg._check_reply(ChatPage(answers=["new"], users=[PROMPT]), "old", "", PROMPT, True) == ("", "new")


# ── One action sends the message ─────────────────────────────────────────

def test_one_press_sends_the_message_and_enter_never_follows_it(bridge):
    page = ChatPage()
    bridge.open(page)
    got = cg.ask(PROMPT)
    assert got["ok"] and page.users == [PROMPT]
    assert page.did.count("press-send") == 1 and "key:Enter" not in page.did


def test_a_press_that_fails_after_the_message_went_out_is_never_followed_by_a_second(bridge):
    """The press of Send reports a failure, and the message went out all the
    same.  A second action would send it twice."""
    page = ChatPage()
    page.press = "fails-after-sending"
    bridge.open(page)
    got = cg.ask(PROMPT)
    assert page.users == [PROMPT], "in the chat once"
    assert page.did.count("press-send") == 1 and "key:Enter" not in page.did
    assert got["ok"] and got["sent"] == "yes" and got["result"] == page.reply


def test_a_press_that_fails_with_the_message_still_in_the_box_is_not_called_unsent(bridge):
    """A message still in the box is no proof that it stayed there: the page
    may not have redrawn.  The call says it cannot tell, names the chat,
    presses nothing more and leaves the box as it is."""
    page = ChatPage()
    page.press = "fails-unsent"
    bridge.open(page)
    got = cg.ask(PROMPT, done_mark=MARK)
    assert not got["ok"] and got["sent"] == "unknown" and got["chat_url"] == CHAT, got
    assert "Nothing was sent" not in got["error"]
    assert page.did.count("press-send") == 1 and "key:Enter" not in page.did
    assert page.draft == PROMPT and "key:Delete" not in page.did, "the box is left as it is"


def test_a_send_button_that_is_not_ready_is_never_pressed(bridge):
    """Nothing is tried on a button the page shows as not ready, so nothing
    was sent, and that is known."""
    page = ChatPage()
    page.send_ready = False
    bridge.open(page)
    got = cg.ask(PROMPT)
    assert not got["ok"] and got["sent"] == "no" and got["error"].endswith("Nothing was sent."), got
    assert "press-send" not in page.did and "key:Enter" not in page.did and page.users == []
    assert page.draft == "", "and the text it typed is taken out again"


def test_a_send_button_that_becomes_ready_while_it_is_waited_for_is_pressed_once(bridge, clock):
    page = ChatPage()
    page.send_ready = False
    clock.on_sleep.append(lambda: setattr(page, "send_ready", True))
    bridge.open(page)
    got = cg.ask(PROMPT)
    assert got["ok"] and page.did.count("press-send") == 1


def test_a_message_seen_in_the_chat_after_a_failed_press_counts_as_sent_at_once(bridge, monkeypatch):
    """Whatever fails next, the answer says the message is out."""
    page = ChatPage()
    page.press = "fails-after-sending"
    bridge.open(page)
    monkeypatch.setattr(cg, "_wait_until_settled",
                        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("the page closed")))
    got = cg.ask(PROMPT)
    assert not got["ok"] and got["sent"] == "yes" and got["chat_url"] == CHAT, got


def test_a_press_whose_outcome_cannot_be_seen_answers_without_waiting_for_an_answer(bridge, clock):
    page = ChatPage()
    page.press = "fails-and-vanishes"
    bridge.open(page)
    started = clock.t
    got = cg.ask(PROMPT, done_mark=MARK)
    assert got["sent"] == "unknown"
    assert clock.t - started <= cg._SENT_CHECK_SECONDS + 2, clock.t - started


def test_a_press_whose_outcome_cannot_be_seen_is_reported_and_never_repeated(bridge):
    """The message is no longer in the box and not in the chat: it cannot be
    told whether it went out.  The call says so, with the chat's address, and
    sends nothing more."""
    page = ChatPage()
    page.press = "fails-and-vanishes"
    bridge.open(page)
    got = cg.ask(PROMPT, done_mark=MARK)
    assert not got["ok"] and got["sent"] == "unknown" and got["chat_url"] == CHAT, got
    assert page.did.count("press-send") == 1 and "key:Enter" not in page.did
    assert "Nothing was sent" not in got["error"]


def test_enter_is_the_one_action_only_on_a_page_with_no_send_button(bridge):
    page = ChatPage()
    page.send_button = False
    bridge.open(page)
    got = cg.ask(PROMPT)
    assert got["ok"] and page.did.count("key:Enter") == 1 and "press-send" not in page.did
    assert page.users == [PROMPT]


# ── Whose draft is in the message box ────────────────────────────────────

def test_a_few_words_of_the_person_s_own_that_open_the_message_are_never_deleted(bridge):
    for own in ("Check the", "Check the made-up parcel sorter", "C"):
        page = ChatPage(draft=own)
        bridge.open(page)
        got = cg.ask(PROMPT)
        assert not got["ok"] and "draft of yours" in got["error"] and got["sent"] == "no", own
        assert page.draft == own and "key:Delete" not in page.did and not page.sent


def test_this_message_s_own_leftover_is_replaced_and_goes_out_once(bridge):
    page = ChatPage(draft=PROMPT)
    bridge.open(page)
    got = cg.ask(PROMPT)
    assert got["ok"] and page.users == [PROMPT]


def test_what_counts_as_this_message_s_own_leftover():
    ours = cg._draft_is_ours
    long_prompt = PROMPT + " " + "Then list every case. " * 20
    assert ours("", PROMPT) and ours("  \n ", PROMPT)
    assert ours(PROMPT, PROMPT) and ours(long_prompt[:200], long_prompt)
    assert ours("Hi there", "Hi there"), "a short message, whole, is its own leftover"
    assert not ours("Check the", PROMPT) and not ours(PROMPT[:59], PROMPT)
    assert not ours("Something else entirely, long enough to be compared by how it opens here.", PROMPT)


def test_clearing_after_a_refusal_never_deletes_what_is_not_this_message(clock):
    own = "A thought of the person's own, typed while the files were being taken in."
    page = ChatPage(draft=own)
    assert cg._clear_typed(page, PROMPT) is False
    assert page.draft == own and "key:Delete" not in page.did
    page = ChatPage(draft=PROMPT)
    assert cg._clear_typed(page, PROMPT) is True and page.draft == ""
    page = ChatPage()
    assert cg._clear_typed(page, PROMPT) is True and page.did == [], "an empty box is not touched"


# ── Whose answer is on the page ──────────────────────────────────────────

def test_on_a_page_that_marks_no_message_as_yours_an_answer_is_read_only_by_its_mark(bridge):
    """The page's mark for the person's messages has changed.  Without a
    closing mark the answer there cannot be tied to this message; with one,
    the answer's own mark ties it."""
    page = ChatPage(answers=["An answer to something earlier."])
    page.users_marked = False
    bridge.open(page)
    got = cg.ask(PROMPT)
    assert not got["ok"] and "could not be tied to this message" in got["error"], got
    assert got.get("partial") is None, "another message's answer is not handed over, even in part"
    assert got["sent"] == "unknown" and got["chat_url"] == CHAT

    marked = ChatPage(answers=["An answer to something earlier."])
    marked.users_marked = False
    marked.reply = "It fails on wide parcels.\n" + MARK
    bridge.open(marked)
    got = cg.ask(PROMPT, done_mark=MARK)
    assert got["ok"] and got["result"] == marked.reply and got["whole_by"] == "mark"


def test_an_answer_that_stands_before_the_message_is_an_earlier_message_s(clock):
    """The newest answer on the page changed (it was redrawn), and it stands
    above the message just sent: it is not this message's."""
    page = ChatPage(answers=["The earlier answer, redrawn."], users=["An earlier message.", PROMPT])
    page.answered = False
    problem, text = cg._check_reply(page, "The earlier answer.", "An earlier message.", PROMPT, True)
    assert "has not answered this message yet" in problem and text == ""


def test_no_part_of_an_answer_is_handed_over_when_it_is_not_this_message_s(clock):
    other = ChatPage(answers=["An answer about something else."], users=["A different question."])
    assert cg._check_reply(other, "old", "older", PROMPT, True)[1] == ""
    never = ChatPage(answers=["An answer about something else."], users=["The message before."])
    assert cg._check_reply(never, "old", "The message before.", PROMPT, True)[1] == ""
    same = ChatPage(answers=["old"], users=[PROMPT])
    assert cg._check_reply(same, "old", "", PROMPT, True)[1] == ""


# ── Where a send stands, and how long a call may take ────────────────────

def test_every_answer_says_whether_the_message_was_sent(bridge, notes):
    assert cg.ask("")["sent"] == "no"
    assert cg.ask(PROMPT, files=["/no/such/file.txt"])["sent"] == "no"
    assert cg.ask(PROMPT, chat_url="https://example.com/c/1")["sent"] == "no"
    assert cg.ask(PROMPT, done_mark="bad mark")["sent"] == "no"
    bridge.open(ChatPage(), signed_in=False)
    got = cg.ask(PROMPT)
    assert not got["ok"] and got["sent"] == "no"
    cg._login_active.set()
    assert cg.ask(PROMPT)["sent"] == "no"


def test_a_failure_before_the_send_says_nothing_was_sent(bridge):
    page = ChatPage()
    page.wait_for_selector = lambda sel, **kw: (_ for _ in ()).throw(TimeoutError("no message box"))
    bridge.open(page)
    got = cg.ask(PROMPT)
    assert not got["ok"] and got["sent"] == "no" and got["error"].endswith("Nothing was sent.")


def test_a_failure_after_the_send_still_names_the_chat(bridge, monkeypatch):
    """Whatever goes wrong once the message is out, the answer says which chat
    it is in, so it is read there and never sent again."""
    page = ChatPage()
    bridge.open(page)
    monkeypatch.setattr(cg, "_wait_until_settled",
                        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("the page closed")))
    got = cg.ask(PROMPT)
    assert not got["ok"] and got["chat_url"] == CHAT and got["sent"] in ("yes", "unknown"), got
    assert "Nothing was sent" not in got["error"]
    assert page.users == [PROMPT]


def test_a_browser_that_fails_while_shutting_down_after_the_send_still_names_the_chat(bridge):
    """The failure comes from outside the page's own handling.  The message is
    out: the answer names the chat and says so, and never an empty address."""
    page = ChatPage()
    page.reply = "It fails on wide parcels.\n" + MARK
    bridge.open(page)
    bridge.on_exit = RuntimeError("the browser was gone")
    got = cg.ask(PROMPT, done_mark=MARK)
    assert not got["ok"] and got["chat_url"] == CHAT and got["sent"] == "yes", got
    read = ChatPage(answers=[page.reply], users=[PROMPT])
    bridge.on_exit = None
    bridge.open(read)
    again = cg.latest("", done_mark=MARK)                # found again by its mark alone
    assert again["ok"] and again["result"] == page.reply and read.did == [("goto", CHAT)]


def test_a_browser_that_fails_before_anything_was_sent_says_so(bridge):
    bridge.open(ChatPage(), signed_in=False)
    bridge.on_exit = RuntimeError("the browser was gone")
    got = cg.ask(PROMPT)
    assert not got["ok"] and got["sent"] == "no" and got["chat_url"] == ""


def test_a_send_answers_within_its_time_however_slow_everything_is(bridge, clock, notes, monkeypatch):
    """A turn that was long in coming, a slow page and an answer that never
    ends: the call still answers inside the time a caller waits for it."""
    class SlowTurn:
        def acquire(self, timeout=-1):
            clock.sleep(min(timeout, 200))
            return timeout >= 200

        def release(self):
            pass

    monkeypatch.setattr(cg, "_PROFILE_LOCK", SlowTurn())
    page = ChatPage()
    page.reply = "It never finishes"
    page.goto = lambda url, timeout=0, **kw: clock.sleep(timeout / 1000.0)
    page.wait_for_selector = lambda sel, timeout=0, **kw: clock.sleep(timeout / 1000.0)

    def slow_send(how):
        page.did.append(how)
        page.users.append(page.draft)
        page.answers.append(page.reply)
        page.draft, page.shown, page.busy = "", "", True       # and it writes for ever

    page._send = slow_send
    bridge.open(page)
    started = clock.t
    got = cg.ask(PROMPT, files=[notes], done_mark=MARK)
    took = clock.t - started
    assert cg._ASK_BUDGET_SECONDS < 570, "inside the time a caller waits"
    assert took <= cg._ASK_BUDGET_SECONDS + 10, took
    assert not got["ok"] and got["sent"] == "yes" and got["chat_url"] == CHAT
    assert got["partial"] == "It never finishes"


def test_no_message_is_sent_once_the_time_for_one_send_has_run_out(bridge, clock, monkeypatch):
    page = ChatPage()
    page.wait_for_selector = lambda sel, timeout=0, **kw: clock.sleep(cg._ASK_BUDGET_SECONDS + 1)
    bridge.open(page)
    got = cg.ask(PROMPT)
    assert not got["ok"] and got["sent"] == "no" and "ran out" in got["error"], got
    assert not page.sent and page.draft == ""


def test_a_send_that_waited_its_whole_time_for_its_turn_sends_nothing(bridge, clock, monkeypatch):
    class Busy:
        def acquire(self, timeout=-1):
            clock.sleep(timeout)
            return False

        def release(self):
            raise AssertionError("never taken, never released")

    monkeypatch.setattr(cg, "_PROFILE_LOCK", Busy())
    started = clock.t
    got = cg.ask(PROMPT)
    assert not got["ok"] and "busy" in got["error"] and got["sent"] == "no"
    assert clock.t - started <= cg._LOCK_ACQUIRE_TIMEOUT


# ── The newest answer, read again ────────────────────────────────────────

def test_the_newest_answer_is_read_and_the_page_is_never_touched(bridge):
    page = ChatPage(answers=["an older answer", "It fails on wide parcels.\n" + MARK],
                    users=["an older message", PROMPT], draft="half a thought of the person's own")
    bridge.open(page)
    got = cg.latest(CHAT, prompt=PROMPT, done_mark=MARK)
    assert got["ok"] and got["result"].endswith(MARK) and got["chat_url"] == CHAT
    assert got["whole_by"] == "mark"
    assert page.did == [("goto", CHAT)], "no click, no key, no typing, no send"
    assert page.draft == "half a thought of the person's own"
    assert bridge.ctx.closed


def test_reading_again_never_hands_over_the_answer_to_an_earlier_message(bridge):
    """The newest message has no answer yet; the answer on the page stands
    above it and is the one before's.  Nothing of it is handed over."""
    for mark in ("", MARK):
        page = ChatPage(answers=["The answer to the message before.\n" + MARK],
                        users=["The message before.", PROMPT])
        page.answered = False
        bridge.open(page)
        got = cg.latest(CHAT, prompt=PROMPT, done_mark=mark)
        assert not got["ok"] and "no answer yet" in got["error"], got
        assert "partial" not in got and got["result"] is None


def test_reading_again_refuses_when_a_newer_message_arrives_while_it_reads(bridge, monkeypatch):
    page = ChatPage(answers=["It fails on wide parcels."], users=[PROMPT])
    bridge.open(page)

    def meanwhile(p, old, limit=None):
        p.users.append("Something sent from another window.")
        p.answered = False
        return True

    monkeypatch.setattr(cg, "_wait_until_settled", meanwhile)
    got = cg.latest(CHAT)
    assert not got["ok"] and "newer message appeared" in got["error"] and "partial" not in got


def test_reading_again_hands_over_only_the_text_that_was_checked(bridge, monkeypatch):
    page = ChatPage(answers=["It fails on wide parcels.\n" + MARK], users=[PROMPT])
    bridge.open(page)
    real = cg._wait_for_mark

    def then_it_goes_on(p, old, mark, limit=None):
        text = real(p, old, mark, limit=limit)
        p.answers[-1] = text + "\nAnd one more case.\n" + MARK
        return text

    monkeypatch.setattr(cg, "_wait_for_mark", then_it_goes_on)
    got = cg.latest(CHAT, done_mark=MARK)
    assert not got["ok"] and "changed after" in got["error"] and got["partial"].endswith(MARK)


def test_a_message_this_app_sent_is_found_again_by_its_mark_alone(bridge):
    """The caller stopped waiting and never learned which chat the message
    went to.  The mark it chose finds the chat."""
    page = ChatPage()
    page.reply = "It fails on wide parcels, and also when"       # read too early: not whole
    bridge.open(page)
    first = cg.ask(PROMPT, done_mark=MARK)
    assert not first["ok"] and first["sent"] == "yes"
    later = ChatPage(answers=["It fails on wide parcels, and also when wet.\n" + MARK], users=[PROMPT])
    bridge.open(later)
    got = cg.latest("", prompt=PROMPT, done_mark=MARK)
    assert got["ok"] and got["chat_url"] == CHAT and got["result"].endswith(MARK)
    assert later.did == [("goto", CHAT)]


def test_reading_by_mark_alone_says_what_it_does_not_know(bridge):
    launched = bridge.launches
    got = cg.latest("", done_mark="DONE-000000")
    assert not got["ok"] and "no message with that closing mark" in got["error"]
    cg._note_send("DONE-111111", "", "no")
    got = cg.latest("", done_mark="DONE-111111")
    assert not got["ok"] and "was not sent" in got["error"] and got["sent"] == "no"
    cg._note_send("DONE-222222", "https://chatgpt.com/?temporary-chat=true", "unknown")
    got = cg.latest("", done_mark="DONE-222222")
    assert not got["ok"] and "no address of its own" in got["error"] and got["sent"] == "unknown"
    assert bridge.launches == launched, "no browser for any of them"


def test_only_so_many_sends_are_remembered_and_none_of_their_text(bridge, monkeypatch):
    monkeypatch.setattr(cg, "_SENDS_KEPT", 3)
    for i in range(5):
        cg._note_send("DONE-00000%d" % i, CHAT, "yes")
    assert list(cg._sends) == ["DONE-000002", "DONE-000003", "DONE-000004"]
    assert all(set(v) == {"chat_url", "sent", "at"} for v in cg._sends.values())
    cg._note_send("", CHAT, "yes")
    assert "" not in cg._sends, "a send without a mark is not remembered"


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
    assert got["whole_by"] == "quiet", "read from the page going quiet, and it says so"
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


def _named(tag, day, n=0, ext="png"):
    """A capture's file name as the bridge writes it: what went wrong, then when."""
    return "%s-%s-%06d.%s" % (tag, day, n, ext)


def test_captures_older_than_a_week_are_removed_and_the_rest_are_capped(bridge, clock):
    now, folder = clock.time(), bridge.captures
    old = [_capture(folder, _named("upload-error", "20251201", i, ext), 8 + i, now)
           for i in range(3) for ext in ("png", "html")]
    recent = [_capture(folder, _named("upload-unconfirmed", "20260101", i, ext), i / 10.0, now)
              for i in range(15) for ext in ("png", "html")]
    other = _capture(folder, "notes-of-mine.txt", 400, now)
    assert cg._prune_debug() is True
    left = sorted(p.name for p in folder.iterdir())
    assert not any(p.exists() for p in old)
    assert other.exists(), "only capture files are ever removed"
    kept = [n for n in left if n != other.name]
    assert len(kept) == cg._DEBUG_KEEP_FILES == 20
    assert kept == sorted(p.name for p in recent[:20]), "the newest are the ones kept"


def test_every_capture_the_bridge_writes_is_named_as_one_it_may_remove(bridge):
    """The names it removes are exactly the names it writes."""
    import inspect
    import re
    tags = set(re.findall(r'_dump_debug\(page, "([^"]+)"\)', inspect.getsource(cg)))
    tags |= set(re.findall(r'give_up\("([^"]+)"', inspect.getsource(cg)))
    assert len(tags) >= 5, tags
    for tag in tags:
        for ext in ("png", "html"):
            assert cg._CAPTURE_NAME.fullmatch(_named(tag, "20260101", 235959, ext)), tag


def test_a_picture_or_page_that_is_not_a_capture_is_never_removed_or_counted(bridge, clock):
    """The folder can hold somebody's own files.  Only a file named as a
    capture is (what went wrong, then when) is the bridge's to remove."""
    now, folder = clock.time(), bridge.captures
    own = [_capture(folder, name, 400, now) for name in (
        "holiday.png", "saved-page.html", "upload-error.png", "upload-error-old0.html",
        "upload-error-20251201-1015.png", "Upload-Error-20251201-101500.png",
        "upload-error-20251201-101500.png.bak", "upload-error-20251201-101500.jpg")]
    mine = [_capture(folder, _named("upload-unconfirmed", "20251201", 101500, ext), 400, now)
            for ext in ("png", "html")]
    recent = [_capture(folder, _named("cloudflare-blocked", "20260101", i), i / 100.0, now) for i in range(25)]
    assert cg._prune_debug() is True
    assert all(p.exists() for p in own), [p.name for p in own if not p.exists()]
    assert not any(p.exists() for p in mine)
    assert sum(p.exists() for p in recent) == cg._DEBUG_KEEP_FILES, "the others are not counted in the cap"


def test_a_capture_that_cannot_be_removed_is_reported_and_no_new_one_is_taken(bridge, clock, monkeypatch, caplog):
    """An old capture that stays is a copy of a page kept past its time: it is
    said, and nothing more is added while it stays."""
    old = _capture(bridge.captures, _named("upload-error", "20251201", 101500, "html"), 9, clock.time())
    real_unlink = type(old).unlink

    def stuck(self, *a, **kw):
        if self.name == old.name:
            raise PermissionError("the file is held open")
        return real_unlink(self, *a, **kw)

    monkeypatch.setattr(type(old), "unlink", stuck)
    with caplog.at_level("WARNING"):
        assert cg._prune_debug() is False
        cg._dump_debug(ChatPage(), "upload-error")
    assert sorted(p.name for p in bridge.captures.iterdir()) == [old.name], "no new capture beside it"
    said = " ".join(r.getMessage() for r in caplog.records)
    assert "could not be removed" in said and "no capture for upload-error" in said
    monkeypatch.setattr(type(old), "unlink", real_unlink)
    assert cg._prune_debug() is True and not old.exists()


def test_old_captures_are_cleared_while_the_app_runs_with_no_chatgpt_use_at_all(bridge, clock):
    """The keeper the web server starts: once at the start and then on its
    own clock, with no status check and no send."""
    old = _capture(bridge.captures, _named("upload-error", "20251201", 101500, "html"), 9, clock.time())
    runs = []

    class Stop:
        def wait(self, seconds):
            runs.append(seconds)
            if len(runs) == 1:
                assert not old.exists(), "cleared at the start, before the first wait"
                _capture(bridge.captures, _named("upload-error", "20251202", 101500), 30, clock.time())
            return len(runs) >= 2

    cg.keep_captures_pruned(Stop(), every=120)
    assert runs == [120, 120]
    assert list(bridge.captures.iterdir()) == [], "and again after the wait"
    assert 3600 <= cg._KEEPER_EVERY_SECONDS <= 24 * 3600


def test_a_failure_while_clearing_never_ends_the_keeper(bridge, monkeypatch):
    calls = []

    def breaks():
        calls.append(1)
        raise RuntimeError("the folder went away")

    monkeypatch.setattr(cg, "_prune_debug", breaks)
    waits = iter([False, False, True])
    cg.keep_captures_pruned(types.SimpleNamespace(wait=lambda s: next(waits)), every=1)
    assert len(calls) == 3


def test_the_web_server_starts_the_keeper_and_a_test_app_does_not():
    """Captures expire whether or not ChatGPT is used: the keeper is started
    with the app, inside the block a test app skips."""
    import inspect

    import web
    source = inspect.getsource(web.create_app)
    start = source.index("keep_captures_pruned")
    guard = source.rfind("if not testing", 0, start)
    assert guard != -1, "started only where a test app starts nothing"
    before = {t.ident for t in threading.enumerate()}
    web.create_app(testing=True)
    assert "chatgpt-capture-keeper" not in [t.name for t in threading.enumerate() if t.ident not in before]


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
    old = _capture(bridge.captures, _named("upload-error", "20251201", 101500, "html"), 9, clock.time())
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


@pytest.mark.parametrize("field", [
    'input[type="email"]', 'input[name="username"]', 'input[autocomplete="username"]',
    'input[type="tel"]', 'input[autocomplete="one-time-code"]', 'input[type="password"]'])
def test_a_sign_in_step_that_asks_for_no_password_is_not_captured_either(bridge, browser, field):
    """Sign-in can open with an email address, a user name or a phone number
    alone, on the chat's own address.  Checked in a real page, so the fields
    the bridge looks for are the ones a browser finds."""
    kind = field[field.index("[") + 1:field.index("]")]           # type="email"
    page = browser.new_page()
    try:
        page.route("https://chatgpt.com/**", lambda r: r.fulfill(
            status=200, content_type="text/html",
            body="<!doctype html><form><input %s></form>" % kind))
        page.goto("https://chatgpt.com/c/1")
        assert cg._maybe_signin_page(page) is True
        cg._dump_debug(page, "ask-error")
        assert not bridge.captures.exists() or list(bridge.captures.iterdir()) == []
        page.route("https://chatgpt.com/**", lambda r: r.fulfill(
            status=200, content_type="text/html",
            body="<!doctype html><form><input type=file><div contenteditable>hi</div></form>"))
        page.goto("https://chatgpt.com/c/2")
        assert cg._maybe_signin_page(page) is False, "a chat page with its upload fields is no sign-in"
    finally:
        page.close()


def _capture_files(bridge):
    return sorted(p.name for p in bridge.captures.iterdir()) if bridge.captures.exists() else []


def test_nothing_is_written_of_a_page_that_turns_into_a_sign_in_while_it_is_copied(bridge):
    """The page is checked, copied, and checked again; the copy reaches the
    disk only after that.  A sign-in that arrives in between is never
    written, which is more than written and removed."""
    page = ChatPage()
    real, state, on_disk = page.locator, {"asks": False}, []

    def content():
        state["asks"] = True                  # the sign-in shows up while the page is copied
        return "<html>a sign-in</html>"

    def locator(sel):
        if sel == cg._SIGNIN_FIELDS and state["asks"]:
            on_disk.append(_capture_files(bridge))
            return Loc([1])
        return real(sel)

    page.content, page.locator = content, locator
    cg._dump_debug(page, "ask-error")
    assert on_disk == [[]], "nothing had been written when the sign-in was seen"
    assert _capture_files(bridge) == []

    moved, seen = ChatPage(), []

    def shot(path="", **kw):
        seen.append(_capture_files(bridge))
        moved.url = "https://chatgpt.com/c/another-chat"      # it went elsewhere meanwhile
        return b"png"

    moved.screenshot = shot
    cg._dump_debug(moved, "ask-error")
    assert seen == [[]] and _capture_files(bridge) == []


def test_a_copy_that_itself_shows_a_sign_in_field_is_not_written(bridge):
    """The page said no and says no again, and the copy taken in between
    shows a password field all the same: the copy is what would be kept."""
    for field in ('type="password"', "type=email", "name='username'", 'autocomplete="one-time-code"',
                  'TYPE="tel"'):
        page = ChatPage()
        page.content = lambda field=field: "<html><form><input class=x %s></form></html>" % field
        cg._dump_debug(page, "ask-error")
        assert _capture_files(bridge) == [], field
    plain = ChatPage()
    plain.content = lambda: '<html><input type="file"><p>type="password" in an answer\'s text</p></html>'
    cg._dump_debug(plain, "ask-error")
    assert len(_capture_files(bridge)) == 2, "a chat page with its upload field is still captured"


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
    r = client.post("/api/chatgpt/latest", json={"done_mark": MARK})
    assert r.status_code == 502 and seen["latest"] == ("", "", MARK), "a mark alone names the chat"


@pytest.mark.parametrize("wrong", [False, 0, [], {}, 0.0])
def test_a_value_that_is_not_text_is_a_wrong_request_never_a_value_left_out(client, monkeypatch, wrong):
    """false, 0 and an empty list are not "no mark": read that way, they would
    switch off the very check they were sent for."""
    called = []
    monkeypatch.setattr(cg, "ask", lambda *a, **kw: called.append("ask") or {"ok": True})
    monkeypatch.setattr(cg, "latest", lambda *a, **kw: called.append("latest") or {"ok": True})
    for key in ("done_mark", "chat_url"):
        r = client.post("/api/chatgpt/ask", json={"prompt": PROMPT, key: wrong})
        assert r.status_code == 400 and key in r.get_json()["error"], (key, wrong)
    for key in ("done_mark", "chat_url", "prompt"):
        r = client.post("/api/chatgpt/latest", json={"chat_url": CHAT, key: wrong})
        assert r.status_code == 400, (key, wrong)
    assert client.post("/api/chatgpt/ask", json={"prompt": wrong}).status_code == 400
    assert called == [], "nothing reached the browser"


def test_a_value_left_out_or_null_is_a_value_left_out(client, monkeypatch):
    seen = []
    monkeypatch.setattr(cg, "ask", lambda prompt, files=None, chat_url="", done_mark="":
                        seen.append((chat_url, done_mark)) or {"ok": True, "result": "x"})
    assert client.post("/api/chatgpt/ask", json={"prompt": PROMPT, "done_mark": None,
                                                 "chat_url": None}).status_code == 200
    assert client.post("/api/chatgpt/ask", json={"prompt": PROMPT}).status_code == 200
    assert seen == [("", ""), ("", "")]


def test_the_read_route_is_the_owner_s_alone(client):
    """A page from another site, or a request the preview proxy relays, is
    refused before anything is read."""
    r = client.post("/api/chatgpt/latest", json={"chat_url": CHAT},
                    headers={"Origin": "https://elsewhere.example"})
    assert r.status_code == 403
    r = client.post("/api/chatgpt/latest", json={"chat_url": CHAT},
                    headers={"X-Forwarded-For": "100.64.0.9"})
    assert r.status_code == 403


# ── Which chat is on the page ────────────────────────────────────────────

OTHER_CHAT = "https://chatgpt.com/c/99999999-8888-7777-6666-555555555555"


def test_reading_again_refuses_a_chat_other_than_the_one_asked_for(bridge):
    """ChatGPT may open another chat when the one asked for is gone.  Its
    answer is not this chat's, whole or in part."""
    page = ChatPage(answers=["An answer in some other chat."], users=["Its question."])
    page.lands = OTHER_CHAT
    bridge.open(page)
    got = cg.latest(CHAT)
    assert not got["ok"] and "another chat" in got["error"] and "partial" not in got, got
    assert got["result"] is None


def test_reading_again_refuses_when_the_page_moves_to_another_chat_while_it_reads(bridge, monkeypatch):
    page = ChatPage(answers=["It fails on wide parcels."], users=[PROMPT])
    bridge.open(page)

    def meanwhile(p, old, limit=None):
        p.url = OTHER_CHAT
        return True

    monkeypatch.setattr(cg, "_wait_until_settled", meanwhile)
    got = cg.latest(CHAT)
    assert not got["ok"] and "another chat" in got["error"] and "partial" not in got, got


def test_the_same_chat_under_another_spelling_of_its_address_is_the_same_chat(bridge):
    for shown in (CHAT + "?model=auto", CHAT + "/", CHAT.replace("/c/", "/g/g-p-made-up-project/c/")):
        page = ChatPage(answers=["It fails on wide parcels."], users=[PROMPT])
        page.lands = shown
        bridge.open(page)
        assert cg.latest(CHAT)["ok"], shown
    assert cg._chat_id(CHAT) == "11111111-2222-3333-4444-555555555555"
    assert cg._chat_id("https://chatgpt.com/") == "" and cg._chat_id("not an address") == ""


def test_a_message_is_never_typed_into_a_chat_other_than_the_one_given(bridge):
    page = ChatPage()
    page.lands = OTHER_CHAT
    bridge.open(page)
    got = cg.ask(PROMPT, chat_url=CHAT)
    assert not got["ok"] and got["sent"] == "no" and "another chat" in got["error"], got
    assert "type" not in page.did and not page.sent


def test_a_message_is_not_sent_once_the_page_has_left_the_chat_given(bridge, monkeypatch):
    page = ChatPage()
    bridge.open(page)
    real = cg._newest_text

    def then_it_moves(loc):
        page.url = OTHER_CHAT                 # the page went elsewhere after the text was typed
        return real(loc)

    monkeypatch.setattr(cg, "_newest_text", then_it_moves)
    got = cg.ask(PROMPT, chat_url=CHAT)
    assert not got["ok"] and got["sent"] == "no" and "another chat" in got["error"], got
    assert "press-send" not in page.did and "key:Enter" not in page.did


# ── A name that runs on is a longer name ─────────────────────────────────

def test_a_name_that_runs_on_in_the_same_piece_of_text_is_a_longer_name(bridge, notes):
    count = lambda text: cg._name_counts(["notes.txt"], text)["notes.txt"]
    for longer in ("notes.txtx", "notes.txt-old", "notes.txt_v2", "notes.txt2", "notes.txté",
                   "notes.txt.bak", "my notes.txt-old"):
        assert count(longer) == 0, longer
    for own in ("notes.txt", "notes.txt" + cg._PIECE + "document", "notes.txt remove",
                "notes.txt" + cg._PIECE + " 12 kb", "notes.txt.", "(notes.txt)", "x notes.txt, y"):
        assert count(own) == 1, own
    page = ChatPage()
    page.attach = lambda files: "notes.txt-old"
    bridge.open(page)
    got = cg.ask(PROMPT, files=[notes])
    assert not got["ok"] and "notes.txt" in got["error"] and not page.sent


# ── Whose answer it is, checked again after the wait ─────────────────────

def test_reading_again_checks_whose_answer_it_is_again_after_the_wait(bridge, monkeypatch):
    """A newer message and its answer both arrive while the read waits: the
    order on the page is right again, and the answer is another message's."""
    page = ChatPage(answers=["It fails on wide parcels."], users=[PROMPT])
    bridge.open(page)

    def meanwhile(p, old, limit=None):
        p.users.append("Something else, sent from another window.")
        p.answers.append("An answer to that something else.")
        return True

    monkeypatch.setattr(cg, "_wait_until_settled", meanwhile)
    got = cg.latest(CHAT, prompt=PROMPT)
    assert not got["ok"] and got["result"] is None and "partial" not in got, got


def test_reading_again_hands_over_no_part_of_an_answer_once_the_chat_moved_on(bridge, monkeypatch):
    page = ChatPage(answers=["It fails on wide parcels, and also when"], users=[PROMPT])
    bridge.open(page)

    def meanwhile(p, old, mark, limit=None):
        p.users.append("Something else, sent from another window.")
        p.answers.append("An answer to that something else.")
        return ""

    monkeypatch.setattr(cg, "_wait_for_mark", meanwhile)
    got = cg.latest(CHAT, prompt=PROMPT, done_mark=MARK)
    assert not got["ok"] and "partial" not in got, got


def test_reading_again_on_a_page_that_marks_no_message_as_yours_needs_the_answer_s_own_mark(bridge):
    def page_with(answer):
        page = ChatPage(answers=[answer], users=[PROMPT])
        page.users_marked = False
        bridge.open(page)

    page_with("Some answer.")
    got = cg.latest(CHAT)
    assert not got["ok"] and "could not be tied" in got["error"] and "partial" not in got, got
    page_with("It fails on wide parcels.\n" + MARK)
    assert cg.latest(CHAT, done_mark=MARK)["ok"]
    page_with("Some answer that ends without the mark.")
    got = cg.latest(CHAT, done_mark=MARK)
    assert not got["ok"] and "partial" not in got, "an answer tied to nothing is not handed over in part"


# ── What a refused send leaves in the box ────────────────────────────────

def test_files_are_not_taken_out_of_a_box_whose_text_is_no_longer_this_message(bridge, notes):
    """The person typed over the message while the files were taken in: the
    box is theirs now, and nothing in it is removed."""
    own = "A thought of the person's own, typed while the files were being taken in."
    page = ChatPage()

    def attach(files):
        page.draft = own
        return "notes.txt upload failed"

    page.attach = attach
    bridge.open(page)
    got = cg.ask(PROMPT, files=[notes])
    assert not got["ok"] and got["sent"] == "no"
    assert "remove-file" not in page.did and page.draft == own and "key:Delete" not in page.did
    assert "could not be taken out" in got["error"]


def test_a_failure_before_the_send_takes_this_message_s_files_out_too(bridge, notes, monkeypatch):
    """Not only a refusal the bridge chose: a failure it did not expect, before
    anything was sent, leaves neither the text nor the files behind, and says
    so when it could not take them out."""
    real, looks = cg._attach_state, []

    def breaks_on_the_last_look(p, names, before):
        looks.append(1)
        if len(looks) > cg._ATTACH_SEEN_TWICE:
            raise RuntimeError("the page closed")
        return real(p, names, before)

    monkeypatch.setattr(cg, "_attach_state", breaks_on_the_last_look)
    page = ChatPage()
    bridge.open(page)
    got = cg.ask(PROMPT, files=[notes])
    assert not got["ok"] and got["sent"] == "no" and got["error"].endswith("Nothing was sent."), got
    assert page.draft == "" and page.shown == "" and "remove-file" in page.did

    stuck = ChatPage()
    stuck.removable = False
    bridge.open(stuck)
    looks.clear()
    got = cg.ask(PROMPT, files=[notes])
    assert got["sent"] == "no" and "files could not be taken out" in got["error"], got


# ── Every wait is cut to what the call has left ──────────────────────────

def test_putting_the_files_in_never_waits_longer_than_the_call_has_left(clock, notes):
    page, waits = ChatPage(), []
    real = page.locator

    def locator(sel):
        if sel == cg.SEL_FILE_INPUT:
            return Loc([types.SimpleNamespace(
                set_input_files=lambda files, timeout=0, **kw: waits.append(timeout) or page._files("any", files))])
        return real(sel)

    page.locator = locator
    assert cg._upload_files(page, [notes], "", limit=4) == ""
    assert waits and 0 < waits[0] <= 4000, waits


def test_the_wait_for_the_site_s_own_check_is_cut_to_what_is_left(clock, monkeypatch):
    monkeypatch.setattr(cg, "_cloudflare_present", lambda page: True)
    started = clock.t
    assert cg._wait_cloudflare_clear(ChatPage(), limit=3) is False
    assert clock.t - started <= 4, clock.t - started


def test_a_read_that_waited_long_for_its_turn_cuts_its_page_waits_to_what_is_left(bridge, clock, monkeypatch):
    class SlowTurn:
        def acquire(self, timeout=-1):
            clock.sleep(min(timeout, cg._ASK_BUDGET_SECONDS - 5))
            return True

        def release(self):
            pass

    monkeypatch.setattr(cg, "_LOCK_ACQUIRE_TIMEOUT", cg._ASK_BUDGET_SECONDS)
    monkeypatch.setattr(cg, "_PROFILE_LOCK", SlowTurn())
    page, waits = ChatPage(answers=["It fails on wide parcels.\n" + MARK], users=[PROMPT]), []
    page.goto = lambda url, timeout=0, **kw: waits.append(("goto", timeout))
    page.wait_for_selector = lambda sel, timeout=0, **kw: waits.append(("box", timeout))
    bridge.open(page)
    cg.latest(CHAT, done_mark=MARK)
    assert waits and all(0 < t <= 5000 for _, t in waits), waits


def test_the_time_left_is_looked_at_right_before_the_one_action(bridge, clock, monkeypatch):
    """The last looks before the send take time too.  When they used up what
    was left, nothing is pressed."""
    page = ChatPage()
    bridge.open(page)
    real = cg._newest_text

    def slow(loc):
        clock.sleep(cg._ASK_BUDGET_SECONDS)
        return real(loc)

    monkeypatch.setattr(cg, "_newest_text", slow)
    got = cg.ask(PROMPT)
    assert not got["ok"] and got["sent"] == "no" and "ran out" in got["error"], got
    assert "press-send" not in page.did and "key:Enter" not in page.did


# ── A closing mark names one message ─────────────────────────────────────

def test_a_closing_mark_is_used_for_one_message_only(bridge):
    """The mark is how a send is found again.  A second message under the
    same mark would take the first one's place, so it is not sent."""
    first = ChatPage()
    first.reply = "It fails on wide parcels.\n" + MARK
    bridge.open(first)
    assert cg.ask(PROMPT, done_mark=MARK)["ok"]
    second = ChatPage()
    bridge.open(second)
    got = cg.ask(PROMPT, done_mark=MARK)
    assert not got["ok"] and "already" in got["error"], got
    assert got["sent"] == "yes" and got["chat_url"] == CHAT, "it says where the first one stands"
    assert "type" not in second.did and not second.sent


def test_a_mark_whose_message_may_have_gone_out_is_not_used_again_either(bridge):
    cg._note_send(MARK, CHAT, "unknown")
    page = ChatPage()
    bridge.open(page)
    got = cg.ask(PROMPT, done_mark=MARK)
    assert not got["ok"] and got["sent"] == "unknown" and not page.sent and "type" not in page.did


def test_a_mark_whose_message_was_not_sent_may_be_used_again(bridge):
    cg._note_send(MARK, "", "no")             # on record, as a message that did not go out
    page = ChatPage()
    page.send_ready = False
    bridge.open(page)
    got = cg.ask(PROMPT, done_mark=MARK)
    assert got["sent"] == "no" and "not ready" in got["error"], got
    again = ChatPage()
    again.reply = "It fails on wide parcels.\n" + MARK
    bridge.open(again)
    assert cg.ask(PROMPT, done_mark=MARK)["ok"]


# ── The record of sends ──────────────────────────────────────────────────

def test_a_read_by_mark_looks_the_chat_up_once_it_has_its_turn(bridge, monkeypatch):
    """The read arrives while the send is still at work and has no address
    yet.  It waits its turn and looks the chat up after."""
    cg._note_send(MARK, "", "unknown")

    class Turn:
        def acquire(self, timeout=-1):
            cg._note_send(MARK, CHAT, "yes")       # the send finished meanwhile
            return True

        def release(self):
            pass

    monkeypatch.setattr(cg, "_PROFILE_LOCK", Turn())
    page = ChatPage(answers=["It fails on wide parcels.\n" + MARK], users=[PROMPT])
    bridge.open(page)
    got = cg.latest("", done_mark=MARK)
    assert got["ok"] and got["chat_url"] == CHAT, got


def test_the_record_of_sends_is_read_and_written_under_one_lock(bridge, monkeypatch):
    held = []

    class Lock:
        def __enter__(self):
            held.append("in")

        def __exit__(self, *a):
            held.append("out")

    monkeypatch.setattr(cg, "_SENDS_LOCK", Lock())
    cg._note_send(MARK, CHAT, "yes")
    assert held == ["in", "out"]
    assert cg._sent_record(MARK)["chat_url"] == CHAT and held == ["in", "out"] * 2


def test_a_send_is_found_again_by_its_mark_after_the_app_restarted(bridge, monkeypatch, tmp_path):
    """A restart is when a caller loses its answer.  The address and state of
    each send are kept in a file, so the mark still finds the chat."""
    kept = tmp_path / "kept" / "sends.json"
    monkeypatch.setenv("VIBENODE_CHATGPT_SENDS_FILE", str(kept))
    page = ChatPage()
    page.reply = "It fails on wide parcels, and also when"       # read too early: not whole
    bridge.open(page)
    first = cg.ask(PROMPT, done_mark=MARK)
    assert not first["ok"] and first["sent"] == "yes"
    monkeypatch.setattr(cg, "_sends", {})                        # the app restarted
    later = ChatPage(answers=["It fails on wide parcels, and also when wet.\n" + MARK], users=[PROMPT])
    bridge.open(later)
    got = cg.latest("", done_mark=MARK)
    assert got["ok"] and got["chat_url"] == CHAT and later.did == [("goto", CHAT)], got
    monkeypatch.setattr(cg, "_sends", {})
    again = ChatPage()
    bridge.open(again)
    assert "already" in cg.ask(PROMPT, done_mark=MARK)["error"] and "type" not in again.did


def test_the_file_of_sends_holds_addresses_and_states_only_and_is_capped(bridge, monkeypatch, tmp_path):
    import json
    kept = tmp_path / "sends.json"
    monkeypatch.setenv("VIBENODE_CHATGPT_SENDS_FILE", str(kept))
    monkeypatch.setattr(cg, "_SENDS_KEPT", 3)
    for i in range(5):
        cg._note_send("DONE-00000%d" % i, CHAT, "yes")
    data = json.loads(kept.read_text())
    assert sorted(data) == ["DONE-000002", "DONE-000003", "DONE-000004"]
    assert all(set(v) == {"chat_url", "sent", "at"} for v in data.values())
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith("sends")] == ["sends.json"], "no half-written file"


def test_a_line_in_the_file_of_sends_that_is_no_record_is_none_and_breaks_nothing(bridge, monkeypatch, tmp_path):
    import json
    kept = tmp_path / "sends.json"
    monkeypatch.setenv("VIBENODE_CHATGPT_SENDS_FILE", str(kept))
    for odd in (json.dumps({MARK: "yes"}),
                json.dumps({MARK: {"chat_url": 5, "sent": "yes", "at": 1}}),
                json.dumps({MARK: {"chat_url": CHAT, "sent": "perhaps", "at": 1}})):
        kept.write_text(odd)
        monkeypatch.setattr(cg, "_sends", {})
        assert cg._sent_record(MARK) is None, odd
    cg._note_send(MARK, CHAT, "yes")
    assert json.loads(kept.read_text())[MARK]["sent"] == "yes"
    kept.unlink()
    monkeypatch.setattr(cg, "_sends", {})
    assert cg._sent_record(MARK) is None, "no file is no record, and that is no fault"


def test_a_record_of_sends_that_cannot_be_read_stops_marked_sends_and_is_never_written_over(
        bridge, monkeypatch, tmp_path):
    """A file that is there and cannot be read is not "no record": the marks
    in it may have been used.  A message with a mark is not sent, a read by
    mark alone says so, and the file is left exactly as it is."""
    kept = tmp_path / "sends.json"
    monkeypatch.setenv("VIBENODE_CHATGPT_SENDS_FILE", str(kept))
    for broken in ("{ not json", "[1, 2]", '"some text"'):
        kept.write_text(broken)
        monkeypatch.setattr(cg, "_sends", {})
        page = ChatPage()
        bridge.open(page)
        got = cg.ask(PROMPT, done_mark=MARK)
        assert not got["ok"] and got["sent"] == "no" and "cannot be read" in got["error"], (broken, got)
        assert "type" not in page.did and not page.sent
        got = cg.latest("", done_mark=MARK)
        assert not got["ok"] and "cannot be read" in got["error"], (broken, got)
        cg._note_send(MARK, CHAT, "yes")
        assert kept.read_text() == broken, "what cannot be read is never written over"
    unmarked = ChatPage()
    bridge.open(unmarked)
    assert cg.ask(PROMPT.replace(MARK, "the end"))["ok"], "a message without a mark needs no record"


def test_a_record_of_sends_that_cannot_be_opened_is_not_no_record(bridge, monkeypatch, tmp_path):
    """Something stands where the record is kept and cannot be opened as a
    file.  That is not "no file": what was on record is unknown."""
    kept = tmp_path / "sends.json"
    kept.mkdir()
    monkeypatch.setenv("VIBENODE_CHATGPT_SENDS_FILE", str(kept))
    page = ChatPage()
    bridge.open(page)
    got = cg.ask(PROMPT, done_mark=MARK)
    assert not got["ok"] and got["sent"] == "no" and "cannot be read" in got["error"], got
    assert "type" not in page.did and not page.sent
    got = cg.latest("", done_mark=MARK)
    assert not got["ok"] and "cannot be read" in got["error"], got


def test_a_marked_message_is_not_sent_when_its_record_cannot_be_kept(bridge, monkeypatch, tmp_path):
    """The record is what stops a second message under the same mark after
    the app restarted.  When it cannot be written, nothing is sent, and the
    mark is not held against a message that never went out."""
    in_the_way = tmp_path / "a-file-where-the-folder-should-be"
    in_the_way.write_text("x")
    monkeypatch.setenv("VIBENODE_CHATGPT_SENDS_FILE", str(in_the_way / "sends.json"))
    page = ChatPage()
    bridge.open(page)
    got = cg.ask(PROMPT, done_mark=MARK)
    assert not got["ok"] and got["sent"] == "no" and "record of sends" in got["error"], got
    assert got["error"].rstrip().endswith("Nothing was sent.") and not page.sent
    assert "press-send" not in page.did and "key:Enter" not in page.did
    assert page.draft == "", "the text it typed is taken out again"
    assert cg._sends == {}, "and the mark is free"
    unmarked = ChatPage()
    bridge.open(unmarked)
    assert cg.ask(PROMPT.replace(MARK, "the end"))["ok"], "a message without a mark needs no record"


def test_with_the_file_switched_off_sends_are_remembered_in_memory_only(bridge, monkeypatch, tmp_path):
    assert cg._sends_file() is None, "the suite's own setting"
    cg._note_send(MARK, CHAT, "yes")
    assert cg._sent_record(MARK)["chat_url"] == CHAT
    monkeypatch.delenv("VIBENODE_CHATGPT_SENDS_FILE")
    assert cg._sends_file() == cg._SENDS_FILE and cg._SENDS_FILE.parent.name == "data"


def test_the_suite_never_writes_the_machine_s_own_record_of_sends():
    """tests/conftest.py switches the file off for every test."""
    assert os.environ.get("VIBENODE_CHATGPT_SENDS_FILE") == "0"


# ── Captures: a week at most, room made first, only the bridge's own ─────

def test_no_capture_is_kept_past_a_week_between_two_clearings(bridge, clock):
    """Old captures are cleared every so often.  One that would pass a week
    before the next clearing goes now."""
    now, every = clock.time(), cg._KEEPER_EVERY_SECONDS
    week = cg._DEBUG_KEEP_DAYS * 86400
    soon = _capture(bridge.captures, _named("upload-error", "20251201", 1), (week - every / 2) / 86400, now)
    fine = _capture(bridge.captures, _named("upload-error", "20251201", 2), (week - 2 * every) / 86400, now)
    assert cg._prune_debug() is True
    assert not soon.exists() and fine.exists()
    assert every <= 3600, "so a capture goes within the last hour of its week"


def test_a_capture_that_cannot_be_looked_at_is_reported(bridge, clock, monkeypatch, caplog):
    old = _capture(bridge.captures, _named("upload-error", "20251201", 101500, "html"), 9, clock.time())
    real = type(old).lstat

    def unreadable(self, *a, **kw):
        if self.name == old.name:
            raise PermissionError("no leave to look at it")
        return real(self, *a, **kw)

    monkeypatch.setattr(type(old), "lstat", unreadable)
    with caplog.at_level("WARNING"):
        assert cg._prune_debug() is False, "its age is not known, so the folder may hold more than it may"
    assert "could not be looked at" in " ".join(r.getMessage() for r in caplog.records)


def test_room_is_made_before_a_new_capture_is_written(bridge, clock, monkeypatch):
    now = clock.time()
    for i in range(cg._DEBUG_KEEP_FILES):
        _capture(bridge.captures, _named("upload-error", "20260101", i), (i + 1) / 1000.0, now)
    most, real = [], cg._write_capture

    def counted(path, data):
        most.append(len(_capture_files(bridge)))
        return real(path, data)

    monkeypatch.setattr(cg, "_write_capture", counted)
    cg._dump_debug(ChatPage(), "ask-error")
    assert most == [cg._DEBUG_KEEP_FILES - 2, cg._DEBUG_KEEP_FILES - 1], most
    assert len(_capture_files(bridge)) == cg._DEBUG_KEEP_FILES


def test_only_the_kinds_of_capture_the_bridge_takes_are_ever_removed(bridge, clock, caplog):
    """A file of somebody's own that happens to be named like a capture, with
    a date and a time, is not one: the kinds the bridge takes are listed."""
    now, folder = clock.time(), bridge.captures
    own = [_capture(folder, _named(tag, "20251201", 101500, ext), 400, now)
           for tag in ("family-photo", "error", "ask", "ask-errors") for ext in ("png", "html")]
    mine = [_capture(folder, _named(tag, "20251201", 101500), 400, now) for tag in cg._CAPTURE_TAGS]
    assert cg._prune_debug() is True
    assert all(p.exists() for p in own) and not any(p.exists() for p in mine)
    with caplog.at_level("WARNING"):
        cg._dump_debug(ChatPage(), "some-new-kind")
    assert [p.name for p in folder.iterdir() if "some-new-kind" in p.name] == []
    assert "some-new-kind" in " ".join(r.getMessage() for r in caplog.records)


# -- a message that opens with its closing mark --------------------------------

def test_a_message_that_opens_with_its_mark_is_told_from_one_that_reads_the_same_after_it(bridge):
    """Two messages of one chat that differ only in their closing marks.  When
    each opens with its mark, the opening that ties an answer to a message
    holds the mark, so the answer to the earlier one is never handed over as
    the later one's, in whole or in part."""
    earlier, later = "DONE-aaaa1111", "DONE-bbbb2222"
    body = "\nReview the parcel sorter change and say what fails. " * 3
    page = ChatPage(answers=["It fails on wide parcels.\n" + earlier],
                    users=[earlier + body + earlier])
    bridge.open(page)
    got = cg.latest(CHAT, prompt=later + body + later, done_mark=later)
    assert not got["ok"] and "not the one given" in got["error"], got
    assert "partial" not in got and got["result"] is None
    assert len(earlier) < cg._PROMPT_HEAD_CHARS


# -- The last looks before the one action --------------------------------------

def test_a_file_dropped_while_the_send_button_was_waited_for_stops_the_send(bridge, notes, monkeypatch):
    """Waiting for the button takes time.  The files are looked at after it,
    as the last thing before the press."""
    page = ChatPage()
    bridge.open(page)
    real = cg._send_ready

    def ready_and_meanwhile(p, limit=None):
        ok = real(p, limit=limit)
        p.shown = ""                          # the box dropped the file meanwhile
        return ok

    monkeypatch.setattr(cg, "_send_ready", ready_and_meanwhile)
    got = cg.ask(PROMPT, files=[notes], done_mark=MARK)
    assert not got["ok"] and got["sent"] == "no" and "notes.txt" in got["error"], got
    assert not page.sent and "press-send" not in page.did
    assert (cg._sent_record(MARK) or {"sent": "no"})["sent"] == "no", "the mark is free again"


def test_a_message_with_files_is_never_sent_by_enter(bridge, notes):
    """Only a ready send button says the files are in.  A page with no send
    button sends no message that has files."""
    page = ChatPage()
    page.send_button = False
    bridge.open(page)
    got = cg.ask(PROMPT, files=[notes])
    assert not got["ok"] and got["sent"] == "no" and "key:Enter" not in page.did and page.users == []


def test_the_press_never_waits_longer_than_the_call_has_left(bridge, clock, monkeypatch):
    class SlowTurn:
        def acquire(self, timeout=-1):
            clock.sleep(min(timeout, cg._ASK_BUDGET_SECONDS - 2))
            return True

        def release(self):
            pass

    monkeypatch.setattr(cg, "_LOCK_ACQUIRE_TIMEOUT", cg._ASK_BUDGET_SECONDS)
    monkeypatch.setattr(cg, "_PROFILE_LOCK", SlowTurn())
    page, waits = ChatPage(), []
    real = page._press_send
    page._press_send = lambda timeout=0, **kw: (waits.append(timeout), real())[1]
    bridge.open(page)
    cg.ask(PROMPT)
    assert waits and 0 < waits[0] <= 2000, waits


def test_no_message_is_sent_when_keeping_its_record_used_up_the_time(bridge, clock, monkeypatch):
    real = cg._write_sends_file

    def slow(record):
        clock.sleep(cg._ASK_BUDGET_SECONDS)
        return real(record)

    monkeypatch.setattr(cg, "_write_sends_file", slow)
    page = ChatPage()
    bridge.open(page)
    got = cg.ask(PROMPT, done_mark=MARK)
    assert not got["ok"] and got["sent"] == "no" and "ran out" in got["error"], got
    assert "press-send" not in page.did and "key:Enter" not in page.did
    assert (cg._sent_record(MARK) or {"sent": "no"})["sent"] == "no", "the mark is free again"


# -- Which site and which chat the page is on ----------------------------------

def test_the_same_chat_id_on_another_site_is_not_the_chat(bridge):
    elsewhere = CHAT.replace("https://chatgpt.com/", "https://chatgpt.com.example/")
    assert cg._chat_id(elsewhere) == "" and cg._chat_id(CHAT.replace("https:", "http:")) == ""
    page = ChatPage(answers=["An answer on some other site."], users=[PROMPT])
    page.lands = elsewhere
    bridge.open(page)
    got = cg.latest(CHAT)
    assert not got["ok"] and "partial" not in got and "not ChatGPT's" in got["error"], got
    page = ChatPage()
    page.lands = elsewhere
    bridge.open(page)
    got = cg.ask(PROMPT, chat_url=CHAT)
    assert not got["ok"] and got["sent"] == "no" and "type" not in page.did, got
    fresh = ChatPage()
    fresh.lands = "https://chatgpt.com.example/"
    bridge.open(fresh)
    got = cg.ask(PROMPT)                      # a new chat has no id to compare; the site still counts
    assert not got["ok"] and got["sent"] == "no" and "type" not in fresh.did, got


def test_an_answer_is_not_read_from_a_chat_the_page_moved_to_after_the_send(bridge, monkeypatch):
    """The message is out and the page then shows another chat.  What stands
    there is not this message's answer, and the chat named is still the one
    the message went to."""
    page = ChatPage()
    bridge.open(page)

    def meanwhile(p, old, limit=None):
        p.url = OTHER_CHAT
        p.answers.append("An answer in some other chat.")
        return True

    monkeypatch.setattr(cg, "_wait_until_settled", meanwhile)
    got = cg.ask(PROMPT, chat_url=CHAT)
    assert not got["ok"] and got["result"] is None and not got.get("partial"), got
    assert got["sent"] == "yes" and got["chat_url"] == CHAT and "another chat" in got["error"], got


def test_a_message_in_another_chat_is_no_sign_that_a_failed_press_went_out(bridge):
    """The press reports a failure and the page then shows another chat,
    one that holds a message opening like this one.  That says nothing about
    this message: it is not called sent, and the chat named is its own."""
    page = ChatPage()
    page.press = "fails-unsent"
    real_press = page._press_send

    def press(**kw):
        try:
            real_press(**kw)
        finally:
            page.url = OTHER_CHAT
            page.users.append(PROMPT)

    page._press_send = press
    bridge.open(page)
    got = cg.ask(PROMPT, done_mark=MARK)
    assert not got["ok"] and got["sent"] == "unknown" and got["chat_url"] == CHAT, got
    assert page.did.count("press-send") == 1 and "key:Enter" not in page.did


def test_a_message_seen_in_its_chat_after_a_failed_press_stays_sent_when_the_page_then_moves(
        bridge, monkeypatch):
    """The press reports a failure, the chat shows the message, and then the
    page goes to another chat.  The message was seen in its own chat: it is
    sent, and nothing that happens on the other page takes that back."""
    page = ChatPage()
    page.press = "fails-after-sending"
    real = cg._went_out

    def went_out(p, *a, **kw):
        seen = real(p, *a, **kw)
        p.url = OTHER_CHAT
        return seen

    monkeypatch.setattr(cg, "_went_out", went_out)
    bridge.open(page)
    got = cg.ask(PROMPT, chat_url=CHAT, done_mark=MARK)
    assert not got["ok"] and got["sent"] == "yes" and got["chat_url"] == CHAT, got
    assert cg._sent_record(MARK)["sent"] == "yes"


def test_a_new_chat_is_held_to_the_address_it_was_given_once_the_message_was_in(bridge, monkeypatch):
    page = ChatPage()
    page.url = "https://chatgpt.com/"         # a new chat has no address of its own yet
    real_send = page._send

    def send(how):
        real_send(how)
        page.url = CHAT                       # it gets one when the message is in

    page._send = send

    def meanwhile(p, old, limit=None):
        p.url = OTHER_CHAT
        return True

    monkeypatch.setattr(cg, "_wait_until_settled", meanwhile)
    bridge.open(page)
    got = cg.ask(PROMPT)
    assert not got["ok"] and got["chat_url"] == CHAT and "another chat" in got["error"], got


def test_nothing_is_taken_out_of_the_box_of_a_chat_the_page_moved_to(bridge, notes, monkeypatch):
    """The page left the chat given before the send.  The message box now on
    screen belongs to another chat: nothing in it is deleted or removed."""
    for fails in (False, True):
        page = ChatPage()
        bridge.open(page)
        real = cg._newest_text

        def then_it_moves(loc, page=page, fails=fails):
            page.url = OTHER_CHAT
            if fails:
                raise RuntimeError("the page closed")
            return real(loc)

        monkeypatch.setattr(cg, "_newest_text", then_it_moves)
        got = cg.ask(PROMPT, files=[notes], chat_url=CHAT)
        monkeypatch.setattr(cg, "_newest_text", real)
        assert not got["ok"] and got["sent"] == "no", got
        assert "key:Delete" not in page.did and "remove-file" not in page.did, (fails, page.did)
        assert page.draft == PROMPT and "left as it is" in got["error"], got


# -- A read by mark alone -------------------------------------------------------

def test_reading_by_mark_alone_hands_over_no_part_of_another_message_s_answer(bridge):
    """Message A went out under its mark.  A newer message and its answer are
    now the chat's last.  A read by A's mark finds that answer, which does
    not end with A's mark: it is not A's, in whole or in part."""
    page = ChatPage(answers=["The answer to A.\n" + MARK, "An answer to B."],
                    users=["Message A. End with " + MARK, "Message B, sent later from another window."])
    bridge.open(page)
    got = cg.latest(CHAT, done_mark=MARK)
    assert not got["ok"] and "partial" not in got and got["result"] is None, got
    own = ChatPage(answers=["It fails on wide parcels, and also when"], users=[PROMPT])
    bridge.open(own)
    got = cg.latest(CHAT, done_mark=MARK)
    assert not got["ok"] and got["partial"], "the newest message shows the mark: its unfinished answer is its own"


# -- A capture is a new file of this call's own ---------------------------------

def _next_capture(clock, tag, ext):
    day, n = clock.strftime("%Y%m%d-%H%M%S").split("-")
    return _named(tag, day, int(n), ext)


def test_a_capture_is_never_written_over_a_file_that_is_there(bridge, clock):
    """Two captures in one second get the same name.  The one that is there
    stays as it is, and the half of the pair this call wrote is taken out."""
    folder = bridge.captures
    folder.mkdir(parents=True)
    theirs = folder / _next_capture(clock, "ask-error", "html")
    theirs.write_text("an earlier capture")
    cg._dump_debug(ChatPage(), "ask-error")
    assert theirs.read_text() == "an earlier capture"
    assert _capture_files(bridge) == [theirs.name]


def test_a_capture_is_never_written_through_a_link(bridge, clock, tmp_path):
    folder = bridge.captures
    folder.mkdir(parents=True)
    outside = tmp_path / "elsewhere.png"
    outside.write_text("kept")
    link = folder / _next_capture(clock, "ask-error", "png")
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("links are not available here")
    cg._dump_debug(ChatPage(), "ask-error")
    assert outside.read_text() == "kept" and link.is_symlink()
    assert _capture_files(bridge) == [link.name]


def test_a_capture_file_that_could_not_be_finished_is_taken_out_again(bridge):
    folder = bridge.captures
    folder.mkdir(parents=True)
    half = folder / "half.png"
    with pytest.raises(TypeError):
        cg._write_capture(half, "text where bytes are needed")
    assert not half.exists() and list(folder.iterdir()) == []


@pytest.mark.skipif(os.name == "nt", reason="file modes are POSIX")
def test_a_capture_is_readable_by_its_owner_only(bridge):
    cg._dump_debug(ChatPage(), "ask-error")
    made = list(bridge.captures.iterdir())
    assert len(made) == 2 and all(p.stat().st_mode & 0o077 == 0 for p in made)


def test_a_sign_in_that_shows_up_while_the_picture_is_taken_is_not_written(bridge):
    """The page's text is read before the picture and again after it.  A
    sign-in field in either means nothing is written."""
    page, reads = ChatPage(), []

    def content():
        reads.append(1)
        return "<html>the chat</html>" if len(reads) == 1 else '<html><input type="password"></html>'

    page.content = content
    cg._dump_debug(page, "ask-error")
    assert len(reads) == 2 and _capture_files(bridge) == []


# ── Nothing is typed on a page that shows no signed-in account ───────────

def test_a_page_that_shows_no_signed_in_account_gets_nothing_typed_and_nothing_sent(bridge):
    """ChatGPT gives a visitor a message box too, and a sign-in that ran out
    leaves its cookie behind: neither the box nor the cookie says whose chat
    the page is."""
    page = ChatPage()
    page.account = False
    bridge.open(page)                                    # the sign-in cookie is still there
    got = cg.ask(PROMPT, done_mark=MARK)
    assert not got["ok"] and got["sent"] == "no" and got["result"] is None, got
    assert "signed in" in got["error"] and "nothing was typed" in got["error"]
    assert got["error"].count("Nothing was sent.") == 1
    assert page.did == [("goto", cg.CHATGPT_URL)], "no click in the box, no typing, no press"
    assert page.users == [] and page.draft == ""
    # The mark was never used: the send that follows a new sign-in may carry it.
    again = ChatPage()
    again.reply = "It fails on wide parcels.\n" + MARK
    bridge.open(again)
    assert cg.ask(PROMPT, done_mark=MARK)["ok"]


def test_a_draft_and_a_file_in_the_box_are_not_even_looked_at_without_an_account(bridge, notes):
    page = ChatPage(draft="my own half-written question")
    page.account, page.shown = False, "holiday.png"
    bridge.open(page)
    got = cg.ask(PROMPT, files=[notes])
    assert "signed in" in got["error"] and got["sent"] == "no"
    assert page.draft == "my own half-written question" and page.shown == "holiday.png"
    assert page.did == [("goto", cg.CHATGPT_URL)]


def test_the_account_s_control_is_waited_for_in_the_page_not_on_screen(bridge):
    """The control is drawn after the message box, and a folded sidebar hides
    it while the account is signed in all the same."""
    page = ChatPage()
    bridge.open(page)
    assert cg.ask(PROMPT)["ok"]
    looks = [kw for sel, kw in page.waits if sel == cg.SEL_SIGNED_IN]
    assert len(looks) == 1 and looks[0].get("state") == "attached", looks
    assert 0 < looks[0]["timeout"] <= cg._SIGNED_IN_TIMEOUT
    order = [sel for sel, kw in page.waits]
    assert order.index(cg.SEL_COMPOSER) < order.index(cg.SEL_SIGNED_IN)


def test_an_account_control_that_shows_up_while_it_is_waited_for_lets_the_send_go(bridge):
    page = ChatPage()
    page.account = False
    plain = page.wait_for_selector

    def appears(sel, **kw):
        if sel == cg.SEL_SIGNED_IN:
            page.account = True                          # drawn a moment after the box
        return plain(sel, **kw)

    page.wait_for_selector = appears
    bridge.open(page)
    got = cg.ask(PROMPT)
    assert got["ok"] and page.users == [PROMPT], got


def test_a_wait_that_fails_does_not_decide_the_page_is_looked_at_once_more(bridge):
    """The wait can fail for a reason of its own (it ran out as the control
    was drawn, the page was busy).  Whether an account is shown is read from
    the page after it, never from how the wait ended."""
    page = ChatPage()
    plain = page.wait_for_selector

    def fails(sel, **kw):
        if sel == cg.SEL_SIGNED_IN:
            raise TimeoutError("the wait ran out")
        return plain(sel, **kw)

    page.wait_for_selector = fails
    bridge.open(page)                                    # the control is in the page
    got = cg.ask(PROMPT)
    assert got["ok"] and page.users == [PROMPT], got


def test_the_look_for_an_account_never_runs_past_the_time_the_call_has_left(bridge, clock):
    page = ChatPage()
    page.account = False
    asked = []

    def slow(sel, timeout=0, **kw):
        asked.append((sel, timeout))
        if sel == cg.SEL_COMPOSER:
            clock.sleep(cg._ASK_BUDGET_SECONDS - 3)      # the box took all but three seconds
        if sel == cg.SEL_SIGNED_IN:
            clock.sleep(timeout / 1000.0)
            raise TimeoutError("no account control on this page")

    page.wait_for_selector = slow
    bridge.open(page)
    got = cg.ask(PROMPT)
    look = [t for sel, t in asked if sel == cg.SEL_SIGNED_IN]
    assert look and 0 < look[0] <= 3000 < cg._SIGNED_IN_TIMEOUT, look
    assert got["sent"] == "no" and "Nothing was sent." in got["error"], got


def test_a_refusal_for_no_account_keeps_one_capture_of_the_page(bridge):
    page = ChatPage()
    page.account = False
    bridge.open(page)
    cg.ask(PROMPT)
    kept = sorted(p.name for p in bridge.captures.iterdir()) if bridge.captures.exists() else []
    assert len(kept) == 2 and all(n.startswith("ask-" + "error-") for n in kept), kept


def test_reading_an_answer_again_needs_no_account_control(bridge):
    """A read types nothing, so the rule for typing does not hold it back."""
    page = ChatPage(answers=["It fails on wide parcels.\n" + MARK], users=[PROMPT])
    page.account = False
    bridge.open(page)
    got = cg.latest(CHAT, prompt=PROMPT, done_mark=MARK)
    assert got["ok"], got


# ── Why a message opens with its mark as well as ending with it ──────────

def test_a_long_message_cut_short_on_the_page_shows_only_a_mark_that_opens_it(bridge):
    """The chat shows only the opening of a long message.  A mark that stands
    only at the message's end is then not on the page, so an unfinished answer
    read by the mark alone cannot be tied to its message; a mark that also
    opens the message can."""
    body = "Check the made-up parcel sorter and say where it fails. " * 400
    ends_only = body + "End with " + MARK
    opens_too = "Message " + MARK + "\n\n" + ends_only
    part = "It fails on wide parcels, and also when"
    for message, tied in ((ends_only, False), (opens_too, True)):
        page = ChatPage(answers=[part], users=[message[:9500]])      # what the page shows of it
        bridge.open(page)
        got = cg.latest(CHAT, done_mark=MARK)
        assert not got["ok"], got
        assert (got.get("partial") == part) is tied, (tied, got)


def test_the_second_opinion_message_opens_with_its_mark_and_ends_by_asking_for_it():
    from pathlib import Path
    text = (Path(__file__).resolve().parents[1] / "src" / "features" / "workforce"
            / "second-opinion.md").read_text(encoding="utf-8")
    start = text.index("```", text.index("**Build the message**"))
    skeleton = [ln.strip() for ln in text[start:text.index("```", start + 3)].splitlines()[1:] if ln.strip()]
    assert skeleton[0] == "Message <the closing mark>", skeleton[0]
    assert skeleton[-1].endswith("<the closing mark>") and skeleton[-1].startswith("End your reply")
    # A message built that way passes the bridge's own first look at a mark.
    message = "Message " + MARK + "\n\nSecond opinion wanted.\nEnd your reply with this line: " + MARK
    assert MARK in message[:cg._PROMPT_HEAD_CHARS]


# ── A new chat shows a placeholder address before its own ────────────────
#
# After the first message of a new chat the page shows a placeholder address
# and, a moment later, the chat's own.  The placeholder is not another chat,
# and it is never kept as the chat's address: it cannot be opened again.

NEW_CHAT = "https://chatgpt.com/"
PASSING_CHAT = "https://chatgpt.com/?temporary-chat=true"
HOLD_ID = "local-chatgpt%3A" + "0f0f0f0f-1111-4222-8333-444455556666"
HOLD = "https://chatgpt.com/c/" + HOLD_ID
OTHER_HOLD = "https://chatgpt.com/c/local-chatgpt%3A" + "7a7a7a7a-1111-4222-8333-444455556666"


def _a_new_chat(page, monkeypatch, start, placeholder, own):
    """``page`` as ChatGPT draws a new chat: at ``start`` until the message
    goes, at ``placeholder`` right after, and at ``own`` (when given) by the
    time the answer is read."""
    page.url = start
    real_send, real_wait = page._send, cg._wait_for_mark

    def send(how):
        real_send(how)
        page.url = placeholder

    def wait(p, *a, **kw):
        if own is not None:
            p.url = own
        return real_wait(p, *a, **kw)

    page._send = send
    monkeypatch.setattr(cg, "_wait_for_mark", wait)


@pytest.mark.parametrize("start, placeholder, own", [
    (NEW_CHAT, HOLD, CHAT),
    (PASSING_CHAT, HOLD + "?temporary-chat=true", CHAT + "?temporary-chat=true"),
])
def test_a_new_chat_s_placeholder_address_is_not_taken_for_another_chat(
        bridge, monkeypatch, start, placeholder, own):
    page = ChatPage()
    page.reply = "It fails on wide parcels.\n" + MARK
    _a_new_chat(page, monkeypatch, start, placeholder, own)
    bridge.open(page)
    got = cg.ask(PROMPT, chat_url="" if start == NEW_CHAT else start, done_mark=MARK)
    assert got["ok"] and got["sent"] == "yes" and got["whole_by"] == "mark", got
    assert got["result"] == page.reply and got["chat_url"] == own, got
    kept = cg._sent_record(MARK)
    assert (kept["chat_url"], kept["sent"]) == (own, "yes"), kept


def test_a_placeholder_is_never_handed_back_or_kept_as_the_chat_s_address(bridge, monkeypatch):
    """The chat's own address never showed.  The answer is still this
    message's (the chat shows the message, and the answer ends on its mark),
    but the address named is not one that cannot be opened again."""
    page = ChatPage()
    page.reply = "It fails on wide parcels.\n" + MARK
    _a_new_chat(page, monkeypatch, NEW_CHAT, HOLD, None)
    bridge.open(page)
    got = cg.ask(PROMPT, done_mark=MARK)
    assert got["ok"] and got["result"] == page.reply, got
    assert "local-" not in got["chat_url"], got
    assert "local-" not in cg._sent_record(MARK)["chat_url"]


def test_a_failure_while_the_placeholder_shows_names_no_placeholder(bridge, monkeypatch):
    page = ChatPage()
    _a_new_chat(page, monkeypatch, NEW_CHAT, HOLD, None)

    def breaks(p, *a, **kw):
        raise RuntimeError("the page closed")

    monkeypatch.setattr(cg, "_wait_for_mark", breaks)
    bridge.open(page)
    got = cg.ask(PROMPT, done_mark=MARK)
    assert not got["ok"] and got["sent"] in ("yes", "unknown"), got
    assert "local-" not in got["chat_url"] and "local-" not in cg._sent_record(MARK)["chat_url"], got


def test_once_its_own_address_is_known_a_new_chat_is_held_to_it(bridge, monkeypatch):
    page = ChatPage()
    page.reply = "It fails on wide parcels.\n" + MARK
    _a_new_chat(page, monkeypatch, NEW_CHAT, HOLD, CHAT)
    real = cg._check_reply

    def then_it_moves(p, *a, **kw):
        out = real(p, *a, **kw)
        p.url = OTHER_CHAT
        return out

    monkeypatch.setattr(cg, "_check_reply", then_it_moves)
    bridge.open(page)
    got = cg.ask(PROMPT, done_mark=MARK)
    assert not got["ok"] and got["result"] is None and "another chat" in got["error"], got
    assert got["chat_url"] == CHAT and got["sent"] == "yes", got


@pytest.mark.parametrize("then", [OTHER_HOLD, NEW_CHAT, "https://chatgpt.com.example/c/" + HOLD_ID])
def test_a_placeholder_gives_way_only_to_a_chat_s_own_address(bridge, monkeypatch, then):
    """Another placeholder is another new chat, and a page with no chat is no
    chat: neither is this message's, whatever stands on it."""
    page = ChatPage()
    page.reply = "It fails on wide parcels.\n" + MARK
    _a_new_chat(page, monkeypatch, NEW_CHAT, HOLD, then)
    bridge.open(page)
    got = cg.ask(PROMPT, done_mark=MARK)
    assert not got["ok"] and got["result"] is None and not got.get("partial"), got
    assert "another chat" in got["error"] and "local-" not in got["chat_url"], got


def test_a_chat_that_was_given_never_becomes_a_placeholder(bridge, monkeypatch):
    """Only a new chat passes through a placeholder.  A chat given by its
    address that then shows one has been left."""
    page = ChatPage()
    page.reply = "It fails on wide parcels.\n" + MARK
    _a_new_chat(page, monkeypatch, CHAT, HOLD, None)
    bridge.open(page)
    got = cg.ask(PROMPT, chat_url=CHAT, done_mark=MARK)
    assert not got["ok"] and got["result"] is None and "another chat" in got["error"], got
    assert got["chat_url"] == CHAT, got


def test_a_placeholder_is_no_address_to_send_to_or_read_from(bridge):
    page = ChatPage(answers=["It fails on wide parcels.\n" + MARK], users=[PROMPT])
    bridge.open(page)
    got = cg.ask(PROMPT, chat_url=HOLD, done_mark=MARK)
    assert not got["ok"] and got["sent"] == "no" and bridge.launches == 0, got
    assert "placeholder" in got["error"] and got["error"].count("Nothing was sent.") == 1, got
    read = cg.latest(HOLD, prompt=PROMPT, done_mark=MARK)
    assert not read["ok"] and bridge.launches == 0, read


@pytest.mark.parametrize("chat_id, is_one", [
    (HOLD_ID, True),
    ("local-chatgpt:0f0f0f0f-1111-4222-8333-444455556666", True),
    ("LOCAL-chatgpt%3a0f0f0f0f", True),
    ("11111111-2222-3333-4444-555555555555", False),
    ("my-local-notes", False),
    ("", False),
    (None, False),
])
def test_what_counts_as_a_placeholder(chat_id, is_one):
    assert cg._placeholder_id(chat_id) is is_one
