"""The API-docs entries a new route needs are written for it (src/web/api_docs_sync.py).

Each test uses a small Flask app and a small spec of its own, so nothing here
reads or writes the real ``docs/api/openapi.yaml`` except the last test, which
only reads it.
"""
import yaml
from flask import Flask

from web import api_docs_sync as sync

SPEC = """openapi: 3.1.0
info:
  title: Example
paths:
  # a hand-written comment that must survive
  /api/things:
    get:
      tags: [Things]
      summary: List things
      responses:
        "200":
          description: OK

  /api/things/{thing_id}:
    get:
      tags: [Things]
      summary: Read one thing
      responses:
        "200":
          description: OK

components:
  schemas: {}
"""


def _app():
    app = Flask(__name__)

    @app.route("/api/things")
    def things():
        return "ok"

    @app.route("/api/things/<thing_id>", methods=["GET", "DELETE"])
    def thing(thing_id):
        """Read or remove one thing. More detail the summary leaves out."""
        return "ok"

    @app.route("/api/things/<thing_id>/labels", methods=["POST"])
    def thing_labels(thing_id):
        """Add a label to a thing."""
        return "ok"

    @app.route("/api/counts/<int:n>")
    def counts(n):
        return "ok"

    return app


def test_it_lists_exactly_what_the_docs_lack():
    assert sync.missing(_app(), SPEC) == {
        "/api/counts/<int:n>": ["GET"],
        "/api/things/<thing_id>": ["DELETE"],
        "/api/things/<thing_id>/labels": ["POST"],
    }


def test_the_written_entries_close_the_gap_and_keep_the_file_as_it_was():
    app = _app()
    new, added = sync.apply(SPEC, app)
    assert sorted(added) == ["DELETE /api/things/{thing_id}", "GET /api/counts/{int:n}",
                             "POST /api/things/{thing_id}/labels"]
    assert sync.missing(app, new) == {}
    spec = yaml.safe_load(new)
    assert "# a hand-written comment that must survive" in new
    # Every line that was there is still there, in order.
    it = iter(new.split("\n"))
    assert all(any(line == other for other in it) for line in SPEC.split("\n"))
    # The method went into its own path's block; the new paths sit before components.
    assert set(spec["paths"]["/api/things/{thing_id}"]) == {"get", "delete"}
    assert new.index("/api/counts/{int:n}") < new.index("components:")
    assert list(spec)[-1] == "components"


def test_an_entry_is_built_from_the_route_itself():
    new, _ = sync.apply(SPEC, _app())
    spec = yaml.safe_load(new)
    labels = spec["paths"]["/api/things/{thing_id}/labels"]["post"]
    assert labels["summary"] == "Add a label to a thing"
    assert labels["tags"] == ["Things"]                      # the neighbouring path's tag
    assert labels["parameters"][0] == {"name": "thing_id", "in": "path", "required": True,
                                       "schema": {"type": "string"}}
    delete = spec["paths"]["/api/things/{thing_id}"]["delete"]
    assert delete["summary"] == "Read or remove one thing"   # the docstring's first sentence
    counts = spec["paths"]["/api/counts/{int:n}"]["get"]
    assert counts["parameters"][0]["schema"] == {"type": "integer"}
    assert counts["summary"] == "Get counts"                 # no docstring: from the path
    assert counts["tags"] == ["App"]                          # no neighbour beyond /api
    ids = [op["operationId"] for p in spec["paths"].values() for op in p.values() if "operationId" in op]
    assert len(ids) == len(set(ids))


def test_nothing_missing_changes_nothing():
    app = _app()
    new, _ = sync.apply(SPEC, app)
    again, added = sync.apply(new, app)
    assert again == new and added == []


def test_the_command_lists_then_writes(tmp_path, monkeypatch, capsys):
    spec = tmp_path / "openapi.yaml"
    spec.write_text(SPEC, encoding="utf-8")
    monkeypatch.setattr(sync, "build_app", _app)
    assert sync.main(["--spec", str(spec)]) == 1
    assert "missing: DELETE /api/things/{thing_id}" in capsys.readouterr().out
    assert spec.read_text(encoding="utf-8") == SPEC          # listing never writes
    assert sync.main(["--spec", str(spec), "--write"]) == 0
    assert sync.missing(_app(), spec.read_text(encoding="utf-8")) == {}
    assert sync.main(["--spec", str(spec)]) == 0


def test_it_reads_the_real_docs_the_way_the_coverage_test_does():
    text = sync.SPEC.read_text(encoding="utf-8")
    spec = yaml.safe_load(text)
    verbs = {"get", "post", "put", "delete", "patch"}
    want = {p: {m.upper() for m in item if m in verbs} for p, item in spec["paths"].items()}
    assert sync.documented(text) == want


def test_a_backslash_in_a_docstring_stays_a_backslash():
    import yaml
    from web import api_docs_sync as ads
    line = "      summary: " + ads._quote(r"Reads C:\new and it's fine")
    assert yaml.safe_load(line.strip())["summary"] == r"Reads C:\new and it's fine"


def test_a_quoted_path_key_counts_as_documented():
    from web import api_docs_sync as ads
    text = "paths:\n  '/api/x':\n    get:\n      summary: Get x\n"
    assert ads.documented(text) == {"/api/x": {"GET"}}
