"""Values that may come from dynamic loading: the facts certification's `loaded` rule reads (store.certify).

    def select_gate(name):
        if name == "browser":
            return BrowserGate()
        return importlib.import_module(f"plugins.{name}")

    class Config:
        @property
        def validate_fn(self):
            return select_gate(self.gate).validate

    config.validate_fn(proj)

Jedi infers what `select_gate` returns as a `BrowserGate` or a `types.ModuleType`, finds `validate` on the first only,
and answers `BrowserGate.validate` with one candidate. But the module is chosen by name when the code runs, and the
plugin it loads has its own `validate`. No single site shows that: the property, the factory and the import are three
places. This module records, for each file, where values flow from, so certification can follow them across the
repository however many hops a value takes.

A *holder* is something that has a value: a function's return (`return`), a variable or an attribute set by assignment
(`value`), and, for the check itself, a call's callee (`callee`, at the call's position). A container also holds its
elements apart from itself (`items`, `return_items`): a dict filled with loaded modules is a dict, and `registry.get` is
`dict.get` for certain, while what it returns may be loaded. Each holder lists its *sources*, read off the expression
that gives it its value, with Jedi naming each part:

- a name or an attribute bound by assignment (Jedi's `statement`): that holder's value, and its items;
- a property read (`x.p`): the property's return; a function read as an attribute (`access`): its return, when
  certification finds it is a `functools.cached_property`;
- a call `f(...)`: what `f` returns; a call on a receiver (`m.f()`): the receiver's value, and its items (what a
  container's method returns comes from its elements);
- a call to one of `LOADERS` (`importlib.import_module`, `__import__`, an entry point's `.load()`, ...), or a read of
  `sys.modules`: `loader`;
- `getattr(x, ...)`: the sources of `x`;
- an attribute of a value (except the attributes the import system sets on every module, `__doc__`, `__name__`,
  `__file__` and the like), the branches of `a if c else b` and `a or b`: the sources of those parts;
- a subscript, or a loop's or a comprehension's target: the items of what is indexed or iterated;
- a list, tuple, set or dict written out or built by a comprehension: items, from its elements;
- `registry[name] = v`, `registry.append(v)` and the other filling methods in `FILLING`: the registry's items, from `v`.

A tuple target holds the whole value's sources, itself and its items. Nothing else carries a value here (a lambda, an
operator, a literal, a parameter, a `global` written from another module): a stated limit, which can only leave a call
as certain as it was before the rule, never make it more certain.
"""
from __future__ import annotations

import ast
from contextcloud import pyparse
import re
from typing import Dict, Iterable, List, Optional, Set, Tuple

# What returns code chosen by name at run time. Jedi names some of these by their frozen implementation.
LOADERS = {
    "importlib.import_module", "builtins.__import__", "importlib.__import__", "_frozen_importlib.__import__",
    "importlib.util.module_from_spec", "_frozen_importlib.module_from_spec", "importlib._bootstrap.module_from_spec",
    "importlib.reload", "importlib.metadata.EntryPoint.load", "importlib_metadata.EntryPoint.load",
    "pkg_resources.EntryPoint.load", "pkg_resources.load_entry_point", "pkgutil.resolve_name",
    "importlib.machinery.SourceFileLoader.load_module", "runpy.run_path", "runpy.run_module",
}
LOADED_VALUES = {"sys.modules"}
GETATTR = {"builtins.getattr"}
PROPERTY_DECORATORS = ("builtins.property", "functools.cached_property")
# What the import system sets on every module, whatever the module's code: reading one does not reach the loaded code.
MODULE_ATTRIBUTES = {"__doc__", "__name__", "__qualname__", "__file__", "__spec__", "__path__", "__package__",
                     "__loader__", "__cached__"}
# A method that puts its arguments into the container it is called on.
FILLING = {"append", "appendleft", "add", "extend", "extendleft", "insert", "update", "setdefault"}

Source = Tuple[str, str]        # (value | items | return | return_items | access | access_items | loader, symbol)
Both = Tuple[Set[Source], Set[Source]]      # what makes a value loaded, and what makes its elements loaded
NONE: Both = (frozenset(), frozenset())


def _record(line: int, col: int, holder_kind: str, holder: Optional[str], source: Source) -> Dict:
    return {"kind": "flows", "line": line, "col": col, "subject": holder, "binding": holder_kind, "name": source[0],
            "target": source[1], "target_module": None, "resolution": "semantic", "candidates": []}


def _union(*parts: Both) -> Both:
    return set().union(*(p[0] for p in parts)), set().union(*(p[1] for p in parts))


def _flat(both: Both) -> Set[Source]:
    return set(both[0]) | set(both[1])


class _Flows:
    def __init__(self, resolver, lines: List[str], edges: Iterable[Dict] = (), symbols: Iterable[tuple] = (),
                 module: Optional[str] = None) -> None:
        self.resolver = resolver
        self.lines = lines
        self.module = module
        self.scope: Optional[str] = module
        self.out: List[Dict] = []
        self._goto: Dict[Tuple[int, int], List[Tuple[str, str]]] = {}
        # What the file's own edges already resolved, by Jedi's position: a name read's binding, a call's target. A
        # name is then not asked of Jedi again (about half the names a file's values flow through).
        self.reads: Dict[Tuple[int, int], str] = {}
        self.calls: Dict[Tuple[int, int], str] = {}
        # The file's own definitions by position (symbol, kind, line, col): a function's or a variable's name where it is
        # defined, which is what Jedi names it too.
        self.defined: Dict[Tuple[int, int], Tuple[str, str]] = {
            (line, col): (symbol, kind) for symbol, kind, line, col in symbols}
        for edge in edges:
            if edge.get("resolution") != "semantic" or not edge.get("target") or edge.get("col") is None:
                continue
            if edge["kind"] == "references":
                self.reads[(edge["line"], edge["col"])] = edge["target"]
            elif edge["kind"] == "calls":
                self.calls[(edge["line"], edge["col"])] = edge["target"]

    # -- positions: ast counts bytes, Jedi characters
    def _char(self, line: int, byte_col: int) -> int:
        text = self.lines[line - 1] if 0 < line <= len(self.lines) else ""
        return byte_col if text.isascii() else len(text.encode()[:byte_col].decode(errors="ignore"))

    def goto(self, line: int, byte_col: int) -> List[Tuple[str, str]]:
        """Jedi's (identifier, type) for the name at a position, following imports."""
        from contextcloud.semantic import identifier
        key = (line, byte_col)
        if key not in self._goto:
            names = self.resolver.goto(line, self._char(line, byte_col), follow_imports=True)
            self._goto[key] = [(ident, name.type) for name in names if (ident := identifier(name))]
        return self._goto[key]

    @staticmethod
    def _name_at(node) -> Optional[Tuple[int, int]]:
        if isinstance(node, ast.Name):
            return node.lineno, node.col_offset
        if isinstance(node, ast.Attribute) and node.end_lineno is not None:
            return node.end_lineno, node.end_col_offset - len(node.attr.encode())
        return None

    # -- what an expression's value, and its elements, come from
    def _named(self, node) -> Both:
        """The holder a name or an attribute reads: an assigned value (and its items), a property's return, or a
        function read as an attribute (a cached property, when certification finds it decorated so)."""
        at = self._name_at(node)
        if at is None:
            return NONE
        own, items = set(), set()
        read = self.reads.get((at[0], self._char(*at))) if isinstance(node, ast.Name) else None
        if isinstance(node, ast.Name) and self.scope and (
                read is None or read.rsplit(".", 1)[-1] != node.id
                or not read.startswith((self.module or self.scope.split(".", 1)[0]) + ".")):
            own.add(("value", f"{self.scope}.{node.id}"))
        if read is not None:
            # A name's binding, from its read: a function, a class or a module bound so is no holder, and a source that
            # names one is never marked, so its kind need not be asked.
            own.add(("loader", read) if read in LOADED_VALUES else ("value", read))
            items.add(("items", read))
            return own, items
        for ident, kind in self.goto(*at):
            if ident in LOADED_VALUES:
                own.add(("loader", ident))
            elif kind == "statement":
                own.add(("value", ident))
                items.add(("items", ident))
            elif kind == "property":
                own.add(("return", ident))
                items.add(("return_items", ident))
            elif kind == "function" and isinstance(node, ast.Attribute):
                own.add(("access", ident))
                items.add(("access_items", ident))
        return own, items

    def sources(self, node, depth: int = 0) -> Both:
        if node is None or depth > 40:
            return NONE
        deeper = depth + 1
        if isinstance(node, ast.Name):
            return self._named(node)
        if isinstance(node, ast.Attribute):
            if node.attr in MODULE_ATTRIBUTES:
                return self._named(node)
            return _union((self.sources(node.value, deeper)[0], set()), self._named(node))
        if isinstance(node, ast.Call):
            own, items = self.callee(node.func, deeper)
            if isinstance(node.func, ast.Attribute):
                own |= self.sources(node.func.value, deeper)[1]     # a container's method returns its elements
            at = self._name_at(node.func)
            target = self.calls.get((at[0], self._char(*at))) if at else None
            reached = [(target, "function")] if target else (self.goto(*at) if at else ())
            for ident, kind in reached:
                if ident in LOADERS:
                    own.add(("loader", ident))
                elif ident in GETATTR and node.args:
                    own |= self.sources(node.args[0], deeper)[0]
                elif kind in ("function", "property"):
                    own.add(("return", ident))
                    items.add(("return_items", ident))
            return own, items
        if isinstance(node, (ast.Await, ast.NamedExpr)):
            return self.sources(node.value, deeper)
        if isinstance(node, ast.Starred):
            return (self.sources(node.value, deeper)[1], set())
        if isinstance(node, ast.Subscript):
            inner = self.sources(node.value, deeper)
            return _flat(inner), set(inner[1])
        if isinstance(node, ast.IfExp):
            return _union(self.sources(node.body, deeper), self.sources(node.orelse, deeper))
        if isinstance(node, ast.BoolOp):
            return _union(*(self.sources(v, deeper) for v in node.values))
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            return set(), set().union(*(_flat(self.sources(v, deeper)) for v in node.elts))
        if isinstance(node, ast.Dict):
            return set(), set().union(*(_flat(self.sources(v, deeper)) for v in node.values))
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            element = node.value if isinstance(node, ast.DictComp) else node.elt
            return set(), _flat(self.sources(element, deeper))
        return NONE

    def callee(self, func, depth: int = 0) -> Both:
        """What a callee's value comes from, apart from the function it names: for `x.m`, the value of `x` (not its
        items: `registry.get` is the dict's own method) and `m` when `m` is a holder (an assigned bound method, a
        property); for a bare name, the name when it is a holder. A call to a function named directly
        (`load_check(name)`) is certain whatever that function returns."""
        if isinstance(func, ast.Attribute):
            return _union((self.sources(func.value, depth + 1)[0], set()), self._named(func))
        if isinstance(func, ast.Name):
            own, items = self._named(func)
            return set(own), set(items)
        inner = self.sources(func, depth + 1)       # `getattr(m, "Plugin")()`, `registry[name]()`: what is called
        return set(inner[0]), set(inner[1])

    # -- the holders
    def hold(self, kind: str, holder: Optional[str], line: int, col: int, found: Iterable[Source]) -> None:
        col = self._char(line, col)          # a callee is matched to its call by Jedi's position
        for source in sorted(found):
            if source != (kind, holder):
                self.out.append(_record(line, col, kind, holder, source))

    def bind(self, target, found: Both) -> None:
        """An assignment target holds the value's sources: a name or an attribute holds them itself (the value and its
        items), a tuple's items each hold the whole value's, and a subscript (`registry[name] = plugin`) makes its
        container's items hold them."""
        if not (found[0] or found[1]):
            return
        if isinstance(target, (ast.Tuple, ast.List)):
            for item in target.elts:
                self.bind(item, (_flat(found), set(found[1])))
        elif isinstance(target, ast.Starred):
            self.bind(target.value, (set(), _flat(found)))
        elif isinstance(target, ast.Subscript):
            self.fill(target.value, _flat(found))
        else:
            at = self._name_at(target)
            if at is None:
                return
            own = self.defined.get((at[0], self._char(*at))) if isinstance(target, ast.Name) else None
            named = [(own[0], "statement")] if own and own[1] == "variable" else self.goto(*at)
            for ident, kind in named:
                if kind == "statement":
                    self.hold("value", ident, at[0], at[1], found[0])
                    self.hold("items", ident, at[0], at[1], found[1])

    def fill(self, container, found: Set[Source]) -> None:
        at = self._name_at(container)
        if at is None or not found:
            return
        for ident, kind in self.goto(*at):
            if kind == "statement":
                self.hold("items", ident, at[0], at[1], found)

    def function(self, node) -> Optional[str]:
        line = self.lines[node.lineno - 1] if node.lineno <= len(self.lines) else ""
        found = re.compile(rb"def\s+" + re.escape(node.name.encode()) + rb"\b").search(line.encode(), node.col_offset)
        if found is None:
            return None
        start = found.end() - len(node.name.encode())
        own = self.defined.get((node.lineno, self._char(node.lineno, start)))
        if own and own[1] in ("function", "method"):
            return own[0]
        names = [ident for ident, kind in self.goto(node.lineno, start) if kind in ("function", "property")]
        return names[0] if len(names) == 1 else None

    def visit(self, node, owner: Optional[str] = None) -> None:
        self.scope = owner or self.module
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for decorator in node.decorator_list:
                self.visit(decorator, owner)
            inner = self.function(node)
            for child in node.body:
                self.visit(child, inner)
            self.scope = owner or self.module
            return
        if isinstance(node, ast.Lambda):
            return
        if isinstance(node, ast.Return) and node.value is not None and owner is not None:
            own, items = self.sources(node.value)
            self.hold("return", owner, node.lineno, node.col_offset, own)
            self.hold("return_items", owner, node.lineno, node.col_offset, items)
        elif isinstance(node, ast.Assign):
            found = self.sources(node.value)
            for target in node.targets:
                self.bind(target, found)
        elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
            self.bind(node.target, self.sources(node.value))
        elif isinstance(node, (ast.For, ast.AsyncFor)):
            iterated = self.sources(node.iter)
            self.bind(node.target, (set(iterated[1]), set()))
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                if item.optional_vars is not None:
                    self.bind(item.optional_vars, self.sources(item.context_expr))
        elif isinstance(node, ast.comprehension):
            iterated = self.sources(node.iter)
            self.bind(node.target, (set(iterated[1]), set()))
        elif isinstance(node, ast.Call):
            at = self._name_at(node.func)
            if at is not None:
                self.hold("callee", None, *at, self.callee(node.func)[0])
            if isinstance(node.func, ast.Attribute) and node.func.attr in FILLING:
                self.fill(node.func.value, set().union(*(_flat(self.sources(a)) for a in node.args),
                                                       *(_flat(self.sources(k.value)) for k in node.keywords)))
        for child in ast.iter_child_nodes(node):
            self.visit(child, owner)


def flow_edges(text: str, resolver, tree=None, edges: Iterable[Dict] = (), symbols: Iterable[tuple] = (),
               module: Optional[str] = None) -> List[Dict]:
    """The file's holders and their sources, as `flows` records the store keeps in their own table. `edges` are the
    file's resolved edges and `symbols` its definitions, whose answers are reused."""
    if tree is None:
        try:
            tree = pyparse.parse(text)
        except (SyntaxError, ValueError):
            return []
    walker = _Flows(resolver, text.splitlines(), edges, symbols, module)
    walker.visit(tree)
    seen, unique = set(), []
    for record in walker.out:
        key = (record["line"], record["col"], record["binding"], record["subject"], record["name"], record["target"])
        if key not in seen:
            seen.add(key)
            unique.append(record)
    return unique


def _as_holder(source_kind: str, source: str, cached_properties: Set[str]) -> Optional[Tuple[str, str]]:
    """The holder a source reads: a cached property's access is its return; another function's access is not a holder."""
    if source_kind in ("access", "access_items"):
        if source not in cached_properties:
            return None
        return ("return" if source_kind == "access" else "return_items", source)
    return source_kind, source


def tainted(flows: Iterable[tuple], cached_properties: Set[str]) -> Dict[Tuple[str, str], Tuple[str, str]]:
    """The holders whose value may be loaded at run time, each with the source that made it so (for the reason).
    `flows` are (holder_kind, holder, source_kind, source) rows; a fixed point over them, so any number of hops counts."""
    by_source: Dict[Tuple[str, str], List[Tuple[str, str]]] = {}
    marked: Dict[Tuple[str, str], Tuple[str, str]] = {}
    work: List[Tuple[str, str]] = []
    for holder_kind, holder, source_kind, source in flows:
        if holder_kind == "callee" or holder is None:
            continue
        key = (holder_kind, holder)
        if source_kind == "loader":
            if key not in marked:
                marked[key] = ("loader", source)
                work.append(key)
            continue
        read = _as_holder(source_kind, source, cached_properties)
        if read is not None:
            by_source.setdefault(read, []).append(key)
    while work:
        done = work.pop()
        for key in by_source.get(done, ()):
            if key not in marked:
                marked[key] = done
                work.append(key)
    return marked


def loaded_callees(flows: Iterable[tuple], marked: Dict[Tuple[str, str], Tuple[str, str]],
                   cached_properties: Set[str]) -> Dict[Tuple[str, int, int], str]:
    """The call sites whose callee reads a loaded value, by (file, line, col), with the chain that makes it so.
    `flows` are (file, line, col, source_kind, source) rows of the `callee` holders."""
    sites: Dict[Tuple[str, int, int], str] = {}
    for file, line, col, source_kind, source in flows:
        if source_kind == "loader":
            sites.setdefault((file, line, col), source)
            continue
        read = _as_holder(source_kind, source, cached_properties)
        if read is not None and read in marked:
            sites.setdefault((file, line, col), why(read, marked))
    return sites


def why(start: Tuple[str, str], marked: Dict[Tuple[str, str], Tuple[str, str]], limit: int = 6) -> str:
    """The chain from a source to the loader, in words: `Config.validate_fn <- select_gate <- importlib.import_module`."""
    hops, key, seen = [], start, set()
    while key in marked and key not in seen and len(hops) < limit:
        seen.add(key)
        if not hops or hops[-1] != key[1]:
            hops.append(key[1])
        key = marked[key]
        if key[0] == "loader":
            hops.append(key[1])
            break
    else:
        if key in marked:
            hops.append("...")
    return " <- ".join(hops)
