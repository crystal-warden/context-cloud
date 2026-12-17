"""`request.user` in a view: which class's method `request.user.has_perm(...)` runs, read from the settings and Django's source.

`AuthenticationMiddleware.process_request` sets `request.user = SimpleLazyObject(lambda: get_user(request))`. The lazy object
forwards every attribute to what `get_user` returns, and `auth.get_user` returns an instance of the project's user model
(`AUTH_USER_MODEL`, default `auth.User`, built by the backend that holds the session's user id) or an `AnonymousUser`. So a call
`request.user.m(...)` runs `m` of the user model class or `m` of `AnonymousUser`, and which one is a fact about the visitor.
`viewrequest` calls this module once it has shown that the receiver is the request of a view.

**What is read, never imported.**

- `MIDDLEWARE` in each settings module (`getmodel._module_env`, the reader the registry of installed packages uses). The auth middleware must be
  listed, and the list must be a literal the reader followed.
- `AUTH_USER_MODEL` in each settings module, or Django's default (`global_settings`); the label is resolved through the
  registry `getmodel` builds from `INSTALLED_APPS` to the class of that app's models module.
- `AUTHENTICATION_BACKENDS`: absent, or every entry a class of `django.contrib.auth.backends`.
- Every middleware class's module, for a store to an attribute named `user`, outside `django.contrib.auth.middleware`.
- Every write of `.user` in the workspace outside test files (a test builds its own request, and the view it passes it to
  directly is a caller, which `viewrequest` already counts). A write through `self` or `cls` is not a write to a request unless
  the class is one.

**The answer.** The method on each class is the first definition along its method resolution order (`djangoruntime.definer`). A
class whose chain binds the name nowhere has no such method, and a call that reaches it raises instead of running anything, so
the other class's method is the only one that can run. A view known to see an authenticated user only (Django's
`login_required`, or `LoginRequiredMixin` first in a class based view's order) runs the user model's.

- *certain*: every fact above holds and exactly one class can run the method;
- *likely*, both candidates offered: a visitor may be anonymous or authenticated, or one of the facts is not proved, which the
  note names (a custom backend, a middleware that writes `user`, a settings module that does not list the middleware);
- left as it was: no settings module is read, the middleware is listed nowhere, or neither class defines the method.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from contextcloud import djangoruntime, getmodel, unwrap

AUTH_MIDDLEWARE = "django.contrib.auth.middleware.AuthenticationMiddleware"
AUTH_MIDDLEWARE_MODULE = "django.contrib.auth.middleware"
ANONYMOUS_USER = "django.contrib.auth.models.AnonymousUser"
DEFAULT_USER_MODEL = "auth.User"
DEFAULT_USER_APP = "django.contrib.auth"
SETTINGS_DEFAULTS = "django.conf.global_settings"
BACKENDS_PREFIX = "django.contrib.auth.backends."
TEST_DIRECTORIES = frozenset(("test", "tests"))


class UserSettings:
    """What the workspace's settings modules say about the user, each read once."""

    def __init__(self, context: unwrap._Context) -> None:
        self.context = context
        self.modules = djangoruntime.settings_modules(context)
        self.environments = {module: getmodel._module_env(context.outside, module) for module in self.modules}
        self._outside_assignments: Dict[str, bool] = {}

    def value(self, module: str, name: str):
        """(the module's list or string, or None when it does not set the name, whether the reader followed it)."""
        value = self.environments[module].get(name)
        if value is None:
            return None, not djangoruntime.module_mentions(self.context, module, name)
        if isinstance(value, str) or (isinstance(value, list) and all(isinstance(item, str) for item in value)):
            return value, True
        return None, False

    def changed_unread(self, module: str, name: str) -> bool:
        """Whether a top level statement the reader does not run (an `if`, a loop, a function) mentions the name: it may add to
        a list or take from it, and the reader keeps the list as it was before that statement."""
        found = self.context.outside.tree(module)
        plain = (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.Expr, ast.Import, ast.ImportFrom)
        return found is not None and any(
            not isinstance(stmt, plain) and any(isinstance(node, ast.Name) and node.id == name for node in ast.walk(stmt))
            for stmt in found[0].body)

    def assigned_outside(self, name: str) -> bool:
        """Whether a file that is not a settings module assigns the name, as `NAME = ...`, `NAME=...` (`override_settings`) or a
        dict key (`{"NAME": ...}`)."""
        if name not in self._outside_assignments:
            pattern = re.compile(r"""["']?\b""" + name + r"""\b["']?\s*(?::|=(?!=))""")
            files = [row[0] for row in self.context.db.execute("SELECT file FROM files WHERE tier = 'saved'")]
            settings_files = {row[0] for row in self.context.db.execute(
                "SELECT file FROM files WHERE tier = 'saved' AND module IN (%s)" % ",".join("?" * len(self.modules)),
                self.modules)} if self.modules else set()
            found = False
            for file in files:
                if file in settings_files:
                    continue
                try:
                    found = pattern.search(Path(self.context.meta["root"], file).read_text(errors="replace")) is not None
                except (OSError, TypeError, KeyError):
                    found = True
                if found:
                    break
            self._outside_assignments[name] = found
        return self._outside_assignments[name]


class UserFacts:
    """The user model, the anonymous class and what could make `request.user` something else, read once for the run."""

    def __init__(self, context: unwrap._Context) -> None:
        self.context = context
        self.settings = UserSettings(context)
        self.problems: List[str] = []
        self.middleware_listed = self._read_middleware()
        self.user_classes = self._read_user_classes()
        self._read_backends()
        self._written: Optional[List[Tuple[str, int]]] = None

    @property
    def usable(self) -> bool:
        """Whether `request.user` is set by the auth middleware in at least one settings module."""
        return self.middleware_listed

    # -- the settings
    def _read_middleware(self) -> bool:
        settings = self.settings
        if not settings.modules:
            return False
        listed, missing = [], []
        for module in settings.modules:
            value, read = settings.value(module, "MIDDLEWARE")
            if not read or (value is not None and not isinstance(value, list)):
                self.problems.append(f"MIDDLEWARE of {module} is not read")
            elif value and AUTH_MIDDLEWARE in value:
                listed.append(module)
                self._scan_middleware(value)
                if settings.changed_unread(module, "MIDDLEWARE"):
                    self.problems.append(f"MIDDLEWARE of {module} is changed in a statement the reader does not run")
            else:
                missing.append(module)
        if settings.assigned_outside("MIDDLEWARE"):
            self.problems.append("MIDDLEWARE is set outside the settings modules")
        if listed and missing:
            self.problems.append(f"{', '.join(missing)} does not list the auth middleware")
        return bool(listed)

    def _scan_middleware(self, entries: List[str]) -> None:
        """Appends a problem for each middleware class whose module stores an attribute named `user`."""
        outside = self.context.outside
        for entry in entries:
            module, _rest = outside.split(entry)
            if module is None:
                self.problems.append(f"the middleware {entry} is not read")
            elif module != AUTH_MIDDLEWARE_MODULE and _stores_user(outside.tree(module)[0]):
                self.problems.append(f"the middleware module {module} sets user")

    def _read_user_classes(self) -> List[str]:
        """The user model classes the settings give, one for each distinct AUTH_USER_MODEL."""
        settings, outside = self.settings, self.context.outside
        default = getmodel._module_env(outside, SETTINGS_DEFAULTS).get("AUTH_USER_MODEL") or DEFAULT_USER_MODEL
        labels: Set[str] = set()
        for module in settings.modules:
            value, read = settings.value(module, "AUTH_USER_MODEL")
            if not read or (value is not None and not isinstance(value, str)):
                self.problems.append(f"AUTH_USER_MODEL of {module} is not a string literal")
            else:
                labels.add(value or default)
        if settings.assigned_outside("AUTH_USER_MODEL"):
            self.problems.append("AUTH_USER_MODEL is set outside the settings modules")
        registry = getmodel._Registry(self.context)
        if not registry.ok and labels:
            self.problems.append("INSTALLED_APPS is not read, so the package of the user model is not confirmed")
        classes: List[str] = []
        for label in sorted(labels):
            app, _, model = label.partition(".")
            found = registry.labels.get(app) if registry.ok else None
            if found is None and not registry.ok and label == DEFAULT_USER_MODEL:
                found = (None, DEFAULT_USER_APP)       # Django's own app, the only one the default label can mean
            located = getmodel._find_class(outside, f"{found[1]}.models", model.lower()) if found and model else None
            if located is None:
                self.problems.append(f"the class of AUTH_USER_MODEL {label} is not read")
            else:
                classes.append(f"{located[0]}.{located[1]}")
        return classes

    def _read_backends(self) -> None:
        settings = self.settings
        for module in settings.modules:
            value, read = settings.value(module, "AUTHENTICATION_BACKENDS")
            if not read or isinstance(value, str) or settings.changed_unread(module, "AUTHENTICATION_BACKENDS"):
                self.problems.append(f"AUTHENTICATION_BACKENDS of {module} is not read")
            elif value and any(not entry.startswith(BACKENDS_PREFIX) for entry in value):
                other = next(entry for entry in value if not entry.startswith(BACKENDS_PREFIX))
                self.problems.append(f"AUTHENTICATION_BACKENDS of {module} lists {other}, whose get_user may return another class")
        if settings.assigned_outside("AUTHENTICATION_BACKENDS"):
            self.problems.append("AUTHENTICATION_BACKENDS is set outside the settings modules")

    # -- the workspace's own writes of user
    def writes_user(self, request_classes: Set[str]) -> Optional[str]:
        """The place of a write to an attribute named `user` that may reach a request: any receiver except `self` or `cls` of a
        class that is not a request class, in a file that is not a test; None when there is none."""
        if self._written is None:
            self._written = []
            view = self.context.edge_view
            rows = self.context.db.execute(
                f"SELECT file, line, subject FROM {view} WHERE kind = 'writes_attribute' AND name = 'user' ORDER BY file, line"
            ).fetchall()
            by_file: Dict[str, List[Tuple[int, Optional[str]]]] = {}
            for file, line, subject in rows:
                if not _is_test_file(file):
                    by_file.setdefault(file, []).append((line, subject))
            for file, places in by_file.items():
                receivers = self._receivers(file)
                for line, subject in places:
                    owner = subject.rsplit(".", 1)[0] if subject else None
                    for receiver in receivers.get(line, ["?"]):
                        if receiver in ("self", "cls") and owner in self.context.classes and owner not in request_classes:
                            continue
                        self._written.append((file, line))
                        break
        return f"{self._written[0][0]}:{self._written[0][1]}" if self._written else None

    def _receivers(self, file: str) -> Dict[int, List[str]]:
        module = self.context.module_of.get(file)
        found = self.context.outside.tree(module) if module else None
        receivers: Dict[int, List[str]] = {}
        if found is None:
            return receivers
        for node in ast.walk(found[0]):
            if isinstance(node, ast.Attribute) and node.attr == "user" and isinstance(node.ctx, ast.Store):
                receivers.setdefault(node.lineno, []).append(node.value.id if isinstance(node.value, ast.Name) else "?")
        return receivers

    # -- the two classes
    def targets(self, method: str, authenticated: bool) -> Optional[Tuple[List[str], List[str]]]:
        """(the methods `request.user.<method>()` may run, what is not proved), or None when neither class defines it.
        `authenticated` is whether the view only runs for a logged in user."""
        context = self.context
        if not self.user_classes:
            return None                          # the user model is not read, so only the anonymous class could be named
        runs: List[Tuple[str, str]] = []
        for cls in [*self.user_classes, *([] if authenticated else [ANONYMOUS_USER])]:
            owner = djangoruntime.definer(context, cls, method)
            if owner is not None:
                runs.append((cls, f"{owner}.{method}"))
            elif not _lacks(context, cls, method):
                return None                      # bound some other way (a property, a hook), so no method is named
        if not runs:
            return None
        names: List[str] = []
        for _cls, name in runs:
            if name not in names:
                names.append(name)
        problems = list(dict.fromkeys(self.problems))
        written = [owner for cls, _name in runs for owner in (cls, *(djangoruntime.chain(context, cls) or ()))]
        if context.is_written(written, method):
            problems.append(f"the workspace writes {method} of a user class")
        if len(names) > 1:
            problems.append("the visitor may be anonymous or logged in, and each class runs its own " + method)
        return names, problems


def _lacks(context: unwrap._Context, cls: str, name: str) -> bool:
    """Whether no class of `cls`'s order binds `name` or a lookup hook, so an instance has no such attribute."""
    line = djangoruntime.chain(context, cls)
    if line is None:
        return False
    return all(djangoruntime.binding_of(context, owner, hook) is None
               for owner in line if not owner.startswith("builtins.") for hook in (name, "__getattr__", "__getattribute__"))


def _stores_user(tree: ast.Module) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "user" and isinstance(node.ctx, ast.Store):
            return True
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "setattr" \
                and len(node.args) > 1 and isinstance(node.args[1], ast.Constant) and node.args[1].value == "user":
            return True
    return False


def _is_test_file(file: str) -> bool:
    parts = file.split("/")
    name = parts[-1]
    return bool(TEST_DIRECTORIES & set(parts[:-1])) or name.startswith("test_") or name.endswith("_test.py") or name == "conftest.py"
