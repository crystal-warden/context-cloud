"""The names in a settings module that run code binding names at run time when they are called, so a call at module level counts as
the merge at the statement that makes it.

`settingsinherit.py` finds the statements that bind names at run time (`exec`, a write to `globals()`, `include` of
`split_settings`). A merge inside a function is not run where the function is defined, it is run at each call, so the merge belongs
at the later module level statement that calls it. This module finds those names and follows them.

1. A function or method that holds a merge anywhere in its body, nested definitions included, is one. A method is told apart
   from a function only by its name, because the receiver of `Loader.load()`, `Loader().load()` or `loader.load()` is not
   typed here, so an attribute of that name is the call. This only adds merges, never removes one.
2. A function or method that names one of those, as a call or as a value, is one too, until no name is added (transitively).
3. A class is one when a dunder method of its own (`__init__`, `__call__`, `__enter__` and the rest) is one, since naming the class
   builds or enters it.
4. A module level assignment of a plain name whose value holds a merge or names one of these makes the name one as well
   (`loader = make_loader()`, `run = lambda: globals().update(...)`, `alias = load`). The statement itself is a merge, and a later
   call of the name is another. Any other statement that binds names (a loop, a `with`, a conditional) is a merge where it stands and
   binds nothing that is followed.

Anything not followable is left as `settingsinherit.merges_in` always read it. A merge in a function body is also placed at the
statement that defines a class, and a call through `getattr`, a dictionary or a name that is bound twice is a merge only where its
own statement holds one.
"""
from __future__ import annotations

import ast
from typing import Callable, Dict, List, Set, Tuple

FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _is_dunder(name: str) -> bool:
    return name.startswith("__") and name.endswith("__")


def _names_used(node: ast.AST) -> Set[str]:
    """The names a body reads, which are each name loaded and each attribute named."""
    used: Set[str] = set()
    for inner in ast.walk(node):
        if isinstance(inner, ast.Name) and isinstance(inner.ctx, ast.Load):
            used.add(inner.id)
        elif isinstance(inner, ast.Attribute):
            used.add(inner.attr)
    return used


def _plain_assignment(statement: ast.stmt):
    """(the names, the value) of a module level assignment that binds plain names, None for any other statement."""
    if isinstance(statement, ast.Assign) and all(isinstance(target, ast.Name) for target in statement.targets):
        return [target.id for target in statement.targets], statement.value
    if isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name) and statement.value is not None:
        return [statement.target.id], statement.value
    return None


def merging_names(body: List[ast.stmt], holds_merge: Callable[[ast.AST], bool]) -> Tuple[Set[str], Set[str]]:
    """(every name that runs a merge when it is called or named at module level, the names among them that are methods).
    `holds_merge(node)` says whether running anything inside `node` binds names at run time."""
    definitions: Dict[str, List[ast.AST]] = {}
    methods: Set[str] = set()
    classes: List[ast.ClassDef] = []
    for statement in body:
        for node in ast.walk(statement):
            if isinstance(node, ast.ClassDef):
                classes.append(node)
                methods |= {inner.name for inner in node.body if isinstance(inner, FUNCTIONS) and not _is_dunder(inner.name)}
            if isinstance(node, FUNCTIONS) and not _is_dunder(node.name):
                definitions.setdefault(node.name, []).append(node)
    holding = {name for name, nodes in definitions.items() if any(holds_merge(node) for node in nodes)}
    uses = {name: set().union(*(_names_used(node) for node in nodes)) for name, nodes in definitions.items()}
    # each assignment and each dunder method with whether it holds a merge itself and the names it reads, worked out once
    assignments = [(names, holds_merge(value), _names_used(value)) for names, value in
                   (found for found in map(_plain_assignment, body) if found is not None)]
    class_methods = [(node.name, [(holds_merge(inner), _names_used(inner)) for inner in node.body
                                  if isinstance(inner, FUNCTIONS) and _is_dunder(inner.name)]) for node in classes]
    merging = set(holding)
    grew = True
    while grew:
        grew = False
        for name, used in uses.items():
            if name not in merging and used & merging:
                merging.add(name)
                grew = True
        for name, methods_of in class_methods:
            if name not in merging and any(holds or used & merging for holds, used in methods_of):
                merging.add(name)
                grew = True
        for names, holds, used in assignments:
            if not set(names) <= merging and (holds or used & merging):
                merging |= set(names)
                grew = True
    return merging, merging & methods


def call_sites(statement: ast.stmt, merging: Set[str], methods: Set[str]) -> List[Tuple[ast.AST, str]]:
    """The names inside a module level statement that run a merge when the statement runs, each with the text that names it."""
    found: List[Tuple[ast.AST, str]] = []
    for node in ast.walk(statement):
        if isinstance(node, ast.Name) and node.id in merging and isinstance(node.ctx, ast.Load):
            found.append((node, f"{node.id}(...)"))
        elif isinstance(node, ast.Attribute) and node.attr in methods:
            found.append((node, f"{node.attr}(...)"))
    return found
