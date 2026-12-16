"""Sub-projects in the project list: a project inside another project's
folder is its sub-project, a saved link wins over the folders, and the list
goes two levels below a project: a project, its sub-projects, and theirs.

Server side (``src/web/project_tree.py`` and its routes).  The picker itself:
``tests/test_project_subprojects.py``.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from web import project_tree  # noqa: E402


def _row(enc, display, phoned=False):
    r = {"encoded": enc, "display": display, "custom_name": ""}
    if phoned:
        r["phoned"] = True
    return r


def _rows():
    return [
        _row("shop", "/h/Documents/shop"),
        _row("shop-labs", "/h/Documents/shop/subprojects/labs"),
        _row("shopfront", "/h/Documents/shopfront"),
        _row("notes", "/h/Documents/notes"),
    ]


@pytest.fixture
def links(tmp_path, monkeypatch):
    monkeypatch.setattr(project_tree, "_PARENTS_FILE", tmp_path / "_project_parents.json")
    return tmp_path / "_project_parents.json"


def test_a_folder_inside_a_project_is_its_sub_project():
    # "shopfront" only starts with the same letters: it is not inside "shop".
    assert project_tree.folder_parents(_rows()) == {"shop-labs": "shop"}


def test_folders_compare_without_case_or_slash_style():
    rows = [_row("a", "C:\\Work\\Shop"), _row("b", "c:/work/shop/subprojects/Labs")]
    assert project_tree.folder_parents(rows) == {"b": "a"}


def test_the_nearest_containing_project_is_the_folder_parent():
    rows = [_row("a", "/h/a"), _row("b", "/h/a/b"), _row("c", "/h/a/b/c")]
    assert project_tree.folder_parents(rows) == {"b": "a", "c": "b"}


def _deep():
    """a > b > c by folders, and d > f beside them."""
    return [_row("a", "/h/a"), _row("b", "/h/a/b"), _row("c", "/h/a/b/c"),
            _row("d", "/h/d"), _row("f", "/h/d/f")]


def test_the_list_goes_two_levels_deep():
    rows = [_row("a", "/h/a"), _row("b", "/h/a/b"), _row("c", "/h/a/b/c"), _row("e", "/h/a/b/c/e")]
    # A folder three levels down hangs off the deepest project that still fits.
    assert project_tree.parents(rows, links={}) == {"b": "a", "c": "b", "e": "b"}


def test_depth_and_height_count_the_levels():
    tree = project_tree.parents(_deep(), links={})
    assert [project_tree.depth(tree, k) for k in "abcdf"] == [0, 1, 2, 0, 1]
    assert [project_tree.height(tree, k) for k in "abcdf"] == [2, 1, 0, 1, 0]
    assert project_tree.under(tree, "a") == {"b", "c"}


def test_every_level_follows_its_parent_in_the_list():
    out = project_tree.apply(list(reversed(_deep())), links={})
    assert [r["encoded"] for r in out] == ["d", "f", "a", "b", "c"]
    assert out[-1]["parent"] == "b"


def test_a_saved_link_wins_over_the_folders():
    tree = project_tree.parents(_rows(), links={"notes": "shop", "shop-labs": ""})
    assert tree == {"notes": "shop"}


def test_a_link_to_a_project_that_is_gone_is_ignored():
    assert project_tree.parents(_rows(), links={"notes": "deleted", "gone": "shop"}) == {"shop-labs": "shop"}


def test_a_loop_in_the_saved_links_nests_nothing():
    rows = [_row("a", "/h/a"), _row("b", "/h/b")]
    assert project_tree.parents(rows, links={"a": "b", "b": "a"}) == {}


def test_a_phoned_project_is_never_part_of_the_tree():
    rows = [_row("a", "/h/a"), _row("p", "/h/a/friend", phoned=True), _row("b", "/h/b")]
    assert project_tree.parents(rows, links={"b": "p"}) == {}


def test_sub_projects_are_listed_right_after_their_parent():
    rows = [_row("notes", "/h/notes"), _row("labs", "/h/shop/subprojects/labs"),
            _row("shop", "/h/shop"), _row("zed", "/h/zed")]
    out = project_tree.apply(rows, links={"zed": "notes"})
    assert [r["encoded"] for r in out] == ["notes", "zed", "shop", "labs"]
    assert {r["encoded"]: r.get("parent") for r in out} == {
        "notes": None, "zed": "notes", "shop": None, "labs": "shop"}


def test_moving_a_project_saves_a_link_and_moving_back_clears_it(links):
    rows = _rows()
    assert project_tree.set_parent(rows, "notes", "shop") == ""
    assert project_tree.load_links() == {"notes": "shop"}
    assert project_tree.set_parent(rows, "notes", "") == ""
    assert project_tree.load_links() == {} and not links.exists()


def test_moving_a_folder_sub_project_out_is_remembered(links):
    rows = _rows()
    assert project_tree.set_parent(rows, "shop-labs", "") == ""
    assert project_tree.load_links() == {"shop-labs": ""}
    assert project_tree.parents(rows) == {}
    # Back under the project its folder is in: nothing left to remember.
    assert project_tree.set_parent(rows, "shop-labs", "shop") == ""
    assert project_tree.load_links() == {}


@pytest.mark.parametrize("child, parent, why", [
    ("shop", "shop", "itself"),
    ("missing", "shop", "not found"),
    ("notes", "missing", "not found"),
])
def test_a_move_to_nowhere_is_refused(links, child, parent, why):
    assert why in project_tree.set_parent(_rows(), child, parent)
    assert project_tree.load_links() == {}


@pytest.mark.parametrize("child, parent, why", [
    ("d", "c", "two levels deep"),                  # the target is already two levels down
    ("a", "d", "Too deep"),                         # it would push its own sub-sub-project to a third level
    ("d", "b", "Too deep"),                         # it and its sub-project would not fit under b
    ("a", "c", "its own sub-project"),              # into something under itself
])
def test_a_move_that_would_go_past_two_levels_is_refused(links, child, parent, why):
    assert why in project_tree.set_parent(_deep(), child, parent)
    assert project_tree.load_links() == {}


@pytest.mark.parametrize("child, parent, kept", [
    ("f", "b", {"f": "b"}),                          # into a sub-project: a second level
    ("b", "d", {"b": "d"}),                          # a sub-project with its own under it, into a top project
])
def test_a_move_into_a_sub_project_is_allowed(links, child, parent, kept):
    rows = _deep()
    assert project_tree.set_parent(rows, child, parent) == ""
    assert project_tree.load_links() == kept
    tree = project_tree.parents(rows)
    assert tree[child] == parent and max(project_tree.depth(tree, k) for k in "abcdf") <= 2


def test_a_phoned_project_cannot_be_moved_or_take_sub_projects(links):
    rows = _rows() + [_row("p", "/h/friend", phoned=True)]
    assert project_tree.set_parent(rows, "p", "shop")
    assert project_tree.set_parent(rows, "notes", "p")
    assert project_tree.load_links() == {}


def test_deleting_a_project_forgets_its_links(links):
    rows = _rows()
    project_tree.set_parent(rows, "notes", "shop")
    project_tree.set_parent(rows, "shop-labs", "")
    project_tree.forget("shop")
    assert project_tree.load_links() == {"shop-labs": ""}
    project_tree.forget("shop-labs")
    assert project_tree.load_links() == {}


@pytest.mark.parametrize("typed, kept", [
    ("  Pricing page ", "Pricing page"),
    ("../../etc", "etc"),
    ("a/b\\c", "a b c"),
    ("..", ""),
    ("   ", ""),
    ('re:po*rt?"', "re po rt"),
])
def test_a_sub_project_name_is_one_folder_never_a_path(typed, kept):
    assert project_tree.clean_name(typed) == kept


# ── The routes, against real folders ──

@pytest.fixture
def site(short_tmp, monkeypatch, links):
    from web import create_app
    from web import project_order
    from web.routes import project_api

    tmp_path = short_tmp   # the folder path is written twice: once encoded
    # Never this machine's own saved order.
    monkeypatch.setattr(project_order, "_ORDER_FILE", tmp_path / "_project_order.json")
    home = tmp_path / "home"
    folders = {
        "shop": home / "Documents" / "shop",
        "labs": home / "Documents" / "shop" / "subprojects" / "labs",
        "notes": home / "Documents" / "notes",
    }
    projects = tmp_path / "projects"
    names, enc = {}, {}
    for key, folder in folders.items():
        folder.mkdir(parents=True)
        enc[key] = project_api._encode_cwd(str(folder))
        (projects / enc[key]).mkdir(parents=True)
        (projects / enc[key] / project_api.ADDED_MARK).write_text("{}")   # added through the app
        names[enc[key]] = str(folder)

    def decode(name):
        # A project made during the test: its folder is found by its encoding.
        if name not in names:
            for folder in home.rglob("*"):
                if folder.is_dir() and project_api._encode_cwd(str(folder)) == name:
                    names[name] = str(folder)
        return names.get(name, name)

    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(project_api, "_CLAUDE_PROJECTS", projects)
    # The list hides an empty project in the temp folder, and this one is there.
    monkeypatch.setattr(project_api, "_temp_dir", lambda: str(tmp_path / "elsewhere"))
    monkeypatch.setattr(project_api, "_decode_project", decode)
    saved_names = {}
    monkeypatch.setattr(project_api, "_load_project_names", lambda: dict(saved_names))
    monkeypatch.setattr(project_api, "_save_project_names", lambda n: (saved_names.clear(), saved_names.update(n)))
    client = create_app(testing=True).test_client()

    def tree():
        return {r["encoded"]: r.get("parent") for r in client.get("/api/projects").get_json()}

    return type("Site", (), {"client": client, "enc": enc, "tree": staticmethod(tree),
                             "folders": folders, "projects": projects, "names": saved_names})


def test_the_project_list_names_each_sub_projects_parent(site):
    e = site.enc
    assert site.tree() == {e["shop"]: None, e["labs"]: e["shop"], e["notes"]: None}
    order = [r["encoded"] for r in site.client.get("/api/projects").get_json()]
    assert order.index(e["labs"]) == order.index(e["shop"]) + 1


def test_the_move_route_nests_and_un_nests(site):
    e = site.enc
    resp = site.client.post("/api/project-parent", json={"encoded": e["notes"], "parent": e["shop"]})
    assert resp.status_code == 200
    assert {r["encoded"]: r.get("parent") for r in resp.get_json()["projects"]}[e["notes"]] == e["shop"]
    assert site.tree()[e["notes"]] == e["shop"]
    # No folder moved: the link is the only thing that changed.
    assert site.folders["notes"].is_dir()

    assert site.client.post("/api/project-parent", json={"encoded": e["labs"], "parent": ""}).status_code == 200
    assert site.tree()[e["labs"]] is None


def test_the_move_route_refuses_what_the_rules_refuse(site):
    e = site.enc
    resp = site.client.post("/api/project-parent", json={"encoded": e["shop"], "parent": e["labs"]})
    assert resp.status_code == 409 and "its own sub-project" in resp.get_json()["error"]
    assert site.client.post("/api/project-parent", json={"parent": e["shop"]}).status_code == 400
    # A GET is how the page asks whether this server has the route: known, refused.
    assert site.client.get("/api/project-parent").status_code == 405
    assert site.tree() == {e["shop"]: None, e["labs"]: e["shop"], e["notes"]: None}


def test_a_new_sub_project_is_a_folder_inside_its_parent(site):
    e = site.enc
    resp = site.client.post("/api/sub-project", json={"parent": e["notes"], "name": "../Drafts"})
    data = resp.get_json()
    assert resp.status_code == 200 and data["ok"]
    made = site.folders["notes"] / "subprojects" / "Drafts"
    assert made.is_dir() and Path(data["path"]) == made
    assert (site.projects / data["encoded"]).is_dir()
    assert site.tree()[data["encoded"]] == e["notes"]


def test_a_new_sub_project_is_listed_by_the_name_typed(site):
    resp = site.client.post("/api/sub-project", json={"parent": site.enc["notes"], "name": "Delete test"})
    data = resp.get_json()
    assert resp.status_code == 200
    assert site.names[data["encoded"]] == "Delete test"
    row = {r["encoded"]: r for r in data["projects"]}[data["encoded"]]
    assert row["custom_name"] == "Delete test"


def test_a_sub_project_goes_two_levels_deep_and_is_never_made_twice(site):
    e = site.enc
    # Inside a sub-project: a second level, nested under it.
    resp = site.client.post("/api/sub-project", json={"parent": e["labs"], "name": "deeper"})
    assert resp.status_code == 200, resp.get_json()
    deeper = resp.get_json()["encoded"]
    assert (site.folders["labs"] / "subprojects" / "deeper").is_dir()
    assert site.tree()[deeper] == e["labs"]
    # Inside that one: a third level, refused, and no folder made.
    assert site.client.post("/api/sub-project", json={"parent": deeper, "name": "deepest"}).status_code == 409
    assert not (site.folders["labs"] / "subprojects" / "deeper" / "subprojects").exists()
    assert site.client.post("/api/sub-project", json={"parent": e["shop"], "name": "labs"}).status_code == 409
    assert site.client.post("/api/sub-project", json={"parent": e["shop"], "name": " .. "}).status_code == 400
    assert site.client.post("/api/sub-project", json={"parent": "nope", "name": "x"}).status_code == 404


def test_deleting_a_project_drops_its_saved_links(site):
    e = site.enc
    site.client.post("/api/project-parent", json={"encoded": e["notes"], "parent": e["shop"]})
    assert project_tree.load_links() == {e["notes"]: e["shop"]}
    assert site.client.post("/api/delete-project", json={"encoded": e["notes"]}).get_json()["ok"]
    assert project_tree.load_links() == {}
