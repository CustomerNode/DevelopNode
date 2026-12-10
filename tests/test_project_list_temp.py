"""The project list hides what a test run of Claude leaves in the temp folder.

The Claude CLI makes a project folder for any folder it runs in, even with
session persistence off, so a throwaway probe run from a temp folder showed
up as an empty project.  A temp project that holds a session still shows.
"""

from pathlib import Path

import pytest


@pytest.fixture
def listing(short_tmp, monkeypatch):
    from web import create_app
    from web.routes import project_api

    tmp_path = short_tmp
    home = tmp_path / "home"
    temp = home / "AppData" / "Local" / "Temp"
    real = home / "Documents" / "shop"
    probe = temp / "st-analysis" / "probe" / "work"
    kept = temp / "scratchwork"
    for p in (real, probe, kept):
        p.mkdir(parents=True)

    projects = tmp_path / "projects"
    names = {}
    for folder in (real, probe, kept):
        enc = project_api._encode_cwd(str(folder))
        (projects / enc).mkdir(parents=True)
        names[enc] = str(folder)
    (projects / project_api._encode_cwd(str(kept)) / "abc.jsonl").write_text("{}\n")

    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(project_api, "_CLAUDE_PROJECTS", projects)
    monkeypatch.setattr(project_api, "_decode_project", lambda n: names.get(n, n))
    monkeypatch.setattr(project_api, "_temp_dir", lambda: str(temp))
    monkeypatch.setattr(project_api, "_load_project_names", lambda: {})

    app = create_app(testing=True)
    data = app.test_client().get("/api/projects").get_json()
    return {Path(r["display"]).name for r in data}


def test_an_empty_project_in_the_temp_folder_is_hidden(listing):
    assert "work" not in listing


def test_a_real_project_with_no_sessions_still_shows(listing):
    assert "shop" in listing


def test_a_temp_project_holding_a_session_still_shows(listing):
    assert "scratchwork" in listing


def test_in_temp_reads_the_encoded_name_when_decoding_is_lossy(monkeypatch):
    from web.routes import project_api
    monkeypatch.setattr(project_api, "_temp_dir", lambda: r"C:\Users\pat\AppData\Local\Temp")
    enc = project_api._encode_cwd(r"C:\Users\pat\AppData\Local\Temp\st-analysis\probe\work")
    assert project_api._in_temp(enc, "probe/work")
    assert not project_api._in_temp(project_api._encode_cwd(r"C:\Users\pat\Documents\shop"),
                                    r"C:\Users\pat\Documents\shop")
