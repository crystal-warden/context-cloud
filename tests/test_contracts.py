# SPDX-License-Identifier: Apache-2.0
"""Contract statements: `contextcloud contracts` checks test_roots and no_rebinding on
the index and says `holds`, `broken` with a witness or `unchecked` with a reason, and `reaches --contract` uses only a
statement that holds. With test_roots held the walks never visit a test symbol. A broken, unchecked or unknown
statement is never used, so the answer is exactly the one without a contract."""
import json
import sqlite3

import pytest

from contextcloud import cli, contracts as C
from test_reaches_sound_classes import (IMPORT_RUNS, INPUT_READLINE, LOOKUPS, NAMES_IN_TEXT, PURE_CALLBACKS,
                                              build, edited,
                                              reaches)

TEST_ROOTS = {"statement": "test_roots", "globs": ["tests/**"]}
NO_REBINDING = {"statement": "no_rebinding"}

# A protected `safe.entry`, a production function it never runs (`shapes.loud`), and a decorated test whose call
# through a list item is unnamed. The decorated test is implicitly run, so without a held test_roots its unnamed call
# makes every reverse answer unknown.
BASE = {
    "shapes.py": "def loud(t):\n    fee = 3\n    return t + fee\n\n\ndef other(t):\n    return t\n",
    "safe.py": "import shapes\n\n\ndef entry(t):\n    return shapes.other(t)\n",
    "tests/__init__.py": "",
    "tests/test_shapes.py": ("import functools\n\nimport shapes\n\n\n@functools.lru_cache\ndef test_loud():\n"
                             "    calls = [print]\n    return calls[0](shapes.other(1))\n"),
}


def contract(tmp_path, *statements, fmt=C.FORMAT, name="contract.json"):
    path = tmp_path / name
    path.write_text(json.dumps({"format": fmt, "statements": list(statements)}))
    return str(path)


def checked(capsys, index, path):
    assert cli.main(["contracts", "--contract", path, "--index", str(index), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    return {s["statement"]: s for s in out["statements"]}, out


def ask(capsys, index, fn, protected, path=None, reverse=True):
    argv = ["reaches", fn, "--protected", protected, "--index", str(index), "--json"] + (["--reverse"] if reverse else
                                                                                         []) + \
        (["--contract", path] if path else [])
    assert cli.main(argv) == 0
    return json.loads(capsys.readouterr().out)


def without_contracts(answer):
    return {k: v for k, v in answer.items() if k != "contracts"}


# -- the checks -------------------------------------------------------------------------------------------------------

def test_test_roots_holds_on_a_program_written_to_it(tmp_path, monkeypatch, capsys):
    _, index = build(tmp_path, monkeypatch, BASE)
    found, out = checked(capsys, index, contract(tmp_path, TEST_ROOTS))
    assert found["test_roots"]["state"] == "holds"
    assert found["test_roots"]["uses"]["test_files"] == ["tests/__init__.py", "tests/test_shapes.py"]
    assert len(out["binding"]) == 64


BREAKS_TEST_ROOTS = {
    "an import of a test module": ("safe.py", "import shapes\nimport tests.test_shapes\n", "imports tests.test_shapes"),
    "a from import of a test module": ("safe.py", "import shapes\nfrom tests import test_shapes\n", "imports tests"),
    "a relative import into the roots": ("pkg/__init__.py", "from ..tests import test_shapes\n", "imports tests"),
    "a text an outside loader may import": ("safe.py", "import shapes\nAPPS = ['tests.test_shapes']\n",
                                            "a text names tests.test_shapes"),
    "a path text": ("safe.py", "import shapes\nWHERE = 'tests/test_shapes.py'\n", "a text names tests.test_shapes"),
    "an import of a test runner": ("safe.py", "import shapes\nimport pytest\n", "imports pytest"),
    "an import of unittest": ("safe.py", "import shapes\nfrom unittest import main\n", "imports unittest"),
}


@pytest.mark.parametrize("case", sorted(BREAKS_TEST_ROOTS))
def test_each_route_into_the_test_roots_breaks_test_roots_with_its_witness(tmp_path, monkeypatch, capsys, case):
    rel, head, what = BREAKS_TEST_ROOTS[case]
    files = dict(BASE)
    files[rel] = head + files.get(rel, "")[len("import shapes\n"):] if rel in files else head
    _, index = build(tmp_path, monkeypatch, files)
    found, _ = checked(capsys, index, contract(tmp_path, TEST_ROOTS))
    assert found["test_roots"]["state"] == "broken", found
    assert found["test_roots"]["witness"]["file"] == rel
    assert found["test_roots"]["witness"]["what"].startswith(what), found["test_roots"]["witness"]


def test_an_entry_point_naming_a_test_module_breaks_test_roots_and_prose_does_not(tmp_path, monkeypatch, capsys):
    files = dict(BASE, **{"safe.py": BASE["safe.py"] + "NOTE = 'the tests run without sockets'\n\n\ndef doc():\n"
                                                      "    \"\"\"tests.test_shapes is where the tests are\"\"\"\n"})
    root, index = build(tmp_path, monkeypatch, files)
    (root / "pyproject.toml").write_text('[project.optional-dependencies]\ntests = ["pytest"]\n')
    found, _ = checked(capsys, index, contract(tmp_path, TEST_ROOTS))
    assert found["test_roots"]["state"] == "holds", found
    (root / "pyproject.toml").write_text('[project.entry-points."x.plugins"]\nloud = "tests.test_shapes:test_loud"\n')
    found, _ = checked(capsys, index, contract(tmp_path, TEST_ROOTS))
    assert found["test_roots"]["state"] == "broken"
    assert found["test_roots"]["witness"] == {"file": "pyproject.toml", "line": 2, "col": 0,
                                              "what": "an entry point names tests.test_shapes"}


def test_a_package_that_lists_a_test_module_in_all_breaks_test_roots(tmp_path, monkeypatch, capsys):
    files = {"pkg/__init__.py": "__all__ = ['core', 'test_core']\n", "pkg/core.py": "def f():\n    return 1\n",
             "pkg/test_core.py": "def test_f():\n    return 1\n"}
    _, index = build(tmp_path, monkeypatch, files)
    found, _ = checked(capsys, index, contract(tmp_path, {"statement": "test_roots", "globs": ["**/test_*.py"]}))
    assert found["test_roots"]["state"] == "broken"
    assert found["test_roots"]["witness"]["what"] == "a text names test_core"


READS_A_FILE = {
    "the builtin open with a computed path": ("def load(name):\n    with open(name) as f:\n        return f.read()\n",
                                              "names builtins.open"),
    "pathlib": ("from pathlib import Path\n\n\ndef load(name):\n    return Path(name).read_text()\n", "names pathlib"),
    "glob": ("import glob\n\n\ndef names():\n    return glob.glob('*')\n", "names glob"),
    "os": ("import os\n\n\ndef names():\n    return os.listdir('.')\n", "names os"),
    "sys.path": ("import sys\n\n\ndef widen():\n    sys.path.insert(0, 'x')\n", "names sys.path"),
    "importlib.resources": ("import importlib.resources\n\n\ndef load():\n"
                            "    return importlib.resources.read_text('pkg', 'x')\n", "cannot be ruled out"),
    "pkgutil.get_data": ("import pkgutil\n\n\ndef load():\n    return pkgutil.get_data('pkg', 'x')\n",
                         "cannot be ruled out"),
}


@pytest.mark.parametrize("case", sorted(READS_A_FILE))
def test_production_code_that_may_read_a_file_leaves_test_roots_unchecked(tmp_path, monkeypatch, capsys, case):
    """A file under the roots may be read as data, and an edit to it then changes what production code does, so
    test_roots holds only when no production file can read a file by any route the allowlist names; otherwise it is
    unchecked, and the walk does not use it."""
    text, why = READS_A_FILE[case]
    _, index = build(tmp_path, monkeypatch, dict(BASE, **{"loader.py": text}))
    found, _ = checked(capsys, index, contract(tmp_path, TEST_ROOTS))
    assert found["test_roots"]["state"] == "unchecked", found
    assert why in found["test_roots"]["reason"], found["test_roots"]["reason"]
    plain = ask(capsys, index, "shapes.loud", "safe.entry")
    answer = ask(capsys, index, "shapes.loud", "safe.entry", contract(tmp_path, TEST_ROOTS, name="again.json"))
    assert answer["contracts"]["statements"][0]["used"] is False and without_contracts(answer) == plain


def test_a_test_file_may_read_files_and_test_roots_still_holds(tmp_path, monkeypatch, capsys):
    files = dict(BASE, **{"tests/test_data.py": "import os\n\n\ndef test_x():\n    assert open(os.devnull)\n"})
    _, index = build(tmp_path, monkeypatch, files)
    found, _ = checked(capsys, index, contract(tmp_path, TEST_ROOTS))
    assert found["test_roots"]["state"] == "holds", found


def test_no_rebinding_holds_on_a_program_written_to_it(tmp_path, monkeypatch, capsys):
    files = dict(BASE, **{"box.py": "class Box:\n    def __init__(self, v):\n        self.v = v\n\n"
                                    "    def put(self, v):\n        self.v = v\n"})
    _, index = build(tmp_path, monkeypatch, files)
    found, _ = checked(capsys, index, contract(tmp_path, TEST_ROOTS, NO_REBINDING))
    assert found["no_rebinding"]["state"] == "holds", found


BREAKS_NO_REBINDING = {
    "setattr": ("def f(o):\n    setattr(o, 'x', 1)\n", "setattr"),
    "a global statement": ("N = 1\n\n\ndef f():\n    global N\n    N = 2\n", "a global statement"),
    "a def bound again": ("def f():\n    return 1\n\n\nf = print\n", "f is bound more than once in a module body"),
    # the reflection allowlist refuses an import in a class body too, and its witness comes first
    "an import in a class body": ("class K:\n    from os import getcwd\n", "reflection or code run from a string"),
    "a store into a module": ("import shapes\n\n\ndef f():\n    shapes.loud = print\n",
                              "a store into shapes.loud, a module or class"),
    "a store through a module's attribute": ("import os\n\n\ndef f():\n    os.path.sep = '/'\n",
                                             "a store into os.path.sep, a module or class"),
    "a store through cls": ("class K:\n    @classmethod\n    def f(cls):\n        cls.run = print\n",
                            "a store into cls.run, a module or class"),
    "a special attribute": ("class K:\n    def f(self):\n        self.__class__ = int\n",
                            "a store into the special attribute __class__"),
    "reflection": ("def f(name):\n    return globals()[name]\n", "reflection or code run from a string"),
    "an assignment expression": ("def f(xs):\n    return [y for x in xs if (y := x)]\n", "an assignment expression"),
}


@pytest.mark.parametrize("case", sorted(BREAKS_NO_REBINDING))
def test_each_rebinding_breaks_no_rebinding_with_its_witness(tmp_path, monkeypatch, capsys, case):
    text, what = BREAKS_NO_REBINDING[case]
    _, index = build(tmp_path, monkeypatch, dict(BASE, **{"extra.py": text}))
    found, _ = checked(capsys, index, contract(tmp_path, TEST_ROOTS, NO_REBINDING))
    assert found["no_rebinding"]["state"] == "broken", found
    assert found["no_rebinding"]["witness"]["file"] == "extra.py"
    assert found["no_rebinding"]["witness"]["what"] == what


def test_no_rebinding_reads_outside_the_test_roots_only_when_test_roots_holds(tmp_path, monkeypatch, capsys):
    files = dict(BASE, **{"tests/test_more.py": "def test_f(o):\n    setattr(o, 'x', 1)\n"})
    _, index = build(tmp_path, monkeypatch, files)
    found, _ = checked(capsys, index, contract(tmp_path, TEST_ROOTS, NO_REBINDING))
    assert found["no_rebinding"]["state"] == "holds"
    found, _ = checked(capsys, index, contract(tmp_path, NO_REBINDING, name="alone.json"))
    assert found["no_rebinding"]["state"] == "broken"
    assert found["no_rebinding"]["witness"]["file"] == "tests/test_more.py"


@pytest.mark.parametrize("statements, fmt, reason", [
    ([{"statement": "zone_values", "classes": []}], C.FORMAT, "not a statement this Context Cloud knows"),
    ([TEST_ROOTS], C.FORMAT + 1, f"statement format {C.FORMAT + 1} is not one this Context Cloud knows (1)"),
    ([{"statement": "test_roots", "globs": "tests/**"}], C.FORMAT,
     "test_roots takes exactly `globs`, a list of relative path globs"),
    ([{"statement": "no_rebinding", "strict": True}], C.FORMAT, "no_rebinding takes no arguments"),
])
def test_an_unknown_statement_or_format_reads_unchecked(tmp_path, monkeypatch, capsys, statements, fmt, reason):
    _, index = build(tmp_path, monkeypatch, BASE)
    found, _ = checked(capsys, index, contract(tmp_path, *statements, fmt=fmt))
    (item,) = found.values()
    assert item["state"] == "unchecked" and item["reason"] == reason


def test_a_file_not_as_the_index_holds_it_reads_unchecked(tmp_path, monkeypatch, capsys):
    root, index = build(tmp_path, monkeypatch, BASE)
    (root / "shapes.py").write_text(BASE["shapes.py"] + "\n# changed\n")
    found, out = checked(capsys, index, contract(tmp_path, TEST_ROOTS, NO_REBINDING))
    assert found["test_roots"]["state"] == "unchecked"
    assert found["test_roots"]["reason"] == "shapes.py on the disk is not the version the index holds"
    db = sqlite3.connect(str(index))
    assert out["binding"] == C.binding(db)       # the binding is the index's, which the reader compares with the disk


def test_the_binding_is_the_digest_of_every_indexed_files_path_and_sha256(tmp_path, monkeypatch):
    import hashlib
    _, index = build(tmp_path, monkeypatch, BASE)
    db = sqlite3.connect(str(index))
    rows = sorted(db.execute("SELECT file, sha256 FROM files WHERE tier = 'saved'"))
    assert C.binding(db) == hashlib.sha256("".join(f"{f}\t{s}\n" for f, s in rows).encode()).hexdigest()


@pytest.mark.parametrize("glob, path, hit", [
    ("tests/**", "tests/a/b.py", True), ("tests/**", "src/tests/a.py", False), ("**/tests/**", "src/tests/a.py", True),
    ("**/test_*.py", "test_a.py", True), ("**/test_*.py", "a/b/test_a.py", True), ("**/conftest.py", "conftest.py", True),
    ("tests/*.py", "tests/a/b.py", False), ("**/tests.py", "app/tests.py", True),
])
def test_globs_match_relative_paths(glob, path, hit):
    assert C.matches(path, [glob]) is hit


# -- the walks --------------------------------------------------------------------------------------------------------

def test_a_reverse_question_whose_only_unnamed_call_is_in_a_test_reads_no_under_a_held_test_roots(
        tmp_path, monkeypatch, capsys):
    """Spec case 362: `none` for a function outside the reach."""
    _, index = build(tmp_path, monkeypatch, BASE)
    plain = ask(capsys, index, "shapes.loud", "safe.entry")
    assert plain["certainty"] == "unknown" and plain["reason"] == "unnamed_call"
    held = ask(capsys, index, "shapes.loud", "safe.entry", contract(tmp_path, TEST_ROOTS))
    assert held["certainty"] == "no", held
    assert held["contracts"]["statements"][0] == {"statement": "test_roots", "state": "holds", "used": True,
                                                  "witness": None, "reason": None}
    # the walk never saw the test files, and the `no` still rests on every indexed file, by the digest the contract
    # is bound to
    assert any(f["file"].startswith("tests/") for f in held["files"])
    assert held["index_digest"] == held["contracts"]["binding"]


def test_the_same_question_with_test_roots_broken_reads_as_without_a_contract(tmp_path, monkeypatch, capsys):
    """Spec case 363: `unknown`, as without a contract."""
    files = dict(BASE, **{"safe.py": "import shapes\nimport tests.test_shapes\n\n\ndef entry(t):\n"
                                     "    return shapes.other(t)\n"})
    _, index = build(tmp_path, monkeypatch, files)
    plain = ask(capsys, index, "shapes.loud", "safe.entry")
    broken = ask(capsys, index, "shapes.loud", "safe.entry", contract(tmp_path, TEST_ROOTS))
    assert broken["certainty"] == "unknown"
    assert without_contracts(broken) == plain
    (item,) = broken["contracts"]["statements"]
    assert item["state"] == "broken" and item["used"] is False
    assert item["witness"]["what"] == "imports tests.test_shapes"


def test_a_contract_on_standard_input_is_read_as_from_a_file(tmp_path, monkeypatch, capsys):
    import io
    _, index = build(tmp_path, monkeypatch, BASE)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"format": 1, "statements": [TEST_ROOTS]})))
    answer = ask(capsys, index, "shapes.loud", "safe.entry", "-")
    assert answer["certainty"] == "no" and answer["contracts"]["statements"][0]["used"] is True


def test_an_unknown_statement_is_not_used_and_the_answer_is_the_agnostic_one(tmp_path, monkeypatch, capsys):
    """Spec case 367."""
    _, index = build(tmp_path, monkeypatch, BASE)
    plain = ask(capsys, index, "shapes.loud", "safe.entry")
    answer = ask(capsys, index, "shapes.loud", "safe.entry", contract(tmp_path, {"statement": "zone_values"}))
    assert without_contracts(answer) == plain
    assert answer["contracts"]["statements"][0]["state"] == "unchecked"


def test_a_question_about_a_test_function_does_not_use_test_roots(tmp_path, monkeypatch, capsys):
    _, index = build(tmp_path, monkeypatch, BASE)
    answer = ask(capsys, index, "tests.test_shapes.test_loud", "safe.entry", contract(tmp_path, TEST_ROOTS))
    item = answer["contracts"]["statements"][0]
    assert item["state"] == "holds" and item["used"] is False
    assert item["reason"] == "the function asked about or a protected name is in the test roots"
    assert without_contracts(answer) == ask(capsys, index, "tests.test_shapes.test_loud", "safe.entry")


def test_reflection_in_a_test_file_does_not_make_an_answer_unknown_under_a_held_test_roots(
        tmp_path, monkeypatch, capsys):
    files = dict(BASE, **{"tests/test_more.py": "def test_g(name):\n    return globals()[name]\n"})
    files["tests/test_shapes.py"] = "import shapes\n\n\ndef test_other():\n    return shapes.other(1)\n"
    _, index = build(tmp_path, monkeypatch, files)
    plain = ask(capsys, index, "shapes.loud", "safe.entry")
    assert plain["certainty"] == "unknown" and plain["reason"] == "dynamic_code"
    held = ask(capsys, index, "shapes.loud", "safe.entry", contract(tmp_path, TEST_ROOTS))
    assert held["certainty"] == "no", held


def test_no_rebinding_that_holds_is_reported_and_used_by_nothing(tmp_path, monkeypatch, capsys):
    _, index = build(tmp_path, monkeypatch, BASE)
    answer = ask(capsys, index, "shapes.loud", "safe.entry", contract(tmp_path, NO_REBINDING))
    item = answer["contracts"]["statements"][0]
    assert item["state"] == "broken" or (item["state"] == "holds" and item["used"] is False)
    assert without_contracts(answer) == ask(capsys, index, "shapes.loud", "safe.entry")


def _walk(index, function, protected, test_files):
    from contextcloud.store import Store
    store = Store(index)
    db = store.db
    held = {"test_roots": {"test_files": test_files}} if test_files else None
    try:
        _, graph = cli._reach_graph(db, held)
        return cli._reversed_reach(db, graph, function, protected, False, held), graph
    finally:
        store.close()


def test_reversed_reach_with_test_roots_never_visits_a_test_symbol_and_without_it_visits_todays_closure(
        tmp_path, monkeypatch):
    _, index = build(tmp_path, monkeypatch, BASE)
    db = sqlite3.connect(str(index))
    tests = {s for s, f in db.execute("SELECT symbol, file FROM symbols") if f.startswith("tests/")}
    db.close()
    today, _ = _walk(index, "shapes.loud", ["safe.entry"], None)
    assert tests & today["closure"], "the fixture's test is implicitly run, so today's closure holds it"
    held, graph = _walk(index, "shapes.loud", ["safe.entry"], ["tests/__init__.py", "tests/test_shapes.py"])
    assert not tests & held["closure"]
    assert not tests & set(graph) and not any(c in tests for edges in graph.values() for c, _, _ in edges)
    again, _ = _walk(index, "shapes.loud", ["safe.entry"], None)
    assert again["closure"] == today["closure"] and again["counts"] == today["counts"]


CASES = {**IMPORT_RUNS, **LOOKUPS, **PURE_CALLBACKS, **NAMES_IN_TEXT, "input_readline": INPUT_READLINE}


@pytest.mark.parametrize("name", sorted(CASES))
def test_with_every_statement_broken_each_review_case_reads_exactly_as_with_no_contract(
        tmp_path, monkeypatch, capsys, name):
    """The 37 cases of the final review (tests/test_reaches_sound_classes.py) and their files, with a test package
    that production code imports (test_roots broken) and a def bound again (no_rebinding broken): each answer, both
    ways, is the answer without a contract on the same index."""
    case = CASES[name]
    files = dict(case["files"], **{"tests/__init__.py": "", "tests/helper.py": "def helper():\n    return 1\n",
                                   "zz_glue.py": "import tests.helper\n",
                                   "zz_rebind.py": "def again():\n    return 1\n\n\nagain = len\n"})
    _, index = build(tmp_path, monkeypatch, files)
    path = contract(tmp_path, TEST_ROOTS, NO_REBINDING)
    fn = edited(case)
    for reverse in (True, False):
        plain = ask(capsys, index, fn, case["protected"], reverse=reverse)
        answer = ask(capsys, index, fn, case["protected"], path, reverse=reverse)
        states = {s["statement"]: s for s in answer["contracts"]["statements"]}
        assert [states[n]["state"] for n in ("test_roots", "no_rebinding")] == ["broken", "broken"], states
        assert not any(s["used"] for s in states.values())
        assert without_contracts(answer) == plain
