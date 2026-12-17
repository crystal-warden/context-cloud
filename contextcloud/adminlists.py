"""The lists a `ModelAdmin` class sets (`list_display`, `actions`, `readonly_fields`, `list_filter`), read through its workspace bases.

Django looks the attribute up along the class's method resolution order, so the list a registered admin uses is the one the
first class of its order that binds the name gives, which is often a base the workspace shares between admins. This module
reads that list from source and never evaluates anything. A value is read only when it is

- a list or tuple literal, with no starred item;
- a sum of two values that are read (`("name",) + ("owner",)`), or
- the list of a workspace class named by attribute (`BaseAdmin.list_display + ("extra",)`), read the same way along that
  class's own order.

Anything else (a name, a call, a comprehension, a conditional, a name bound twice in a body) is not read. `ListReading.problem`
then says why, the items are empty, and the caller records the class and the attribute as unread. A list that no workspace class
sets is Django's own default and has no workspace item, so it reads as empty with no problem.
"""
from __future__ import annotations

import ast
from typing import List, NamedTuple, Optional, Tuple

from contextcloud import djangoruntime
from contextcloud.entryreading import Reading

READ_DEPTH = 6


class Listed(NamedTuple):
    """One item of a list: its expression, the module it is written in and the workspace class whose body holds it."""
    expr: ast.expr
    module: str
    owner: str


class ListReading(NamedTuple):
    items: List[Listed]
    problem: Optional[str]


def read_list(reading: Reading, cls: str, attribute: str, depth: int = 0) -> ListReading:
    """The items of the list that `attribute` of `cls` holds, through the workspace classes of its order."""
    if depth > READ_DEPTH:
        return ListReading([], f"{attribute} of {cls} reads a chain of bases that is too deep")
    line = reading.chain(cls)
    if line is None:
        return ListReading([], f"the bases of {cls} are not all read")
    for owner in line:
        if owner not in reading.context.classes:
            # Django's own class gives its default, and any other class outside the workspace gives a value that is not read.
            state = djangoruntime.binding_of(reading.context, owner, attribute)
            if state in ("method", "other"):
                return ListReading([], None if owner.startswith("django.") else f"{owner} sets {attribute} and is not in the workspace")
            continue
        located = reading.outside.class_def(owner)
        if located is None:
            return ListReading([], f"the class {owner} is not read")
        module, _name, node = located
        bound = reading.outside.bindings(module, attribute, cls=node)
        if not bound:
            continue
        value = _assigned_value(bound)
        if value is None:
            return ListReading([], f"{attribute} of {owner} is bound more than once or not by one assignment")
        return _evaluate(reading, value, module, owner, attribute, depth)
    return ListReading([], None)


def _assigned_value(bound: list) -> Optional[ast.expr]:
    if len(bound) == 1 and bound[0][0] == "assign" and isinstance(bound[0][1], (ast.Assign, ast.AnnAssign)):
        return bound[0][1].value
    return None


def _evaluate(reading: Reading, expr: ast.expr, module: str, owner: str, attribute: str, depth: int) -> ListReading:
    if isinstance(expr, (ast.List, ast.Tuple)):
        if any(isinstance(item, ast.Starred) for item in expr.elts):
            return ListReading([], f"{attribute} of {owner} holds a starred item")
        return ListReading([Listed(item, module, owner) for item in expr.elts], None)
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
        left = _evaluate(reading, expr.left, module, owner, attribute, depth)
        right = _evaluate(reading, expr.right, module, owner, attribute, depth)
        if left.problem or right.problem:
            return ListReading([], left.problem or right.problem)
        return ListReading(left.items + right.items, None)
    if isinstance(expr, ast.Attribute):
        base = reading.symbol(module, expr.value, ("class",))
        if base is not None:
            return read_list(reading, base, expr.attr, depth + 1)
    return ListReading([], f"{attribute} of {owner} is not a literal list or tuple, a sum of them, or a workspace class's list")


def strings_of(items: List[Listed]) -> List[Tuple[str, Listed]]:
    """(text, item) for each item that is a string literal."""
    return [(item.expr.value, item) for item in items if isinstance(item.expr, ast.Constant) and isinstance(item.expr.value, str)]
