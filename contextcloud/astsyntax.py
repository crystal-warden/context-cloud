"""The syntax layer's fallback: Python's own parser, for files parso cannot read.

parso is Jedi's parser and stops at the grammar it knows. A file that uses `match`, `except*` or `type X = ...` comes out
with error nodes, and `match category:` is then read as a call to a function named `match`. The standard `ast` module
reads whatever the running Python reads, so for such a file the definitions, imports, calls, attribute writes and reads
are taken from `ast`, in the same shape the parso walker gives (`FileSyntax`), at the positions Jedi resolves from. Jedi
still does the resolving; where it cannot follow the file it answers unknown, as it does for any call it cannot place.

A file `ast` cannot read either (a real syntax error, or syntax newer than this Python) is not handled here: the caller
keeps parso's partial reading and says so.
"""
from __future__ import annotations

import ast
import re
from typing import List, Optional, Tuple

from contextcloud import pyparse
from contextcloud.syntax import (ANY_ATTRIBUTE, GLOBALS_WRITERS, PATCH_OBJECT_METHODS, AttributeWrite, CallSite, ClassBase, Definition, DecoratorSite, FileSyntax,
                                 ImportSite, Read, Scopes, StarImport)

NEWLINE = re.compile(r"\r\n|\r|\n")


class _Reader:
    def __init__(self, text: str, module: str) -> None:
        self.text = text
        self.lines = NEWLINE.split(text)
        self.out = FileSyntax(module, [], [], [], [], [], 0)
        self.scopes = Scopes(module)

    def col(self, line: int, offset: int) -> int:
        """Jedi counts characters; `ast` counts the bytes of the line's UTF-8."""
        if line - 1 >= len(self.lines):
            return offset
        return len(self.lines[line - 1].encode("utf-8")[:offset].decode("utf-8", errors="ignore"))

    def name_after(self, keyword: str, node: ast.AST) -> Tuple[int, int]:
        """The position of the name a `def` or `class` statement defines."""
        line = node.lineno
        text = self.lines[line - 1]
        m = re.compile(rf"\b{keyword}\s+(\w+)").search(text, self.col(line, node.col_offset))
        return (line, m.start(1)) if m else (line, self.col(line, node.col_offset))

    def source(self, node: ast.AST) -> str:
        """The callee as written (the index matches unresolved calls by their text), else as `ast` unparses it."""
        return (ast.get_source_segment(self.text, node) or _text(node))[:200]

    def end_name(self, attr: ast.Attribute) -> Tuple[int, int]:
        """The attribute's own name, `y` in `x.y`: it ends where the node ends."""
        end = attr.end_lineno or attr.lineno
        return end, self.col(end, attr.end_col_offset or 0) - len(attr.attr)

    # -- statements
    def body(self, stmts: List[ast.stmt], scope: str, in_class: bool) -> None:
        for stmt in stmts:
            self.statement(stmt, scope, in_class)

    def statement(self, node: ast.stmt, scope: str, in_class: bool) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            qual = f"{scope}.{node.name}"
            line, col = self.name_after("def", node)
            self.out.definitions.append(Definition(qual, "method" if in_class else "function", line, col))
            self.scopes.bind(scope, node.name)
            self.scopes.enter(qual, "function", _declarations(node.body))
            self.decorate(node, qual, scope)
            args = node.args
            for default in [*args.defaults, *(d for d in args.kw_defaults if d is not None)]:
                self.expression(default, scope)
            every = [*args.posonlyargs, *args.args, *([args.vararg] if args.vararg else []), *args.kwonlyargs,
                     *([args.kwarg] if args.kwarg else [])]
            for arg in every:
                self.out.definitions.append(Definition(f"{qual}.{arg.arg}", "parameter", arg.lineno, self.col(arg.lineno, arg.col_offset)))
                self.scopes.bind(qual, arg.arg)
                if arg.annotation is not None:
                    self.expression(arg.annotation, scope)
            if node.returns is not None:
                self.expression(node.returns, scope)
            self.body(node.body, qual, False)
            return
        if isinstance(node, ast.ClassDef):
            qual = f"{scope}.{node.name}"
            line, col = self.name_after("class", node)
            self.out.definitions.append(Definition(qual, "class", line, col))
            self.scopes.bind(scope, node.name)
            self.scopes.enter(qual, "class")
            self.decorate(node, qual, scope)
            for base in node.bases:
                named = base.attr if isinstance(base, ast.Attribute) else None
                if isinstance(base, ast.Name):
                    self.out.bases.append(ClassBase(qual, base.lineno, self.col(base.lineno, base.col_offset)))
                elif named is not None:
                    bl, bc = self.end_name(base)
                    self.out.bases.append(ClassBase(qual, bl, bc))
                self.expression(base, scope)
            for keyword in node.keywords:
                self.expression(keyword.value, scope)
            self.body(node.body, qual, True)
            return
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            start = len(self.out.imports)
            self.imports(node, scope)
            for site in self.out.imports[start:]:
                site.scope = self.scopes.bind(scope, site.local_name)
            return
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                self.target(target, scope, node)
            if isinstance(node, ast.AnnAssign):
                self.expression(node.annotation, scope)
            if getattr(node, "value", None) is not None:
                self.expression(node.value, scope)
            return
        self.compound(node, scope, in_class)

    def imports(self, node, scope: str) -> None:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    self.bound(alias, alias.asname, alias.name)
                else:
                    top = alias.name.split(".")[0]
                    self.out.imports.append(ImportSite(top, alias.lineno, self.col(alias.lineno, alias.col_offset), source=top))
            return
        if isinstance(node, ast.ImportFrom):
            module = "." * node.level + (node.module or "")
            for alias in node.names:
                source = module + alias.name if module.endswith(".") else f"{module}.{alias.name}"
                if alias.name == "*":
                    self.star(node, scope, module)
                elif alias.asname:
                    self.bound(alias, alias.asname, source)
                else:
                    self.out.imports.append(ImportSite(alias.name, alias.lineno, self.col(alias.lineno, alias.col_offset),
                                                       source=source))

    def star(self, node: ast.ImportFrom, scope: str, module: str) -> None:
        """`from mod import *`, at the last name of the module as the parso walker places it."""
        text = self.lines[node.lineno - 1]
        start = self.col(node.lineno, node.col_offset)
        found = re.compile(r"from\s+([.\w\s]*?)\s+import\b").match(text, start)
        line, col = node.lineno, start + 5
        if found:
            written = found.group(1)
            names = list(re.finditer(r"\w+", written))
            col = found.start(1) + (names[-1].start() if names else 0)
        self.out.stars.append(StarImport(scope, module, line, col))

    def compound(self, node: ast.stmt, scope: str, in_class: bool) -> None:
        if isinstance(node, ast.Delete):
            for target in node.targets:
                for item in (target.elts if isinstance(target, (ast.Tuple, ast.List)) else [target]):
                    if isinstance(item, ast.Subscript):
                        self.globals_subscript(item, scope)
        if hasattr(ast, "TypeAlias") and isinstance(node, ast.TypeAlias) and isinstance(node.name, ast.Name):
            self.define(node.name, scope)
            self.expression(node.value, scope)
            return
        if isinstance(node, (ast.For, ast.AsyncFor)):
            # `for name in ("a", "b"):` binds name to each string in turn (a computed attribute name may be one of them)
            strings = _strings(node.iter) if isinstance(node, ast.For) and isinstance(node.target, ast.Name) else None
            for name in self.names_in(node.target):
                self.define(name, scope, strings)
            self.expression(node.iter, scope)
            self.body(node.body, scope, in_class)
            self.body(node.orelse, scope, in_class)
            return
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.stmt):
                self.statement(child, scope, in_class)
            elif isinstance(child, (ast.ExceptHandler, ast.match_case)):
                self.handler(child, scope, in_class)
            elif isinstance(child, ast.expr):
                self.expression(child, scope)
            elif isinstance(child, ast.withitem):
                self.expression(child.context_expr, scope)

    def handler(self, node: ast.AST, scope: str, in_class: bool) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.stmt):
                self.statement(child, scope, in_class)
            elif isinstance(child, ast.expr):
                self.expression(child, scope)

    def bound(self, alias: ast.alias, asname: str, source: str) -> None:
        """`import a.b as c` and `from m import a as c` bind c: the position of c after the word `as`."""
        line = alias.lineno
        m = re.compile(rf"\bas\s+({re.escape(asname)})\b").search(self.lines[line - 1], self.col(line, alias.col_offset))
        self.out.imports.append(ImportSite(asname, line, m.start(1) if m else self.col(line, alias.col_offset), source=source))

    def decorate(self, node, qual: str, scope: str) -> None:
        for decorator in node.decorator_list:
            expr = decorator.func if isinstance(decorator, ast.Call) else decorator
            if isinstance(expr, ast.Name):
                self.out.decorators.append(DecoratorSite(qual, expr.lineno, self.col(expr.lineno, expr.col_offset)))
            elif isinstance(expr, ast.Attribute):
                line, col = self.end_name(expr)
                self.out.decorators.append(DecoratorSite(qual, line, col))
            self.expression(decorator, scope)

    def names_in(self, target: ast.AST) -> List[ast.Name]:
        if isinstance(target, ast.Name):
            return [target]
        if isinstance(target, (ast.Tuple, ast.List)):
            return [n for e in target.elts for n in self.names_in(e)]
        if isinstance(target, ast.Starred):
            return self.names_in(target.value)
        return []

    def define(self, name: ast.Name, scope: str, value=None) -> None:
        scope = self.scopes.bind(scope, name.id, value)       # `global` and `nonlocal` move it out of the function
        self.out.definitions.append(Definition(f"{scope}.{name.id}", "variable", name.lineno, self.col(name.lineno, name.col_offset)))

    def target(self, target: ast.AST, scope: str, stmt: ast.stmt) -> None:
        if isinstance(target, ast.Attribute):
            base = target.value
            line, col = self.end_name(target)
            binding = base if isinstance(base, ast.Name) else None
            if binding is None and _dotted(base):
                # a write through a dotted name (`orders.Ledger.apply = ...`) is written through its last name
                bl, bc = self.end_name(base)
                self.out.writes.append(AttributeWrite(scope, target.attr, base.attr, bl, bc, binding_dotted=True))
            else:
                self.out.writes.append(AttributeWrite(scope, target.attr, binding.id if binding else None,
                                                      binding.lineno if binding else stmt.lineno,
                                                      self.col(binding.lineno, binding.col_offset) if binding else None))
            self.expression(base, scope)
        elif isinstance(target, ast.Subscript):
            self.globals_subscript(target, scope)
            self.expression(target, scope)
        elif isinstance(stmt, ast.AugAssign):
            if isinstance(target, ast.Name):      # x += 1 rebinds an existing name; it is also a read
                if scope == self.out.module and target.id == "__all__":
                    self.out.export(_strings(stmt.value))
                self.scopes.bind(scope, target.id)
                self.out.reads.append(Read(target.id, target.lineno, self.col(target.lineno, target.col_offset)))
        elif isinstance(target, (ast.Tuple, ast.List)):
            for element in target.elts:
                self.target(element, scope, stmt)
        elif isinstance(target, ast.Starred):
            self.target(target.value, scope, stmt)
        else:
            if scope == self.out.module and isinstance(target, ast.Name) and target.id == "__all__":
                self.out.export(_strings(stmt.value) if isinstance(stmt, (ast.Assign, ast.AugAssign)) else None)
            # `name = "charge"` binds a string constant, which a computed attribute name may be
            value = _literal(stmt.value) if (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1
                                             and isinstance(target, ast.Name)) else None
            for name in self.names_in(target):
                self.define(name, scope, value)

    # -- expressions: calls and reads, wherever they nest (a lambda or a comprehension belongs to the enclosing scope)
    def expression(self, node: ast.AST, scope: str) -> None:
        for sub in ast.walk(node):
            if isinstance(sub, ast.Call):
                self.call(sub, scope)
            elif isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load):
                self.out.reads.append(Read(sub.id, sub.lineno, self.col(sub.lineno, sub.col_offset)))

    def call(self, call: ast.Call, scope: str) -> None:
        func = call.func
        if isinstance(func, ast.Name):
            col = self.col(func.lineno, func.col_offset)
            self.out.calls.append(CallSite(scope, func.lineno, col, func.id, name_col=col))
        elif isinstance(func, ast.Attribute):
            line, col = self.end_name(func)
            base = func.value
            named = isinstance(base, ast.Name)
            receiver = self.col(base.lineno, base.col_offset) if named else None
            through = base.func.id if isinstance(base, ast.Call) and isinstance(base.func, ast.Name) else None
            ends = (self.end_name(base) if isinstance(base, ast.Attribute)
                    else (base.func.lineno, self.col(base.func.lineno, base.func.col_offset)) if through
                    else (base.lineno, receiver) if named else None)
            chain = base
            while isinstance(chain, ast.Call) and isinstance(chain.func, ast.Attribute):
                chain = chain.func.value          # `a.b.f().g()` is read through `a.b`, the receiver of `f`
            owner = chain.value if isinstance(chain, ast.Attribute) else None
            owner_at = (self.end_name(owner) if isinstance(owner, ast.Attribute)
                        else (owner.lineno, self.col(owner.lineno, owner.col_offset)) if isinstance(owner, ast.Name) else None)
            self.out.calls.append(CallSite(scope, line, col, self.source(func), receiver_col=receiver,
                                           receiver_line=base.lineno if named else None, receiver_callee=through,
                                           receiver_at=ends, owner_at=owner_at))
        else:
            self.out.calls.append(CallSite(scope, call.lineno, None, self.source(func)))
        self.patch(call, scope)

    def patch(self, call: ast.Call, scope: str) -> None:
        """A patch by name is an attribute write, as in the parso walker (`Walker._patch`)."""
        func, args = call.func, [a for a in call.args if not isinstance(a, ast.Starred)]
        last = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else None
        receiver = func.value if isinstance(func, ast.Attribute) else None
        receiver_last = (receiver.attr if isinstance(receiver, ast.Attribute)
                         else receiver.id if isinstance(receiver, ast.Name) else None)
        if (scope == self.out.module and isinstance(receiver, ast.Name) and receiver.id == "__all__"
                and last in ("append", "extend", "insert", "__iadd__")):
            item = args[-1] if args else None
            self.out.export(([_literal(item)] if _literal(item) is not None else None) if last in ("append", "insert")
                            else _strings(item) if item is not None else None)
            return
        if receiver is not None and _is_globals(receiver) and last in GLOBALS_WRITERS:
            named = [kw.arg for kw in call.keywords if kw.arg and kw.arg.isidentifier()]
            if last == "update" and named and not call.args and len(named) == len(call.keywords):
                for kw in named:
                    self.globals_write(None, scope, receiver, name=kw)
            else:
                self.globals_write(args[0] if args and last != "update" else None, scope, receiver)
            return
        if last in ("setattr", "delattr") and args and _literal(args[0]) is not None and receiver is not None:
            self.patch_by_path(args[0], scope)
        elif last in ("setattr", "delattr") and len(args) >= 2:
            self.patch_object(args[0], args[1], args[1].lineno, scope)
        elif last == "patch" and args:
            self.patch_by_path(args[0], scope)
        elif last in PATCH_OBJECT_METHODS and len(args) >= 2 and receiver_last == "patch":
            self.patch_object(args[0], args[1], args[1].lineno, scope)
        elif last == "spy" and len(args) >= 2:
            self.patch_object(args[0], args[1], args[1].lineno, scope)     # pytest-mock: mocker.spy(obj, "name") swaps it
        elif last == "multiple" and args and receiver_last == "patch":
            self.patch_multiple(args[0], call.keywords, scope)

    def globals_subscript(self, subscript: ast.Subscript, scope: str) -> None:
        """As `Walker._globals_subscript`: `globals()["f"] = g` writes the module's name `f`."""
        if _is_globals(subscript.value):
            self.globals_write(subscript.slice, scope, subscript.value)

    def globals_write(self, key: Optional[ast.expr], scope: str, at: ast.Call, name: Optional[str] = None) -> None:
        attribute = name if name is not None else _literal(key) if key is not None else None
        if attribute is not None and not attribute.isidentifier():
            return
        module = self.out.module
        write = AttributeWrite(scope, attribute or ANY_ATTRIBUTE, module, at.lineno, self.col(at.lineno, at.col_offset),
                               binding_target=module)
        self.out.writes.append(write)
        if attribute is None and isinstance(key, ast.Name):
            self.scopes.attribute_by_name(write, scope, key.id)

    def patch_by_path(self, path: ast.expr, scope: str) -> None:
        text = _literal(path)
        if not text or "." not in text:
            return
        owner, attribute = text.rsplit(".", 1)
        if attribute.isidentifier() and all(part.isidentifier() for part in owner.split(".")):
            self.out.writes.append(AttributeWrite(scope, attribute, owner, path.lineno,
                                                  self.col(path.lineno, path.col_offset), binding_target=owner))

    def patch_object(self, obj: ast.expr, name, line: int, scope: str) -> None:
        """As `Walker._patch_object`: a computed name is followed when it is provably one constant, else any attribute."""
        attribute = name if isinstance(name, str) or name is None else _literal(name)
        computed = attribute is None and name is not None and not isinstance(name, str)
        if computed:
            attribute = ANY_ATTRIBUTE
        elif not attribute or not attribute.isidentifier():
            return
        if isinstance(obj, ast.Name):
            write = AttributeWrite(scope, attribute, obj.id, obj.lineno, self.col(obj.lineno, obj.col_offset))
        elif isinstance(obj, ast.Attribute):
            al, ac = self.end_name(obj)
            write = AttributeWrite(scope, attribute, obj.attr, al, ac)
        else:
            write = AttributeWrite(scope, attribute, None, line, None)
        self.out.writes.append(write)
        if computed and isinstance(name, ast.Name):
            self.scopes.attribute_by_name(write, scope, name.id)

    def patch_multiple(self, target: ast.expr, keywords: List[ast.keyword], scope: str) -> None:
        named = [kw for kw in keywords if kw.arg and kw.arg.isidentifier()]
        owner = _literal(target)
        if owner is not None:
            if owner and all(part.isidentifier() for part in owner.split(".")):
                col = self.col(target.lineno, target.col_offset)
                for kw in named:
                    self.out.writes.append(AttributeWrite(scope, kw.arg, owner, target.lineno, col, binding_target=owner))
        elif not isinstance(target, (ast.Constant, ast.JoinedStr)):
            for kw in named:
                self.patch_object(target, kw.arg, kw.lineno, scope)


def _dotted(node: ast.AST) -> bool:
    """Whether an expression is a dotted name of plain names, `a.b` or `a.b.c`."""
    return isinstance(node, ast.Attribute) and (isinstance(node.value, ast.Name) or _dotted(node.value))


def _strings(node: ast.AST) -> Optional[List[str]]:
    """The strings of a list or tuple of string literals, else None."""
    if not isinstance(node, (ast.List, ast.Tuple)):
        return None
    values = [_literal(item) for item in node.elts]
    return None if any(value is None for value in values) else values


def _is_globals(node: ast.AST) -> bool:
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "globals"
            and not node.args and not node.keywords)


def _literal(node: ast.AST) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _declarations(body: List[ast.stmt]) -> dict:
    """The names a function's own body declares `global` or `nonlocal`, as the parso walker's `_declarations`."""
    found: dict = {}
    stack: list = list(body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        if isinstance(node, (ast.Global, ast.Nonlocal)):
            found.update({name: "global" if isinstance(node, ast.Global) else "nonlocal" for name in node.names})
            continue
        stack.extend(ast.iter_child_nodes(node))
    return found


def _binding_names(tree: ast.AST) -> set:
    """The names bound without an assignment statement, as the parso walker's `_binding_sites` finds them: a walrus or
    comprehension target, a lambda's parameters, `with ... as`, `except ... as`, and the names `global` or `nonlocal`
    declares."""
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.NamedExpr) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
        elif isinstance(node, ast.comprehension):
            names |= {n.id for n in ast.walk(node.target) if isinstance(n, ast.Name)}
        elif isinstance(node, ast.Lambda):
            names |= {a.arg for a in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]}
        elif isinstance(node, ast.withitem) and node.optional_vars is not None:
            names |= {n.id for n in ast.walk(node.optional_vars) if isinstance(n, ast.Name)}
        elif isinstance(node, ast.ExceptHandler) and node.name:
            names.add(node.name)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            names |= set(node.names)
    return names


def _text(node: ast.AST) -> str:
    try:
        return ast.unparse(node)[:120]
    except Exception:
        return type(node).__name__


def analyze(text: str, module: str) -> Optional[FileSyntax]:
    """The file's syntax as `ast` reads it, or None when Python itself cannot read the file."""
    try:
        tree = pyparse.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
    reader = _Reader(text, module)
    reader.body(tree.body, module, False)
    reader.scopes.unsafe |= _binding_names(tree)
    reader.scopes.finish(reader.out.writes)
    from contextcloud.patchmodules import narrow_writes
    return narrow_writes(reader.out, text, module)
