"""What binds a name, for certification (the probe factory's causes 5 and 8 to 11): an import's scope and what it binds as
written, a star import, a module's `__all__`, and an assignment under `global` or `nonlocal`, the same in both parsers."""
from contextcloud import astsyntax
from contextcloud.indexer import absolute_module
from contextcloud.syntax import Parser

TEXT = ("from a.b import *\n"
        "from . import *\n"
        "from ..y.z import (f, g as h)\n"
        "import p.q as r\n"
        "import p.q\n"
        "__all__ = ['f', 'h']\n"
        "__all__ += ('r',)\n"
        "__all__.extend(['p'])\n"
        "def outer():\n"
        "    import os\n"
        "    fn = 1\n"
        "    def change(other):\n"
        "        nonlocal fn\n"
        "        global r\n"
        "        fn = other\n"
        "        r = other\n")


def test_both_parsers_record_the_same_bindings():
    for syntax in (Parser().analyze(TEXT, "pkg.mod"), astsyntax.analyze(TEXT, "pkg.mod")):
        assert [(i.local_name, i.scope, i.source) for i in syntax.imports] == [
            ("f", "pkg.mod", "..y.z.f"), ("h", "pkg.mod", "..y.z.g"), ("r", "pkg.mod", "p.q"), ("p", "pkg.mod", "p"),
            ("os", "pkg.mod.outer", "os")]
        assert [(s.scope, s.module) for s in syntax.stars] == [("pkg.mod", "a.b"), ("pkg.mod", ".")]
        assert syntax.exports == ["f", "h", "r", "p"] and not syntax.exports_open
        variables = sorted((d.symbol, d.line) for d in syntax.definitions if d.symbol_kind == "variable")
        assert variables == [("pkg.mod.__all__", 6), ("pkg.mod.outer.fn", 11), ("pkg.mod.outer.fn", 15), ("pkg.mod.r", 16)]


def test_an_all_that_is_not_only_literals_may_list_more():
    for syntax in (Parser().analyze("from b import names\n__all__ = ['a'] + names\n", "m"),
                   astsyntax.analyze("from b import names\n__all__ = ['a'] + names\n", "m")):
        assert syntax.exports == [] and syntax.exports_open


def test_relative_names_are_made_absolute_from_the_importing_file():
    assert absolute_module(".mod.f", "pkg/sub.py") == "pkg.mod.f"
    assert absolute_module("..", "pkg/a/__init__.py") == "pkg"
    assert absolute_module(".", "pkg/a/__init__.py") == "pkg.a"
    assert absolute_module("x.y", "pkg/a.py") == "x.y"
    assert absolute_module("...", "top.py") is None
