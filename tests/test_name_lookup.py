"""The name at a position, by binary search.

`contextcloud.semantic` replaces parso's `PythonMixin.get_name_of_position`, which Jedi calls for every position it is
asked about, by a lookup through parso's `get_leaf_for_position`. The replacement must answer exactly as parso's walk
does, or a site resolves to a different name. These tests parse real files (modules of the standard library and of
Context Cloud itself, long and short) and ask both lookups at every position a name covers, its start, every column
inside it and its end, and at the positions just before and after it, and in a short file at every position of every
line; the two must return the same leaf object, or both `None`.
"""
import os
import sysconfig
from pathlib import Path

import parso
import pytest

from contextcloud import semantic

STDLIB = Path(sysconfig.get_paths()["stdlib"])
OWN = Path(semantic.__file__).parent
FILES = [STDLIB / "typing.py", STDLIB / "_pydecimal.py", STDLIB / "argparse.py", STDLIB / "dataclasses.py",
         STDLIB / "json" / "decoder.py", OWN / "store.py", OWN / "indexer.py"]


def _names(node):
    for child in getattr(node, "children", ()):
        if child.type == "name":
            yield child
        else:
            yield from _names(child)


def _same(module, position):
    ours = module.get_name_of_position(position)
    theirs = semantic.PARSO_NAME_OF_POSITION(module, position)
    assert ours is theirs, f"{position}: {ours!r} != {theirs!r}"


def test_the_lookup_is_installed():
    from parso.python import tree
    assert semantic.PARSO_NAME_OF_POSITION is not None
    assert tree.PythonMixin.get_name_of_position is semantic._name_of_position


@pytest.mark.parametrize("path", [p for p in FILES if p.exists()], ids=lambda p: p.name)
def test_every_name_position_finds_the_same_name(path):
    module = parso.parse(path.read_text(encoding="utf-8"))
    names = list(_names(module))
    assert len(names) > 100
    # parso's walk costs the code before the position, so a long file is checked at a sample of its names (every one
    # of the first 400 and an even spread of the rest), which still covers its whole length.
    step = max(1, (len(names) - 400) // 1500)
    for name in names[:400] + names[400::step]:
        (line, start), (end_line, end) = name.start_pos, name.end_pos
        assert line == end_line
        for column in range(start - 1, end + 2):
            _same(module, (line, column))


def test_every_position_of_a_short_file_finds_the_same_name():
    source = (OWN / "workspace.py").read_text(encoding="utf-8")
    module = parso.parse(source)
    lines = source.splitlines()
    for line in range(0, len(lines) + 3):
        width = len(lines[line - 1]) if 1 <= line <= len(lines) else 3
        for column in range(-1, width + 3):
            _same(module, (line, column))


def test_names_against_operators_and_errors():
    # `a.b(c)[d]` puts each name against an operator on both sides, and broken code gives parso's error nodes and
    # leaves, which the lookup must pass over as the walk does.
    for source in ["a.b(c)[d]\nx=y+z\n", "def f(:\n    return g.h(\n", "class C(\n  x = (y\n", "", "\n\n", "a"]:
        module = parso.parse(source)
        lines = source.splitlines() or [""]
        for line in range(0, len(lines) + 2):
            for column in range(-1, 12):
                _same(module, (line, column))
