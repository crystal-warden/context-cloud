"""What the passes that find Django's runtime entries share: the workspace's trees, its classes by Django base, and the
resolvers that turn a name in a file into a workspace symbol.

Each pass (`signalentries`, `commandentries`, `adminentries`, `modelformentries`) reads source with `ast` and never imports
anything. A pass gets one `Reading` for the run and returns rows (dicts with the keys `runtimeentries.INSERT` writes). A name
is resolved only through the module level bindings of its file, so a name bound inside a function body, imported there or
assigned there, is left out and never guessed.
"""
from __future__ import annotations

import ast
from typing import Dict, Iterator, List, Optional, Tuple

from contextcloud import djangoruntime, unwrap, urlconf

MODEL = unwrap.MODEL
FORM = "django.forms.forms.BaseForm"
MODEL_FORM = "django.forms.models.BaseModelForm"
COMMAND = "django.core.management.base.BaseCommand"
MODEL_ADMIN = "django.contrib.admin.options.ModelAdmin"
APP_CONFIG_BASES = ("django.apps.config.AppConfig", "django.apps.AppConfig")
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def row(file: str, module: str, line: int, kind: str, declared_by: str, target: str, pattern: Optional[str] = None,
        route_name: Optional[str] = None) -> dict:
    """One framework entry. Every row of these passes is `likely`: the text shows Django would call it when the matching
    runtime action happens, and no text proves the action happens."""
    return {"file": file, "module": module, "line": line, "kind": kind, "declared_by": declared_by, "pattern": pattern,
            "route_name": route_name, "target": target, "may_run": [], "reached": "likely"}


class Reading:
    """The workspace as the passes read it, built once for a run."""

    def __init__(self, context: unwrap._Context, installed: List[str]) -> None:
        self.context = context
        self.outside = context.outside
        self.installed = installed
        self.reader = urlconf.Reader(context)
        self._chains: Dict[str, Optional[List[str]]] = {}
        self._class_files: Optional[Dict[str, str]] = None
        # What a pass could not read and says so: {"pass", "symbol", "what", "why"}. A pass never guesses at it.
        self.unread: List[Dict[str, str]] = []
        # The model classes a send that names a set of senders is matched against (`signalentries.read` sets it).
        self.model_classes: Optional[List[str]] = None

    # -- files and definitions
    def files(self) -> Iterator[Tuple[str, str, ast.Module]]:
        """(file, module, tree) of each saved workspace file the reader can parse, in file order."""
        for file, module in sorted(self.context.module_of.items()):
            found = self.outside.tree(module)
            if found is not None:
                yield file, module, found[0]

    def definitions(self, module: str, tree: ast.Module) -> Iterator[Tuple[str, ast.AST, Optional[str]]]:
        """(symbol, node, class symbol or None) of each module level function and each method of a module level class
        that the index holds as a symbol."""
        for stmt in tree.body:
            if isinstance(stmt, FUNCTIONS) and self.context.symbol_exists(f"{module}.{stmt.name}"):
                yield f"{module}.{stmt.name}", stmt, None
            elif isinstance(stmt, ast.ClassDef):
                owner = f"{module}.{stmt.name}"
                for inner in stmt.body:
                    if isinstance(inner, FUNCTIONS) and self.context.symbol_exists(f"{owner}.{inner.name}"):
                        yield f"{owner}.{inner.name}", inner, owner

    # -- classes
    def class_file(self, cls: str) -> Optional[str]:
        if self._class_files is None:
            self._class_files = dict(self.context.db.execute(
                "SELECT symbol, file FROM symbols WHERE tier = 'saved' AND symbol_kind = 'class'"))
        return self._class_files.get(cls)

    def chain(self, cls: str) -> Optional[List[str]]:
        """The classes an instance of `cls` looks a name up in. The index records no base edge for a subscripted base
        (`ModelAdmin[Order]`), so a workspace class that spells more bases than the index holds is read from its own source."""
        if cls not in self._chains:
            self._chains[cls] = None            # a cycle reads None
            line = djangoruntime.chain(self.context, cls)
            if cls in self.context.classes and self._spells_more_bases(cls):
                line = self._chain_from_source(cls)
            self._chains[cls] = line
        return self._chains[cls]

    def _spells_more_bases(self, cls: str) -> bool:
        located = self.outside.class_def(cls)
        recorded = [t for _l, _c, t in self.context.bases().get(cls, []) if t != "builtins.object"]
        return located is not None and len(located[2].bases) > len(recorded)

    def _chain_from_source(self, cls: str) -> Optional[List[str]]:
        module, _name, node = self.outside.class_def(cls)
        line = [cls]
        for base in node.bases:
            while isinstance(base, ast.Subscript):
                base = base.value
            dotted = self.outside.dotted_name(module, base)
            if dotted is None:
                return None
            for owner in (self.chain(dotted) if self.outside.class_def(dotted) or dotted in self.context.classes else [dotted]) or [dotted]:
                if owner not in line:
                    line.append(owner)
        return line

    def classes_below(self, bases: Tuple[str, ...]) -> List[Tuple[str, str, str, ast.ClassDef]]:
        """(class symbol, file, module, node) of each workspace class whose method resolution order holds one of `bases`.
        A class whose bases the index cannot follow is left out."""
        found = []
        for cls in sorted(self.context.classes):
            line = self.chain(cls)
            file = self.class_file(cls)
            if not line or file is None or not any(base in line for base in bases):
                continue
            located = self.outside.class_def(cls)
            if located is not None and located[0] == self.context.module_of.get(file):
                found.append((cls, file, located[0], located[2]))
        return found

    def own_method(self, cls: str, node: ast.ClassDef, name: str) -> Optional[ast.AST]:
        """The one function the body of `cls` binds `name` to, when the index holds it as a method; None otherwise."""
        bodies = [stmt for stmt in node.body if isinstance(stmt, FUNCTIONS) and stmt.name == name]
        if len(bodies) != 1 or not self.context.symbol_exists(f"{cls}.{name}"):
            return None
        if self.outside.bindings(self.context.module_of[self.class_file(cls)], name, cls=node) != [("def", bodies[0])]:
            return None
        return bodies[0]

    def django_defines(self, cls: str, name: str, strict: bool = False) -> bool:
        """Whether a class of Django's source later in the order than the workspace class defines `name`, which is what shows
        Django's own code calls the method. A class of the order that is not read counts as defining it unless `strict`, which
        a pass that already knows the name is one Django calls leaves off, and one that takes any name sets."""
        line = self.chain(cls) or []
        wanted = ("method", "other") if strict else ("method", "other", "unread")
        return any(owner not in self.context.classes and djangoruntime.binding_of(self.context, owner, name) in wanted
                   for owner in line)

    # -- names
    def symbol(self, module: str, expr, kinds: Tuple[str, ...] = urlconf.CALLABLE_KINDS) -> Optional[str]:
        """The workspace symbol of one of `kinds` that `expr` names in `module`, through its imports."""
        return self.reader.workspace_symbol(module, expr, kinds)

    def canonical(self, module: str, expr) -> Optional[str]:
        """The dotted home of the name `expr` reads, where it is defined, following re-exports; the spelled name when no
        home is found."""
        dotted = self.outside.dotted_name(module, expr)
        if dotted is None and isinstance(expr, ast.Name):         # a name this module assigns once is its own
            bound = self.outside.bindings(module, expr.id)
            dotted = f"{module}.{expr.id}" if bound and len(bound) == 1 and bound[0][0] == "assign" else None
        return self.canonical_dotted(dotted)

    def canonical_dotted(self, dotted: Optional[str]) -> Optional[str]:
        """`canonical` for a name already spelled out in full."""
        if dotted is None:
            return None
        home, rest = self.outside.split(dotted)
        if home is not None and len(rest) == 1:
            found = self.outside.canonical(home, rest[0])
            if found is not None:
                return f"{found[0]}.{found[1]}"
        return dotted

    def class_key(self, dotted: Optional[str]) -> Optional[str]:
        """The one name of the class `dotted` reaches, a workspace class or a class of Django's source, followed through
        re-exports, or None when it is not provably a class."""
        if dotted is None:
            return None
        if dotted in self.context.classes:
            return dotted
        located = self.outside.class_def(dotted)
        return None if located is None else f"{located[0]}.{located[1]}"
