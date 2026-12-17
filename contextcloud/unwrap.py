"""Calls whose answer Jedi gives as a wrapper or a stub, mapped to what runs.

Four rules, each run after certification (`store.certify_full` and `incremental.State.certify` call `apply`) over the
calls it concerns, and each owning those rows: a pass writes every such row's answer from the raw columns, so a row that
was certain and no longer qualifies goes back to what certification gave it.

1. **Stub-only QuerySet.** Jedi's Django plugin resolves `Model.objects.<m>` and a QuerySet chain to
   `django.db.models.query._BaseQuerySet.<m>`, a class that exists only in a stub inside Jedi's own folder, and
   certification makes the call unknown (`synthetic`). What runs is `QuerySet.<m>` (the manager's generated method
   forwards to it by `functools.wraps`), or `BaseManager.<m>` for the names BaseManager defines itself. The call is

   - *certain* when the receiver chain starts at `<Model>.objects`, every call in the chain is a QuerySet method that
     returns a QuerySet, and `Model` is proved to use the default Manager: its method resolution order is the
     workspace's classes up to `django.db.models.Model`, and none of them declares a manager (a class-level name
     whose value may be one, `objects` or any other name, a `from_queryset` result, an `as_manager` result, a name
     written to the class from outside), so `ModelBase` gave it `objects = Manager()` and the queryset is a `QuerySet`.
   - *likely* (heuristic, the runtime method as candidate) when the receiver is `<Model>.objects` and the proof fails
     (a manager the rule below does not prove, a base from a package), since a custom manager rarely overrides the method
     Jedi named;
   - *certain* too when the nearest class that declares a manager says exactly `objects = Y()`, `Y` being Django's
     `Manager` or a workspace chain of single-base subclasses of it, none decorated or written from outside, and none
     defining `get_queryset`, the method called or a QuerySet method in the chain (`MANAGER_HOOKS`);
   - otherwise unknown as before, with the runtime method offered as the candidate. A related manager (`project.check_set`,
     a many-to-many `tags`) is never certified: its methods are overridden by the generated related manager class.

   The same stub holds `django.urls.conf.include`; a stub-only module function that the installed package defines once
   is certified under its own name (`MODULE_STUBS`).

2. **functools.partial.** A call through a name bound exactly once at module level to `functools.partial(f, ...)`,
   with `f` a function the module binds once, targets `f` (Django's `path = partial(_path, Pattern=RoutePattern)`).
   Value flow reads the same partial as a value (`valueflow`, kind `partial`) and answers a call through it with `f`
   too, so the two agree; this one is for the call graph, where Jedi gives no answer for calling a partial.

3. **Classmethods and staticmethods through the class.** `Cls.m()`, with `Cls` a class bound once, and `m` the first
   definition in `Cls`'s method resolution order, decorated `classmethod`, `staticmethod` or Django's
   `classonlymethod`, targets that function, where Jedi answers `builtins.classmethod.__get__` (`descriptor`). A
   receiver that is a parameter (`cls.m()`) is not followed: the class it holds may be a subclass, which the
   `overridable` rule judges. The rule does not apply when a write to the class or its bases from outside may change `m`
   (`patched`).

4. **Related managers.** `topic.entry_set.order_by(...)`, a many-to-many `channel.checks.add(...)`: Jedi has no type for a
   reverse accessor, and types a many-to-many one as a class only its plugin's stub has. `relatedmanagers` reads the
   workspace's `ForeignKey` and `ManyToManyField` fields and Django's own related manager classes, and makes the call
   certain, likely or unknown with a note saying how far it got (its docstring has the rules).

Two more rules run in their own modules, after `urlconf`: `adminsite.py` types `admin.site.register(...)` and `viewrequest.py`
types `request.GET.get(...)` and `request.user.has_perm(...)` in a routed or decorated view or a class view's methods, each by
the framework's role for the object and not by Jedi. Their notes start `unwrapped: admin site` and `unwrapped: view request`,
and this module leaves a row with such a note to them.

The classes and modules of packages are read from their source in the environment (`Outside`), never imported.
"""
from __future__ import annotations

import ast
import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from contextcloud import sourcetext
from contextcloud.syntax import ANY_ATTRIBUTE
from contextcloud import pyparse

QUERYSET = "django.db.models.query.QuerySet"
BASE_MANAGER = "django.db.models.manager.BaseManager"
MODEL = "django.db.models.base.Model"
MODEL_EXPORT = "django.db.models.Model"      # where `models.Model` is read from; the package's star imports hide its home
STUB_CLASSES = ("django.db.models.query._BaseQuerySet",)
# A stub-only module function the installed package defines once under the same name. Small and explicit.
MODULE_STUBS = ("django.urls.conf.include",)

# The QuerySet methods that return a QuerySet: a chain through them is still a QuerySet.
QUERYSET_RETURNS = frozenset((
    "filter", "exclude", "all", "order_by", "annotate", "alias", "select_related", "prefetch_related", "distinct", "values",
    "values_list", "only", "defer", "reverse", "none", "using", "select_for_update", "union", "intersection", "difference",
    "extra", "complex_filter", "dates", "datetimes"))
# The public QuerySet methods Django's managers and querysets share across 3.2 to 6.x (async variants left out).
QUERYSET_METHODS = QUERYSET_RETURNS | frozenset((
    "get", "create", "bulk_create", "bulk_update", "get_or_create", "update_or_create", "count", "in_bulk", "iterator",
    "latest", "earliest", "first", "last", "aggregate", "exists", "update", "delete", "explain", "raw", "contains"))
# `BaseManager._get_queryset_methods` copies each public QuerySet method but those marked `queryset_only` (`delete`)
# onto the manager, except these, which BaseManager defines itself.
MANAGER_OWN = frozenset(("all",))
MANAGER_COPIED = (QUERYSET_METHODS - {"delete"}) - MANAGER_OWN

# What a class-level assignment may be and still not be a manager: a field. Anything else a call returns, or a name
# that may hold a manager, makes the model's manager unproven.
NOT_A_MANAGER = ("django.db.models.fields", "django.contrib.contenttypes.fields", "django.contrib.gis.db.models.fields",
                 "django.contrib.postgres.fields", "django.contrib.postgres.search", "builtins.")
NOT_THESE = ("builtins.classmethod", "builtins.staticmethod", "builtins.property", "builtins.type", "builtins.object",
             "builtins.getattr")
MANAGER_NAMES = frozenset(("objects", "_default_manager", "_base_manager"))
MANAGER = "django.db.models.manager.Manager"
# Names a Manager subclass may define that change what a copied QuerySet method runs on, or which method runs.
MANAGER_HOOKS = frozenset(("get_queryset", "_queryset_class", "__getattr__", "__getattribute__", "__class__",
                           "__init_subclass__", "_get_queryset_methods", "from_queryset"))
DESCRIPTOR_DECORATORS = frozenset(("classmethod", "staticmethod", "classonlymethod"))
DESCRIPTOR_TARGETS = ("builtins.classmethod", "builtins.staticmethod", "django.utils.decorators.classonlymethod")
UNWRAPPED = "unwrapped"


# -- package source, read and never imported -------------------------------------------------------------------------

class Outside:
    """Module-level facts read from source files under some folders (the workspace, then the environment's
    site-packages), by `ast`."""

    def __init__(self, folders: List[str]) -> None:
        self.folders = folders
        self._trees: Dict[str, Optional[Tuple[ast.Module, bool]]] = {}
        self._bindings: Dict[Tuple[str, int], Dict[str, list]] = {}

    def tree(self, module: str) -> Optional[Tuple[ast.Module, bool]]:
        """The parsed module and whether its file is a package's `__init__`; None when no folder holds it."""
        if module in self._trees:
            return self._trees[module]
        found = None
        parts = module.split(".")
        for folder in self.folders:
            for path, is_package in ((Path(folder, *parts[:-1], parts[-1] + ".py"), False),
                                     (Path(folder, *parts, "__init__.py"), True)):
                if path.is_file():
                    try:
                        found = (pyparse.parse(sourcetext.text(path, "replace")), is_package)
                    except (SyntaxError, ValueError, OSError):
                        found = None
                    break
            if found:
                break
        self._trees[module] = found
        return found

    def exists(self, module: str) -> bool:
        return self.tree(module) is not None

    def _scan(self, body: list, into: Dict[str, list]) -> None:
        for stmt in body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                into.setdefault(stmt.name, []).append(("def", stmt))
            elif isinstance(stmt, ast.Assign):
                for target in stmt.targets:
                    for name in _target_names(target):
                        into.setdefault(name, []).append(("assign", stmt if target is stmt.targets[0] and isinstance(
                            target, ast.Name) and len(stmt.targets) == 1 else None))
            elif isinstance(stmt, (ast.AnnAssign, ast.AugAssign)):
                for name in _target_names(stmt.target):
                    into.setdefault(name, []).append(("assign", stmt if isinstance(stmt, ast.AnnAssign) and stmt.value
                                                      is not None and isinstance(stmt.target, ast.Name) else None))
            elif isinstance(stmt, ast.Import):
                for alias in stmt.names:
                    bound = alias.asname or alias.name.split(".")[0]
                    into.setdefault(bound, []).append(("import", (alias.name if alias.asname else bound, None, 0)))
            elif isinstance(stmt, ast.ImportFrom):
                for alias in stmt.names:
                    if alias.name == "*":
                        into.setdefault("*", []).append(("star", (stmt.module, stmt.level)))
                    else:
                        into.setdefault(alias.asname or alias.name, []).append(
                            ("from", (stmt.module, alias.name, stmt.level)))
            elif isinstance(stmt, ast.Delete):
                for target in stmt.targets:
                    for name in _target_names(target):
                        into.setdefault(name, []).append(("del", None))
            elif isinstance(stmt, (ast.For, ast.AsyncFor)):
                for name in _target_names(stmt.target):
                    into.setdefault(name, []).append(("loop", None))
                self._scan(stmt.body + stmt.orelse, into)
            elif isinstance(stmt, (ast.If, ast.While)):
                self._scan(stmt.body + stmt.orelse, into)
            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                for item in stmt.items:
                    if item.optional_vars is not None:
                        for name in _target_names(item.optional_vars):
                            into.setdefault(name, []).append(("with", None))
                self._scan(stmt.body, into)
            elif isinstance(stmt, ast.Try) or type(stmt).__name__ == "TryStar":
                self._scan(stmt.body + stmt.orelse + stmt.finalbody, into)
                for handler in stmt.handlers:
                    if handler.name:
                        into.setdefault(handler.name, []).append(("except", None))
                    self._scan(handler.body, into)
            elif isinstance(stmt, ast.Match):
                for case in stmt.cases:
                    self._scan(case.body, into)
                    into.setdefault("*", []).append(("match", None))
            elif isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.NamedExpr):
                into.setdefault(stmt.value.target.id, []).append(("assign", None))

    def bindings(self, module: str, name: str, cls: Optional[ast.ClassDef] = None) -> Optional[list]:
        """Every binding of `name` at the top level of `module` (or of the body of `cls`): ("def", node), ("assign",
        node or None), ("from", (module, name, level)), ("import", ...), ("star", ...), ... None when the module is
        not found. A star import or a `match` is listed under "*"."""
        found = self.tree(module)
        if found is None:
            return None
        body = cls.body if cls is not None else found[0].body
        key = (module, id(body))
        table = self._bindings.get(key)
        if table is None:
            table = {}
            self._scan(body, table)
            self._bindings[key] = table
        return list(table.get(name, [])) + (list(table.get("*", [])) if cls is None else [])

    def absolute(self, module: str, level: int, target: Optional[str]) -> Optional[str]:
        if not level:
            return target
        found = self.tree(module)
        if found is None:
            return None
        package = module if found[1] else module.rpartition(".")[0]
        parts = package.split(".") if package else []
        if level - 1 > len(parts):
            return None
        base = parts[:len(parts) - (level - 1)]
        return ".".join(base + ([target] if target else []))

    def canonical(self, module: str, name: str, depth: int = 0):
        """Where `module.name` is defined, following `from x import name` through packages: (module, name, kind, node)
        with kind "def" or "assign" for the one binding, or None when the name is bound more or less than once, or its
        source is not found."""
        if depth > 8:
            return None
        found = self.bindings(module, name)
        if not found or len(found) != 1:
            return None
        kind, node = found[0]
        if kind == "from":
            source, original, level = node
            source = self.absolute(module, level, source)
            if source is None:
                return None
            if self.exists(source):
                return self.canonical(source, original, depth + 1)
            return None
        if kind in ("def", "assign") and node is not None:
            return (module, name, kind, node)
        return None

    def split(self, dotted: str):
        """(module, rest) for the longest prefix of `dotted` that is a module found in the folders."""
        parts = dotted.split(".")
        for end in range(len(parts), 0, -1):
            module = ".".join(parts[:end])
            if self.exists(module):
                return module, parts[end:]
        return None, parts

    def class_def(self, dotted: str):
        """(module, class name, ClassDef) of the class `dotted` names, followed through re-exports."""
        module, rest = self.split(dotted)
        if module is None or len(rest) != 1:
            return None
        found = self.canonical(module, rest[0])
        if found is None or found[2] != "def" or not isinstance(found[3], ast.ClassDef):
            return None
        return found[0], found[1], found[3]

    def class_bases(self, module: str, node: ast.ClassDef) -> Optional[List[str]]:
        """The dotted names of a class's bases, as `module` binds them; None when one is not a name that resolves."""
        out = []
        for base in node.bases:
            while isinstance(base, ast.Subscript):
                base = base.value
            dotted = self.dotted_name(module, base)
            if dotted is None:
                return None
            out.append(dotted)
        if any(isinstance(k, ast.keyword) and k.arg is None for k in node.keywords):
            return None
        return out

    def dotted_name(self, module: str, expr) -> Optional[str]:
        """The absolute dotted name an expression of Names and attributes reads at module level of `module`, through
        its one import or definition; a builtin name is `builtins.<name>`."""
        parts = []
        while isinstance(expr, ast.Attribute):
            parts.append(expr.attr)
            expr = expr.value
        if not isinstance(expr, ast.Name):
            return None
        parts.append(expr.id)
        parts.reverse()
        found = self.bindings(module, parts[0])
        if found is None:
            return None
        if not found:
            import builtins
            return f"builtins.{'.'.join(parts)}" if hasattr(builtins, parts[0]) and len(parts) == 1 else None
        if len(found) != 1:
            return None
        kind, node = found[0]
        if kind == "def":
            return ".".join([f"{module}.{parts[0]}", *parts[1:]])
        if kind == "from":
            source, original, level = node
            source = self.absolute(module, level, source)
            return None if source is None else ".".join([f"{source}.{original}", *parts[1:]])
        if kind == "import":
            return ".".join([node[0], *parts[1:]])
        return None


def _target_names(target) -> List[str]:
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, (ast.Tuple, ast.List)):
        return [n for t in target.elts for n in _target_names(t)]
    if isinstance(target, ast.Starred):
        return _target_names(target.value)
    return []


# -- the context a pass reads ---------------------------------------------------------------------------------------

class _Context:
    def __init__(self, db: sqlite3.Connection, tier: str, root: Optional[str]) -> None:
        from contextcloud import store
        self.db, self.tier = db, tier
        view = "working" if tier == "working" else "saved"
        self.sym_view = "working_symbols" if view == "working" else "(SELECT * FROM symbols WHERE tier = 'saved')"
        self.edge_view = "working_edges" if view == "working" else "(SELECT * FROM edges WHERE tier = 'saved')"
        self.flow_view = "working_flows" if view == "working" else "(SELECT * FROM flows WHERE tier = 'saved')"
        self.modules = {row[0] for row in db.execute(
            "SELECT module FROM files WHERE tier = 'saved' UNION SELECT module FROM files WHERE tier = ?", (view,))}
        self.module_of = dict(db.execute("SELECT file, module FROM files WHERE tier = 'saved'"))
        self.module_of.update(db.execute("SELECT file, module FROM files WHERE tier = ?", (view,)))
        self.classes = {row[0] for row in db.execute(f"SELECT symbol FROM {self.sym_view} WHERE symbol_kind = 'class'")}
        overloads = dict(db.execute(
            f"SELECT subject, count(*) FROM {self.edge_view} WHERE kind = 'decorated_by' AND target IN (?, ?) GROUP BY subject",
            store.OVERLOAD))
        self.names = store._Names(db, self.sym_view, self.edge_view, self.flow_view, self.modules, self.classes, overloads)
        meta = dict(db.execute("SELECT key, value FROM meta"))
        self.meta = meta
        try:
            self.sites = [d for d in json.loads(meta.get("environment", "{}")).get("site_dirs", [])]
        except ValueError:
            self.sites = []
        self.outside = Outside(([root] if root else []) + self.sites)
        self.python_version = meta.get("python_version")
        self._parents: Optional[Dict[str, list]] = None
        self._written: Optional[Dict[str, Set[str]]] = None
        self._mros: Dict[str, Optional[List[str]]] = {}
        self._decorators: Optional[Dict[str, List[Optional[str]]]] = None
        self._manager_declared: Dict[str, bool] = {}
        self._distribution: Dict[str, Optional[tuple]] = {}
        self.symbol_exists_cache: Dict[str, bool] = {}
        self._first_parameters: Optional[Dict[str, str]] = None

    # -- tables read lazily
    def bases(self) -> Dict[str, list]:
        if self._parents is None:
            self._parents = {}
            for child, target, resolution, line, col in self.db.execute(
                    f"SELECT subject, target, resolution, line, col FROM {self.edge_view} WHERE kind = 'inherits'"):
                self._parents.setdefault(child, []).append((line or 0, col or 0, target if resolution == "semantic" else None))
        return self._parents

    def written(self) -> Dict[str, Set[str]]:
        """attribute -> the bindings written to from outside a class or module (`*` for a computed name). A binding is
        spelled as the writing code reaches it (`mock.patch.object(sync.Image, "from_json")` writes `pkg.sync.Image`,
        where the class is `pkg.models.image.Image`), so `is_written` matches the last name as well."""
        if self._written is None:
            self._written = {}
            for binding, name in self.db.execute(
                    f"SELECT binding, name FROM {self.edge_view} WHERE kind = 'writes_attribute' AND binding IS NOT NULL"):
                self._written.setdefault(name, set()).add(binding)
        return self._written

    def is_written(self, owners: List[str], attribute: Optional[str]) -> bool:
        """Whether code writes `attribute` (or any attribute, with None) of an object that may be one of `owners`, each a
        dotted class or module symbol: by its symbol, or by a binding ending in its last name."""
        written = self.written()
        tails = {owner.rsplit(".", 1)[-1] for owner in owners}
        for name in (written if attribute is None else (attribute, ANY_ATTRIBUTE)):
            bindings = written.get(name, ())
            if any(b in owners or b.rsplit(".", 1)[-1] in tails for b in bindings):
                return True
        return False

    def name_replaced(self, module: str, home: Optional[str], names: List[str]) -> bool:
        """Whether code writes one of `names` as an attribute of the module the call is in, or of the module that defines
        the thing it names (`@patch("pkg.views.Signal")` replaces the class under the name the call reads)."""
        owners = [m for m in (module, home) if m]
        return any(self.is_written(owners, name) for name in names)

    def decorators(self) -> Dict[str, List[Optional[str]]]:
        if self._decorators is None:
            self._decorators = {}
            for subject, target in self.db.execute(
                    f"SELECT subject, COALESCE(raw_target, target) FROM {self.edge_view} WHERE kind = 'decorated_by'"):
                self._decorators.setdefault(subject, []).append(target)
        return self._decorators

    def symbol_exists(self, symbol: str) -> bool:
        if symbol not in self.symbol_exists_cache:
            self.symbol_exists_cache[symbol] = self.db.execute(
                f"SELECT 1 FROM {self.sym_view} WHERE symbol = ? LIMIT 1", (symbol,)).fetchone() is not None
        return self.symbol_exists_cache[symbol]

    def first_parameter(self, function: str) -> Optional[str]:
        """The name of the first parameter of a function or method, None when it has none."""
        if self._first_parameters is None:
            first: Dict[str, tuple] = {}
            for symbol, line, col in self.db.execute(
                    f"SELECT symbol, line, col FROM {self.sym_view} WHERE symbol_kind = 'parameter'"):
                owner, _, name = symbol.rpartition(".")
                if owner not in first or (line or 0, col or 0) < first[owner][0]:
                    first[owner] = ((line or 0, col or 0), name)
            self._first_parameters = {owner: found[1] for owner, found in first.items()}
        return self._first_parameters.get(function)

    def distribution(self, module: str) -> Optional[tuple]:
        """(name, version, hash) of the installed distribution that owns the top-level module, or None."""
        top = module.split(".")[0]
        if top not in self._distribution:
            self._distribution[top] = None
            for name, version, digest, tops in self.db.execute("SELECT name, version, hash, tops FROM environment"):
                if top in json.loads(tops):
                    self._distribution[top] = (name, version, digest)
                    break
        return self._distribution[top]

    # -- names
    def identity(self, module: str, caller: Optional[str], parts: List[str]):
        """What a dotted name read in `caller` is, through its one binding at each step: ("def", symbol), ("module",
        module) or ("import", dotted as written, absolute). None when a binding is not unique."""
        names = self.names
        read = names.read(module, caller, parts[0])
        if not read:
            return None
        scope, _, name = read.rpartition(".")
        found = names.identities(scope, name)
        if len(found) != 1:
            return None
        item = next(iter(found))
        current = (item[0], item[1])
        for attr in parts[1:]:
            if current[0] == "module":
                sub = f"{current[1]}.{attr}"
                inside = names.identities(current[1], attr)
                if len(inside) == 1:
                    item = next(iter(inside))
                    current = (item[0], item[1])
                elif not inside and sub in self.modules:
                    current = ("module", sub)
                else:
                    return None
            elif current[0] == "import":
                current = ("import", f"{current[1]}.{attr}")
            else:
                return None
        return current

    # -- classes and their method resolution order
    def mro(self, symbol: str, depth: int = 0) -> Optional[List[str]]:
        """C3 linearisation of a class, workspace or package, by dotted symbol; None when a base is not known."""
        if symbol in self._mros:
            return self._mros[symbol]
        self._mros[symbol] = None          # a cycle reads None
        if depth > 40:
            return None
        if symbol in (MODEL, MODEL_EXPORT):
            self._mros[symbol] = [MODEL]
            return self._mros[symbol]
        if symbol in self.classes:
            ordered = sorted(self.bases().get(symbol, []))
            if any(target is None for _l, _c, target in ordered):
                return None
            bases = [t for _l, _c, t in ordered if t != "builtins.object"]
        else:
            found = self.outside.class_def(symbol)
            if found is None:
                return None
            module, name, node = found
            bases = self.outside.class_bases(module, node)
            if bases is None:
                return None
            bases = [b for b in bases if b != "builtins.object"]
            asked, symbol = symbol, f"{module}.{name}"
        bases = [MODEL if base == MODEL_EXPORT else base for base in bases]
        lines = []
        for base in bases:
            line = self.mro(base, depth + 1)
            if line is None:
                return None
            lines.append(list(line))
        lines.append(list(bases))
        merged = [symbol]
        asked = locals().get("asked", symbol)
        while any(lines):
            for line in lines:
                if not line:
                    continue
                head = line[0]
                if not any(head in other[1:] for other in lines):
                    break
            else:
                return None
            merged.append(head)
            lines = [[x for x in line if x != head] for line in lines]
        self._mros[symbol] = self._mros[asked] = merged
        return merged

    # -- managers
    def declares_manager(self, cls: str) -> bool:
        """Whether a workspace class may declare a manager: a class-level name whose value is not provably a field, a
        name a manager may be written to from outside."""
        if cls in self._manager_declared:
            return self._manager_declared[cls]
        db, answer = self.db, False
        prefix = cls + "."
        rows = db.execute(
            f"SELECT symbol, symbol_kind, file, line, col FROM {self.sym_view} WHERE symbol > ? AND symbol < ?",
            (prefix, cls + "/")).fetchall()
        if self.is_written([cls], None):
            answer = True
        for symbol, kind, file, line, col in rows:
            short = symbol[len(prefix):]
            if "." in short or kind == "parameter":
                continue
            if short in MANAGER_NAMES:
                answer = True
            elif kind == "variable" and not self._provably_not_a_manager(symbol, file, line, col):
                answer = True
            if answer:
                break
        self._manager_declared[cls] = answer
        return answer

    def _provably_not_a_manager(self, symbol: str, file: str, line: int, col: int) -> bool:
        """A class-level variable whose value at its definition is a field (a call that returns a class of a field
        module), or no call at all (a literal, a name of a class or a module)."""
        db = self.db
        rows = db.execute(
            f"SELECT source_kind, source FROM {self.flow_view} WHERE file = ? AND line = ? AND col = ? AND holder = ?"
            " AND holder_kind = 'value'", (file, line, col, symbol)).fetchall()
        calls = db.execute(
            f"SELECT 1 FROM {self.flow_view} WHERE file = ? AND line = ? AND holder_kind = 'callee' LIMIT 1",
            (file, line)).fetchone() is not None
        returned = {source for kind, source in rows if kind in ("return", "access")}
        if calls and not returned:
            return False
        for source in returned:
            if not source.startswith(NOT_A_MANAGER) or source.startswith(NOT_THESE):
                return False
        for kind, source in rows:
            if kind == "value" and source not in self.classes and source not in self.modules and self.symbol_exists(source):
                return False        # a name of a function or an instance (a shared manager, a factory)
        return True

    def declared_manager(self, cls: str) -> Optional[str]:
        """The class of `cls`'s own `objects` when the class body says exactly `objects = Y()` with `Y` a class, and
        declares nothing else that may be a manager; None otherwise (no proof)."""
        if self.is_written([cls], None):
            return None
        prefix, found = cls + ".", None
        rows = self.db.execute(
            f"SELECT symbol, symbol_kind, file, line, col FROM {self.sym_view} WHERE symbol > ? AND symbol < ?",
            (prefix, cls + "/")).fetchall()
        for symbol, kind, file, line, col in rows:
            short = symbol[len(prefix):]
            if "." in short or kind == "parameter":
                continue
            if short == "objects" and kind == "variable" and found is None:
                found = (symbol, file, line, col)
            elif short in MANAGER_NAMES:
                return None
            elif kind == "variable" and not self._provably_not_a_manager(symbol, file, line, col):
                return None
        if found is None:
            return None
        symbol, file, line, col = found
        flows = self.db.execute(
            f"SELECT source_kind, source FROM {self.flow_view} WHERE file = ? AND line = ? AND col = ? AND holder = ?"
            " AND holder_kind = 'value'", (file, line, col, symbol)).fetchall()
        returned = {source for kind, source in flows if kind == "return"}
        if len(returned) != 1 or any(kind == "access" for kind, _s in flows):
            return None
        (klass,) = returned
        if klass not in {source for kind, source in flows if kind == "value"}:
            return None           # the call is not of the class itself (a factory, a classmethod)
        return klass if klass == MANAGER or klass in self.classes else None

    def manager_chain(self, klass: str) -> Optional[List[str]]:
        """The workspace classes from `klass` up to Django's `Manager`, each with that one base, none decorated or
        written from outside; None when the chain is not that."""
        chain: List[str] = []
        while klass != MANAGER:
            if klass not in self.classes or self.decorators().get(klass) or self.is_written([klass], None) or len(chain) > 20:
                return None
            bases = [t for _l, _c, t in sorted(self.bases().get(klass, [])) if t != "builtins.object"]
            if len(bases) != 1 or bases[0] is None:
                return None
            chain.append(klass)
            klass = bases[0]
        return chain

    def model_manager(self, symbol: str) -> Optional[Tuple[str, List[str]]]:
        """(class of `objects`, its workspace chain up to Manager) when `symbol` is a model whose `objects` is proved to be
        an instance of that class: the nearest class in its method resolution order that declares a manager declares
        exactly `objects = Y()`, and every class before it is a workspace class, undecorated, that declares none."""
        line = self.mro(symbol)
        if line is None or MODEL not in line:
            return None
        for cls in line[:line.index(MODEL)]:
            if cls not in self.classes or self.decorators().get(cls):
                return None
            if self.declares_manager(cls):
                klass = self.declared_manager(cls)
                chain = self.manager_chain(klass) if klass else None
                return None if chain is None else (klass, chain)
        return None

    def model(self, symbol: str) -> str:
        """"plain" when the class is a model proved to use the default Manager, "model" when it reaches Model but the
        proof fails, "other" when it is not one."""
        line = self.mro(symbol)
        if line is None or MODEL not in line:
            return "other"
        before = line[:line.index(MODEL)]
        for cls in before:
            # a decorator may hand back another class under the name; a manager may be declared in the body
            if cls not in self.classes or self.decorators().get(cls) or self.declares_manager(cls):
                return "model"
        return "plain"


def _chain(text: str):
    """(dotted parts of the model, the QuerySet methods called between `.objects` and the last attribute, that
    attribute) for `Model.objects.f(..).g(..).h`; None for any other callee."""
    try:
        node = ast.parse("(" + text + ")", mode="eval").body
    except (SyntaxError, ValueError):
        return None
    if not isinstance(node, ast.Attribute):
        return None
    method, links, receiver = node.attr, [], node.value
    while isinstance(receiver, ast.Call) and isinstance(receiver.func, ast.Attribute):
        links.append(receiver.func.attr)
        receiver = receiver.func.value
    if not (isinstance(receiver, ast.Attribute) and receiver.attr == "objects"):
        return None
    parts, base = [], receiver.value
    while isinstance(base, ast.Attribute):
        parts.append(base.attr)
        base = base.value
    if not isinstance(base, ast.Name):
        return None
    parts.append(base.id)
    return list(reversed(parts)), list(reversed(links)), method


def runtime_method(links: List[str], method: str) -> Optional[str]:
    """The runtime symbol of `method` at the end of a chain of `links` after `.objects`, None when not known."""
    if any(link not in QUERYSET_RETURNS for link in links):
        return None
    if links:
        return f"{QUERYSET}.{method}" if method in QUERYSET_METHODS else None
    if method in MANAGER_OWN:
        return f"{BASE_MANAGER}.{method}"
    return f"{QUERYSET}.{method}" if method in MANAGER_COPIED else None


# -- the passes -----------------------------------------------------------------------------------------------------

COLUMNS = ("target", "target_module", "resolution", "candidates", "note", "outside", "dist", "dist_version", "dist_hash")
SELECT = ("SELECT rowid, file, line, col, name, subject, raw_target, raw_module, raw_resolution, via, via_binding, "
          + ", ".join(COLUMNS) + ", owner_class FROM edges WHERE tier = ? AND kind = 'calls' AND (raw_target LIKE "
          "'django.db.models.query._BaseQuerySet.%' OR raw_target = ? OR raw_target LIKE 'builtins.classmethod.%' OR "
          "raw_target LIKE 'builtins.staticmethod.%' OR (raw_target IS NULL AND via = 'name' AND via_binding IS NOT NULL)")
# A related manager's call (`topic.entry_set.order_by()`) is a dotted callee Jedi gave no answer for, or an answer in a stub
# class; only a workspace that makes foreign keys or many-to-many fields can have one.
RELATED_SELECT = (" OR raw_target LIKE 'django.db.models.manager.RelatedManager.%' OR raw_target LIKE "
                  "'django.db.models.manager.ManyRelatedManager.%' OR (raw_target IS NULL AND name LIKE '%.%.%'))")
UPDATE = "UPDATE edges SET " + ", ".join(f"{c} = ?" for c in COLUMNS) + " WHERE rowid = ?"


def apply(db: sqlite3.Connection, tier: str) -> Dict[str, int]:
    """Run the three passes over `tier`; the counts of rows by what they were made."""
    from contextcloud import djangoruntime, relatedmanagers
    view = "(SELECT * FROM edges WHERE tier = 'saved')" if tier != "working" else "working_edges"
    related = relatedmanagers.has_relations(db, view)
    rows = db.execute(SELECT + (RELATED_SELECT if related else ")"), (tier, MODULE_STUBS[0])).fetchall()
    if not rows:
        return {}
    meta = dict(db.execute("SELECT key, value FROM meta"))
    context = _Context(db, tier, meta.get("root"))
    counts: Dict[str, int] = {}
    writes, files = [], set()
    for row in rows:
        rowid, file, _line, _col, name, subject, raw, raw_module, raw_resolution, via, binding = row[:11]
        current, owner_class = tuple(row[11:-1]), row[-1]
        if raw and raw.startswith(STUB_CLASSES[0] + "."):
            answer = _stub_call(context, name, subject, file, raw, owner_class)
        elif raw == MODULE_STUBS[0]:
            answer = _stub_function(context, raw)
        elif raw and raw.startswith(("builtins.classmethod.", "builtins.staticmethod.")):
            answer = _classmethod_call(context, name, subject, file, via, raw)
        elif raw and raw.startswith(relatedmanagers.RELATED_STUBS):
            answer = _related_stub_call(context, name, subject, owner_class, raw)
        elif raw is None:
            answer = _partial_call(context, name, subject, file) if name and name.isidentifier() else (
                relatedmanagers.answer(context, name, subject, owner_class, raw_module, raw_resolution) if related else None)
            if answer is None and current[4] and current[4].startswith(UNWRAPPED + ":") \
                    and not current[4].startswith(djangoruntime.OWNED_NOTES):
                # an answer this rule gave and no longer holds: what certification gives a call Jedi did not answer
                answer = ("restored", (None, raw_module, raw_resolution, "[]", None, None, None, None, None))
        else:
            continue
        if answer is None:
            continue
        kind, values = answer
        counts[kind] = counts.get(kind, 0) + 1
        if tuple(values) != current:
            writes.append((*values, rowid))
            files.add(file)
    if writes:
        with db:
            db.executemany(UPDATE, writes)
        from contextcloud import incremental
        state = incremental.state_of(db, tier)
        if state is not None and state.changed_files is not None:
            state.changed_files |= files
    return counts


def _home(context: _Context, module: str) -> Optional[str]:
    from contextcloud.store import home_module
    return module if module in context.modules else home_module(context.modules, module)


def _certain(context: _Context, target: str, note: str):
    """The row of a certain call to `target`, in the workspace or in an installed package; None when neither holds it."""
    if context.symbol_exists(target):
        home = _home(context, target.rsplit(".", 1)[0])
        if home is None:
            return None
        return ("certain", (target, home, "semantic", "[]", note, None, None, None, None))
    dist = context.distribution(target)
    if dist is None:
        return None
    module, _rest = context.outside.split(target)
    return ("certain", (target, module or target.rsplit(".", 1)[0], "semantic", "[]", note, "package", dist[0], dist[1],
                        dist[2]))


def _runtime_known(context: _Context, target: str) -> bool:
    """Whether the workspace defines the runtime method, or an installed package has its class's module."""
    if context.symbol_exists(target):
        return True
    owner = target.rsplit(".", 1)[0]
    module, rest = context.outside.split(owner)
    return module is not None and len(rest) == 1 and context.distribution(target) is not None and context.outside.canonical(
        module, rest[0]) is not None


def _stub_note(raw: str, workspace_candidate: Optional[str]) -> str:
    owner = raw.rpartition(".")[0]
    return (f"synthetic: raw {raw}; {owner} is defined only in a stub inside Jedi's own folder (its plugin's), which no "
            "program runs" + (f"; the workspace's {workspace_candidate} is the nearest definition"
                              if workspace_candidate else ""))


def _unknown_stub(context: _Context, raw: str, candidate: Optional[str]):
    """The unknown that certification gives a stub-only call, with the runtime method as the candidate."""
    offered = [candidate] if candidate else _workspace_offer(context, raw)
    here = offered[0] if offered and context.symbol_exists(offered[0]) else None
    return ("offered" if offered else "unknown",
            (None, None, "unknown", json.dumps(offered), _stub_note(raw, here), "synthetic", "jedi", None, None))


def _workspace_offer(context: _Context, raw: str) -> List[str]:
    owner, _, short = raw.rpartition(".")
    module, _, klass = owner.rpartition(".")
    stem = klass.lstrip("_")
    return [f"{module}.{n}.{short}" for n in dict.fromkeys((stem, stem.removeprefix("Base")))
            if n and context.symbol_exists(f"{module}.{n}.{short}")]


def _stub_call(context: _Context, name: Optional[str], subject: Optional[str], file: str, raw: str,
               owner_class: Optional[str] = None):
    """Rule 1 for one call whose raw target is a `_BaseQuerySet` method."""
    method = raw.rsplit(".", 1)[1]
    chain = _chain(name or "")
    if chain is None:           # not `Model.objects...`: a many-to-many accessor Jedi's plugin types as a queryset manager
        return _related_stub_call(context, name, subject, owner_class, raw, _stub_fallback(context, raw, method))
    runtime = runtime_method(chain[1], method) if chain is not None and chain[2] == method else None
    if runtime is None or not _runtime_known(context, runtime):
        # a queryset held in a name, a related manager, or a method this table leaves out: unknown as before, offering
        # the QuerySet's own method of that name when there is one
        guess = f"{QUERYSET}.{method}"
        return _unknown_stub(context, raw, guess if method in QUERYSET_METHODS and _runtime_known(context, guess) else None)
    module = context.module_of.get(file)
    placed = context.identity(module, subject, chain[0]) if module else None
    state = context.model(placed[1]) if placed is not None and placed[0] == "def" and placed[1] in context.classes else "other"
    if state == "plain" and context.name_replaced(module, placed[1].rsplit(".", 1)[0], [*chain[0], placed[1].rsplit(".", 1)[1]]):
        state = "model"
    if state == "plain":
        found = _certain(context, runtime, f"{UNWRAPPED}: {'.'.join(chain[0])} is a model with no manager declared, so "
                                           f"objects is the default Manager and {method} runs {runtime}")
        if found is not None:
            return found
    if state == "model":
        managed = context.model_manager(placed[1])
        names = {method, *chain[1]} | MANAGER_HOOKS
        if managed is not None and not any(context.symbol_exists(f"{c}.{n}") for c in managed[1] for n in names) \
                and not context.name_replaced(module, placed[1].rsplit(".", 1)[0], [*chain[0], placed[1].rsplit(".", 1)[1]]):
            klass = managed[0]
            found = _certain(context, runtime, f"{UNWRAPPED}: {'.'.join(chain[0])}.objects is a {klass}, which is Django's "
                                               f"Manager or a subclass that overrides neither get_queryset nor "
                                               f"{'the methods called' if chain[1] else method}, so {method} runs {runtime}")
            if found is not None:
                return found
    if state in ("plain", "model"):
        return ("likely", (None, None, "heuristic", json.dumps([runtime]),
                           f"{UNWRAPPED}: raw {raw}; {runtime} runs through the manager's generated method, but "
                           f"{'.'.join(chain[0])} is not proved to use the default Manager (it or a base declares a manager "
                           "or comes from a package)", "synthetic", "jedi", None, None))
    return _unknown_stub(context, raw, runtime)


def _stub_fallback(context: _Context, raw: str, method: str):
    """What a `_BaseQuerySet` call is when no rule proves more: unknown, offering the QuerySet's own method."""
    guess = f"{QUERYSET}.{method}"
    return _unknown_stub(context, raw, guess if method in QUERYSET_METHODS and _runtime_known(context, guess) else None)


def _related_stub_call(context: _Context, name: Optional[str], subject: Optional[str], owner_class: Optional[str], raw: str,
                       base=None):
    """Rule 4 for a call whose raw answer is a class only Jedi's plugin stub has (a related manager, or the queryset a
    many-to-many accessor is typed as): the related manager rule's answer, else `base`, what certification gives a
    stub-only call, with the rule's note when it reached a relation."""
    from contextcloud import relatedmanagers
    base = base or _unknown_stub(context, raw, None)
    found = relatedmanagers.answer(context, name, subject, owner_class, None, "unknown")
    if found is None:
        return base
    if found[0] == "unknown":
        values = list(base[1])
        values[4] = f"{values[4]}; {found[1][4]}"
        values[3] = found[1][3] if json.loads(found[1][3]) else values[3]
        return base[0], tuple(values)
    return found


def _stub_function(context: _Context, raw: str):
    """A stub-only module function (`django.urls.conf.include`) that the workspace or an installed package defines once
    under that name."""
    module, _, short = raw.rpartition(".")
    base = _unknown_stub(context, raw, raw if context.symbol_exists(raw) else None)
    if not context.symbol_exists(raw):
        found = context.outside.canonical(module, short)
        if found is None or found[2] != "def" or found[0] != module or context.distribution(module) is None:
            return base
    return _certain(context, raw, f"{UNWRAPPED}: {raw} is a function the module defines once") or base


def _partial_call(context: _Context, name: Optional[str], subject: Optional[str], file: str):
    """Rule 2 for a call of a bare name Jedi gave no answer for."""
    if not name or not name.isidentifier():
        return None
    module = context.module_of.get(file)
    if not module:
        return None
    placed = context.identity(module, subject, [name])
    if placed is None:
        return None
    if placed[0] == "def":
        home, _, short = placed[1].rpartition(".")
    elif placed[0] == "import":
        home, rest = context.outside.split(placed[1])
        if home is None or len(rest) != 1:
            return None
        short = rest[0]
    else:
        return None
    if home not in context.modules and context.distribution(home) is None:
        return None
    found = context.outside.canonical(home, short)
    if found is None or found[2] != "assign" or not isinstance(found[3], ast.Assign):
        return None
    home, short, _kind, node = found
    function = _partial_function(context, home, node.value)
    if function is None or context.is_written([home], short) or context.name_replaced(module, home, [name]):
        return None
    target = f"{function[0]}.{function[1]}"
    return _certain(context, target, f"{UNWRAPPED}: {home}.{short} is bound once to functools.partial of {target}")


def _partial_function(context: _Context, module: str, value) -> Optional[Tuple[str, str]]:
    """(module, name) of `f` for `functools.partial(f, ...)` read in `module`, `f` a plain function bound once."""
    if not isinstance(value, ast.Call) or not value.args:
        return None
    if context.outside.dotted_name(module, value.func) != "functools.partial":
        return None
    first = value.args[0]
    if not isinstance(first, ast.Name):
        return None
    found = context.outside.canonical(module, first.id)
    if found is None or found[2] != "def" or not isinstance(found[3], (ast.FunctionDef, ast.AsyncFunctionDef)):
        return None
    if found[3].decorator_list:
        return None
    return found[0], found[1]


def _descriptor_unknown(context: _Context, raw: str):
    """The row certification gives a descriptor call: unknown, `descriptor`, Jedi's answer as the candidate."""
    return ("unknown", (None, None, "unknown", json.dumps([raw]), f"descriptor: raw {raw}", "stdlib", "python",
                        context.python_version, None))


def _classmethod_call(context: _Context, name: Optional[str], subject: Optional[str], file: str, via: Optional[str],
                      raw: str):
    """Rule 3 for a call `Cls.m()` whose raw answer is the descriptor machinery."""
    unknown = _descriptor_unknown(context, raw)
    if via is not None or not name:
        return None if via is not None else unknown
    parts = name.split(".")
    module = context.module_of.get(file)
    if len(parts) < 2 or not all(p.isidentifier() for p in parts) or not module:
        return unknown
    placed = context.identity(module, subject, parts[:-1])
    if placed is None:
        return unknown
    if placed[0] == "def" and placed[1] in context.classes:
        klass = placed[1]
    elif placed[0] == "import" and (found := context.outside.class_def(placed[1])) is not None:
        klass = f"{found[0]}.{found[1]}"
    else:
        return unknown
    line = context.mro(klass)
    method = parts[-1]
    if line is None or context.is_written(line, method) or context.name_replaced(
            module, klass.rsplit(".", 1)[0], [*parts[:-1], klass.rsplit(".", 1)[1]]):
        return unknown
    for cls in line:
        found = _own(context, cls, method)
        if found is False:
            return unknown
        if found:
            target = f"{cls}.{method}"
            return _certain(context, target, f"{UNWRAPPED}: {'.'.join(parts[:-1])}.{method} is a classmethod or "
                                             f"staticmethod, the first definition in the order of {klass}") or unknown
    return unknown


def _own(context: _Context, cls: str, method: str):
    """True when `cls` binds `method` once, as a classmethod or staticmethod; None when it does not bind it; False when
    it binds it any other way."""
    if cls in context.classes:
        symbol = f"{cls}.{method}"
        count = context.db.execute(f"SELECT count(*) FROM {context.sym_view} WHERE symbol = ?", (symbol,)).fetchone()[0]
        if count == 0:
            return None
        decorators = context.decorators().get(symbol, [])
        return count == 1 and len(decorators) == 1 and decorators[0] in DESCRIPTOR_TARGETS
    found = context.outside.class_def(cls)
    if found is None:
        return False
    module, _name, node = found
    bound = context.outside.bindings(module, method, cls=node)
    if not bound:
        return None
    if len(bound) != 1 or bound[0][0] != "def":
        return False
    decorators = bound[0][1].decorator_list
    return len(decorators) == 1 and isinstance(decorators[0], ast.Name) and decorators[0].id in DESCRIPTOR_DECORATORS
