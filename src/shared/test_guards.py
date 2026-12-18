"""Which guard tests speak for which part of the code.

A guard is a fast scan that Publish fails on and that says exactly what to
fix: a route with no API-docs entry, a retired word in page code, an import
across a layer.  ``engine/turn_tests.py`` runs the guards of the areas a turn
changed before that turn may say it is finished.  The table lives here, beside
neither the engine nor the web server, because it describes the test suite and
both may read it.
"""
import re

# (which changed files, the guard tests for them)
GUARDS = (
    (re.compile(r"^src/web/(?:routes/[^/]+|__init__)\.py$"), ("tests/test_api_docs_coverage.py",)),
    (re.compile(r"^docs/api/"), ("tests/test_api_docs_coverage.py",)),
    (re.compile(r"^src/.*\.py$"), ("tests/test_layering.py", "tests/test_engine_knobs.py")),
    (re.compile(r"^src/web/(?:static/js/[^/]+\.js|templates/[^/]+\.html)$"),
     ("tests/test_vocabulary.py", "tests/test_replace_dollar_patterns.py")),
    (re.compile(r"^src/features/workforce/[^/]+\.md$"), ("tests/test_playbook_standard.py",)),
)
# A change here can add a route, so the API-docs entries are written first.
ROUTES = GUARDS[0][0]
# Never part of a turn's run: Code Pipeline's own tests gate nothing here.
NEVER = re.compile(r"^tests/test_code_pipeline")
