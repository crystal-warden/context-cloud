"""The fields a Django model class declares, read from the text of its module and never by importing it.

`outline` shows these under a model class. A class is a model when one of its bases is `django.db.models.Model` (spelled
`models.Model`, or `Model` imported from `django.db.models`), or is a class that is itself a model, defined in the same
module or imported from another module of the repository. A field is a class level assignment, plain or annotated, of a
call whose function name ends in `Field` or is `ForeignKey` (the relation kinds are named here because Django does not
end them with `Field`). The type is that function name as written. A relation also names the model it points to, from
the first argument or `to=`, as the source spells it (a string keeps its text without the quotes). Nothing else is read,
so a field built by a helper function or listed in a loop is simply not shown, and a base class in a module that cannot
be read leaves its subclasses unlisted.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

MODEL_BASES = frozenset(("django.db.models.Model", "django.db.models.base.Model"))
RELATION_KINDS = frozenset(("ForeignKey", "OneToOneField", "ManyToManyField"))
MAX_DEPTH = 6        # how many modules a chain of imported base classes is followed through


@dataclass(frozen=True)
class Field:
    attribute: str
    type: str
    to: Optional[str]
    line: int


def _imports(tree: ast.Module) -> Dict[str, str]:
    """{local name: dotted origin} for the imports at the top of a module."""
    bound: Dict[str, str] = {}
    for stmt in tree.body:
        if isinstance(stmt, ast.Import):
            for alias in stmt.names:
                bound[alias.asname or alias.name.split(".")[0]] = alias.name if alias.asname else alias.name.split(".")[0]
        elif isinstance(stmt, ast.ImportFrom) and stmt.module and not stmt.level:
            for alias in stmt.names:
                bound[alias.asname or alias.name] = f"{stmt.module}.{alias.name}"
    return bound


def _dotted(node) -> Optional[str]:
    parts: List[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    return ".".join([node.id, *reversed(parts)])


def _origin(imports: Dict[str, str], node) -> Optional[str]:
    """The dotted name a base or function expression has once its first name is replaced by what it was imported as."""
    text = _dotted(node)
    if text is None:
        return None
    head, _, rest = text.partition(".")
    if head in imports:
        return imports[head] + ("." + rest if rest else "")
    return text


def _is_field_call(call: ast.Call) -> bool:
    name = _dotted(call.func)
    if name is None:
        return False
    last = name.rsplit(".", 1)[-1]
    return last.endswith("Field") or last in RELATION_KINDS


def _read_field(stmt) -> Optional[Field]:
    if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
        attribute, value = stmt.targets[0].id, stmt.value
    elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.value is not None:
        attribute, value = stmt.target.id, stmt.value
    else:
        return None
    if not isinstance(value, ast.Call) or not _is_field_call(value):
        return None
    kind = _dotted(value.func).rsplit(".", 1)[-1]
    target = None
    if kind in RELATION_KINDS:
        node = value.args[0] if value.args else next((k.value for k in value.keywords if k.arg == "to"), None)
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            target = node.value
        elif node is not None:
            target = _dotted(node)
    return Field(attribute, kind, target, stmt.lineno)


class ModelReader:
    """Reads the model classes of the files of one repository. `module_files` maps a dotted module to its file path."""

    def __init__(self, root: Optional[str], module_files: Dict[str, str]):
        self.root = Path(root) if root else None
        self.module_files = module_files
        self._trees: Dict[str, Optional[ast.Module]] = {}

    def _tree(self, file: str) -> Optional[ast.Module]:
        if file not in self._trees:
            tree = None
            if self.root is not None:
                try:
                    tree = ast.parse((self.root / file).read_text(encoding="utf-8"))
                except (OSError, SyntaxError, ValueError):
                    tree = None
            self._trees[file] = tree
        return self._trees[file]

    def _is_model(self, file: str, node: ast.ClassDef, depth: int) -> bool:
        tree = self._tree(file)
        if tree is None or depth > MAX_DEPTH:
            return False
        imports = _imports(tree)
        siblings = {s.name: s for s in tree.body if isinstance(s, ast.ClassDef)}
        for base in node.bases:
            origin = _origin(imports, base)
            if origin in MODEL_BASES:
                return True
            if isinstance(base, ast.Name) and base.id in siblings and siblings[base.id] is not node:
                if self._is_model(file, siblings[base.id], depth + 1):
                    return True
            elif origin is not None and "." in origin:
                module, _, name = origin.rpartition(".")
                other = self.module_files.get(module)
                other_tree = self._tree(other) if other and other != file else None
                if other_tree is not None:
                    found = next((s for s in other_tree.body if isinstance(s, ast.ClassDef) and s.name == name), None)
                    if found is not None and self._is_model(other, found, depth + 1):
                        return True
        return False

    def migration(self, file: str) -> Optional[bool]:
        """Whether the file defines a `Migration` class whose base is a class named `Migration` (Django's, as
        `migrations.Migration`). None when the file cannot be read, so the caller falls back on the folder name."""
        tree = self._tree(file)
        if tree is None:
            return None
        imports = _imports(tree)
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and node.name == "Migration":
                return any((_origin(imports, base) or "").rsplit(".", 1)[-1] == "Migration" for base in node.bases)
        return False

    def models(self, file: str) -> Dict[str, List[Field]]:
        """{class name: its fields, in source order} for each top level model class of the file."""
        tree = self._tree(file)
        if tree is None:
            return {}
        found: Dict[str, List[Field]] = {}
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and self._is_model(file, node, 0):
                found[node.name] = [f for f in map(_read_field, node.body) if f is not None]
        return found
