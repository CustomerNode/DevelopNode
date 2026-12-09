"""A page served by a copy of an app the session started itself, that runs
into server errors when loaded, is sent back (handoff_evidence.fresh_copy_problems).

A copy started on its own often has its own empty database: it still draws
the page, so a screenshot or curl's "200" looks fine, while the page's own
calls fail and, in the user's browser with the host's sign-in cookies, the
page itself errors.  Copies that load clean pass."""

import http.server
import importlib.util
import threading

import pytest

from engine import handoff_evidence as he
from engine import handoff_rules as hr


def _facts(*commands, history=("please add a pricing section",)):
    return he.TurnFacts(actions=[he.Action(tool="Bash", detail=c, ok=True) for c in commands],
                        history=list(history), last_user=history[-1])


def _card(url, where="look"):
    needs = {"kind": "approve", "ask": "Ship the pricing section to staging?",
             "replies": [{"key": "A", "label": "Yes", "reply": "Yes", "recommended": True}]}
    card = {"type": "needs_you", "title": "Pricing section", "needs": needs}
    if where == "look":
        needs["look"] = [{"label": "Pricing page", "kind": "link", "url": url}]
    else:
        card["validate"] = {"how": "Open the page", "url": url}
    return card


@pytest.fixture
def loads(monkeypatch):
    monkeypatch.setenv("VIBENODE_LINK_CHECK", "1")
    seen = []

    def fake(url):
        seen.append(url)
        return fake.answer
    fake.answer = "POST /api/prefs/ 500"
    monkeypatch.setattr(hr, "page_errors", fake)
    return fake, seen


def test_a_copy_started_by_the_session_that_errors_is_sent_back(loads):
    fake, seen = loads
    facts = _facts("cd /work/pricing-wt && nohup ./venv/bin/python manage.py runserver 127.0.0.1:8433 &")
    out = he.fresh_copy_problems(_card("http://127.0.0.1:8433/pricing/"), facts)
    assert out and "server errors" in out[0] and "POST /api/prefs/ 500" in out[0]
    assert seen == ["http://127.0.0.1:8433/pricing/"]


def test_a_private_network_address_published_for_that_copy_counts(loads):
    facts = _facts("python manage.py runserver 127.0.0.1:8433 --noreload > /tmp/x.log 2>&1 &",
                   "tailscale serve --bg --https=8533 http://127.0.0.1:8433")
    url = "https://devbox.example-tail.ts.net:8533/pricing/"
    out = he.fresh_copy_problems(_card(url, where="validate"), facts)
    assert out and url in out[0]


def test_a_copy_that_loads_clean_passes(loads):
    fake, _ = loads
    fake.answer = None
    facts = _facts("npm run dev -- --port 8434")
    assert he.fresh_copy_problems(_card("http://127.0.0.1:8434/"), facts) == []


def test_a_server_the_session_did_not_start_is_not_loaded(loads):
    _, seen = loads
    facts = _facts("curl -s http://127.0.0.1:8433/pricing/")
    assert he.fresh_copy_problems(_card("http://127.0.0.1:8433/pricing/"), facts) == []
    assert seen == []


def test_a_static_file_server_is_not_an_app_copy(loads):
    _, seen = loads
    facts = _facts("python3 -m http.server 8435")
    assert he.fresh_copy_problems(_card("http://127.0.0.1:8435/index.html"), facts) == []
    assert seen == []


def test_the_suite_switch_turns_loading_off(loads, monkeypatch):
    _, seen = loads
    monkeypatch.setenv("VIBENODE_LINK_CHECK", "0")
    facts = _facts("uvicorn app:main --port 8436")
    assert he.fresh_copy_problems(_card("http://127.0.0.1:8436/"), facts) == []
    assert seen == []


def test_the_guidance_names_the_rule():
    assert "page whose own calls fail with server errors is sent back" in " ".join(hr.INSTRUCTIONS.split())


class _Page(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        body = (b"<!doctype html><html><body><h1>Pricing</h1>"
                b"<script>fetch('/api/prefs/', {method: 'POST'})</script></body></html>")
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        self.send_response(500)
        self.send_header("Content-Length", "0")
        self.end_headers()


@pytest.mark.skipif(importlib.util.find_spec("playwright") is None, reason="needs Playwright")
def test_the_probe_sees_a_call_the_page_makes_fail():
    """A page that draws fine (200) but whose own call fails: the case a
    screenshot hides."""
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Page)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}/pricing/"
        found = hr.page_errors(url)
    finally:
        srv.shutdown()
    if found is None:
        pytest.skip("no browser could be launched here")
    assert "POST /api/prefs/ 500" in found
