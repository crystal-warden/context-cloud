# SPDX-License-Identifier: Apache-2.0
"""What a name read through project code gives, for the reflection allowlist (`walkrules.reflection`).

The allowlist reads an attribute chain that starts at outside code step by step. A chain that starts at project
code (`helpers.os.sys`, where `helpers.py` holds `import os`) gives the same values, since a project module's
namespace holds every name it imports. So a chain whose head is a project module, or a package is resolved here: each attribute must be a name that module or class defines (a def, a class, an
assignment) or a submodule, or a name it imports, which is then read as the outside or project name it is, with the
rest of the chain, under the same rules. A chain that cannot be resolved is refused.

Values are tuples: ("module", dotted) a project module or package, ("own", node, dotted) any other name the module defines, ("outside", dotted) an outside name,
("unknown",) a name this reading cannot place."""
import ast
import sys
from typing import Dict, Iterable, List, Optional, Set, Tuple

from contextcloud import walkrules

UNKNOWN = ("unknown",)


class _Namespace:
    """The names one module binds at its top level, or one class body binds, by what binds them."""

    def __init__(self):
        self.entries: Dict[str, List[tuple]] = {}
        self.stars: List[str] = []         # project modules a star import takes names from
        self.outside_star = False

    def add(self, name: str, entry: tuple) -> None:
        self.entries.setdefault(name, []).append(entry)


class ProjectNames:
    """The names of the project's modules and classes. `modules` maps each module name to its file and whether
    the file is a package's `__init__`, and `tree_of(file)` gives its tree (None when it cannot be read)."""

    def __init__(self, modules: Dict[str, Tuple[str, bool]], tree_of, is_project_module):
        self.modules = modules
        self.tree_of = tree_of
        self.is_project_module = is_project_module
        self.packages = {".".join(m.split(".")[:i]) for m in modules for i in range(1, m.count(".") + 1)}
        self._spaces: Dict[str, _Namespace] = {}

    def candidates(self, dotted: str) -> List[str]:
        """The modules an import of `dotted` may name: the module, a package above one, or every module whose name
        ends in it after a dot (the program may run with that directory on the path), unless it is a standard library
        name."""
        if dotted in self.modules or dotted in self.packages:
            return [dotted]
        if dotted.split(".")[0] in sys.stdlib_module_names:
            return []
        return sorted(m for m in set(self.modules) | self.packages if m.endswith("." + dotted))

    def absolute(self, module: str, is_package: bool, level: int, written: Optional[str]) -> Optional[str]:
        """The module an import statement names, made absolute from the importing module."""
        if not level:
            return written or ""
        package = module.split(".") if is_package else module.split(".")[:-1]
        if level - 1 > len(package):
            return None
        base = package[:len(package) - (level - 1)]
        return ".".join([*base, *([written] if written else [])])

    def _scan(self, module: str) -> _Namespace:
        if module not in self._spaces:
            space = self._spaces[module] = _Namespace()
            file, is_package = self.modules.get(module, (None, False))
            tree = self.tree_of(file) if file else None
            if tree is not None:
                self._bind(tree.body, space, module, is_package)
        return self._spaces[module]

    def _bind(self, body, space: _Namespace, module: str, is_package: bool) -> None:
        """Record the names `body` binds in its own scope: defs, classes, stores, imports, and the imports a class
        body binds as class attributes (kept apart in `class_entries`)."""
        stack = list(body)
        while stack:
            node = stack.pop()
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                space.add(node.name, ("own", node, module))
                self._bind_globals(node, space, module, is_package)
                continue
            if isinstance(node, ast.ClassDef):
                space.add(node.name, ("own", node, module))
                continue
            if isinstance(node, (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
                continue
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                self._bind_import(node, space, module, is_package)
            elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
                space.add(node.id, ("own", node, module))
            elif isinstance(node, ast.ExceptHandler) and node.name:
                space.add(node.name, ("own", node, module))
            elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
                space.add(node.name, ("own", node, module))
            elif isinstance(node, ast.MatchMapping) and node.rest:
                space.add(node.rest, ("own", node, module))
            stack.extend(ast.iter_child_nodes(node))

    def _bind_globals(self, function, space: _Namespace, module: str, is_package: bool) -> None:
        """A def that says `global x` binds `x` of the module by a store or an import in its body."""
        names: Set[str] = set()
        stack = list(function.body)
        while stack:
            node = stack.pop()
            if isinstance(node, ast.Global):
                names.update(node.names)
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                stack.extend(ast.iter_child_nodes(node))
        if not names:
            return
        for node in ast.walk(function):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                inner = _Namespace()
                self._bind_import(node, inner, module, is_package)
                for name, entries in inner.entries.items():
                    if name in names:
                        for entry in entries:
                            space.add(name, entry)
            elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store) and node.id in names:
                space.add(node.id, ("own", node, module))

    def _bind_import(self, node, space: _Namespace, module: str, is_package: bool) -> None:
        if isinstance(node, ast.Import):
            for alias in node.names:
                local = alias.asname or alias.name.split(".")[0]
                named = alias.name if alias.asname else alias.name.split(".")[0]
                space.add(local, ("module", named) if self.is_project_module(alias.name) else ("outside", named))
            return
        base = self.absolute(module, is_package, node.level, node.module)
        for alias in node.names:
            if alias.name == "*":
                if base is not None and (node.level or self.is_project_module(base)):
                    space.stars.append(base)
                else:
                    space.outside_star = True
                continue
            local = alias.asname or alias.name
            if base is None:
                space.add(local, UNKNOWN)
            elif node.level or self.is_project_module(base):
                space.add(local, ("from", base, alias.name))
            else:
                space.add(local, ("outside", f"{base}.{alias.name}"))

    def values(self, module: str, name: str, seen: frozenset = frozenset()) -> List[tuple]:
        """What `name` is in the namespace of project module `module`."""
        key = (module, name)
        if key in seen:
            return [UNKNOWN]
        seen = seen | {key}
        space = self._scan(module)
        found: List[tuple] = []
        for entry in space.entries.get(name, ()):
            found.extend(self._entry_values(entry, seen))
        for sub in self.candidates(f"{module}.{name}"):
            if sub.count(".") == module.count(".") + 1 and sub.startswith(module + "."):
                found.append(("module", sub))
        if not found:
            for star in space.stars:
                found.extend(self.from_values(star, name, seen))
            if space.outside_star:
                found.append(UNKNOWN)
        return found

    def _entry_values(self, entry: tuple, seen: frozenset) -> List[tuple]:
        if entry[0] == "from":
            return self.from_values(entry[1], entry[2], seen)
        if entry[0] == "module":
            return [("module", m) for m in self.candidates(entry[1])] or [UNKNOWN]
        return [entry]

    def from_values(self, base: str, name: str, seen: frozenset = frozenset()) -> List[tuple]:
        """What `from base import name` binds when `base` is project code."""
        found: List[tuple] = []
        modules = self.candidates(base)
        for module in modules:
            found.extend(self.values(module, name, seen))
        for sub in self.candidates(f"{base}.{name}"):
            if ("module", sub) not in found:
                found.append(("module", sub))
        return found or ([] if modules else [UNKNOWN])      # a name a module lacks raises when it is read

    def import_values(self, node: ast.AST, module: str) -> Dict[str, List[tuple]]:
        """What each name an import statement of the file binds is, for a statement anywhere in the file."""
        space = _Namespace()
        file, is_package = self.modules.get(module, (None, False))
        self._bind_import(node, space, module, is_package)
        out: Dict[str, List[tuple]] = {name: [v for e in entries for v in self._entry_values(e, frozenset())]
                                       for name, entries in space.entries.items()}
        for star in space.stars:     # a star import binds every name the module gives, read where it is used
            out.setdefault("*", []).append(("module", star))
        return out

    def refusal(self, values: Iterable[tuple], attrs: List[str], stored: bool = False,
                seen: frozenset = frozenset()) -> Optional[str]:
        """None when the chain `attrs` below each of `values` resolves to names the project defines, or to outside
        names the allowlist allows; else a text naming what it reaches. A chain that ends at a module is a module read
        as a value, which hands out what that module imports."""
        for value in values:
            found = self._refusal(value, attrs, stored, seen)
            if found:
                return found
        return None

    def _refusal(self, value: tuple, attrs: List[str], stored: bool, seen: frozenset) -> Optional[str]:
        kind = value[0]
        if kind == "unknown":
            return "a name project code gives that cannot be resolved"
        if kind == "outside":
            dotted = ".".join([value[1], *attrs])
            if not walkrules.outside_allowed(dotted) or (not attrs and walkrules.is_module_value(dotted)):
                return dotted
            return f"a store into {dotted}" if stored and attrs else None
        if kind == "module":
            if not attrs:
                return f"the module {value[1]} read as a value"
            if (value[1], attrs[0]) in seen:
                return f"{value[1]}.{attrs[0]}"
            found = self.values(value[1], attrs[0])
            if not found:       # a name the module neither defines nor imports raises when it is read, or is one of
                return None     # its special attributes, which the special name rules read
            return self.refusal(found, attrs[1:], stored, seen | {(value[1], attrs[0])})
        return None
