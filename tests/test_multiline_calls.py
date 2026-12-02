"""A call whose expression spans lines is resolved at its callee's name, on the line the name is on.

A call site was recorded at the line its whole expression starts on and the column its callee's name has on its own
line. When the two are on different lines (`"\\n".join(\\n    ...).encode()`, a chain broken after `(` or `.`, a
backslash continuation) Jedi was asked about a column of the wrong line: past its end it raised `ValueError` and the site
was counted as a resolver error and answered `unknown` (six sites on PrismPath), and inside it the answer was whatever
name happened to be there. Each call here names its callee on another line than its expression starts on. `app.py` is
read by parso; `modern.py` has a `match` statement, so Python's own parser reads it (`astsyntax`).

The facts were written before the fix. A call's line is the line of the name Jedi resolves, as `astsyntax` and
`loaded.py` already took it to be.
"""
import shutil
import sqlite3
from pathlib import Path

from contextcloud.indexer import Indexer
from contextcloud.store import Store

CASE = Path(__file__).parent / "multiline_call_case" / "repo"


def index(tmp_path: Path):
    root = tmp_path / "repo"
    shutil.copytree(CASE, root)
    store = Store(tmp_path / "index.sqlite")
    try:
        result = Indexer(root, store).index_all()
    finally:
        store.close()
    return result, sqlite3.connect(tmp_path / "index.sqlite")


def calls(db, file):
    return db.execute("SELECT line, raw_resolution, raw_target, via, via_binding FROM edges WHERE tier = 'saved' "
                      "AND file = ? AND kind = 'calls' ORDER BY line, col", (file,)).fetchall()


def test_calls_whose_expression_spans_lines_resolve_at_their_callee(tmp_path):
    result, db = index(tmp_path)
    assert result["resolver_errors"] == {}
    assert dict(db.execute("SELECT file, resolver_errors FROM files WHERE tier = 'saved'")) == {
        "app.py": 0, "lib.py": 0, "modern.py": 0}
    S = "semantic"
    assert [row[:3] for row in calls(db, "app.py")] == [
        (6, S, "builtins.str.join"),            # "\n".join(
        (7, S, "builtins.str.encode"),          #     ...).encode()
        (11, S, "lib.make"),                    # make(
        (12, S, "lib.Builder.start"),           # ).start()
        (12, S, "lib.Builder.build"),           #          .build()
        (16, S, "lib.make"),                    # (make()
        (17, S, "lib.Builder.start"),           #  .start()
        (18, S, "lib.Builder.add"),             #  .add("x")
        (19, S, "lib.Builder.build"),           #  .build())
        (23, S, "lib.make"),                    # make() \
        (24, S, "lib.Builder.start"),           #     .start() \
        (25, S, "lib.Builder.build"),           #     .build()
        (29, S, "lib.make"),                    # lib.make(
        (30, S, "lib.Builder.build"),           # ).build()
        (35, S, "lib.make"),                    # lib.\  make()
        (40, S, "lib.Builder.build"),           # (builder\n .build())
    ]
    # The receiver of `builder.build()` is read where `builder` is, a line above `build`.
    assert calls(db, "app.py")[-1][3:] == ("param", "app.through_param.builder")


def test_calls_spanning_lines_resolve_in_a_file_pythons_own_parser_reads(tmp_path):
    result, db = index(tmp_path)
    assert "modern.py" not in result["resolver_errors"]
    assert calls(db, "modern.py") == [
        (8, "semantic", "lib.Builder.start", "param", "modern.through_param.builder"),
        (9, "semantic", "lib.Builder.build", None, None),
    ]
