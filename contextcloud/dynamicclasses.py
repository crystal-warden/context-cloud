"""Classes made at run time by `type(name, bases, namespace)`, for the `overridable` rule (overrides.py).

The walk over the method resolution order reads class statements, so a class made by a call was not in it: an object of
one is below its bases, and its namespace may bind any name, yet `self.m()` in a base was certain on the base's `m`. The
indexer records each such call with its bases as written (classfacts.py, `dynamic_class` rows). A made class may be below
`owner` when one of its bases is `owner` or below it, or is not shown to be anything else, and then a call that relies on
no definition below `owner` is held. Its namespace is not read, so any name is taken as bound by it.
"""
from __future__ import annotations

from typing import Optional

from contextcloud.classfacts import UNREADABLE


def reason(overrides, name: str, owner: str) -> Optional[str]:
    """Why a class made at run time may be below `owner` and run another definition of `name`, or None."""
    facts = overrides.facts
    if facts is None or not facts.dynamic:
        return None
    return overrides._memo("dynamic", (name, owner), lambda: _first_below(overrides, name, owner))


def _first_below(overrides, name: str, owner: str) -> Optional[str]:
    """A made class runs another `name` when its namespace may bind it, or when it has more than one base, whose order may
    place another class's before `owner`'s. With one base and a namespace that does not bind `name` it runs what the base
    does, and the base is a class the rest of the walk reads (or one it holds because its bases are not known)."""
    for file, line, col, scope, bases, names in overrides.facts.dynamic:
        if names is not None and name not in names and len(bases) == 1:
            continue
        for text in bases:
            why = _may_be_below(overrides, file, scope, text, owner)
            if why:
                return f"a class made by type() at {file}:{line} {why}, so it may run its own {name}"
    return None


def _may_be_below(overrides, file: str, scope: str, text: str, owner: str) -> Optional[str]:
    if owner == "builtins.object":
        return "is below object"
    if text == UNREADABLE:
        return "has bases that are not shown"
    kind, found = overrides.reader.resolve(overrides.module_of.get(file), scope, text)
    if kind == "class":
        return f"has {found} as a base" if owner == found or owner in overrides.ancestors(found) else None
    if kind == "many":
        hit = next((c for c in found if owner == c or owner in overrides.ancestors(c)), None)
        return f"has {hit} as a base" if hit else None
    if kind == "outside":
        if owner in overrides.classes:
            return None
        outside = overrides.reader.outside_name(overrides.module_of.get(file), scope, text)
        env = overrides.env
        if outside is None or env is None or not (env.knows(outside) or outside.startswith("builtins.")):
            return f"has a base {text} outside the repository that is not read"
        return f"has {outside} as a base" if owner == outside or owner in env.ancestors(outside) else None
    return f"has the base {text}, which is not a class the repository names"
