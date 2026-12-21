"""Signing in to Claude from any device: the server runs the login, hands the
link to the browser that asked, and types the code it sends back."""

import sys
import textwrap
import time

import pytest

from web import claude_login


FAKE = textwrap.dedent('''
    import sys
    print("Opening browser to sign in…")
    print("If the browser didn't open, visit:")
    print("https://claude.ai/oauth/authorize?abc123")
    while True:
        sys.stdout.write("Paste code here if prompted > "); sys.stdout.flush()
        line = sys.stdin.readline()
        if not line:
            sys.exit(1)
        if line.strip() == "good#code":
            print("Login successful.")
            sys.exit(0)
        print("That doesn't look like the full code. Copy all of it, including the # in the middle.")
''')


@pytest.fixture
def fake_cli(tmp_path):
    p = tmp_path / "fake_login.py"
    p.write_text(FAKE, encoding="utf-8")
    return [sys.executable, str(p)]


def _wait(run, states, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        if run.state in states:
            return run.state
        time.sleep(0.05)
    raise AssertionError(f"stuck in {run.state!r}: {run.message!r}")


def test_the_link_reaches_the_browser_and_a_good_code_signs_in(fake_cli):
    run = claude_login.start(fake_cli)
    _wait(run, {"link"})
    assert run.url == "https://claude.ai/oauth/authorize?abc123"
    assert run.send_code("good#code") is None
    assert _wait(run, {"done", "failed"}) == "done"


def test_a_refused_code_asks_again_with_the_reason(fake_cli):
    run = claude_login.start(fake_cli)
    _wait(run, {"link"})
    run.send_code("half")
    time.sleep(0.3)
    _wait(run, {"link"})
    assert "full code" in run.message
    assert run.send_code("good#code") is None
    assert _wait(run, {"done", "failed"}) == "done"
    run.cancel()


def test_an_empty_code_is_not_sent(fake_cli):
    run = claude_login.start(fake_cli)
    _wait(run, {"link"})
    assert run.send_code("  ")
    assert run.state == "link"
    run.cancel()


def test_a_new_start_stops_the_old_one(fake_cli):
    first = claude_login.start(fake_cli)
    _wait(first, {"link"})
    second = claude_login.start(fake_cli)
    assert first.state == "cancelled"
    assert claude_login.get(first.id) is None
    assert claude_login.get(second.id) is second
    second.cancel()


def test_the_routes_are_owner_only_and_drive_the_login(fake_cli, monkeypatch):
    from web import create_app
    app = create_app(testing=True)
    real_start = claude_login.start
    monkeypatch.setattr(claude_login, "start", lambda command=None: real_start(fake_cli))
    c = app.test_client()
    d = c.post("/api/claude-login/start").get_json()
    assert d["ok"]
    rid = d["id"]
    end = time.time() + 10
    while time.time() < end:
        d = c.get(f"/api/claude-login/{rid}").get_json()
        if d["state"] == "link":
            break
        time.sleep(0.05)
    assert d["url"].startswith("https://claude.ai/oauth/authorize")
    r = c.post(f"/api/claude-login/{rid}/code", json={"code": "good#code"})
    assert r.status_code == 200
    end = time.time() + 10
    while time.time() < end and d["state"] != "done":
        d = c.get(f"/api/claude-login/{rid}").get_json()
        time.sleep(0.05)
    assert d["state"] == "done"
    # A page from another site may not start a sign-in.
    r = c.post("/api/claude-login/start", headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
