"""A project's standing checks run with every land of its code
(``src/shared/working_copy.py``: ``standing_checks``, ``_run_standing``).

A session lands with the check that proves its change.  The guards that
catch what a change leaves out (a route nobody documented, a setting nobody
described) are not the check it thinks of, so the omission used to surface
when Publish ran the whole suite.  A project lists such guards once, in its
``pyproject.toml``, and every land runs them on the integrated code.

A standing check can only hold the land that makes it fail: one that fails
on the shared code as it stands is reported and the land goes through.
"""

import json
import sys
from pathlib import Path

import pytest

from shared import working_copy as wc
from tests.test_working_copy_land import copy_of, files, git, journal, repo  # noqa: F401 - fixture

PY = f'"{sys.executable}"'
OWN = f"{PY} check.py"                                  # the session's own check: passes on the fixture's code

# A standing check for the fixture: every line of routes.txt is in docs.txt.
GUARD = ("import pathlib, sys\n"
         "routes = pathlib.Path('routes.txt').read_text().split()\n"
         "docs = pathlib.Path('docs.txt').read_text().split()\n"
         "missing = [r for r in routes if r not in docs]\n"
         "print('not documented:', *missing) if missing else None\n"
         "sys.exit(1 if missing else 0)\n")


def _standing(repo, *commands, commit=True):
    body = "\n".join(commands)
    (repo / "pyproject.toml").write_text(f'[tool.vibenode]\nland-checks = """\n{body}\n"""\n', encoding="utf-8")
    (repo / "guard.py").write_text(GUARD)
    (repo / "routes.txt").write_text("/one\n")
    (repo / "docs.txt").write_text("/one\n")
    if commit:
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "standing checks")


@pytest.fixture
def guarded(repo):
    _standing(repo, "# what a change leaves out", "{python} guard.py")
    return repo


def _landed(repo, name="one"):
    return json.loads((wc.home(repo) / wc.RECORD).read_text())["copies"][name]["landed"]


# ── The list ───────────────────────────────────────────────────────────────

class TestTheList:
    def test_one_command_a_line_with_the_interpreter_filled_in(self, tmp_path):
        (tmp_path / "pyproject.toml").write_text(
            '[tool.vibenode]\nland-checks = """\n# a note\n{python} guard.py\n\n- {python} -m pytest tests/test_docs.py -q\n"""\n')
        assert wc.standing_checks(tmp_path) == [f"{PY} guard.py", f"{PY} -m pytest tests/test_docs.py -q"]

    def test_a_list_of_strings_reads_the_same(self, tmp_path):
        (tmp_path / "pyproject.toml").write_text('[tool.vibenode]\nland-checks = ["{python} guard.py", "make lint", 5]\n')
        assert wc.standing_checks(tmp_path) == [f"{PY} guard.py", "make lint"]

    @pytest.mark.parametrize("text", [None, "", "[project]\nname = 'x'\n", "[tool.vibenode]\nother = 1\n",
                                      "[tool.vibenode]\nland-checks = 5\n", "this is [not toml\n"])
    def test_a_project_without_a_readable_list_has_none(self, tmp_path, text):
        if text is not None:
            (tmp_path / "pyproject.toml").write_text(text)
        assert wc.standing_checks(tmp_path) == []

    def test_the_list_is_capped(self, tmp_path):
        lines = "\n".join(f"echo {i}" for i in range(30))
        (tmp_path / "pyproject.toml").write_text(f'[tool.vibenode]\nland-checks = """\n{lines}\n"""\n')
        assert len(wc.standing_checks(tmp_path)) == wc.STANDING_MAX


# ── With a land ────────────────────────────────────────────────────────────

def test_a_land_runs_the_standing_checks_after_its_own_and_records_them(guarded):
    path = copy_of(guarded, "one")
    (path / "a.txt").write_text("second a\n")
    out = wc.land(guarded, "one", checks=[OWN])
    assert out["ok"] and out["applied"] and out["verified"], out
    assert [(c["command"], c["exit"], bool(c.get("standing"))) for c in out["checks"]] == [
        (OWN, 0, False), (f"{PY} guard.py", 0, True)]
    assert out["already_failing"] == []
    landed = _landed(guarded)
    assert [c.get("standing", False) for c in landed["checks"]] == [False, True]
    assert all(c["exit"] == 0 for c in landed["checks"]) and landed["already_failing"] == []
    assert not (wc.home(guarded) / wc.INTEGRATED / "one").exists()


def test_the_omission_a_change_makes_holds_its_land(guarded):
    """A new route with no line in the docs: the session's own check passes,
    the standing check does not, and it passes without the change."""
    path = copy_of(guarded, "one")
    (path / "routes.txt").write_text("/one\n/two\n")
    before = files(guarded)
    out = wc.land(guarded, "one", checks=[OWN])
    assert not out["ok"] and not out["applied"], out
    assert "standing check" in out["error"] and "nothing was landed" in out["error"]
    assert [c["exit"] for c in out["checks"]] == [0, 1] and out["checks"][1]["standing"]
    assert "not documented: /two" in out["checks"][1]["output"]
    assert out["already_failing"] == []
    assert files(guarded) == before and not journal(guarded).exists()
    assert wc.status(guarded, "one")["changed"] == ["routes.txt"]            # still not landed
    assert not (wc.home(guarded) / wc.INTEGRATED / ("one" + wc.BASELINE)).exists()
    # Documented, the same land goes through.
    (path / "docs.txt").write_text("/one\n/two\n")
    out = wc.land(guarded, "one", checks=[OWN])
    assert out["ok"] and sorted(out["files"]) == ["docs.txt", "routes.txt"]


def test_an_omission_that_was_already_there_is_reported_and_does_not_hold_the_land(guarded):
    """Somebody else's route without a doc line sits in the shared folder.
    A land that has nothing to do with it goes through, and says so."""
    (guarded / "routes.txt").write_text("/one\n/theirs\n")                   # landed by another session, not documented
    path = copy_of(guarded, "one")
    (path / "a.txt").write_text("second a\n")
    out = wc.land(guarded, "one", checks=[OWN])
    assert out["ok"] and out["applied"] and out["verified"], out
    assert [c["exit"] for c in out["checks"]] == [0]                         # only what passed is the land's evidence
    assert len(out["already_failing"]) == 1 and "not documented: /theirs" in out["already_failing"][0]["output"]
    landed = _landed(guarded)
    assert landed["already_failing"] == [f"{PY} guard.py"]
    assert all(c["exit"] == 0 for c in landed["checks"])                     # the Done rule reads these
    assert (guarded / "a.txt").read_text() == "second a\n"
    assert not (wc.home(guarded) / wc.INTEGRATED / ("one" + wc.BASELINE)).exists()


def test_a_failing_own_check_stops_before_the_standing_checks(guarded):
    path = copy_of(guarded, "one")
    (path / "routes.txt").write_text("/one\n/two\n")
    out = wc.land(guarded, "one", checks=[f'{PY} -c "raise SystemExit(3)"'])
    assert not out["ok"] and [c["exit"] for c in out["checks"]] == [3]
    assert not any(c.get("standing") for c in out["checks"])


def test_the_list_is_read_from_the_code_being_landed(repo):
    """A land that adds the list is held to it at once.  The shared folder has
    no list yet, so the check has no earlier state to be "already failing" in."""
    path = copy_of(repo, "one")
    _standing(path, "{python} guard.py", commit=False)
    (path / "routes.txt").write_text("/one\n/two\n")
    before = files(repo)
    out = wc.land(repo, "one", checks=[OWN])
    assert not out["ok"] and out["checks"][-1]["standing"] and out["checks"][-1]["exit"] == 1, out
    assert out["already_failing"] == [] and files(repo) == before
    (path / "docs.txt").write_text("/one\n/two\n")
    out = wc.land(repo, "one", checks=[OWN])
    assert out["ok"] and "pyproject.toml" in out["files"] and out["checks"][-1]["standing"]


def test_a_check_the_land_adds_to_an_existing_list_is_its_own_to_pass(guarded):
    path = copy_of(guarded, "one")
    _standing(path, "{python} guard.py", '{python} -c "raise SystemExit(4)"', commit=False)
    out = wc.land(guarded, "one", checks=[OWN])
    assert not out["ok"] and [c["exit"] for c in out["checks"]] == [0, 0, 4] and out["already_failing"] == []


def test_standing_checks_stand_in_for_no_check_of_the_sessions_own(guarded):
    """The command line still refuses a land with no check."""
    path = copy_of(guarded, "one")
    (path / "a.txt").write_text("second a\n")
    out = wc.land(guarded, "one", checks=[], require_check=True)
    assert not out["ok"] and "give at least one --check" in out["error"]
    assert (guarded / "a.txt").read_text() == "first a\n"


def test_nothing_landing_runs_no_standing_check(guarded):
    copy_of(guarded, "one")
    out = wc.land(guarded, "one", checks=[OWN])
    assert out["ok"] and not out["applied"]
    assert [bool(c.get("standing")) for c in out["checks"]] == [False]


def test_a_project_without_a_list_lands_as_before(repo):
    path = copy_of(repo, "one")
    (path / "a.txt").write_text("second a\n")
    out = wc.land(repo, "one", checks=[OWN])
    assert out["ok"] and [c["command"] for c in out["checks"]] == [OWN] and out["already_failing"] == []


def test_the_command_line_says_which_checks_were_the_projects(guarded, capsys):
    path = copy_of(guarded, "one")
    (path / "a.txt").write_text("second a\n")
    assert wc.main(["land", "one", "--repo", str(guarded), "--check", OWN]) == 0
    said = capsys.readouterr().out
    assert "check     passed" in said and "standing  passed" in said and "landed    a.txt" in said
    (path / "routes.txt").write_text("/one\n/two\n")
    assert wc.main(["land", "one", "--repo", str(guarded), "--check", OWN]) == 1
    said = capsys.readouterr().out
    assert "standing  FAILED" in said and "not documented: /two" in said and "a standing check of this project failed" in said
    (path / "routes.txt").write_text("/one\n")
    (guarded / "routes.txt").write_text("/one\n/theirs\n")
    (path / "c.txt").write_text("second c\n")
    assert wc.main(["land", "one", "--repo", str(guarded), "--check", OWN]) == 0
    said = capsys.readouterr().out
    assert "standing  already failing on the shared folder, so not from this change" in said
    assert "not documented: /theirs" in said and "landed    c.txt" in said


# ── This project's own list ────────────────────────────────────────────────

def test_this_projects_standing_checks_name_tests_that_exist():
    root = Path(__file__).resolve().parents[1]
    checks = wc.standing_checks(root)
    assert len(checks) == 1 and checks[0].startswith(PY + " -m pytest ")
    named = [w for w in checks[0].split() if w.startswith("tests/")]
    assert set(named) >= {"tests/test_api_docs_coverage.py", "tests/test_engine_knobs.py"}      # the two that kept blocking Publish
    for n in named:
        assert (root / n).is_file(), n
    assert "-p no:cacheprovider" in checks[0]           # nothing is written into the folder the check runs in
