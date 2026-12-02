"""The narrowed `overridable` rule (overrides.py): a call through `self`, `cls` or `super()` in a method
of C is unsure only when C, a class below C, or a class that multiple inheritance places before the definition, binds
the name."""
import ast

from contextcloud.indexer import Indexer, _class_reads
from contextcloud.overrides import Overrides
from contextcloud.store import Store
from contextcloud.syntax import Parser


def calls(tmp_path, files):
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    store = Store(tmp_path / "index.sqlite")
    Indexer(tmp_path, store, Parser()).index_all()
    rows = store.db.execute("SELECT subject, name, target, resolution, note FROM edges WHERE tier = 'saved'"
                            " AND kind = 'calls' AND name LIKE 'self.%'").fetchall()
    store.close()
    return {subject: (target, resolution, note) for subject, name, target, resolution, note in rows}


def test_one_override_in_a_test_class_leaves_the_others_certain(tmp_path):
    """The scaling test's case: PerfPatma, below TestPatma, overrides assertEqual; the other test classes' calls run
    TestCase's and are certain, while TestPatma's may run PerfPatma's and stay unknown."""
    case = ("class TestCase:\n    def assertEqual(self, a, b):\n        return a == b\n")
    tests = ("from case import TestCase\n\n\n"
             "class TestList(TestCase):\n    def test_len(self):\n        self.assertEqual(1, 1)\n\n\n"
             "class TestDict(TestCase):\n    def test_get(self):\n        self.assertEqual(2, 2)\n\n\n"
             "class TestPatma(TestCase):\n    def test_match(self):\n        self.assertEqual(3, 3)\n\n\n"
             "class PerfPatma(TestPatma):\n    def assertEqual(self, a, b):\n        return True\n")
    found = calls(tmp_path, {"case.py": case, "tests.py": tests})
    assert found["tests.TestList.test_len"][:2] == ("case.TestCase.assertEqual", "semantic")
    assert found["tests.TestDict.test_get"][:2] == ("case.TestCase.assertEqual", "semantic")
    target, resolution, note = found["tests.TestPatma.test_match"]
    assert resolution == "unknown" and "tests.PerfPatma runs tests.PerfPatma.assertEqual" in note


def test_the_mro_is_c3():
    """Python's own example of C3 (the 2.3 MRO paper's): the order the walk reads definitions in."""
    bases = [("O", "builtins.object", 1, 0)]
    for cls, parents in {"F": "O", "E": "O", "D": "O", "C": "DF", "B": "DE", "A": "BC"}.items():
        for col, parent in enumerate(parents):
            bases.append((cls, parent, 1, col))
    classes = set("OFEDCBA")
    walk = Overrides(classes, bases, set(), set(), {}, set(), [], {}, {}, [])
    assert walk.mro("A") == ["A", "B", "C", "D", "E", "F", "O", "builtins.object"]
    bad = Overrides({"X", "Y", "Z"}, [("Z", "X", 1, 0), ("Z", "Y", 1, 1), ("Y", "X", 1, 0)], set(), set(), {}, set(),
                    [], {}, {}, [])
    assert bad.mro("Z") is None            # class Z(X, Y) with Y(X): Python refuses it, and so does the walk


def test_methods_read_through_a_class_are_recorded():
    text = ("import types\nfrom shapes import Square\n\n\n"
            "def f(circle, square):\n"
            "    Square.report(circle)\n"           # through the class: recorded
            "    square.report()\n"                 # through a parameter: an instance, left out
            "    types.MethodType(Square.bound, circle)\n"
            "    shapes.Square.lent\n"              # a dotted path: the class read through the module
            "    return self.area()\n")             # through self: left out
    rows = {(r["name"], r["target"]) for r in _class_reads(ast.parse(text), "m") if r["binding"] == "class_read"}
    assert ("Square", "report") in rows and ("Square", "bound") in rows and ("Square", "lent") in rows
    assert ("square", "report") not in rows and ("self", "area") not in rows and ("types", "MethodType") not in rows


def test_every_base_is_recorded_as_written():
    text = ("class Odd(make_base()):\n    pass\n\n\nclass Even(shapes.Base):\n    pass\n\n\n"
            "class Box(Generic[T]):\n    pass\n")
    rows = {(r["name"], r["target"]) for r in _class_reads(ast.parse(text), "m") if r["binding"] == "class_base"}
    assert rows == {("m.Odd", "?"), ("m.Even", "shapes.Base"), ("m.Box", "Generic[]")}


def test_pass_through_decorators_are_recorded():
    text = ("import functools\n\n"
            "def mark(fn):\n    fn.marked = True\n    return fn\n\n"
            "def logged(fn):\n    @functools.wraps(fn)\n    def wrapper(*args, **kwargs):\n"
            "        return fn(*args, **kwargs)\n    return wrapper\n\n"
            "def keep(fn):\n    REGISTRY.append(fn)\n    return fn\n\n"
            "def swap(fn):\n    def wrapper(self):\n        return fn(Other())\n    return wrapper\n")
    rows = {r["name"] for r in _class_reads(ast.parse(text), "m") if r["binding"] == "decorator_shape"}
    assert {"m.mark", "m.logged"} <= rows and not {"m.keep", "m.swap"} & rows
