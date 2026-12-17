"""The model classes of the installed apps that are not the workspace's own, read from their source in the environment.

A delete of a model removes every row that points at it with `on_delete=CASCADE`, whichever app the pointing model belongs to.
`modelgraph.py` follows those relations, so it needs the models of the installed packages (`django.contrib.auth.User`, an
authentication or token app's tables) as well as the workspace's. This module reads them and never imports them.

For each `INSTALLED_APPS` entry that is not an app of the workspace it reads the `models` module of its package, the
module Django imports to find its models, and follows each import of a module of the same package, since a class there
is defined when `models` runs. A class counts when its order reaches `django.db.models.Model`. An app with no `models` module has
no models.

The reading is all or nothing. When one entry cannot be read (its configuration class is computed, its package is not in the
environment, a `models` module it imports is missing), `classes` is None and the graph keeps its rule for a model of a
package, which is that its cascade is not known. A model Django builds at run time (a historical copy of a table, a model made
by a metaclass of a package) is in no source file, so it is not seen here.
"""
from __future__ import annotations

import ast
from typing import Dict, List, Optional, Set, Tuple

from contextcloud import getmodel, unwrap
from contextcloud.entryreading import Reading

MODEL = unwrap.MODEL
Placement = Tuple[str, str]       # (the package of the app, its label)


class InstalledModels:
    """The classes of the installed packages' models by app, or None when some installed app could not be read."""

    def __init__(self, reading: Reading) -> None:
        self.reading = reading
        self.classes: Optional[List[str]] = None
        self.placement: Dict[str, Placement] = {}
        self.why = ""
        self._by_name: Dict[str, List[str]] = {}
        self._read()

    # -- reading the apps
    def _read(self) -> None:
        outside = self.reading.outside
        found: List[str] = []
        apps: Dict[str, str] = {}
        for entry in self.reading.installed:
            app = self._app(entry)
            if app is None:
                return self._fail(f"the app {entry} is not read")
            package, label = app
            if self._is_workspace_app(package):
                continue
            if not outside.exists(package):
                return self._fail(f"the package {package} is not in the environment")
            if not outside.exists(f"{package}.models"):
                continue
            module_classes = self._module_classes(f"{package}.models", package, set())
            if module_classes is None:
                return self._fail(f"the models of {package} are not read")
            apps[package] = label
            found += module_classes
        for symbol in found:
            # a class belongs to the deepest installed app whose package holds its module
            owner = max((package for package in apps if symbol.startswith(package + ".")), key=len, default=None)
            if owner is not None and symbol not in self.placement:
                self.placement[symbol] = (owner, apps[owner])
        self.classes = sorted({symbol for symbol in found if symbol in self.placement and self._is_model(symbol)})
        for symbol in self.classes:
            self._by_name.setdefault(symbol.rsplit(".", 1)[-1].lower(), []).append(symbol)

    def _app(self, entry: str) -> Optional[Placement]:
        """(package, label) of an `INSTALLED_APPS` entry. A configuration class whose `name` is computed
        (`name = pkg.__name__`) is read as the entry's own package with the default label, which is what such a class gives,
        unless it sets a `label`."""
        try:
            return getmodel.app_of_entry(self.reading.outside, entry)
        except (getmodel._NoEval, RecursionError):
            pass
        apps = self.reading.outside.tree(f"{entry}.apps")
        if apps is None or not self.reading.outside.exists(entry) or any(
                isinstance(node, ast.Name) and node.id == "label" for node in ast.walk(apps[0])):
            return None
        return entry, entry.rsplit(".", 1)[-1]

    def _fail(self, why: str) -> None:
        self.classes, self.why = None, why

    def _is_workspace_app(self, package: str) -> bool:
        return any(module == package or module.startswith(package + ".") for module in self.reading.context.modules)

    def _is_model(self, symbol: str) -> bool:
        line = self.reading.context.mro(symbol)
        return line is not None and MODEL in line

    def _module_classes(self, module: str, package: str, seen: Set[str]) -> Optional[List[str]]:
        """The classes `module` defines and those of the modules of `package` it imports, or None when an import of such a
        module cannot be followed."""
        if module in seen:
            return []
        seen.add(module)
        found = self.reading.outside.tree(module)
        if found is None:
            return None
        classes: List[str] = []
        pending = [found[0].body]
        while pending:
            for statement in pending.pop():
                if isinstance(statement, ast.ClassDef):
                    classes.append(f"{module}.{statement.name}")
                elif isinstance(statement, (ast.If, ast.Try)):
                    pending += [statement.body, statement.orelse]
                    if isinstance(statement, ast.Try):
                        pending += [handler.body for handler in statement.handlers] + [statement.finalbody]
                elif isinstance(statement, (ast.Import, ast.ImportFrom)):
                    for source in self._imported_modules(module, statement):
                        if source != package and not source.startswith(package + "."):
                            continue
                        if not self.reading.outside.exists(source):
                            continue
                        more = self._module_classes(source, package, seen)
                        if more is None:
                            return None
                        classes += more
        return classes

    def _imported_modules(self, module: str, statement) -> List[str]:
        """The modules an import statement runs: the module a `from` names, the submodules `from . import a` names, or the
        modules an `import a.b` names."""
        outside = self.reading.outside
        if isinstance(statement, ast.Import):
            return [alias.name for alias in statement.names]
        source = outside.absolute(module, statement.level, statement.module)
        if source is None:
            return []
        named = [f"{source}.{alias.name}" for alias in statement.names if alias.name != "*" and outside.exists(f"{source}.{alias.name}")]
        return named if statement.module is None else [source, *named]

    # -- a class setting that tests the installed apps
    def listed(self, module: str, test: ast.AST) -> Optional[bool]:
        """What `"pkg.app" in settings.INSTALLED_APPS` (or `not in`), written in `module`, is when every settings module that
        lists the apps agrees: a package whose models switch themselves on or off by it
        (`abstract = "rest_framework.authtoken" not in settings.INSTALLED_APPS`). None when `test` is any other expression or the
        settings modules differ."""
        if not (isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.ops[0], (ast.In, ast.NotIn))
                and isinstance(test.left, ast.Constant) and isinstance(test.left.value, str)
                and self.reading.outside.dotted_name(module, test.comparators[0]) == "django.conf.settings.INSTALLED_APPS"):
            return None
        answers = {test.left.value in apps for apps in self._app_lists().values()}
        if len(answers) != 1:
            return None
        return answers.pop() is isinstance(test.ops[0], ast.In)

    def _app_lists(self) -> Dict[str, List[str]]:
        found: Dict[str, List[str]] = {}
        for file, target in self.reading.context.db.execute(
                "SELECT file, target FROM framework_entries WHERE tier = 'saved' AND kind = 'installed_app' ORDER BY file, line"):
            found.setdefault(file, []).append(target)
        return found

    # -- asking
    def candidates(self, name: str, label: Optional[str] = None, package: Optional[str] = None) -> List[str]:
        """Every installed model called `name`, in the app with the label `label` or in the package `package` when given."""
        return [symbol for symbol in self._by_name.get(name.lower(), [])
                if (label is None or self.placement[symbol][1] == label) and (package is None or self.placement[symbol][0] == package)]

    def names_other_app(self, symbol: str) -> bool:
        """Whether the class sets an `app_label`, which would put it in an app other than its package's."""
        located = self.reading.outside.class_def(symbol)
        return located is None or any(isinstance(node, ast.Name) and node.id == "app_label" for node in ast.walk(located[2]))
