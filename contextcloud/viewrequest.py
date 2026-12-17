"""The request a Django view receives: `request.GET.get(...)`, `request.session.get(...)`, `request.get_host()`, `request.user.has_perm(...)`.

Django calls a view as `view(request, *args, **kwargs)` with a `django.http.HttpRequest` (a `WSGIRequest` or `ASGIRequest`
at run time, both subclasses). Jedi cannot type an unannotated `request`, so a call on it has no answer, or an answer that
certification downgrades because a subclass might run another method. This pass runs after certification and `urlconf`
(`store.certify_full` and `incremental.State.certify` call `apply`), reads the view's role from the `framework_entries` table
and from its decorators, and answers calls on the request from Django's own source, never importing it.

**A view** is a module level function that `urlconf` recorded as a `route_function` target, or one decorated with a Django
decorator that marks a view (`login_required`, `require_POST`, `csrf_exempt` and the others in `VIEW_MARKERS`). A function
of `rest_framework` (`@api_view`) gets a DRF `Request`, and is left alone. The first positional parameter must not be assigned,
deleted, shadowed or declared global anywhere in the function.

**A context processor and a middleware** get an `HttpRequest` too, and `registeredrequest` reads which functions those are (the
`context_processor`, `middleware` and `middleware_method` rows of `djangoregistered`). A context processor goes through the same
function rules as a view. A middleware method takes the request as its first parameter after `self`, and a middleware factory's
returned function as its first parameter. `registeredrequest`'s docstring names what is added for them.

**A class based view** is a class that `urlconf` recorded as a `route_class` target (`K.as_view()`). In its verb methods
(`get`, `post` and the others) the second parameter is the request, and in any method of the class `self.request` is the same
object, which `View.setup` stores. `classviews` reads Django's `View` and every class of the order that defines `setup` or
`dispatch`, and names what is not proved (its docstring has the list). A DRF `APIView` is left alone.

**What the call runs.**

- `request.m(...)`, `m` a plain method of `HttpRequest` (`get_host`, `build_absolute_uri`): `HttpRequest.m`. No class below
  `HttpRequest` in the environment or the workspace binds `m`, and nothing writes it.
- `request.GET.m(...)` and `request.POST.m(...)`: both are a `QueryDict` in `WSGIRequest` and `ASGIRequest`, so `m` runs the
  first definition along `QueryDict`'s order (`MultiValueDict.get`). No other class below `HttpRequest` binds the attribute and
  no workspace code writes it (a test that sets `request.GET = {...}` makes it a dict).
- `request.session.m(...)`: `SessionMiddleware` sets a `SESSION_ENGINE.SessionStore`. The engine is the string literal every
  settings module gives, or Django's default (`global_settings`) for a module that does not set it, and no other file mentions
  `SESSION_ENGINE` (an `override_settings` changes it). Engines that run different methods leave the call likely.
- `request.user.m(...)`: `AuthenticationMiddleware` sets a lazy object over the user model's instance or an `AnonymousUser`.
  `viewuser` reads the settings, and the call runs the user model's `m` (a view that is `login_required`, or a class view with
  `LoginRequiredMixin`, only sees a logged in user), the `AnonymousUser`'s `m`, or whichever class has one. A method both define
  is likely, with both as the candidates.

`request.META`, `request.headers` and the rest are left as they were.

**Certain, likely, unknown.** Certain when everything above holds, the decorators are all Django's (`django.contrib.auth.decorators`,
`django.views.decorators`, `method_decorator`), no call in the workspace names the function or the method (a test or another
view may pass it anything), and nothing replaces it by name. Likely, with the runtime method as the candidate, when the
receiver's type is proved and one of those is not: a direct caller, a decorator that is a workspace function or not resolved
(it may change what the view is called with), a session engine that is not read, a class below `HttpRequest` that binds the
name, a write to the attribute, or for a class view a `setup` or `dispatch` that does not hand the request on and a call that
builds the view elsewhere. A call whose receiver is not the request, whose view role is not shown, or whose method the class
does not define is left as it was. A row with this pass's note that no longer qualifies goes back as
`djangoruntime.restored_row` says.

Not read: a middleware that replaces `request.session` or the request, and `self.args` and `self.kwargs`.
"""
from __future__ import annotations

import ast
import json
import sqlite3
from typing import Dict, List, Optional, Set, Tuple

from contextcloud import classviews, djangoruntime, registeredrequest, unwrap, viewuser
from contextcloud.requestreceiver import Receiver, decorator_targets, unchanged

HTTP_REQUEST = "django.http.request.HttpRequest"
QUERY_DICT = "django.http.request.QueryDict"
# The two classes Django's handlers build, which set GET and POST to a QueryDict (django/core/handlers/wsgi.py and asgi.py).
REQUEST_CLASSES = ("django.core.handlers.wsgi.WSGIRequest", "django.core.handlers.asgi.ASGIRequest")
# Packages that declare request types for a checker and never build one.
TYPING_ONLY = ("django_stubs_ext.",)
SETTINGS_DEFAULTS = "django.conf.global_settings"
SESSION_ENGINE = "SESSION_ENGINE"
SESSION_STORE = "SessionStore"
QUERY_ATTRIBUTES = ("GET", "POST")
VIEW_DECORATOR_PREFIXES = ("django.contrib.auth.decorators.", "django.views.decorators.")
# The decorators that say a function is a view. `require_POST` and its siblings resolve to `require_http_methods.decorator`.
VIEW_MARKERS = frozenset((
    "django.contrib.auth.decorators.login_required", "django.contrib.auth.decorators.permission_required",
    "django.contrib.auth.decorators.user_passes_test", "django.views.decorators.http.require_http_methods",
    "django.views.decorators.http.require_http_methods.decorator", "django.views.decorators.http.require_GET",
    "django.views.decorators.http.require_POST", "django.views.decorators.http.require_safe",
    "django.views.decorators.csrf.csrf_exempt", "django.views.decorators.csrf.csrf_protect",
    "django.views.decorators.csrf.ensure_csrf_cookie"))
DRF_PREFIX = "rest_framework."
LOGIN_REQUIRED = "django.contrib.auth.decorators.login_required"
REQUEST_ANNOTATIONS = frozenset((HTTP_REQUEST, "django.http.HttpRequest", *REQUEST_CLASSES))

SELECT = ("SELECT rowid, file, line, col, name, subject, raw_target, raw_module, raw_resolution, note FROM edges WHERE tier = ? "
          "AND kind = 'calls' AND name LIKE '%.%' AND (note LIKE ? OR (resolution != 'semantic' AND (subject IN "
          "(SELECT target FROM framework_entries WHERE tier = 'saved' AND kind IN ('route_function', 'context_processor', "
          "'middleware_method') UNION SELECT subject FROM edges WHERE tier = ? AND kind = 'decorated_by') OR EXISTS "
          "(SELECT 1 FROM framework_entries WHERE tier = 'saved' AND kind IN ('route_class', 'middleware') "
          "AND edges.subject LIKE target || '.%'))))")


def apply(db: sqlite3.Connection, tier: str) -> Dict[str, int]:
    """Run the pass over `tier`; the counts of rows by what they were made."""
    try:
        rows = db.execute(SELECT, (tier, djangoruntime.VIEW_REQUEST_NOTE + "%", tier)).fetchall()
    except sqlite3.OperationalError:        # an index written before the framework entries table
        return {}
    if not rows:
        return {}
    meta = dict(db.execute("SELECT key, value FROM meta"))
    if not meta.get("root"):
        return {}
    context = unwrap._Context(db, tier, meta["root"])
    facts = _Facts(context, tier)
    counts: Dict[str, int] = {}
    writes, files = [], set()
    for rowid, file, _line, _col, name, subject, raw, raw_module, raw_resolution, note in rows:
        answer = _answer(context, facts, file, name, subject)
        if answer is None:
            if not (note and note.startswith(djangoruntime.VIEW_REQUEST_NOTE)):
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
    """What the whole workspace says that a call's answer depends on, each read once."""

    def __init__(self, context: unwrap._Context, tier: str) -> None:
        from contextcloud import store
        self.context, self.tier = context, tier
        self.env = store.environment_classes(context.db, context.modules)
        self._functions: Dict[str, Optional[ast.AST]] = {}
        self._decorators: Dict[str, bool] = {}
        self._routes: Optional[Dict[str, Tuple[str, int]]] = None
        self._callers: Optional[Dict[str, Tuple[str, int]]] = None
        self._written: Optional[Set[str]] = None
        self._descendants: Optional[Set[str]] = None
        self._session: Optional[Tuple[List[str], List[str]]] = None
        self.classes = classviews.ClassFacts(context)
        self._user: Optional[viewuser.UserFacts] = None
        self._registered: Optional[registeredrequest.RegisteredEntries] = None

    def registered(self) -> registeredrequest.RegisteredEntries:
        if self._registered is None:
            self._registered = registeredrequest.RegisteredEntries(self.context)
        return self._registered

    def user(self) -> viewuser.UserFacts:
        if self._user is None:
            self._user = viewuser.UserFacts(self.context)
        return self._user

    # -- the view
    def function(self, module: str, name: str) -> Optional[ast.AST]:
        """The module level function `name` of `module` when it is bound exactly once, by a `def`."""
        key = f"{module}.{name}"
        if key not in self._functions:
            bound = self.context.outside.bindings(module, name)
            self._functions[key] = bound[0][1] if bound and len(bound) == 1 and bound[0][0] == "def" and isinstance(
                bound[0][1], (ast.FunctionDef, ast.AsyncFunctionDef)) else None
        return self._functions[key]

    def route(self, symbol: str) -> Optional[Tuple[str, int]]:
        """(file, line) of the first route that runs the function, from the framework entries."""
        if self._routes is None:
            self._routes = {}
            for target, file, line in self.context.db.execute(
                    "SELECT target, file, line FROM framework_entries WHERE tier = 'saved' AND kind = 'route_function' "
                    "ORDER BY file, line"):
                self._routes.setdefault(target, (file, line))
        return self._routes.get(symbol)

    def caller(self, symbol: str) -> Optional[Tuple[str, int]]:
        """(file, line) of a call in the workspace whose answer, certain or candidate, is the function."""
        if self._callers is None:
            self._callers = {}
            view = self.context.edge_view
            for file, line, target, raw, candidates in self.context.db.execute(
                    f"SELECT file, line, target, raw_target, candidates FROM {view} WHERE kind = 'calls' AND "
                    "(target IS NOT NULL OR raw_target IS NOT NULL OR candidates != '[]') ORDER BY file, line"):
                for named in (target, raw, *(json.loads(candidates) if candidates and candidates != "[]" else ())):
                    if named:
                        self._callers.setdefault(named, (file, line))
        return self._callers.get(symbol)

    def passes_request(self, decorator: str) -> bool:
        """Whether a workspace decorator hands the view the first argument its wrapper received. The decorator is a module
        level function; every use of the view it wraps (a parameter of the decorator or of the factory it returns) is a call
        `view(first, ...)` with the first parameter of an inner function, or `functools.wraps(view)`; and that parameter is not
        rebound. The inner function is then what Django calls, and it gives the view the request."""
        if decorator not in self._decorators:
            self._decorators[decorator] = self._passes_request(decorator)
        return self._decorators[decorator]

    def _passes_request(self, decorator: str) -> bool:
        module, _, name = decorator.rpartition(".")
        if module not in self.context.modules:
            return False
        outer = self.function(module, name)
        if outer is None:
            return False
        outside = self.context.outside
        parameters = {a.arg for node in ast.walk(outer) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                      for a in node.args.posonlyargs + node.args.args}
        calls: List[ast.Call] = []
        for node in ast.walk(outer):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in parameters:
                calls.append(node)
        if not calls:
            return False
        allowed: Set[int] = set()
        for node in ast.walk(outer):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) or node is outer:
                continue
            given = [*node.args.posonlyargs, *node.args.args]
            if not given or not unchanged(node, given[0].arg):
                continue
            for call in ast.walk(node):
                if isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id in parameters \
                        and call.args and isinstance(call.args[0], ast.Name) and call.args[0].id == given[0].arg:
                    allowed.add(id(call.func))
        for node in ast.walk(outer):
            if isinstance(node, ast.Call) and outside.dotted_name(module, node.func) == "functools.wraps":
                allowed.update(id(a) for a in node.args)
        used = [n for n in ast.walk(outer) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and n.id in parameters]
        views = {c.func.id for c in calls if id(c.func) in allowed}
        return bool(views) and all(id(n) in allowed for n in used if n.id in views)

    # -- what the settings and the environment give
    def written(self, attribute: str) -> bool:
        """Whether any code in the workspace sets an attribute of this name on something."""
        if self._written is None:
            self._written = {row[0] for row in self.context.db.execute(
                f"SELECT DISTINCT name FROM {self.context.edge_view} WHERE kind = 'writes_attribute' AND name IN (?, ?, ?, ?)",
                (*QUERY_ATTRIBUTES, "session", "request"))}
        return attribute in self._written

    def below_request(self, attribute: str) -> Optional[str]:
        """The first class below HttpRequest, other than Django's two request classes and the typing only ones, that binds the
        attribute; None when no class does, or a reason when the environment's classes are not read."""
        context, env = self.context, self.env
        if env is None or not env.knows(HTTP_REQUEST):
            return "the environment's classes are not read"
        if self._descendants is None:
            below = set(env.descendants(HTTP_REQUEST)) - set(REQUEST_CLASSES)
            self._descendants = {c for c in below if not c.startswith(TYPING_ONLY)}
        for cls in sorted(self._descendants):
            if attribute in env.names(cls):
                return f"{cls} binds {attribute}"
        classes = set().union(*(djangoruntime.workspace_descendants(context, c) for c in (HTTP_REQUEST, *REQUEST_CLASSES)))
        for cls in sorted(classes):
            if djangoruntime.binding_of(context, cls, attribute) is not None:
                return f"{cls} binds {attribute}"
        return None

    def session_engines(self) -> Tuple[List[str], List[str]]:
        """(the SessionStore classes the settings give, what is not proved about them)."""
        if self._session is not None:
            return self._session
        context = self.context
        problems: List[str] = []
        default = _literal(context, SETTINGS_DEFAULTS, SESSION_ENGINE)
        values, complete = djangoruntime.settings_literal(context, SESSION_ENGINE)
        if not values:
            problems.append("no settings module of the workspace is read")
        elif not complete:
            problems.append("SESSION_ENGINE is set outside the settings modules or is not a string literal")
        engines = sorted({value or default for value in (values or [None]) if (value or default)})
        stores = []
        for engine in engines:
            found = context.outside.canonical(engine, SESSION_STORE)
            if found is None or found[2] != "def" or not isinstance(found[3], ast.ClassDef):
                problems.append(f"{engine} has no SessionStore class the environment holds")
            else:
                stores.append(f"{found[0]}.{found[1]}")
        self._session = (stores, problems)
        return self._session


def _literal(context: unwrap._Context, module: str, name: str) -> Optional[str]:
    from contextcloud import getmodel
    value = getmodel._module_env(context.outside, module).get(name)
    return value if isinstance(value, str) else None


# -- one call ---------------------------------------------------------------------------------------------------------------

def _answer(context: unwrap._Context, facts: _Facts, file: str, name: str, subject: Optional[str]):
    parts = name.split(".")
    module = context.module_of.get(file)
    if len(parts) < 2 or len(parts) > 4 or not all(p.isidentifier() for p in parts) or not module or not subject:
        return None
    home, _, short = subject.rpartition(".")
    if home == module:
        receiver = _function_receiver(context, facts, parts, subject, module, short)
    elif home in context.classes and facts.classes.route(home) is not None:
        receiver = _method_receiver(context, facts, parts, subject, home, module, short)
    elif home in context.classes:
        receiver = registeredrequest.method_receiver(context, facts, parts, subject, home, module, short)
    else:
        receiver = registeredrequest.factory_receiver(context, facts, parts, subject, home, module, short)
    if receiver is None:
        return None
    problems, rest = receiver.problems, receiver.rest
    shown = receiver.shown
    if len(rest) == 1:
        found = _request_method(context, facts, rest[0])
        how = f"{shown} is an HttpRequest, so {rest[0]} runs the HttpRequest method"
    elif len(rest) != 2:
        return None
    elif rest[0] in QUERY_ATTRIBUTES:
        found = _query_method(context, facts, rest[0], rest[1])
        how = f"{shown}.{rest[0]} is a QueryDict in both request classes, so {rest[1]} runs the first definition of its order"
    elif rest[0] == "session":
        found = _session_method(context, facts, rest[1])
        how = f"{shown}.session is the SessionStore of SESSION_ENGINE, so {rest[1]} runs the first definition of its order"
    elif rest[0] == "user":
        found = _user_method(context, facts, rest[1], receiver.authenticated)
        how = (f"{shown}.user is the user model's instance for a logged in user" if receiver.authenticated else
               f"{shown}.user is the lazy object AuthenticationMiddleware sets, an instance of the user model or an AnonymousUser") \
            + f", so {rest[1]} runs"
    else:
        return None
    if found is None:
        return None
    targets, more = found
    target = " or ".join(targets)
    problems += more
    if receiver.before and rest[0] in ("user", "session"):
        setter = registeredrequest.AUTH_MIDDLEWARE if rest[0] == "user" else registeredrequest.SESSION_MIDDLEWARE
        late = facts.registered().order_problem(facts, receiver.before, setter, f"{shown}.{rest[0]}")
        if late:
            problems.append(late)
    if receiver.annotation is not None:
        placed = context.outside.dotted_name(module, receiver.annotation)
        if placed is not None and placed.startswith(DRF_PREFIX):
            return None
        line = (context.mro(placed) if placed else None) or []
        if placed not in REQUEST_ANNOTATIONS and HTTP_REQUEST not in line:
            problems.append(f"{parts[0]} is annotated with a type that is not an HttpRequest")
    lead = f"{djangoruntime.VIEW_REQUEST_NOTE}: {shown} is the request of {subject} ({receiver.role})"
    if problems:
        return djangoruntime.likely_row(targets, f"{lead} and {how} {target}, but {'; '.join(dict.fromkeys(problems))}")
    return unwrap._certain(context, targets[0], f"{lead}; {how} {target}") or djangoruntime.likely_row(
        targets, f"{lead} and {how} {target}, which no distribution of the environment holds")


def _function_receiver(context, facts, parts, subject, module, short) -> Optional[Receiver]:
    function = facts.function(module, short)
    if function is None:
        return None
    given = [*function.args.posonlyargs, *function.args.args]
    if not given or given[0].arg != parts[0] or not unchanged(function, parts[0]):
        return None
    problems: List[str] = []
    role = _role(context, facts, subject, function, module, problems)
    if role is None:
        return None
    if context.name_replaced(module, module, [short]):
        problems.append(f"{short} is replaced by name")
    held = facts.caller(subject)
    if held is not None:
        problems.append(f"{held[0]}:{held[1]} calls {short}, which may pass it anything")
    authenticated = LOGIN_REQUIRED in context.decorators().get(subject, [])
    return Receiver(parts[0], parts[1:], role, problems, authenticated, given[0].annotation, module)


def _method_receiver(context, facts, parts, subject, home, module, short) -> Optional[Receiver]:
    """`request` the second parameter of a verb method, or `self.request` in any method, of a class `as_view` routes."""
    function = facts.classes.method(home, short)
    if function is None:
        return None
    given = [*function.args.posonlyargs, *function.args.args]
    problems = facts.classes.problems(home)
    if not given or problems is None:
        return None
    problems = list(problems)
    for target in decorator_targets(context, subject, function, problems):
        if target in ("builtins.staticmethod", "builtins.classmethod") or target.startswith(DRF_PREFIX):
            return None
        if not target.startswith(VIEW_DECORATOR_PREFIXES) and target not in classviews.PASSING_DECORATORS:
            problems.append(f"{target} wraps it and is not shown to pass self and the request unchanged")
    routed = facts.classes.route(home)
    role = f"a method of {home}, routed at {routed[0]}:{routed[1]} through as_view"
    if short in classviews.VERBS and len(given) > 1 and parts[0] == given[1].arg and unchanged(function, parts[0]):
        shown, rest, annotation = parts[0], parts[1:], given[1].annotation
        held = facts.caller(subject)
        if held is not None:
            problems.append(f"{held[0]}:{held[1]} calls {short}, which may pass it anything")
    elif parts[0] == given[0].arg and len(parts) > 2 and parts[1] == "request" and unchanged(function, parts[0]):
        shown, rest, annotation = f"{parts[0]}.request", parts[2:], None
        if facts.written("request"):
            problems.append("the workspace sets request on something, which may replace the one setup stored")
    else:
        return None
    if context.is_written([home], short) or context.name_replaced(module, module, [home.rsplit(".", 1)[-1]]):
        problems.append(f"{home} or {short} is replaced by name")
    return Receiver(shown, rest, role, problems, facts.classes.authenticated(home), annotation, module)


def _role(context: unwrap._Context, facts: _Facts, subject: str, function, module: str, problems: List[str]) -> Optional[str]:
    """How the function is a view, or None when it is not shown to be one, or is a DRF view. Appends to `problems` what leaves
    the first parameter unproved."""
    targets = list(context.decorators().get(subject, []))
    targets += [None] * (len(function.decorator_list) - len(targets))
    marked = False
    for target in targets:
        if target is None:
            problems.append("a decorator of it is not resolved and may change what it is called with")
        elif target.startswith(DRF_PREFIX):
            return None
        elif target in VIEW_MARKERS:
            marked = True
        elif not target.startswith(VIEW_DECORATOR_PREFIXES) and not facts.passes_request(target):
            problems.append(f"{target} wraps it and is not shown to pass the request first")
    routed = facts.route(subject)
    if routed is not None:
        return f"routed at {routed[0]}:{routed[1]}"
    processor = facts.registered().processors.get(subject)
    if processor is not None:
        return f"a context processor named at {processor[0]}:{processor[1]}"
    return "decorated as a view" if marked else None


# -- the three receivers ----------------------------------------------------------------------------------------------------

def _request_method(context: unwrap._Context, facts: _Facts, method: str):
    if djangoruntime.definer(context, HTTP_REQUEST, method) != HTTP_REQUEST:
        return None
    problems = []
    env = facts.env
    if env is None or not env.knows(HTTP_REQUEST):
        problems.append("the environment's classes are not read")
    else:
        below = env.differs(HTTP_REQUEST, method)
        if below is not None and not below[0].startswith(TYPING_ONLY):
            problems.append(f"{below[0]} may run another {method}")
    for cls in sorted(djangoruntime.workspace_descendants(context, HTTP_REQUEST)):
        if djangoruntime.binding_of(context, cls, method) is not None:
            problems.append(f"{cls} binds {method}")
    if context.is_written([HTTP_REQUEST, *REQUEST_CLASSES], method):
        problems.append(f"the workspace writes {method} of a request")
    return [f"{HTTP_REQUEST}.{method}"], problems


def _query_method(context: unwrap._Context, facts: _Facts, attribute: str, method: str):
    owner = djangoruntime.definer(context, QUERY_DICT, method)
    if owner is None:
        return None
    problems = []
    reason = facts.below_request(attribute)
    if reason:
        problems.append(reason)
    if facts.written(attribute):
        problems.append(f"the workspace sets {attribute} on something, which makes it another type")
    if context.is_written([QUERY_DICT, owner], method):
        problems.append(f"the workspace writes {method} of a QueryDict")
    return [f"{owner}.{method}"], problems


def _user_method(context: unwrap._Context, facts: _Facts, method: str, authenticated: bool):
    user = facts.user()
    if not user.usable:
        return None
    found = user.targets(method, authenticated)
    if found is None:
        return None
    targets, problems = found
    request_classes = set().union(*(djangoruntime.workspace_descendants(context, c) for c in (HTTP_REQUEST, *REQUEST_CLASSES)))
    place = user.writes_user(request_classes)
    if place:
        problems.append(f"{place} sets user on something, which may replace the one the middleware set")
    reason = facts.below_request("user")
    if reason:
        problems.append(reason)
    return targets, problems


def _session_method(context: unwrap._Context, facts: _Facts, method: str):
    stores, problems = facts.session_engines()
    problems = list(problems)
    targets = []
    for store in stores:
        owner = djangoruntime.definer(context, store, method)
        if owner is not None and f"{owner}.{method}" not in targets:
            targets.append(f"{owner}.{method}")
    if not targets:
        return None
    if len(targets) > 1:
        problems.append("the session engines run different methods: " + ", ".join(targets))
    reason = facts.below_request("session")
    if reason:
        problems.append(reason)
    if facts.written("session"):
        problems.append("the workspace sets session on something, which makes it another type")
    return targets, problems
