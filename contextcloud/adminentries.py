"""The methods Django's admin calls on a `ModelAdmin` that the workspace registers, built on `adminsite.py`'s reading of the site.

A `ModelAdmin` is registered by `admin.site.register(Model, Admin)` (the default site, named as `adminsite.SITE_NAMES` names it,
with the class as the second argument or as `admin_class=`) or by `@admin.register(Model)` on the class. A class that is registered
by neither is never built, and none of its methods is recorded. For a registered class the admin runs, with no call statement in
the workspace, the methods below. Each is an `admin_hook` row, `declared_by` says how Django comes to call it, `pattern` is the
admin class and `route_name` is the model it is registered for when the registration names one workspace class.

Every method is found along the method resolution order of the registered class, through the workspace classes of it (a base
`ModelAdmin` that several admins share), and the first workspace class that binds the name gives the row, in the file of that
class. A name an earlier class binds some other way (a property, an assignment) or that a class outside the workspace binds first
gives no row.

- `hook`: a method that a workspace class of the admin's order defines and that a class of Django's source later in the order
  defines too, which is what shows Django's own code calls it (`get_queryset`, `save_model`, `has_change_permission`,
  `formfield_for_dbfield`, `get_changelist`, and every other name Django's `ModelAdmin` or its bases define). The names in
  `ADMIN_HOOKS` are listed even when Django's classes are not read, since each is a name Django calls. A name of the form
  `__x__` other than `__init__` is Python's and not a hook.
- `action`: a string in the class's `actions` that names a method of the admin, or a name in it that is a workspace function. The
  changelist form runs the action the person picks.
- `list_display`, `readonly_fields`: a string in the class's list that names a method of the admin, a method of the registered
  model (found along the model's order), or a workspace function in the list. The changelist and the change form call it for each
  row.
- `list_filter`: a workspace class in the class's list, alone or as the second item of a `(field, FilterClass)` tuple. Each
  method it defines that a class of Django's source later in its order defines (`lookups`, `queryset`, `choices`) is a row.

`adminlists.py` reads each list through the workspace bases: a literal list or tuple, a sum of such values, or `Base.list_display`
of a workspace class. A list that is built any other way is not read and nothing is recorded for it. It is not guessed at either:
`reading.unread` holds the admin class, the attribute and why, and `runtimeentries.apply` keeps them in the index's `meta` table
under `runtime_entries_unread`. The methods of a name listed in a list that the admin and the model do not define are fields, and are
left alone.

A site the workspace builds (`staff_site = StaffAdminSite(name="staff")`, a call of `AdminSite` or of a workspace subclass bound
once at module level) is read like `admin.site`: `staff_site.register(Model, Admin)` and `@admin.register(Model, site=staff_site)`
register the class. Such a site is served only when a URLconf that ROOT_URLCONF reaches (as `urlconf.served_modules` reads it, through the literal
includes) binds `urlpatterns` with `staff_site.urls` in it. When the text does not settle which URLconfs those are (a ROOT_URLCONF
that is not a plain string, none given, or a reached URLconf with a route list or include that is left unrecorded), any module
that binds `urlpatterns` and writes `staff_site.urls` counts, and an unserved row says so in `unserved_basis`. A class
registered only on sites that no URLconf serves keeps its rows, and each carries `unserved_site` in `may_run`, which `calls` shows
as the reason the page cannot be reached. A class that is also registered on the default site, or on a site the text does not
settle, is not marked.

A method that a subclass's override calls with `super()` and that a base admin of the workspace defines gets its own row with
`declared_by` `super` when no other row of the class names it, and `may_run` holds `super_from`, the overriding function. The walk
goes on through the next base.

Which hook runs depends on the page a person opens and which action runs on the one they pick, so every row is likely.
"""
from __future__ import annotations

import ast
from typing import Dict, List, NamedTuple, Optional, Tuple

from contextcloud import adminlists, adminsite, djangoruntime, urlconf
from contextcloud.entryreading import FUNCTIONS, MODEL_ADMIN, Reading, row

REGISTER_DECORATORS = frozenset(("django.contrib.admin.register", "django.contrib.admin.decorators.register"))
SITE_CLASSES = frozenset(("django.contrib.admin.sites.AdminSite", "django.contrib.admin.AdminSite"))
SUPER = "super"
ADMIN_HOOKS = ("get_queryset", "save_model", "save_formset", "save_related", "delete_model", "delete_queryset", "get_form",
               "get_fields", "get_fieldsets", "get_readonly_fields", "get_list_display", "get_list_filter", "get_search_results",
               "get_actions", "get_urls", "has_module_permission", "has_view_permission", "has_add_permission",
               "has_change_permission", "has_delete_permission", "formfield_for_foreignkey", "formfield_for_manytomany",
               "formfield_for_dbfield", "changelist_view", "change_view", "add_view", "delete_view", "history_view",
               "render_change_form", "response_add", "response_change", "log_addition", "log_change", "log_deletion")
LISTED = ("list_display", "readonly_fields")
ACTIONS = "actions"
LIST_FILTER = "list_filter"
INIT = "__init__"


class Method(NamedTuple):
    """The function a class's order gives a name: its class, its tree, and the file and module that class is written in."""
    owner: str
    node: ast.AST
    file: str
    module: str


def read(reading: Reading) -> List[dict]:
    registered = _registrations(reading)
    rows: List[dict] = []
    for cls, _file, _module, _node in reading.classes_below((MODEL_ADMIN,)):
        if cls not in registered:
            continue
        model, unserved, basis = registered[cls]
        own = _hooks(reading, cls, model)
        own += _actions(reading, cls, model)
        for attribute in LISTED:
            own += _listed(reading, cls, model, attribute)
        own += _filters(reading, cls, model)
        own = list({(entry["declared_by"], entry["target"], entry["pattern"]): entry for entry in own}.values())
        own += _super_rows(reading, cls, model, own)
        if unserved is not None:
            for entry in own:
                entry["may_run"] = {**(entry["may_run"] or {}), "unserved_site": unserved}
                if basis:
                    entry["may_run"]["unserved_basis"] = basis
        rows += own
    return rows


def _sites(reading: Reading) -> Tuple[Dict[str, bool], str]:
    """(symbol -> whether a URLconf serves it, for each admin site the workspace builds at module level, and why ROOT_URLCONF
    could not be used to decide it, or an empty string when it was)."""
    sites: Dict[str, bool] = {}
    for _file, module, tree in reading.files():
        for statement in tree.body:
            if isinstance(statement, ast.Assign) and len(statement.targets) == 1 and isinstance(statement.targets[0], ast.Name) \
                    and isinstance(statement.value, ast.Call) and len(reading.outside.bindings(module, statement.targets[0].id) or []) == 1:
                made = reading.canonical(module, statement.value.func)
                if made is not None and (made in SITE_CLASSES or any(base in SITE_CLASSES for base in reading.chain(made) or [])):
                    sites[f"{module}.{statement.targets[0].id}"] = False
    reached, unsettled = urlconf.served_modules(reading.context.db)
    for _file, module, tree in reading.files():
        if reached is not None and module not in reached:
            continue
        for statement in tree.body:
            targets = statement.targets if isinstance(statement, ast.Assign) else [getattr(statement, "target", None)]
            if any(isinstance(target, ast.Name) and target.id == "urlpatterns" for target in targets):
                for node in ast.walk(statement):
                    if isinstance(node, ast.Attribute) and node.attr == "urls" and reading.canonical(module, node.value) in sites:
                        sites[reading.canonical(module, node.value)] = True
    return sites, unsettled


def _registered_site(reading: Reading, module: str, expr, sites: Dict[str, bool]) -> Tuple[bool, Optional[str]]:
    """(whether `expr` is a site the text settles, its symbol or None for the default site)."""
    if reading.outside.dotted_name(module, expr) in adminsite.SITE_NAMES:
        return True, None
    key = reading.canonical(module, expr)
    return (True, key) if key in sites else (False, None)


def _registrations(reading: Reading) -> Dict[str, Tuple[Optional[str], Optional[str], str]]:
    """admin class symbol -> (the one workspace model it is registered for, or None when it is registered for several or
    for a model the workspace does not define, the sites no URLconf serves that it is registered on, or None when any
    registration is on the default site or on one the text does not settle, and `_sites`' reason that ROOT_URLCONF did not
    decide it)."""
    sites, basis = _sites(reading)
    found: Dict[str, List[Tuple[Optional[str], Optional[str]]]] = {}
    for _file, module, tree in reading.files():
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                admin = f"{module}.{node.name}"
                for decorator in node.decorator_list:
                    if isinstance(decorator, ast.Call) and reading.outside.dotted_name(module, decorator.func) in REGISTER_DECORATORS:
                        given = next((k.value for k in decorator.keywords if k.arg == "site"), None)
                        settled, site = _registered_site(reading, module, given, sites) if given is not None else (True, None)
                        found.setdefault(admin, []).extend((model, site if settled else "?") for model in
                                                            _models(reading, module, decorator.args))
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "register":
                settled, site = _registered_site(reading, module, node.func.value, sites)
                admin_class = _admin_argument(node) if settled else None
                admin = reading.symbol(module, admin_class, ("class",)) if admin_class is not None else None
                if admin is not None:
                    found.setdefault(admin, []).extend((model, site) for model in _models(reading, module, node.args[:1]))
    result = {}
    for admin, registered in found.items():
        models = [model for model, _site in registered]
        names = {site for _model, site in registered}
        unserved = sorted(names) if names and None not in names and "?" not in names and not any(sites.get(n) for n in names) else None
        result[admin] = (models[0] if len(models) == 1 else None, ", ".join(unserved) if unserved else None, basis)
    return result


def _admin_argument(call: ast.Call):
    """The admin class of `site.register(Model, Admin)` or `site.register(Model, admin_class=Admin)`."""
    if len(call.args) >= 2:
        return call.args[1]
    return next((keyword.value for keyword in call.keywords if keyword.arg == "admin_class"), None)


def _models(reading: Reading, module: str, arguments: list) -> List[Optional[str]]:
    models: List[Optional[str]] = []
    for argument in arguments:
        for expr in (argument.elts if isinstance(argument, (ast.List, ast.Tuple)) else [argument]):
            models.append(reading.symbol(module, expr, ("class",)))
    return models or [None]


# -- the methods of a class's order -------------------------------------------------------------------------------------------

def _definer(reading: Reading, cls: str, name: str, after: Optional[str] = None) -> Optional[Method]:
    """The one function that an instance of `cls` runs for `name`, when the first class of its order that binds the name is a
    workspace class that binds it with a plain `def` the index holds as a method. With `after`, the search starts at the class
    that follows `after` in the order, which is the function `super().<name>()` of a method of `after` runs."""
    line = reading.chain(cls) or []
    if after is not None:
        line = line[line.index(after) + 1:] if after in line else []
    for owner in line:
        if owner not in reading.context.classes:
            if djangoruntime.binding_of(reading.context, owner, name) in ("method", "other"):
                return None
            continue
        located = reading.outside.class_def(owner)
        file = reading.class_file(owner)
        if located is None or file is None:
            return None
        module, _name, node = located
        body = reading.own_method(owner, node, name)
        if body is not None:
            return Method(owner, body, file, module)
        if reading.outside.bindings(module, name, cls=node):
            return None
    return None


def _function_names(reading: Reading, cls: str) -> List[str]:
    """The names that the bodies of the workspace classes of the order of `cls` define as functions, in order."""
    names: Dict[str, None] = {}
    for owner in reading.chain(cls) or []:
        located = reading.outside.class_def(owner) if owner in reading.context.classes else None
        if located is not None:
            names.update({stmt.name: None for stmt in located[2].body if isinstance(stmt, FUNCTIONS)})
    return list(names)


def _django_called(reading: Reading, cls: str, name: str, known: Tuple[str, ...] = ()) -> bool:
    """Whether Django's own code is shown to call `name` on an instance of `cls`: a class of Django's source later in the order
    defines it. A name Python uses (`__repr__`) is not one Django calls as a hook, `__init__` is."""
    if name.startswith("__") and name.endswith("__") and name != INIT:
        return False
    return reading.django_defines(cls, name, strict=name not in known)


def _called_methods(reading: Reading, cls: str, known: Tuple[str, ...] = ()) -> List[Method]:
    found = []
    for name in _function_names(reading, cls):
        method = _definer(reading, cls, name)
        if method is not None and _django_called(reading, cls, name, known):
            found.append(method)
    return found


def _super_rows(reading: Reading, cls: str, model: Optional[str], rows: List[dict]) -> List[dict]:
    """A row for each method a row's method reaches by `super().<name>()` when a workspace base of the order defines it and no
    row of the class names it already."""
    known = {entry["target"] for entry in rows}
    found: List[dict] = []
    pending = list(rows)
    while pending:
        entry = pending.pop()
        owner, _dot, name = entry["target"].rpartition(".")
        located = reading.outside.class_def(owner) if owner in (reading.chain(cls) or []) else None
        method = reading.own_method(owner, located[2], name) if located is not None else None
        if method is None or not _calls_super(method, name):
            continue
        base = _definer(reading, cls, name, after=owner)
        if base is None or f"{base.owner}.{base.node.name}" in known:
            continue
        known.add(f"{base.owner}.{base.node.name}")
        made = _method_row(base, SUPER, cls, model)
        made["may_run"] = {"super_from": entry["target"]}
        found.append(made)
        pending.append(made)
    return found


def _calls_super(method: ast.AST, name: str) -> bool:
    """Whether the body calls `super().<name>(...)`."""
    return any(isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == name
               and isinstance(node.func.value, ast.Call) and isinstance(node.func.value.func, ast.Name)
               and node.func.value.func.id == "super" for node in ast.walk(method))


def _method_row(method: Method, declared_by: str, admin: str, model: Optional[str]) -> dict:
    return row(method.file, method.module, method.node.lineno, "admin_hook", declared_by,
               f"{method.owner}.{method.node.name}", admin, model)


def _hooks(reading: Reading, cls: str, model: Optional[str]) -> List[dict]:
    return [_method_row(method, "hook", cls, model) for method in _called_methods(reading, cls, ADMIN_HOOKS)]


# -- what the lists name ---------------------------------------------------------------------------------------------------------

def _read_list(reading: Reading, cls: str, attribute: str) -> List[adminlists.Listed]:
    """The items of the admin's list, with the reason it is not read kept in `reading.unread` when it is not."""
    result = adminlists.read_list(reading, cls, attribute)
    if result.problem:
        reading.unread.append({"pass": "admin", "symbol": cls, "what": attribute, "why": result.problem})
    return result.items


def _actions(reading: Reading, cls: str, model: Optional[str]) -> List[dict]:
    rows = []
    for item in _read_list(reading, cls, ACTIONS):
        if isinstance(item.expr, ast.Constant) and isinstance(item.expr.value, str):
            method = _definer(reading, cls, item.expr.value)
            if method is not None:
                rows.append(_method_row(method, "action", cls, model))
        else:
            symbol = reading.symbol(item.module, item.expr, ("function",))
            if symbol is not None:
                rows.append(row(reading.class_file(item.owner) or "", item.module, item.expr.lineno, "admin_hook", "action",
                                symbol, cls, model))
    return rows


def _listed(reading: Reading, cls: str, model: Optional[str], attribute: str) -> List[dict]:
    rows = []
    for item in _read_list(reading, cls, attribute):
        if isinstance(item.expr, ast.Constant) and isinstance(item.expr.value, str):
            method = _definer(reading, cls, item.expr.value) or (
                _definer(reading, model, item.expr.value) if model is not None else None)
            if method is not None:
                rows.append(_method_row(method, attribute, cls, model))
        elif not isinstance(item.expr, ast.Constant):
            symbol = reading.symbol(item.module, item.expr, ("function",))
            if symbol is not None:
                rows.append(row(reading.class_file(item.owner) or "", item.module, item.expr.lineno, "admin_hook", attribute,
                                symbol, cls, model))
    return rows


def _filters(reading: Reading, cls: str, model: Optional[str]) -> List[dict]:
    """The methods of each workspace filter class the admin's `list_filter` names, which Django calls to build and apply it."""
    rows = []
    for item in _read_list(reading, cls, LIST_FILTER):
        expr = item.expr
        if isinstance(expr, (ast.Tuple, ast.List)) and len(expr.elts) == 2:
            expr = expr.elts[1]
        filter_class = reading.symbol(item.module, expr, ("class",)) if not isinstance(expr, ast.Constant) else None
        if filter_class is not None:
            rows += [_method_row(method, LIST_FILTER, cls, model) for method in _called_methods(reading, filter_class)]
    return rows
