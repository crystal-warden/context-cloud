"""Plugins loaded from package metadata (D3 O6): which calls run an object `importlib.metadata` loaded, and from which group.

    for ep in entry_points(group="myapp.plugins"):
        handler = ep.load()
        handler()

No code names what `handler` is. The installed distributions declare it, in `entry_points.txt`; this module finds the
calls that go through a loaded entry point, with the group (and the entry point's name, when the code picks one) as
written. The indexer then offers the declared targets as heuristic candidates, never as semantic: the set is closed only
for this environment at this moment, and a `pip install` can add another.

What is followed, within one function (a module-level name is visible in the functions below it): a name bound to
`entry_points(group=...)` (or its `.select(...)`, `pkg_resources.iter_entry_points(...)`, `entry_points()["group"]`), a
loop or a comprehension over it, a subscript of it by entry point name, `.load()` on one entry point, and the calls through
what was loaded: `handler()`, `handler.method()`, `ep.load()()`, and loops over a list or dict of loaded objects. Plugins
registered in code (`@register`) are not metadata and are not read here.
"""
from __future__ import annotations

import ast
from contextcloud import pyparse
from dataclasses import dataclass
from typing import Dict, List, Optional, Set, Tuple

SOURCES = {"entry_points", "iter_entry_points"}


@dataclass
class PluginCall:
    line: int
    callee_text: Optional[str]     # as the syntax layer writes the call (`handler`, `plugin.ready`); None when chained
    group: Optional[str]           # None: not written as a literal
    name: Optional[str]            # the entry point's name, when the code picks one
    attribute: Optional[str]       # `ready` for `plugin.ready()`: the call is to the loaded object's attribute


Kind = Tuple[str, Optional[str], Optional[str], bool]       # (eps | ep | loaded | loaded_many, group, name, literal)


def _literal(node: Optional[ast.AST]) -> Tuple[Optional[str], bool]:
    if node is None:
        return None, True
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value, True
    return None, False


def _source(node: ast.Call, lines: Set[int]) -> Optional[Kind]:
    """`entry_points(group="g")` and its relatives, on a line where the index resolved such a call."""
    func = node.func
    name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None
    if name not in SOURCES or node.lineno not in lines:
        return None
    keywords = {k.arg: k.value for k in node.keywords if k.arg}
    if name == "iter_entry_points":
        group_node = node.args[0] if node.args else keywords.get("group")
        name_node = node.args[1] if len(node.args) > 1 else keywords.get("name")
    else:
        if not keywords and not node.args:
            return ("all", None, None, True)        # entry_points(): every group, picked by subscript or select
        group_node, name_node = keywords.get("group"), keywords.get("name")
    group, literal = _literal(group_node)
    if group_node is None:
        literal = False
    entry, name_literal = _literal(name_node)
    return ("eps", group, entry if name_literal else None, literal)


class _Scope:
    def __init__(self, lines: Set[int], names: Dict[str, Kind], out: List[PluginCall]) -> None:
        self.lines, self.names, self.out = lines, names, out

    def kind(self, node) -> Optional[Kind]:
        if isinstance(node, ast.Name):
            return self.names.get(node.id)
        if isinstance(node, ast.Call):
            source = _source(node, self.lines)
            if source:
                return source
            func = node.func
            if isinstance(func, ast.Attribute):
                inner = self.kind(func.value)
                if inner and func.attr == "select" and inner[0] in ("eps", "all"):
                    keywords = {k.arg: k.value for k in node.keywords if k.arg}
                    group, literal = _literal(keywords.get("group")) if "group" in keywords else (inner[1], inner[3])
                    if inner[0] == "all" and "group" not in keywords:
                        literal = False
                    entry, _ = _literal(keywords.get("name")) if "name" in keywords else (inner[2], True)
                    return ("eps", group, entry, literal)
                if inner and func.attr == "load" and inner[0] == "ep":
                    return ("loaded", *inner[1:])
            if isinstance(func, ast.Name) and func.id in ("list", "sorted", "tuple", "set") and node.args:
                inner = self.kind(node.args[0])
                return inner if inner and inner[0] in ("eps", "loaded_many") else None
            if isinstance(func, ast.Name) and func.id in ("next", "iter") and node.args:
                inner = self.kind(node.args[0])
                if inner and inner[0] == "eps":
                    return ("ep", *inner[1:]) if func.id == "next" else inner
            return None
        if isinstance(node, ast.Subscript):
            inner = self.kind(node.value)
            key, literal = _literal(node.slice)
            if inner and inner[0] == "all":
                return ("eps", key, None, literal)        # entry_points()["group"], the dict of Python 3.8 and 3.9
            if inner and inner[0] == "eps":
                return ("ep", inner[1], key if literal else inner[2], inner[3])
            if inner and inner[0] == "loaded_many":
                return ("loaded", *inner[1:])
            return None
        if isinstance(node, (ast.ListComp, ast.GeneratorExp, ast.SetComp, ast.DictComp)):
            inner = _Scope(self.lines, dict(self.names), self.out)
            for comp in node.generators:
                inner.bind(comp.target, inner.element(comp.iter))
            value = node.value if isinstance(node, ast.DictComp) else node.elt
            element = inner.kind(value)
            inner.calls(value)
            if element and element[0] == "loaded":
                return ("loaded_many", *element[1:])
            if element and element[0] == "ep":
                return ("eps", *element[1:])
            return None
        return None

    def element(self, node) -> Optional[Kind]:
        """The kind of one item of what a loop runs over."""
        inner = self.kind(node)
        if inner and inner[0] == "eps":
            return ("ep", *inner[1:])
        if inner and inner[0] == "loaded_many":
            return ("loaded", *inner[1:])
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ("values", "items"):
            many = self.kind(node.func.value)
            if many and many[0] == "loaded_many":
                return ("loaded", *many[1:]) if node.func.attr == "values" else ("pair", *many[1:])
        return None

    def bind(self, target, kind: Optional[Kind]) -> None:
        if isinstance(target, ast.Name):
            if kind:
                self.names[target.id] = kind
            else:
                self.names.pop(target.id, None)
        elif isinstance(target, ast.Tuple) and kind and kind[0] == "pair" and len(target.elts) == 2:
            self.bind(target.elts[1], ("loaded", *kind[1:]))

    def calls(self, node) -> None:
        """Every call in an expression that goes through a loaded entry point."""
        for sub in ast.walk(node):
            if not isinstance(sub, ast.Call):
                continue
            func = sub.func
            if isinstance(func, ast.Name) and self.names.get(func.id, ("",))[0] == "loaded":
                kind = self.names[func.id]
                self.out.append(PluginCall(sub.lineno, func.id, kind[1] if kind[3] else None, kind[2], None))
            elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and \
                    self.names.get(func.value.id, ("",))[0] == "loaded":
                kind = self.names[func.value.id]
                self.out.append(PluginCall(sub.lineno, f"{func.value.id}.{func.attr}", kind[1] if kind[3] else None,
                                           kind[2], func.attr))
            elif isinstance(func, (ast.Call, ast.Subscript)):
                kind = self.kind(func)
                if kind and kind[0] == "loaded":
                    self.out.append(PluginCall(sub.lineno, None, kind[1] if kind[3] else None, kind[2], None))

    def run(self, body) -> None:
        for statement in body:
            self.statement(statement)

    def statement(self, node) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            _Scope(self.lines, dict(self.names), self.out).run(node.body)
            return
        if isinstance(node, (ast.For, ast.AsyncFor)):
            self.calls(node.iter)
            self.bind(node.target, self.element(node.iter))
            self.run(node.body)
            self.run(node.orelse)
            return
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            value = node.value
            if value is not None:
                self.calls(value)
                kind = self.kind(value)
                for target in (node.targets if isinstance(node, ast.Assign) else [node.target]):
                    self.bind(target, kind)
            return
        if isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                self.calls(item.context_expr)
                if item.optional_vars is not None:
                    self.bind(item.optional_vars, self.kind(item.context_expr))
            self.run(node.body)
            return
        if isinstance(node, (ast.If, ast.While)):
            self.calls(node.test)
            self.run(node.body)
            self.run(node.orelse)
            return
        if isinstance(node, ast.Try) or type(node).__name__ == "TryStar":
            self.run(node.body)
            for handler in node.handlers:
                self.run(handler.body)
            self.run(node.orelse)
            self.run(node.finalbody)
            return
        if isinstance(node, ast.Match):
            self.calls(node.subject)
            for case in node.cases:
                self.run(case.body)
            return
        self.calls(node)


def plugin_calls(text: str, source_lines: Set[int]) -> List[PluginCall]:
    """The calls in a file's text that go through an object loaded from an entry point. `source_lines` are the lines where
    the index resolved a call to `importlib.metadata.entry_points` (or `pkg_resources.iter_entry_points`), so a function
    of the same name that is something else is not taken for it."""
    if not source_lines:
        return []
    try:
        tree = pyparse.parse(text)
    except (SyntaxError, ValueError):
        return []
    out: List[PluginCall] = []
    _Scope(source_lines, {}, out).run(tree.body)
    seen, unique = set(), []
    for call in out:
        key = (call.line, call.callee_text, call.attribute)
        if key not in seen:
            seen.add(key)
            unique.append(call)
    return unique


def target_of(value: str) -> str:
    """`pkg.mod:attr [extra]` as a dotted name, `pkg.mod.attr`."""
    value = value.split("[", 1)[0].strip()
    module, _, attr = value.partition(":")
    return f"{module.strip()}.{attr.strip()}" if attr else module.strip()
