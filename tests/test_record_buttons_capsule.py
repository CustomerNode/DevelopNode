"""The recording capsule (cancel, pause, stop-and-send) draws one outline.

The stop-and-send cell is a .live-send-btn, whose base rule has a 1px border.  The
capsule's outline is an inset box-shadow, which is drawn inside the border, so a
transparent border pushed that cell's outline 1px inside its neighbours'.  The
recording rule must remove the border, not just hide its colour.
"""
import re
from pathlib import Path

CSS = (Path(__file__).resolve().parents[1] / "src" / "web" / "static" / "style.css").read_text(encoding="utf-8")


def _rule(selector):
    m = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", CSS)
    assert m, selector
    return m.group(1)


def test_recording_cell_has_no_border_so_its_outline_lines_up():
    body = _rule(".live-bar-row .live-send-btn.recording")
    assert re.search(r"(^|;)\s*border:\s*0\s*;", body), body
    assert "border-color: transparent" not in body


def test_the_other_capsule_cells_have_no_border_either():
    for sel in (".live-bar-row .voice-cancel-btn", ".live-bar-row .voice-insert-btn"):
        assert re.search(r"border:\s*0\s*;", _rule(sel)), sel
