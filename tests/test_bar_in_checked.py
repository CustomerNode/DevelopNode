"""The bar a piece of work was started with is drawn inside Checked.

The summary check reads the bar from the session's own history and puts it on
the card as a ``bar`` block (src/engine/done_bar.py); ``barBlock`` in
src/web/static/js/last-card.js draws it as the last thing in the Checked
section: a hairline, the label "Done means", the sentence, then each proof with
whether it was shown since the last edit.  It is a recap, so it has nothing to
press; a proof the work asks to leave out is answered in the Approve band.

Structure runs the real file in node; layout runs the real stylesheets and the
real file in headless Chromium (skips without it).
"""
import json
import pathlib
import shutil
import subprocess

import pytest

from engine import done_bar as db
from tests._browser import launch_chromium
from tests.test_card_finding_band import SCRIPT
from tests.test_done_bar import BAR, History

ROOT = pathlib.Path(__file__).resolve().parents[1]
LAST_CARD = ROOT / "src" / "web" / "static" / "js" / "last-card.js"

P1, P2, P3 = "`pytest tests/test_export.py` passes", "Look: the March file opened", "Look: the export at phone size"
MEANS = "The export button saves every row of the month."
WHY = "The orders page has no phone layout yet"


def bar(a="proven", b="proven", c="proven", **extra):
    return dict({"means": MEANS, "checks": [{"what": P1, "state": a}, {"what": P2, "state": b},
                                            {"what": P3, "state": c}]}, **extra)


def card(**extra):
    return dict({"type": "done", "title": "Export button", "path": ["Orders page"],
                 "headline": "The export button saves every row.", "context": "x",
                 "answer": "It waits for the list now.", "explained": "## What\n" + "Words here. " * 12,
                 "full_answer": "## Full\nAll of it.", "what_was_done": "Changed the export.",
                 "checked": "Opened the exported file",
                 "verified": [{"check": "Export March", "result": "412 rows", "ok": True}],
                 "links": [{"label": "The export page", "kind": "link", "url": "/static/a.html"}],
                 "status": {"done": ["Export waits for the list"], "remaining": [], "broken": []},
                 "zoom": {"big": "Orders page", "task": "Fix the export", "now": "Export fixed"},
                 "needs": {"kind": "none", "why": "It is in.", "next": "Nothing follows."}}, **extra)


CARDS = {
    "gap": card(bar=bar(c="not_proven")),
    "shown": card(bar=bar()),
    "waiting": card(bar=bar(c="not_proven", changes=[{"what": P3, "reason": WHY, "approved": False}])),
    "approved": card(bar=bar(c="dropped", changes=[{"what": P3, "reason": WHY + ".", "approved": True}])),
    "late": card(bar=bar(late=True)),
    "missing": card(bar={"missing": True}),
    "none": card(),
    "added": card(bar={"means": MEANS, "checks": [{"what": P1, "state": "proven", "added": True},
                                                  {"what": P2, "state": "not_proven", "added": True}]}),
    "reworded": card(bar=bar(reworded="The export saves every row and says how many.")),
    "unreadable": card(bar=bar(unreadable=["make sure it is good", "it feels right"])),
    "no_reason": card(bar=bar(c="not_proven", changes=[{"what": P3, "reason": "", "approved": False}])),
    "escaped": card(bar={"means": "<b>bold</b> & `code`", "checks": [{"what": "<img src=x>", "state": "proven"}]}),
    "odd_state": card(bar=bar(c="half way")),
    "as_text": card(bar="the session wrote a sentence here"),
    "odd_lists": card(bar={"means": MEANS, "checks": "one line", "changes": "a line", "unreadable": 4}),
    "empty": card(bar={}),
    "alone": dict(card(bar=bar()), checked="", verified=[], links=[]),
}


def checked_of(html: str) -> str:
    return html[html.index('<div class="dt">Checked</div>'):html.index('<div class="dt">History</div>')]


def block_of(html: str) -> str:
    c = checked_of(html)
    return c[c.index('<div class="lm-barin">'):] if '<div class="lm-barin">' in c else ""


@pytest.fixture(scope="module")
def out():
    if shutil.which("node") is None:
        pytest.skip("node not installed")
    r = subprocess.run(["node", "-e", SCRIPT, str(LAST_CARD), json.dumps(CARDS)],
                       capture_output=True, text=True, encoding="utf-8", timeout=30, check=True)
    return json.loads(r.stdout)


# ── What is drawn ──────────────────────────────────────────────────────────

def test_the_bar_is_the_last_thing_in_checked(out):
    h = out["gap"]
    assert h.count("lm-barin") == 1
    c = checked_of(h)
    # The session's own line, its checks and the things it looked at come first.
    # The session's line is the summary; the Details fold holds the rest.
    assert c.index("Opened the exported file") < c.index("lm-ckfold") < c.index("Export March") < c.index("lm-ckrows") < c.index("lm-barin")
    b = block_of(h)
    assert b.index('<div class="lm-barlbl">Done means</div>') < b.index(MEANS) < b.index("<ul")
    assert b.count("<li") == 3


def test_each_proof_says_whether_it_was_shown(out):
    rows = block_of(out["gap"]).split("<li")[1:]
    assert 'class="proven"' in rows[0] and 'class="ic ok"' in rows[0] and "<code>pytest tests/test_export.py</code> passes" in rows[0]
    assert 'class="y"' not in rows[0] and 'class="y"' not in rows[1]          # a proof that was shown needs no note
    assert 'class="not_proven"' in rows[2] and 'class="ic todo"' in rows[2]
    assert "Not shown since the last edit" in rows[2]
    assert "Not shown" not in block_of(out["shown"])


def test_a_proof_left_out_with_approval_is_struck_and_says_so(out):
    b = block_of(out["approved"])
    row = b.split("<li")[3]
    assert 'class="dropped"' in row and "Left out, with your approval" in row
    assert "You approved leaving out Look: the export at phone size. Reason given: " + WHY + "." in b
    assert WHY + ".." not in b and "waits for your approval" not in b


def test_a_proof_it_asks_to_leave_out_points_at_the_approve_band(out):
    b = block_of(out["waiting"])
    assert ("It asks to leave out Look: the export at phone size. Reason given: " + WHY +
            ". That waits for your approval, further down.") in b
    assert 'class="not_proven"' in b.split("<li")[3]                        # it still stands until approved
    assert "No reason was given. That waits for your approval, further down." in block_of(out["no_reason"])


def test_a_bar_set_late_says_so_beside_the_sentence(out):
    assert MEANS + ' <span class="late">(set after the first edit)</span>' in block_of(out["late"])
    assert "set after the first edit" not in block_of(out["shown"])


def test_work_with_no_bar_says_so_in_one_line(out):
    b = block_of(out["missing"])
    assert "Done means" in b and "No bar was set for this work before its first edit." in b
    assert "<li" not in b


def test_a_proof_added_later_a_restated_sentence_and_lines_no_rule_can_settle_are_named(out):
    rows = block_of(out["added"]).split("<li")[1:]
    assert 'class="y">Added after the bar was set</span>' in rows[0]
    assert "Added after the bar was set · Not shown since the last edit" in rows[1]
    assert "Later restated as: The export saves every row and says how many." in block_of(out["reworded"])
    assert "2 proof lines no rule can settle: make sure it is good; it feels right." in block_of(out["unreadable"])


def test_a_summary_with_no_bar_is_drawn_as_before(out):
    assert "lm-bar" not in out["none"] and "Done means" not in out["none"]
    assert "lm-barin" not in out["empty"] and "lm-barin" not in out["as_text"]


def test_it_is_a_recap_with_nothing_to_press(out):
    for key in ("gap", "waiting", "approved", "missing", "unreadable"):
        b = block_of(out[key])
        assert b and "<button" not in b and "<a " not in b and "data-" not in b, key


def test_the_bars_words_are_text_never_markup(out):
    b = block_of(out["escaped"])
    assert "<b>bold</b>" not in b and "<img" not in b
    assert "&lt;b&gt;bold&lt;/b&gt; &amp; <code>code</code>" in b and "&lt;img src=x&gt;" in b


def test_a_block_in_an_odd_shape_never_breaks_the_summary(out):
    for key in ("odd_state", "as_text", "odd_lists", "empty"):
        assert "Review &amp; respond" in out[key], key                      # the whole summary was drawn
    assert 'class="not_proven"' in block_of(out["odd_state"]).split("<li")[3]   # an unknown state is not a pass
    odd = block_of(out["odd_lists"])
    assert MEANS in odd and "<li" not in odd and "lm-barchg" not in odd


def test_with_nothing_else_listed_the_bar_is_the_section(out):
    c = checked_of(out["alone"])
    # Behind Details, the bar is the whole of what it holds.
    assert "Nothing listed." not in c and c.index('<div class="lm-ckmore" hidden>') + len('<div class="lm-ckmore" hidden>') == c.index('<div class="lm-barin">')


# ── The record is what is drawn ────────────────────────────────────────────

def test_what_the_record_holds_is_what_the_summary_shows(tmp_path):
    if shutil.which("node") is None:
        pytest.skip("node not installed")
    h = History(tmp_path)
    h.says(BAR).edit("src/importer.py").run("pytest tests/test_importer.py")
    made = db.attach(card(), h.read())
    assert set(made["bar"]) <= {"means", "checks", "late", "reworded", "unreadable", "changes"}   # every key is drawn
    r = subprocess.run(["node", "-e", SCRIPT, str(LAST_CARD), json.dumps({"x": made})],
                       capture_output=True, text=True, encoding="utf-8", timeout=30, check=True)
    b = block_of(json.loads(r.stdout)["x"])
    assert "the importer skips blank rows." in b
    rows = b.split("<li")[1:]
    assert 'class="proven"' in rows[0] and "<code>pytest tests/test_importer.py</code> passes" in rows[0]
    assert 'class="not_proven"' in rows[1] and "Look: the import page lists twelve rows" in rows[1]


# ── How it sits on the page ────────────────────────────────────────────────

PAGE ="""<html data-theme="{theme}"><head><style>{app}</style><style>{card}</style></head>
<body><div class="conversation live-log"><div class="msg assistant">
<div class="msg-body msg-content" id="h"></div></div></div><div id="out"></div></body></html>"""

LONG = "`python -m pytest tests/test_export.py::test_every_row_of_a_month_with_five_thousand_orders_is_written` passes"
SHOWN = [CARDS["waiting"], CARDS["approved"], CARDS["alone"],
         card(bar={"means": MEANS, "checks": [{"what": LONG, "state": "not_proven"}]})]

GEOM = r"""() => {
  const box = el => { const r = el.getBoundingClientRect(); return { l: r.left, r: r.right, t: r.top, b: r.bottom }; };
  const cs = (el, p) => getComputedStyle(el)[p];
  return [...document.querySelectorAll('.lm')].map(c => {
    const ck = c.querySelector('.lm-checked'), bar = ck.querySelector('.lm-barin');
    ck.querySelectorAll('.lm-ckmore').forEach(e => { e.hidden = false; });   // measured with Details open
    const own = ck.querySelector('.dd > .lm-line'), ownIc = ck.querySelector('.lm-ckmore > .lm-list .ic'),
          ownW = ck.querySelector('.lm-ckmore > .lm-list .w');
    const first = bar.querySelector('li'), dropped = bar.querySelector('li.dropped .t');
    return {
      card: box(c), bar: box(bar), lbl: box(bar.querySelector('.lm-barlbl')),
      means: box(bar.querySelector('.lm-barmeans')),
      own: own ? box(own) : null, ownIc: ownIc ? box(ownIc) : null, ownW: ownW ? box(ownW) : null,
      ic: box(first.querySelector('.ic')), w: box(first.querySelector('.w')),
      rule: cs(bar, 'borderTopWidth'), padTop: cs(bar, 'paddingTop'),
      lblSize: cs(bar.querySelector('.lm-barlbl'), 'fontSize'), lblColor: cs(bar.querySelector('.lm-barlbl'), 'color'),
      dtSize: cs(ck.querySelector('.dt'), 'fontSize'), dtColor: cs(ck.querySelector('.dt'), 'color'),
      meansColor: cs(bar.querySelector('.lm-barmeans'), 'color'),
      struck: dropped ? cs(dropped, 'textDecorationLine') : '',
      kept: cs(bar.querySelector('li:not(.dropped) .t'), 'textDecorationLine'),
      inkR: Math.max(...[...bar.querySelectorAll('code, .t, .y, p')].flatMap(e => [...e.getClientRects()].map(r => r.right))),
      docWide: document.documentElement.scrollWidth - window.innerWidth,
      gaps: [...bar.children].slice(1).map((e, i) => Math.round((e.getBoundingClientRect().top -
        bar.children[i].getBoundingClientRect().bottom) * 100) / 100),
    };
  });
}"""


@pytest.fixture(scope="module", params=[(900, "dark"), (390, "dark"), (390, "light")],
                ids=["web-dark", "phone-dark", "phone-light"])
def geom(request):
    width, theme = request.param
    # Asked for here, not at the top of the file: without a browser only the
    # layout tests are skipped, and what is drawn is still checked.
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as p:
        try:
            b = launch_chromium(p.chromium)
        except Exception as e:  # no browser installed
            pytest.skip(f"no Chromium: {e}")
        pg = b.new_page(viewport={"width": width, "height": 1000})
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.set_content(PAGE.format(theme=theme, app=(ROOT / "src/web/static/style.css").read_text(encoding="utf-8"),
                                   card=(ROOT / "src/web/static/css/last-card.css").read_text(encoding="utf-8")))
        pg.add_script_tag(content=LAST_CARD.read_text(encoding="utf-8"))
        # The same summaries twice: in the thread, and outside it, where one opened full screen is drawn.
        pg.evaluate("cs => { const h = cs.map(c => VNLastCard.render(c)).join(''); "
                    "document.getElementById('h').innerHTML = h; document.getElementById('out').innerHTML = h; }", SHOWN)
        got = pg.evaluate(GEOM)
        b.close()
        assert not errors, errors
        yield got


def near(a, b, by=0.75):
    return abs(a - b) <= by


def test_the_bar_starts_on_the_sections_own_edges(geom):
    g = geom[0]
    assert near(g["lbl"]["l"], g["own"]["l"]) and near(g["means"]["l"], g["own"]["l"])
    assert near(g["ic"]["l"], g["ownIc"]["l"]) and near(g["w"]["l"], g["ownW"]["l"])   # one column of marks, one of text
    assert g["bar"]["t"] > g["own"]["b"]


def test_its_lines_are_spaced_the_same_in_the_thread_and_outside_it(geom):
    n = len(SHOWN)
    for inside, outside in zip(geom[:n], geom[n:]):
        assert inside["gaps"] == outside["gaps"] and len(inside["gaps"]) >= 1
        assert all(g == 7 for g in inside["gaps"]), inside["gaps"]


def test_a_hairline_parts_it_from_the_sessions_own_checks_and_only_then(geom):
    assert geom[0]["rule"] == "1px" and geom[0]["padTop"] == "12px"
    assert geom[2]["rule"] == "0px" and geom[2]["padTop"] == "0px"          # nothing above it to part it from


def test_its_label_is_the_section_labels_voice(geom):
    g = geom[0]
    assert g["lblSize"] == g["dtSize"] == "12px" and g["lblColor"] == g["dtColor"]
    assert g["lblColor"] != g["meansColor"]                                   # the sentence reads as text, the label as a label


def test_only_a_proof_left_out_is_struck_through(geom):
    assert geom[1]["struck"] == "line-through"
    assert geom[0]["kept"] == "none" and geom[1]["kept"] == "none"


def test_a_long_command_wraps_inside_the_summary(geom):
    for g in geom:
        assert g["docWide"] <= 0                                          # the page never scrolls sideways
        assert g["inkR"] <= g["bar"]["r"] + 0.5 <= g["card"]["r"] + 0.5      # every line of it ends inside the summary
