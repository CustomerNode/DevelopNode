"""The sidebar's "Permissions / Claude Auto" block stays out of Sessions.

The block belongs to Workplace, Workflow (kanban) and Compose. Their sidebar
renderers also run late, from a board load or a socket event that lands after
the person went back to Sessions, and each one used to set the block visible
regardless, so "Permissions / Claude Auto" kept appearing under the session
grid. ``_showSidebarPermPanel(owner)`` now draws it only while ``owner`` is the
view on screen.

The real ``index.html`` in headless Chromium; only the network is faked.
"""

from __future__ import annotations

import pytest

from tests._browser import shared_browser_scope


@pytest.fixture(scope="module")
def browser():
    with shared_browser_scope() as b:
        yield b


VISIBLE = """() => { const el = document.getElementById('sidebar-perm-panel');
  return !!el && getComputedStyle(el).display !== 'none' && el.textContent.includes('Permissions'); }"""


@pytest.mark.slow
def test_late_board_and_compose_redraws_leave_sessions_without_permissions(browser):
    from tests._fake_app import FakeApp, fake_sessions, init_script
    app = FakeApp(browser, fake_sessions(3), init=init_script("sessions", "grid"))
    try:
        assert app.eval("() => viewMode") == "sessions"
        assert not app.eval(VISIBLE)
        # A board load / compose update that finishes after leaving those views.
        app.eval("() => { if (!document.getElementById('kanban-sidebar')) {"
                 " const d = document.createElement('div'); d.id = 'kanban-sidebar';"
                 " document.body.appendChild(d); } renderKanbanSidebar(); }")
        assert not app.eval(VISIBLE), "late Workflow sidebar redraw showed Permissions in Sessions"
        app.eval("() => _showSidebarPermPanel('compose')")
        assert not app.eval(VISIBLE), "late Compose sidebar redraw showed Permissions in Sessions"
        app.eval("() => _showSidebarPermPanel('workplace')")
        assert not app.eval(VISIBLE), "late Workplace redraw showed Permissions in Sessions"
        # In its own view the block still shows.
        app.eval("() => { viewMode = 'kanban'; renderKanbanSidebar(); }")
        assert app.eval(VISIBLE), "Workflow view lost its Permissions block"
        assert not app.errors, app.errors
    finally:
        app.close()
