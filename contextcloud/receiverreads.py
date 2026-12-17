"""The attributes and getters a call's receiver is read through.

`attributewrites` holds a call `self.pet.label()` and `self.get_object().label()`. This module gives it the chain: for the
callee text of a call in a method, each attribute or getter it reads (`reads_of`), through the first parameter of the method
(a closure counts), through a name the method binds only to such a read (`pet = self.pet`), or through any other name.
"""
from __future__ import annotations

import ast
import re
from typing import List, NamedTuple, Optional

LINK = re.compile(r"\.([A-Za-z_]\w*)(\(\))?")
ROOT = re.compile(r"[A-Za-z_]\w*")


class Read(NamedTuple):
    """One step of a receiver's chain: an attribute or a getter (a method called, or a property read) of an object of the class
    `cls` (None when the class of the object is not known) called `name`."""
    kind: str                 # "attribute" or "getter"
    cls: Optional[str]
    name: str
    last: bool = False        # the step just before the method the call runs, whose value is an object of that method's class


def bindings_of(function: ast.AST, name: str) -> int:
    """How many times a function binds a name, by any form `local_names` reads."""
    count = 0
    for node in ast.walk(function):
        if isinstance(node, ast.arg) and node.arg == name:
            count += 1
        elif isinstance(node, ast.Name) and node.id == name and isinstance(node.ctx, (ast.Store, ast.Del)):
            count += 1
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            count += sum((alias.asname or alias.name).split(".")[0] == name for alias in node.names)
        elif isinstance(node, ast.ExceptHandler) and node.name == name:
            count += 1
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node is not function \
                and node.name == name:
            count += 1
        elif isinstance(node, (ast.Global, ast.Nonlocal)) and name in node.names:
            count += 1
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name == name:
            count += 1
        elif isinstance(node, ast.MatchMapping) and node.rest == name:
            count += 1
    return count


def function_node(context, symbol: str) -> Optional[ast.AST]:
    """The syntax tree of a function or method given by its symbol (`pkg.mod.Class.method`, or a function nested in it), None
    when the class or a name along the way is not found."""
    parts = symbol.split(".")
    for end in range(len(parts) - 1, 0, -1):
        owner = ".".join(parts[:end])
        if owner not in context.classes:
            continue
        located = context.outside.class_def(owner)
        if located is None:
            return None
        node: ast.AST = located[2]
        for name in parts[end:]:
            body = [n for n in getattr(node, "body", ()) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and n.name == name]
            if not body:
                return None
            node = body[-1]
        return node
    return None


def chain(callee: str) -> Optional[tuple]:
    """(root name, [(link, called)...]) of a callee text such as `self.box.pet.label` or `self.get_object().label`; the last
    link is the method called and is left out. None when the text is not a plain chain."""
    root = ROOT.match(callee)
    if not root:
        return None
    links, at = [], root.end()
    while at < len(callee):
        found = LINK.match(callee, at)
        if not found:
            return None
        links.append((found.group(1), bool(found.group(2))))
        at = found.end()
    return (root.group(0), links[:-1]) if links and not links[-1][1] else None


def reads_of(context, callee: str, subject: str, binds_method) -> List[Read]:
    """The steps of the chain a callee text reads through the first parameter of the method it is in (read through the nearest
    enclosing method, so a closure counts), or through a name that the method binds only to such a step (`pet = self.pet`), or
    through any other name (the class not known). `binds_method(cls, name)` says whether the class or one of its bases binds the
    name as a method (a property is one), in which case the step is read as a getter and as an attribute."""
    parsed = chain(callee)
    if parsed is None:
        return []
    root, links = parsed
    reads: List[Read] = []
    method, cls = _enclosing_method(context, subject, root)
    if cls is None:
        alias = _alias_of(context, subject, root, links)
        if alias is not None:
            return alias(binds_method)
    for position, (name, called) in enumerate(links):
        known = cls if position == 0 else None
        last = position == len(links) - 1
        if called or (known is not None and binds_method(known, name)):
            reads.append(Read("getter", known, name, last))
        if not called:
            reads.append(Read("attribute", known, name, last))
    return reads


def _enclosing_method(context, subject: str, root: str):
    """(method symbol, class symbol) of the nearest method around `subject` whose first parameter is `root`."""
    parts = subject.split(".")
    for end in range(len(parts), 1, -1):
        function = ".".join(parts[:end])
        owner = function.rsplit(".", 1)[0]
        if owner in context.classes and context.first_parameter(function) == root:
            return function, owner
    return None, None


def _alias_of(context, subject: str, root: str, links):
    """A function giving the reads of `pet.label()` when `pet` is bound in the method only by `pet = self.pet` or
    `pet = self.get_object()`: the steps of the right sides, all the same. None when it is not that shape."""
    if links:
        return None
    parts = subject.split(".")
    for end in range(len(parts), 1, -1):
        function = ".".join(parts[:end])
        owner = function.rsplit(".", 1)[0]
        node = function_node(context, function) if owner in context.classes else None
        first = context.first_parameter(function)
        if node is None or first is None:
            continue
        total = bindings_of(node, root)
        sources = []
        for statement in ast.walk(node):
            if isinstance(statement, ast.Assign) and any(isinstance(t, ast.Name) and t.id == root for t in statement.targets):
                sources.append(statement.value)
        if not sources:
            return None
        if len(sources) != total:
            return lambda binds_method, owner=owner: [Read("mixed", owner, root, True)]
        steps = set()
        for value in sources:
            called = isinstance(value, ast.Call) and not value.args and not value.keywords
            target = value.func if called else value
            if not (isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == first):
                return None
            steps.add((target.attr, called))
        if len(steps) != 1:
            return None
        name, called = next(iter(steps))

        def reads(binds_method, owner=owner, name=name, called=called):
            found = []
            if called or binds_method(owner, name):
                found.append(Read("getter", owner, name, True))
            if not called:
                found.append(Read("attribute", owner, name, True))
            return found
        return reads
    return None
