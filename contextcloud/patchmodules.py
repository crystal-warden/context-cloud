"""Which module a patch of an object's attribute writes into, when the program text shows it.

`mock.patch.object(target, "f")` replaces the attribute `f` of whatever `target` holds. When `target` is a module the program
loads by name (`importlib.import_module("pkg.mod")`), Jedi types it only as a module, so the write is recorded as one into
any module (store.ANY_MODULE) and every call that reads an attribute `f` from any module is unknown. This reader finds the
module name when the text states it, so the write is into that module alone, the way `mock.patch("pkg.mod.f")` is.

The name is found in these forms, each taken as written and never run.

- a string literal, or a module level name bound once to one (`MODULE = "pkg.mod"`);
- a call of `import_module` (`importlib.import_module` or `from importlib import import_module`) with one of those;
- a call of a helper defined in the same file, a function of the module or a method called through `self` or `cls` of the
  class that defines it, whose one `return` is such a call, with the arguments the call passes where the helper has
  parameters, and with a name bound once in the helper standing for what it was assigned;
- a name bound once in the function the patch is written in, to any of the above.

Anything else is not resolved, and the write keeps its reading as a write into any module. That includes a name bound twice,
a name a nested scope or a `global` or `nonlocal` statement writes, an attribute (`self.module`), a decorated helper, a
helper with more than one `return`, a relative module name, and a call written in a lambda or a comprehension.

A helper or a constant can be replaced, or a method overridden in a class below it, so the answer carries the symbols it
depends on (`vias`). Certification keeps the write into any module for as long as one of them is overridden or assigned from
outside (`store._write_into`, `_Rules.wildcard_sites`).

The binding is written as `pkg.mod`, then `|via=`, then the symbols joined with commas (none when the name is a literal).
The mark is always there, so certification can tell a name the text gave from a path written as a string.
"""
from __future__ import annotations

import ast
from typing import Dict, List, Optional, Set, Tuple

from contextcloud import pyparse

VIA_MARK = "|via="
MAXIMUM_HELPER_DEPTH = 3
SCOPE_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
HARMLESS_HELPER_DECORATORS = {"staticmethod", "classmethod"}
HARMLESS_TEST_DECORATORS = frozenset(("classmethod", "patch", "object", "multiple", "dict", "skip", "skipIf", "skipUnless",
                                      "expectedFailure", "override_settings", "parametrize", "usefixtures", "tag"))


def module_names(text: str, module: str) -> Dict[Tuple[int, Optional[int], str], str]:
    """The module each patch of an object's attribute writes into, by the position the syntax layer gives the write:
    (line, column, attribute). A patch through a name is at the name, any other at the line of the attribute's name
    with no column. Only the patches whose module the text states are in the answer."""
    if "patch" not in text and "setattr" not in text and "delattr" not in text:
        return {}
    try:
        tree = pyparse.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return {}
    return _Reader(text, module, tree).read()


def narrow_writes(syntax, text: str, module: str):
    """The file's attribute writes, with the module a patch of an object's attribute writes into where the text names it
    (`binding_target`, which a patch by string path also uses). Both syntax readers end with it."""
    unresolved = [write for write in syntax.writes if write.binding_target is None and not write.binding_dotted]
    if unresolved:
        named = module_names(text, module)
        for write in unresolved:
            found = named.get((write.line, write.binding_col, write.attribute))
            if found is not None:
                write.binding_target = found
    return syntax


def split_binding(binding: str) -> Tuple[str, List[str]]:
    """The module name and the symbols it depends on, from a binding this reader wrote."""
    module, _, vias = binding.partition(VIA_MARK)
    return module, [via for via in vias.split(",") if via]


def _module_name_ok(name: str) -> bool:
    return bool(name) and not name.startswith(".") and all(part and part.strip() == part and "/" not in part
                                                           for part in name.split("."))


class _Reader:
    def __init__(self, text: str, module: str, tree: ast.Module) -> None:
        self.lines = text.split("\n")
        self.module = module
        self.tree = tree
        self.found: Dict[Tuple[int, Optional[int], str], str] = {}
        self.ambiguous: Set[Tuple[int, Optional[int], str]] = set()
        self.module_binds = _bindings(tree.body, tree)
        self.import_module_names, self.importlib_names = self._importers(tree)
        self.functions: Dict[str, ast.AST] = {}
        for stmt in tree.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.functions.setdefault(stmt.name, stmt)

    # ------------------------------------------------------------------------------------------------ the imports
    def _importers(self, tree: ast.Module) -> Tuple[Set[str], Set[str]]:
        """The names that mean `importlib.import_module` and `importlib`, each only when the module level binds the name
        once, by that import."""
        functions, modules = set(), set()
        for stmt in tree.body:
            if isinstance(stmt, ast.ImportFrom) and stmt.module == "importlib" and stmt.level == 0:
                for alias in stmt.names:
                    if alias.name == "import_module":
                        functions.add(alias.asname or alias.name)
            elif isinstance(stmt, ast.Import):
                for alias in stmt.names:
                    if alias.name == "importlib" and not alias.asname:
                        modules.add("importlib")
        return ({name for name in functions if self.module_binds.get(name) == 1},
                {name for name in modules if self.module_binds.get(name) == 1})

    # ---------------------------------------------------------------------------------------------- the patch calls
    def col(self, line: int, offset: int) -> int:
        """Jedi counts characters; `ast` counts the bytes of the line's UTF-8."""
        if line - 1 >= len(self.lines):
            return offset
        return len(self.lines[line - 1].encode("utf-8")[:offset].decode("utf-8", errors="ignore"))

    def read(self) -> Dict[Tuple[int, Optional[int], str], str]:
        for statement in self.tree.body:
            self._visit(statement, [])
        for key in self.ambiguous:
            self.found.pop(key, None)
        return self.found

    def _visit(self, node: ast.AST, scopes: List[ast.AST]) -> None:
        """Every call of the tree with the scopes around it. A definition's decorators, defaults and bases are read where
        the definition stands, and its body inside it."""
        if isinstance(node, ast.Call):
            self._patch(node, scopes)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            outside = list(node.decorator_list)
            if isinstance(node, ast.ClassDef):
                outside += node.bases + [keyword.value for keyword in node.keywords]
            else:
                outside += node.args.defaults + [default for default in node.args.kw_defaults if default is not None]
            for part in outside:
                self._visit(part, scopes)
            for statement in node.body:
                self._visit(statement, scopes + [node])
            return
        inner = scopes + [node] if isinstance(node, (ast.Lambda,) + COMPREHENSIONS) else scopes
        for child in ast.iter_child_nodes(node):
            self._visit(child, inner)

    def _patch(self, call: ast.Call, scopes: List[ast.AST]) -> None:
        func = call.func
        last = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else None
        receiver = func.value if isinstance(func, ast.Attribute) else None
        receiver_last = (receiver.attr if isinstance(receiver, ast.Attribute)
                         else receiver.id if isinstance(receiver, ast.Name) else None)
        args = call.args
        if last in ("setattr", "delattr") and len(args) >= 2:
            self._one(args[0], args[1], scopes)
        elif last == "object" and len(args) >= 2 and receiver_last == "patch":
            self._one(args[0], args[1], scopes)
        elif last == "multiple" and args and receiver_last == "patch" and not isinstance(args[0], (ast.Constant, ast.JoinedStr)):
            for keyword in call.keywords:
                if keyword.arg and keyword.arg.isidentifier():
                    self._record(args[0], keyword.arg, keyword.value.lineno, scopes)

    def _one(self, target: ast.expr, name: ast.expr, scopes: List[ast.AST]) -> None:
        if isinstance(name, ast.Constant) and isinstance(name.value, str) and name.value.isidentifier():
            self._record(target, name.value, name.lineno, scopes)

    def _record(self, target: ast.expr, attribute: str, name_line: int, scopes: List[ast.AST]) -> None:
        if isinstance(target, ast.Name):
            key = (target.lineno, self.col(target.lineno, target.col_offset), attribute)
        elif isinstance(target, ast.Attribute):
            return                      # the syntax layer records the attribute's own name, which no reading here follows
        else:
            key = (name_line, None, attribute)
        if key in self.found or key in self.ambiguous:
            self.ambiguous.add(key)     # two patches at one place cannot be told apart by position
            return
        if scopes and isinstance(scopes[-1], (ast.Lambda,) + COMPREHENSIONS):
            return
        resolved = self.resolve(target, scopes, {}, 0)
        if resolved is not None:
            name, vias = resolved
            self.found[key] = name + VIA_MARK + ",".join(sorted(vias))

    # --------------------------------------------------------------------------------------------- the resolution
    def resolve(self, node: ast.expr, scopes: List[ast.AST], parameters: Dict[str, str], depth: int
                ) -> Optional[Tuple[str, Set[str]]]:
        """(the module name, the symbols it depends on) of an expression that holds a module, or None."""
        if isinstance(node, ast.Call):
            return self._call(node, scopes, parameters, depth)
        if isinstance(node, ast.Name):
            value = self._name_value(node.id, scopes, parameters)
            if value is None:
                return None
            kind, expr, symbol = value
            if kind == "parameter":
                return None             # a string is not a module, it is the argument of an import
            resolved = self.resolve(expr, scopes if symbol is None else [], parameters if symbol is None else {}, depth)
            if resolved is None:
                return None
            return resolved[0], resolved[1] | ({symbol} if symbol else set())
        return None

    def _call(self, call: ast.Call, scopes: List[ast.AST], parameters: Dict[str, str], depth: int
              ) -> Optional[Tuple[str, Set[str]]]:
        func = call.func
        if self._is_import_module(func, scopes):
            if len(call.args) != 1 or call.keywords or isinstance(call.args[0], ast.Starred):
                return None
            found = self.text_of(call.args[0], scopes, parameters)
            if found is None or not _module_name_ok(found[0]):
                return None
            return found
        if depth >= MAXIMUM_HELPER_DEPTH:
            return None
        helper = self._helper(func, scopes)
        if helper is None:
            return None
        definition, symbol = helper
        bound = self._arguments(definition, call, scopes, parameters)
        if bound is None:
            return None
        returned = _single_return(definition)
        if returned is None:
            return None
        inner = self.resolve(returned, [definition], bound, depth + 1)
        if inner is None:
            return None
        return inner[0], inner[1] | {symbol}

    def _is_import_module(self, func: ast.expr, scopes: List[ast.AST]) -> bool:
        if isinstance(func, ast.Name):
            return self._imports(func.id, scopes, "import_module")
        return (isinstance(func, ast.Attribute) and func.attr == "import_module" and isinstance(func.value, ast.Name)
                and self._imports(func.value.id, scopes, "importlib"))

    def _imports(self, name: str, scopes: List[ast.AST], what: str) -> bool:
        """Whether a name means `importlib` (what is "importlib") or `importlib.import_module` ("import_module") where the
        call is written: bound once by the import statement, in the innermost function that binds it or else in the
        module."""
        for scope in reversed(scopes):
            if not isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if name in _parameter_names(scope):
                return False
            count = _bindings(scope.body, scope).get(name)
            if count:
                return count == 1 and any(_is_importlib_import(node, name, what) for node in _own_nodes(scope.body))
        return name in (self.importlib_names if what == "importlib" else self.import_module_names)

    def text_of(self, node: ast.expr, scopes: List[ast.AST], parameters: Dict[str, str]) -> Optional[Tuple[str, Set[str]]]:
        """(the string, the symbols it depends on) of a string literal, a parameter the helper was called with, a name
        bound once in the function to a string, or a module level constant."""
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value, set()
        if isinstance(node, ast.Name):
            value = self._name_value(node.id, scopes, parameters)
            if value is None:
                return None
            kind, expr, symbol = value
            if kind == "parameter":
                return expr, set()
            inner = self.text_of(expr, scopes if symbol is None else [], parameters if symbol is None else {})
            if inner is None:
                return None
            return inner[0], inner[1] | ({symbol} if symbol else set())
        return None

    def _name_value(self, name: str, scopes: List[ast.AST], parameters: Dict[str, str]):
        """What a name stands for: ("parameter", text, None), ("assigned", expression, None) for a name bound once in the
        innermost function, or ("assigned", expression, symbol) for a module level name bound once, the symbol being the
        module's own name for it. None when the name is bound more than once, by anything else, or in another scope."""
        if name in parameters:
            return "parameter", parameters[name], None
        functions = [scope for scope in scopes if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef))]
        if scopes and isinstance(scopes[-1], ast.ClassDef):
            return None
        if functions:
            function = functions[-1]
            if name in _parameter_names(function):
                return None
            local = _bindings(function.body, function)
            if local.get(name):
                if local[name] != 1 or any(name in _bindings(f.body, f) for f in functions[:-1]):
                    return None
                stmt = _single_assignment(function, name)
                return ("assigned", stmt, None) if stmt is not None else None
            if any(name in _bindings(f.body, f) or name in _parameter_names(f) for f in functions[:-1]):
                return None
        if self.module_binds.get(name) != 1:
            return None
        stmt = _single_assignment(self.tree, name)
        if stmt is None:
            return None
        return "assigned", stmt, f"{self.module}.{name}"

    def _helper(self, func: ast.expr, scopes: List[ast.AST]):
        """(the definition, its symbol) of a function of the module called by name, or of a method called through the first
        parameter of the method of the same class that defines it."""
        if isinstance(func, ast.Name):
            definition = self.functions.get(func.id)
            if definition is None or self.module_binds.get(func.id) != 1:
                return None
            for scope in scopes:
                if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
                        func.id in _bindings(scope.body, scope) or func.id in _parameter_names(scope)):
                    return None         # a name of the function's own, not the module's helper
            return (definition, f"{self.module}.{func.id}") if _plain_helper(definition) else None
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            methods = [scope for scope in scopes if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef))]
            classes = [scope for scope in scopes if isinstance(scope, ast.ClassDef)]
            if not methods or not classes or not methods[0].args.args:
                return None
            owner = classes[-1]
            if owner not in scopes or scopes.index(owner) + 1 >= len(scopes) or scopes[scopes.index(owner) + 1] is not methods[0]:
                return None
            first = methods[0].args.args[0].arg
            if func.value.id != first or len(methods) != 1 or first in _bindings(methods[0].body, methods[0]):
                return None
            if any(not _hands_self_through(decorator) for decorator in methods[0].decorator_list):
                return None
            if any(isinstance(node, ast.Attribute) and node.attr == func.attr and isinstance(node.ctx, (ast.Store, ast.Del))
                   for node in ast.walk(self.tree)):
                return None             # an instance or a class assigned the helper's name from somewhere else in the file
            found = [member for member in owner.body if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef))
                     and member.name == func.attr]
            others = [node for node in ast.walk(owner) if isinstance(node, ast.Name) and node.id == func.attr
                      and isinstance(node.ctx, ast.Store)]
            if len(found) != 1 or others or not _plain_helper(found[0]):
                return None
            path = [c.name for c in classes]
            return found[0], ".".join([self.module, *path, func.attr])
        return None

    def _arguments(self, definition, call: ast.Call, scopes: List[ast.AST], parameters: Dict[str, str]
                   ) -> Optional[Dict[str, str]]:
        """The text each parameter of the helper holds for this call, for the parameters the call gives a string. A call
        that gives anything else for a parameter leaves it unbound, which resolves nothing that needs it."""
        names = [argument.arg for argument in definition.args.args]
        if definition.args.vararg or definition.args.kwarg or definition.args.kwonlyargs or definition.args.posonlyargs:
            return None
        if names and names[0] in ("self", "cls") and isinstance(call.func, ast.Attribute):
            names = names[1:]
        if len(call.args) > len(names) or any(isinstance(a, ast.Starred) for a in call.args) or any(
                keyword.arg is None for keyword in call.keywords):
            return None
        bound: Dict[str, str] = {}
        given = dict(zip(names, call.args))
        for keyword in call.keywords:
            if keyword.arg not in names or keyword.arg in given:
                return None
            given[keyword.arg] = keyword.value
        defaults = definition.args.defaults
        for offset, name in enumerate(names):
            if name in given:
                found = self.text_of(given[name], scopes, parameters)
                if found is not None and not found[1]:
                    bound[name] = found[0]
            else:
                at = offset - (len(names) - len(defaults))
                if at >= 0 and isinstance(defaults[at], ast.Constant) and isinstance(defaults[at].value, str):
                    bound[name] = defaults[at].value
        return bound


def _hands_self_through(decorator: ast.expr) -> bool:
    """Whether a decorator of a test method leaves its first parameter the object or class the method was called on: the
    mock and test framework decorators that add arguments or marks, and `classmethod`."""
    node = decorator.func if isinstance(decorator, ast.Call) else decorator
    last = node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else None
    return last in HARMLESS_TEST_DECORATORS


def _is_importlib_import(node: ast.AST, name: str, what: str) -> bool:
    """Whether a statement is `import importlib` (what "importlib") or `from importlib import import_module [as name]`."""
    if what == "importlib":
        return isinstance(node, ast.Import) and any(a.name == "importlib" and not a.asname and name == "importlib"
                                                    for a in node.names)
    return (isinstance(node, ast.ImportFrom) and node.module == "importlib" and node.level == 0
            and any(a.name == "import_module" and (a.asname or a.name) == name for a in node.names))


def _plain_helper(definition) -> bool:
    if isinstance(definition, ast.AsyncFunctionDef):
        return False
    for decorator in definition.decorator_list:
        if not (isinstance(decorator, ast.Name) and decorator.id in HARMLESS_HELPER_DECORATORS):
            return False
    return True


def _parameter_names(function) -> Set[str]:
    arguments = function.args
    names = {argument.arg for argument in arguments.args + arguments.kwonlyargs + arguments.posonlyargs}
    if arguments.vararg:
        names.add(arguments.vararg.arg)
    if arguments.kwarg:
        names.add(arguments.kwarg.arg)
    return names


def _own_nodes(body: List[ast.stmt]):
    """The nodes of a body that belong to its own scope: nested functions, classes and lambdas are yielded as themselves
    and not entered, and a comprehension's own variables are not the scope's."""
    stack = list(reversed(body))
    while stack:
        node = stack.pop()
        yield node
        if isinstance(node, SCOPE_NODES + COMPREHENSIONS):
            continue
        stack.extend(reversed(list(ast.iter_child_nodes(node))))


def _bindings(body: List[ast.stmt], owner: ast.AST) -> Dict[str, int]:
    """How many times each name is bound in a body's own scope, by any statement, and a large count for a name a `global`
    or `nonlocal` statement reaches, or that a nested scope declares."""
    counts: Dict[str, int] = {}

    def add(name: str, times: int = 1) -> None:
        counts[name] = counts.get(name, 0) + times

    for node in _own_nodes(body):
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            add(node.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                add((alias.asname or alias.name).split(".")[0])
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            add(node.name)
            for inner in ast.walk(node):
                if isinstance(inner, (ast.Global, ast.Nonlocal)):
                    for name in inner.names:
                        add(name, 2)
        elif isinstance(node, COMPREHENSIONS):
            for inner in ast.walk(node):
                if isinstance(inner, ast.NamedExpr) and isinstance(inner.target, ast.Name):
                    add(inner.target.id, 2)       # an assignment expression in a comprehension binds in the scope around it
        elif isinstance(node, ast.ExceptHandler) and node.name:
            add(node.name)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            for name in node.names:
                add(name, 2)
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and getattr(node, "name", None):
            add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            add(node.rest)
    if isinstance(owner, ast.Module):
        # a function of the module may write one of its names through `global`
        for inner in ast.walk(owner):
            if isinstance(inner, ast.Global):
                for name in inner.names:
                    add(name, 2)
    return counts


def _single_assignment(owner: ast.AST, name: str) -> Optional[ast.expr]:
    """The value of the one statement `name = value` that binds the name, or None when the one binding is another kind."""
    body = owner.body
    for node in _own_nodes(body):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) \
                and node.targets[0].id == name:
            return node.value
    return None


def _single_return(function) -> Optional[ast.expr]:
    """The expression of the function's one `return`, or None when it has none, several, or yields."""
    found = []
    for node in _own_nodes(function.body):
        if isinstance(node, (ast.Yield, ast.YieldFrom, ast.Await)):
            return None
        if isinstance(node, ast.Return):
            found.append(node.value)
    return found[0] if len(found) == 1 and found[0] is not None else None
