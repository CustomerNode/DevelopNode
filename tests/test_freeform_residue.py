"""No Freeform test may leave a file in the REAL data folder.

Freeform's three local files (the per-session switch, the observation log, the tab-use log)
belong to the machine's owner.  A test that writes them for real pollutes that machine.  Three cheap
guards, none of which starts a second test run:

* every test sees the files redirected away from the real folder (the autouse sandbox in conftest),
* the real writers (observation, capture, tab-use, the appender) are exercised and the real folder
  is compared before and after,
* a child process a test starts is not covered by that sandbox unless the test passes it scratch
  paths: the isolation corpus child is run on cards that make it write, and every other
  Freeform test file that starts a process is on a reviewed list.

The mutation guard (tests/test_freeform_mutations.py) proves these fail when the sandbox is undone.
"""

import ast
import json
import os
import re
from pathlib import Path

from tests._freeform_helpers import card, done

ROOT = Path(__file__).resolve().parents[1]
#: The real data folder.  ``VN_FREEFORM_REAL_DATA`` lets the mutation guard point this at a stand-in.
DATA = Path(os.environ.get("VN_FREEFORM_REAL_DATA") or ROOT / "data")
_NAMES = re.compile(r"freeform|summary_tab_use")

#: Test files allowed to start a child process, and why each is safe.
CHILD_PROCESS_FILES = {
    "test_freeform_isolation.py": "the corpus child gets scratch paths from the test",
    "test_freeform_mutations.py": "its children run under the same autouse sandbox",
    "test_freeform_residue.py": "this file",
    "test_freeform_render.py": "runs node to render a card; it never imports the Freeform writers",
}


def snapshot() -> dict:
    """Every Freeform-named file under the real data folder, with its size and change time."""
    out = {}
    if DATA.is_dir():
        for p in DATA.rglob("*"):
            if p.is_file() and _NAMES.search(p.name):
                st = p.stat()
                out[str(p.relative_to(DATA))] = (st.st_size, st.st_mtime_ns)
    return out


def contents() -> dict:
    """Every Freeform-named file under the real data folder, with its text."""
    out = {}
    if DATA.is_dir():
        for p in DATA.rglob("*"):
            if p.is_file() and _NAMES.search(p.name):
                out[str(p.relative_to(DATA))] = p.read_text(encoding="utf-8", errors="replace")
    return out


def test_the_freeform_files_are_sandboxed_for_every_test():
    from shared import freeform as sw
    for path in (sw.STORE_PATH, sw.OBSERVATION_PATH, sw.TAB_USE_PATH):
        assert DATA.resolve() not in Path(path).resolve().parents, f"{path} is inside the real data folder"


def test_the_writers_leave_the_real_data_folder_alone():
    from engine import freeform_rules as ff
    from shared import freeform as sw
    from web import summary_tab_use as tu
    before = snapshot()
    ff.observe(done(freeform="Known limitation: the phone layout is untested."), ff.State(on=True), None, "probe-session")
    assert sw.capture("probe-session", True, "launch") is True
    assert sw.append_line(sw.OBSERVATION_PATH, {"probe": 1})
    assert tu.record({"k": "impression", "tab": "", "ff": True, "card": "0123456789ab", "sid": "89abcdef",
                      "ts": 1700000000000})["accepted"] == 1
    assert Path(sw.OBSERVATION_PATH).exists() and Path(sw.TAB_USE_PATH).exists()      # they did write, to the sandbox
    assert snapshot() == before, "a Freeform writer wrote into the real data folder"


def test_the_isolation_corpus_runner_writes_nothing_to_the_real_data_folder(tmp_path):
    """The corpus runs in a child process on cards that carry a freeform key (an observed case)."""
    from tests.test_freeform_isolation import ROOT as SRC_ROOT, _run
    corpus = tmp_path / "corpus.json"
    corpus.write_text(json.dumps([card(freeform="A stray text. It is deferred and untested."),
                                  done(freeform="Known limitation: untested."), card()]), encoding="utf-8")
    before = contents()
    _run(SRC_ROOT / "src", corpus, tmp_path)
    after = contents()
    scratch = tmp_path / "freeform-data"
    assert any(scratch.iterdir()), "the child wrote nothing at all, so this proved nothing"
    # The child runs for seconds, and the machine's own sessions keep writing these files meanwhile
    # (a summary passing the stop appends a metrics line), so "unchanged" would race them.  What the
    # child writes is marked by the digests of the corpus cards: none may appear in the real folder
    # more often than before.
    marks = set(re.findall(r'"card":\s*"([0-9a-f]{8,})"', "".join(p.read_text(encoding="utf-8")
                                                                 for p in scratch.iterdir())))
    assert marks, "the child's writes carry no card digest, so this proved nothing"
    for name, text in after.items():
        for mark in marks:
            assert text.count(mark) <= before.get(name, "").count(mark), (
                f"the corpus child wrote Freeform files into the real data folder ({name})")


def test_only_reviewed_freeform_tests_start_a_child_process():
    here = Path(__file__).resolve().parent
    found = {}
    for path in sorted(here.glob("test_freeform_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        uses = any((isinstance(n, ast.Import) and any(a.name == "subprocess" for a in n.names))
                   or (isinstance(n, ast.ImportFrom) and n.module == "subprocess") for n in ast.walk(tree))
        if uses:
            found[path.name] = True
    unreviewed = sorted(set(found) - set(CHILD_PROCESS_FILES))
    assert not unreviewed, (f"{unreviewed} start a child process: give it scratch Freeform paths and add it to "
                            "CHILD_PROCESS_FILES with the reason")
