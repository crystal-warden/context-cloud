"""Resolving the same text twice in one process must give identical facts. Jedi keeps the values a name may hold in a frozenset of objects hashed by
identity, visits them in the order of their memory addresses, and its recursion guards and in-progress caches make the
answer depend on that order (semantic.py, `_InOrder`).

Expected: a `ValueSet` iterates its values in the order they were given, through unions and intersections, whatever
their addresses; and CPython 3.14's `typing.py`, alone in a workspace, gets the same facts in three resolutions in one
process (the case the scaling test found: the writes through `nm_tpl` in `NamedTupleMeta.__new__`).
"""
import json
import shutil
import typing
from pathlib import Path

from jedi.inference.base_value import ValueSet

import contextcloud.semantic  # noqa: F401  (orders Jedi's value sets)
from contextcloud.indexer import Indexer
from contextcloud.store import Store


class Value:
    def __init__(self, n):
        self.n = n

    def __repr__(self):
        return f"V{self.n}"


def test_a_value_set_keeps_the_order_its_values_came_in():
    values = [Value(n) for n in range(40)]
    forward, backward = values[:20], list(reversed(values[20:]))
    assert list(ValueSet(forward)) == forward
    assert list(ValueSet(forward + forward)) == forward
    assert list(ValueSet(forward) | ValueSet(backward)) == forward + backward
    assert list(ValueSet.from_sets([ValueSet(backward), forward])) == backward + forward
    assert list(ValueSet(forward) & ValueSet(list(reversed(forward[:5])))) == forward[:5]
    assert list(ValueSet(forward).filter(lambda v: v.n % 2)) == [v for v in forward if v.n % 2]
    assert ValueSet(forward) == ValueSet(list(reversed(forward)))       # equal as sets, whatever the order
    assert hash(ValueSet(forward)) == hash(ValueSet(list(reversed(forward))))


def test_typing_resolved_three_times_gets_the_same_facts(tmp_path):
    source = Path(typing.__file__)
    root = tmp_path / "ws"
    root.mkdir()
    shutil.copyfile(source, root / source.name)
    store = Store(tmp_path / "index.sqlite")
    try:
        indexer = Indexer(root, store)
        text = (root / source.name).read_text()
        ordered = []
        for _ in range(3):
            facts = indexer.facts_and_reaches(source.name, text, "saved")
            ordered.append([json.dumps(edge, sort_keys=True, default=str) for edge in facts[3]])
    finally:
        store.close()
    assert ordered[0] == ordered[1] == ordered[2]


def test_goto_names_come_in_the_order_of_where_they_are_defined(tmp_path):
    """`Script.goto` passes its names through a set of names hashed with their inference state; the resolver orders them
    by where they are defined, the same in every resolution."""
    from contextcloud.semantic import Resolver
    root = tmp_path / "ws"
    root.mkdir()
    text = "import os\n\nif os.environ:\n    def f():\n        return 1\nelse:\n    def f():\n        return 2\n\nf()\n"
    (root / "m.py").write_text(text)
    orders = set()
    for _ in range(5):
        names = Resolver(root, root / "m.py", text).goto(10, 0, follow_imports=True)
        orders.add(tuple((name.line, name.column) for name in names))
    assert orders == {((4, 8), (7, 8))}
