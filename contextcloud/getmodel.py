"""ORM calls through a model bound by `get_model("app", "Model")`, tied to the class the app registry holds.

Django-oscar (and any app that binds models late) writes `Product = get_model("catalogue", "Product")` and calls
`Product.objects.filter(...)`. Jedi cannot follow the registry, so the call has no answer at all. This pass, run after
certification (`store.certify_full` and `incremental.State.certify` call `apply` after `unwrap.apply`), reads the
binding from the source and answers the call as *likely* (a heuristic edge with candidates), never certain: the
registry is filled at run time, from the settings the process starts with, and a static read of those is a claim.

What it reads, all statically and never imported:

1. **The binding.** A name whose every binding in the file is `Name = get_model("a", "M")` with the same two string
   literals (or a call written inline, `get_model("a", "M").objects...`). `get_model` is oscar's
   `oscar.core.loading.get_model`, or Django's `apps.get_model` with `apps` imported from `django.apps` (a parameter named
   `apps`, a migration's historical registry, is not one).
2. **INSTALLED_APPS.** In each workspace settings module (a module whose name has `settings` in it and that assigns
   `INSTALLED_APPS` at its top level): literal lists and tuples, `+` and `+=` of them, `from base import *`, names bound
   to such lists, `.append`, `.extend`, `.insert`, `.remove`, `X[i] = "literal"` with `i` an integer or a name bound to
   `INSTALLED_APPS.index("literal")` (oscar's way of swapping in a fork), and a no-argument `get_core_apps()` read from
   the literal `OSCAR_CORE_APPS` in the module it comes from. Anything else that touches the list (a branch, a loop, a
   star import that cannot be found, a computed element) leaves the list unread and every call unknown. When several
   settings modules give lists, a label must resolve the same way in all of them.
3. **Each app's label and models module.** An entry is an app module (the single `AppConfig` its `apps.py` defines, or the
   default config) or the dotted path of an `AppConfig` class, whose `name` and `label` are read through its bases.
   The label defaults to the last component of the name, the models module is `<name>.models`.
4. **Forking.** Two entries with one label are possible only when a project forks an app by listing its replacement
   beside the original; the one outside the `oscar` package wins. Any other tie leaves the label unresolved, and so does
   an entry that could not be read and whose last component is that label.
5. **The class.** The model's name in the models module, case-insensitively as the registry does, through the module's
   own definitions, `from x import Name` and `from x import *`.

The candidates: for `Model.objects.m(..)`, the QuerySet method `m` (the manager's copy forwards to it) and the workspace
Manager or QuerySet subclasses that define `m` (the model's manager is often `Query.as_manager()` or `get_classes(..)`,
which this pass does not follow), narrowed to the model's own app when there are several; for `Model.m(..)`, the first
class of the model's method resolution order that defines `m`. A call for which no candidate is found stays as it was.

The pass owns the rows whose note starts with `get_model:`; a row that no longer qualifies goes back to what
certification gave a call Jedi had no answer for.
"""
from __future__ import annotations

import ast
import json
import re
import sqlite3
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from contextcloud import sourcetext
from contextcloud import pyparse, settingsinherit, unwrap

NOTE = "get_model:"
ACCEPTED = frozenset(("oscar.core.loading.get_model", "django.apps.apps.get_model", "django.apps.registry.apps.get_model"))
ANY = "oscar"           # the package whose apps a project forks: a replacement outside it wins the label
MAX_CANDIDATES = 4

COLUMNS = unwrap.COLUMNS
SELECT = ("SELECT rowid, file, line, col, name, raw_target, raw_module, raw_resolution, resolution, note FROM edges "
          "WHERE tier = ? AND kind = 'calls' AND ((raw_target IS NULL AND resolution = 'unknown' AND name LIKE '%.%') "
          "OR note LIKE 'get_model:%')")
UPDATE = unwrap.UPDATE


class _NoEval(Exception):
    pass


TAINT = object()          # INSTALLED_APPS was touched by something this pass does not read


# -- the file: which names are bound to get_model(...) ---------------------------------------------------------------

class _File:
    """Every binding of every name in one source file, scope-blind: a name counts as bound to a model only when all of
    its bindings, wherever they are, are the same `get_model` call."""

    def __init__(self, module: str, tree: ast.Module, outside: unwrap.Outside) -> None:
        self.module = module
        self.table: Dict[str, List[tuple]] = {}
        self._build(tree, outside)

    def _add(self, name: str, what: tuple) -> None:
        self.table.setdefault(name, []).append(what)

    def _build(self, tree: ast.Module, outside: unwrap.Outside) -> None:
        recorded: Set[int] = set()
        pending: List[ast.Assign] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self._add(alias.asname or alias.name.split(".")[0], ("import", alias.name if alias.asname
                                                                         else alias.name.split(".")[0]))
            elif isinstance(node, ast.ImportFrom):
                source = outside.absolute(self.module, node.level, node.module)
                for alias in node.names:
                    if alias.name == "*":
                        continue
                    self._add(alias.asname or alias.name, ("import", f"{source}.{alias.name}" if source else None))
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                self._add(node.name, ("other",))
            elif isinstance(node, ast.arg):
                self._add(node.arg, ("other",))
            elif isinstance(node, ast.ExceptHandler) and node.name:
                self._add(node.name, ("other",))
            elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                pending.append(node)
            for attr in ("name", "rest"):
                if type(node).__name__.startswith("Match") and isinstance(getattr(node, attr, None), str):
                    self._add(getattr(node, attr), ("other",))
        for node in pending:        # read once every import and parameter is known
            key = self.get_model_key(node.value)
            if key is not None:
                self._add(node.targets[0].id, ("model", key))
                recorded.add(id(node.targets[0]))
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)) and id(node) not in recorded:
                self._add(node.id, ("other",))

    def dotted(self, expr) -> Optional[str]:
        """The dotted name an expression of Names and attributes reads, through the one import its first name has."""
        parts = []
        while isinstance(expr, ast.Attribute):
            parts.append(expr.attr)
            expr = expr.value
        if not isinstance(expr, ast.Name):
            return None
        found = self.table.get(expr.id)
        if not found or any(w[0] != "import" or w[1] is None for w in found) or len({w[1] for w in found}) != 1:
            return None
        return ".".join([found[0][1], *reversed(parts)])

    def get_model_key(self, expr) -> Optional[Tuple[str, str]]:
        """(app label, model name) when `expr` is a call of get_model with two string literals."""
        if not isinstance(expr, ast.Call) or self.dotted(expr.func) not in ACCEPTED:
            return None
        args = list(expr.args)
        for keyword in expr.keywords:
            if keyword.arg not in ("app_label", "model_name"):
                return None
            args.append(keyword.value)
        if len(args) != 2 or any(not (isinstance(a, ast.Constant) and isinstance(a.value, str)) for a in args):
            return None
        if expr.keywords and not (len(expr.args) == 0 or {k.arg for k in expr.keywords} <= {"model_name"}):
            return None
        return args[0].value, args[1].value

    def model_of(self, expr) -> Optional[Tuple[str, str]]:
        if isinstance(expr, ast.Name):
            found = self.table.get(expr.id)
            if found and all(w[0] == "model" for w in found) and len({w[1] for w in found}) == 1:
                return found[0][1]
            return None
        return self.get_model_key(expr)


# -- INSTALLED_APPS, read from the settings modules ------------------------------------------------------------------

def _eval(expr, env: dict, funcs: dict, outside: unwrap.Outside, depth: int):
    if isinstance(expr, ast.Constant) and isinstance(expr.value, (str, int)) and not isinstance(expr.value, bool):
        return expr.value
    if isinstance(expr, (ast.List, ast.Tuple)):
        out = []
        for item in expr.elts:
            if isinstance(item, ast.Starred):
                inner = _eval(item.value, env, funcs, outside, depth)
                if not isinstance(inner, list):
                    raise _NoEval
                out.extend(inner)
            else:
                value = _eval(item, env, funcs, outside, depth)
                if not isinstance(value, str):
                    raise _NoEval
                out.append(value)
        return out
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
        left, right = _eval(expr.left, env, funcs, outside, depth), _eval(expr.right, env, funcs, outside, depth)
        if isinstance(left, list) and isinstance(right, list):
            return left + right
        if isinstance(left, str) and isinstance(right, str):
            return left + right
        raise _NoEval
    if isinstance(expr, ast.Name):
        value = env.get(expr.id)
        if value is None or value is TAINT:
            raise _NoEval
        return list(value) if isinstance(value, list) else value
    if isinstance(expr, ast.Subscript) and not isinstance(expr.slice, ast.Slice):
        seq, index = _eval(expr.value, env, funcs, outside, depth), _eval(expr.slice, env, funcs, outside, depth)
        if isinstance(seq, list) and isinstance(index, int) and -len(seq) <= index < len(seq):
            return seq[index]
        raise _NoEval
    if isinstance(expr, ast.Call):
        func = expr.func
        if isinstance(func, ast.Name) and func.id in ("list", "tuple") and len(expr.args) == 1 and not expr.keywords:
            value = _eval(expr.args[0], env, funcs, outside, depth)
            if isinstance(value, list):
                return list(value)
            raise _NoEval
        if isinstance(func, ast.Attribute) and func.attr == "index" and len(expr.args) == 1 and not expr.keywords:
            seq, item = _eval(func.value, env, funcs, outside, depth), _eval(expr.args[0], env, funcs, outside, depth)
            if isinstance(seq, list) and item in seq:
                return seq.index(item)
            raise _NoEval
        if isinstance(func, ast.Attribute) and func.attr == "copy" and not expr.args:
            seq = _eval(func.value, env, funcs, outside, depth)
            if isinstance(seq, list):
                return list(seq)
            raise _NoEval
        if isinstance(func, ast.Name) and func.id in funcs and not expr.args and not expr.keywords:
            dotted = funcs[func.id]
            if dotted and dotted.rsplit(".", 1)[1] == "get_core_apps" and depth < 6:
                home = dotted.rsplit(".", 1)[0]
                core = _module_env(outside, home, depth + 1).get("OSCAR_CORE_APPS")
                if isinstance(core, list):
                    return list(core)
        raise _NoEval
    raise _NoEval


def _module_env(outside: unwrap.Outside, module: str, depth: int = 0) -> dict:
    """The names a module's top-level statements bind to literal strings, integers and lists of strings, run in order;
    `INSTALLED_APPS` is TAINT when a statement this reader does not handle may change it."""
    found = outside.tree(module)
    env: dict = {}
    if found is None or depth > 6:
        env["INSTALLED_APPS"] = TAINT
        return env
    funcs: dict = {}
    merging = {merge.index for merge in settingsinherit.merges_in(found[0].body) if merge.is_run_time}
    for index, stmt in enumerate(found[0].body):
        try:
            _statement(stmt, env, funcs, outside, module, depth)
        except _NoEval:
            _unread(stmt, env)
        if index in merging:
            env.clear()                 # code that binds names at run time (settingsinherit.py) may rebind any name bound before it
            env["INSTALLED_APPS"] = TAINT
    return env


def _mentions(node) -> Set[str]:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}


def _unread(stmt, env: dict) -> None:
    """A statement that could not be evaluated: the names it binds are forgotten, and INSTALLED_APPS is tainted when it
    is one of them or the statement mentions it."""
    names = set()
    for node in ast.walk(stmt):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            names.add(node.id)
    if any(isinstance(n, ast.ImportFrom) and any(a.name == "*" for a in n.names) for n in ast.walk(stmt)):
        env.clear()                 # a star import this reader does not follow may rebind any name bound before it
        env["INSTALLED_APPS"] = TAINT
        return
    if "INSTALLED_APPS" in names or "INSTALLED_APPS" in _mentions(stmt):
        env["INSTALLED_APPS"] = TAINT
    for name in names:
        if name != "INSTALLED_APPS":
            env.pop(name, None)


def _statement(stmt, env: dict, funcs: dict, outside: unwrap.Outside, module: str, depth: int) -> None:
    if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
        env[stmt.targets[0].id] = _eval(stmt.value, env, funcs, outside, depth)
    elif isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Subscript) \
            and isinstance(stmt.targets[0].value, ast.Name) and not isinstance(stmt.targets[0].slice, ast.Slice):
        name = stmt.targets[0].value.id
        seq = env.get(name)
        index = _eval(stmt.targets[0].slice, env, funcs, outside, depth)
        value = _eval(stmt.value, env, funcs, outside, depth)
        if not isinstance(seq, list) or not isinstance(index, int) or not isinstance(value, str) \
                or not -len(seq) <= index < len(seq):
            raise _NoEval
        seq[index] = value
    elif isinstance(stmt, ast.AugAssign) and isinstance(stmt.op, ast.Add) and isinstance(stmt.target, ast.Name):
        base, add = env.get(stmt.target.id), _eval(stmt.value, env, funcs, outside, depth)
        if not isinstance(base, list) or not isinstance(add, list):
            raise _NoEval
        env[stmt.target.id] = base + add
    elif isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call) and isinstance(stmt.value.func, ast.Attribute) \
            and isinstance(stmt.value.func.value, ast.Name) and not stmt.value.keywords:
        call = stmt.value
        seq = env.get(call.func.value.id)
        method = call.func.attr
        if not isinstance(seq, list) or method not in ("append", "extend", "insert", "remove"):
            raise _NoEval
        args = [_eval(a, env, funcs, outside, depth) for a in call.args]
        if method == "append" and len(args) == 1 and isinstance(args[0], str):
            seq.append(args[0])
        elif method == "extend" and len(args) == 1 and isinstance(args[0], list):
            seq.extend(args[0])
        elif method == "insert" and len(args) == 2 and isinstance(args[0], int) and isinstance(args[1], str):
            seq.insert(args[0], args[1])
        elif method == "remove" and len(args) == 1 and args[0] in seq:
            seq.remove(args[0])
        else:
            raise _NoEval
    elif isinstance(stmt, ast.ImportFrom):
        source = outside.absolute(module, stmt.level, stmt.module)
        for alias in stmt.names:
            if alias.name == "*":
                if source is None or outside.tree(source) is None:
                    env.clear()         # a module that is not found may rebind any name bound before it
                    env["INSTALLED_APPS"] = TAINT
                    continue
                inner = _module_env(outside, source, depth + 1)
                env.update({k: (list(v) if isinstance(v, list) else v) for k, v in inner.items()})
            else:
                funcs[alias.asname or alias.name] = f"{source}.{alias.name}" if source else None
                if source and outside.tree(source) is not None:
                    value = _module_env(outside, source, depth + 1).get(alias.name)
                    if value is not None:
                        env[alias.asname or alias.name] = list(value) if isinstance(value, list) else value
    elif isinstance(stmt, (ast.If, ast.Try, ast.For, ast.While, ast.With, ast.FunctionDef, ast.AsyncFunctionDef,
                           ast.ClassDef, ast.Delete, ast.AnnAssign, ast.Assign, ast.AugAssign, ast.Expr)):
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant):
            return
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and "INSTALLED_APPS" not in _mentions(
                stmt):
            return
        raise _NoEval


# -- apps: entry -> (name, label) ---------------------------------------------------------------------------------------

def _class_attr(outside: unwrap.Outside, module: str, node: ast.ClassDef, attr: str, depth: int = 0):
    """The string literal a class body assigns to `attr`, or through its bases; None when absent, _NoEval when it is
    assigned something else."""
    if depth > 10:
        raise _NoEval
    for stmt in node.body:
        if isinstance(stmt, ast.Assign) and any(isinstance(t, ast.Name) and t.id == attr for t in stmt.targets):
            if isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str):
                return stmt.value.value
            raise _NoEval
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.target.id == attr:
            if isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str):
                return stmt.value.value
            raise _NoEval
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and stmt.name == attr:
            raise _NoEval
    bases = outside.class_bases(module, node)
    if bases is None:
        raise _NoEval
    for base in bases:
        if base.endswith("AppConfig") and base.startswith("django."):
            continue
        found = outside.class_def(base)
        if found is None:
            raise _NoEval
        value = _class_attr(outside, found[0], found[2], attr, depth + 1)
        if value is not None:
            return value
    return None


def _is_app_config(outside: unwrap.Outside, module: str, node: ast.ClassDef, depth: int = 0) -> bool:
    if depth > 10:
        return False
    bases = outside.class_bases(module, node)
    for base in bases or []:
        if base in ("django.apps.AppConfig", "django.apps.config.AppConfig"):
            return True
        found = outside.class_def(base)
        if found is not None and _is_app_config(outside, found[0], found[2], depth + 1):
            return True
    return False


def _config(outside: unwrap.Outside, module: str, node: ast.ClassDef) -> Tuple[str, str]:
    name = _class_attr(outside, module, node, "name")
    if not name:
        raise _NoEval
    label = _class_attr(outside, module, node, "label") or name.rsplit(".", 1)[-1]
    return name, label


def config_of_entry(outside: unwrap.Outside, entry: str) -> Optional[Tuple[str, ast.ClassDef]]:
    """(module, class) of the AppConfig an INSTALLED_APPS entry selects: the entry itself when it names the class, else the
    one config class its `apps` module marks `default = True`, or the only one it defines. None when the entry is an app
    module with no config class; _NoEval when the choice cannot be read."""
    if outside.exists(entry):
        apps_module = f"{entry}.apps"
        found = outside.tree(apps_module)
        if found is not None:
            configs = []
            for stmt in found[0].body:
                if isinstance(stmt, ast.ClassDef) and _is_app_config(outside, apps_module, stmt):
                    default = None
                    for inner in stmt.body:
                        if isinstance(inner, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "default"
                                                                for t in inner.targets):
                            default = inner.value.value if isinstance(inner.value, ast.Constant) else "?"
                    configs.append((stmt, default))
            wanted = [c for c, d in configs if d is True] or [c for c, d in configs if d is None]
            if len(wanted) == 1 and not any(d is True for _c, d in configs if _c is not wanted[0]):
                return apps_module, wanted[0]
            if len(wanted) > 1:
                raise _NoEval
        return None
    module, _, cls = entry.rpartition(".")
    found = outside.class_def(entry) if module else None
    if found is None or not _is_app_config(outside, found[0], found[2]):
        raise _NoEval
    return found[0], found[2]


def app_of_entry(outside: unwrap.Outside, entry: str) -> Tuple[str, str]:
    """(name, label) of an INSTALLED_APPS entry; _NoEval when it cannot be read."""
    config = config_of_entry(outside, entry)
    if config is None:
        return entry, entry.rsplit(".", 1)[-1]
    return _config(outside, *config)


# -- the registry --------------------------------------------------------------------------------------------------------

class _Registry:
    """label -> (entry, app name, settings module), or None when the label is not read the same way everywhere."""

    def __init__(self, context: unwrap._Context) -> None:
        self.ok = False
        self.labels: Dict[str, Optional[Tuple[str, str, str]]] = {}
        outside = context.outside
        settings = sorted(m for m in context.modules if "settings" in m.rsplit(".", 1)[-1] or ".settings." in f".{m}.")
        lists: List[Tuple[str, List[str]]] = []
        for module in settings:
            tree = outside.tree(module)
            if tree is None or "INSTALLED_APPS" not in ast.dump(tree[0]):
                continue
            env = _module_env(outside, module)
            value = env.get("INSTALLED_APPS")
            if value is TAINT:
                return              # a settings module whose list is not read: no label is
            if isinstance(value, list):
                lists.append((module, value))
        if not lists:
            return
        per_settings = []
        for module, entries in lists:
            per_settings.append((module, self._labels(outside, entries)))
        every = set().union(*(t.keys() for _m, t in per_settings))
        for label in every:
            answers = {t.get(label, "absent") for _m, t in per_settings}
            first = next(iter(answers))
            if len(answers) == 1 and first is not None and first != "absent":
                module = next(m for m, t in per_settings if label in t)
                self.labels[label] = (*first, module)
            else:
                self.labels[label] = None
        self.ok = True

    @staticmethod
    def _labels(outside: unwrap.Outside, entries: List[str]) -> Dict[str, Optional[Tuple[str, str]]]:
        """label -> (entry, name), or None for a label several entries claim or an unread entry may."""
        found: Dict[str, List[Tuple[str, str]]] = {}
        unread: Set[str] = set()
        for entry in entries:
            try:
                name, label = app_of_entry(outside, entry)
            except (_NoEval, RecursionError):
                unread.add(entry.rsplit(".", 1)[-1])
                continue
            found.setdefault(label, []).append((entry, name))
        table: Dict[str, Optional[Tuple[str, str]]] = {}
        for label, apps in found.items():
            if len(apps) > 1:
                outer = [a for a in apps if a[1].split(".")[0] != ANY]
                apps = outer if len(outer) == 1 else apps
            table[label] = apps[0] if len(apps) == 1 else None
        for label in unread:
            table[label] = None
        return table


def _find_class(outside: unwrap.Outside, module: str, name: str, depth: int = 0) -> Optional[Tuple[str, str]]:
    """(module, class name) of the class the registry calls `name` (lower case) among the names `module` binds: its
    own classes, `from x import Name`, `from x import *`."""
    if depth > 8:
        return None
    found = outside.tree(module)
    if found is None:
        return None
    stars: List[str] = []
    hit: List[Tuple[str, str]] = []

    def scan(body: list) -> None:
        for stmt in body:
            if isinstance(stmt, ast.ClassDef) and stmt.name.lower() == name:
                hit.append((module, stmt.name))
            elif isinstance(stmt, ast.ImportFrom):
                source = outside.absolute(module, stmt.level, stmt.module)
                for alias in stmt.names:
                    if source is None:
                        continue
                    if alias.name == "*":
                        stars.append(source)
                    elif (alias.asname or alias.name).lower() == name:
                        inner = _find_class(outside, source, alias.name.lower(), depth + 1)
                        if inner:
                            hit.append(inner)
            elif isinstance(stmt, ast.If):
                scan(stmt.body)
                scan(stmt.orelse)
            elif isinstance(stmt, ast.Try):
                scan(stmt.body)
                for handler in stmt.handlers:
                    scan(handler.body)
                scan(stmt.orelse)

    scan(found[0].body)
    if not hit:
        for source in stars:
            inner = _find_class(outside, source, name, depth + 1)
            if inner:
                hit.append(inner)
    return hit[0] if len({h for h in hit}) == 1 else None


# -- the pass ---------------------------------------------------------------------------------------------------------------

def _shape(text: str):
    """(base expression, kind, links, method) for `X.objects.f(..).g(..).h` (kind "manager") and `X.h` (kind "attr");
    None for anything else."""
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
    if isinstance(receiver, ast.Attribute) and receiver.attr == "objects":
        return receiver.value, "manager", list(reversed(links)), method
    if not links and isinstance(node.value, (ast.Name, ast.Call)):
        return node.value, "attr", [], method
    return None


def apply(db: sqlite3.Connection, tier: str) -> Dict[str, int]:
    """Run the pass over `tier`; the counts of rows by what they were made."""
    rows = db.execute(SELECT, (tier,)).fetchall()
    if not rows:
        return {}
    meta = dict(db.execute("SELECT key, value FROM meta"))
    root = meta.get("root")
    if not root:
        return {}
    by_file: Dict[str, list] = {}
    for row in rows:
        by_file.setdefault(row[1], []).append(row)
    # only files that mention get_model can bind a model by it
    sources: Dict[str, Optional[str]] = {}
    for file in by_file:
        try:
            text = sourcetext.text(Path(root, file), "replace")
        except OSError:
            text = None
        sources[file] = text if text and "get_model" in text else None
    owned = {row[0] for row in rows if row[9] and row[9].startswith(NOTE)}
    if not owned and not any(sources.values()):
        return {}
    context = unwrap._Context(db, tier, root)
    registry = _Registry(context) if any(sources.values()) else None
    counts: Dict[str, int] = {}
    cache: dict = {}
    writes, files = [], set()
    for rowid, file, _line, _col, name, raw, raw_module, raw_resolution, resolution, note in rows:
        answer = None
        if sources.get(file) and registry is not None and registry.ok and (raw is None):
            answer = _answer(context, registry, cache, file, sources[file], name)
        if answer is None:
            if note and note.startswith(NOTE):
                answer = ("restored", (None, raw_module, raw_resolution, "[]", None, None, None, None, None))
            else:
                continue
        kind, values = answer
        counts[kind] = counts.get(kind, 0) + 1
        current = db.execute("SELECT " + ", ".join(COLUMNS) + " FROM edges WHERE rowid = ?", (rowid,)).fetchone()
        if tuple(values) != tuple(current):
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


def _file_facts(context: unwrap._Context, cache: dict, file: str, text: str) -> Optional[_File]:
    if file not in cache:
        module = context.module_of.get(file)
        try:
            tree = pyparse.parse(text)
        except (SyntaxError, ValueError):
            tree = None
        cache[file] = _File(module, tree, context.outside) if module and tree is not None else None
    return cache[file]


def _answer(context: unwrap._Context, registry: _Registry, cache: dict, file: str, text: str, name: Optional[str]):
    shape = _shape(name or "")
    if shape is None:
        return None
    facts = _file_facts(context, cache, file, text)
    if facts is None:
        return None
    base, kind, links, method = shape
    key = facts.model_of(base)
    if key is None:
        return None
    label, model_name = key
    app = registry.labels.get(label)
    if app is None:
        return None
    entry, app_name, settings = app
    models_module = f"{app_name}.models"
    found = _find_class(context.outside, models_module, model_name.lower())
    if found is None:
        return None
    symbol = f"{found[0]}.{found[1]}"
    line = context.mro(symbol)
    if line is None or unwrap.MODEL not in line:
        return None
    candidates = _manager_candidates(context, symbol, links, method) if kind == "manager" else \
        _attribute_candidates(context, line, method)
    if not candidates:
        return None
    text_name = " ".join((name or "").split())
    note = (f"{NOTE} {model_name} is get_model('{label}', '{model_name}'), and {settings}'s INSTALLED_APPS lists {entry} "
            f"for the label {label}, whose models module {models_module} gives {symbol}; the call "
            f"{text_name[:60]} runs {candidates[0]} unless the model's own manager or class replaces it")
    return ("likely", (None, None, "heuristic", json.dumps(candidates), note, None, None, None, None))


def _manager_candidates(context: unwrap._Context, model: str, links: List[str], method: str) -> List[str]:
    out: List[str] = []
    if all(link in unwrap.QUERYSET_RETURNS for link in links):
        runtime = unwrap.runtime_method(links, method)
    else:       # after a manager's own method the queryset's class is not followed: a QuerySet method still runs
        runtime = f"{unwrap.QUERYSET}.{method}" if method in unwrap.QUERYSET_METHODS else None
    if runtime and unwrap._runtime_known(context, runtime):
        out.append(runtime)
    out.extend(c for c in _custom(context, model, method) if c not in out)
    return out[:MAX_CANDIDATES]


def _custom(context: unwrap._Context, model: str, method: str) -> List[str]:
    """Workspace Manager and QuerySet subclasses that define `method`, those in the model's app first and alone when any."""
    pattern = "%." + method.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    owners = []
    for (symbol,) in context.db.execute(
            f"SELECT symbol FROM {context.sym_view} WHERE symbol LIKE ? ESCAPE '\\' AND symbol_kind = 'method'", (pattern,)):
        owner = symbol.rsplit(".", 1)[0]
        if owner not in context.classes:
            continue
        line = context.mro(owner)
        if line and any(c in (unwrap.QUERYSET, unwrap.BASE_MANAGER, "django.db.models.manager.Manager") or
                        c.endswith(".BaseManager") for c in line[1:]):
            owners.append(symbol)
    package = model.rsplit(".", 2)[0]
    near = [s for s in owners if s.startswith(package + ".")]
    return sorted(near or owners)[:MAX_CANDIDATES]


def _attribute_candidates(context: unwrap._Context, line: List[str], method: str) -> List[str]:
    for cls in line:
        if method in unwrap.MANAGER_NAMES:
            return []
        if context.symbol_exists(f"{cls}.{method}"):
            return [f"{cls}.{method}"]
    return []
