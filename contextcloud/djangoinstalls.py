"""The attributes Django writes onto a model class while it builds it, for the `overridable` rule (overrides.py).

A model's methods are not only what its class bodies define. As each class is made Django writes attributes over a
same-named method of the class or of one it inherits:

* a field with `choices` writes `get_<field>_display` (not when the concrete class defines it in its own body, which this
  does not separate, so it is held either way),
* a date field that may not be null writes `get_next_by_<field>` and `get_previous_by_<field>`; every call bound to a
  name in a class body is taken as a field that may, since a field of the program's own may subclass one,
* a relation writes its reverse accessor onto the model it points at, named by `related_name`, else `<model>_set` (a
  one to one relation, `<model>`), and `related_name="+"` writes none,
* `ModelBase._prepare` writes `get_absolute_url` for the models named in `ABSOLUTE_URL_OVERRIDES`.

So a method of one of those names on a model may not be the method that runs, and a call that relies on it is held:
`Overrides.runs` answers `INSTALLED` for a class that has the name written. The names of a class are those of its own
fields and of the fields of the models above it (an abstract base's fields are copied to each concrete model), and of
every relation of the repository that points at it. A relation whose target is not a class the repository names, or a
`related_name` that is not a literal, may write onto any model, or any name, and is held as such.
"""
from __future__ import annotations

import re
from typing import Dict, FrozenSet, Set

INSTALLED = "Django installs "
ANY = "*"
RELATION = re.compile(r"(Key|Many|OneTo|Related|Relation)")
NO_ACCESSOR = "+"


def is_model(overrides, cls: str) -> bool:
    """Whether `cls` has Django's `Model` among the classes above it."""
    return overrides._memo("model", cls, lambda: any(
        above.split(".", 1)[0] == "django" and above.rsplit(".", 1)[-1] == "Model"
        for above in {cls} | overrides.ancestors(cls)))


def installed(overrides, cls: str) -> FrozenSet[str]:
    """The names Django may write onto `cls` (`ANY` among them when any name may be)."""
    facts = overrides.facts
    if facts is None or not (facts.fields or facts.overrides_url):
        return frozenset()
    return overrides._memo("installed", cls, lambda: _installed(overrides, cls))


def writes(overrides, cls: str, name: str) -> bool:
    found = installed(overrides, cls)
    return bool(found) and (ANY in found or name in found)


def reason(overrides, cls: str, name: str) -> str:
    return f"Django installs {name} on {cls}, over whatever method of that name it has or inherits"


def _installed(overrides, cls: str) -> FrozenSet[str]:
    if not is_model(overrides, cls):
        return frozenset()
    facts = overrides.facts
    found: Set[str] = set()
    for model in [cls, *sorted(a for a in overrides.ancestors(cls) if a in overrides.classes)]:
        for attribute, _callee, choices, _related, _target in facts.fields.get(model, ()):
            found |= {f"get_next_by_{attribute}", f"get_previous_by_{attribute}"}
            if choices:
                found.add(f"get_{attribute}_display")
    if facts.overrides_url:
        found.add("get_absolute_url")
    aimed, everywhere = _relations(overrides)
    found |= aimed.get(cls.rsplit(".", 1)[-1], set()) | everywhere
    return frozenset({ANY}) if ANY in found else frozenset(found)


def _relations(overrides):
    """(the names written by relations, by the short name of the model each points at, the names written onto any model)."""
    return overrides._memo("relations", None, lambda: _all_relations(overrides))


def _all_relations(overrides):
    facts = overrides.facts
    known = {c.rsplit(".", 1)[-1] for c in overrides.classes}
    aimed: Dict[str, Set[str]] = {}
    everywhere: Set[str] = set()
    for declaring in sorted(facts.fields):
        if not is_model(overrides, declaring):
            continue
        for attribute, callee, _choices, related, target in facts.fields[declaring]:
            if not RELATION.search(callee.rsplit(".", 1)[-1]):
                continue
            names = _accessor_names(overrides, declaring, callee, related)
            if not names:
                continue
            short = target.partition(":")[2].rsplit(".", 1)[-1] if target[:4] in ("name", "str:") else ""
            if short == "self":
                shorts = {c.rsplit(".", 1)[-1] for c in [declaring, *overrides.descendants(declaring)]}
            elif short in known:
                shorts = {short}
            else:
                everywhere |= names           # a setting, a call, a class the repository does not hold, an alias
                continue
            for each in shorts:
                aimed.setdefault(each, set()).update(names)
    return aimed, everywhere


def _accessor_names(overrides, declaring: str, callee: str, related: str) -> Set[str]:
    if related.startswith("lit:"):
        literal = related[4:]
        if literal.endswith(NO_ACCESSOR):
            return set()
        return {ANY} if "%" in literal else {literal}
    if related:
        return {ANY}
    names: Set[str] = set()
    last = callee.rsplit(".", 1)[-1]
    for model in [declaring, *sorted(overrides.descendants(declaring))]:
        lowered = model.rsplit(".", 1)[-1].lower()
        if "OneTo" not in last:
            names.add(f"{lowered}_set")
        if "OneTo" in last or not re.search(r"(Key|Many)", last):
            names.add(lowered)
    return names
