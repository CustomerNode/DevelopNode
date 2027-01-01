"""Faster page-load paths return exactly what the slower ones did.

Each speed-up here replaces repeated work with reuse; these tests pin the
answer to the one the plain computation gives:

* a session transcript is parsed only where it grew (``ws_events``), and the
  entries equal a full parse of the file after every append, partial line,
  rewrite, replacement and truncation;
* the project-folder fallback scan (``config._decode_project``) skips folders
  that cannot hold the match and finds the same folder;
* the Playbook Standard report for the workforce library is reused while the
  files are unchanged and recomputed when one changes;
* the release-fix freshness check uses the whole-tree digest alone, the same
  value ``gate_reuse.fingerprint()["all"]`` gives.
"""

import json
import os
import random
from pathlib import Path

import pytest

from web.routes import ws_events


# ── transcript parsing ──────────────────────────────────────────────────────

def _reference(path: Path) -> list:
    """The parse as it was: read the whole text, split, parse every line."""
    try:
        lines = [l for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
    except Exception:
        return []
    out = []
    for raw in lines:
        out.extend(ws_events._parse_raw_line(raw))
    return out


def _line(i: int, text: str = "") -> str:
    kind = ("user", "assistant")[i % 2]
    body = text or f"message {i}"
    if kind == "user":
        msg = {"role": "user", "content": body}
    else:
        msg = {"role": "assistant", "content": [
            {"type": "text", "text": body},
            {"type": "tool_use", "id": f"t{i}", "name": "Bash", "input": {"command": f"echo {i}"}},
        ]}
    return json.dumps({"type": kind, "message": msg, "timestamp": "2026-01-02T03:04:05Z"},
                      ensure_ascii=False)


@pytest.fixture
def transcript(tmp_path, monkeypatch):
    sess = tmp_path / "proj"
    sess.mkdir()
    monkeypatch.setattr("web.config._sessions_dir", lambda project="": sess)
    ws_events._entry_cache.clear()
    yield sess / "s1.jsonl"
    ws_events._entry_cache.clear()


def _parse():
    return ws_events._parse_jsonl_entries(None, "s1")


def _bump(path: Path):
    """A write inside one mtime tick still changes the size; also move the
    mtime so the (mtime, size) cache can never mistake the new file."""
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))


def test_appends_are_parsed_alone_and_match_a_full_parse(transcript, monkeypatch):
    rng = random.Random(7)
    text = ""
    for i in range(60):
        line = _line(i, "x" * rng.randint(0, 9000) if i % 7 == 0 else "")
        text += line + "\n"
    transcript.write_text(text, encoding="utf-8")
    assert _parse() == _reference(transcript)

    calls = []
    real = ws_events._parse_raw_line
    monkeypatch.setattr(ws_events, "_parse_raw_line", lambda raw: calls.append(raw) or real(raw))
    for i in range(60, 200):
        with open(transcript, "a", encoding="utf-8", newline="") as fh:
            fh.write(_line(i) + "\n")
        _bump(transcript)
        calls.clear()
        got = _parse()
        assert len(calls) == 1, "only the appended line is parsed"
        monkeypatch.setattr(ws_events, "_parse_raw_line", real)
        assert got == _reference(transcript)
        monkeypatch.setattr(ws_events, "_parse_raw_line", lambda raw: calls.append(raw) or real(raw))


def test_a_half_written_last_line_is_read_again_until_it_ends(transcript):
    full = _line(1)
    transcript.write_text(_line(0) + "\n" + full[:25], encoding="utf-8")
    assert _parse() == _reference(transcript)
    with open(transcript, "a", encoding="utf-8") as fh:
        fh.write(full[25:])
    _bump(transcript)
    assert _parse() == _reference(transcript)
    assert len(_parse()) == len(_reference(transcript))
    with open(transcript, "a", encoding="utf-8") as fh:
        fh.write("\n" + _line(2) + "\n")
    _bump(transcript)
    assert _parse() == _reference(transcript)


def test_odd_line_breaks_split_exactly_as_before(transcript):
    # U+2028 inside a JSON string, CRLF and lone CR endings, blank lines and a
    # line that is not JSON: splitlines() cuts at all of these.
    text = (_line(0, "a\u2028b") + "\r\n" + "\n\n" + _line(1) + "\r" + "not json\n"
            + _line(2, "c\u0085d") + "\n")
    transcript.write_bytes(text.encode("utf-8"))
    assert _parse() == _reference(transcript)
    with open(transcript, "ab") as fh:
        fh.write((_line(3, "e\u2029f") + "\r\n" + _line(4)).encode("utf-8"))
    _bump(transcript)
    assert _parse() == _reference(transcript)


def test_a_rewritten_file_is_read_whole(transcript):
    transcript.write_text("".join(_line(i) + "\n" for i in range(40)), encoding="utf-8")
    _parse()
    # Same file, rewritten in place, longer, with different early lines.
    with open(transcript, "r+", encoding="utf-8") as fh:
        fh.seek(0)
        fh.write("".join(_line(i, f"changed {i}") + "\n" for i in range(45)))
    _bump(transcript)
    assert _parse() == _reference(transcript)


def test_a_change_just_before_the_new_part_is_seen(transcript):
    lines = [_line(i) for i in range(30)]
    transcript.write_text("".join(l + "\n" for l in lines), encoding="utf-8")
    _parse()
    lines[-1] = _line(29, "edited last line")
    transcript.write_text("".join(l + "\n" for l in lines) + _line(30) + "\n", encoding="utf-8")
    _bump(transcript)
    assert _parse() == _reference(transcript)


def test_a_replaced_or_shorter_file_is_read_whole(transcript, tmp_path):
    transcript.write_text("".join(_line(i) + "\n" for i in range(20)), encoding="utf-8")
    _parse()
    other = tmp_path / "other.jsonl"
    other.write_text("".join(_line(i, f"other {i}") + "\n" for i in range(25)), encoding="utf-8")
    os.replace(other, transcript)
    assert _parse() == _reference(transcript)
    transcript.write_text(_line(0) + "\n", encoding="utf-8")
    _bump(transcript)
    assert _parse() == _reference(transcript)


def test_a_small_file_that_grows_past_the_signature_stays_right(transcript):
    transcript.write_text(_line(0) + "\n", encoding="utf-8")
    _parse()
    for i in range(1, 80):
        with open(transcript, "a", encoding="utf-8") as fh:
            fh.write(_line(i, "y" * 300) + "\n")
        _bump(transcript)
        assert _parse() == _reference(transcript)
    # The start changes after it grew past the signature size: seen.
    data = transcript.read_bytes()
    transcript.write_bytes(data[:10] + b"Z" + data[11:] + (_line(99) + "\n").encode())
    _bump(transcript)
    assert _parse() == _reference(transcript)


def test_bad_utf8_still_shows_nothing(transcript):
    transcript.write_text(_line(0) + "\n", encoding="utf-8")
    assert _parse()
    with open(transcript, "ab") as fh:
        fh.write(b"\xff\xfe broken\n")
    _bump(transcript)
    assert _parse() == [] == _reference(transcript)


def test_an_old_three_part_cache_entry_still_works(transcript):
    transcript.write_text("".join(_line(i) + "\n" for i in range(5)), encoding="utf-8")
    st = transcript.stat()
    ws_events._entry_cache["s1"] = (st.st_mtime - 5, st.st_size - 1, [{"kind": "user", "text": "stale"}])
    assert _parse() == _reference(transcript)


# ── project folder lookup ───────────────────────────────────────────────────

def _decode_unpruned(encoded: str, scan_dirs) -> str | None:
    from web.config import _encode_cwd
    for scan_dir in scan_dirs:
        if not scan_dir.is_dir():
            continue
        for child in scan_dir.iterdir():
            if not child.is_dir():
                continue
            if _encode_cwd(str(child)) == encoded:
                return str(child)
            for sub in child.iterdir():
                if sub.is_dir() and _encode_cwd(str(sub)) == encoded:
                    return str(sub)
    return None


def test_project_fallback_scan_finds_the_same_folder(tmp_path, monkeypatch):
    from web import config
    home = tmp_path / "home"
    docs = home / "Documents"
    for a in ("alpha", "beta.x", "gam_ma", "My Proj", "zed"):
        for b in ("one", "two-2", "three_3", "four.4"):
            (docs / a / b).mkdir(parents=True)
    (docs / "file.txt").write_text("x")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    scan = [docs]
    for a in ("alpha", "beta.x", "gam_ma", "My Proj", "zed"):
        for b in ("", "one", "two-2", "three_3", "four.4", "missing"):
            target = docs / a / b if b else docs / a
            # Names with a space or a dot defeat the direct decode, so the
            # fallback scan decides those.
            enc = config._encode_cwd(str(target))
            want = _decode_unpruned(enc, scan)
            got = config._decode_project(enc)
            if want is not None:
                assert got == want, (enc, got, want)


# ── workforce playbook report ───────────────────────────────────────────────

def test_playbook_report_is_reused_only_for_the_same_files(monkeypatch):
    from web.routes import live_api
    files = live_api._read_workforce_files()
    if not files:
        pytest.skip("no workforce library")
    fresh = {}
    for fname, content in files.items():
        probs = live_api._playbook_standard.problems_in_library(content, fname, files)
        if probs:
            fresh[fname] = probs
    live_api._playbook_report_memo = (None, None)
    assert live_api._playbook_report(files) == fresh

    calls = []
    real = live_api._playbook_standard.problems_in_library
    monkeypatch.setattr(live_api._playbook_standard, "problems_in_library",
                        lambda *a: calls.append(a) or real(*a))
    again = live_api._playbook_report(dict(files))
    assert again == fresh and not calls, "unchanged files reuse the report"
    again.setdefault("x.md", []).append("mutated")
    assert live_api._playbook_report(dict(files)) == fresh, "a caller cannot change the memo"

    name = next(iter(files))
    changed = dict(files)
    changed[name] = files[name] + "\n"
    live_api._playbook_report(changed)
    assert calls, "a changed file is checked again"
    live_api._playbook_report_memo = (None, None)


# ── release fix freshness ───────────────────────────────────────────────────

def test_release_fix_uses_the_same_whole_tree_digest():
    from web import gate_reuse
    repo = Path(gate_reuse.__file__).resolve().parents[2]
    assert gate_reuse.whole_digest(repo) == gate_reuse.fingerprint(repo)["all"]


# ── compression for other devices ───────────────────────────────────────────

import gzip as _gz

_PHONE = {"Accept-Encoding": "gzip, deflate, br", "X-Forwarded-For": "100.64.0.7",
          "X-Forwarded-Proto": "https", "Tailscale-User-Login": "phone-user"}


@pytest.fixture
def client():
    from web import create_app
    app = create_app(testing=True)

    @app.route("/_t/json")
    def _json():
        from flask import jsonify
        return jsonify({"rows": [{"n": i, "text": "word " * 20} for i in range(200)]})

    @app.route("/_t/small")
    def _small():
        from flask import jsonify
        return jsonify({"ok": True})

    @app.route("/_t/stream")
    def _stream():
        from flask import Response
        return Response((("x" * 3000) for _ in range(3)), mimetype="text/plain")

    @app.route("/_t/bin")
    def _bin():
        from flask import Response
        return Response(b"\0" * 5000, mimetype="application/octet-stream")

    return app.test_client()


def test_a_phone_gets_gzip_and_the_same_bytes_after_unpacking(client):
    plain = client.get("/_t/json", headers={"Accept-Encoding": "gzip"})
    assert "Content-Encoding" not in plain.headers, "this machine reads uncompressed"
    r = client.get("/_t/json", headers=_PHONE)
    assert r.headers["Content-Encoding"] == "gzip"
    assert "Accept-Encoding" in r.headers.get("Vary", "")
    assert int(r.headers["Content-Length"]) == len(r.data) < len(plain.data)
    assert _gz.decompress(r.data) == plain.data


def test_what_is_never_compressed(client):
    assert "Content-Encoding" not in client.get("/_t/small", headers=_PHONE).headers
    assert "Content-Encoding" not in client.get("/_t/bin", headers=_PHONE).headers
    s = client.get("/_t/stream", headers=_PHONE)
    assert "Content-Encoding" not in s.headers and s.data == b"x" * 9000
    no_gzip = dict(_PHONE, **{"Accept-Encoding": "identity"})
    assert "Content-Encoding" not in client.get("/_t/json", headers=no_gzip).headers


def test_a_static_script_is_compressed_and_still_revalidates(client):
    first = client.get("/static/js/utils.js", headers=_PHONE)
    assert first.status_code == 200 and first.headers["Content-Encoding"] == "gzip"
    local = client.get("/static/js/utils.js")
    assert _gz.decompress(first.data) == local.data
    etag = first.headers["ETag"]
    assert etag.startswith('W/"')
    again = client.get("/static/js/utils.js", headers=dict(_PHONE, **{"If-None-Match": etag}))
    assert again.status_code == 304 and not again.data
    ranged = client.get("/static/js/utils.js", headers=dict(_PHONE, Range="bytes=0-99"))
    assert ranged.status_code == 206 and "Content-Encoding" not in ranged.headers


def test_a_new_file_with_the_same_start_and_end_is_read_whole(transcript, tmp_path):
    # Only the middle differs, so both byte signatures match: the file's
    # identity (device and inode) is what tells it apart.
    head = [_line(i, "h" * 600) for i in range(10)]
    tail = [_line(i, "t" * 600) for i in range(50, 60)]
    transcript.write_text("".join(l + "\n" for l in head + [_line(20, "AAAAAAA")] + tail), encoding="utf-8")
    _parse()
    other = tmp_path / "other.jsonl"
    other.write_text("".join(l + "\n" for l in head + [_line(20, "BBBBBBB")] + tail + [_line(70)]),
                     encoding="utf-8")
    os.replace(other, transcript)
    assert _parse() == _reference(transcript)


# ── disk bar reading ────────────────────────────────────────────────────────

def _disk_tree(tmp_path):
    root = tmp_path / "projects"
    (root / "p1" / "_trash").mkdir(parents=True)
    (root / "p1" / "a.jsonl").write_bytes(b"x" * 100)
    (root / "p1" / "_trash" / "b.jsonl").write_bytes(b"y" * 10)
    return root


def test_disk_share_is_never_older_than_its_ttl(tmp_path):
    from web import disk_cleanup as dc
    dc._share_cache.clear()
    root = _disk_tree(tmp_path)
    first = dc.share(root)
    assert first == {"sessions": 100, "trash": 10, "other": 0}
    (root / "p1" / "c.jsonl").write_bytes(b"z" * 5)
    assert dc.share(root) == first, "inside the TTL the reading is reused"
    key = str(root)
    stamp, val = dc._share_cache[key]
    dc._share_cache[key] = (stamp - dc._SHARE_TTL - 1, val)
    assert dc.share(root)["sessions"] == 105, "past the TTL it is walked again, now"
    assert dc.share(root, fresh=True)["sessions"] == 105


def test_a_walk_that_began_before_a_deletion_never_stores_its_reading(tmp_path, monkeypatch):
    import threading
    from web import disk_cleanup as dc
    dc._share_cache.clear()
    root = _disk_tree(tmp_path)
    gate, started = threading.Event(), threading.Event()
    real = dc._walk_share

    def slow(*a):
        started.set()
        gate.wait(5)
        return real(*a)
    monkeypatch.setattr(dc, "_walk_share", slow)
    got = []
    t = threading.Thread(target=lambda: got.append(dc.share(root)))
    t.start()
    assert started.wait(5)
    dc.forget_share()                            # what a deletion does, mid-walk
    gate.set()
    t.join(5)
    assert got and got[0]["sessions"] == 100
    assert str(root) not in dc._share_cache, "the walk from before the deletion is not kept"
    monkeypatch.setattr(dc, "_walk_share", real)
    assert dc.share(root)["sessions"] == 100


def test_deletions_forget_the_reading_through_one_function():
    import inspect
    from web import disk_cleanup as dc
    src = inspect.getsource(dc)
    assert "_share_cache.clear()" not in src.replace(inspect.getsource(dc.forget_share), "")
    assert inspect.getsource(dc.delete_sessions).count("forget_share()") == 1
    assert inspect.getsource(dc.empty_trash).count("forget_share()") == 1


# ── review fixes: file identity, stored summaries, encodings ────────────────

def test_a_file_replaced_between_stat_and_open_is_read_whole(transcript, tmp_path, monkeypatch):
    head = [_line(i, "h" * 600) for i in range(10)]
    tail = [_line(i, "t" * 600) for i in range(50, 60)]
    transcript.write_text("".join(l + "\n" for l in head + [_line(20, "AAAAAAA")] + tail), encoding="utf-8")
    _parse()
    old = os.stat(transcript)
    other = tmp_path / "other.jsonl"
    other.write_text("".join(l + "\n" for l in head + [_line(20, "BBBBBBB")] + tail + [_line(70)]),
                     encoding="utf-8")
    os.replace(other, transcript)
    new = os.stat(transcript)
    real_stat = os.stat
    # The stat the parser takes still describes the file that was there.
    stale = os.stat_result((old.st_mode, old.st_ino, old.st_dev, old.st_nlink, old.st_uid,
                            old.st_gid, new.st_size, new.st_atime, new.st_mtime, new.st_ctime))
    monkeypatch.setattr(os, "stat", lambda p, *a, **k: stale if str(p) == str(transcript)
                        else real_stat(p, *a, **k))
    assert _parse() == _reference(transcript)


def test_a_replacement_with_the_same_size_and_time_is_not_a_cache_hit(transcript, tmp_path):
    transcript.write_text("".join(_line(i, "A" * 50) + "\n" for i in range(20)), encoding="utf-8")
    _parse()
    st = transcript.stat()
    other = tmp_path / "other.jsonl"
    other.write_text("".join(_line(i, "B" * 50) + "\n" for i in range(20)), encoding="utf-8")
    os.utime(other, ns=(st.st_atime_ns, st.st_mtime_ns))
    os.replace(other, transcript)
    assert transcript.stat().st_size == st.st_size
    assert _parse() == _reference(transcript)


def test_a_summary_pointer_that_did_not_resolve_is_tried_again(transcript, tmp_path, monkeypatch):
    from shared import card_refs
    monkeypatch.setenv("VIBENODE_CARD_STORE", str(tmp_path / "cards"))
    card = {"type": "done", "title": "Made-up summary", "headline": "It worked"}
    name = card_refs.digest(card)
    said = json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "text", "text": "Done.\n\n" + card_refs.ref_block(name)}]},
        "timestamp": "2026-01-02T03:04:05Z"})
    transcript.write_text("".join(_line(i) + "\n" for i in range(4)) + said + "\n", encoding="utf-8")
    first = _parse()
    assert first == _reference(transcript) and '"ref"' in first[-1]["text"]
    card_refs.store(card)                        # the store is readable again
    with open(transcript, "a", encoding="utf-8") as fh:
        fh.write(_line(9) + "\n")
    _bump(transcript)
    again = _parse()
    assert again == _reference(transcript)
    assert "Made-up summary" in [e for e in again if e.get("kind") == "asst"][-2]["text"]


def test_a_phone_sees_one_set_of_headers_for_get_head_and_revalidation(client):
    get = client.get("/static/js/utils.js", headers=_PHONE)
    head = client.head("/static/js/utils.js", headers=_PHONE)
    assert head.headers["Content-Encoding"] == "gzip"
    assert head.headers["Content-Length"] == get.headers["Content-Length"]
    assert head.headers["ETag"] == get.headers["ETag"]
    again = client.get("/static/js/utils.js", headers=dict(_PHONE, **{"If-None-Match": get.headers["ETag"]}))
    assert again.status_code == 304
    assert again.headers["ETag"] == get.headers["ETag"], "a 304 names the tag of the 200 it stands for"
    assert "Accept-Encoding" in again.headers.get("Vary", "")
    plain = client.get("/static/js/utils.js", headers=dict(_PHONE, **{"Accept-Encoding": "gzip;q=0"}))
    assert "Content-Encoding" not in plain.headers
    assert "Accept-Encoding" in plain.headers.get("Vary", ""), "the identity answer varies too"


def test_a_stream_of_unknown_length_is_never_read_to_be_compressed(client):
    from flask import Response
    app = client.application
    pulled = []

    def gen():
        for i in range(3):
            pulled.append(i)
            yield b"y" * 3000

    @app.route("/_t/passthrough")
    def _pt():
        return Response(gen(), mimetype="text/plain", direct_passthrough=True)

    r = client.get("/_t/passthrough", headers=_PHONE, buffered=False)
    assert "Content-Encoding" not in r.headers
    assert len(pulled) < 3, "the hook did not read the stream through"   # the test client takes the first piece
    assert b"".join(r.response) == b"y" * 9000


# ── review round 2 ──────────────────────────────────────────────────────────

def test_a_304_carries_the_tag_of_its_200_even_when_the_200_is_not_compressed(client, monkeypatch):
    import web
    monkeypatch.setattr(web, "_COMPRESS_MAX_BYTES", 2000)      # utils.js is now "too big"
    get = client.get("/static/js/utils.js", headers=_PHONE)
    assert "Content-Encoding" not in get.headers
    again = client.get("/static/js/utils.js", headers=dict(_PHONE, **{"If-None-Match": get.headers["ETag"]}))
    assert again.status_code == 304
    assert again.headers["ETag"] == get.headers["ETag"]
    assert not get.headers["ETag"].startswith("W/"), "a file never compressed keeps its strong tag"


def test_an_entry_cached_by_the_paged_path_is_not_a_hit_for_a_replaced_file(transcript, tmp_path):
    transcript.write_text("".join(_line(i, "A" * 50) + "\n" for i in range(20)), encoding="utf-8")
    ws_events._parse_jsonl_entries(None, "s1", since=1)
    st = transcript.stat()
    other = tmp_path / "other.jsonl"
    other.write_text("".join(_line(i, "B" * 50) + "\n" for i in range(20)), encoding="utf-8")
    os.utime(other, ns=(st.st_atime_ns, st.st_mtime_ns))
    os.replace(other, transcript)
    assert _parse() == _reference(transcript)


def test_head_never_runs_a_generator_to_compress_it(client):
    from flask import Response
    app = client.application
    pulled = []

    def gen():
        for i in range(3):
            pulled.append(i)
            yield b"y" * 3000

    @app.route("/_t/sized-stream")
    def _ss():
        r = Response(gen(), mimetype="text/plain", direct_passthrough=True)
        r.content_length = 9000
        return r

    r = client.head("/_t/sized-stream", headers=_PHONE, buffered=False)
    assert "Content-Encoding" not in r.headers
    assert pulled == [], "the generator never ran"


def test_a_pointer_cut_by_the_display_limit_is_resolved_like_a_full_parse(transcript, tmp_path, monkeypatch):
    from shared import card_refs
    monkeypatch.setenv("VIBENODE_CARD_STORE", str(tmp_path / "cards"))
    card = {"type": "done", "title": "Made-up summary", "headline": "It worked"}
    name = card_refs.digest(card)
    text = "x" * 49975 + "\n" + card_refs.ref_block(name)          # the pointer crosses 50,000
    said = json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "text", "text": text}]}, "timestamp": "2026-01-02T03:04:05Z"})
    transcript.write_text(_line(0) + "\n" + said + "\n", encoding="utf-8")
    assert _parse() == _reference(transcript)
    card_refs.store(card)
    with open(transcript, "a", encoding="utf-8") as fh:
        fh.write(_line(9) + "\n")
    _bump(transcript)
    assert _parse() == _reference(transcript)


# ── review round 3 ──────────────────────────────────────────────────────────

def test_a_pointer_cut_anywhere_by_the_display_limit_is_resolved_like_a_full_parse(transcript, tmp_path, monkeypatch):
    from shared import card_refs
    card = {"type": "done", "title": "Made-up summary", "headline": "It worked"}
    name = card_refs.digest(card)
    block = card_refs.ref_block(name)
    for n in range(50000 - len(block) - 2, 50001):      # the cut walks through the whole pointer
        monkeypatch.setenv("VIBENODE_CARD_STORE", str(tmp_path / f"cards{n}"))
        ws_events._entry_cache.clear()
        said = json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "text", "text": "x" * n + "\n" + block}]}, "timestamp": "2026-01-02T03:04:05Z"})
        transcript.write_text(_line(0) + "\n" + said + "\n", encoding="utf-8")
        assert _parse() == _reference(transcript)
        card_refs.store(card)
        with open(transcript, "a", encoding="utf-8") as fh:
            fh.write(_line(9) + "\n")
        _bump(transcript)
        assert _parse() == _reference(transcript), n
