"""The request a context processor and a middleware get, for `viewrequest.py` to answer calls on.

Django calls a context processor as `processor(request)` with the request of the template render, and a middleware as
`middleware(request)`, `middleware.process_view(request, ...)` and the other hooks `djangoregistered.py` lists, with the request that
the handler built and the middleware before it passed on. All are `django.http.HttpRequest` objects (a `WSGIRequest` or
`ASGIRequest` at run time), so a call on the first request parameter is typed as it is in a view. This module reads which
functions the `framework_entries` rows of `djangoregistered.py` name, and builds the receiver `viewrequest` answers for.

**A context processor** is a module level function that a `context_processors` list names (kind `context_processor`).

**A middleware method** is the method a `middleware_method` row names: `__call__`, `process_view`, `process_exception`,
`process_template_response`, and `process_request` and `process_response` of a class with Django's `MiddlewareMixin`. The request
is the first parameter after `self`.

**A middleware factory** is the function a `middleware` row names when it is not a class. The function it returns, an inner
`def` that the factory returns by name, takes the request as its first parameter.

**What is not proved.** Everything `viewrequest` says it does not prove for a view stays unproved, among them a middleware that
replaces the request it passes on. The same conditions make a call likely (a call in the workspace that names the function, a
decorator that is not Django's, an unchanged parameter that is not, the name replaced). Two are added. A middleware's code that
runs before it hands the request on (`__call__`, `process_request` and a factory's function) runs before `request.user` or
`request.session` is set, unless the settings list the auth or session middleware ahead of it in every settings module that lists
it, so a call on those two is likely when that order is not shown. A decorator of a factory other than Django's
`sync_and_async_middleware`, `async_only_middleware` and `sync_only_middleware` may change the function it returns.
"""
from __future__ import annotations

import ast
import sqlite3
from typing import Dict, List, Optional, Tuple

from contextcloud import classviews, unwrap
from contextcloud.requestreceiver import Receiver, decorator_targets, unchanged

CONTEXT_PROCESSOR = "context_processor"
MIDDLEWARE = "middleware"
MIDDLEWARE_METHOD = "middleware_method"
KINDS = (CONTEXT_PROCESSOR, MIDDLEWARE, MIDDLEWARE_METHOD)
# The methods of a middleware class whose first parameter after `self` is the request, which `djangoregistered.py` lists.
REQUEST_METHODS = frozenset(("__call__", "process_view", "process_exception", "process_template_response", "process_request",
                             "process_response"))
# The methods and the function that run before the request is handed on to the next middleware, so before the middleware that
# sets `request.user` or `request.session` has run when this one is listed ahead of it.
BEFORE_HAND_ON = frozenset(("__call__", "process_request"))
SESSION_MIDDLEWARE = "django.contrib.sessions.middleware.SessionMiddleware"
AUTH_MIDDLEWARE = "django.contrib.auth.middleware.AuthenticationMiddleware"
FACTORY_MARKERS = frozenset(("django.utils.decorators.sync_and_async_middleware", "django.utils.decorators.async_only_middleware",
                             "django.utils.decorators.sync_only_middleware"))
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


class RegisteredEntries:
    """The context processors, middleware methods and middleware factories the framework entries name, read once."""

    def __init__(self, context: unwrap._Context) -> None:
        self.context = context
        # function -> (file, line) of the settings string that names it
        self.processors: Dict[str, Tuple[str, int]] = {}
        self.factories: Dict[str, Tuple[str, int]] = {}
        # method -> [(the class the settings name, file, line)]
        self.methods: Dict[str, List[Tuple[str, str, int]]] = {}
        try:
            found = context.db.execute(
                "SELECT kind, target, pattern, file, line FROM framework_entries WHERE tier = 'saved' AND kind IN (?, ?, ?) "
                "ORDER BY file, line", KINDS).fetchall()
        except sqlite3.OperationalError:         # an index written before the table
            found = []
        for kind, target, pattern, file, line in found:
            if kind == CONTEXT_PROCESSOR:
                self.processors.setdefault(target, (file, line))
            elif kind == MIDDLEWARE and target not in context.classes:
                self.factories.setdefault(target, (file, line))
            elif kind == MIDDLEWARE_METHOD:
                self.methods.setdefault(target, []).append((pattern, file, line))

    def order_problem(self, facts, entries: List[str], setter: str, what: str) -> Optional[str]:
        """Why code that runs before the request is handed on is not shown to run after the middleware `setter`: None when every
        settings module that lists one of `entries` lists `setter` ahead of it."""
        settings = facts.user().settings
        if not settings.modules:
            return "no settings module of the workspace is read"
        listed = False
        for module in settings.modules:
            value, read = settings.value(module, "MIDDLEWARE")
            if not read or (value is not None and not isinstance(value, list)) or settings.changed_unread(module, "MIDDLEWARE"):
                return f"MIDDLEWARE of {module} is not read"
            places = [index for index, entry in enumerate(value or []) if entry in entries]
            if not places:
                continue
            listed = True
            if setter not in value or value.index(setter) > min(places):
                return f"the middleware may run before {setter} sets {what} ({module} does not list it ahead)"
        return None if listed else "no settings module lists the middleware by the name that is read"


def method_receiver(context: unwrap._Context, facts, parts: List[str], subject: str, home: str, module: str,
                    short: str) -> Optional[Receiver]:
    """`request` the first parameter after `self` of a method of a middleware class that Django calls with the request."""
    listed = facts.registered().methods.get(subject)
    if not listed or short not in REQUEST_METHODS:
        return None
    function = facts.classes.method(home, short)
    given = [*function.args.posonlyargs, *function.args.args] if function is not None else []
    if len(given) < 2 or parts[0] != given[1].arg or not unchanged(function, parts[0]):
        return None
    problems: List[str] = []
    for target in decorator_targets(context, subject, function, problems):
        if target in ("builtins.staticmethod", "builtins.classmethod"):
            return None
        if target not in classviews.PASSING_DECORATORS:
            problems.append(f"{target} wraps it and is not shown to pass self and the request unchanged")
    held = facts.caller(subject)
    if held is not None:
        problems.append(f"{held[0]}:{held[1]} calls {short}, which may pass it anything")
    if context.is_written([home], short) or context.name_replaced(module, module, [home.rsplit(".", 1)[-1]]):
        problems.append(f"{home} or {short} is replaced by name")
    named, file, line = listed[0]
    role = f"{short} of the middleware {named}, named at {file}:{line}"
    before = sorted({entry for entry, _file, _line in listed}) if short in BEFORE_HAND_ON else []
    return Receiver(parts[0], parts[1:], role, problems, False, given[1].annotation, module, before)


def factory_receiver(context: unwrap._Context, facts, parts: List[str], subject: str, home: str, module: str,
                     short: str) -> Optional[Receiver]:
    """`request` the first parameter of the function that the middleware factory `home` returns by the name `short`."""
    named = facts.registered().factories.get(home)
    factory_module, _, factory_name = home.rpartition(".")
    if named is None or factory_module != module:
        return None
    outer = facts.function(module, factory_name)
    if outer is None:
        return None
    inner = [stmt for stmt in outer.body if isinstance(stmt, FUNCTIONS) and stmt.name == short]
    if len(inner) != 1 or _rebinds(outer, short) or not _returns(outer, short):
        return None
    given = [*inner[0].args.posonlyargs, *inner[0].args.args]
    if not given or parts[0] != given[0].arg or not unchanged(inner[0], parts[0]):
        return None
    problems: List[str] = []
    for owner, function in ((home, outer), (subject, inner[0])):
        for target in decorator_targets(context, owner, function, problems):
            if target not in FACTORY_MARKERS:
                problems.append(f"{target} wraps the middleware and is not shown to pass the request unchanged")
    held = facts.caller(home)
    if held is not None:
        problems.append(f"{held[0]}:{held[1]} calls {factory_name}, which may pass its function anything")
    if context.name_replaced(module, module, [factory_name]):
        problems.append(f"{factory_name} is replaced by name")
    role = f"the function the middleware factory {home} returns, named at {named[0]}:{named[1]}"
    return Receiver(parts[0], parts[1:], role, problems, False, given[0].annotation, module, [home])


def _rebinds(outer, name: str) -> bool:
    """Whether the factory binds `name` other than by the one `def`."""
    return any(isinstance(node, ast.Name) and node.id == name and not isinstance(node.ctx, ast.Load) for node in ast.walk(outer))


def _returns(outer, name: str) -> bool:
    return any(isinstance(node, ast.Return) and isinstance(node.value, ast.Name) and node.value.id == name
               for node in ast.walk(outer))
