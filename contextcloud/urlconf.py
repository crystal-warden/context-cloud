"""Django's own entries into application code, read from the URLconf and settings source and never imported.

Django calls a view on each request, and names an app in INSTALLED_APPS or an `include("app.urls")`, with no call
statement in the application. The call graph therefore shows a view with no callers and two packages with nothing
between them. This pass, run after certification (`store.certify_full` and `incremental.State.certify` call `apply`
after `getmodel.apply`), writes what the URLconf and settings text says into the `framework_entries` table, one row each:

1. `route_function`: a `path(...)` or `re_path(...)` (resolved to django.urls) in a module level `urlpatterns` whose view is
   a name or dotted attribute that resolves to a function or method of the workspace.
2. `route_class`: the same with `K.as_view(...)` as the view, K a workspace class. `may_run` lists the verb methods
   (get, post, put, patch, delete, head, options) that K or its bases define, each by the first class of K's method
   resolution order that defines it. Which verb arrives is a runtime fact, so those methods are likely and no more.
3. `include`: `include("dotted.module")` with a literal string (or a string first in a literal tuple), or `include(module)`
   for a module the file imports. It links this URLconf to that module. An `include([...])` of a literal list is the same
   module's routes, read in place.
4. `installed_app`: each string literal an `INSTALLED_APPS` statement of a settings module holds, with its line. It is
   text, not a registry read (getmodel.py reads the registry): the line is what `between` shows a person.

`urlpatterns` is read as a literal list, `+=` of literal lists and `+` of them, in statement order at the top level of the
module. Everything else (a computed list, a `for`, an `if`, a view that is a call, a name the index cannot resolve) is
left unrecorded and never guessed.

A route's `reached` is `certain` only when the route's URLconf is the ROOT_URLCONF of every settings module that gives
one, or is reached from it through literal includes, and every settings module that mentions ROOT_URLCONF gives a
string literal. Otherwise it is `likely`: the route is in the text, but Django loads a URLconf only through ROOT_URLCONF
(or a request's own `urlconf`, which middleware may set) and the include chain, and the text does not prove the module is
on it. A verb method of a class view is `likely` whatever `reached` says, and so is a hook of `HOOKS` (`get_queryset`,
`get_context_data`, `form_valid`, `get_object`, `dispatch`) that a workspace class overrides, listed in `may_run` after the verbs.

The pass owns the rows of its four kinds: each run rewrites those of its tier, and `runtimeentries.py` writes the others. Only the saved tier is read.
"""
from __future__ import annotations

import ast
import json
import re
import sqlite3
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from contextcloud import sourcetext
from contextcloud import getmodel, settingsinherit, unwrap

SCHEMA = """
CREATE TABLE IF NOT EXISTS framework_entries (
  file        TEXT NOT NULL,
  tier        TEXT NOT NULL,
  line        INTEGER NOT NULL,
  kind        TEXT NOT NULL,          -- one of the kinds of urlconf.KINDS, djangoregistered.KINDS or runtimeentries' kinds, each pass writing its own
  module      TEXT NOT NULL,          -- the module of `file`: the URLconf or settings module the entry is written in
  declared_by TEXT,                   -- path, re_path or url for a route, include for an include
  pattern     TEXT,                   -- the route's literal pattern, the include's prefix, a template tag's or filter's name
                                      -- (djangoregistered.py), or the middleware class a middleware_method runs through
  route_name  TEXT,                   -- the literal name= of a route
  target      TEXT NOT NULL,          -- the function or class a route runs, the module an include names, or an app entry
  may_run     TEXT NOT NULL DEFAULT '[]',   -- route_class: JSON list of the verb methods it may run
  reached     TEXT                    -- route_function and route_class: certain or likely, as the module docstring says
);
CREATE INDEX IF NOT EXISTS framework_entries_target ON framework_entries (target, tier);
"""


def allow_kinds(db: sqlite3.Connection) -> None:
    """An index made while the table limited `kind` to this module's four kinds gets the table again without the limit,
    rows kept, so the pass that writes other kinds can insert them."""
    row = db.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'framework_entries'").fetchone()
    if row is None or "CHECK" not in row[0]:
        return
    db.executescript("DROP INDEX IF EXISTS framework_entries_target;"
                     " ALTER TABLE framework_entries RENAME TO framework_entries_limited;")
    db.executescript(SCHEMA)
    with db:
        db.execute("INSERT INTO framework_entries SELECT * FROM framework_entries_limited")
        db.execute("DROP TABLE framework_entries_limited")


VERBS = ("get", "post", "put", "patch", "delete", "head", "options")
# Methods Django's generic views call on their own while serving a request, by name. A workspace override counts only when a
# Django class later in the method resolution order defines the same name, which is what shows Django's code calls it.
HOOKS = ("setup", "dispatch", "get_queryset", "get_object", "get_context_data", "get_context_object_name", "get_template_names",
         "get_form", "get_form_class", "get_form_kwargs", "get_initial", "get_success_url", "form_valid", "form_invalid",
         "paginate_queryset", "get_paginate_by", "get_allow_empty", "render_to_response", "get_slug_field", "get_ordering",
         "get_redirect_url", "test_func", "handle_no_permission", "has_permission")
ROUTE_FUNCTIONS = frozenset(("django.urls.path", "django.urls.re_path", "django.urls.conf.path", "django.urls.conf.re_path",
                             "django.conf.urls.re_path", "django.conf.urls.url"))
INCLUDE_FUNCTIONS = frozenset(("django.urls.include", "django.urls.conf.include", "django.conf.urls.include"))
CALLABLE_KINDS = ("function", "method")
_DOTTED = re.compile(r"[A-Za-z_]\w*(\.[A-Za-z_]\w*)*$")
_FILTER = ("urlpatterns", "INSTALLED_APPS", "ROOT_URLCONF")


def is_settings_module(module: str) -> bool:
    """The same test getmodel.py uses to find the settings modules (one authority for what a settings module is)."""
    return "settings" in module.rsplit(".", 1)[-1] or ".settings." in f".{module}."


# -- reading one URLconf ------------------------------------------------------------------------------------------------------

class Reader:
    def __init__(self, context: unwrap._Context) -> None:
        self.context = context
        self.outside = context.outside
        self._kinds: Dict[str, Optional[str]] = {}
        self._verbs: Dict[str, List[str]] = {}
        # The URLconf modules where a route list or an include was left unrecorded, so the text does not show everything the module
        # routes to (`apply` keeps them in the `meta` table for `adminentries`, which must not call a site unserved past them).
        self.unread: Set[str] = set()

    def kind_of(self, symbol: str) -> Optional[str]:
        if symbol not in self._kinds:
            row = self.context.db.execute(
                f"SELECT symbol_kind FROM {self.context.sym_view} WHERE symbol = ? LIMIT 1", (symbol,)).fetchone()
            self._kinds[symbol] = row[0] if row else None
        return self._kinds[symbol]

    def workspace_symbol(self, module: str, expr, kinds: Tuple[str, ...]) -> Optional[str]:
        """The workspace symbol of one of `kinds` that the name or dotted attribute `expr` reads in `module`, through
        its imports and any re-export; None when it is not one."""
        return self.dotted_symbol(self.outside.dotted_name(module, expr), kinds)

    def dotted_symbol(self, dotted: Optional[str], kinds: Tuple[str, ...]) -> Optional[str]:
        """The workspace symbol of one of `kinds` that the dotted name `dotted` reaches, through any re-export; None when
        it is not one."""
        if dotted is None:
            return None
        if self.kind_of(dotted) in kinds:
            return dotted
        home, rest = self.outside.split(dotted)
        if home is None or len(rest) != 1:
            return None
        found = self.outside.canonical(home, rest[0])
        if found is None:
            return None
        symbol = f"{found[0]}.{found[1]}"
        return symbol if self.kind_of(symbol) in kinds else None

    def verbs(self, cls: str) -> List[str]:
        """The verb methods K or its bases define, each as `owner.verb` of the first class of K's method resolution order
        that defines it, then the hooks of `HOOKS` that a workspace class of that order overrides over a Django definition.
        A base the index cannot follow leaves only K's own methods."""
        if cls not in self._verbs:
            line = self.context.mro(cls) or [cls]
            found = []
            for verb in VERBS:
                for owner in line:
                    if self._defines(owner, verb):
                        found.append(f"{owner}.{verb}")
                        break
            found += self._hooks(line)
            self._verbs[cls] = found
        return self._verbs[cls]

    def _hooks(self, line: List[str]) -> List[str]:
        found = []
        for hook in HOOKS:
            owners = [owner for owner in line if self._defines(owner, hook)]
            if owners and owners[0] in self.context.classes and any(
                    owner.startswith("django.views.") or owner.startswith("django.contrib.auth.mixins.") for owner in owners[1:]):
                found.append(f"{owners[0]}.{hook}")
        return found

    def _defines(self, owner: str, name: str) -> bool:
        if owner in self.context.classes:
            return self.context.symbol_exists(f"{owner}.{name}")
        found = self.outside.class_def(owner)
        return found is not None and any(
            isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and stmt.name == name for stmt in found[2].body)

    def elements(self, expr) -> List[ast.Call]:
        """The calls a literal list, tuple or `+` of them holds; whatever else is in it is left out."""
        if isinstance(expr, (ast.List, ast.Tuple)):
            return [item for item in expr.elts if isinstance(item, ast.Call)]
        if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
            return self.elements(expr.left) + self.elements(expr.right)
        return []

    def read(self, file: str, module: str, tree: ast.Module) -> List[dict]:
        """The entries of `module`'s urlpatterns, in order. A plain assignment replaces what came before."""
        calls: List[ast.Call] = []
        for stmt in tree.body:
            if isinstance(stmt, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "urlpatterns" for t in stmt.targets):
                calls = self.elements(stmt.value)
                self._check_listed(module, stmt.value)
            elif isinstance(stmt, ast.AugAssign) and isinstance(stmt.op, ast.Add) and isinstance(stmt.target, ast.Name) \
                    and stmt.target.id == "urlpatterns":
                calls = calls + self.elements(stmt.value)
                self._check_listed(module, stmt.value)
            elif any(isinstance(node, ast.Name) and node.id == "urlpatterns" for node in ast.walk(stmt)) \
                    and not isinstance(stmt, (ast.Import, ast.ImportFrom, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                self.unread.add(module)     # an `if`, a loop, `urlpatterns.append(...)`: a route may be added that nothing records
        entries: List[dict] = []
        for call in calls:
            self._route(file, module, call, entries)
        return entries

    def _check_listed(self, module: str, expr) -> None:
        """Mark `module` unread when a route list holds an item or a part that `elements` does not turn into a call: a starred
        value, a name, a computed list."""
        if isinstance(expr, (ast.List, ast.Tuple)):
            if any(not isinstance(item, ast.Call) for item in expr.elts):
                self.unread.add(module)
        elif isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
            self._check_listed(module, expr.left)
            self._check_listed(module, expr.right)
        else:
            self.unread.add(module)

    def _route(self, file: str, module: str, call: ast.Call, entries: List[dict]) -> None:
        declared = self.outside.dotted_name(module, call.func)
        if declared not in ROUTE_FUNCTIONS:
            return
        pattern = _argument(call, 0, ("route", "regex"))
        view = _argument(call, 1, ("view",))
        name = _argument(call, None, ("name",))
        base = {"file": file, "module": module, "declared_by": declared.rsplit(".", 1)[1],
                "pattern": pattern.value if _is_text(pattern) else None,
                "route_name": name.value if _is_text(name) else None, "line": call.lineno, "may_run": [], "reached": None}
        if isinstance(view, ast.Call):
            if self.outside.dotted_name(module, view.func) in INCLUDE_FUNCTIONS:
                self._include(file, module, view, base, entries)
            elif isinstance(view.func, ast.Attribute) and view.func.attr == "as_view":
                cls = self.workspace_symbol(module, view.func.value, ("class",))
                if cls is not None:
                    entries.append({**base, "kind": "route_class", "target": cls, "may_run": self.verbs(cls)})
        elif isinstance(view, (ast.Name, ast.Attribute)):
            function = self.workspace_symbol(module, view, CALLABLE_KINDS)
            if function is not None:
                entries.append({**base, "kind": "route_function", "target": function})

    def _include(self, file: str, module: str, include: ast.Call, base: dict, entries: List[dict]) -> None:
        argument = _argument(include, 0, ("arg",))
        if isinstance(argument, ast.Tuple) and argument.elts:       # include((module, app_name))
            argument = argument.elts[0]
        if isinstance(argument, ast.List):
            self._check_listed(module, argument)
            for call in self.elements(argument):
                self._route(file, module, call, entries)
            return
        if _is_text(argument):
            target = argument.value
        elif isinstance(argument, (ast.Name, ast.Attribute)):
            target = self.outside.dotted_name(module, argument)
            if target is None or not self.outside.exists(target):
                self.unread.add(module)
                return
        else:
            self.unread.add(module)
            return
        entries.append({**base, "kind": "include", "declared_by": "include", "route_name": None, "target": target})


def _is_text(node) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def _argument(call: ast.Call, position: Optional[int], keywords: Tuple[str, ...]):
    for keyword in call.keywords:
        if keyword.arg in keywords:
            return keyword.value
    if position is not None and len(call.args) > position and not any(isinstance(a, ast.Starred) for a in call.args[:position + 1]):
        return call.args[position]
    return None


# -- settings -------------------------------------------------------------------------------------------------------------------

def installed_app_strings(tree: ast.Module) -> List[Tuple[int, str]]:
    """(line, text) of each dotted string literal in the top level statements that build INSTALLED_APPS, following the
    names those statements read (`INSTALLED_APPS = BASE + [...]`) one assignment at a time."""
    statements = []
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign):
            names = {t.id for t in stmt.targets if isinstance(t, ast.Name)}
        elif isinstance(stmt, (ast.AugAssign, ast.AnnAssign)) and isinstance(stmt.target, ast.Name):
            names = {stmt.target.id}
        elif isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call) and isinstance(stmt.value.func, ast.Attribute) \
                and isinstance(stmt.value.func.value, ast.Name) and stmt.value.func.attr in ("append", "extend", "insert"):
            names = {stmt.value.func.value.id}
        else:
            continue
        statements.append((names, stmt))
    wanted = {"INSTALLED_APPS"}
    chosen: List[ast.stmt] = []
    grew = True
    while grew:
        grew = False
        for names, stmt in statements:
            if stmt not in chosen and names & wanted:
                chosen.append(stmt)
                wanted |= {n.id for n in ast.walk(stmt) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
                grew = True
    found = []
    for stmt in sorted(chosen, key=lambda s: s.lineno):
        for node in ast.walk(stmt):
            if _is_text(node) and _DOTTED.match(node.value):
                found.append((node.lineno, node.value))
    return found


def _root_urlconfs(outside: unwrap.Outside, settings: List[str], texts: Dict[str, str]) -> Tuple[Set[str], bool]:
    """(the ROOT_URLCONF strings the settings modules give, whether every module that mentions ROOT_URLCONF gave one). A module
    that only star imports one is read too, since the name it inherits is its own, but one that inherits none gives nothing."""
    roots: Set[str] = set()
    clean = True
    for module in settings:
        mentioned = "ROOT_URLCONF" in texts[module]
        dynamic = _merges_at_run_time(outside, module)
        if not mentioned and "import *" not in texts[module] and not dynamic:
            continue
        value = getmodel._module_env(outside, module).get("ROOT_URLCONF")
        if not mentioned and value is None:
            clean = clean and not dynamic      # a star import that brings no ROOT_URLCONF gives none, run time code may give one
            continue
        if isinstance(value, str):
            roots.add(value)
        else:
            clean = False
    return roots, clean


def _merges_at_run_time(outside: unwrap.Outside, module: str) -> bool:
    """Whether the settings module runs code that binds names (settingsinherit.py), so it may give a ROOT_URLCONF it never names."""
    found = outside.tree(module)
    return found is not None and any(merge.is_run_time for merge in settingsinherit.merges_in(found[0].body))


def closure(root: str, links: Dict[str, Set[str]]) -> Set[str]:
    """The URLconf modules `root` reaches through literal includes (a root reaches itself)."""
    seen, pending = {root}, [root]
    while pending:
        for target in links.get(pending.pop(), ()):
            if target not in seen:
                seen.add(target)
                pending.append(target)
    return seen


def _reached(roots: Set[str], links: Dict[str, Set[str]]) -> Set[str]:
    """The URLconf modules every root reaches, through literal includes (a root reaches itself)."""
    reached: Optional[Set[str]] = None
    for root in roots:
        seen = closure(root, links)
        reached = seen if reached is None else reached & seen
    return reached or set()


ROOTS_META = "urlconf_roots"           # JSON {"roots": [...], "clean": bool}: the ROOT_URLCONF strings and whether each settings module that mentions it gave one
UNREAD_META = "urlconf_unread"         # JSON list of the URLconf modules where a route list or an include was left unrecorded


def served_modules(db: sqlite3.Connection) -> Tuple[Optional[Set[str]], str]:
    """(the URLconf modules that ROOT_URLCONF reaches by any root, or None when the text does not settle them, why it does not).
    Settled means every settings module that mentions ROOT_URLCONF gives a string, at least one does, and no module the roots
    reach has a route list or an include that `Reader` left unrecorded. Only the saved tier is read."""
    meta = dict(db.execute("SELECT key, value FROM meta WHERE key IN (?, ?)", (ROOTS_META, UNREAD_META)))
    if ROOTS_META not in meta:
        return None, "ROOT_URLCONF is not read"
    given = json.loads(meta[ROOTS_META])
    if not given["clean"]:
        return None, "a settings module's ROOT_URLCONF is not a plain string"
    if not given["roots"]:
        return None, "no settings module gives a ROOT_URLCONF"
    links: Dict[str, Set[str]] = {}
    for module, target in db.execute("SELECT module, target FROM framework_entries WHERE tier = 'saved' AND kind = 'include'"):
        links.setdefault(module, set()).add(target)
    reached: Set[str] = set()
    for root in given["roots"]:
        reached |= closure(root, links)
    if reached & set(json.loads(meta.get(UNREAD_META, "[]"))):
        return None, "a URLconf that ROOT_URLCONF reaches has a route list or an include the text does not settle"
    return reached, ""


# -- the pass ---------------------------------------------------------------------------------------------------------------------

# The kinds of row this module writes and replaces.
KINDS = ("route_function", "route_class", "include", "installed_app")

INSERT = ("INSERT INTO framework_entries (file, tier, line, kind, module, declared_by, pattern, route_name, target, may_run,"
          " reached) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)")


def apply(db: sqlite3.Connection, tier: str) -> Dict[str, int]:
    """Rewrite the framework entries of `tier`; the counts of rows by kind. Only the saved tier holds any."""
    if tier != "saved":
        return {}
    meta = dict(db.execute("SELECT key, value FROM meta"))
    root = meta.get("root")
    candidates: Dict[str, Tuple[str, str]] = {}      # module -> (file, text) of the files that mention a URLconf or settings name
    if root:
        for file, module in db.execute("SELECT file, module FROM files WHERE tier = 'saved'"):
            try:
                text = sourcetext.text(Path(root, file), "replace")
            except OSError:
                continue
            if any(word in text for word in _FILTER):
                candidates[module] = (file, text)
    rows: List[tuple] = []
    counts: Dict[str, int] = {}
    given_roots: Set[str] = set()
    given_clean = True
    unread: Set[str] = set()
    if candidates:
        context = unwrap._Context(db, tier, root)
        reader = Reader(context)
        entries: List[dict] = []
        for module, (file, text) in sorted(candidates.items()):
            found = context.outside.tree(module)
            if found is None:
                continue
            if "urlpatterns" in text:
                entries += reader.read(file, module, found[0])
            if is_settings_module(module) and "INSTALLED_APPS" in text:
                entries += [{"file": file, "module": module, "kind": "installed_app", "declared_by": None, "pattern": None,
                             "route_name": None, "line": line, "target": name, "may_run": [], "reached": None}
                            for line, name in installed_app_strings(found[0])]
        settings = sorted(m for m in candidates if is_settings_module(m))
        roots, clean = _root_urlconfs(context.outside, settings, {m: candidates[m][1] for m in settings})
        given_roots, given_clean, unread = roots, clean, reader.unread
        links: Dict[str, Set[str]] = {}
        for entry in entries:
            if entry["kind"] == "include":
                links.setdefault(entry["module"], set()).add(entry["target"])
        traced = _reached(roots, links) if clean and roots else set()
        for entry in entries:
            if entry["kind"] in ("route_function", "route_class"):
                entry["reached"] = "certain" if entry["module"] in traced else "likely"
            counts[entry["kind"]] = counts.get(entry["kind"], 0) + 1
            rows.append((entry["file"], tier, entry["line"], entry["kind"], entry["module"], entry["declared_by"],
                         entry["pattern"], entry["route_name"], entry["target"], json.dumps(entry["may_run"]), entry["reached"]))
    with db:
        # Only the kinds this module writes: other modules write their own kinds into the same table.
        db.execute("DELETE FROM framework_entries WHERE tier = ? AND kind IN (%s)" % ",".join("?" * len(KINDS)), (tier, *KINDS))
        db.executemany(INSERT, rows)
        db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (ROOTS_META, json.dumps(
            {"roots": sorted(given_roots), "clean": given_clean})))
        db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (UNREAD_META, json.dumps(sorted(unread))))
    return counts


# -- what the commands read ----------------------------------------------------------------------------------------------------

def _rows(db: sqlite3.Connection, where: str, parameters: tuple) -> List[dict]:
    try:
        cursor = db.execute(
            "SELECT file, line, kind, module, declared_by, pattern, route_name, target, may_run, reached FROM framework_entries"
            f" WHERE tier = 'saved' AND {where} ORDER BY file, line", parameters)
    except sqlite3.OperationalError:      # an index written before this table existed
        return []
    return [{"file": f, "line": l, "kind": k, "module": m, "declared_by": d, "pattern": p, "route_name": n, "target": t,
             "may_run": json.loads(r), "reached": c} for f, l, k, m, d, p, n, t, r, c in cursor]


def routes_to(db: sqlite3.Connection, function: str) -> List[dict]:
    """The routes by which Django runs `function` (a function, a method or a class): where the route is, the URLconf
    module, the pattern and name, `via` (`function`, `class`, `verb` for a verb method of a class view, or `hook` for a method Django calls on it), `certainty` and
    `why` it is that, and for a class what it `may_run`."""
    found = []
    for row in _rows(db, "kind IN ('route_function', 'route_class') AND (target = ? OR may_run LIKE ?)",
                     (function, f'%"{function}"%')):
        if row["target"] == function:
            via, certainty = ("function" if row["kind"] == "route_function" else "class"), row["reached"]
            why = ("ROOT_URLCONF reaches this URLconf through literal includes" if certainty == "certain" else
                   "the text routes it, but ROOT_URLCONF and the include chain do not provably reach this URLconf")
        elif function in row["may_run"]:
            certainty = "likely"
            if function.rsplit(".", 1)[1] in VERBS:
                via, why = "verb", "the HTTP verb that arrives decides whether the class view runs it"
            else:
                via, why = "hook", "Django calls this hook of the class view while it serves a request, when the verb that arrives reaches it"
        else:
            continue
        found.append({"file": row["file"], "line": row["line"], "urlconf": row["module"], "declared_by": row["declared_by"],
                      "pattern": row["pattern"], "route_name": row["route_name"], "via": via,
                      "class": row["target"] if via in ("verb", "hook") else None, "certainty": certainty, "why": why,
                      "may_run": row["may_run"] if via == "class" else []})
    return found


def string_entries(db: sqlite3.Connection) -> List[dict]:
    """Every `include` and INSTALLED_APPS string: `module` (the one it is written in), `kind` (`include` or
    `INSTALLED_APPS`), `names` (the dotted string), `file` and `line`."""
    return [{"module": row["module"], "kind": "INSTALLED_APPS" if row["kind"] == "installed_app" else "include",
             "names": row["target"], "file": row["file"], "line": row["line"]}
            for row in _rows(db, "kind IN ('include', 'installed_app')", ())]
