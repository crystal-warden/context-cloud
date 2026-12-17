"""A call on an object whose class a type reader takes from the wrong place in the program's text.

Jedi types `pet.speak()` by following the assignments of `pet` that come before the call in the text. A call is read in
the order the text states, and a run is not always in that order. Several shapes give a wrong class while the text looks
settled, and each is read here from the file's own syntax, never run.

- **A name bound again later in a loop.** `pet = Alpha(); for _ in range(2): pet.speak(); pet = Beta()` runs `Beta.speak`
  on the second pass, and Jedi answers `Alpha.speak`. The same holds for a `while` loop, a name the loop's own target
  does not rebind, and a loop around a loop. A direct statement of the loop's body that binds the name before the call's
  statement hides the later binding, since every pass overwrites the name first.
- **A name read in a nested function or lambda that the enclosing function binds more than once.** The nested function
  reads the name when it runs, which may be between two bindings.
- **A constant position or slice of a container that the program reorders or changes.** `pets[0]` on `[Alpha(), Beta()]` is
  the first element until `pets.insert(0, Beta())`, `pets.pop(0)`, `pets.reverse()`, `pets.sort()`, a slice assignment, a
  `del`, a `+=`, or a call that is handed the list changes it. A slice (`pets[1:][0]`, `pets[::-1][0]`) and a negative
  index (`pets[-1]`) are positions Jedi does not evaluate. Mutation is read from the function (or module) that binds the
  name, and a container passed to any call other than a short list of builtins that only read it counts as changed.
  A position of a container the file does not bind (an attribute, a parameter, a result) is not followed.
- **An element chosen at run time from a display of more than one value.** `max([Alpha(), Beta()], key=...)`, `min`, `next`,
  `reduce`, `choice`, and a `pop`, `get` or `setdefault` of a display, through `iter`, `list`, `sorted`, `reversed` and the
  other wrappers that keep the elements. Jedi names one element.

- **A position or pick of a container the scope does not own.** `self.pets[0]`, `pets[0]` on a parameter, `load()[0]`, `self.pets.pop()`,
  `next(iter(self.pets))`. Any code with the container may store another class in it, and Jedi reads only the stores it can
  see. A display bound in the scope and left alone is owned, and so is a container only read through `iter`, `list` or
  `sorted` of one. `get` and `setdefault` are not read, since a manager's `get` is the commonest call of the kind.
- **A name with several values, one of which Jedi does not follow.** `pet = Alpha()` in one branch and `pet = make(kind)` in
  the other, a parameter `pet=None` that a branch rebinds, a name a nested function rebinds through `nonlocal`, a binding
  inside a `with` body that an earlier binding of the name outlives (`contextlib.suppress` swallows the error that skips
  it). Jedi types the name from the values it can type and drops the rest, and answers one class. The values that can
  reach the call are listed (`alternatives`) and a rule reads them, by class, in the repository's names
  (`store._Rules.through_partial_union`). A binding that a later statement of an enclosing block overwrites before the
  call does not reach it. The same reading is made of each function's returns (`return_alternatives`), kept with the
  function's flows, for a call on what a function or a cached property returns (`through_unproved_receiver`).
- **A declaration the text contradicts.** `pet: Cat = Dog()` and `cast(Cat, Dog())` build a class that is not the declared
  one (`store._Rules.through_contradicted` decides, from the class's method resolution order). A declared type is trusted
  otherwise.

A name bound by `for pet in pets` is not read here (Jedi gives the elements' union), and a position `pets[key]` with a
name or an expression is left to Jedi's own union. A subscript on a call (`make()[0]`) is not followed.

Only a call whose target is a method of a class of the workspace is read, and only when another class of the workspace
binds the same name, since the wrong answer is that other class's method (`store._Rules.through_receiver_flow`). Not followed:
a declaration that names a class the text does not build (`pet: Cat = make()`).

Each file's answer depends on its own text only, so it is kept by the text and read again when the text changes.
"""
from __future__ import annotations

import ast
import sqlite3
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from contextcloud import pyparse, sourcetext

MUTATORS = frozenset((
    "append", "extend", "insert", "pop", "popleft", "popitem", "remove", "reverse", "sort", "clear", "update", "setdefault",
    "add", "discard", "__setitem__", "__delitem__", "__iadd__", "appendleft", "extendleft", "rotate"))
READING_CALLEES = frozenset((
    "len", "list", "tuple", "set", "frozenset", "sorted", "reversed", "enumerate", "zip", "iter", "sum", "min", "max", "any",
    "all", "str", "repr", "bool", "print", "isinstance", "dict", "next", "id", "type", "hash", "format", "map", "filter",
    "assertEqual", "assertListEqual", "assertIn", "assertNotIn", "assertCountEqual", "assertIs"))
PICKING_FUNCTIONS = frozenset(("max", "min", "next", "reduce", "choice", "choices", "sample"))
PICKING_METHODS = frozenset(("pop", "popleft", "popitem", "get", "setdefault", "choice"))
KEEPING_WRAPPERS = frozenset(("iter", "list", "tuple", "set", "frozenset", "sorted", "reversed", "filter", "map", "enumerate",
                              "zip", "values", "items", "keys", "copy", "deepcopy"))
REORDERING_WRAPPERS = frozenset(("sorted", "reversed", "shuffle", "sample"))
SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
LOOPS = (ast.For, ast.AsyncFor, ast.While)
MAXIMUM_DEPTH = 4
UNFOLLOWED = "?"       # an alternative the text gives no class for: a parameter, a loop target, a result of anything but a call


class Binding:
    """One place a scope binds a name: the statement that holds it, the value assigned when the text shows one, and the
    loops around the statement (inside the scope)."""

    __slots__ = ("statement", "value", "loops")

    def __init__(self, statement: ast.stmt, value: Optional[ast.expr], loops: Tuple[ast.stmt, ...]) -> None:
        self.statement, self.value, self.loops = statement, value, loops

    @property
    def start(self) -> Tuple[int, int]:
        return self.statement.lineno, self.statement.col_offset


class Scope:
    """A function, lambda, class body or module with the names it binds, collected once."""

    def __init__(self, node: ast.AST, parent: Optional["Scope"]) -> None:
        self.node, self.parent = node, parent
        self.bindings: Dict[str, List[Binding]] = {}
        self.declared_outside: Set[str] = set()
        self._mutated: Dict[str, bool] = {}
        self._enclosing: Optional[Dict[int, Tuple[List[ast.stmt], int, Optional[ast.stmt]]]] = None
        # the names a scope nested in this one rebinds through `nonlocal` (in a function) or `global` (in the module), in any
        # form of binding, which run when that scope does
        self.nested_writes: Set[str] = _declared_writes(node, ast.Nonlocal if isinstance(node, FUNCTIONS) else ast.Global) \
            if isinstance(node, FUNCTIONS + (ast.Module,)) else set()
        if isinstance(node, FUNCTIONS):
            arguments = node.args
            for argument in arguments.posonlyargs + arguments.args + arguments.kwonlyargs + [
                    a for a in (arguments.vararg, arguments.kwarg) if a is not None]:
                self.bindings.setdefault(argument.arg, []).append(Binding(_ENTRY, None, ()))
        body = node.body if isinstance(node.body, list) else []
        self._collect(body, ())

    def _bind(self, name: str, statement: ast.stmt, value: Optional[ast.expr], loops: Tuple[ast.stmt, ...]) -> None:
        self.bindings.setdefault(name, []).append(Binding(statement, value, loops))

    def _targets(self, target: ast.expr, statement: ast.stmt, value: Optional[ast.expr], loops) -> None:
        if isinstance(target, ast.Name):
            self._bind(target.id, statement, value, loops)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for element in target.elts:
                self._targets(element, statement, None, loops)
        elif isinstance(target, ast.Starred):
            self._targets(target.value, statement, None, loops)

    def _collect(self, statements: List[ast.stmt], loops: Tuple[ast.stmt, ...]) -> None:
        for statement in statements:
            self._statement(statement, loops)

    def _statement(self, statement: ast.stmt, loops: Tuple[ast.stmt, ...]) -> None:
        if isinstance(statement, ast.Assign):
            for target in statement.targets:
                self._targets(target, statement, statement.value if isinstance(target, ast.Name) else None, loops)
        elif isinstance(statement, ast.AnnAssign):
            self._targets(statement.target, statement, statement.value, loops)
        elif isinstance(statement, ast.AugAssign):
            self._targets(statement.target, statement, None, loops)
        elif isinstance(statement, (ast.For, ast.AsyncFor)):
            self._targets(statement.target, statement, None, loops)
        elif isinstance(statement, (ast.With, ast.AsyncWith)):
            for item in statement.items:
                if item.optional_vars is not None:
                    self._targets(item.optional_vars, statement, None, loops)
        elif isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            self._bind(statement.name, statement, None, loops)
        elif isinstance(statement, (ast.Import, ast.ImportFrom)):
            for alias in statement.names:
                self._bind((alias.asname or alias.name).split(".")[0], statement, None, loops)
        elif isinstance(statement, (ast.Global, ast.Nonlocal)):
            self.declared_outside.update(statement.names)
        elif isinstance(statement, ast.Delete):
            for target in statement.targets:
                self._targets(target, statement, None, loops)
        elif isinstance(statement, ast.Try) or statement.__class__.__name__ == "TryStar":
            for handler in statement.handlers:
                if handler.name:
                    self._bind(handler.name, statement, None, loops)
        elif statement.__class__.__name__ == "Match":
            for case in statement.cases:
                for node in ast.walk(case.pattern):
                    name = getattr(node, "name", None) or getattr(node, "rest", None)
                    if isinstance(name, str):
                        self._bind(name, statement, None, loops)
        for walrus in _walrus_targets(statement):
            self._bind(walrus, statement, None, loops)
        inner = loops + (statement,) if isinstance(statement, LOOPS) else loops
        for field in ("body", "orelse", "finalbody"):
            block = getattr(statement, field, None)
            if isinstance(block, list) and not isinstance(statement, SCOPES):
                self._collect(block, inner if field == "body" else loops)
        if isinstance(statement, ast.Try) or statement.__class__.__name__ == "TryStar":
            for handler in statement.handlers:
                self._collect(handler.body, loops)
        if statement.__class__.__name__ == "Match":
            for case in statement.cases:
                self._collect(case.body, loops)

    def _blocks(self) -> Dict[int, Tuple[List[ast.stmt], int, Optional[ast.stmt]]]:
        """Each statement of the scope (not of the scopes inside it) by id: the block it stands in, its place there and
        the statement that holds the block (None at the top of the scope)."""
        if self._enclosing is None:
            found: Dict[int, Tuple[List[ast.stmt], int, Optional[ast.stmt]]] = {}
            todo: List[Tuple[List[ast.stmt], Optional[ast.stmt]]] = [
                (self.node.body, None)] if isinstance(self.node.body, list) else []
            while todo:
                block, holder = todo.pop()
                for index, statement in enumerate(block):
                    found[id(statement)] = (block, index, holder)
                    if isinstance(statement, SCOPES):
                        continue
                    for field in ("body", "orelse", "finalbody"):
                        inner = getattr(statement, field, None)
                        if isinstance(inner, list):
                            todo.append((inner, statement))
                    for handler in getattr(statement, "handlers", None) or ():
                        todo.append((handler.body, statement))
                    for case in getattr(statement, "cases", None) or ():
                        todo.append((case.body, statement))
            self._enclosing = found
        return self._enclosing

    def overwritten_before(self, name: str, statement: ast.stmt) -> Tuple[int, int]:
        """The place of the latest plain assignment of the name that runs before `statement` whenever it runs: a statement
        of the block `statement` stands in, or of a block that holds it, ahead of it. A binding earlier than that place
        never reaches `statement`. (0, 0) when there is none. A binding in a `with` body, a `try` or a branch is not one that
        always runs, so it does not count unless `statement` is inside the same block."""
        blocks = self._blocks()
        latest = (0, 0)
        current: Optional[ast.stmt] = statement
        while current is not None and id(current) in blocks:
            block, index, current_holder = blocks[id(current)]
            for earlier in block[:index]:
                if self._assigns(earlier, name):
                    latest = max(latest, (earlier.lineno, earlier.col_offset))
            current = current_holder
        return latest

    @staticmethod
    def _assigns(statement: ast.stmt, name: str) -> bool:
        if isinstance(statement, ast.Assign):
            return any(isinstance(target, ast.Name) and target.id == name or isinstance(target, (ast.Tuple, ast.List)) and any(
                isinstance(part, ast.Name) and part.id == name for part in target.elts) for target in statement.targets)
        if isinstance(statement, ast.AnnAssign):
            return statement.value is not None and isinstance(statement.target, ast.Name) and statement.target.id == name
        return False

    def reaching(self, name: str, statement: ast.stmt) -> List[Binding]:
        """The bindings of the name that can be what `statement` reads: those before it in the text that no plain assignment
        of an enclosing block overwrites first. A binding after it reaches only through a loop (read apart)."""
        position = (statement.lineno, statement.col_offset)
        floor = self.overwritten_before(name, statement)
        return [b for b in self.bindings.get(name, ()) if b.start < position and b.start >= floor]

    def mutated(self, name: str) -> bool:
        """Whether the scope (and anything nested in it) changes the container a name holds: a mutating method, a store
        or delete at an index, an augmented assignment, or the name handed to a call that may change it."""
        if name not in self._mutated:
            self._mutated[name] = any(_changes(node, name) for node in ast.walk(self.node))
        return self._mutated[name]


_ENTRY = ast.Pass(lineno=0, col_offset=0)      # a parameter is bound before every statement


def _bound_names(scope_node: ast.AST) -> Set[str]:
    """Every name a scope (and the scopes inside it) binds by any form: a store, a delete, an import, a def, a class, an
    exception name, a match capture. Over wide on purpose, since a name is only read when it is also declared outside."""
    names: Set[str] = set()
    for part in ast.walk(scope_node):
        if isinstance(part, ast.Name) and isinstance(part.ctx, (ast.Store, ast.Del)):
            names.add(part.id)
        elif isinstance(part, (ast.Import, ast.ImportFrom)):
            names.update((alias.asname or alias.name).split(".")[0] for alias in part.names)
        elif isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(part.name)
        elif isinstance(part, ast.ExceptHandler) and part.name:
            names.add(part.name)
        else:
            for field in ("name", "rest"):
                held = getattr(part, field, None) if part.__class__.__name__.startswith("Match") else None
                if isinstance(held, str):
                    names.add(held)
    return names


def _declared_writes(root: ast.AST, declaration) -> Set[str]:
    """The names a scope nested in `root` (a function, a lambda or a class body, at any depth) declares with `declaration`
    (`ast.Nonlocal` or `ast.Global`) and binds in any form, which run when that scope does."""
    written: Set[str] = set()
    for inner in ast.walk(root):
        if inner is root or not isinstance(inner, SCOPES):
            continue
        declared = {name for part in ast.walk(inner) if isinstance(part, declaration) for name in part.names}
        if declared:
            written |= declared & _bound_names(inner)
    return written


def _dotted(expression: ast.expr) -> Optional[str]:
    """A name or a chain of attributes read from a name, as written (`Alpha`, `models.Alpha`)."""
    parts: List[str] = []
    while isinstance(expression, ast.Attribute):
        parts.append(expression.attr)
        expression = expression.value
    if not isinstance(expression, ast.Name):
        return None
    return ".".join([expression.id] + parts[::-1])


def alternative(binding: Binding) -> Optional[str]:
    """What one binding gives a name, for a rule that asks whether Jedi followed it: `call:Alpha` for a call of a name or a
    chain of attributes, UNFOLLOWED for anything else that is bound (a parameter, a loop target, an import, a value that
    is not a call), None for a constant, which is never the receiver of a call on a class's method."""
    if binding.statement is _ENTRY:
        return UNFOLLOWED
    if isinstance(binding.statement, ast.AnnAssign) and binding.statement.value is None:
        return None
    value = binding.value
    while isinstance(value, ast.Await):
        value = value.value
    if isinstance(value, ast.Constant):
        return None
    if isinstance(value, ast.Call) and _dotted(value.func):
        return "call:" + _dotted(value.func)
    return UNFOLLOWED


def name_alternatives(scope: Scope, name: str, statement: ast.stmt) -> List[str]:
    """The values a name can hold where `statement` reads it, by `alternative`, in the scope that binds it."""
    found = [a for a in (alternative(b) for b in scope.reaching(name, statement)) if a is not None]
    if name in scope.nested_writes:
        found.append(UNFOLLOWED)
    return found


def value_alternatives(value: ast.expr, scope: Scope, statement: ast.stmt) -> List[str]:
    """The same for an expression a function returns: a call, a name (through its bindings), the operands of an `or`, an
    `and` or a conditional expression, each position of a tuple apart, and UNFOLLOWED for any other shape."""
    while isinstance(value, ast.Await):
        value = value.value
    if isinstance(value, ast.Constant):
        return []
    if isinstance(value, ast.Call) and _dotted(value.func):
        return ["call:" + _dotted(value.func)]
    if isinstance(value, ast.Name):
        return name_alternatives(scope, value.id, statement) if value.id in scope.bindings else [UNFOLLOWED]
    if isinstance(value, ast.Tuple):
        # a tuple is unpacked by its caller, so each position is a value of its own: `0|call:Alpha`
        return [f"{place}|{text}" for place, element in enumerate(value.elts)
                for text in value_alternatives(element, scope, statement)]
    if isinstance(value, ast.IfExp):
        return value_alternatives(value.body, scope, statement) + value_alternatives(value.orelse, scope, statement)
    if isinstance(value, ast.BoolOp):
        return [a for operand in value.values for a in value_alternatives(operand, scope, statement)]
    return [UNFOLLOWED]


def own_values(function: ast.AST) -> List[Tuple[ast.stmt, Optional[ast.expr]]]:
    """The values a function hands back, each with the statement that holds it: a `return` with a value, a `yield` (the value
    it gives, None for a bare one, which gives nothing a class is read from) and a `yield from` (a value taken from another
    iterable, which no reader of the text follows, so it is written as an unfollowed value). The functions inside it
    are left out. A generator and a `contextmanager` give their values through `yield`, not `return`."""
    found: List[Tuple[ast.stmt, Optional[ast.expr]]] = []
    todo: List[Tuple[ast.AST, Optional[ast.stmt]]] = [(part, None) for part in function.body]
    while todo:
        node, statement = todo.pop()
        if isinstance(node, ast.stmt):
            statement = node
        if isinstance(node, SCOPES):
            continue
        if isinstance(node, ast.Return) and node.value is not None:
            found.append((node, node.value))
        elif isinstance(node, ast.Yield) and statement is not None:
            found.append((statement, node.value))
        elif isinstance(node, ast.YieldFrom) and statement is not None:
            found.append((statement, node))
        todo.extend((child, statement) for child in ast.iter_child_nodes(node))
    return sorted(found, key=lambda pair: (pair[0].lineno, pair[0].col_offset))


NO_VALUE = "none"      # a function that gives nothing but constants: nothing in it can be the receiver of a call


def return_alternatives(function: ast.AST) -> List[Tuple[int, str]]:
    """(line of the value, alternative) for each value a function returns or yields that is not a constant, or
    (line of the function, NO_VALUE) when there is none. One value is read too: Jedi fills a returned parameter from the
    arguments of its callers and a returned generator call from the generator, and a rule that proves a value is a call of
    a class needs to know the function's values were all read."""
    scope = Scope(function, None)
    found: List[Tuple[int, str]] = []
    for statement, value in own_values(function):
        if value is None:
            continue
        if isinstance(value, ast.YieldFrom):
            found.append((statement.lineno, UNFOLLOWED))
            continue
        found += [(statement.lineno, text) for text in value_alternatives(value, scope, statement)]
    return found or [(function.lineno, NO_VALUE)]


def lambda_alternatives(function: ast.Lambda) -> List[Tuple[int, str]]:
    """The same for the value a lambda gives, read from its body, as a function that returns it would be."""
    scope = Scope(function, None)
    place = ast.Pass(lineno=function.end_lineno or function.lineno, col_offset=10 ** 6)
    found = [(function.lineno, text) for text in value_alternatives(function.body, scope, place)]
    return found or [(function.lineno, NO_VALUE)]


def _walrus_targets(statement: ast.stmt) -> List[str]:
    """The names a statement's own expressions bind with `:=` (the scope's own, so a comprehension's too)."""
    found: List[str] = []
    if isinstance(statement, SCOPES):
        return found
    for field, value in ast.iter_fields(statement):
        if field in ("body", "orelse", "finalbody", "handlers", "cases"):
            continue
        for part in value if isinstance(value, list) else [value]:
            if isinstance(part, ast.AST):
                found += [node.target.id for node in ast.walk(part)
                          if isinstance(node, ast.NamedExpr) and isinstance(node.target, ast.Name)]
    return found


def _changes(node: ast.AST, name: str) -> bool:
    """Whether `node` itself changes the container held by the name `name`."""
    if isinstance(node, ast.Call):
        function = node.func
        if isinstance(function, ast.Attribute) and isinstance(function.value, ast.Name) and function.value.id == name:
            return function.attr in MUTATORS
        callee = function.attr if isinstance(function, ast.Attribute) else function.id if isinstance(function, ast.Name) else None
        handed = any(isinstance(argument, ast.Name) and argument.id == name for argument in node.args) or any(
            isinstance(keyword.value, ast.Name) and keyword.value.id == name for keyword in node.keywords) or any(
            isinstance(argument, ast.Starred) and isinstance(argument.value, ast.Name) and argument.value.id == name
            for argument in node.args)
        return handed and callee not in READING_CALLEES
    if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id == name:
        return isinstance(node.ctx, (ast.Store, ast.Del))
    if isinstance(node, ast.AugAssign):
        return isinstance(node.target, ast.Name) and node.target.id == name
    return False


def _is_display(expression: Optional[ast.expr], smallest: int = 2) -> bool:
    """A list, tuple, set or dict written out with at least `smallest` elements."""
    if isinstance(expression, (ast.List, ast.Tuple, ast.Set)):
        return len(expression.elts) >= smallest
    return isinstance(expression, ast.Dict) and len(expression.values) >= smallest


def _describe(expression: ast.expr) -> str:
    """What a container is, for a reason: an attribute, a call's result, a name bound to anything but a display."""
    if isinstance(expression, ast.Attribute):
        return f"the attribute {expression.attr}"
    if isinstance(expression, ast.Call):
        return "the result of a call"
    if isinstance(expression, ast.Name):
        return f"{expression.id}"
    return "a container"


def _called_name(call: ast.Call) -> Optional[str]:
    function = call.func
    return function.attr if isinstance(function, ast.Attribute) else function.id if isinstance(function, ast.Name) else None


class FileReader:
    """The calls of one file whose receiver the text shows a reason against, by (line of the method's name, method name)."""

    def __init__(self, tree: ast.Module) -> None:
        self.tree = tree
        self.found: Dict[Tuple[int, str], str] = {}
        self.constructions: Dict[Tuple[int, str], List[str]] = {}    # call -> classes built where a declaration names another
        self.alternatives: Dict[Tuple[int, str], List[str]] = {}     # call -> the values its receiver's name can hold
        self.positional: Set[Tuple[int, str]] = set()                # calls on a position of a container judged here
        self._current: Optional[Tuple[int, str]] = None
        self.metaclassed: Set[str] = {node.name for node in ast.walk(tree) if isinstance(node, ast.ClassDef) and any(
            keyword.arg == "metaclass" or keyword.arg is None for keyword in node.keywords)}
        self._walk(tree, Scope(tree, None), (), None, frozenset())

    # ------------------------------------------------------------------------------------------------ the walk
    def _walk(self, node: ast.AST, scope: Scope, loops: Tuple[ast.stmt, ...], statement: Optional[ast.stmt],
              comprehension_names: frozenset) -> None:
        if isinstance(node, ast.stmt):
            statement = node
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and statement is not None:
            self._current = (node.func.end_lineno or node.lineno, node.func.attr)
            reason = self._receiver(node.func.value, scope, loops, statement, comprehension_names, 0)
            if reason:
                self.found.setdefault((node.func.end_lineno or node.lineno, node.func.attr), reason)
        if isinstance(node, SCOPES):
            outside = list(node.decorator_list) if hasattr(node, "decorator_list") else []
            if isinstance(node, ast.ClassDef):
                outside += node.bases + [keyword.value for keyword in node.keywords]
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                outside += node.args.defaults + [d for d in node.args.kw_defaults if d is not None]
            for part in outside:
                self._walk(part, scope, loops, statement, comprehension_names)
            inner = Scope(node, scope)
            body = node.body if isinstance(node.body, list) else [node.body]
            for part in body:
                self._walk(part, inner, (), statement if isinstance(part, ast.expr) else None, frozenset())
            return
        if isinstance(node, COMPREHENSIONS):
            names = set(comprehension_names)
            for generator in node.generators:
                names |= {n.id for n in ast.walk(generator.target) if isinstance(n, ast.Name)}
            comprehension_names = frozenset(names)
        if isinstance(node, LOOPS):
            for field, value in ast.iter_fields(node):
                inside = loops + (node,) if field in ("body",) or (isinstance(node, ast.While) and field == "test") else loops
                for part in value if isinstance(value, list) else [value]:
                    if isinstance(part, ast.AST):
                        self._walk(part, scope, inside, statement, comprehension_names)
            return
        for child in ast.iter_child_nodes(node):
            self._walk(child, scope, loops, statement, comprehension_names)

    # --------------------------------------------------------------------------------------------- the receiver
    def _receiver(self, expression: ast.expr, scope: Scope, loops, statement: ast.stmt, comprehension_names: frozenset,
                  depth: int) -> Optional[str]:
        """The reason the object a call is made on may not be the one Jedi named, from the chain of attributes, indexes and
        calls the receiver is made of down to the name or call it starts from."""
        while depth <= MAXIMUM_DEPTH:
            if isinstance(expression, ast.Subscript):
                reason = self._position(expression, scope, depth)
                if reason:
                    return reason
                if self._current is not None:
                    self.positional.add(self._current)
                expression = expression.value
            elif isinstance(expression, ast.Attribute):
                expression = expression.value
            elif isinstance(expression, ast.Await):
                expression = expression.value
            elif isinstance(expression, ast.Call):
                reason = self._pick(expression, scope, depth)
                if reason:
                    return reason
                if isinstance(expression.func, ast.Attribute):
                    expression = expression.func.value
                else:
                    return None
            elif isinstance(expression, (ast.BoolOp, ast.IfExp)):
                return "an or, an and or a conditional expression gives one of its operands, chosen when the program runs"
            elif isinstance(expression, ast.Name):
                return self._name(expression.id, scope, loops, statement, comprehension_names, depth)
            else:
                return None
        return None

    def _name(self, name: str, scope: Scope, loops, statement: ast.stmt, comprehension_names: frozenset,
              depth: int) -> Optional[str]:
        if name in comprehension_names:
            return None
        if name in scope.declared_outside:
            return f"{name} is declared global or nonlocal here, so any function may rebind it"
        if name in scope.bindings:
            return self._local(name, scope, loops, statement, depth)
        holder = scope.parent
        while holder is not None:
            if not isinstance(holder.node, ast.ClassDef) and name in holder.bindings:
                if isinstance(holder.node, FUNCTIONS) and name in holder.nested_writes:
                    return f"{name} is read in a nested function and another nested function rebinds it through nonlocal"
                if isinstance(holder.node, FUNCTIONS) and len(holder.bindings[name]) > 1:
                    return (f"{name} is read in a nested function and the enclosing function binds it "
                            f"{len(holder.bindings[name])} times, so it holds what the last binding before the call ran gave")
                return None
            holder = holder.parent
        return None

    def _local(self, name: str, scope: Scope, loops, statement: ast.stmt, depth: int) -> Optional[str]:
        bindings = scope.bindings[name]
        position = (statement.lineno, statement.col_offset)
        for loop in reversed(loops):
            if isinstance(loop, (ast.For, ast.AsyncFor)) and name in {
                    n.id for n in ast.walk(loop.target) if isinstance(n, ast.Name)}:
                continue
            later = [b for b in bindings if loop in b.loops and b.start >= position and b.statement is not _ENTRY]
            if not later:
                continue
            if self._overwritten_first(name, loop, statement):
                continue
            return (f"{name} is bound again at line {later[0].start[0]} inside the loop at line {loop.lineno}, so on a later "
                    "pass it holds what that binding gave")
        if self._current is not None:
            values = name_alternatives(scope, name, statement)
            if len(values) >= 2:
                self.alternatives.setdefault(self._current, []).extend(values)
        for binding in bindings:
            statement_node = binding.statement
            if (isinstance(statement_node, ast.AnnAssign) and isinstance(statement_node.value, ast.Call)
                    and isinstance(statement_node.value.func, ast.Name) and self._current):
                self.constructions.setdefault(self._current, []).append(statement_node.value.func.id)
            if binding.value is not None and depth < MAXIMUM_DEPTH:
                reason = self._receiver(binding.value, scope, binding.loops, binding.statement, frozenset(), depth + 1)
                if reason:
                    return reason
        return None

    @staticmethod
    def _overwritten_first(name: str, loop: ast.stmt, statement: ast.stmt) -> bool:
        """Whether a statement directly in the loop's body, before the one holding the call, assigns the name, so every pass
        overwrites it first."""
        for direct in loop.body:
            if direct is statement or any(inner is statement for inner in ast.walk(direct)):
                return False
            if isinstance(direct, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in direct.targets):
                return True
        return False

    # -------------------------------------------------------------------------------------------- the containers
    def _position(self, subscript: ast.Subscript, scope: Scope, depth: int) -> Optional[str]:
        index = subscript.slice
        if isinstance(index, ast.Slice):
            return "a slice of a container is not a position Jedi evaluates, and picks other elements"
        if isinstance(index, ast.UnaryOp) and isinstance(index.op, ast.USub) and isinstance(index.operand, ast.Constant):
            return "a negative index is not a position Jedi evaluates"
        container = subscript.value
        bindings = scope.bindings.get(container.id) if isinstance(container, ast.Name) else None
        if bindings and any(self._reordered(b.value) for b in bindings):
            return (f"{container.id} is bound to a container that is sorted, reversed or sliced, so the position is not "
                    "the one written")
        if bindings and all(_is_display(b.value, 0) for b in bindings):
            if isinstance(index, ast.Constant) and (len(bindings) > 1 or scope.mutated(container.id)):
                return (f"{container.id} is a display that the scope binds again or changes (an insert, a pop, "
                        "a sort, a store, or a call handed the list), so the position is not the one written")
            return None
        return f"{_describe(container)} is not a display this scope owns, so other code may store other objects in it"

    def _reordered(self, value: Optional[ast.expr]) -> bool:
        if isinstance(value, ast.Subscript):
            return isinstance(value.slice, ast.Slice)
        if isinstance(value, ast.Call):
            name = _called_name(value)
            if name in REORDERING_WRAPPERS:
                source = value.args[0] if value.args else None
                return _is_display(source) or isinstance(source, ast.Name)
        return False

    def _pick(self, call: ast.Call, scope: Scope, depth: int) -> Optional[str]:
        name = _called_name(call)
        if name is None:
            return None
        if (name == "cast" and len(call.args) == 2 and isinstance(call.args[1], ast.Call)
                and isinstance(call.args[1].func, ast.Name) and self._current):
            self.constructions.setdefault(self._current, []).append(call.args[1].func.id)
        sources: List[ast.expr] = []
        if name in PICKING_FUNCTIONS and call.args:
            sources += [call.args[-1] if name == "reduce" else call.args[0]]      # `max(seq)`, `random.choice(seq)`
        if isinstance(call.func, ast.Attribute) and name in PICKING_METHODS | PICKING_FUNCTIONS:
            sources.append(call.func.value)                                       # `seq.pop()`, `table.get(key)`
        if not sources:
            return None
        if any(self._mixed(source, scope, 0) for source in sources):
            return f"{name} picks one element of a display of more than one value, at run time"
        if name in ("get", "setdefault"):
            return None                       # a manager's or a mapping's `get` hands out one class, the container is no list
        for source in sources:
            owned = self._owned(source, scope, 0)
            if owned is False:
                return (f"{name} picks an element of {_describe(source)}, which is not a display this scope owns, so other "
                        "code may store other objects in it")
        return None

    def _owned(self, expression: ast.expr, scope: Scope, depth: int) -> Optional[bool]:
        """Whether a container is a display the scope fully owns: a display, or a name every binding of which is one, with
        the wrappers that only read it (`iter`, `list`, `sorted`). None for an expression that is not a container source."""
        if _is_display(expression, 0):
            return True
        if isinstance(expression, ast.Call) and _called_name(expression) in KEEPING_WRAPPERS and depth <= MAXIMUM_DEPTH:
            inner = (expression.args[0] if expression.args and isinstance(expression.func, ast.Name)
                     else expression.func.value if isinstance(expression.func, ast.Attribute) else None)
            return self._owned(inner, scope, depth + 1) if inner is not None else False
        if isinstance(expression, ast.Name):
            bindings = scope.bindings.get(expression.id)
            return bool(bindings) and all(b.value is not None and self._owned(b.value, scope, depth + 1) for b in bindings)
        return False

    def _mixed(self, expression: ast.expr, scope: Scope, depth: int) -> bool:
        if _is_display(expression):
            return True
        if depth > MAXIMUM_DEPTH:
            return False
        if isinstance(expression, ast.Call):
            name = _called_name(expression)
            if name in KEEPING_WRAPPERS:
                inner = (expression.args[0] if expression.args and isinstance(expression.func, ast.Name)
                         else expression.func.value if isinstance(expression.func, ast.Attribute) else None)
                return inner is not None and self._mixed(inner, scope, depth + 1)
        if isinstance(expression, ast.Name):
            return any(b.value is not None and self._mixed(b.value, scope, depth + 1)
                       for b in scope.bindings.get(expression.id, ()))
        return False


class ReceiverFlow:
    """The readings of the files of a tier, each kept with the text it was made from (`risk`)."""

    def __init__(self, db: sqlite3.Connection, tier: str) -> None:
        self.db, self.tier = db, tier
        row = db.execute("SELECT value FROM meta WHERE key = 'root'").fetchone()
        self.root = row[0] if row else None
        self._read: Dict[str, Tuple[str, Optional[FileReader]]] = {}

    def _text(self, file: str) -> Optional[str]:
        if self.tier == "working":
            row = self.db.execute("SELECT text FROM buffers WHERE file = ?", (file,)).fetchone()
            if row is not None:
                return row[0]
        if not self.root:
            return None
        try:
            return sourcetext.text(Path(self.root, file), "replace")
        except OSError:
            return None

    def _reading(self, file: str) -> Optional[FileReader]:
        text = self._text(file)
        if text is None:
            return None
        kept = self._read.get(file)
        if kept is None or kept[0] != text:
            try:
                reader = FileReader(pyparse.parse(text))
            except (SyntaxError, ValueError, RecursionError, MemoryError):
                reader = None
            kept = self._read[file] = (text, reader)
        return kept[1]

    def risk(self, file: str, line: int, attribute: str) -> Optional[str]:
        """The reason the receiver of the call of `attribute` whose name ends at `line` of `file` may not be the object Jedi
        typed, or None."""
        reader = self._reading(file)
        return reader.found.get((line, attribute)) if reader else None

    def alternatives(self, file: str, line: int, attribute: str) -> List[str]:
        """The values the name the receiver of this call starts from can hold at the call, as `alternative` writes them, when
        the name has more than one that reaches the call (or a nested function rebinds it); empty otherwise."""
        reader = self._reading(file)
        return list(reader.alternatives.get((line, attribute), ())) if reader else []

    def positional(self, file: str, line: int, attribute: str) -> bool:
        """Whether the receiver of this call is a position of a container, which `risk` has judged (a display the
        scope owns and nothing changes, or a reason was found): the elements of a container are not followed as flows."""
        reader = self._reading(file)
        return bool(reader) and (line, attribute) in reader.positional

    def constructions(self, file: str, line: int, attribute: str) -> List[str]:
        """The names of the classes the text builds into the receiver of this call where a declaration (`x: A = B()`,
        `cast(A, B())`) names a class for it, so a rule can tell whether the built class is the declared one or below it."""
        reader = self._reading(file)
        return list(reader.constructions.get((line, attribute), ())) if reader else []

    def metaclassed(self, file: str, name: str) -> bool:
        """Whether the file's class statement `name` names a metaclass (or passes keywords it does not read)."""
        reader = self._reading(file)
        return bool(reader) and name in reader.metaclassed
