"""A `typing.overload` group is one definition, not a rebinding. The dependency study found `click.decorators.command`, written
three times as `@overload` and once as the implementation, read as `rebound`, so every correct call to it was unknown.

Expected facts, written before the code: `area(2)` in `shapes.use` is `shapes.area`, semantic, with no note; in
`late.py`, where `f` is an overload group and then rebound to `str`, `f(1)` is unknown with a `rebound` note; a stub-style
group with no implementation (`only_stubs`) is one definition too.
"""
from contextcloud.indexer import Indexer
from contextcloud.store import Store

SHAPES = '''from typing import overload


@overload
def area(x: int) -> int: ...
@overload
def area(x: float) -> float: ...
def area(x):
    return x * x


@overload
def only_stubs(x: int) -> int: ...
@overload
def only_stubs(x: str) -> str: ...


def use():
    return area(2), only_stubs(1)
'''
LATE = '''import typing


@typing.overload
def f(x: int) -> int: ...
def f(x):
    return x


f = str


def use():
    return f(1)
'''


def test_an_overload_group_is_one_definition(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    (root / "shapes.py").write_text(SHAPES)
    (root / "late.py").write_text(LATE)
    store = Store(tmp_path / "index.sqlite")
    Indexer(root, store).index_all()
    rows = {(file, name): (target, resolution, note) for file, name, target, resolution, note in store.db.execute(
        "SELECT file, name, target, resolution, note FROM edges WHERE tier = 'saved' AND kind = 'calls' AND subject LIKE '%.use'")}
    assert rows[("shapes.py", "area")] == ("shapes.area", "semantic", None)
    assert rows[("shapes.py", "only_stubs")][2] is None          # no certification rule fired on it
    target, resolution, note = rows[("late.py", "f")]
    assert resolution == "unknown" and note.startswith("rebound:")
