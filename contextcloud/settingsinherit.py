"""A settings module with the names it inherits from the workspace settings modules it star imports, read as one module.

A settings module that says `from .base import *` runs the statements of `base` first and then its own, in the same namespace. So
`INSTALLED_APPS`, `MIDDLEWARE`, `TEMPLATES` and `ROOT_URLCONF` that `base` binds are the ones the importing module extends with
`INSTALLED_APPS += [...]`, `.append`, `.extend` and `.insert`. `flattened` returns that one module as a tree: the star import is
replaced, in place, by the statements of the module it names (each of those followed in turn), so the readers of settings lists
(`djangoregistered.read_setting_list`, `read_context_processors`, `templatesettings.read_engine`, `urlconf.installed_app_strings`)
read the whole of what Django runs, with no change of their own.

A star import that is not followed is not ignored. `merges_after` and `unfollowed` name it, and the readers treat a name bound before
it as one it may have changed, since a file that is gitignored (`local_settings.py`) is exactly such an import.

A settings module can also bind names at run time with no import statement, and that reads the same way, so each is a merge here
and is never followed. It is `exec(...)`, a write to the namespace through `globals()`, `locals()` or `vars()` with no argument
(`globals().update(vars(module))`, `globals()[name] = value`, or the namespace handed to any call), a write to a `__dict__`, a
`setattr` on `sys.modules[...]`, and a call of `include` from `split_settings`. A read that only looks a name up (`globals().get`,
`"NAME" in globals()`) is not one. The body of a top level function holds such a call without running it, so the merge is placed
at each later top level statement that calls it, a method or a nested function included (settingscalls.py).

A star import is followed only when the module is one of the workspace's, its name is a literal module (a relative one is resolved
from the importing module), it is not already being followed (a cycle stops there), it parses, and it does not bind `__all__`,
which would decide the names the import brings in and which this reader does not apply. Any other star import stays in the tree
as it was, and the readers treat it as they always did, a list bound after it may be replaced by it and a name only it could
bind is not read. Only a star import at the top level of a module is followed. One inside an `if` or a `try` is left in the
tree, since it may not run, and it makes every list bound before it incomplete.

Anything environment driven stays unread exactly as it is in the module that holds it: the flattening copies statements and
evaluates nothing.

The statements of an inherited module are copies, so the saved trees are never changed. Two things differ in a copy. Each line
number is replaced by a negative number that holds the module it came from and the line there (`Flattened.locate` turns it back
into the module and line), so a row built from an inherited string names the file that holds it and not the module that imported
it. And `__file__` is replaced by the path of the inherited module's own file, because Python evaluates `Path(__file__)` in the
module that wrote it, which is the one `templatesettings` computes template directories from.
"""
from __future__ import annotations

import ast
import copy
import posixpath
from dataclasses import dataclass, field
from typing import Dict, List, NamedTuple, Optional, Set, Tuple

from contextcloud import settingscalls, unwrap

LINE_SPAN = 1_000_000          # a line number of an inherited statement is -(index of its module * LINE_SPAN + the line there)
INHERITED_BINDING = "__all__"


@dataclass
class Flattened:
    """A settings module and what it inherits: `tree` to read, and `modules`, the modules its inherited statements came from."""
    module: str
    tree: ast.Module
    modules: List[str] = field(default_factory=list)

    def locate(self, line: int) -> Tuple[str, int]:
        """(the module that wrote the line, the line in its file) for a line number of the flattened tree."""
        if line >= 0:
            return self.module, line
        index, original = divmod(-line, LINE_SPAN)
        return self.modules[index - 1], original


    def writers(self, name: str) -> Set[str]:
        """The modules whose own top level statements mention the name `name`, in this module and what it inherits."""
        return {self.locate(statement.lineno)[0] for statement in self.tree.body
                if any(isinstance(node, ast.Name) and node.id == name for node in ast.walk(statement))}


def star_imports(statement: ast.stmt) -> List[ast.ImportFrom]:
    """The `from x import *` nodes inside a top level statement, at any depth outside a function or class body."""
    found: List[ast.ImportFrom] = []
    pending: List[ast.AST] = [statement]
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(node, ast.ImportFrom) and any(alias.name == "*" for alias in node.names):
            found.append(node)
        pending.extend(ast.iter_child_nodes(node))
    return found


NAMESPACE_FUNCTIONS = ("globals", "locals", "vars")
NAMESPACE_READS = ("get", "keys", "values", "items", "copy", "__contains__", "__getitem__")
SPLIT_SETTINGS = "split_settings"


class Merge(NamedTuple):
    """One place a settings module may bind names the reader cannot see. `index` is the top level statement that holds it, `node`
    the star import or the call, and `text` how to name it to a reader of the answer."""
    index: int
    node: ast.AST
    text: str

    @property
    def is_run_time(self) -> bool:
        """Whether the names are bound by running code and not by an import statement."""
        return not isinstance(self.node, ast.ImportFrom)


def _star_text(node: ast.ImportFrom) -> str:
    return "from " + "." * node.level + (node.module or "") + " import *"


def _split_settings_names(body: List[ast.stmt]) -> Tuple[Set[str], Set[str]]:
    """(the names that stand for the `split_settings` package or one of its modules, the names that stand for its `include`)."""
    modules: Set[str] = set()
    includes: Set[str] = set()
    for statement in body:
        for node in ast.walk(statement):
            if isinstance(node, ast.Import):
                modules |= {alias.asname or alias.name.split(".")[0] for alias in node.names
                            if alias.name.split(".")[0] == SPLIT_SETTINGS}
            elif isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == SPLIT_SETTINGS and not node.level:
                modules |= {alias.asname or alias.name for alias in node.names}
                includes |= {alias.asname or alias.name for alias in node.names if alias.name == "include"}
    return modules, includes


def _root_name(expr) -> Optional[str]:
    while isinstance(expr, ast.Attribute):
        expr = expr.value
    return expr.id if isinstance(expr, ast.Name) else None


def _namespace_use(node: ast.AST, parent: Optional[ast.AST], what: str) -> Optional[str]:
    """How `node`, a namespace of the module (`globals()` or a `__dict__`), is used when that may bind a name, None when it is
    only read."""
    if isinstance(parent, ast.Attribute) and parent.value is node:
        return None if parent.attr in NAMESPACE_READS else f"{what}.{parent.attr}(...)"
    if isinstance(parent, ast.Subscript) and parent.value is node:
        return None if isinstance(parent.ctx, ast.Load) else f"{what}[...] = ..."
    if isinstance(parent, ast.Compare) and node in parent.comparators and all(isinstance(op, (ast.In, ast.NotIn)) for op in parent.ops):
        return None
    return what


def _run_time_merge(node: ast.AST, parents: Dict[ast.AST, ast.AST], split: Tuple[Set[str], Set[str]]) -> Optional[str]:
    """The text that names `node` when running it may bind names of the module, None when it cannot."""
    if isinstance(node, ast.Attribute) and node.attr == "__dict__":
        return _namespace_use(node, parents.get(node), "__dict__")
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    if isinstance(func, ast.Name):
        if func.id == "exec":
            return "exec(...)"
        if func.id in NAMESPACE_FUNCTIONS and not node.args and not node.keywords:
            return _namespace_use(node, parents.get(node), f"{func.id}()")
        if func.id in ("setattr", "delattr") and node.args and isinstance(node.args[0], ast.Subscript) \
                and isinstance(node.args[0].value, ast.Attribute) and node.args[0].value.attr == "modules":
            return f"{func.id}(sys.modules[...], ...)"
        if func.id in split[1]:
            return "include(...)"
    elif isinstance(func, ast.Attribute) and func.attr == "include" and _root_name(func.value) in split[0]:
        return "include(...)"
    return None


def _statement_merges(statement: ast.stmt, split: Tuple[Set[str], Set[str]]) -> List[Tuple[ast.AST, str]]:
    parents: Dict[ast.AST, ast.AST] = {}
    for node in ast.walk(statement):
        for child in ast.iter_child_nodes(node):
            parents[child] = node
    found = [(node, _star_text(node)) for node in star_imports(statement)]
    for node in ast.walk(statement):
        text = _run_time_merge(node, parents, split)
        if text is not None:
            found.append((node, text))
    return found


def merges_in(body: List[ast.stmt]) -> List[Merge]:
    """Every merge in the top level statements of a settings module, in source order. A call of a function or a method that holds
    a merge is one where the call is made (settingscalls.py)."""
    split = _split_settings_names(body)

    def holds_merge(root: ast.AST) -> bool:
        parents = _parents(root)
        return any(_run_time_merge(node, parents, split) is not None for node in ast.walk(root))

    merging, methods = settingscalls.merging_names(body, holds_merge)
    found: List[Merge] = []
    for index, statement in enumerate(body):
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        found += [Merge(index, node, text) for node, text in _statement_merges(statement, split)]
        found += [Merge(index, node, text) for node, text in settingscalls.call_sites(statement, merging, methods)]
    return found


def _parents(root: ast.AST) -> Dict[ast.AST, ast.AST]:
    return {child: node for node in ast.walk(root) for child in ast.iter_child_nodes(node)}


def merges_after(body: List[ast.stmt], last: int) -> List[Merge]:
    """The merges in the statements that follow the statement at index `last`. A star import that is still there was not followed
    (a module outside the workspace or absent from it, a base that binds `__all__`, a cycle, or one nested in an `if` or `try`),
    and a run time merge is never followed, so Django may rebind any name bound before it, and a reading of such a name is
    incomplete."""
    return [merge for merge in merges_in(body) if merge.index > last]


class _Relocate(ast.NodeTransformer):
    """A copy of one inherited statement with its lines encoded and `__file__` made the inherited module's own path."""

    def __init__(self, index: int, path: str) -> None:
        self.index, self.path = index, path

    def visit(self, node):
        node = self.generic_visit(node)
        if isinstance(node, ast.Name) and node.id == "__file__" and isinstance(node.ctx, ast.Load):
            node = ast.copy_location(ast.Constant(value=self.path), node)
        if hasattr(node, "lineno"):
            node.lineno = -(self.index * LINE_SPAN + node.lineno)
            if getattr(node, "end_lineno", None) is not None:
                node.end_lineno = node.lineno
        return node


def _binds_all(tree: ast.Module) -> bool:
    """Whether the module binds `__all__` anywhere, which would decide the names its star import brings in."""
    return any(isinstance(node, ast.Name) and node.id == INHERITED_BINDING and isinstance(node.ctx, (ast.Store, ast.Del))
               for node in ast.walk(tree))


class Flattener:
    """Builds the flattened trees of one run's workspace."""

    def unfollowed(self, flat: "Flattened") -> List[dict]:
        """{file, line, text, in_workspace, run_time} of each star import left in the flattened tree and each merge that binds names
        at run time, where the module that wrote it holds it."""
        found = []
        for merge in merges_in(flat.tree.body):
            written_in, line = flat.locate(merge.node.lineno)
            source = None if merge.is_run_time else self.outside.absolute(written_in, merge.node.level, merge.node.module)
            found.append({"file": self.file_of.get(written_in, ""), "line": line, "in_workspace": source in self.workspace,
                          "text": merge.text, "run_time": merge.is_run_time})
        return found

    def __init__(self, context: unwrap._Context) -> None:
        self.outside = context.outside
        self.workspace = context.modules
        self.root = context.meta.get("root") or ""
        self.file_of = {module: file for file, module in context.module_of.items()}
        self._flattened: Dict[str, Flattened] = {}

    def flattened(self, module: str) -> Optional[Flattened]:
        """The module with the settings it star imports, or None when the module is not parsed."""
        if module not in self._flattened:
            found = self.outside.tree(module)
            if found is None:
                return None
            result = Flattened(module, ast.Module(body=[], type_ignores=[]))
            result.tree.body = self._statements(module, found[0], (module,), result, own=True)
            self._flattened[module] = result
        return self._flattened[module]

    def _statements(self, module: str, tree: ast.Module, followed: Tuple[str, ...], result: Flattened, own: bool) -> List[ast.stmt]:
        body: List[ast.stmt] = []
        for statement in tree.body:
            inherited = self._inherited(module, statement, followed, result)
            if inherited is not None:
                body += inherited
            elif own:
                body.append(statement)
            else:
                body.append(self._copy(module, statement, result))
        return body

    def _inherited(self, module: str, statement: ast.stmt, followed: Tuple[str, ...],
                   result: Flattened) -> Optional[List[ast.stmt]]:
        """The statements a top level `from x import *` stands for, or None when the statement is anything else or is not followed."""
        if not isinstance(statement, ast.ImportFrom) or not any(alias.name == "*" for alias in statement.names):
            return None
        source = self.outside.absolute(module, statement.level, statement.module)
        if source is None or source not in self.workspace or source in followed:
            return None
        found = self.outside.tree(source)
        if found is None or _binds_all(found[0]):
            return None
        return self._statements(source, found[0], (*followed, source), result, own=False)

    def _copy(self, module: str, statement: ast.stmt, result: Flattened) -> ast.stmt:
        if module not in result.modules:
            result.modules.append(module)
        path = posixpath.join(self.root, self.file_of.get(module, ""))
        return _Relocate(result.modules.index(module) + 1, path).visit(copy.deepcopy(statement))
