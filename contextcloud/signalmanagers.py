"""Whether a model's manager hands out a queryset of the model itself, with instances of the model's own class.

A call such as `Order.objects.filter(...).first().delete()` sends the signals of the class of the instance it holds, which is
`Order` only while the manager and the model behave the way Django's do. This module proves that from the text, and says nothing
when it cannot, so the caller keeps every receiver. The model and its managers may be the workspace's or an installed package's
(`django.contrib.auth.models.User`), read from the package's source in the environment and never imported.

A model is proved for a manager attribute when its method resolution order is classes of the source up to `Model` (none decorated, none with a metaclass)
and no code writes that attribute to one of them from outside, and one of these holds.

1. For `objects`, no class declares an `objects` of its own. Django then gives the model its own `Manager`, or no `objects` at all
   when another manager is declared, and a call of an attribute that is missing sends nothing. A class that declares a manager
   under another name does not change `objects`.
2. For `objects`, the nearest class that assigns it says exactly `objects = Y()`, and `Y` is one of these, each read as far as the
   text goes.
   - A chain of classes with one base each, ending in Django's `Manager` (`_chain`). Each class keeps to what is read here. It
     defines none of the queryset methods the manager copies, none of their async forms, none of the hooks that change which
     method runs (`MANAGER_HOOKS`), and no `__init__` or `__new__`. Its `get_queryset`, when it has one, is a plain method with no
     decorator whose only statement is `return <queryset>.<steps>`, each step one that keeps the model (`QUERYSET_STEPS` of
     signalrelations.py), and `<queryset>` is `super().get_queryset()` or a call of a queryset class that keeps
     the model (`Q(self.model, using=self._db)`, signalquerysetclasses.py).
   - `Manager.from_queryset(Q)`, the class it builds is `Manager` with `Q`'s methods copied on and `Q` as its `_queryset_class`
     (`BaseManager.from_queryset` and `get_queryset` in `django/db/models/manager.py`), so it is a manager of the first kind
     when `Q` keeps the model. That holds as the base of a chain, as the call `Manager.from_queryset(Q)()`, and as a module
     level name bound once to the call. `Q.as_manager()` is `Manager.from_queryset(Q)()` (`QuerySet.as_manager`).
   A `get_queryset` that returns anything else, and a manager whose queryset class may hand back a subclass of the model
   (`PolymorphicManager`) are not read, so they are not proved.
3. For `_default_manager`, the order declares nothing else that may be a manager, no `Meta` names `default_manager_name`, and
   `objects` is proved or not declared. Which manager it names depends on the declaration order and on `Meta`, and with one
   manager and no `Meta` setting it, it is that manager. For `_base_manager` nothing may be declared at all.

A model class is not proved when one of its classes defines `from_db` or `__new__`, which may make an instance of a class
other than the one queried. Plain Django hands back the queried class itself, so a model with workspace subclasses (multi table
inheritance) gives instances of the class the query names and never of a subclass.
"""
from __future__ import annotations

import ast
from typing import List, NamedTuple, Optional

from contextcloud import signalquerysetclasses, unwrap
from contextcloud.entryreading import Reading
from contextcloud.signalrelations import is_step

# What a manager class may not define and still be read: the queryset methods Django copies onto it, their async forms, and the
# hooks that decide which method runs or how the manager is built.
MANAGER_NAMES_OFF_LIMITS = frozenset(
    {*unwrap.QUERYSET_METHODS, *("a" + name for name in unwrap.QUERYSET_METHODS), *unwrap.MANAGER_HOOKS, "__init__", "__new__",
     "contribute_to_class"} - {"get_queryset"})
INSTANCE_HOOKS = ("from_db", "__new__")
# `django.db.models` re-exports `Manager` from `django.db.models.manager`, and the package's own star imports hide the home, so
# a name read through either spelling is Django's.
MANAGER_ROOTS = frozenset((unwrap.MANAGER, "django.db.models.Manager"))
DEPTH_LIMIT = 8


def proven(reading: Reading, model: str, attribute: str) -> bool:
    """Whether `model.<attribute>` (`objects`, `_default_manager` or `_base_manager`) is read to hand out instances of `model`'s
    own class, from a queryset of `model`."""
    context = reading.context
    line = context.mro(model)
    if line is None or unwrap.MODEL not in line:
        return False
    chain = line[:line.index(unwrap.MODEL)]
    if any(not _plain_class(reading, cls, attribute) for cls in chain):
        return False
    assigned: Optional[Declaration] = None       # the nearest class's own `objects`
    may_declare = False
    for cls in chain:
        declaration = _declaration(reading, cls)
        if declaration is None:
            return False
        may_declare = may_declare or declaration.may_be_manager
        if assigned is None and declaration.objects is not None:
            assigned = declaration
    read = assigned is None or (assigned.objects is not False and _builds_read_manager(
        reading, assigned.module, assigned.objects, 0))
    if attribute == "objects":
        return read
    if attribute == "_default_manager":
        return read and not may_declare and not any(_names_manager_in_meta(reading, cls) for cls in chain)
    return assigned is None and not may_declare


def _plain_class(reading: Reading, cls: str, attribute: str) -> bool:
    """Whether the class is in the source, is not decorated, has no metaclass or other keyword, is not written to from outside, and
    defines neither `from_db` nor `__new__`."""
    context = reading.context
    located = reading.outside.class_def(cls)
    if located is None or located[2].decorator_list or located[2].keywords or context.decorators().get(cls) \
            or context.is_written([cls], attribute):
        return False
    return not (set(INSTANCE_HOOKS) & set(signalquerysetclasses.bound_names(located[2].body))
                or any(context.symbol_exists(f"{cls}.{hook}") for hook in INSTANCE_HOOKS))


def _names_manager_in_meta(reading: Reading, cls: str) -> bool:
    """Whether the class has a `Meta` that mentions `default_manager_name`, which may pick any manager as the default."""
    located = reading.outside.class_def(cls)
    return located is None or any(
        isinstance(statement, ast.ClassDef) and statement.name == "Meta" and any(
            (isinstance(node, ast.Name) and node.id == "default_manager_name") or (isinstance(node, ast.Constant)
                                                                                   and node.value == "default_manager_name")
            for node in ast.walk(statement))
        for statement in located[2].body)


class Declaration(NamedTuple):
    """What a model class's body says about managers. `objects` is the one assignment of the name `objects` (False when the
    name is assigned more than once or not by a plain assignment), None when it assigns none, and `may_be_manager` says whether
    any other class level value may be a manager."""
    objects: object
    may_be_manager: bool
    module: str


def _declaration(reading: Reading, cls: str) -> Optional[Declaration]:
    """The declaration of a model class, None when its body has a statement that may bind a manager name and is not read."""
    located = reading.outside.class_def(cls)
    if located is None:
        return None
    module, _name, node = located
    assigned: List[ast.AST] = []
    may_be_manager = False
    for statement in node.body:
        stores = {inner.id for inner in ast.walk(statement) if isinstance(inner, ast.Name) and isinstance(inner.ctx, ast.Store)}
        binds = {statement.name} if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) else set()
        binds |= {alias.asname or alias.name for alias in statement.names} if isinstance(statement, (ast.Import, ast.ImportFrom)) else set()
        if (stores | binds) & set(unwrap.MANAGER_NAMES):
            plain = isinstance(statement, ast.Assign) and len(statement.targets) == 1 and isinstance(statement.targets[0], ast.Name) \
                and statement.targets[0].id == "objects"
            if not plain:
                assigned.append(False)
            else:
                assigned.append(statement.value)
        elif isinstance(statement, (ast.Assign, ast.AnnAssign)):
            may_be_manager = may_be_manager or _may_be_manager(reading, module, statement.value)
        elif not isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Pass, ast.Import, ast.ImportFrom,
                                        ast.Expr)):
            may_be_manager = True
    if not assigned:
        return Declaration(None, may_be_manager, module)
    return Declaration(assigned[0] if len(assigned) == 1 and assigned[0] is not False else False, may_be_manager, module)


def _may_be_manager(reading: Reading, module: str, value) -> bool:
    """Whether the value of a class level assignment may be a manager: anything but a literal, or a name or call of Django's
    fields (the rule `unwrap` uses for the same question)."""
    if value is None or isinstance(value, ast.Constant):
        return False
    if isinstance(value, (ast.Call, ast.Name, ast.Attribute)):
        target = value.func if isinstance(value, ast.Call) else value
        dotted = _home_of(reading, reading.outside.dotted_name(module, target))
        return not (dotted is not None and dotted.startswith(unwrap.NOT_A_MANAGER) and not dotted.startswith(unwrap.NOT_THESE))
    return any(isinstance(inner, ast.Call) for inner in ast.walk(value))


def _home_of(reading: Reading, dotted: Optional[str]) -> Optional[str]:
    """Where the name `dotted` is defined. `django.db.models` binds each field class by one `from` import or by a star import of
    the module that defines it, and `Outside.canonical` follows neither when the package has star imports, so `models.CharField`
    would never reach `django.db.models.fields`. A name found by one `from` import, or by exactly one star imported module that
    defines it, is followed. Any other name is returned as spelled."""
    if dotted is None:
        return None
    outside = reading.outside
    home, rest = outside.split(dotted)
    if home is None or len(rest) != 1:
        return dotted
    direct = outside.canonical(home, rest[0])
    if direct is not None:
        return f"{direct[0]}.{direct[1]}"
    bound = outside.bindings(home, rest[0]) or []
    named = [binding for binding in bound if binding[0] not in ("star", "match")]
    if len(named) == 1 and named[0][0] == "from":
        source, original, level = named[0][1]
        module = outside.absolute(home, level, source)
        found = outside.canonical(module, original) if module is not None and outside.exists(module) else None
        return dotted if found is None else f"{found[0]}.{found[1]}"
    homes = set()
    for kind, detail in bound:
        if named or kind != "star":
            continue
        module = outside.absolute(home, detail[1], detail[0])
        found = outside.canonical(module, rest[0]) if module is not None and outside.exists(module) else None
        if found is not None:
            homes.add(f"{found[0]}.{found[1]}")
    return homes.pop() if len(homes) == 1 else dotted


# -- the manager a model assigns to `objects` --------------------------------------------------------------------------

def _builds_read_manager(reading: Reading, module: str, value, depth: int) -> bool:
    """Whether the expression `value`, read in `module`, builds a manager that keeps to what is read here. That is an instance of a
    chain of manager classes, `Manager.from_queryset(Q)()`, `Q.as_manager()`, or the call of a name bound once to `from_queryset`."""
    if depth > DEPTH_LIMIT or not isinstance(value, ast.Call) or value.args or value.keywords:
        return False
    func = value.func
    if isinstance(func, ast.Call):
        return _from_queryset_proved(reading, module, func)
    if isinstance(func, ast.Attribute) and func.attr == "as_manager":
        return _queryset_proved(reading, module, func.value)
    dotted = reading.outside.dotted_name(module, func)
    klass = reading.class_key(dotted)
    if klass is not None:
        chain = _chain(reading, klass, 0)
        return chain is not None and all(_reads_as_django(reading, manager) for manager in chain)
    bound = _bound_once(reading, module, func, dotted)
    return bound is not None and isinstance(bound[1], ast.Call) and _from_queryset_proved(reading, bound[0], bound[1])


def _bound_once(reading: Reading, module: str, func, dotted: Optional[str]):
    """(the module, the expression) of the one module level assignment the callee `func` of `module` reaches (a name this module
    assigns or imports, or `package.name`), None when there is not exactly one."""
    outside = reading.outside
    if isinstance(func, ast.Name):
        found = outside.canonical(module, func.id)
    else:
        home, rest = outside.split(dotted) if dotted is not None else (None, [])
        found = outside.canonical(home, rest[0]) if home is not None and len(rest) == 1 else None
    if found is None or found[2] != "assign" or not isinstance(found[3], (ast.Assign, ast.AnnAssign)) or found[3].value is None:
        return None
    return found[0], found[3].value


def _from_queryset_proved(reading: Reading, module: str, call: ast.Call) -> bool:
    """Whether `call` is `Manager.from_queryset(Q)`, or `Manager.from_queryset(Q, "Name")`, with `Q` a queryset class of the
    workspace that keeps the model."""
    func = call.func
    if not (isinstance(func, ast.Attribute) and func.attr == "from_queryset") \
            or reading.outside.dotted_name(module, func.value) not in MANAGER_ROOTS:
        return False
    queryset = call.args[0] if call.args else next((k.value for k in call.keywords if k.arg == "queryset_class"), None)
    extra = [*call.args[1:], *(k.value for k in call.keywords if k.arg == "class_name")]
    others = [k for k in call.keywords if k.arg not in ("queryset_class", "class_name")]
    if queryset is None or len(call.args) > 2 or others or any(isinstance(arg, ast.Starred) for arg in call.args) \
            or not all(isinstance(value, ast.Constant) and isinstance(value.value, str) for value in extra):
        return False
    return _queryset_proved(reading, module, queryset)


def _queryset_proved(reading: Reading, module: str, expression) -> bool:
    """Whether `expression` names a queryset class that keeps the model (signalquerysetclasses.py)."""
    klass = reading.class_key(reading.outside.dotted_name(module, expression))
    return klass is not None and signalquerysetclasses.keeps_model(reading, klass)


def _chain(reading: Reading, klass: str, depth: int) -> Optional[List[str]]:
    """The classes from `klass` up to its root, each with one base, none decorated, with a keyword or written from outside. The
    root is Django's `Manager` or `Manager.from_queryset(Q)`. None when the chain is anything else."""
    if depth > DEPTH_LIMIT:
        return None
    located = reading.outside.class_def(klass)
    if located is None:
        return None
    module, name, node = located
    symbol = f"{module}.{name}"
    context = reading.context
    if node.decorator_list or node.keywords or len(node.bases) != 1 or context.decorators().get(symbol) \
            or context.is_written([symbol], None):
        return None
    base = node.bases[0]
    while isinstance(base, ast.Subscript):
        base = base.value
    if isinstance(base, ast.Call):
        return [symbol] if _from_queryset_proved(reading, module, base) else None
    dotted = reading.outside.dotted_name(module, base)
    if dotted in MANAGER_ROOTS:
        return [symbol]
    parent = reading.class_key(dotted)
    above = None if parent is None else _chain(reading, parent, depth + 1)
    return None if above is None else [symbol, *above]


def _reads_as_django(reading: Reading, manager_class: str) -> bool:
    """Whether the body of one manager class only defines what is read here, and its `get_queryset` is a queryset that keeps
    the model, narrowed."""
    located = reading.outside.class_def(manager_class)
    if located is None:
        return False
    queryset_methods: List[ast.stmt] = []
    for statement in located[2].body:
        if isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant):
            continue
        if isinstance(statement, ast.Pass):
            continue
        names = _bound_names(statement)
        if names is None or names & MANAGER_NAMES_OFF_LIMITS:
            return False
        if "get_queryset" in names:
            queryset_methods.append(statement)
    if not queryset_methods:
        return True
    only = queryset_methods[0]
    return len(queryset_methods) == 1 and isinstance(only, ast.FunctionDef) and not only.decorator_list \
        and _returns_kept_queryset(reading, located[0], only)


def _bound_names(statement: ast.stmt) -> Optional[set]:
    """The names a simple class body statement binds, None for a statement this reader does not understand (a conditional, a
    loop, an import), which may bind any name."""
    if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return {statement.name}
    if isinstance(statement, ast.Assign):
        targets = statement.targets
    elif isinstance(statement, ast.AnnAssign):
        targets = [statement.target]
    else:
        return None
    # `create_user.alters_data = True` sets an attribute of a function the body defines and binds no name of the class
    if not all(isinstance(target, ast.Name) or (isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name))
               for target in targets):
        return None
    return {target.id for target in targets if isinstance(target, ast.Name)}


def _returns_kept_queryset(reading: Reading, module: str, function: ast.FunctionDef) -> bool:
    """Whether the function is `def get_queryset(self): return <queryset>.<steps>` with a docstring allowed, where `<queryset>` is
    `super().get_queryset()` or `Q(self.model, using=self._db)` for a queryset class `Q` that keeps the model."""
    arguments = function.args
    if len(arguments.args) != 1 or arguments.posonlyargs or arguments.kwonlyargs or arguments.vararg or arguments.kwarg:
        return False
    body = [statement for statement in function.body if not (isinstance(statement, ast.Expr)
                                                              and isinstance(statement.value, ast.Constant))]
    if len(body) != 1 or not isinstance(body[0], ast.Return) or body[0].value is None:
        return False
    expression, innermost = body[0].value, None
    while is_step(expression):
        innermost, expression = expression, expression.func.value
    if _builds_own_queryset(reading, module, expression, arguments.args[0].arg):
        return True
    return innermost is not None and innermost.func.attr == "get_queryset" and isinstance(expression, ast.Call) \
        and isinstance(expression.func, ast.Name) and expression.func.id == "super" and not expression.args \
        and not expression.keywords


def _is_own(expression, receiver: str, attribute: str) -> bool:
    return isinstance(expression, ast.Attribute) and expression.attr == attribute and isinstance(expression.value, ast.Name) \
        and expression.value.id == receiver


def _builds_own_queryset(reading: Reading, module: str, expression, receiver: str) -> bool:
    """Whether `expression` is a call of a queryset class that keeps the model with the manager's own model, as
    `BaseManager.get_queryset` builds it, as `Q(self.model)` or `Q(model=self.model)`, with `using=self._db` and `hints=self._hints` allowed."""
    if not isinstance(expression, ast.Call) or len(expression.args) > 1 or any(isinstance(a, ast.Starred) for a in expression.args) \
            or not _queryset_proved(reading, module, expression.func):
        return False
    model = expression.args[0] if expression.args else None
    for keyword in expression.keywords:
        if keyword.arg == "model" and model is None:
            model = keyword.value
        elif not ((keyword.arg == "using" and _is_own(keyword.value, receiver, "_db"))
                  or (keyword.arg == "hints" and _is_own(keyword.value, receiver, "_hints"))):
            return False
    return model is not None and _is_own(model, receiver, "model")
