"""Facts depend on the indexed project and its declared environment, never on the interpreter that runs Context Cloud
and never on which worker resolved which file, or in what order.

Two defects turned up in a free-threading experiment (bench_threads.py), both facts changing with something that is not
the input:

1. The running interpreter was consulted where the environment's should be: `sys.stdlib_module_names` (3.13 dropped
   `crypt`, so `crypt.py`'s `import _crypt` was a standard library edge on 3.12 and not on 3.13), `ast.parse` (3.14
   refuses `from __future__ import rested_snopes`, which 3.12 reads, so a file's flows were lost), token numbers in a
   file's shape, and parso's grammar.
2. `Script.goto` and `Script.infer` make their names unique with a set that keeps the first of two names that compare
   equal, in an order decided by addresses: `value.as_integer_ratio()` over an int, a bool and a subclass of int came back
   as `builtins.int.as_integer_ratio` in one process and `builtins.bool.as_integer_ratio` in the next (CPython's
   test_long.py in the 1,770-file corpus).
"""
from __future__ import annotations

import ast
import json
import os
import random
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from contextcloud import external, pyparse, semantic
from contextcloud.indexer import Indexer, code_shape
from contextcloud.store import Store

CASE = Path(__file__).resolve().parent / "determinism_case"
TABLES = ("files", "symbols", "edges", "flows", "reaches", "shapes", "interface")


def _rows(db: sqlite3.Connection) -> dict:
    """Every row derived from the code, without its revision (which counts the writes), in a fixed order."""
    out = {}
    for table in TABLES:
        cols = [row[1] for row in db.execute(f"PRAGMA table_info({table})") if row[1] != "revision"]
        out[table] = sorted(map(repr, db.execute(f"SELECT {', '.join(cols)} FROM {table}")))
    return out


def _index(tmp: Path, name: str, workers: int, order=None, environment_path=None) -> dict:
    root = tmp / name
    shutil.copytree(CASE, root, ignore=shutil.ignore_patterns("__pycache__"))
    store = Store(tmp / f"{name}.sqlite")
    try:
        indexer = Indexer(root, store, workers=workers, environment_path=environment_path)
        files = indexer._disk_files()
        if order == "reversed":
            files = list(reversed(files))
        elif order == "shuffled":
            files = random.Random(7).sample(files, len(files))
        indexer.sync_saved(files, note="full index")
        store.db.commit()
        return _rows(store.db)
    finally:
        store.close()


# -- 1. the environment, not the interpreter that runs Context Cloud
def test_the_standard_library_is_asked_of_the_environments_interpreter(tmp_path):
    script = tmp_path / "python"
    script.write_text("#!/bin/sh\necho \'[\"crypt\", \"os\", \"zzold\"]\'\n")
    script.chmod(0o755)
    assert external.stdlib_modules(str(script)) == ["crypt", "os", "zzold"]          # what it says, not this interpreter's
    assert external.stdlib_modules(sys.executable) == sorted(sys.stdlib_module_names)
    assert external.stdlib_modules(str(tmp_path / "missing")) == sorted(sys.stdlib_module_names)   # not askable: ours


def test_a_module_is_standard_library_when_the_environment_says_so():
    with_crypt = external.Environment([], [], "3.12.4", stdlib_modules=["os", "crypt"])
    without = external.Environment([], [], "3.13.1", stdlib_modules=["os"])
    assert with_crypt.place(None, "crypt.crypt")[0] == "stdlib"
    assert without.place(None, "crypt.crypt")[0] == "outside"
    # kept with the index, and read back from it
    again = external.Environment.from_description(json.loads(json.dumps(without.describe())))
    assert again.stdlib_modules == without.stdlib_modules and "crypt" not in again.stdlib_modules


def test_an_index_keeps_the_environments_standard_library_and_certification_reads_it(tmp_path, monkeypatch):
    from contextcloud.store import stdlib_modules
    monkeypatch.setattr(external, "stdlib_modules", lambda executable: ["zzonlyhere", "os"])
    store = Store(tmp_path / "index.sqlite")
    root = tmp_path / "ws"
    root.mkdir()
    (root / "m.py").write_text("import zzonlyhere\nzzonlyhere.go()\n")
    try:
        Indexer(root, store).index_all()
        store.db.commit()
        assert stdlib_modules(store.db) == {"zzonlyhere", "os"}
        described = json.loads(store.db.execute("SELECT value FROM meta WHERE key = 'environment'").fetchone()[0])
        assert described["stdlib_modules"] == ["os", "zzonlyhere"]
    finally:
        store.close()


def test_an_old_index_without_the_names_takes_this_interpreters(tmp_path):
    from contextcloud.store import stdlib_modules
    store = Store(tmp_path / "index.sqlite")
    try:
        store.db.execute("INSERT OR REPLACE INTO meta VALUES ('environment', ?)", (json.dumps({"site_dirs": []}),))
        assert stdlib_modules(store.db) == set(sys.stdlib_module_names)
    finally:
        store.close()


# -- 1. the parser, as the environment reads it
FUTURE = "from __future__ import nested_scopes\nfrom __future__ import rested_snopes\nx = 1\n"


@pytest.fixture(autouse=True)
def _forget_declared_version():
    pyparse.declare(None)
    yield
    pyparse.declare(None)


def test_a_future_feature_the_standard_library_does_not_define_is_not_a_parse_error():
    """3.14's `ast.parse` refuses it and 3.12's reads it; the environment's Python decides what a file is, so it is read."""
    tree = pyparse.parse(FUTURE)
    futures = [node for node in tree.body if isinstance(node, ast.ImportFrom)]
    assert [(n.module, [a.name for a in n.names], n.lineno, n.col_offset, n.end_col_offset) for n in futures] == [
        ("__future__", ["nested_scopes"], 1, 0, 36), ("__future__", ["rested_snopes"], 2, 0, 36)]
    assert pyparse.parse("from __future__ import braces\n").body[0].names[0].name == "braces"
    assert pyparse.parse("x = 1; from __future__ import generators, nope as n\n").body[1].names[1].asname == "n"
    assert pyparse.parse("def f():\n    from __future__ import zzz\n").body[0].body[0].module == "__future__"
    assert pyparse.parse("from __future__ import (a,\n    b)\ny = 2\n").body[0].names[1].name == "b"


def test_a_file_that_does_not_parse_still_does_not_parse():
    for text in ("def f(:\n", "from __future__ import rested_snopes\ndef f(:\n", "x = (\n", "\x00"):
        with pytest.raises((SyntaxError, ValueError)):
            pyparse.parse(text)
    assert pyparse.parse("x = 1\n").body[0].value.value == 1


def test_the_environments_grammar_decides_what_parses():
    match = "match x:\n    case 1:\n        pass\n"
    assert pyparse.parse(match)
    pyparse.declare("3.9.18")
    with pytest.raises(SyntaxError):
        pyparse.parse(match)
    pyparse.declare("3.12.4")
    assert pyparse.parse(match)
    pyparse.declare("3.99.0")                  # newer than this interpreter: its own, never an error
    assert pyparse.parse(match)
    assert pyparse.grammar_version() == "3.99"


def test_the_shape_of_a_file_does_not_depend_on_the_interpreter_that_tokenizes_it():
    """Token numbers move between versions and 3.12 splits an f-string into pieces: the shape names its tokens and reads
    an f-string as one, so these digests are the same on every Python (the test suite runs on more than one)."""
    plain = "def f(x):\n    return x + 1  # comment\n"
    fstring = 'def g(name, n):\n    return f"{name!r:>{n}} and {{braces}}" + f\'{n}\'\n'
    nested = 'x = f"{f\'{1}\'}" "tail"\n'
    assert code_shape(plain) == code_shape("def f(x):\n\n    return x + 1\n")             # comments and blank lines
    assert code_shape(plain) != code_shape("def f(x):\n    return x + 2\n")
    assert code_shape(fstring) != code_shape(fstring.replace("{n}", "{m}"))
    assert code_shape(nested) != code_shape(nested.replace("tail", "other"))
    assert [code_shape(t) for t in (plain, fstring, nested)] == EXPECTED_SHAPES


EXPECTED_SHAPES = [
    "b750419f2b687eb1b8c1b7aeb30132d9eb4c32d7bfc00408602231d1cbebbb00",
    "af145d83de2312a949318f4cf6f3a6e4b94e1e54a45073f9cf44a0eb830650ef",
    "bc67f9d5d69a9309336ac121f1adfe31641aed847108040a3d1c3bceb3144788",
]


# -- 1 and 2. every derived row, from any interpreter's pool and any order
def test_an_index_is_the_same_whatever_the_worker_count_and_the_order_of_the_files(tmp_path):
    first = _index(tmp_path, "a", workers=0)
    for name, workers, order in (("b", 2, "reversed"), ("c", 3, "shuffled"), ("d", 0, "shuffled")):
        again = _index(tmp_path, name, workers, order)
        for table in TABLES:
            assert again[table] == first[table], f"{table} differs with {workers} workers, files {order}"
    assert any("badsyntax_future.py" in row for row in first["flows"]), "the future-statement file lost its flows"


RATIO = """
import json, os, sys
from pathlib import Path
from contextcloud import semantic
root = Path(sys.argv[1])
text = (root / "ratio.py").read_text().split("\\n")
line = next(i + 1 for i, row in enumerate(text) if "as_integer_ratio" in row)
resolver = semantic.Resolver(root, root / "ratio.py", "\\n".join(text))
names = resolver.goto(line, text[line - 1].index("as_integer"), follow_imports=True)
print(json.dumps(sorted(semantic.identifier(n) for n in names)))
"""


def test_names_jedi_calls_equal_are_kept_in_the_order_inference_met_them():
    kept = semantic._insertion_ordered_set(["b", "a", "b", "c", "a"])
    assert list(kept) == ["b", "a", "c"]
    assert semantic._jedi_api.set is semantic._insertion_ordered_set         # the `set` Script.goto and infer call


def test_one_call_over_an_int_a_bool_and_a_subclass_gives_the_same_names_in_every_process():
    """Without the ordered set about half of the processes answered `bool.as_integer_ratio` and the rest `int`'s."""
    answers = set()
    for seed in range(8):
        env = dict(os.environ, PYTHONHASHSEED=str(seed), PYTHONPATH=str(CASE.parent.parent))
        out = subprocess.run([sys.executable, "-c", RATIO, str(CASE)], capture_output=True, text=True, env=env, check=True)
        answers.add(out.stdout.strip())
    assert len(answers) == 1, answers


# -- the project's interpreter reads what this one cannot, and the standard library it holds
def test_the_standard_library_classes_are_read_in_the_environments_interpreter():
    from contextcloud import valueflow
    here = valueflow._introspect("cmd.Cmd")
    assert here["names"] and "cmdloop" in here["names"] and here["fetches"] is True
    there = valueflow._run_in(sys.executable, ["--outside"], ["cmd.Cmd", "threading.Thread", "notstdlib.Thing"])
    assert there[0] == here
    assert there[1]["new"] is False and "start" in there[1]["names"]
    assert there[2] == {"names": None, "fetches": False, "new": True}
    items = [["ratio.py", "ratio"]]
    found = valueflow._run_in(sys.executable, ["--extract", str(CASE)], items)
    assert found["ratio.py"] == valueflow.extract((CASE / "ratio.py").read_text(), "ratio.py", "ratio")
