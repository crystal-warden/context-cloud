"""The class based view a URLconf routes: whether `request` and `self.request` in its methods are what Django hands them.

`K.as_view()` returns a function `view(request, *args, **kwargs)` that builds `K(**initkwargs)`, calls `self.setup(request, *args,
**kwargs)` and returns `self.dispatch(request, *args, **kwargs)`. `View.setup` stores the request as `self.request`, and
`View.dispatch` calls `handler(request, *args, **kwargs)` for the verb method it looked up. So in a verb method of K the second
parameter is the request the server built, and `self.request` is that same object in every method of K that runs after `setup`.
`viewrequest` answers calls on those two receivers as it does for a view function, and asks this module what is proved about the
class. Everything is read from source (the workspace and the environment), never imported.

**Proved (no problem named)** when, for K and every workspace class below it:

- the order of classes is read and holds Django's `View`, and no class of it is from `rest_framework` (a DRF view wraps the
  request, and `viewrequest` leaves it alone);
- `View.as_view`, `View.setup` and `View.dispatch` read as above, so the request the server builds is the one they pass on;
- every other class of the order that defines `setup` or `dispatch` hands the request to `super()` unchanged (Django's mixins
  and the workspace's own);
- no call in the workspace builds K or a class below it outside a URLconf, names its `as_view` or `setup` there, or calls the
  method (a test passes its own request, a subclass calls `super().get(request)`).

A route that is a file of its own for a class does not matter: only a route's `as_view()` at the top level of a file that holds a
route is ignored. What fails is a problem, and `viewrequest` makes the call likely with it in the note.

`authenticated` says the class puts Django's `LoginRequiredMixin` before any `dispatch` that does not hand on, so a verb runs only
for a logged in user (`viewuser` then names the user model's method alone).
"""
from __future__ import annotations

import ast
from typing import Dict, List, Optional, Set, Tuple

from contextcloud import djangoruntime, unwrap

VIEW = "django.views.generic.base.View"
LOGIN_MIXIN = "django.contrib.auth.mixins.LoginRequiredMixin"
DRF_PREFIX = "rest_framework."
HOOKS = ("setup", "dispatch")
VERBS = ("get", "post", "put", "patch", "delete", "head", "options")
# What a method's decorators may be without changing `self` or the request it is called with.
PASSING_DECORATORS = frozenset(("builtins.property", "django.utils.functional.cached_property", "functools.cached_property",
                                "django.utils.decorators.method_decorator"))
CALLABLE_BINDING = (ast.FunctionDef, ast.AsyncFunctionDef)


class ClassFacts:
    """What the routes and the classes say, read once for the run."""

    def __init__(self, context: unwrap._Context) -> None:
        self.context = context
        self._routes: Optional[Dict[str, Tuple[str, int]]] = None
        self._route_files: Set[str] = set()
        self._problems: Dict[str, Optional[List[str]]] = {}
        self._view_problem: Optional[str] = ""
        self._constructed: Optional[Dict[str, List[Tuple[str, str, int, Optional[str]]]]] = None

    def route(self, cls: str) -> Optional[Tuple[str, int]]:
        """(file, line) of the first route that runs `K.as_view()`, from the framework entries."""
        return self._load_routes().get(cls)

    def _load_routes(self) -> Dict[str, Tuple[str, int]]:
        if self._routes is None:
            self._routes = {}
            for target, file, line in self.context.db.execute(
                    "SELECT target, file, line FROM framework_entries WHERE tier = 'saved' AND kind = 'route_class' "
                    "ORDER BY file, line"):
                self._routes.setdefault(target, (file, line))
                self._route_files.add(file)
        return self._routes

    def method(self, cls: str, name: str):
        """The function `name` that the body of the workspace class `cls` binds once, by a plain `def`; None otherwise."""
        found = self.context.outside.class_def(cls)
        if found is None:
            return None
        bound = self.context.outside.bindings(found[0], name, cls=found[2])
        if bound and len(bound) == 1 and bound[0][0] == "def" and isinstance(bound[0][1], CALLABLE_BINDING):
            return bound[0][1]
        return None

    # -- the class
    def problems(self, cls: str) -> Optional[List[str]]:
        """What is not proved about the request K's methods receive; None when the class is a DRF view or not a Django view."""
        if cls not in self._problems:
            self._problems[cls] = self._read_problems(cls)
        return self._problems[cls]

    def _read_problems(self, cls: str) -> Optional[List[str]]:
        context = self.context
        line = djangoruntime.chain(context, cls)
        if line is None:
            return ["the bases of the class are not all read"]
        if any(base.startswith(DRF_PREFIX) for base in line):
            return None
        if VIEW not in line:
            return None
        problems: List[str] = []
        shown = self._view_source_problem()
        if shown:
            problems.append(shown)
        for member in (cls, *sorted(djangoruntime.workspace_descendants(context, cls))):
            problems += self._hook_problems(member)
        problems += self._built_elsewhere([cls, *djangoruntime.workspace_descendants(context, cls)])
        return list(dict.fromkeys(problems))

    def authenticated(self, cls: str) -> bool:
        """Whether Django's LoginRequiredMixin runs before any class that does not hand the request on."""
        line = djangoruntime.chain(self.context, cls) or []
        if LOGIN_MIXIN not in line:
            return False
        for owner in line[:line.index(LOGIN_MIXIN)]:
            if djangoruntime.binding_of(self.context, owner, "dispatch") is not None and not self._hands_on(owner, "dispatch"):
                return False
        return self._reads_authenticated(LOGIN_MIXIN)

    def _reads_authenticated(self, mixin: str) -> bool:
        node = self.method(mixin, "dispatch")
        return node is not None and any(isinstance(n, ast.Attribute) and n.attr == "is_authenticated" for n in ast.walk(node))

    def _hook_problems(self, member: str) -> List[str]:
        line = djangoruntime.chain(self.context, member)
        if line is None:
            return [f"the bases of {member} are not all read"]
        found = []
        for hook in HOOKS:
            for owner in line:
                if owner == VIEW or owner.startswith("builtins."):
                    continue
                state = djangoruntime.binding_of(self.context, owner, hook)
                if state is not None and not self._hands_on(owner, hook):
                    found.append(f"{owner} defines {hook} and is not shown to hand the request on unchanged")
        return found

    def _hands_on(self, owner: str, hook: str) -> bool:
        """Whether `owner.hook(self, request, ...)` calls `super().hook(request, ...)` and leaves `request` as it was."""
        node = self.method(owner, hook)
        if node is None or len(node.args.args) < 2:
            return False
        request = node.args.args[1].arg
        if not _unchanged_parameter(node, request):
            return False
        return any(isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr == hook
                   and isinstance(call.func.value, ast.Call) and isinstance(call.func.value.func, ast.Name)
                   and call.func.value.func.id == "super" and call.args and isinstance(call.args[0], ast.Name)
                   and call.args[0].id == request for call in ast.walk(node))

    def _view_source_problem(self) -> Optional[str]:
        """Why Django's View is not proved to give the request to `setup` and the verb method, or None when it is."""
        if self._view_problem == "":
            self._view_problem = self._read_view()
        return self._view_problem

    def _read_view(self) -> Optional[str]:
        found = self.context.outside.class_def(VIEW)
        if found is None:
            return "Django's View is not read"
        module, _name, node = found
        bindings = self.context.outside.bindings
        setup, dispatch, as_view = (self._single(bindings(module, name, cls=node)) for name in ("setup", "dispatch", "as_view"))
        if setup is None or not _stores_request(setup):
            return "View.setup does not store its request as self.request"
        if dispatch is None or not _calls_handler_with_request(dispatch):
            return "View.dispatch does not call the verb method with its request"
        inner = [n for n in ast.walk(as_view) if isinstance(n, CALLABLE_BINDING) and n.name == "view"] if as_view else []
        if len(inner) != 1 or not inner[0].args.args or not _unchanged_parameter(inner[0], inner[0].args.args[0].arg):
            return "View.as_view does not return a function of the request"
        request = inner[0].args.args[0].arg
        wanted = {hook: any(isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute) and c.func.attr == hook
                            and isinstance(c.func.value, ast.Name) and c.args and isinstance(c.args[0], ast.Name)
                            and c.args[0].id == request for c in ast.walk(inner[0])) for hook in HOOKS}
        if not all(wanted.values()):
            return "View.as_view does not pass the request to setup and dispatch"
        return None

    @staticmethod
    def _single(bound):
        if bound and len(bound) == 1 and bound[0][0] == "def" and isinstance(bound[0][1], CALLABLE_BINDING):
            return bound[0][1]
        return None

    # -- who builds the view elsewhere
    def _built_elsewhere(self, classes: List[str]) -> List[str]:
        """A call in the workspace that builds one of the classes or names its `as_view`, `setup` or `dispatch`, other than a
        top level `as_view()` in a file that holds a route."""
        self._load_routes()
        names = {cls.rsplit(".", 1)[-1] for cls in classes}
        found = []
        if self._constructed is None:
            self._constructed = {}
            for name, file, line, subject in self.context.db.execute(
                    f"SELECT name, file, line, subject FROM {self.context.edge_view} WHERE kind = 'calls' AND name IS NOT NULL"):
                parts = name.split(".")
                for key in {parts[-1], parts[-2] if len(parts) > 1 else parts[-1]}:
                    self._constructed.setdefault(key, []).append((name, file, line, subject))
        for name, file, line, subject in sorted({row for key in names for row in self._constructed.get(key, ())},
                                                  key=lambda row: (row[1], row[2], row[0])):
            parts = name.split(".")
            hit = parts[-1] in names or (len(parts) > 1 and parts[-2] in names and parts[-1] in (
                "as_view", "setup", "dispatch", "__init__", *VERBS))
            if not hit:
                continue
            if parts[-1] == "as_view" and file in self._route_files and subject == self.context.module_of.get(file):
                continue
            found.append(f"{file}:{line} calls {name}, which may pass the view any request")
        return found[:1]


def _unchanged_parameter(function, name: str) -> bool:
    """Whether the parameter `name` is bound only by the parameter list (no assignment, loop, deletion or declaration)."""
    for node in ast.walk(function):
        if isinstance(node, ast.Name) and node.id == name and not isinstance(node.ctx, ast.Load):
            return False
        if isinstance(node, (ast.Global, ast.Nonlocal)) and name in node.names:
            return False
        if isinstance(node, ast.ExceptHandler) and node.name == name:
            return False
        if isinstance(node, ast.arg) and node.arg == name and node not in function.args.args + function.args.posonlyargs:
            return False
    return True


def _stores_request(setup) -> bool:
    if len(setup.args.args) < 2:
        return False
    request = setup.args.args[1].arg
    return _unchanged_parameter(setup, request) and any(
        isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Attribute)
        and node.targets[0].attr == "request" and isinstance(node.targets[0].value, ast.Name)
        and node.targets[0].value.id == setup.args.args[0].arg and isinstance(node.value, ast.Name) and node.value.id == request
        for node in ast.walk(setup))


def _calls_handler_with_request(dispatch) -> bool:
    if len(dispatch.args.args) < 2:
        return False
    request = dispatch.args.args[1].arg
    return _unchanged_parameter(dispatch, request) and any(
        isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "handler" and node.args
        and isinstance(node.args[0], ast.Name) and node.args[0].id == request for node in ast.walk(dispatch))
