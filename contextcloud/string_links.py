"""What a file reaches in the project's code when it names the module by a string.

A test seldom imports the module under test when it wants a fresh copy or a plugin. It loads the module by name,
`mod = importlib.import_module("pkg.rules")`, and calls what comes back, `mod.disposition(...)`. Jedi sees a call to
`import_module` and an attribute it cannot place, so the map showed no test for the function. This module reads a file's
text with the standard `ast` module and follows that one pattern, by the literal module names in the file:

- `X = importlib.import_module("m")` binds X to module `m`, and `X.f` is `m.f`.
- A call through such a name, or a name passed as an argument to a call that is not a builtin, is a link from the file
  to `m.f`.

Every such link is `heuristic`, never `semantic`: the module is named by a string, and a function passed to another
function is called by that function, not by the file. The link says so in its note. Nothing is invented for a name the
file does not spell out.

A host with its own loading helpers subclasses `Reader` and registers its own link resolver (links.py). The hooks are
`ev_call`, `ev_subscript` and `assign_unpacked`, the sets `importers` and `not_checks`, and `collect`, which a subclass
that learns what helper functions return sets while it reads them.
"""
from __future__ import annotations

import ast
from typing import Dict, List, Optional, Set, Tuple, Type

from contextcloud import pyparse
from contextcloud.links import Link, LinkResult, Reader as FileReader

# Calls that take a name as an argument without calling it.
NOT_CHECKS = frozenset({
    "getattr", "hasattr", "setattr", "isinstance", "issubclass", "callable", "print", "len", "repr", "str", "id", "type",
    "vars", "dir", "list", "tuple", "set", "dict", "sorted", "bool", "int", "float", "import_module", "patch", "object",
    "assertIn", "assertIsNone", "assertIsNotNone", "assertTrue", "assertFalse", "assertIs", "assertIsInstance"})


def how_named(how: str) -> str:
    """How the file came by the name, for a note."""
    return f"the file names the module by string ({how})"


def last_name(function: ast.AST) -> str:
    return function.attr if isinstance(function, ast.Attribute) else function.id if isinstance(function, ast.Name) else ""


def strings_of(node: ast.AST, known: Dict[str, List[str]]) -> List[str]:
    """The string a node stands for: a literal, or a name last assigned a literal (or looped over literals)."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.Name):
        return known.get(node.id, [])
    return []


class Scope:
    """A function's (or the module's) names in source order: which are bound to a module or a symbol."""

    def __init__(self, parent: Optional["Scope"] = None) -> None:
        self.env: Dict[str, tuple] = dict(parent.env) if parent else {}
        self.strs: Dict[str, List[str]] = dict(parent.strs) if parent else {}


class Reader:
    importers = frozenset({"import_module"})
    not_checks = NOT_CHECKS

    def __init__(self, module: str, modules: Set[str]) -> None:
        self.module, self.modules = module, modules
        self.links: List[Link] = []
        self.collect: Optional[List[tuple]] = None       # the returns of the function being read, when a subclass learns helpers

    # -- what an expression stands for: ('module', [names], how) | ('symbol', [targets], how) | None, and a subclass's own kinds
    def ev(self, node: ast.AST, sc: Scope) -> Optional[tuple]:
        if isinstance(node, ast.Name):
            return sc.env.get(node.id)
        if isinstance(node, ast.Call):
            return self.ev_call(node, sc)
        if isinstance(node, ast.Attribute):
            base = self.ev(node.value, sc)
            if base and base[0] == "module":
                return ("symbol", [f"{m}.{node.attr}" for m in base[1]], base[2])
            return None
        if isinstance(node, ast.Subscript):
            return self.ev_subscript(node, sc)
        return None

    def ev_call(self, node: ast.Call, sc: Scope) -> Optional[tuple]:
        kind = last_name(node.func)
        if kind not in self.importers or not node.args:
            return None
        mods = [m for m in strings_of(node.args[0], sc.strs) if m in self.modules]
        return ("module", mods, f"{kind}({ast.unparse(node.args[0])})") if mods else None

    def ev_subscript(self, node: ast.Subscript, sc: Scope) -> Optional[tuple]:
        return None

    def assign(self, target: ast.AST, value: ast.AST, sc: Scope) -> None:
        bound = self.ev(value, sc)
        if isinstance(target, ast.Name):
            sc.env.pop(target.id, None)
            sc.strs.pop(target.id, None)
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                sc.strs[target.id] = [value.value]
            if bound and bound[0] in ("module", "symbol"):
                sc.env[target.id] = bound
            return
        if self.assign_unpacked(target, bound, sc):
            return
        for node in ast.walk(target):
            if isinstance(node, ast.Name):
                sc.env.pop(node.id, None)
                sc.strs.pop(node.id, None)

    def assign_unpacked(self, target: ast.AST, bound: Optional[tuple], sc: Scope) -> bool:
        """A subclass's reading of `a, b = value`; True when it bound the names."""
        return False

    # -- links
    def calls_in(self, node: ast.AST, sc: Scope, subject: str) -> None:
        for sub in ast.walk(node):
            if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)) and sub is not node:
                continue
            if isinstance(sub, ast.Call):
                self.call(sub, sc, subject)

    def call(self, call: ast.Call, sc: Scope, subject: str) -> None:
        func = self.ev(call.func, sc) if isinstance(call.func, (ast.Attribute, ast.Name, ast.Subscript)) else None
        if func and func[0] == "symbol":
            for target in func[1]:
                self.links.append(Link(subject, call.lineno, target, ast.unparse(call.func), True,
                                       f"{self.how(func[2])} and calls {ast.unparse(call.func)}"))
        callee = last_name(call.func)
        if callee in self.not_checks:
            return
        for arg in [*call.args, *(k.value for k in call.keywords)]:
            bound = self.ev(arg, sc) if isinstance(arg, (ast.Attribute, ast.Name, ast.Subscript, ast.Call)) else None
            if bound and bound[0] == "symbol":
                for target in bound[1]:
                    self.links.append(Link(subject, call.lineno, target, ast.unparse(arg), False,
                                           f"{self.how(bound[2])} and passes {ast.unparse(arg)} "
                                           f"to {callee or 'a function'}(...), which calls it"))

    def how(self, how: str) -> str:
        return how_named(how)

    # -- the walk
    def body(self, stmts: List[ast.stmt], sc: Scope, qual: str) -> None:
        for stmt in stmts:
            self.statement(stmt, sc, qual)

    def statement(self, stmt: ast.stmt, sc: Scope, qual: str) -> None:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            inner, outer = Scope(sc), self.collect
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
            self.body(stmt.body, Scope(sc), f"{qual}.{stmt.name}")
            return
        if isinstance(stmt, ast.For):
            self.calls_in(stmt.iter, sc, qual)
            consts = strings_of_iterable(stmt.iter)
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


def strings_of_iterable(node: ast.AST) -> List[str]:
    if isinstance(node, (ast.Tuple, ast.List)) and node.elts and all(
            isinstance(e, ast.Constant) and isinstance(e.value, str) for e in node.elts):
        return [e.value for e in node.elts]
    return []


def read_links(text: str, module: str, modules: Set[str], reader_class: Type[Reader] = Reader,
               prepare=None) -> List[Link]:
    """The links one file makes to the project's modules, or none when the file cannot be read as Python. `prepare`, when
    given, is called with the reader and the file's tree before the walk, for a subclass that learns helpers first."""
    try:
        tree = pyparse.parse(text)
    except (SyntaxError, ValueError):
        return []
    reader = reader_class(module, modules)
    if prepare is not None:
        prepare(reader, tree)
    reader.body(tree.body, Scope(), module)
    seen, out = set(), []
    for link in reader.links:
        key = (link.subject, link.line, link.target, link.text)
        if key not in seen and not link.target.startswith(module + "."):
            seen.add(key)
            out.append(link)
    return out


def string_imports(file: str, text: str, module: str, modules: Set[str], read: FileReader) -> LinkResult:
    """The link resolver (links.py) for `importlib.import_module("literal")`, `contextcloud.string_links:string_imports`."""
    if "import_module" not in text:
        return LinkResult()
    return LinkResult(tuple(read_links(text, module, modules)))
