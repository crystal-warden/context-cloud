"""The public interface: the packages a workspace imports are indexed by their declared surface only (stubs,
`py.typed` sources, `__all__`), as symbols without bodies, so `where` and packs can show an external callee's signature
with its distribution and version. The surface is cached by (distribution, version, source hash). A Union, Protocol or
Any that the declared types put on the next hop makes it heuristic or unknown, never semantic.

Expected facts, written before the code, for `app.py` below against typedpkg 1.0 (py.typed):
- line 6 `typedpkg.open_reader("p")`: `typedpkg.core.open_reader`, semantic; signature `def open_reader(path: str) ->
  Reader`, doc `Open a reader on a path.`, from typedpkg's own typed sources.
- line 7 `r.read()`: `typedpkg.core.Reader.read`, semantic.
- line 9 `m.read()` after an `Optional[Reader]` return: heuristic, candidate `typedpkg.core.Reader.read`.
- line 11 `e.read()` after a `Union[Reader, Writer]` return: heuristic, both `read` methods.
- line 13 `a.read()` after an `Any` return: unknown.
- line 15 `s.write("x")` through a `Protocol`: unknown, with a `protocol` note.
- `typedpkg.core.convert`, an overload pair and its implementation, is one interface symbol with two signatures.
- `_private` is not in the interface; `json.dumps` is, from the typeshed stubs Jedi ships.
"""
import sqlite3

from contextcloud.context import ContextBuilder
from contextcloud.indexer import Indexer
from contextcloud import answers
from contextcloud.answers import as_text, index, where
from contextcloud.store import Store

from fakeenv import install

CORE = '''from typing import Any, Optional, Protocol, Union, overload


class Reader:
    """Reads records."""

    def read(self, n: int = -1) -> str:
        return ""


class Writer:
    def read(self, n: int = -1) -> str:
        return ""

    def write(self, s: str) -> int:
        return 0


class Sink(Protocol):
    def write(self, s: str) -> int: ...


def open_reader(path: str) -> Reader:
    """Open a reader on a path.

    More words that are not the first line."""
    return Reader()


def maybe(path: str) -> Optional[Reader]:
    return None


def either(path: str) -> Union[Reader, Writer]:
    return Reader()


def anything(path: str) -> Any:
    return Reader()


def sink() -> Sink:
    return Writer()


@overload
def convert(x: int) -> int: ...
@overload
def convert(x: str) -> str: ...
def convert(x):
    return x


def _private():
    return 0
'''
TYPED = {"typedpkg/__init__.py": "from typedpkg.core import Reader, anything, convert, maybe, open_reader\n\n"
                                 "__all__ = ['Reader', 'anything', 'convert', 'maybe', 'open_reader']\n",
         "typedpkg/core.py": CORE}
APP = '''import json
import typedpkg
from typedpkg.core import either, sink

def main():
    r = typedpkg.open_reader("p")
    r.read()
    m = typedpkg.maybe("p")
    m.read()
    e = either("p")
    e.read()
    a = typedpkg.anything("p")
    a.read()
    s = sink()
    s.write("x")
    return json.dumps(typedpkg.convert(1))
'''


def setup(tmp_path, files=None, extra=None):
    site = tmp_path / "site-packages"
    install(site, "typedpkg", "1.0", TYPED, typed=True)
    for name, (version, package, typed) in (extra or {}).items():
        install(site, name, version, package, typed=typed)
    root = tmp_path / "ws"
    root.mkdir()
    for name, text in (files or {"app.py": APP}).items():
        (root / name).write_text(text)
    store = Store(tmp_path / "index.sqlite")
    indexer = Indexer(root, store, sys_path=(str(site),))
    result = indexer.index_all()
    return root, site, store, indexer, result


def call(store, line, file="app.py"):
    return store.db.execute("SELECT target, resolution, candidates, note FROM edges WHERE tier = 'saved' AND kind = 'calls'"
                            " AND file = ? AND line = ? ORDER BY col DESC", (file, line)).fetchone()


def test_the_declared_types_decide_the_next_hop(tmp_path):
    _root, _site, store, _indexer, _result = setup(tmp_path)
    assert call(store, 6)[:2] == ("typedpkg.core.open_reader", "semantic")
    assert call(store, 7)[:2] == ("typedpkg.core.Reader.read", "semantic")
    target, resolution, candidates, note = call(store, 9)
    assert (target, resolution, candidates) == (None, "heuristic", '["typedpkg.core.Reader.read"]')
    assert note == ("declared: raw typedpkg.core.Reader.read; the receiver is what typedpkg.core.maybe returns, declared "
                    "as Optional[Reader], so which class it is depends on the run")
    assert call(store, 11)[:3] == (None, "heuristic", '["typedpkg.core.Reader.read", "typedpkg.core.Writer.read"]')
    assert call(store, 13)[:2] == (None, "unknown")
    assert call(store, 13)[3] == ("declared: raw typedpkg.core.Reader.read; the receiver is what typedpkg.core.anything "
                                  "returns, declared as Any, so its class is not declared")
    target, resolution, _c, note = call(store, 15)
    assert (target, resolution) == (None, "unknown")
    assert note == ("protocol: raw typedpkg.core.Sink.write; typedpkg.core.Sink is a Protocol, which says what an object "
                    "offers, not which class it is")


def test_a_workspace_protocol_is_not_a_class_either(tmp_path):
    greet = ("from typing import Protocol\n\n\nclass Greeter(Protocol):\n    def greet(self) -> str: ...\n\n\n"
             "def use(g: Greeter):\n    return g.greet()\n")
    _root, _site, store, _indexer, _result = setup(tmp_path, {"greet.py": greet})
    target, resolution, _c, note = call(store, 9, "greet.py")
    assert resolution == "unknown" and note.startswith("protocol: raw greet.Greeter.greet")


def test_the_interface_holds_signatures_without_bodies(tmp_path):
    _root, _site, store, _indexer, result = setup(tmp_path)
    rows = {r[0]: r for r in store.db.execute(
        "SELECT symbol, kind, signature, doc, overloads, protocol, source, dist, version FROM interface")}
    reader = rows["typedpkg.core.open_reader"]
    assert reader[1:] == ("function", "def open_reader(path: str) -> Reader", "Open a reader on a path.", 1, 0,
                          "typed", "typedpkg", "1.0")
    assert rows["typedpkg.core.Reader.read"][1:3] == ("method", "def read(self, n: int = -1) -> str")
    assert rows["typedpkg.core.Sink"][5] == 1
    assert rows["typedpkg.core.convert"][2] == "def convert(x: int) -> int\ndef convert(x: str) -> str"
    assert rows["typedpkg.core.convert"][4] == 2
    assert "typedpkg.core._private" not in rows
    assert rows["json.dumps"][6] == "typeshed" and rows["json.dumps"][2].startswith("def dumps(")
    assert result["interface"]["built"] == ["python:json", "typedpkg"]


def test_where_and_packs_show_the_signature(tmp_path):
    site = tmp_path / "site-packages"
    install(site, "typedpkg", "1.0", TYPED, typed=True)
    root = tmp_path / "ws"
    root.mkdir()
    (root / "app.py").write_text(APP)
    index(root, sys_path=(str(site),))
    answer = where(root, "app.main")
    calls = {c["name"]: c for c in answer["callsInstalled"]}
    reader = calls["typedpkg.core.open_reader"]
    assert reader["signature"] == "def open_reader(path: str) -> Reader"
    assert reader["declared"] == "from typedpkg's own typed sources (py.typed)"
    text = as_text("where", answer)
    assert "def open_reader(path: str) -> Reader" in text
    direct = where(root, "typedpkg.core.open_reader")
    assert direct["installed"]["signature"] == "def open_reader(path: str) -> Reader"
    assert direct["installed"]["doc"] == "Open a reader on a path."
    builder = ContextBuilder(root / answers.INDEX, root)
    pack = builder.pack("app.main", 10 ** 6)
    item = next(i for i in pack.items if i.role == "external_callee" and i.symbol == "typedpkg.core.open_reader")
    assert item.text == "def open_reader(path: str) -> Reader\n    \"\"\"Open a reader on a path.\"\"\""
    assert item.file == "typedpkg/core.py"
    builder.close()


def test_stubs_are_preferred_and_an_undeclared_package_says_so(tmp_path):
    plain = {"plainpkg/__init__.py": "def make(size):\n    return size\n"}
    stubs = {"plainpkg-stubs/__init__.pyi": "def make(size: int) -> int: ...\n"}
    bare = {"barepkg/__init__.py": "def thing(x):\n    return x\n"}
    listed = {"listedpkg/__init__.py": "__all__ = ['shown']\n\n\ndef shown(a, b=2):\n    return a\n\n\ndef hidden():\n    return 1\n"}
    app = ("import plainpkg\nimport barepkg\nimport listedpkg\n\n\ndef main():\n    plainpkg.make(1)\n    barepkg.thing(2)\n"
           "    listedpkg.shown(3)\n")
    _root, _site, store, _indexer, _result = setup(tmp_path, {"app.py": app}, {
        "plainpkg": ("3.0", plain, False), "types-plainpkg": ("3.0.1", stubs, False),
        "barepkg": ("0.1", bare, False), "listedpkg": ("0.2", listed, False)})
    rows = {r[0]: r[1:] for r in store.db.execute("SELECT symbol, signature, source, source_dist FROM interface")}
    assert rows["plainpkg.make"] == ("def make(size: int) -> int", "stubs", "types-plainpkg 3.0.1")
    assert rows["listedpkg.shown"][:2] == ("def shown(a, b=2)", "__all__")
    assert "listedpkg.hidden" not in rows
    assert not any(symbol.startswith("barepkg") for symbol in rows)
    keys = {r[0]: r[1] for r in store.db.execute("SELECT unit, source FROM interface_keys")}
    assert keys["barepkg"] == "none"


def test_the_interface_is_cached_by_version_and_hash(tmp_path):
    root, site, store, indexer, _result = setup(tmp_path)
    (root / "app.py").write_text(APP + "\n\ndef more():\n    return typedpkg.open_reader('q')\n")
    again = indexer.sync_saved(["app.py"])
    assert "typedpkg" in again["interface"]["cached"] and "typedpkg" not in again["interface"]["built"]
    install(site, "typedpkg", "1.1", TYPED, typed=True)
    upgraded = indexer.sync_saved([])
    assert "typedpkg" in upgraded["interface"]["built"]
    assert {r[0] for r in store.db.execute("SELECT DISTINCT version FROM interface WHERE dist = 'typedpkg'")} == {"1.1"}


def test_a_docstring_of_only_whitespace_gives_no_doc():
    """A package can carry a docstring that is only whitespace; the interface reads it as no doc and does not crash."""
    import ast
    from contextcloud.interface import _doc
    node = ast.parse('def f():\n    """   \n\n    """\n').body[0]
    assert _doc(node) is None
