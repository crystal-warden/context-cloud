"""The names a function body binds for itself, so a signal registered inside a function resolves the way it reads there.

`entryreading.Reading` resolves a name only through the module level bindings of its file. That misses the common shape

    class ShopConfig(AppConfig):
        def ready(self):
            from shop.signals import audit_order
            from django.db.models.signals import post_save
            post_save.connect(audit_order, sender=self.get_model("Order"))

where the receiver, the signal and the sender are all bound inside `ready`. A `Scope` is one function (or lambda) body. It
holds the imports and simple assignments the body makes, and it resolves a name through the nearest enclosing function that
binds it, then through the module. A name bound in a scope more than once, or by anything other than one import or one plain
assignment (a parameter, a `for`, a `with`, an `except`, a nested `def`), reads as unresolved, never guessed. Python gives
every binding in a function the whole body, so one such binding anywhere in the body decides the name for all of it.

`self.get_model("Name")` inside an AppConfig and `apps.get_model("label", "Name")` resolve to a model class only when the
workspace holds exactly one model that the call can name. Nothing here imports or runs the code.
"""
from __future__ import annotations

import ast
import re
from typing import Dict, Iterator, List, Optional, Tuple

from contextcloud import unwrap
from contextcloud.entryreading import APP_CONFIG_BASES, FUNCTIONS, Reading

APP_REGISTRIES = frozenset(("django.apps.apps", "django.apps.registry.apps"))
MODELS_MODULE = re.compile(r"(.+?)\.models(?:\.|$)")
Binding = Tuple[str, object]       # ("import", dotted), ("assign", value expression) or ("other", None)


class ModelIndex:
    """The workspace's model classes by lower case name, for a `get_model` call to pick from."""

    def __init__(self, reading: Reading) -> None:
        self.reading = reading
        self._by_name: Optional[Dict[str, List[Tuple[str, str]]]] = None
        self._graph = None

    @property
    def graph(self):
        """The relations between the workspace's models (modelgraph.py), read once."""
        if self._graph is None:
            from contextcloud.modelgraph import ModelGraph
            self._graph = ModelGraph(self.reading, self)
        return self._graph

    def all_models(self) -> List[str]:
        if self._by_name is None:
            self._by_name = self._build()
        return sorted(symbol for found in self._by_name.values() for symbol, _module in found)

    def is_model(self, symbol: str) -> bool:
        line = self.reading.context.mro(symbol)
        return line is not None and unwrap.MODEL in line

    def _build(self) -> Dict[str, List[Tuple[str, str]]]:
        by_name: Dict[str, List[Tuple[str, str]]] = {}
        context = self.reading.context
        modules = sorted(context.modules, key=len, reverse=True)
        for symbol in sorted(context.classes):
            module = next((m for m in modules if symbol.startswith(m + ".")), None)
            if module is not None and self.is_model(symbol):
                by_name.setdefault(symbol.rsplit(".", 1)[-1].lower(), []).append((symbol, module))
        return by_name

    def candidates(self, name: str, label: Optional[str] = None, package: Optional[str] = None) -> List[str]:
        """Every workspace model that `name` can mean, in the package or with the label given."""
        if self._by_name is None:
            self._by_name = self._build()
        found = []
        for symbol, module in self._by_name.get(name.lower(), []):
            home = MODELS_MODULE.match(module)
            app = home.group(1) if home else None
            if app is None or (package is not None and app != package) or (label is not None and app.rsplit(".", 1)[-1] != label):
                continue
            found.append(symbol)
        return found

    def named(self, name: str, package: Optional[str] = None, label: Optional[str] = None) -> Optional[str]:
        """The one model `name` can mean, in the package `package` (every model of its `models` module) or with the
        label `label` (the last part of the package); None when none or more than one fit, or a model names another app."""
        found = self.candidates(name, label, package)
        if len(found) != 1 or self._names_other_app(found[0]):
            return None
        return found[0]

    def _names_other_app(self, symbol: str) -> bool:
        located = self.reading.outside.class_def(symbol)
        return located is None or any(isinstance(n, ast.Name) and n.id == "app_label" for n in ast.walk(located[2]))


class Scope:
    """One function or lambda body, or the module when `parent` and `table` are empty."""

    def __init__(self, reading: Reading, models: ModelIndex, module: str, parent: Optional["Scope"] = None,
                 node: Optional[ast.AST] = None, owner: Optional[str] = None, qualified: Optional[str] = None) -> None:
        self.reading, self.models, self.module, self.parent, self.owner = reading, models, module, parent, owner
        self.node, self.qualified = node, qualified      # the function and the symbol the index holds for it
        self.table: Dict[str, List[Binding]] = {}
        self.defs: Dict[str, List[ast.AST]] = {}         # the functions this body defines, by name
        if node is not None:
            for argument in ast.walk(node.args):
                if isinstance(argument, ast.arg):
                    self._add(argument.arg, ("other", None))
            for statement in (node.body if isinstance(node.body, list) else [node.body]):
                self._collect(statement)

    # -- what the body binds
    def _add(self, name: str, binding: Binding) -> None:
        entries = self.table.setdefault(name, [])
        if binding not in entries or binding[0] == "other":
            entries.append(binding)

    def _collect(self, node: ast.AST) -> None:
        if isinstance(node, (*FUNCTIONS, ast.ClassDef)):
            self._add(node.name, ("other", None))
            if isinstance(node, FUNCTIONS):
                self.defs.setdefault(node.name, []).append(node)
            return
        if isinstance(node, ast.Lambda):
            return
        if isinstance(node, ast.Import):
            for alias in node.names:
                self._add(alias.asname or alias.name.split(".")[0], ("import", alias.name if alias.asname else alias.name.split(".")[0]))
            return
        if isinstance(node, ast.ImportFrom):
            source = self.reading.outside.absolute(self.module, node.level, node.module)
            for alias in node.names:
                self._add(alias.asname or alias.name, ("import", f"{source}.{alias.name}") if source and alias.name != "*"
                          else ("other", None))
            return
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if len(targets) == 1 and isinstance(targets[0], ast.Name) and node.value is not None:
                self._add(targets[0].id, ("assign", node.value))
                self._collect(node.value)
                return
        if isinstance(node, (ast.Global, ast.Nonlocal)):
            for name in node.names:
                self._add(name, ("other", None))
        elif isinstance(node, ast.ExceptHandler) and node.name:
            self._add(node.name, ("other", None))
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            self._add(node.id, ("other", None))
        for child in ast.iter_child_nodes(node):
            self._collect(child)

    # -- resolving a name
    def _owning(self, name: str) -> Optional["Scope"]:
        scope: Optional[Scope] = self
        while scope is not None and name not in scope.table:
            scope = scope.parent
        return scope

    def resolve(self, expr, depth: int = 0) -> Optional[str]:
        """The dotted name `expr` reads here, as a package would spell it (not yet followed to its home); None when a name in
        it is bound here in a way that is not one import or one plain assignment."""
        if depth > 6:
            return None
        if isinstance(expr, ast.Call):
            return self._get_model(expr)
        parts: List[str] = []
        head = expr
        while isinstance(head, ast.Attribute):
            parts.append(head.attr)
            head = head.value
        if not isinstance(head, ast.Name):
            return None
        parts.reverse()
        owner = self._owning(head.id)
        if owner is None:
            return self._module_level(expr, head)
        entries = owner.table[head.id]
        if len(entries) != 1 or entries[0][0] == "other":
            return None
        kind, value = entries[0]
        base = value if kind == "import" else owner.resolve(value, depth + 1)
        return None if base is None else ".".join([base, *parts])

    def _module_level(self, expr, head: ast.Name) -> Optional[str]:
        dotted = self.reading.outside.dotted_name(self.module, expr)
        if dotted is None and isinstance(expr, ast.Name):
            bound = self.reading.outside.bindings(self.module, head.id)
            if bound and len(bound) == 1 and bound[0][0] == "assign":
                return f"{self.module}.{head.id}"
        return dotted

    def canonical(self, expr) -> Optional[str]:
        return self.reading.canonical_dotted(self.resolve(expr))

    def symbol(self, expr, kinds: Tuple[str, ...]) -> Optional[str]:
        """The workspace symbol of one of `kinds` that `expr` names here."""
        return self.reading.reader.dotted_symbol(self.resolve(expr), kinds)

    def class_key(self, expr) -> Optional[str]:
        return self.reading.class_key(self.resolve(expr))

    def nested_function(self, expr) -> Optional[str]:
        """The symbol of the function `expr` names when it is a function a body defines once and binds nothing else to."""
        if not isinstance(expr, ast.Name):
            return None
        owner = self._owning(expr.id)
        if owner is None or owner.qualified is None or len(owner.table[expr.id]) != 1 or len(owner.defs.get(expr.id, ())) != 1:
            return None
        symbol = f"{owner.qualified}.{expr.id}"
        return symbol if self.reading.context.symbol_exists(symbol) else None

    def self_class(self, expr) -> Optional[str]:
        """The model class whose method this scope is inside, when `expr` is that method's own `self` or the `super()` of it.
        An instance of the class may be of any workspace subclass of it (`ModelGraph.family`)."""
        is_super = isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name) and expr.func.id == "super" \
            and self._owning("super") is None
        method: Optional[Scope] = self
        while method is not None and method.owner is None:
            method = method.parent
        if method is None or not isinstance(method.node, FUNCTIONS):
            return None
        decorators = {d.id for d in method.node.decorator_list if isinstance(d, ast.Name)}
        positional = [*method.node.args.posonlyargs, *method.node.args.args]
        if decorators & {"staticmethod", "classmethod"} or not positional:
            return None
        if not is_super and not (isinstance(expr, ast.Name) and expr.id == positional[0].arg and self._owning(expr.id) is method
                                 and len(method.table[expr.id]) == 1):
            return None
        return method.owner if self.models.is_model(method.owner) else None

    def is_self_of_other_class(self, expr) -> bool:
        """Whether `expr` is the `self` of a method of a class that is not a model, which has no related managers."""
        method: Optional[Scope] = self
        while method is not None and method.owner is None:
            method = method.parent
        if method is None or not isinstance(method.node, FUNCTIONS) or not isinstance(expr, ast.Name) or self.models.is_model(method.owner):
            return False
        positional = [*method.node.args.posonlyargs, *method.node.args.args]
        return bool(positional) and expr.id == positional[0].arg and self._owning(expr.id) is method and len(method.table[expr.id]) == 1

    def classmethod_class(self, expr) -> Optional[str]:
        """The model class whose classmethod this scope is inside, when `expr` is the method's own `cls`. `cls` is the class or
        any workspace subclass of it."""
        method: Optional[Scope] = self
        while method is not None and method.owner is None:
            method = method.parent
        if method is None or not isinstance(method.node, FUNCTIONS) or not isinstance(expr, ast.Name):
            return None
        positional = [*method.node.args.posonlyargs, *method.node.args.args]
        classmethod_decorated = any(isinstance(d, ast.Name) and d.id == "classmethod" for d in method.node.decorator_list)
        if not classmethod_decorated or not positional or expr.id != positional[0].arg or self._owning(expr.id) is not method \
                or len(method.table[expr.id]) != 1:
            return None
        return method.owner if self.models.is_model(method.owner) else None

    # -- models
    def _get_model(self, call: ast.Call) -> Optional[str]:
        """The model class that `self.get_model("Name")` (in an AppConfig) or `apps.get_model("label", "Name")` names."""
        func = call.func
        if not (isinstance(func, ast.Attribute) and func.attr == "get_model" and not call.keywords):
            return None
        texts = [a.value for a in call.args if isinstance(a, ast.Constant) and isinstance(a.value, str)]
        if len(texts) != len(call.args) or not texts:
            return None
        if isinstance(func.value, ast.Name) and func.value.id == "self":
            package = self._app_package()
            return self.models.named(texts[0], package=package) if package and len(texts) == 1 else None
        registry = self.reading.canonical_dotted(self.resolve(func.value))
        if registry not in APP_REGISTRIES:
            return None
        label, _dot, name = (texts[0] if len(texts) == 1 else f"{texts[0]}.{texts[1]}").partition(".")
        return self.models.named(name, label=label) if name and len(texts) <= 2 else None

    def _app_package(self) -> Optional[str]:
        """The `name` of the AppConfig class whose method this scope is inside, when it is one and spells `name` once."""
        scope: Optional[Scope] = self
        while scope is not None and scope.owner is None:
            scope = scope.parent
        located = self.reading.outside.class_def(scope.owner) if scope is not None else None
        bases = self.reading.outside.class_bases(located[0], located[2]) if located is not None else None
        if not bases or not any(self.reading.canonical_dotted(base) in APP_CONFIG_BASES for base in bases):
            return None
        names = [s.value.value for s in located[2].body if isinstance(s, ast.Assign) and len(s.targets) == 1
                 and isinstance(s.targets[0], ast.Name) and s.targets[0].id == "name" and isinstance(s.value, ast.Constant)
                 and isinstance(s.value.value, str)]
        return names[0] if len(names) == 1 else None

    def assigned_once(self, expr) -> Optional[Tuple["Scope", ast.AST]]:
        """(the scope that binds the name, the expression it is assigned) when `expr` is a name bound once by a plain assignment,
        None otherwise."""
        if not isinstance(expr, ast.Name):
            return None
        owner = self._owning(expr.id)
        if owner is None or len(owner.table[expr.id]) != 1 or owner.table[expr.id][0][0] != "assign":
            return None
        return owner, owner.table[expr.id][0][1]

    def model_of(self, expr, depth: int = 0) -> Optional[str]:
        """The model class `expr` is an instance of, when its text says so: a call of the class, `Model.objects.create(...)`, an
        instance a queryset returns (signalquerysets.py) whose manager is proved, or a name assigned once to one of those; None
        otherwise."""
        if depth > 6:
            return None
        once = self.assigned_once(expr)
        if once is not None:
            return once[0].model_of(once[1], depth + 1)
        if isinstance(expr, ast.Name):
            return None
        from contextcloud import signalquerysets
        found = signalquerysets.instance_found(self, expr, depth=depth)
        if found is not None:
            return found.model if found.proved else None
        if not isinstance(expr, ast.Call):
            return None
        func = expr.func
        if isinstance(func, ast.Attribute) and func.attr == "create" and isinstance(func.value, ast.Attribute) \
                and func.value.attr == "objects":
            return self.model_class(func.value.value)
        return self.model_class(func)

    def model_class(self, expr) -> Optional[str]:
        """The model class `expr` names, through imports and `get_model`; None when it is not a class of a model."""
        key = self.class_key(expr)
        return key if key is not None and self.models.is_model(key) else None


class Visit:
    """A call, the scope it is in, and the workspace function it sits inside (None at module level)."""

    def __init__(self, call: ast.Call, scope: Scope, symbol: Optional[str]) -> None:
        self.call, self.scope, self.symbol = call, scope, symbol


def _function_name(module: str, owner: Optional[str], scope: Scope, node) -> str:
    """The symbol the index gives a function: a method is its class's, a function in a function is that function's."""
    if owner:
        return f"{owner}.{node.name}"
    return f"{scope.qualified}.{node.name}" if scope.qualified else f"{module}.{node.name}"


def visits(reading: Reading, models: ModelIndex, module: str, tree: ast.Module) -> Iterator[Visit]:
    """Each call of the module with its scope, in source order within a scope. A call in a function defined inside another
    function is the symbol of the outermost function the index holds, so a send inside a closure counts for the function that
    builds it."""
    yield from _visit(reading, models, module, tree, Scope(reading, models, module), None, None)


def _visit(reading, models, module, node, scope, owner, symbol) -> Iterator[Visit]:
    for child in ast.iter_child_nodes(node):
        if isinstance(child, FUNCTIONS) or isinstance(child, ast.Lambda):
            inner_symbol = symbol
            name = _function_name(module, owner, scope, child) if isinstance(child, FUNCTIONS) else None
            if name is not None and symbol is None:
                inner_symbol = name if reading.context.symbol_exists(name) else None
            inner = Scope(reading, models, module, scope, child, owner, name)
            yield from _visit(reading, models, module, child, inner, None, inner_symbol)
        elif isinstance(child, ast.ClassDef):
            at_module_level = scope.parent is None and not scope.table and symbol is None
            yield from _visit(reading, models, module, child, scope, f"{module}.{child.name}" if at_module_level else None, symbol)
        else:
            if isinstance(child, ast.Call):
                yield Visit(child, scope, symbol)
            yield from _visit(reading, models, module, child, scope, owner, symbol)


def definitions(reading: Reading, models: ModelIndex, module: str, tree: ast.Module) -> Iterator[Tuple[str, ast.AST, Scope]]:
    """(symbol, node, scope) of each function the index holds as a symbol, at any depth: a module level function, a method and a
    function defined inside another. `scope` is the one the function's decorators are read in, which is the scope that
    defines it."""
    yield from _definitions(reading, models, module, tree, Scope(reading, models, module), None)


def _definitions(reading, models, module, node, scope, owner) -> Iterator[Tuple[str, ast.AST, Scope]]:
    for child in ast.iter_child_nodes(node):
        if isinstance(child, FUNCTIONS):
            name = _function_name(module, owner, scope, child)
            if reading.context.symbol_exists(name):
                yield name, child, scope
            yield from _definitions(reading, models, module, child, Scope(reading, models, module, scope, child, owner, name), None)
        elif isinstance(child, ast.ClassDef):
            at_module_level = scope.parent is None and not scope.table
            yield from _definitions(reading, models, module, child, scope, f"{module}.{child.name}" if at_module_level else None)
        else:
            yield from _definitions(reading, models, module, child, scope, owner)
