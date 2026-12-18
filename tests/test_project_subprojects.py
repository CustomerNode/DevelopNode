"""Sub-projects in the Projects window: a sub-project is drawn under its
parent, a parent folds and then carries the family's totals, the right-click
menu makes and moves sub-projects, and dragging a project onto another nests
it.

Browser: ``_renderProjectOverlay``, ``_wireProjectNest`` and
``_projectContextMenu`` in ``src/web/static/js/app.js``, run in the real page
in headless Chromium with only the network faked.  Server side:
``tests/test_project_tree.py``.
"""
import json

import pytest

from tests._browser import shared_browser_scope
from tests._fake_app import FakeApp, fake_sessions, PROJECT, CWD

ROWS = '#project-list .project-item[data-encoded]:not(.project-item-all):not(.project-item-add)'


@pytest.fixture(scope="module")
def browser():
    with shared_browser_scope() as b:
        yield b


def _app(browser, extra=(), **kw):
    """Alpha holds Atlas; Beta and Gamma (the open project) are on their own.
    ``extra``: more sub-projects of Alpha, ``(id, name)``."""
    projects = [
        {"encoded": "proj-alpha", "display": "C:/test/alpha", "custom_name": "Alpha", "session_count": 3},
        {"encoded": "proj-atlas", "display": "C:/test/alpha/subprojects/atlas", "custom_name": "Atlas", "session_count": 4},
        {"encoded": "proj-beta", "display": "C:/test/beta", "custom_name": "Beta", "session_count": 1},
        {"encoded": PROJECT, "display": CWD, "custom_name": "Gamma", "session_count": 2},
    ] + [{"encoded": e, "display": "C:/test/alpha/subprojects/" + n.lower(), "custom_name": n, "session_count": 1}
         for e, n in extra]
    state = {"parents": {"proj-atlas": "proj-alpha", **{e: "proj-alpha" for e, _ in extra}},
             "moves": [], "made": [], "order": []}

    def rows():
        # As the server does: every project in the saved order, each
        # sub-project under its parent in its own place among its siblings.
        rank = {e: i for i, e in enumerate(state["order"])}
        ranked = sorted(projects, key=lambda p: rank.get(p["encoded"], len(rank)))
        tops = [p for p in ranked if p["encoded"] not in state["parents"]]
        out = []

        def place(p, parent=None):
            row = dict(p, parent=parent) if parent else dict(p)
            if p["encoded"] in rank:
                row["ordered"] = True
            out.append(row)
            for c in ranked:
                if state["parents"].get(c["encoded"]) == p["encoded"]:
                    place(c, p["encoded"])

        for p in tops:
            place(p)
        return out

    def move(req):
        if req.method != "POST":   # the page asking whether the server has the route
            return 405, {}
        body = json.loads(req.post_data or "{}")
        state["moves"].append(body)
        if body["parent"]:
            state["parents"][body["encoded"]] = body["parent"]
        else:
            state["parents"].pop(body["encoded"], None)
        return 200, {"ok": True, "projects": rows()}

    def make(req):
        body = json.loads(req.post_data or "{}")
        state["made"].append(body)
        enc = "proj-" + body["name"].lower()
        projects.append({"encoded": enc, "display": "C:/test/made/" + body["name"],
                         "custom_name": body["name"], "session_count": 0})
        state["parents"][enc] = body["parent"]
        return 200, {"ok": True, "encoded": enc, "projects": rows()}

    def order(req):
        state["order"] = json.loads(req.post_data or "{}").get("order")
        return 200, {"ok": True, "order": state["order"]}

    counts = {"proj-alpha": {"needs": 1, "standby": 0, "working": 2},
              "proj-atlas": {"needs": 2, "standby": 1, "working": 1}}
    app = FakeApp(browser, fake_sessions(2), extra_routes={
        "/api/project-parent": move, "/api/sub-project": make, "/api/project-order": order,
        "/api/project-status": lambda req: (200, counts), "/api/projects": lambda req: (200, rows())}, **kw)
    return app, state


def _wait(app, cond, ms=3000):
    for _ in range(ms // 50):
        if cond():
            return True
        app.page.wait_for_timeout(50)
    return cond()


def _open(app):
    app.page.evaluate("() => { window.__picked = null; window.selectProjectFromOverlay = e => { window.__picked = e; }; openProjectOverlay(); }")
    assert _wait(app, lambda: len(_tree(app)) >= 3)
    # Making and moving sub-projects is offered once the server answers for it.
    app.page.wait_for_selector("#project-list.sub-projects-on")


def _tree(app):
    """Every project row on screen, top to bottom: ``[name, parent's id or None]``."""
    return app.eval(f"""() => [...document.querySelectorAll('{ROWS}')].map(r => {{
      const k = r.closest('.project-kids');
      return [r.dataset.name, k ? k.dataset.kidsOf : null];
    }})""")


def _row(app, name):
    return app.page.locator(f'{ROWS}[data-name="{name}"]')


def _menu(app, name):
    """Right-click ``name``; the menu's rows as ``[label, switched off, note]``."""
    _row(app, name).click(button="right", position={"x": 60, "y": 12})
    app.page.wait_for_selector(".project-ctx-menu")
    return _menu_rows(app)


def _menu_rows(app):
    return app.eval("""() => [...document.querySelectorAll('.project-ctx-menu .ws-ctx-item')].map(i => [
      i.querySelector('.vn-ctx-lbl').textContent, i.getAttribute('aria-disabled') === 'true',
      (i.querySelector('.project-ctx-note') || {}).textContent || ''])""")


def _box(app, locator, what):
    """Where ``locator`` is on screen.  The list is redrawn when its counts
    arrive, and a row measured while it is being replaced has no box: ask
    again until the row on screen answers.  A failure says what the page showed."""
    box = None
    for _ in range(60):
        box = locator.bounding_box() if locator.count() else None
        if box:
            break
        app.page.wait_for_timeout(50)
    assert box, (what, app.eval("""() => ({
      open: document.getElementById('project-overlay').classList.contains('show'),
      dragging: !!window._projDragActive, ghost: !!document.querySelector('.project-nest-ghost'),
      strip: !!document.querySelector('.project-nest-top'),
      rows: [...document.querySelectorAll('#project-list .project-item[data-encoded]')].map(r => r.dataset.name || r.dataset.encoded),
    })"""))
    return box


def _drag(app, name, to, *, drop=True):
    """Drag row ``name`` with the mouse onto ``to`` (a row's name, or a CSS
    selector that exists once the drag has begun); the label it shows there."""
    a = _box(app, _row(app, name), name)
    x, y = a["x"] + 150, a["y"] + a["height"] / 2
    app.page.mouse.move(x, y)
    app.page.mouse.down()
    app.page.mouse.move(x + 4, y + 8, steps=3)
    t = _box(app, app.page.locator(to) if to.startswith(".") else _row(app, to), to)
    app.page.mouse.move(t["x"] + 150, t["y"] + t["height"] / 2, steps=8)
    said = app.eval("() => { const g = document.querySelector('.project-nest-ghost em'); return g ? g.textContent : null; }")
    if drop:
        app.page.mouse.up()
    return said


@pytest.mark.slow
def test_a_sub_project_is_drawn_under_its_parent_and_a_parent_folds(browser):
    app, state = _app(browser)
    try:
        _open(app)
        assert _tree(app) == [["Alpha", None], ["Atlas", "proj-alpha"], ["Beta", None], ["Gamma", None]]
        # Only a project with sub-projects has a fold arrow; the sub-project is indented.
        assert app.eval(f"() => [...document.querySelectorAll('{ROWS}')].filter(r => r.querySelector('.project-fold')).map(r => r.dataset.name)") == ["Alpha"]
        left = lambda n: _box(app, _row(app, n).locator(".project-item-mark"), n)["x"]
        assert left("Atlas") > left("Alpha") + 20 and left("Beta") == left("Alpha")
        cols = app.eval("() => document.getElementById('project-list').classList.contains('ps-cols-on')")
        assert cols, "the three status columns are how the totals are read here"
        nums = lambda n: app.eval(
            "n => [...document.querySelectorAll('" + ROWS + "[data-name=\"' + n + '\"] .ps-n')].map(e => e.textContent.trim())", n)
        # Most urgent first: Needs you, Working, Standby (Alpha: 1 needs you, 2 working, none on standby).
        assert _wait(app, lambda: nums("Alpha") == ["1", "2", "·"]), nums("Alpha")
        assert app.eval("() => [...document.querySelectorAll('#project-list .ps-head > span[title]')].map(s => s.title)") == \
            ["Needs you", "Working", "Standby"]

        # Folding hides the sub-project, opens nothing, and the parent's row
        # then carries the family's totals and says what is inside.
        _row(app, "Alpha").locator(".project-fold").click()
        assert _tree(app) == [["Alpha", None], ["Beta", None], ["Gamma", None]]
        assert app.eval("() => window.__picked") is None
        assert nums("Alpha") == ["3", "3", "1"]
        inside = _row(app, "Alpha").locator(".project-item-path")
        assert inside.text_content() == "1 sub-project inside" and inside.is_visible()

        # The fold is remembered on this device, and the arrow beside All
        # projects still opens its own list, not a project's.
        app.page.evaluate("() => { closeProjectOverlay(); openProjectOverlay(); }")
        assert _wait(app, lambda: _tree(app) == [["Alpha", None], ["Beta", None], ["Gamma", None]])
        app.page.click(".project-item-all .ap-fold")
        assert app.eval("() => !!document.querySelector('#project-list .ap-sub')")
        assert len(_tree(app)) == 3
        _row(app, "Alpha").locator(".project-fold").click()
        assert _tree(app)[1] == ["Atlas", "proj-alpha"]

        # A plain click still opens the project that was clicked, parent or sub-project.
        _row(app, "Atlas").click(position={"x": 60, "y": 12})
        assert app.eval("() => window.__picked") == "proj-atlas"
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
def test_the_menu_moves_a_project_in_and_out(browser):
    app, state = _app(browser)
    try:
        _open(app)
        # A project that has sub-projects cannot be moved into another.
        # A project with a sub-project can still go into another: two levels fit.
        assert _menu(app, "Alpha") == [["New sub-project…", False, ""], ["Move into…", False, ""],
                                       ["Rename", False, ""], ["Edit description…", False, ""], ["Delete", False, ""]]
        app.page.click('#project-card .project-header h2')
        assert [r[0] for r in _menu(app, "Beta")] == ["New sub-project…", "Move into…", "Rename", "Edit description…", "Delete"]
        app.page.click('#project-card .project-header h2')

        # A sub-project: out to the top level, or into another project.  The
        # second page lists the top-level projects other than its own parent.
        assert [r[0] for r in _menu(app, "Atlas")] == ["Move to top level", "New sub-project…", "Move into…", "Rename", "Edit description…", "Delete"]
        app.page.click(".project-ctx-menu [data-action='into']")
        assert [r[0] for r in _menu_rows(app)] == ["Move into", "Beta", "Gamma"]
        app.page.click(".project-ctx-menu .project-ctx-back")
        assert _menu_rows(app)[0][0] == "Move to top level"
        app.page.click(".project-ctx-menu [data-action='into']")
        app.page.click(".project-ctx-menu [data-action='into:proj-beta']")
        assert _wait(app, lambda: state["moves"] == [{"encoded": "proj-atlas", "parent": "proj-beta"}]), state["moves"]
        assert _wait(app, lambda: _tree(app) == [["Alpha", None], ["Beta", None], ["Atlas", "proj-beta"], ["Gamma", None]]), _tree(app)
        assert app.eval("() => !document.querySelector('.project-ctx-menu')")

        _menu(app, "Atlas")
        app.page.click(".project-ctx-menu [data-action='top']")
        assert _wait(app, lambda: state["moves"][-1] == {"encoded": "proj-atlas", "parent": ""}), state["moves"]
        assert _wait(app, lambda: all(parent is None for _, parent in _tree(app))), _tree(app)
        assert app.eval("() => window.__picked") is None
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
def test_new_sub_project_names_it_and_shows_it_under_its_parent(browser):
    app, state = _app(browser)
    try:
        _open(app)
        _menu(app, "Beta")
        app.page.click(".project-ctx-menu [data-action='new-sub']")
        app.page.wait_for_selector("text=New Sub-project", timeout=5000)
        field = app.page.locator("input[placeholder='Sub-project name']")
        field.fill("Drafts")
        field.press("Enter")
        assert _wait(app, lambda: state["made"] == [{"parent": "proj-beta", "name": "Drafts"}]), state["made"]
        assert _wait(app, lambda: ["Drafts", "proj-beta"] in _tree(app)), _tree(app)
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
def test_dragging_a_project_onto_another_makes_it_a_sub_project(browser):
    app, state = _app(browser)
    try:
        _open(app)
        # Onto a project: the label says what letting go does, the target is
        # marked, and the drop saves the move without opening anything.
        assert _drag(app, "Gamma", "Beta", drop=False) == "Sub-project of Beta"
        assert app.eval(f"() => [...document.querySelectorAll('{ROWS}.nest-target')].map(r => r.dataset.name)") == ["Beta"]
        assert app.eval("() => !document.querySelector('.project-nest-top')"), "the strip is for a sub-project only"
        app.page.mouse.up()
        assert _wait(app, lambda: state["moves"] == [{"encoded": PROJECT, "parent": "proj-beta"}]), state["moves"]
        assert _wait(app, lambda: ["Gamma", "proj-beta"] in _tree(app)), _tree(app)
        assert app.eval("() => !document.querySelector('.project-nest-ghost') && !window._projDragActive")
        assert app.eval("() => window.__picked") is None

        # Onto a sub-project: a second level, nested under it.
        assert _drag(app, "Gamma", "Atlas") == "Sub-project of Atlas"
        assert _wait(app, lambda: state["moves"][-1] == {"encoded": PROJECT, "parent": "proj-atlas"}), state["moves"]
        assert _wait(app, lambda: ["Gamma", "proj-atlas"] in _tree(app)), _tree(app)

        # Refused moves say why and save nothing: past two levels with what is
        # under it, into its own sub-project, into the project it is already in.
        moves = len(state["moves"])
        assert _drag(app, "Alpha", "Beta") == "Too deep with its sub-projects"
        assert _drag(app, "Alpha", "Atlas") == "Cannot go into its own sub-project"
        assert _drag(app, "Gamma", "Atlas") == "Already in Atlas"
        # Onto a project already two levels down: into the one above it.
        assert _drag(app, "Beta", "Gamma", drop=False) == "Sub-project of Atlas"
        app.page.keyboard.press("Escape")
        app.page.mouse.up()
        app.page.wait_for_timeout(200)
        assert len(state["moves"]) == moves

        # A sub-project dragged to the strip over the top of the list goes
        # back to the top level.
        assert _drag(app, "Gamma", ".project-nest-top") == "Top level"
        assert _wait(app, lambda: state["moves"][-1] == {"encoded": PROJECT, "parent": ""}), state["moves"]
        assert _wait(app, lambda: ["Gamma", None] in _tree(app)), _tree(app)
        assert app.eval("() => !document.querySelector('.project-nest-top')")

        moves = len(state["moves"])
        assert _drag(app, "Atlas", "Alpha") == "Already in Alpha"
        # Escape lets go of a drag without moving anything.
        assert _drag(app, "Gamma", "Beta", drop=False) == "Sub-project of Beta"
        app.page.keyboard.press("Escape")
        app.page.mouse.up()
        app.page.wait_for_timeout(300)
        assert len(state["moves"]) == moves and app.eval("() => !document.querySelector('.project-nest-ghost')")
        # Let go beside the window: nothing moves and the window stays open.
        a = _box(app, _row(app, "Gamma"), "Gamma")
        app.page.mouse.move(a["x"] + 150, a["y"] + a["height"] / 2)
        app.page.mouse.down()
        app.page.mouse.move(a["x"] + 150, a["y"] + a["height"] / 2 + 9, steps=3)
        app.page.mouse.move(12, a["y"], steps=6)
        app.page.mouse.up()
        app.page.wait_for_timeout(200)
        assert app.eval("() => document.getElementById('project-overlay').classList.contains('show')")
        # Let go on the row it started from: the project is not opened.
        app.page.mouse.move(a["x"] + 150, a["y"] + a["height"] / 2)
        app.page.mouse.down()
        app.page.mouse.move(a["x"] + 160, a["y"] + a["height"] / 2 + 6, steps=3)
        app.page.mouse.up()
        app.page.wait_for_timeout(200)
        assert len(state["moves"]) == moves
        assert app.eval("() => window.__picked") is None
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
def test_edit_order_arranges_the_top_level_only(browser):
    app, state = _app(browser)
    try:
        _open(app)
        app.page.click(".project-edit-order")
        assert _tree(app) == [["Alpha", None], ["Beta", None], ["Gamma", None]]
        assert _row(app, "Alpha").locator(".project-item-path").text_content() == "1 sub-project inside"
        assert app.eval("() => !document.querySelector('#project-list .project-fold')")
        a, t = _box(app, _row(app, "Gamma"), "Gamma"), _box(app, _row(app, "Alpha"), "Alpha")
        x = a["x"] + 120
        app.page.mouse.move(x, a["y"] + a["height"] / 2)
        app.page.mouse.down()
        app.page.mouse.move(x, a["y"] + a["height"] / 2 - 10, steps=3)
        app.page.mouse.move(x, t["y"] + 2, steps=12)
        app.page.mouse.up()
        # The whole order is saved, sub-projects included, so a family keeps its own order.
        assert _wait(app, lambda: state["order"] == [PROJECT, "proj-alpha", "proj-atlas", "proj-beta"]), state["order"]
        assert not state["moves"], "a drag in Edit order never nests a project"
        # Done: the sub-project is back under its parent, in the new order.
        app.page.click(".project-edit-order")
        assert _wait(app, lambda: _tree(app) == [["Gamma", None], ["Alpha", None], ["Atlas", "proj-alpha"], ["Beta", None]]), _tree(app)
        assert not app.errors, app.errors
    finally:
        app.close()


def _edge_drag(app, name, to, where):
    """Drag ``name`` to the top or bottom edge of row ``to``; the label shown there."""
    a = _box(app, _row(app, name), name)
    x, y = a["x"] + 150, a["y"] + a["height"] / 2
    app.page.mouse.move(x, y)
    app.page.mouse.down()
    app.page.mouse.move(x + 4, y + 8, steps=3)
    t = _box(app, _row(app, to), to)
    ty = t["y"] + 3 if where == "top" else t["y"] + t["height"] - 3
    app.page.mouse.move(t["x"] + 150, ty, steps=8)
    said = app.eval("() => document.querySelector('.project-nest-ghost em').textContent")
    line = app.eval("() => { const r = document.querySelector('.order-before, .order-after'); return r ? [r.dataset.name, r.classList.contains('order-after') ? 'after' : 'before'] : null; }")
    app.page.mouse.up()
    return said, line


@pytest.mark.slow
def test_dragging_to_a_rows_edge_puts_it_there_and_the_order_is_saved(browser):
    app, state = _app(browser, extra=[("proj-apex", "Apex")])
    try:
        _open(app)
        assert _tree(app) == [["Alpha", None], ["Atlas", "proj-alpha"], ["Apex", "proj-alpha"], ["Beta", None], ["Gamma", None]]
        # The top edge of a project at the same level: above it, nothing nested.
        said, line = _edge_drag(app, "Gamma", "Alpha", "top")
        assert said == "Above Alpha" and line == ["Alpha", "before"], (said, line)
        assert _wait(app, lambda: state["order"][:1] == [PROJECT]), state["order"]
        assert not state["moves"], "an edge drop reorders and never nests"
        assert _wait(app, lambda: _tree(app) == [["Gamma", None], ["Alpha", None], ["Atlas", "proj-alpha"], ["Apex", "proj-alpha"], ["Beta", None]]), _tree(app)
        # Below a project with sub-projects: after its whole family.
        said, line = _edge_drag(app, "Gamma", "Alpha", "bottom")
        assert said == "Below Alpha", said
        assert _wait(app, lambda: _tree(app) == [["Alpha", None], ["Atlas", "proj-alpha"], ["Apex", "proj-alpha"], ["Gamma", None], ["Beta", None]]), _tree(app)
        # Sub-projects are ordered among themselves the same way.
        said, _ = _edge_drag(app, "Apex", "Atlas", "top")
        assert said == "Above Atlas", said
        assert _wait(app, lambda: _tree(app)[1:3] == [["Apex", "proj-alpha"], ["Atlas", "proj-alpha"]]), _tree(app)
        assert state["order"] == ["proj-alpha", "proj-apex", "proj-atlas", PROJECT, "proj-beta"], state["order"]
        # A project at another level takes no edge drop: its middle still nests.
        said, line = _edge_drag(app, "Beta", "Atlas", "top")
        assert line is None and said.startswith("Sub-project of"), (said, line)
        # Opened again (a reload, another device), the list comes back in that order.
        app.page.evaluate("() => closeProjectOverlay()")
        state["moves"].clear()
        _open(app)
        assert _tree(app)[0] == ["Alpha", None] and _tree(app)[1] == ["Apex", "proj-alpha"], _tree(app)
        assert app.eval("() => document.querySelector('.project-sortline').textContent").startswith("Your order")
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
def test_on_a_phone_the_same_choices_are_a_sheet(browser):
    app, state = _app(browser, viewport={"width": 390, "height": 800})
    try:
        _open(app)
        fire = """n => document.querySelector('""" + ROWS + """[data-name="' + n + '"]').dispatchEvent(
          new MouseEvent('contextmenu', {bubbles: true, cancelable: true, clientX: 60, clientY: 200}))"""
        labels = lambda: app.eval("() => [...document.querySelectorAll('#mobile-sheet.show .sheet-item')].map(e => e.textContent.trim())")
        app.eval(fire, "Atlas")
        assert _wait(app, lambda: len(labels()) == 6), labels()
        assert labels()[0] == "Move to top level" and labels()[2].startswith("Move into…")
        app.page.locator("#mobile-sheet .sheet-item", has_text="Move into…").click()
        assert _wait(app, lambda: labels()[1:] == ["Beta", "Gamma"] and "Back" in labels()[0]), labels()
        app.page.locator("#mobile-sheet .sheet-item", has_text="Gamma").click()
        assert _wait(app, lambda: state["moves"] == [{"encoded": "proj-atlas", "parent": PROJECT}]), state["moves"]
        assert _wait(app, lambda: ["Atlas", PROJECT] in _tree(app)), _tree(app)
        assert app.eval("() => !document.querySelector('#mobile-sheet.show')")
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
def test_a_server_without_the_routes_is_offered_none_of_it(browser):
    """The web server keeps the code it started with: a newer page on an older
    server draws the plain list and offers only Rename and Delete."""
    gone = lambda req: (404, {})
    app = FakeApp(browser, fake_sessions(2), extra_routes={
        "/api/project-parent": gone, "/api/sub-project": gone,
        "/api/projects": lambda req: (200, [
            {"encoded": "proj-alpha", "display": "C:/test/alpha", "custom_name": "Alpha", "session_count": 3},
            {"encoded": PROJECT, "display": CWD, "custom_name": "Gamma", "session_count": 2}])})
    try:
        app.page.evaluate("() => openProjectOverlay()")
        assert _wait(app, lambda: len(_tree(app)) == 2)
        assert _wait(app, lambda: any("/api/project-parent" in r for r in app.requests))
        app.page.wait_for_timeout(150)
        assert app.eval("() => !document.querySelector('#project-list.sub-projects-on')")
        assert [r[0] for r in _menu(app, "Alpha")] == ["Rename", "Edit description…", "Delete"]
        app.page.click('#project-card .project-header h2')
        assert _drag(app, "Alpha", "Gamma") is None, "no drag starts"
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
def test_move_to_project_shows_the_tree(browser):
    """A session's Move to Project lists the destinations as the Projects
    window does, so a session can go into a project or a sub-project."""
    app, state = _app(browser)
    try:
        _open(app)
        app.eval("() => closeProjectOverlay()")
        cards = """() => [...document.querySelectorAll('#pm-overlay .mtp-card')].map(c => [
          c.querySelector('.kanban-drill-chooser-title').firstChild.textContent,
          c.closest('.mtp-kids') ? 'under' : 'top', c.classList.contains('mtp-here')])"""
        # In a project with nothing under it: the others, each sub-project under its project.
        app.eval("() => _mtpRenderPicker(document.getElementById('pm-overlay'), _allProjects, 'proj-beta')")
        assert app.eval(cards) == [["Alpha", "top", False], ["Atlas", "under", False], ["Gamma", "top", False]]
        # In a project that has sub-projects: it stays, marked and not a choice,
        # so its sub-project keeps its place under it.
        app.eval("() => _mtpRenderPicker(document.getElementById('pm-overlay'), _allProjects, 'proj-alpha')")
        assert app.eval(cards) == [["Alpha", "top", True], ["Atlas", "under", False], ["Beta", "top", False], ["Gamma", "top", False]]
        app.eval("() => { window.__moved = []; window._mtpDoMove = e => window.__moved.push(decodeURIComponent(e)); }")
        app.page.click("#pm-overlay .mtp-card.mtp-here", force=True)
        app.page.click("#pm-overlay .mtp-kids .mtp-card")
        assert app.eval("() => window.__moved") == ["proj-atlas"]
        indent = app.eval("""() => { const [t, k] = ['Alpha', 'Atlas'].map(n => [...document.querySelectorAll('#pm-overlay .mtp-card')]
          .find(c => c.textContent.startsWith(n)).getBoundingClientRect().left); return k - t; }""")
        assert indent > 30, indent
        assert not app.errors, app.errors
    finally:
        app.close()


def _deep_app(browser, **kw):
    """Alpha > Atlas > Gamma: three levels."""
    app, state = _app(browser, **kw)
    state["parents"][PROJECT] = "proj-atlas"
    return app, state


@pytest.mark.slow
def test_a_second_level_nests_folds_and_has_its_own_menu(browser):
    app, state = _deep_app(browser)
    try:
        _open(app)
        assert _tree(app) == [["Alpha", None], ["Atlas", "proj-alpha"], ["Gamma", "proj-atlas"], ["Beta", None]]
        left = lambda n: _box(app, _row(app, n).locator(".project-item-mark"), n)["x"]
        assert left("Gamma") > left("Atlas") + 20 > left("Alpha") + 40
        # Atlas folds on its own; Alpha folded carries all three levels' totals.
        _row(app, "Atlas").locator(".project-fold").click()
        assert _tree(app) == [["Alpha", None], ["Atlas", "proj-alpha"], ["Beta", None]]
        assert _row(app, "Atlas").locator(".project-item-path").text_content().startswith("1 sub-project inside")
        _row(app, "Atlas").locator(".project-fold").click()
        _row(app, "Alpha").locator(".project-fold").click()
        assert _row(app, "Alpha").locator(".project-item-path").text_content().startswith("2 sub-projects inside")
        nums = app.eval("() => [...document.querySelectorAll('" + ROWS + "[data-name=\"Alpha\"] .ps-n')].map(e => e.textContent.trim())")
        # Alpha 1 + Atlas 2 + Gamma 2 (the open project counts its own two sessions).
        assert nums == ["5", "3", "1"], nums
        _row(app, "Alpha").locator(".project-fold").click()

        # The third level takes no sub-project of its own; it moves up or across.
        assert [r[0] for r in _menu(app, "Gamma")] == ["Move to top level", "Move into…", "Rename", "Edit description…", "Delete"]
        app.page.click(".project-ctx-menu [data-action='into']")
        # Every project that can take it, at any level, indented by level.
        assert [r[0] for r in _menu_rows(app)] == ["Move into", "Alpha", "Beta"]
        app.page.click('#project-card .project-header h2')
        # The middle level: New sub-project is offered, and making one posts it.
        assert [r[0] for r in _menu(app, "Atlas")][:3] == ["Move to top level", "New sub-project…", "Move into…"]
        app.page.click(".project-ctx-menu [data-action='new-sub']")
        app.page.wait_for_selector("text=New Sub-project", timeout=5000)
        field = app.page.locator("input[placeholder='Sub-project name']")
        field.fill("Drafts")
        field.press("Enter")
        assert _wait(app, lambda: state["made"] == [{"parent": "proj-atlas", "name": "Drafts"}]), state["made"]
        assert _wait(app, lambda: ["Drafts", "proj-atlas"] in _tree(app)), _tree(app)
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
def test_move_to_project_shows_every_level(browser):
    app, state = _deep_app(browser)
    try:
        _open(app)
        app.eval("() => closeProjectOverlay()")
        app.eval("() => _mtpRenderPicker(document.getElementById('pm-overlay'), _allProjects, 'proj-beta')")
        depth = """() => [...document.querySelectorAll('#pm-overlay .mtp-card')].map(c => {
          let n = 0, k = c.parentElement; while (k && k.id !== 'pm-overlay') { if (k.classList.contains('mtp-kids')) n++; k = k.parentElement; }
          return [c.querySelector('.kanban-drill-chooser-title').firstChild.textContent, n]; })"""
        assert app.eval(depth) == [["Alpha", 0], ["Atlas", 1], ["Gamma", 2]]
        app.eval("() => { window.__moved = []; window._mtpDoMove = e => window.__moved.push(decodeURIComponent(e)); }")
        app.page.click("#pm-overlay .mtp-kids .mtp-kids .mtp-card")
        assert app.eval("() => window.__moved") == [PROJECT]
        assert not app.errors, app.errors
    finally:
        app.close()


def _touch(app):
    """Real touch input (what an iPad sends): ``go(kind, x, y)`` with
    touchStart / touchMove / touchEnd, through the browser's own input path."""
    cdp = app.page.context.new_cdp_session(app.page)

    def go(kind, x=0, y=0):
        pts = [] if kind == "touchEnd" else [{"x": x, "y": y, "id": 1}]
        cdp.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": pts})
    return go


@pytest.mark.slow
def test_on_an_ipad_a_hold_opens_the_menu_and_a_hold_then_move_nests(browser):
    """A finger has no right-click: holding a project opens its menu, holding
    then moving drags it into another project, and a quick swipe does neither."""
    app, state = _app(browser, viewport={"width": 1024, "height": 1366}, context={"has_touch": True})
    try:
        _open(app)
        # The list is drawn again when its counts arrive; hold a row that stays.
        assert _wait(app, lambda: app.eval("() => !!document.querySelector('#project-list .ps-n, #project-list .ps-cols')") or True)
        app.page.wait_for_timeout(300)
        go = _touch(app)
        menu = lambda: app.eval("() => !!document.querySelector('.project-ctx-menu')")

        # A quick swipe: no menu, no move, no project opened.
        b = _box(app, _row(app, "Beta"), "Beta")
        x, y = b["x"] + 150, b["y"] + b["height"] / 2
        go("touchStart", x, y)
        go("touchMove", x, y + 40)
        go("touchEnd")
        app.page.wait_for_timeout(700)
        assert not menu() and not state["moves"]

        # Hold still, let go: the menu, and the project is not opened.
        go("touchStart", x, y)
        app.page.wait_for_timeout(600)
        go("touchEnd")
        assert _wait(app, menu), "no menu after a hold"
        assert app.eval("() => window.__picked") is None
        assert [r[0] for r in _menu_rows(app)][:2] == ["New sub-project…", "Move into…"]
        app.page.keyboard.press("Escape")
        app.eval("() => document.querySelectorAll('.project-ctx-menu').forEach(m => m.remove())")

        # Hold, then move onto Gamma: Beta becomes Gamma's sub-project.
        g = _box(app, _row(app, "Gamma"), "Gamma")
        go("touchStart", x, y)
        app.page.wait_for_timeout(600)
        for i in range(1, 9):
            go("touchMove", x, y + (g["y"] + g["height"] / 2 - y) * i / 8)
        said = app.eval("() => { const g = document.querySelector('.project-nest-ghost em'); return g ? g.textContent : null; }")
        assert said == "Sub-project of Gamma", said
        go("touchEnd")
        assert _wait(app, lambda: state["moves"] == [{"encoded": "proj-beta", "parent": PROJECT}]), state["moves"]
        assert _wait(app, lambda: ["Beta", PROJECT] in _tree(app)), _tree(app)
        assert not menu() and app.eval("() => window.__picked") is None
        assert not app.eval("() => document.querySelector('.project-nest-ghost')")
        assert not app.errors, app.errors
    finally:
        app.close()


@pytest.mark.slow
def test_on_an_ipad_the_fold_arrow_takes_a_finger(browser):
    """The arrow is drawn at 18px; a finger landing beside it (here 16px off
    its middle) still folds and unfolds the project, and opens nothing."""
    app, state = _app(browser, viewport={"width": 1024, "height": 1366}, context={"has_touch": True, "is_mobile": True})
    try:
        _open(app)
        app.page.wait_for_timeout(300)
        go = _touch(app)
        assert app.eval("() => matchMedia('(pointer: coarse)').matches")
        shown = lambda: ["Atlas", "proj-alpha"] in _tree(app)
        assert shown()
        for want in (False, True):
            a = _box(app, _row(app, "Alpha").locator(".project-fold"), "fold arrow")
            assert a["width"] <= 20   # still drawn small
            x, y = a["x"] + a["width"] / 2 + 16, a["y"] + a["height"] / 2 + 12
            # Chromium snaps a near-miss tap onto a nearby button; iPad Safari
            # does not, so the spot itself must belong to the arrow.
            hit = app.eval("([x, y]) => { const e = document.elementFromPoint(x, y); return e && e.closest('.project-fold') ? 'arrow' : (e ? String(e.className.baseVal ?? e.className) : null); }", [x, y])
            assert hit == "arrow", hit
            go("touchStart", x, y)
            go("touchEnd")
            assert _wait(app, lambda: shown() == want), (hit, _tree(app))
        assert app.eval("() => window.__picked") is None
        assert not app.errors, app.errors
    finally:
        app.close()


def _home_menu(app, name):
    """Right-click project ``name`` in the Home screen's list; the menu's labels."""
    app.page.locator(".hd-proj[data-enc]", has_text=name).first.click(button="right")
    app.page.wait_for_selector(".project-ctx-menu")
    return [r[0] for r in _menu_rows(app)]


def test_the_home_screen_list_has_the_project_menu(browser):
    """Right-clicking a project on the Home screen opens the same project menu,
    led by Open and New session, and a move redraws Home, not the Projects window."""
    app, state = _app(browser)
    try:
        app.page.evaluate("""() => {
          window.__picked = []; window.__new = 0;
          window.selectProjectFromOverlay = async e => { window.__picked.push(e); };
          window.addNewAgent = () => { window.__new++; };
          setViewMode('homepage');
        }""")
        app.page.wait_for_selector(".hd-proj[data-enc='proj-alpha'] .hd-fold")
        app.page.click(".hd-proj[data-enc='proj-alpha'] .hd-fold")
        app.page.wait_for_selector(".hd-proj[data-enc='proj-atlas']")
        assert _home_menu(app, "Atlas") == ["Open", "New session", "Move to top level", "New sub-project…",
                                            "Move into…", "Rename", "Edit description…", "Delete"]
        app.page.click(".project-ctx-menu [data-action='open']")
        assert _wait(app, lambda: app.eval("() => window.__picked") == ["proj-atlas"])

        _home_menu(app, "Beta")
        app.page.click(".project-ctx-menu [data-action='new-session']")
        assert _wait(app, lambda: app.eval("() => window.__new") == 1)
        assert app.eval("() => window.__picked") == ["proj-atlas", "proj-beta"]

        _home_menu(app, "Atlas")
        app.page.click(".project-ctx-menu [data-action='into']")
        app.page.click(".project-ctx-menu [data-action='into:proj-beta']")
        assert _wait(app, lambda: state["moves"] == [{"encoded": "proj-atlas", "parent": "proj-beta"}]), state["moves"]
        assert not app.eval("() => document.getElementById('project-overlay').classList.contains('show')")
        # Home redraws: Atlas now sits, folded away, under Beta.
        assert _wait(app, lambda: app.eval("() => !!document.querySelector('.hd-proj[data-enc=\"proj-beta\"] .hd-fold')"))
        assert not app.errors, app.errors
    finally:
        app.close()


def test_the_home_screen_list_is_a_tree_led_by_the_open_projects_line(browser):
    """Home draws each sub-project under its parent, and at every level the
    branch holding the open project comes first; the rest keep their order."""
    app, _ = _app(browser)
    try:
        app.page.evaluate("() => setViewMode('homepage')")
        app.page.wait_for_selector(".hd-proj[data-enc='proj-alpha'] .hd-fold")
        rows = lambda: app.eval("""() => [...document.querySelectorAll('.hd-proj[data-enc]')]
          .map(r => [r.querySelector('.nm').textContent, +r.dataset.depth])""")
        # Gamma is the open project, on its own: it leads.  Alpha's family is
        # not why anything is on top, so it starts folded.
        assert _wait(app, lambda: rows() == [["Gamma", 0], ["Alpha", 0], ["Beta", 0]]), rows()
        app.page.click(".hd-proj[data-enc='proj-alpha'] .hd-fold")
        # Atlas sits under Alpha.
        assert _wait(app, lambda: rows() == [["Gamma", 0], ["Alpha", 0], ["Atlas", 1], ["Beta", 0]]), rows()

        order = app.eval("""() => _hpTreeOrder([
            {encoded: 'a'}, {encoded: 'a1', parent: 'a'}, {encoded: 'a2', parent: 'a'},
            {encoded: 'a2x', parent: 'a2'}, {encoded: 'a2y', parent: 'a2'},
            {encoded: 'b'}, {encoded: 'c'}, {encoded: 'c1', parent: 'c'},
            {encoded: 'loop1', parent: 'loop2'}, {encoded: 'loop2', parent: 'loop1'},
          ], 'c1').map(([p, d]) => p.encoded + ':' + d)""")
        # The open project's family first, then the others in their own order;
        # a parent loop is still listed.
        assert order[:6] == ["c:0", "c1:1", "a:0", "a1:1", "a2:1", "a2x:2"], order
        deep = app.eval("""() => _hpTreeOrder([
            {encoded: 'a'}, {encoded: 'a1', parent: 'a'}, {encoded: 'a2', parent: 'a'},
            {encoded: 'a2x', parent: 'a2'}, {encoded: 'a2y', parent: 'a2'}, {encoded: 'b'},
          ], 'a2y').map(([p, d]) => p.encoded + ':' + d)""")
        # Inside the family the line down to the open project leads at each level.
        assert deep == ["a:0", "a2:1", "a2y:2", "a2x:2", "a1:1", "b:0"], deep
        assert {"loop1:0", "loop2:1"} <= set(order), order
        # After the open project's family, newest activity first; a family
        # counts its newest activity anywhere in it.
        recent = app.eval("""() => _hpTreeOrder([
            {encoded: 'old'}, {encoded: 'fam'}, {encoded: 'kidOld', parent: 'fam'}, {encoded: 'kidNew', parent: 'fam'},
            {encoded: 'mid'}, {encoded: 'open'},
          ], 'open', e => ({old: 10, fam: 5, kidOld: 20, kidNew: 90, mid: 50, open: 1})[e])
          .map(([p, d]) => p.encoded + ':' + d)""")
        assert recent == ["open:0", "fam:0", "kidNew:1", "kidOld:1", "mid:0", "old:0"], recent
        assert not app.errors, app.errors
    finally:
        app.close()


def test_home_screen_folds_open_only_down_to_the_open_project(browser):
    """A family on top because its sub-project is open, or because a
    sub-project's activity is its newest, unfolds down to it; one there
    because of the top project's own sessions stays folded, with the family's
    counts on its row.  A tap overrides until the open project changes."""
    app, state = _app(browser)
    try:
        app.page.evaluate("() => setViewMode('homepage')")
        app.page.wait_for_selector(".hd-proj[data-enc='proj-alpha'] .hd-fold")
        show = """(enc) => { localStorage.setItem('activeProject', enc);
          document.getElementById('hd-side').innerHTML = _hpSideHtml(); }"""
        rows = lambda: app.eval("""() => [...document.querySelectorAll('.hd-proj[data-enc]')]
          .map(r => r.querySelector('.nm').textContent + (r.querySelector('.hd-fold') ? (r.querySelector('.hd-fold.open') ? ' v' : ' >') : ''))""")

        # The open project is Atlas, a sub-project: Alpha unfolds to show it.
        app.page.evaluate(show, "proj-atlas")
        assert rows() == ["Alpha v", "Atlas", "Beta", "Gamma"], rows()

        # The open project is Alpha itself: its family leads, folded, and
        # its row carries Atlas's counts too (1+2 need you, 2+1 working).
        app.page.evaluate(show, "proj-alpha")
        assert rows() == ["Alpha >", "Beta", "Gamma"], rows()
        cells = app.eval("""() => [...document.querySelectorAll(".hd-proj[data-enc='proj-alpha'] .ps-n:not(.ps-all)")].map(n => +n.textContent || 0)""")
        want = app.eval("""() => { const c = _hpCounts(), a = c['proj-alpha'] || {}, t = c['proj-atlas'] || {};
          return ['needs', 'working', 'standby'].map(g => (a[g] || 0) + (t[g] || 0)); }""")
        assert cells == want and sum(want) > 0, (cells, want)
        # The count has a line of its own, so the session line is never cut short.
        assert app.eval("""() => document.querySelector(".hd-proj[data-enc='proj-alpha'] .s.in").textContent""") == "1 sub-project inside"
        assert "inside" not in app.eval("""() => document.querySelector(".hd-proj[data-enc='proj-alpha'] .s:not(.in)").textContent""")

        # A tap opens it, and the tap does not pick or open the project.
        app.page.evaluate("() => { window.__opened = 0; window._hpOpenProject = () => { window.__opened++; }; }")
        app.page.click(".hd-proj[data-enc='proj-alpha'] .hd-fold")
        assert rows() == ["Alpha v", "Atlas", "Beta", "Gamma"], rows()
        app.page.dblclick(".hd-proj[data-enc='proj-alpha'] .hd-fold")
        assert app.eval("() => window.__opened") == 0

        # Another open project: the rule sets the list again.
        app.page.evaluate(show, "proj-beta")
        app.page.evaluate(show, "proj-alpha")
        assert rows() == ["Alpha >", "Beta", "Gamma"], rows()

        # Another project is open and Alpha sits where it does because Atlas
        # was active after Alpha's own sessions: Alpha unfolds to show Atlas.
        # When Alpha's own sessions are the newest, it stays folded.
        app.page.evaluate("""() => { _hpDetail['proj-alpha'] = Object.assign({}, _hpDetail['proj-alpha'], { last_ts: Date.now() / 1000 - 3600 });
          _hpDetail['proj-atlas'] = Object.assign({}, _hpDetail['proj-atlas'], { last_ts: Date.now() / 1000 - 60 }); }""")
        app.page.evaluate(show, "proj-beta")
        assert rows()[:3] == ["Beta", "Alpha v", "Atlas"], rows()   # the open project leads
        app.page.evaluate("""() => { _hpDetail['proj-alpha'].last_ts = Date.now() / 1000 - 30;
          _hpDetail['proj-atlas'].last_ts = Date.now() / 1000 - 3600;
          _hpFoldFor = null; document.getElementById('hd-side').innerHTML = _hpSideHtml(); }""")
        assert "Atlas" not in rows() and "Alpha >" in rows(), rows()
        assert not app.errors, app.errors
    finally:
        app.page.evaluate("(enc) => localStorage.setItem('activeProject', enc)", PROJECT)
        app.close()


def test_deleting_a_project_asks_twice(browser):
    """Delete erases a project's sessions for good: two questions come first,
    and saying no to either removes nothing."""
    app, _ = _app(browser)
    calls = []
    app.page.route("**/api/delete-project", lambda r: (calls.append(1), r.fulfill(status=200, body='{"ok": true}', content_type="application/json")))
    try:
        app.page.evaluate("() => { deleteProjectOverlay('proj-beta', 'Beta'); }")
        app.page.wait_for_selector("#pm-overlay #pm-confirm")
        app.page.click("#pm-confirm")
        app.page.wait_for_selector("#pm-overlay .pm-title:text('Delete for good?')")
        assert "1 session" in app.eval("() => document.querySelector('#pm-overlay .pm-body').textContent")
        app.page.click("#pm-cancel")
        app.page.wait_for_timeout(300)
        assert calls == []

        app.page.evaluate("() => { deleteProjectOverlay('proj-beta', 'Beta'); }")
        app.page.wait_for_selector("#pm-overlay #pm-confirm")
        app.page.click("#pm-confirm")
        app.page.wait_for_selector("#pm-overlay .pm-title:text('Delete for good?')")
        app.page.click("#pm-confirm")
        assert _wait(app, lambda: calls == [1]), calls
    finally:
        app.close()


def test_a_count_opens_that_rows_sessions_with_that_filter_newest_first(browser):
    """Tapping a count in the Projects window (Needs you, Working, Standby)
    opens that project's sessions, or All projects', with only that filter on,
    sorted newest first; the rest of the row still opens the project as is."""
    app, _ = _app(browser)
    try:
        _open(app)
        cell = ROWS + '[data-name="Alpha"] > .project-item-right .ps-n[data-chip="working"]'
        assert _wait(app, lambda: app.eval("s => !!document.querySelector(s)", cell))
        app.eval("() => { sortMode = 'name'; localStorage.setItem('sortMode', 'name'); }")
        app.page.click(cell)
        got = app.eval("""() => ({picked: window.__picked, sort: sortMode, saved: localStorage.getItem('sortMode'),
            filt: JSON.parse(localStorage.getItem('vnSessionFilters') || '{}')['proj-alpha']})""")
        assert got == {"picked": "proj-alpha", "sort": "date", "saved": "date", "filt": ["working"]}, got
        # All projects' own Needs you total.
        _open(app)
        allcell = '#project-list .project-item-all > .project-item-right .ps-n[data-chip="needs"]'
        assert _wait(app, lambda: app.eval("s => !!document.querySelector(s)", allcell))
        app.page.click(allcell)
        all_key = app.eval("() => VNAllProjects.ALL")
        assert app.eval("() => window.__picked") == all_key
        assert app.eval("k => JSON.parse(localStorage.getItem('vnSessionFilters'))[k]", all_key) == ["needs"]
        # A tap beside the counts opens the project with no filter written.
        _open(app)
        app.page.click(ROWS + '[data-name="Beta"] .project-item-name')
        assert app.eval("() => window.__picked") == "proj-beta"
        assert "proj-beta" not in app.eval("() => JSON.parse(localStorage.getItem('vnSessionFilters') || '{}')")
        assert not app.errors, app.errors
    finally:
        app.close()
