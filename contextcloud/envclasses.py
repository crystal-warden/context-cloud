"""The classes of the environment (the standard library and site-packages when they are not the workspace), for the
`overridable` rule.

The index reads only the workspace, so the rule that asks "does a class below this one run another definition of the
method?" (store.certify, overrides.py) saw only the workspace's classes. A workspace call through a receiver Jedi types
as `logging.Handler` was certified `Handler.close` while `FileHandler.close` ran, and nothing in the workspace said so.
This module reads, once per environment, what the rule needs of the environment's own classes and nothing else: each
class's bases as written and the names its body binds, from the source files (`ast`, no import, no execution), and
answers two questions over them:

- `differs(owner, name)`: the first class below `owner` in the environment that may run another `name` (it binds the
  name itself, or a class it inherits from besides `owner` and what `owner` inherits does), or None;
- `runs(cls, name, owner)`: the class whose `name` an instance of exactly `cls` runs, for a receiver the program makes
  itself (`h = logging.StreamHandler()`).

What is assumed, and what is not read: a base is read as the module that holds the class binds its name (`import`,
`from ... import`, a star import, a class of the module itself, a builtin); one that is none of these is `lost` and the
class may be below any class named like it. A base that is an expression (`make_base()`) may be below any class. Classes
a program makes at run time (`type(...)`, a metaclass's `__new__`), classes defined only in a compiled module (`_io`,
`_collections`) and in stubs, and attributes set by `setattr` are not seen: the environment's source files are the
environment. The standard library's `test` packages are skipped (no program imports them). A module of the
environment whose top-level name a workspace module also has is left out: the workspace's is the one imported.

The table is cached per environment (python version, the folders on its path and what they hold at the top level), in
`$CONTEXTCLOUD_CACHE` or `~/.cache/contextcloud`, so the files are parsed once, not at each index.
"""
from __future__ import annotations

import ast
import builtins
import copy
import gzip
import hashlib
import json
import os
import warnings
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple

VERSION = 10
UNSURE = "?"
SKIPPED_PARTS = {"__pycache__", "site-packages", "dist-packages", "test", "tests", "idle_test", "lib-dynload"}
# `test` is the standard library's own test suite, which no program imports, but a package of site-packages may hold a
# `test` package that programs do import (`django.test`). Its classes are read apart (`EnvClasses.extra`) and only the
# questions about a class's metaclass (metaclasses.py) look there, so the rules that read `classes` see what they saw.
SITE_IMPORTED_PARTS = {"test"}
MAX_BYTES = 3_000_000
EXPRESSION = "*"            # a base that is an expression: the class may be below any class


def cache_dir() -> Path:
    base = os.environ.get("CONTEXTCLOUD_CACHE")
    return Path(base) if base else Path.home() / ".cache" / "contextcloud"


def fingerprint(site_dirs: Iterable[str], stdlib_dirs: Iterable[str], python_version: str) -> str:
    """What identifies the environment's sources without reading them: the folders and, for each, the names and times of
    what it holds at the top level (an install or an upgrade changes a distribution's folder, whose name carries its
    version)."""
    digest = hashlib.sha256(f"{VERSION}\0{python_version}\0".encode())
    for folder in [*stdlib_dirs, *site_dirs]:
        digest.update(f"{folder}\0".encode())
        try:
            with os.scandir(folder) as entries:
                for entry in sorted(entries, key=lambda e: e.name):
                    if entry.name == "__pycache__":
                        continue
                    digest.update(f"{entry.name}\0{int(entry.stat().st_mtime_ns)}\1".encode())
        except OSError:
            digest.update(b"?")
    return digest.hexdigest()[:20]


class EnvClasses:
    """The environment's classes: `classes[qualified] = (bases, names, expression)` where `bases` are the qualified names
    of the bases read (`"?name"` for one that was lost) and `names` what the class body binds."""

    def __init__(self, classes: Dict[str, tuple], origins: Dict[str, str], version: str = "",
                 imports: Optional[Dict[str, Iterable[str]]] = None, metas: Optional[Dict[str, str]] = None,
                 extra: Optional[Dict[str, tuple]] = None) -> None:
        self.classes = classes
        # the classes of a package's own `test` modules, and those of the rest whose bases name a class in one (`class
        # WebTest(TestCase)` after `from django.test import TestCase`), as read with those modules: for metaclasses only
        self.extra = dict(extra or {})
        self.metas = dict(metas or {})      # class -> its metaclass as the module that holds it binds the name (`?...` if lost)
        self.origins = origins              # top-level module -> where it is from ("Python 3.12 standard library", "requests 2.3")
        self.version = version
        self.imports: Optional[Dict[str, Set[str]]] = (
            {k: set(v) for k, v in imports.items()} if imports is not None else None
        )
        self.shadowed: Set[str] = set()     # top-level names a workspace module replaces
        self._children: Dict[str, Set[str]] = {}
        self._lost: Dict[str, Set[str]] = {}
        self._wild: Set[str] = set()
        for cls, (bases, _names, expression) in classes.items():
            if expression:
                self._wild.add(cls)
            for base in bases:
                if base.startswith("?"):
                    self._lost.setdefault(base[1:].rsplit(".", 1)[-1], set()).add(cls)
                else:
                    self._children.setdefault(base, set()).add(cls)
        self._memo: Dict[tuple, object] = {}

    # ---------------------------------------------------------------------------------------------------- reading
    def with_workspace(self, modules: Iterable[str]) -> "EnvClasses":
        """The same table with the classes of the modules a workspace module replaces left out."""
        other = copy.copy(self)
        other.shadowed = {m.split(".", 1)[0] for m in modules}
        other._memo = {}
        return other

    def knows(self, cls: str) -> bool:
        return cls in self.classes and cls.split(".", 1)[0] not in self.shadowed

    def origin(self, cls: str) -> str:
        return self.origins.get(cls.split(".", 1)[0], "the environment")

    def names(self, cls: str) -> Set[str]:
        """What `cls` binds itself: from the source for a class of the environment, from Python for a builtin."""
        entry = self.classes.get(cls)
        if entry is not None:
            return set(entry[1])
        if cls.startswith("builtins."):
            found = getattr(builtins, cls[len("builtins."):], None)
            if isinstance(found, type):
                return set(vars(found))
        return set()

    def bases(self, cls: str) -> List[str]:
        entry = self.classes.get(cls)
        if entry:
            return [b for b in entry[0] if not b.startswith("?")] or (
                ["builtins.object"] if not entry[0] and cls != "builtins.object" else [])
        return ["builtins.object"] if cls.startswith("builtins.") and cls != "builtins.object" else []

    def lost(self, cls: str) -> bool:
        entry = self.classes.get(cls)
        return bool(entry and any(b.startswith("?") for b in entry[0]))

    def reach(self, cls: str) -> Optional[List[str]]:
        """`cls` and every class above it, read from the sources, the packages' own `test` modules included (`extra`), or
        None when a base is lost or an expression, or a class that is not a builtin was not read. For the questions about a
        metaclass, which are asked of classes a program imports from anywhere."""
        found: List[str] = []
        todo = [cls]
        while todo:
            c = todo.pop()
            if c in found:
                continue
            found.append(c)
            if c.startswith("builtins."):
                continue
            entry = self.extra.get(c) or self.classes.get(c)
            if entry is None or not self._kept(c) or entry[2] or any(b.startswith("?") for b in entry[0]):
                return None
            todo.extend(entry[0] or ["builtins.object"])
        return found

    def own_names(self, cls: str) -> Set[str]:
        """What `cls` binds itself, as `names` for a class of `classes` and from `extra` for a test module's."""
        entry = self.extra.get(cls)
        return set(entry[1]) if entry is not None else self.names(cls)

    def _kept(self, cls: str) -> bool:
        return cls.split(".", 1)[0] not in self.shadowed

    # --------------------------------------------------------------------------------------------- the hierarchy
    def ancestors(self, cls: str) -> Set[str]:
        key = ("above", cls)
        if key not in self._memo:
            seen: Set[str] = set()
            todo = list(self.bases(cls))
            while todo:
                c = todo.pop()
                if c not in seen:
                    seen.add(c)
                    todo.extend(self.bases(c))
            self._memo[key] = seen
        return self._memo[key]                                              # type: ignore[return-value]

    def descendants(self, cls: str) -> Set[str]:
        """The classes of the environment that are, or may be, below `cls`: through the bases read, and through a lost base
        named like `cls` or a class below it."""
        key = ("below", cls)
        if key not in self._memo:
            seen: Set[str] = set()
            todo = [cls]
            while todo:
                c = todo.pop()
                for child in self._children.get(c, set()) | self._lost.get(c.rsplit(".", 1)[-1], set()):
                    if child not in seen and self._kept(child):
                        seen.add(child)
                        todo.append(child)
            self._memo[key] = seen
        return self._memo[key]                                              # type: ignore[return-value]

    def mro(self, cls: str) -> Optional[List[str]]:
        """C3 over the bases read; None when it cannot be linearized."""
        key = ("mro", cls)
        if key not in self._memo:
            self._memo[key] = self._mro(cls, frozenset())
        return self._memo[key]                                              # type: ignore[return-value]

    def _mro(self, cls: str, stack: frozenset) -> Optional[List[str]]:
        if cls in stack:
            return None
        bases = self.bases(cls)
        seqs = []
        for base in bases:
            order = self._mro(base, stack | {cls})
            if order is None:
                return None
            seqs.append(list(order))
        seqs.append(list(bases))
        out = [cls]
        while True:
            seqs = [s for s in seqs if s]
            if not seqs:
                return out
            head = next((s[0] for s in seqs if not any(s[0] in t[1:] for t in seqs)), None)
            if head is None:
                return None
            out.append(head)
            for s in seqs:
                if s[0] == head:
                    s.pop(0)

    # ---------------------------------------------------------------------------------------------- the questions
    def runs(self, cls: str, name: str, owner: str) -> str:
        """The class whose `name` an instance of exactly `cls` runs, `owner` when it is `owner`'s; UNSURE when the order
        cannot be read, a class in it is lost or computes attributes (`__getattribute__`), or the walk does not reach
        `owner`."""
        order = self.mro(cls)
        if order is None or self.lost(cls):
            return UNSURE
        if any("__getattribute__" in self.names(c) for c in order if c in self.classes):
            return UNSURE
        for c in order:
            if c == owner:
                return owner
            if name in self.names(c):
                return c
        return UNSURE

    def reads_through(self, owner: str, name: str) -> bool:
        """Whether `owner`'s source does not bind `name`, itself or in a class it inherits, though every class above it was
        read: the name is reached another way (`__getattr__` handing it to a wrapped object, a stub that declares it),
        and the definition that runs is not one this scan can name."""
        entry = self.classes.get(owner)
        if entry is None or not self._kept(owner):
            return False
        above = {owner} | self.ancestors(owner)
        if any(c in self.classes and (self.lost(c) or self.classes[c][2]) for c in above):
            return False
        return not any(name in self.names(c) for c in above)

    def differs(self, owner: str, name: str) -> Optional[Tuple[str, str]]:
        """(class, why) for the first class below `owner` that may run another `name`, else None. A class differs when it, or
        a class it inherits besides `owner` and what `owner` inherits, binds the name (any such class comes before the
        definition in an order that reaches `owner`, or beside it); a class with an expression for a base differs when it
        binds the name, and one with a base the scan lost when that base is named like `owner` or a class below it (a
        lost base is read as the name it was written with, `descendants`)."""
        key = ("differs", owner, name)
        if key not in self._memo:
            self._memo[key] = self._differs(owner, name)
        return self._memo[key]                                              # type: ignore[return-value]

    def _can_reach(self, cls: str, owner: str) -> bool:
        """Whether `cls`'s top-level package can reach `owner`'s through static imports: a class with an expression base
        defined at import time in an unrelated package that never imports `owner`'s package cannot subclass `owner`.
        Always True when import info was not recorded, when both share a top-level package, or for builtins."""
        if self.imports is None:
            return True
        ctop, otop = cls.split(".", 1)[0], owner.split(".", 1)[0]
        if ctop == otop or otop == "builtins":
            return True
        key = ("reaches", ctop)
        reached = self._memo.get(key)
        if reached is None:
            seen: Set[str] = {ctop}
            todo = [ctop]
            while todo:
                cur = todo.pop()
                for nxt in self.imports.get(cur, ()):
                    if nxt not in seen:
                        seen.add(nxt)
                        todo.append(nxt)
            reached = self._memo[key] = seen
        return otop in reached                                              # type: ignore[operator]

    def _differs(self, owner: str, name: str) -> Optional[Tuple[str, str]]:
        beyond = {owner} | self.ancestors(owner)
        order = lambda c: (self.origin(c) != self.origin(owner), c)         # the defining class's own distribution first, then by name
        wild = sorted((c for c in self._wild if self._kept(c) and name in self.names(c) and c not in beyond
                       and self._can_reach(c, owner)), key=order)
        if wild:
            return wild[0], f"{wild[0]}, whose base is an expression, binds {name}"
        binders: Dict[str, str] = {}
        for cls in sorted(self.descendants(owner)):
            for c in ({cls} | self.ancestors(cls)) - beyond:
                if name in self.names(c) and self._kept(c):
                    binders.setdefault(c, cls)
        if not binders:
            return None
        c = min(binders, key=order)
        return c, f"{c} binds {name}" + (f" and {binders[c]} inherits it" if binders[c] != c else "")


# --------------------------------------------------------------------------------------------------- the scan
class _Module:
    __slots__ = ("name", "package", "names", "stars", "classes", "decorators", "deco_aliases", "imported_tops", "metas", "weak")

    def __init__(self, name: str, package: str) -> None:
        self.name, self.package = name, package
        self.names: Dict[str, str] = {}            # a name the module binds by import or alias -> the dotted name it stands for
        self.stars: List[str] = []
        self.classes: Dict[str, tuple] = {}        # qualified class -> (raw bases, names, expression, raw decorators)
        self.decorators: Dict[str, tuple] = {}     # qualified fn -> (direct, factory, added_attrs)
        self.deco_aliases: Dict[str, Tuple[str, bool]] = {}  # local name -> (target dotted, was_called)
        self.imported_tops: Set[str] = set()       # top-level modules imported anywhere in this file
        self.metas: Dict[str, str] = {}            # qualified class -> its `metaclass=` as written (`?` when not a name)
        self.weak = False                          # a package's own `test` module (SITE_IMPORTED_PARTS)


def _binds(body: List[ast.stmt], into: Set[str]) -> None:
    """The names a class body binds: its defs, assignments, nested classes, imports, in blocks of `if`, `try`, `with`,
    `for`, `while` too, and not inside a function."""
    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            into.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            if isinstance(node, ast.AnnAssign) and node.value is None:
                continue                            # `type: int` declares, it binds nothing
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if (isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "__slots__" for t in targets)
                    and isinstance(node.value, (ast.Tuple, ast.List))):
                into.update(e.value for e in node.value.elts if isinstance(e, ast.Constant) and isinstance(e.value, str))
            for target in targets:
                for sub in ast.walk(target):
                    if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Store):
                        into.add(sub.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                into.add((alias.asname or alias.name).split(".")[0])
        elif isinstance(node, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith, ast.Try)):
            for field in ("body", "orelse", "finalbody"):
                _binds(getattr(node, field, []) or [], into)
            for handler in getattr(node, "handlers", []) or []:
                _binds(handler.body, into)
        elif hasattr(ast, "TryStar") and isinstance(node, ast.TryStar):
            _binds(node.body, into)
            for handler in node.handlers:
                _binds(handler.body, into)
            _binds(node.orelse, into)
            _binds(node.finalbody, into)


def _dotted(node: ast.expr) -> Optional[str]:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        head = _dotted(node.value)
        return f"{head}.{node.attr}" if head else None
    if isinstance(node, ast.Subscript):
        return _dotted(node.value)
    return None


def _base_names(node: ast.expr, names: Optional[Dict[str, str]] = None) -> Optional[List[str]]:
    """The names a base expression may stand for: `a.B`, `B[int]`, either branch of `A if x else B`, a `namedtuple(...)`
    call (a tuple); None for any other expression."""
    if isinstance(node, ast.Starred):
        node = node.value
    text = _dotted(node)
    if text is not None:
        return [text]
    if isinstance(node, ast.IfExp):
        left, right = _base_names(node.body, names), _base_names(node.orelse, names)
        return left + right if left is not None and right is not None else None
    if isinstance(node, ast.Call):
        fn = _dotted(node.func)
        if fn:
            resolved = (names or {}).get(fn, fn)
            if resolved.rsplit(".", 1)[-1] in ("namedtuple", "NamedTuple"):
                return ["tuple"]
    return None


# Class decorators that hand back the class they are given (with methods added, or a slotted copy with the same bases).
HARMLESS_DECORATORS = frozenset((
    "dataclass", "total_ordering", "final", "runtime_checkable", "unique", "verify", "deprecated", "type_check_only",
    "attrs", "s", "define", "frozen", "mutable", "attr", "dataclass_transform", "add_metaclass", "with_metaclass",
    "register", "export", "public", "unittest.skip", "skip", "skipIf", "skipUnless", "expectedFailure", "override",
    "freeze_support", "singledispatch", "lru_cache", "cache", "disable_cache",
    # each returns the class it is given, after registering it or adding to it (read in Django, Celery, jmespath)
    "method_decorator", "register_lookup", "deconstructible", "register_type", "html_safe", "global_enum",
    "override_settings", "modify_settings", "register_drainer", "with_str_method", "with_repr_method",
    "with_unique_field"))


def _own_body_nodes(body: List[ast.stmt]):
    """AST nodes in `body` without descending into nested functions, classes or lambdas."""
    todo = list(body)
    while todo:
        node = todo.pop()
        yield node
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            todo.extend(ast.iter_child_nodes(node))


def _decorator_param(fn: ast.FunctionDef, is_method: bool) -> Optional[str]:
    """The parameter that receives the class when `fn` is applied directly as `@fn`."""
    params = fn.args.posonlyargs + fn.args.args
    if is_method:
        if not any((_dotted(d) or "").rsplit(".", 1)[-1] == "staticmethod" for d in fn.decorator_list):
            params = params[1:]
    return params[0].arg if params else None


def _partial_target(expr: ast.expr) -> Optional[str]:
    if isinstance(expr, ast.Call) and (_dotted(expr.func) or "").rsplit(".", 1)[-1] == "partial" and expr.args:
        if isinstance(expr.args[0], ast.Name):
            return expr.args[0].id
    return None


def _analyze_decorator(fn: ast.FunctionDef, is_method: bool,
                       allow_nested: bool = True) -> Optional[Tuple[bool, bool, Set[str]]]:
    """Whether `fn` preserves the class's bases when used as `@fn` (direct) or `@fn(...)` (factory), and any literal
    attributes it assigns on the class. Returns `(direct, factory, added_attrs)` or None when not proven base-preserving."""
    nested_direct: Dict[str, Set[str]] = {}
    if allow_nested:
        for node in _own_body_nodes(fn.body):
            if isinstance(node, ast.FunctionDef):
                inner = _analyze_decorator(node, False, allow_nested=False)
                if inner and inner[0]:
                    nested_direct[node.name] = inner[2]
    param = _decorator_param(fn, is_method)
    returns: List[ast.Return] = []
    added: Set[str] = set()
    param_safe = param is not None
    for node in _own_body_nodes(fn.body):
        if param_safe:
            if isinstance(node, ast.Name) and node.id == param and isinstance(node.ctx, (ast.Store, ast.Del)):
                param_safe = False
            elif isinstance(node, ast.Attribute) and isinstance(node.ctx, (ast.Store, ast.Del)):
                if node.attr == "__bases__":
                    param_safe = False
                elif isinstance(node.value, ast.Name) and node.value.id == param and isinstance(node.ctx, ast.Store):
                    added.add(node.attr)
            elif isinstance(node, ast.Call):
                callee = (_dotted(node.func) or "").rsplit(".", 1)[-1]
                if (callee in ("setattr", "delattr") and node.args
                        and isinstance(node.args[0], ast.Name) and node.args[0].id == param):
                    if len(node.args) < 2 or not isinstance(node.args[1], ast.Constant) or not isinstance(node.args[1].value, str):
                        param_safe = False
                    elif node.args[1].value == "__bases__":
                        param_safe = False
                    elif callee == "setattr":
                        added.add(node.args[1].value)
        if isinstance(node, ast.Return):
            returns.append(node)
    if not returns:
        return None
    direct_count, factory_count = 0, 0
    for ret in returns:
        val = ret.value
        if val is None:
            return None
        if param_safe and isinstance(val, ast.Name) and val.id == param:
            direct_count += 1
        elif (param_safe and isinstance(val, ast.Call) and isinstance(val.func, ast.Name)
              and val.func.id in nested_direct and val.args
              and isinstance(val.args[0], ast.Name) and val.args[0].id == param):
            added.update(nested_direct[val.func.id])
            direct_count += 1
        elif isinstance(val, ast.Name) and val.id in nested_direct:
            added.update(nested_direct[val.id])
            factory_count += 1
        elif (pt := _partial_target(val)) is not None and (pt in nested_direct or (param_safe and pt == fn.name)):
            if pt in nested_direct:
                added.update(nested_direct[pt])
            factory_count += 1
        else:
            return None
    direct = direct_count > 0
    factory = factory_count > 0
    if not direct and not factory:
        return None
    return direct, factory, added


def _decorated_bases(node: ast.ClassDef) -> Tuple[List[str], List[Tuple[Optional[str], bool]]]:
    """(the bases a decorator adds, unresolved decorators as `(dotted_name, is_call)`): `@_simple_enum(Enum)` builds an
    enum class from the one written; decorators not in `HARMLESS_DECORATORS` are checked against scanned functions."""
    added: List[str] = []
    pending: List[Tuple[Optional[str], bool]] = []
    for deco in node.decorator_list:
        call = deco if isinstance(deco, ast.Call) else None
        dotted = _dotted(call.func if call else deco)
        name = (dotted or "").rsplit(".", 1)[-1]
        if name == "_simple_enum":
            first = _dotted(call.args[0]) if call and call.args else None
            added.append(first or "Enum")
        elif name not in HARMLESS_DECORATORS:
            pending.append((dotted, call is not None))
    return added, pending


def _walk_module(mod: _Module, tree: ast.Module) -> None:
    """The module's own bindings (imports, aliases of a name to a dotted one), its classes and its decorators."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                mod.imported_tops.add(alias.name.split(".", 1)[0])
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            mod.imported_tops.add(node.module.split(".", 1)[0])

    def visit(body: List[ast.stmt], prefix: str, top: bool) -> None:
        for node in body:
            if isinstance(node, ast.ClassDef):
                qualified = f"{prefix}{node.name}"
                bases: List[str] = []
                expression = False
                for base in node.bases:
                    found = _base_names(base, mod.names)
                    if found is None:
                        expression = True
                    else:
                        bases.extend(found)
                if any(isinstance(k, ast.keyword) and k.arg is None for k in node.keywords):
                    expression = True       # class C(**kwargs)
                added, pending = _decorated_bases(node)
                bases.extend(added)
                names: Set[str] = set()
                _binds(node.body, names)
                mod.classes[qualified] = (bases, sorted(names), expression, pending)
                for keyword in node.keywords:
                    if keyword.arg == "metaclass":
                        mod.metas[qualified] = _dotted(keyword.value) or UNSURE
                visit(node.body, qualified + ".", False)
            elif isinstance(node, ast.FunctionDef):
                if any((_dotted(d) or "").rsplit(".", 1)[-1] == "overload" for d in node.decorator_list):
                    continue
                qual = f"{prefix}{node.name}"
                info = _analyze_decorator(node, not top)
                if info is not None:
                    mod.decorators[qual] = info
                else:
                    mod.decorators.pop(qual, None)
            elif isinstance(node, ast.Import) and top:
                for alias in node.names:
                    if alias.asname:
                        mod.names[alias.asname] = alias.name
                    else:
                        head = alias.name.split(".")[0]
                        mod.names.setdefault(head, head)
            elif isinstance(node, ast.ImportFrom) and top:
                source = node.module or ""
                if node.level:
                    parts = mod.package.split(".") if mod.package else []
                    parts = parts[:len(parts) - (node.level - 1)] if node.level > 1 else parts
                    source = ".".join(p for p in [*parts, source] if p)
                for alias in node.names:
                    if alias.name == "*":
                        mod.stars.append(source)
                    else:
                        mod.names[alias.asname or alias.name] = f"{source}.{alias.name}" if source else alias.name
            elif isinstance(node, ast.Assign) and top and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                target = node.targets[0].id
                if isinstance(node.value, (ast.Name, ast.Attribute)):
                    text = _dotted(node.value)
                    if text and target not in mod.names:
                        mod.names[target] = text        # `Alias = pkg.Class`
                elif isinstance(node.value, ast.Call):
                    fn = _dotted(node.value.func)
                    if fn and fn.rsplit(".", 1)[-1] == "partial" and node.value.args:
                        arg0 = _dotted(node.value.args[0])
                        if arg0 and target not in mod.deco_aliases:
                            mod.deco_aliases[target] = (arg0, False)
                    elif fn and target not in mod.deco_aliases:
                        mod.deco_aliases[target] = (fn, True)
            elif isinstance(node, (ast.If, ast.Try, ast.With)) and top:
                for field in ("body", "orelse", "finalbody"):
                    visit(getattr(node, field, []) or [], prefix, True)
                for handler in getattr(node, "handlers", []) or []:
                    visit(handler.body, prefix, True)

    visit(tree.body, f"{mod.name}.", True)


def _module_name(root: Path, path: Path, skipped=SKIPPED_PARTS) -> Optional[Tuple[str, str]]:
    rel = path.relative_to(root).with_suffix("")
    parts = list(rel.parts)
    if any(p in skipped or not (p.isidentifier()) for p in parts):
        return None
    package = parts[:-1] if parts[-1] != "__init__" else parts[:-1]
    if parts[-1] == "__init__":
        parts = parts[:-1]
    if not parts:
        return None
    return ".".join(parts), ".".join(package)


def _parse(path: Path) -> Optional[ast.Module]:
    try:
        if path.stat().st_size > MAX_BYTES:
            return None
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            return ast.parse(path.read_bytes())
    except (OSError, SyntaxError, ValueError, RecursionError, MemoryError):
        return None


def scan(site_dirs: Iterable[str], stdlib_dirs: Iterable[str], python_version: str,
         labels: Optional[Dict[str, str]] = None) -> EnvClasses:
    """Read every source file of the environment's folders. `labels` names the distribution a top-level module is from."""
    modules: Dict[str, _Module] = {}
    origins: Dict[str, str] = dict(labels or {})
    seen_dirs: Set[str] = set()
    for kind, folders in (("stdlib", stdlib_dirs), ("site", site_dirs)):
        for folder in folders:
            root = Path(folder)
            if str(root.resolve()) in seen_dirs or not root.is_dir():
                continue
            seen_dirs.add(str(root.resolve()))
            skipped = SKIPPED_PARTS if kind == "stdlib" else SKIPPED_PARTS - SITE_IMPORTED_PARTS
            for base, dirs, files in os.walk(root):
                dirs[:] = sorted(d for d in dirs if d not in skipped and not d.endswith((".dist-info", ".egg-info"))
                                 and (d.isidentifier()))
                for name in sorted(files):
                    if not name.endswith(".py"):
                        continue
                    path = Path(base, name)
                    found = _module_name(root, path, skipped)
                    if found is None or found[0] in modules:
                        continue            # the first on the path wins, as for an import
                    tree = _parse(path)
                    if tree is None:
                        continue
                    mod = _Module(*found)
                    mod.weak = bool(SITE_IMPORTED_PARTS & set(found[0].split(".")))
                    _walk_module(mod, tree)
                    modules[mod.name] = mod
                    top = mod.name.split(".", 1)[0]
                    origins.setdefault(top, f"Python {python_version}'s standard library" if kind == "stdlib" else top)
    env = _resolve({name: m for name, m in modules.items() if not m.weak}, origins, python_version)
    if any(m.weak for m in modules.values()):
        # the weak modules' classes are resolved with every module read, the rest as they were without them
        every = _resolve(modules, origins, python_version)
        env.extra = {c: entry for c, entry in every.classes.items()
                     if c not in env.classes or entry[0] != env.classes[c][0]}
        env.metas.update({c: meta for c, meta in every.metas.items() if c in env.extra})
    return env


# The names `typing` gives to classes (`typing.MutableMapping[str, str]` as a base is `collections.abc.MutableMapping`).
TYPING_ALIASES = {f"typing.{name}": target for name, target in {
    "List": "builtins.list", "Dict": "builtins.dict", "Set": "builtins.set", "FrozenSet": "builtins.frozenset",
    "Tuple": "builtins.tuple", "Type": "builtins.type", "Deque": "collections.deque",
    "DefaultDict": "collections.defaultdict", "OrderedDict": "collections.OrderedDict", "Counter": "collections.Counter",
    "ChainMap": "collections.ChainMap", "AbstractSet": "collections.abc.Set", **{name: f"collections.abc.{name}" for name in (
        "Mapping", "MutableMapping", "Sequence", "MutableSequence", "MutableSet", "Iterable", "Iterator", "Collection",
        "Container", "Hashable", "Sized", "Reversible", "Callable", "Awaitable", "Coroutine", "AsyncIterable",
        "AsyncIterator", "Generator", "AsyncGenerator", "KeysView", "ValuesView", "ItemsView", "MappingView")}}.items()}


def _resolve(modules: Dict[str, _Module], origins: Dict[str, str], version: str) -> EnvClasses:
    all_classes = {q: (m, c) for m in modules.values() for q, c in m.classes.items()}
    all_decorators = {q: info for m in modules.values() for q, info in m.decorators.items()}

    def lookup(dotted: str, depth: int = 0) -> Optional[str]:
        """The class a dotted name stands for: a class of a module, through re-exports (`from x import Y`, aliases, star
        imports), or a name outside what was read (kept as written when it names a module that was not read: a compiled
        module's class)."""
        if depth > 8:
            return None
        if dotted in all_classes:
            return dotted
        parts = dotted.split(".")
        for cut in range(len(parts) - 1, 0, -1):
            module = modules.get(".".join(parts[:cut]))
            if module is None:
                continue
            rest = parts[cut:]
            head = rest[0]
            if f"{module.name}.{'.'.join(rest)}" in all_classes:
                return f"{module.name}.{'.'.join(rest)}"
            if head in module.names:
                target = module.names[head]
                if target != dotted:
                    return lookup(".".join([target, *rest[1:]]), depth + 1)
            for star in module.stars:
                if star in modules:
                    found = lookup(f"{star}.{'.'.join(rest)}", depth + 1)
                    if found:
                        return found
            return None
        return dotted if parts[0] not in {m.split(".", 1)[0] for m in modules} else None

    def resolve_text(qualified: str, module: _Module, text: str) -> str:
        """The class a base (or metaclass) written `text` in the class `qualified` stands for, or `?text` when it is lost."""
        head, _, tail = text.partition(".")
        found: Optional[str] = None
        # a class nested in the one being defined, or in an enclosing class, or the module's own
        scope = qualified.rsplit(".", 1)[0]
        while scope and found is None:
            candidate = f"{scope}.{head}"
            if candidate in all_classes and (candidate != qualified):
                found = lookup(f"{candidate}.{tail}" if tail else candidate)
            scope = scope.rsplit(".", 1)[0] if "." in scope and scope != module.name else ""
        if found is None and head in module.names:
            found = lookup(".".join([module.names[head], *([tail] if tail else [])]))
        if found is None:
            for star in module.stars:
                if star in modules:
                    found = lookup(f"{star}.{text}")
                    if found:
                        break
        if found is None and not tail and hasattr(builtins, head) and head not in module.names:
            found = f"builtins.{head}"
        if found is None and text in ("TypedDict", "typing.TypedDict", "NamedTuple", "typing.NamedTuple"):
            found = "builtins.dict" if text.endswith("TypedDict") else "builtins.tuple"
        if found is None and tail and head in module.names:
            found = lookup(f"{module.names[head]}.{tail}")
        if found is None:
            alias = TYPING_ALIASES.get(".".join([module.names.get(head, head), *([tail] if tail else [])]))
            if alias:
                found = alias if alias.startswith("builtins.") else lookup(alias)
        return found if found else f"?{text}"

    resolved_bases: Dict[str, List[str]] = {}
    for qualified, (module, (raw, _names, _expression, _pending)) in all_classes.items():
        resolved_bases[qualified] = [resolve_text(qualified, module, text) for text in raw]
    metas: Dict[str, str] = {}
    for module in modules.values():
        for qualified, text in module.metas.items():
            metas[qualified] = text if text == UNSURE else resolve_text(qualified, module, text)

    def lookup_decorator(dotted: str, is_call: bool, depth: int = 0) -> Optional[Set[str]]:
        if depth > 8:
            return None
        if dotted in all_decorators:
            direct, factory, added = all_decorators[dotted]
            return added if (factory if is_call else direct) else None
        if dotted.rsplit(".", 1)[-1] in HARMLESS_DECORATORS:
            return set()
        owner, _, attr = dotted.rpartition(".")
        if owner in resolved_bases:
            seen, todo = {owner}, list(resolved_bases[owner])
            while todo:
                base = todo.pop()
                if base.startswith("?") or base in seen:
                    continue
                seen.add(base)
                cand = f"{base}.{attr}"
                if cand in all_decorators:
                    direct, factory, added = all_decorators[cand]
                    return added if (factory if is_call else direct) else None
                todo.extend(resolved_bases.get(base, ()))
        parts = dotted.split(".")
        for cut in range(len(parts) - 1, 0, -1):
            module = modules.get(".".join(parts[:cut]))
            if module is None:
                continue
            rest = parts[cut:]
            head = rest[0]
            if len(rest) == 1 and head in module.deco_aliases:
                return resolve_decorator(module, head, is_call, depth + 1)
            if head in module.names:
                target = module.names[head]
                nxt = ".".join([target, *rest[1:]])
                if nxt != dotted and target != head:
                    return resolve_decorator(module, nxt, is_call, depth + 1)
            for star in module.stars:
                if star in modules:
                    got = lookup_decorator(f"{star}.{'.'.join(rest)}", is_call, depth + 1)
                    if got is not None:
                        return got
            return None
        return None

    def resolve_decorator(module: _Module, text: str, is_call: bool, depth: int = 0) -> Optional[Set[str]]:
        if depth > 8:
            return None
        if text.rsplit(".", 1)[-1] in HARMLESS_DECORATORS:
            return set()
        head, _, tail = text.partition(".")
        if not tail and head in module.deco_aliases:
            target, was_called = module.deco_aliases[head]
            if was_called:
                return resolve_decorator(module, target, True, depth + 1) if not is_call else None
            return resolve_decorator(module, target, is_call, depth + 1)
        got = lookup_decorator(f"{module.name}.{text}", is_call, depth + 1)
        if got is not None:
            return got
        if head in module.names:
            got = lookup_decorator(".".join([module.names[head], *([tail] if tail else [])]), is_call, depth + 1)
            if got is not None:
                return got
        for star in module.stars:
            if star in modules:
                got = lookup_decorator(f"{star}.{text}", is_call, depth + 1)
                if got is not None:
                    return got
        return None

    classes: Dict[str, tuple] = {}
    for qualified, (module, (_raw, names, expression, pending)) in all_classes.items():
        bound = set(names)
        for deco_text, is_call in pending:
            if deco_text is None:
                expression = True
            else:
                extra = resolve_decorator(module, deco_text, is_call)
                if extra is None:
                    expression = True
                elif extra:
                    bound.update(extra)
        classes[qualified] = (resolved_bases[qualified], sorted(bound), expression)

    imports_map: Dict[str, Set[str]] = {}
    for module in modules.values():
        top = module.name.split(".", 1)[0]
        imports_map.setdefault(top, set()).update(module.imported_tops - {top})
    return EnvClasses(classes, origins, version, imports={k: sorted(v) for k, v in imports_map.items()}, metas=metas)


# ---------------------------------------------------------------------------------------------------- the cache
def _to_json(env: EnvClasses) -> dict:
    data: dict = {"version": VERSION, "python": env.version, "origins": env.origins,
                  "classes": {c: [b, n, int(e)] for c, (b, n, e) in env.classes.items()}}
    if env.imports is not None:
        data["imports"] = {k: sorted(v) for k, v in env.imports.items()}
    data["metas"] = env.metas
    data["extra"] = {c: [b, n, int(e)] for c, (b, n, e) in env.extra.items()}
    return data


def _from_json(data: dict) -> EnvClasses:
    return EnvClasses({c: (b, n, bool(e)) for c, (b, n, e) in data["classes"].items()}, data["origins"], data["python"],
                      imports=data.get("imports"), metas=data.get("metas"),
                      extra={c: (b, n, bool(e)) for c, (b, n, e) in data.get("extra", {}).items()})


_LOADED: Dict[str, EnvClasses] = {}


def _labels(described: Dict) -> Dict[str, str]:
    """The distribution (and version) each top-level module of the site folders is from."""
    from contextcloud.external import Environment
    env = Environment.from_description(described)
    return {top: f"{dist.name} {dist.version}" for dist in env.dists.values() for top in dist.tops}


def load(described: Dict, labels: Optional[Dict[str, str]] = None) -> Optional[EnvClasses]:
    """The environment's classes for an index's `environment` description (external.Environment.describe), from the cache
    when the environment is as it was, else read and cached. None when the description names no folder."""
    site, stdlib = described.get("site_dirs", []), described.get("stdlib_dirs", [])
    version = described.get("python_version", "")
    if not site and not stdlib:
        return None
    key = fingerprint(site, stdlib, version)
    if key in _LOADED:
        return _LOADED[key]
    path = cache_dir() / f"envclasses-{key}.json.gz"
    env: Optional[EnvClasses] = None
    try:
        env = _from_json(json.loads(gzip.decompress(path.read_bytes())))
    except (OSError, ValueError, KeyError, EOFError):
        env = None
    if env is None:
        env = scan(site, stdlib, version, labels or _labels(described))
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(f".tmp{os.getpid()}")
            tmp.write_bytes(gzip.compress(json.dumps(_to_json(env)).encode(), 3))
            tmp.replace(path)
        except OSError:
            pass
    _LOADED[key] = env
    return env
