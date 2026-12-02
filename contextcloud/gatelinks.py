"""What a lesson's test reaches in the learner's code, when it reaches it through the course's test harness.

A gate test seldom imports the learner's module; it asks the harness for it by name, `harness.fresh("qdesk.rules")`, and
hands the learner's function to a check, `check_call(self, rules.disposition, [...], "hold")`. Jedi sees a call to
`fresh` and an argument it cannot place, so the map showed no test for the function. This module reads a gate's text with
the standard `ast` module and follows those two patterns, by the literal module names in the test:

- `X = harness.fresh("m")`, `importlib.import_module("m")`, `web.module("m")`, `load("m.py")` bind X to module `m`;
  `_m, f = web.named(self, "m", "f")` binds f to `m.f`; `X.f`, `names["f"]` and `names.get("f")` are `m.f`.
- A call through such a name, or a name passed as an argument to a check, is a link from the test to `m.f`.

Every such link is `heuristic`, never `semantic`: the module is named by a string, and a function passed to a check is
called by the check, not by the test. The link says so in its note. Nothing is invented for a name the test does not
spell out; a helper that returns the learner's function (`harness.rule()`) is not followed.
"""
from __future__ import annotations

import ast
from contextcloud import pyparse
from typing import Dict, List, Optional, Set, Tuple

IMPORTERS = {"fresh", "import_module", "load", "module"}
# Calls that take a name as an argument without calling it.
NOT_CHECKS = {"getattr", "hasattr", "setattr", "isinstance", "issubclass", "callable", "print", "len", "repr", "str", "id",
              "type", "vars", "dir", "list", "tuple", "set", "dict", "sorted", "bool", "int", "float", "fresh", "named",
              "import_module", "load", "module", "patch", "object", "assertIn", "assertIsNone", "assertIsNotNone",
              "assertTrue", "assertFalse", "assertIs", "assertIsInstance"}


def module_of_path(text: str) -> str:
    """`qdesk/exports.py` is module `qdesk.exports`; `triage.py` is `triage`; a dotted name is left alone."""
    return text[:-3].replace("\\", "/").replace("/", ".") if text.endswith(".py") else text


def _by(how: str) -> str:
    """How the test came by the name, for a note."""
    return f"the test gets it from {how}, which returns it" if "() from " in how else f"the test names the module by string ({how})"


class Link:
    """One link from a gate's scope to a name in the learner's code."""

    def __init__(self, subject: str, line: int, target: str, text: str, direct: bool, note: str) -> None:
        self.subject, self.line, self.target, self.text, self.direct, self.note = subject, line, target, text, direct, note


def _last(func: ast.AST) -> str:
    return func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""


def _strings(node: ast.AST, strs: Dict[str, List[str]]) -> List[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.Name):
        return strs.get(node.id, [])
    return []


class _Scope:
    """A function's (or the module's) names in source order: which are bound to a module, a namespace or a symbol."""

    def __init__(self, parent: Optional["_Scope"] = None) -> None:
        self.env: Dict[str, tuple] = dict(parent.env) if parent else {}
        self.strs: Dict[str, List[str]] = dict(parent.strs) if parent else {}


class Reader:
    def __init__(self, module: str, modules: Set[str]) -> None:
        self.module, self.modules = module, modules
        self.links: List[Link] = []
        self.returns: Dict[str, tuple] = {}              # a helper's name -> the learner's name it returns
        self.collect: Optional[List[tuple]] = None       # the returns of the function being read, when learning helpers

    # -- what an expression stands for
    def ev(self, node: ast.AST, sc: _Scope) -> Optional[tuple]:
        """('module', [names], how) | ('names', [modules]) | ('symbol', [targets], how) | ('pair', [module], name, how)
        | ('loaded', [modules]) | None."""
        if isinstance(node, ast.Name):
            return sc.env.get(node.id)
        if isinstance(node, ast.Call):
            kind = _last(node.func)
            if kind in self.returns and kind not in IMPORTERS:
                return self.returns[kind]
            if kind in IMPORTERS and node.args:
                if kind == "module" and not isinstance(node.func, ast.Attribute):
                    return None
                mods = [m for m in (module_of_path(s) for s in _strings(node.args[0], sc.strs)) if m in self.modules]
                if not mods:
                    return None
                if kind == "load":
                    return ("loaded", mods, f"load({ast.unparse(node.args[0])})")
                return ("module", mods, f"{kind}({ast.unparse(node.args[0])})")
            if kind == "named" and len(node.args) >= 3:
                mods = [m for m in _strings(node.args[1], sc.strs) if m in self.modules]
                names = _strings(node.args[2], sc.strs)
                if mods and len(names) == 1:
                    return ("pair", mods, names[0], f"named({ast.unparse(node.args[1])}, {ast.unparse(node.args[2])})")
            if kind == "get" and isinstance(node.func, ast.Attribute) and node.args:
                base = self.ev(node.func.value, sc)
                names = _strings(node.args[0], sc.strs)
                if base and base[0] == "names" and len(names) == 1:
                    return ("symbol", [f"{m}.{names[0]}" for m in base[1]], base[2])
            return None
        if isinstance(node, ast.Attribute):
            base = self.ev(node.value, sc)
            if base and base[0] == "module":
                return ("symbol", [f"{m}.{node.attr}" for m in base[1]], base[2])
            return None
        if isinstance(node, ast.Subscript):
            base = self.ev(node.value, sc)
            names = _strings(node.slice, sc.strs)
            if base and base[0] == "names" and len(names) == 1:
                return ("symbol", [f"{m}.{names[0]}" for m in base[1]], base[2])
        return None

    def assign(self, target: ast.AST, value: ast.AST, sc: _Scope) -> None:
        bound = self.ev(value, sc)
        if isinstance(target, ast.Name):
            sc.env.pop(target.id, None)
            sc.strs.pop(target.id, None)
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                sc.strs[target.id] = [value.value]
            if bound and bound[0] in ("module", "symbol"):
                sc.env[target.id] = bound
            return
        if isinstance(target, (ast.Tuple, ast.List)) and bound and bound[0] in ("loaded", "pair") and len(target.elts) == 2:
            first, second = target.elts
            if bound[0] == "loaded":
                if isinstance(second, ast.Name):
                    sc.env[second.id] = ("names", bound[1], bound[2])
                if isinstance(first, ast.Name):
                    sc.env.pop(first.id, None)
            else:
                if isinstance(first, ast.Name):
                    sc.env[first.id] = ("module", bound[1], bound[3])
                if isinstance(second, ast.Name):
                    sc.env[second.id] = ("symbol", [f"{m}.{bound[2]}" for m in bound[1]], bound[3])
            return
        for t in ast.walk(target):
            if isinstance(t, ast.Name):
                sc.env.pop(t.id, None)
                sc.strs.pop(t.id, None)

    # -- links
    def calls_in(self, node: ast.AST, sc: _Scope, subject: str) -> None:
        for sub in ast.walk(node):
            if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)) and sub is not node:
                continue
            if isinstance(sub, ast.Call):
                self.call(sub, sc, subject)

    def call(self, call: ast.Call, sc: _Scope, subject: str) -> None:
        func = self.ev(call.func, sc) if isinstance(call.func, (ast.Attribute, ast.Name, ast.Subscript)) else None
        if func and func[0] == "symbol":
            for target in func[1]:
                self.links.append(Link(subject, call.lineno, target, ast.unparse(call.func), True,
                                       f"{_by(func[2])} and calls {ast.unparse(call.func)}"))
        callee = _last(call.func)
        if callee in NOT_CHECKS:
            return
        for arg in [*call.args, *(k.value for k in call.keywords)]:
            bound = self.ev(arg, sc) if isinstance(arg, (ast.Attribute, ast.Name, ast.Subscript, ast.Call)) else None
            if bound and bound[0] == "symbol":
                for target in bound[1]:
                    self.links.append(Link(subject, call.lineno, target, ast.unparse(arg), False,
                                           f"{_by(bound[2])} and passes {ast.unparse(arg)} "
                                           f"to {callee or 'a check'}(...), which calls it"))

    # -- helpers that hand the test the learner's function (`harness.rule()`)
    def learn(self, tree: ast.Module, qual: str) -> None:
        """Module-level functions whose return is a name in the learner's code, by the same reading: the test that calls
        one is then following the module the helper names. Twice over, so a helper may call another."""
        for _ in range(2):
            for stmt in tree.body:
                if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    self.collect = []
                    self.body(stmt.body, _Scope(), f"{qual}.{stmt.name}")
                    found = self.collect
                    self.collect = None
                    if found:
                        targets = sorted({t for b in found for t in b[1]})
                        self.returns[stmt.name] = ("symbol", targets, f"{stmt.name}() from {qual}")
        self.links.clear()

    # -- the walk
    def body(self, stmts: List[ast.stmt], sc: _Scope, qual: str) -> None:
        for stmt in stmts:
            self.statement(stmt, sc, qual)

    def statement(self, stmt: ast.stmt, sc: _Scope, qual: str) -> None:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            inner, outer = _Scope(sc), self.collect
            self.collect = None
            self.body(stmt.body, inner, f"{qual}.{stmt.name}")
            self.collect = outer
            return
        if isinstance(stmt, ast.Return):
            if stmt.value is not None:
                self.calls_in(stmt.value, sc, qual)
                bound = self.ev(stmt.value, sc)
                if self.collect is not None and bound and bound[0] == "symbol":
                    self.collect.append(bound)
            return
        if isinstance(stmt, ast.ClassDef):
            self.body(stmt.body, _Scope(sc), f"{qual}.{stmt.name}")
            return
        if isinstance(stmt, ast.For):
            self.calls_in(stmt.iter, sc, qual)
            consts = _strings_of_iterable(stmt.iter)
            if isinstance(stmt.target, ast.Name):
                sc.env.pop(stmt.target.id, None)
                if consts:
                    sc.strs[stmt.target.id] = consts
                else:
                    sc.strs.pop(stmt.target.id, None)
            self.body(stmt.body, sc, qual)
            self.body(stmt.orelse, sc, qual)
            return
        if isinstance(stmt, ast.Assign):
            self.calls_in(stmt.value, sc, qual)
            for target in stmt.targets:
                self.assign(target, stmt.value, sc)
            return
        if isinstance(stmt, (ast.If, ast.While)):
            self.calls_in(stmt.test, sc, qual)
            self.body(stmt.body, sc, qual)
            self.body(stmt.orelse, sc, qual)
            return
        if isinstance(stmt, (ast.With, ast.AsyncWith)):
            for item in stmt.items:
                self.calls_in(item.context_expr, sc, qual)
                if item.optional_vars is not None:
                    self.assign(item.optional_vars, item.context_expr, sc)
            self.body(stmt.body, sc, qual)
            return
        if isinstance(stmt, ast.Try):
            self.body(stmt.body, sc, qual)
            for handler in stmt.handlers:
                self.body(handler.body, sc, qual)
            self.body(stmt.orelse, sc, qual)
            self.body(stmt.finalbody, sc, qual)
            return
        self.calls_in(stmt, sc, qual)


def _strings_of_iterable(node: ast.AST) -> List[str]:
    if isinstance(node, (ast.Tuple, ast.List)) and node.elts and all(
            isinstance(e, ast.Constant) and isinstance(e.value, str) for e in node.elts):
        return [e.value for e in node.elts]
    return []


def gate_links(text: str, module: str, modules: Set[str], helpers: Tuple[Tuple[str, str], ...] = ()) -> List[Link]:
    """The links one gate file makes to the learner's modules, or none when the file cannot be read as Python.
    `helpers` are (module, text) of the harness files whose functions hand a test the learner's code."""
    try:
        tree = pyparse.parse(text)
    except (SyntaxError, ValueError):
        return []
    reader = Reader(module, modules)
    for helper_module, helper_text in helpers:
        try:
            reader.learn(pyparse.parse(helper_text), helper_module)
        except (SyntaxError, ValueError):
            continue
    reader.learn(tree, module)
    reader.body(tree.body, _Scope(), module)
    seen, out = set(), []
    for link in reader.links:
        key = (link.subject, link.line, link.target, link.text)
        if key not in seen and not link.target.startswith(module + "."):
            seen.add(key)
            out.append(link)
    return out
