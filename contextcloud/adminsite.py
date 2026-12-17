"""The default admin site: `admin.site.register(Topic)` runs `django.contrib.admin.sites.AdminSite.register`.

`django.contrib.admin.site` is a `DefaultAdminSite`, a `LazyObject`, so Jedi has no class to look the method up in and the
call is unknown. At run time the first attribute read runs `LazyObject.__getattr__`, which reads the attribute of the wrapped
object, and the wrapped object is made once by `DefaultAdminSite._setup`: `import_string(<the admin app's config>.default_site)()`.
So the method that runs is the one the class named by `default_site` defines, found along that class's order. This pass
reads each link from source and never imports anything, and runs after certification like `unwrap` (`store.certify_full` and
`incremental.State.certify` call `apply`).

**What is read.**

- `django.contrib.admin.sites`: `site` is bound once to `DefaultAdminSite()`, that class has `LazyObject` as its only base, binds
  no attribute lookup hook of its own and its `_setup` is the two statements above. `LazyObject.__getattr__` is
  `new_method_proxy(getattr)`. If the installed Django differs, nothing is proved and the answer is likely.
- The admin app config. The `INSTALLED_APPS` of the workspace's settings modules, read as `getmodel` reads them, give the entry
  whose app label is `admin` (`django.contrib.admin`, or a project's own `AdminConfig` subclass), and `default_site` is the
  string literal that config class or a base assigns. The class it names is read through the workspace or the installed
  package, and the method is the first definition along its order (`djangoruntime.definer`).

**Certain, likely, unknown.**

- *certain* when every link above is read, the method is not one `DefaultAdminSite` or `LazyObject` binds itself, nothing in the
  workspace writes `site` of the admin module or the method of the class, and the target exists in the environment;
- *likely*, with Django's own default (`AdminConfig.default_site`, read from source) as the candidate, when the registry is not
  read (no settings module, a computed `INSTALLED_APPS`, an app label two entries claim) or the config's `default_site` is not a
  literal, and with the class that was read when something in the workspace writes `site` or the method;
- left as it was (unknown) when the receiver is not `django.contrib.admin.site`, the method is not one the site class defines,
  or Django's source is not in the environment.

A row that carries this pass's note and no longer qualifies goes back to what certification gave a call Jedi had no answer for.
"""
from __future__ import annotations

import ast
import sqlite3
from typing import Dict, Optional, Tuple

from contextcloud import djangoruntime, getmodel, unwrap

SITE_NAMES = frozenset(("django.contrib.admin.site", "django.contrib.admin.sites.site"))
SITES_MODULE = "django.contrib.admin.sites"
LAZY = "django.utils.functional.LazyObject"
ADMIN_LABEL = "admin"
DEFAULT_CONFIG_ENTRY = "django.contrib.admin"
WRITTEN_OWNERS = ["django.contrib.admin", SITES_MODULE]

SELECT = ("SELECT rowid, file, line, col, name, subject, raw_target, raw_module, raw_resolution, note FROM edges WHERE tier = ? "
          "AND kind = 'calls' AND name LIKE '%.%' AND (note LIKE ? OR (raw_target IS NULL AND resolution = 'unknown' AND file IN "
          "(SELECT file FROM edges WHERE tier = ? AND kind = 'imports' AND raw_target LIKE 'django.contrib.admin%')))")


def apply(db: sqlite3.Connection, tier: str) -> Dict[str, int]:
    """Run the pass over `tier`; the counts of rows by what they were made."""
    rows = db.execute(SELECT, (tier, djangoruntime.ADMIN_SITE_NOTE + "%", tier)).fetchall()
    if not rows:
        return {}
    meta = dict(db.execute("SELECT key, value FROM meta"))
    if not meta.get("root"):
        return {}
    context = unwrap._Context(db, tier, meta["root"])
    facts = _Facts(context)
    counts: Dict[str, int] = {}
    writes, files = [], set()
    for rowid, file, _line, _col, name, subject, raw, raw_module, raw_resolution, note in rows:
        answer = _answer(context, facts, file, name, subject)
        if answer is None:
            if not (note and note.startswith(djangoruntime.ADMIN_SITE_NOTE)):
                continue
            answer = djangoruntime.restored_row(raw, raw_module, raw_resolution)
        kind, values = answer
        counts[kind] = counts.get(kind, 0) + 1
        current = db.execute("SELECT " + ", ".join(unwrap.COLUMNS) + " FROM edges WHERE rowid = ?", (rowid,)).fetchone()
        if tuple(values) != tuple(current):
            writes.append((*values, rowid))
            files.add(file)
    if writes:
        with db:
            db.executemany(unwrap.UPDATE, writes)
        from contextcloud import incremental
        state = incremental.state_of(db, tier)
        if state is not None and state.changed_files is not None:
            state.changed_files |= files
    return counts


class _Facts:
    """What the Django source and the settings say about the default site, read once for the run."""

    def __init__(self, context: unwrap._Context) -> None:
        self.context = context
        self.wrapper_problem = self._wrapper_problem()
        self.config: Tuple[Optional[str], Optional[str], Optional[str]] = self._config()   # (class, default, how it failed)

    # -- django.contrib.admin.sites
    def _wrapper_problem(self) -> Optional[str]:
        """Why `site` is not proved to forward to a class made by `_setup`, or None when it is."""
        outside = self.context.outside
        found = outside.canonical(SITES_MODULE, "site")
        if found is None or found[2] != "assign" or not isinstance(found[3], (ast.Assign, ast.AnnAssign)):
            return "django.contrib.admin.sites does not bind site once"
        value = found[3].value
        if not (isinstance(value, ast.Call) and not value.args and not value.keywords
                and outside.dotted_name(found[0], value.func) == f"{found[0]}.DefaultAdminSite"):
            return "site is not DefaultAdminSite()"
        cls = outside.class_def(f"{SITES_MODULE}.DefaultAdminSite")
        if cls is None or outside.class_bases(cls[0], cls[2]) != [LAZY]:
            return "DefaultAdminSite is not a LazyObject alone"
        for hook in ("__getattr__", "__getattribute__"):
            if outside.bindings(cls[0], hook, cls=cls[2]):
                return f"DefaultAdminSite binds {hook}"
        setup = [stmt for stmt in cls[2].body if isinstance(stmt, ast.FunctionDef) and stmt.name == "_setup"]
        if len(setup) != 1 or not self._setup_builds_default_site(cls[0], setup[0]):
            return "DefaultAdminSite._setup is not import_string(the admin config's default_site)()"
        lazy = outside.class_def(LAZY)
        proxy = outside.bindings(lazy[0], "__getattr__", cls=lazy[2]) if lazy else None
        if not proxy or len(proxy) != 1 or proxy[0][0] != "assign" or not isinstance(proxy[0][1], ast.Assign) \
                or not self._is_getattr_proxy(lazy[0], proxy[0][1].value):
            return "LazyObject.__getattr__ is not new_method_proxy(getattr)"
        return None

    def _setup_builds_default_site(self, module: str, setup: ast.FunctionDef) -> bool:
        body = setup.body
        if len(body) != 2 or not all(isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 for stmt in body):
            return False
        first, second = body
        outside = self.context.outside
        if not isinstance(first.targets[0], ast.Name) or not isinstance(first.value, ast.Call) or len(first.value.args) != 1 \
                or first.value.keywords or outside.dotted_name(module, first.value.func) != "django.utils.module_loading.import_string":
            return False
        argument = first.value.args[0]
        if not (isinstance(argument, ast.Attribute) and argument.attr == "default_site" and isinstance(argument.value, ast.Call)):
            return False
        lookup = argument.value
        if not (isinstance(lookup.func, ast.Attribute) and lookup.func.attr == "get_app_config" and len(lookup.args) == 1
                and isinstance(lookup.args[0], ast.Constant) and lookup.args[0].value == ADMIN_LABEL and not lookup.keywords
                and outside.dotted_name(module, lookup.func.value) == "django.apps.apps"):
            return False
        target = second.targets[0]
        return (isinstance(target, ast.Attribute) and target.attr == "_wrapped" and isinstance(target.value, ast.Name)
                and target.value.id == setup.args.args[0].arg and isinstance(second.value, ast.Call)
                and isinstance(second.value.func, ast.Name) and second.value.func.id == first.targets[0].id
                and not second.value.args and not second.value.keywords)

    def _is_getattr_proxy(self, module: str, value) -> bool:
        return (isinstance(value, ast.Call) and len(value.args) == 1 and not value.keywords
                and self.context.outside.dotted_name(module, value.func) == "django.utils.functional.new_method_proxy"
                and isinstance(value.args[0], ast.Name) and value.args[0].id == "getattr")

    # -- the admin app config
    def _config(self) -> Tuple[Optional[str], Optional[str], Optional[str]]:
        """(the class `default_site` names, the string, why it was not read) for the admin app of the workspace's settings, or
        Django's own default when the settings are not read."""
        context = self.context
        registry = getmodel._Registry(context)
        entry, how = DEFAULT_CONFIG_ENTRY, None
        if registry.ok:
            found = registry.labels.get(ADMIN_LABEL)
            if found is None:
                how = "the settings do not read one app with the label admin"
            else:
                entry = found[0]
        else:
            how = "INSTALLED_APPS is not read from the settings"
        try:
            config = getmodel.config_of_entry(context.outside, entry)
            default = getmodel._class_attr(context.outside, *config, "default_site") if config else None
        except (getmodel._NoEval, RecursionError):
            config, default = None, None
        if not default:
            return None, None, how or f"{entry} gives no literal default_site"
        found_class = context.outside.class_def(default)
        if found_class is None:
            return None, default, how or f"{default} is not a class the environment holds"
        return f"{found_class[0]}.{found_class[1]}", default, how

    def own_default(self) -> Optional[str]:
        """Django's own admin config's `default_site`, the candidate when the settings do not prove another."""
        try:
            config = getmodel.config_of_entry(self.context.outside, DEFAULT_CONFIG_ENTRY)
            default = getmodel._class_attr(self.context.outside, *config, "default_site") if config else None
        except (getmodel._NoEval, RecursionError):
            return None
        found = self.context.outside.class_def(default) if default else None
        return f"{found[0]}.{found[1]}" if found else None


def _answer(context: unwrap._Context, facts: _Facts, file: str, name: str, subject: Optional[str]):
    parts = name.split(".")
    module = context.module_of.get(file)
    if len(parts) < 2 or not all(p.isidentifier() for p in parts) or not module:
        return None
    placed = context.identity(module, subject, parts[:-1])
    if placed is None or placed[0] != "import" or placed[1] not in SITE_NAMES:
        return None
    method = parts[-1]
    forwarded = [djangoruntime.binding_of(context, cls, method) for cls in (f"{SITES_MODULE}.DefaultAdminSite", LAZY)]
    if any(state is not None for state in forwarded):
        return None             # the site or the lazy wrapper runs the attribute itself, which is not what this pass reads
    read_class, default, failed = facts.config
    candidate_class = read_class or facts.own_default()
    if candidate_class is None:
        return None
    runner = djangoruntime.definer(context, candidate_class, method)
    if runner is None:
        return None
    target = f"{runner}.{method}"
    if not unwrap._runtime_known(context, target):
        return None
    shown = ".".join(parts[:-1])
    reasons = []
    if facts.wrapper_problem:
        reasons.append(facts.wrapper_problem)
    if failed:
        reasons.append(failed)
    classes = [candidate_class, *(djangoruntime.chain(context, candidate_class) or [])]
    if context.is_written(WRITTEN_OWNERS, "site") or context.is_written(classes, method):
        reasons.append("the workspace writes site or the method")
    if reasons:
        return djangoruntime.likely_row(
            [target], f"{djangoruntime.ADMIN_SITE_NOTE}: {shown} is django.contrib.admin.site, a LazyObject over the class the "
                      f"admin config names, and {method} would run {target}, but {'; '.join(reasons)}")
    return unwrap._certain(
        context, target, f"{djangoruntime.ADMIN_SITE_NOTE}: {shown} is django.contrib.admin.site, a LazyObject whose _setup "
                         f"builds {default}() from the admin config's default_site, so {method} runs {target}") \
        or djangoruntime.likely_row([target], f"{djangoruntime.ADMIN_SITE_NOTE}: {shown} would run {target}, which no "
                                              "distribution of the environment holds")
