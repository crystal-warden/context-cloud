"""Whether a queryset class keeps the model it was made for, so every instance it hands out is of that model's class.

A manager that builds its queryset from a queryset class (`def get_queryset(self): return TicketQuerySet(self.model,
using=self._db)`, `Manager.from_queryset(TicketQuerySet)()` or `TicketQuerySet.as_manager()`) gives a queryset of that class. Its
rows become instances through `ModelIterable` in `django/db/models/query.py`, which reads `queryset.model`, and `queryset.model`
is the argument `__init__` was given, copied by `_clone` into every queryset a step returns. The instance a call returns is
`self.model(...)` in `create`, an element of `list(self)` in `get`, `first`, `last`, `earliest`, `latest` and `__getitem__`
(all through `__iter__` and `_fetch_all`), and an element of `iterator()`. `values` and `values_list` switch `_iterable_class`
to a class that yields dictionaries or tuples, and `raw` returns a `RawQuerySet`, which no step of `QUERYSET_STEPS` reaches.

So a class keeps the model when no class of it before Django's `QuerySet`, and nothing else in the order, can change what the
methods above read or do. The class is proved when all of these hold.

1. Every base of the class, and of each of those, is a class found in the workspace or in an installed package until it reaches
   Django's `django.db.models.query.QuerySet`, which it does.
2. None of those classes is decorated or has a keyword (a metaclass), and no code writes an attribute to one of them from outside.
3. The body of each is made of function definitions, class definitions, plain assignments, docstrings and `pass`, and none binds a
   name that `QuerySet` itself binds, except the few that cannot build or change an instance (`PERMITTED`). The names `QuerySet`
   binds are read from its source in the environment, and `FLOOR` lists the ones that matter most, so a Django that is not
   found, or one that is older, still refuses them.
4. The model class keeps its own `from_db` and `__new__`, which `signalmanagers.proven` checks.

A name the class adds (`kg`, `with_open_status`) is not a step the reader follows, so a call of it ends the chain and is not
settled. An override of `filter`, `all`, `count` and the like is refused unless it is in `PERMITTED`, since a step the class
replaces may return anything.
"""
from __future__ import annotations

import ast
from typing import Dict, FrozenSet, List, Optional

from contextcloud import unwrap
from contextcloud.entryreading import Reading

QUERYSET = unwrap.QUERYSET
# `django.db.models` re-exports `QuerySet` from `django.db.models.query`, and its star imports hide the home, so either spelling is Django's.
QUERYSET_ROOTS = frozenset((QUERYSET, "django.db.models.QuerySet"))
# Methods that return a number, a boolean or a plain value and are called by nothing that builds an instance, so overriding one
# cannot change an instance or the model. Each also has an `a` form.
PERMITTED = frozenset(("count", "aggregate", "exists", "contains", "explain", "update"))
PERMITTED_NAMES = PERMITTED | {"a" + name for name in PERMITTED}
# What a queryset class may not bind, whatever the Django in the environment says. It lists the attributes the model and the
# instances come from, the methods that make or return an instance or another queryset, and the hooks of attribute lookup and
# construction. The authority for the rest is the body of `QuerySet` in the environment (`_queryset_names`).
FLOOR = frozenset({
    "model", "query", "_query", "_db", "_hints", "_iterable_class", "_fields", "_result_cache", "_known_related_objects",
    "_prefetch_related_lookups", "_clone", "_chain", "_fetch_all", "_iterator", "iterator", "aiterator", "get", "first", "last",
    "earliest", "latest", "create", "get_or_create", "update_or_create", "bulk_create", "in_bulk", "raw", "values", "values_list",
    "_values", "__init__", "__new__", "__iter__", "__aiter__", "__len__", "__bool__", "__getitem__", "__getattr__",
    "__getattribute__", "__class__", "__init_subclass__", "__getstate__", "__setstate__", "__deepcopy__", "__reduce__",
    "__class_getitem__", "__and__", "__or__", "__xor__", "as_manager", "db", "_insert", "_batched_insert", "resolve_expression",
    *unwrap.QUERYSET_METHODS, *("a" + name for name in unwrap.QUERYSET_METHODS)}) - PERMITTED_NAMES


def _queryset_names(reading: Reading) -> Optional[FrozenSet[str]]:
    """The names the body of Django's `QuerySet` binds, from its source in the environment, None when it is not found."""
    cache: Dict[str, Optional[FrozenSet[str]]] = reading.__dict__.setdefault("queryset_body_names", {})
    if QUERYSET not in cache:
        located = reading.outside.class_def(QUERYSET)
        cache[QUERYSET] = None if located is None else frozenset(bound_names(located[2].body)) - PERMITTED_NAMES
    return cache[QUERYSET]


def bound_names(body: List[ast.stmt]) -> List[str]:
    """The names a class body binds. A statement this reader does not understand binds the name `*`, which no class may."""
    names: List[str] = []
    for statement in body:
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.append(statement.name)
        elif isinstance(statement, (ast.Assign, ast.AnnAssign)):
            targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
            names += [target.id if isinstance(target, ast.Name) else "*" for target in targets]
        elif isinstance(statement, ast.Pass) or (isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant)):
            continue
        else:
            names.append("*")
    return names


def keeps_model(reading: Reading, cls: str) -> bool:
    """Whether instances a queryset of the class `cls` hands out are of the class of the model it was made for."""
    cache: Dict[str, bool] = reading.__dict__.setdefault("queryset_classes_kept", {})
    if cls not in cache:
        cache[cls] = False                  # a cycle reads unproved
        cache[cls] = _keeps_model(reading, cls)
    return cache[cls]


def _keeps_model(reading: Reading, cls: str) -> bool:
    context = reading.context
    members = _members(reading, cls)
    refused = _queryset_names(reading)
    if members is None or refused is None:
        return False
    refused = refused | FLOOR
    for member in members:
        located = reading.outside.class_def(member)
        if located is None or located[2].decorator_list or located[2].keywords or context.decorators().get(member) \
                or context.is_written([member], None):
            return False
        if any(name == "*" or name in refused for name in bound_names(located[2].body)):
            return False
    return True


def _members(reading: Reading, cls: str) -> Optional[List[str]]:
    """The classes from `cls` up to, not including, Django's `QuerySet`, every base of each followed, or None when a base is not
    a class that is found, or when the order does not reach `QuerySet`. A subscripted base (`QuerySet["Ticket"]`) is its class."""
    found: List[str] = []
    reached = False
    pending = [cls]
    while pending:
        klass = pending.pop()
        located = reading.outside.class_def(klass)
        if located is None or len(found) > 40:
            return None
        symbol = f"{located[0]}.{located[1]}"
        if symbol in found:
            continue
        found.append(symbol)
        for base in located[2].bases:
            while isinstance(base, ast.Subscript):
                base = base.value
            dotted = reading.outside.dotted_name(located[0], base)
            if dotted in QUERYSET_ROOTS:
                reached = True
                continue
            parent = reading.class_key(dotted)
            if parent is None:
                return None
            pending.append(parent)
    return found if reached else None
