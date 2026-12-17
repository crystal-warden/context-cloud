"""Which template tags and filters the template files use, and which of them a template that a routed view renders must run.

`templatetext` reads each template file as text. This module joins that to the registered functions of the template libraries
(`djangoregistered` finds those): for every tag or filter use it finds the registered function the use names, through the
`{% load %}` lines above it and the engine's `builtins`, and records the use on that function's row as `used in`, one entry
`file:line` per template, the first use in the file.

A row becomes `certain` only when a chain is proved by the text from a route to the call:

1. a route that is `certain` by `urlconf`'s rule leads to a view that renders a template by a string literal
   (`templaterenders`: `render`, `render_to_string`, `get_template` or `select_template` rendered, and the template responses), and the engine's search resolves that name to exactly one file (`templatesettings`);
2. the template, with the parents it extends and the templates it includes by a literal name, is read with no `{% extends %}`
   or `{% include %}` that names its template by anything but a literal, and its end tags pair up;
3. the use is in a place that runs on every render of that template (`templatetext`), after a `{% load %}` of its library in
   the file it is written in or in a block that renders in place of a parent's block, never in an `{% if %}`, a `{% for %}` or an
   unknown block tag;
4. the name resolves to exactly one registered function: one library of that name among the installed apps (or the engine's
   `libraries`), one registration of the name in it, and no other loaded library that may register the same name.

An inclusion tag (`@register.inclusion_tag("name.html")`) renders its template each time it runs, so a use of one that is certain
makes what runs on every render of that template certain by the same rule, when the tag's template name is a literal that the
search resolves to one file. The tags that template uses are followed the same way, and a template already being followed stops
the walk.

Each certain row also keeps the sha256 of every template file its proof read, and `None` for every place the search looked and
found no file, so `djangoregistered.registered_to` can check them when the row is read and report the row `likely` once any
of them has changed, since the row was written from the files as they were then.

A use that fails any of these leaves the row `likely`, with the templates that use it as the evidence. A registered tag or
filter that no template uses stays `likely`, and its `used in` is empty. When the settings do not settle where templates are, the
row keeps no reading at all (`used_in` is None) and `calls` says templates were not read.
"""
from __future__ import annotations

import ast
import hashlib
import os
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from contextcloud import sourcetext, templatetext, templatesettings, unwrap

KIND_OF_ROW = {"template_tag": "tag", "template_filter": "filter"}
DEPTH = 40


class Usage:
    def __init__(self, rows: List[dict], templates: templatesettings.Templates, outside: unwrap.Outside, apps: List[str],
                 apps_read: bool, root: str) -> None:
        self.templates, self.outside, self.apps, self.apps_read, self.root = templates, outside, apps, apps_read, root
        self.by_module: Dict[str, Dict[Tuple[str, str], List[dict]]] = {}
        self.library_modules: Dict[str, Set[str]] = {}
        for row in rows:
            if row["pattern"] is not None:
                self.by_module.setdefault(row["module"], {}).setdefault((KIND_OF_ROW[row["kind"]], row["pattern"]), []).append(row)
            if ".templatetags." in f".{row['module']}.":
                self.library_modules.setdefault(row["module"].rsplit(".", 1)[1], set()).add(row["module"])
        for name, module in templates.engine.libraries.items():
            self.library_modules[name] = {module}
        # The literal template an `inclusion_tag` row renders each time the tag runs (`djangoregistered` reads it from the decorator).
        self.renders: Dict[int, str] = {id(row): row["renders"] for row in rows if row.get("renders")}
        self.builtin_modules = [module for module in templates.engine.builtins if module in self.by_module]
        self._parsed: Dict[str, templatetext.Parsed] = {}
        self._deps: Optional[Set[str]] = None        # the files and search places the walk in progress has relied on
        self._walk_deps: Dict[str, Set[str]] = {}
        self._walks: Dict[Tuple[str, ...], Optional[List[Tuple[str, templatetext.Use]]]] = {}
        self._sure: Dict[str, bool] = {}
        self._foreign: Dict[Tuple[str, str], bool] = {}

    # -- reading a file -------------------------------------------------------------------------------------------------------

    def parsed(self, path: Path) -> Optional[templatetext.Parsed]:
        key = str(path)
        if self._deps is not None:
            self._deps.add(key)
        if key not in self._parsed:
            try:
                self._parsed[key] = templatetext.parse(sourcetext.text(path, "replace"))
            except OSError:
                return None
        return self._parsed[key]

    def relative(self, path) -> str:
        return os.path.relpath(str(path), self.root)

    def resolve(self, name: str) -> Optional[Path]:
        """The one file `name` means, noting every place the search looked so a file that appears there later shows."""
        if self._deps is not None:
            self._deps.update(str(place) for place in self.templates.probes(name))
        return self.templates.resolve(name)

    def proof_of(self, name: str) -> Tuple[Optional[List[Tuple[str, templatetext.Use]]], Set[str]]:
        """(what runs whenever the template `name` renders, every file and search place that answer relied on)."""
        self._deps = set()
        try:
            path = self.resolve(name)
            run = self.walk(path) if path is not None else None
            return run, self._deps
        finally:
            self._deps = None

    def digests(self, places: Set[str]) -> Dict[str, Optional[str]]:
        """{place relative to the workspace: sha256 of the file, or None where no file is}."""
        return {self.relative(place): digest(Path(place)) for place in sorted(places)}

    # -- what a use names -----------------------------------------------------------------------------------------------------

    def candidates(self, use: templatetext.Use) -> Tuple[List[dict], List[str]]:
        """(the rows a use may name, the libraries that contribute one). The libraries are the `{% load %}` entries before the use
        that have a registration of its name, so the certain check can ask whether each is the only one of its name."""
        rows: List[dict] = []
        libraries: List[str] = []
        for library, names in use.loaded:
            if names is not None and use.name not in names:
                continue
            for module in sorted(self.library_modules.get(library, ())):
                found = self.by_module.get(module, {}).get((use.kind, use.name), [])
                if found:
                    rows += found
                    libraries.append(library)
        for module in self.builtin_modules:
            rows += self.by_module[module].get((use.kind, use.name), [])
        return rows, libraries

    def sure_library(self, name: str) -> bool:
        """Whether the library name `name` can mean only the one module the rows came from: the engine's `libraries` names it, or
        exactly one installed app holds a `templatetags` module of that name."""
        if name not in self._sure:
            modules = self.library_modules.get(name, set())
            if name in self.templates.engine.libraries:
                self._sure[name] = True
            else:
                self._sure[name] = self.apps_read and len(modules) == 1 and self._installed_modules(name) == modules
        return self._sure[name]

    def _installed_modules(self, name: str) -> Set[str]:
        found: Set[str] = set()
        for entry in self.apps:
            parts = entry.split(".")
            for count in range(len(parts), 0, -1):
                module = ".".join(parts[:count]) + ".templatetags." + name
                if self.outside.exists(module):
                    found.add(module)
        return found

    def may_shadow(self, use: templatetext.Use, contributing: List[str]) -> bool:
        """Whether a library loaded before the use that is not one of ours may register the same name. A library this reader cannot
        find is taken to, since a later load of the same name replaces the earlier one."""
        for library, names in use.loaded:
            if library in contributing or library in self.library_modules or (names is not None and use.name not in names):
                continue
            if self._foreign_registers(library, use.name):
                return True
        return False

    def _foreign_registers(self, library: str, name: str) -> bool:
        key = (library, name)
        if key not in self._foreign:
            modules = {m for m in self._installed_modules(library)} | (
                {f"django.templatetags.{library}"} if self.outside.exists(f"django.templatetags.{library}") else set())
            found = True
            if modules:
                found = False
                for module in modules:
                    tree = self.outside.tree(module)
                    if tree is None or any(
                            (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name)
                            or (isinstance(node, ast.Constant) and node.value == name) for node in ast.walk(tree[0])):
                        found = True
            self._foreign[key] = found
        return self._foreign[key]

    # -- what runs on every render of a template -----------------------------------------------------------------------------

    def walk(self, path: Path, stack: Tuple[str, ...] = ()) -> Optional[List[Tuple[str, templatetext.Use]]]:
        """(the file, the use) of each use that runs whenever `path` renders, through the parents it extends and the templates
        it includes by a literal name; None when the text does not settle what renders. `stack` holds the templates being
        included, so an include that loops back reads as unsettled."""
        if str(path) in stack or len(stack) > DEPTH:
            return None
        if not stack and str(path) in self._walks:
            if self._deps is not None:
                self._deps.update(self._walk_deps[str(path)])
            return self._walks[str(path)]
        outer = self._deps
        if not stack:
            self._deps = set()
        try:
            return self._walk_fresh(path, stack)
        finally:
            if not stack:
                self._walk_deps[str(path)] = self._deps
                if outer is not None:
                    outer.update(self._deps)
                self._deps = outer

    def _walk_fresh(self, path: Path, stack: Tuple[str, ...]) -> Optional[List[Tuple[str, templatetext.Use]]]:
        chain: List[Tuple[Path, templatetext.Parsed]] = []
        current: Optional[Path] = path
        while current is not None:
            parsed = self.parsed(current)
            if parsed is None or parsed.broken or parsed.nonliteral or any(str(current) == str(seen) for seen, _p in chain):
                current = None
                chain = []
                break
            chain.append((current, parsed))
            if parsed.extends is None:
                break
            current = self.resolve(parsed.extends)
            if current is None:
                chain = []
        found: List[Tuple[str, templatetext.Use]] = []
        settled = bool(chain) and self._collect(chain[-1][1].certain_nodes, chain[-1][0], chain, found, (*stack, str(path)), 0)
        result = found if settled else None
        if not stack:
            self._walks[str(path)] = result
        return result

    def _collect(self, nodes: List[templatetext.Node], owner: Path, chain, found: list, stack: Tuple[str, ...], depth: int) -> bool:
        if depth > DEPTH:
            return False
        for node in nodes:
            if node.kind == "use":
                found.append((str(owner), node.use))
            elif node.kind == "include":
                target = self.resolve(node.name)
                if target is None:
                    continue                    # what it renders is not proved, so nothing from it is taken as run
                inner = self.walk(target, stack)
                if inner is None:
                    return False
                found += inner
            elif node.kind == "block":
                # Django renders the block of the template nearest the one asked for, a parent's only where no child has it.
                path, parsed = next(((p, q) for p, q in chain if node.name in q.blocks), (owner, None))
                children = parsed.blocks[node.name].children if parsed is not None else node.children
                if not self._collect(children, path, chain, found, stack, depth + 1):
                    return False
        return True


def digest(path: Path) -> Optional[str]:
    """sha256 of a file, None when it is not there or cannot be read."""
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _prove(usage: Usage, view: str, name: str, run: Optional[List[Tuple[str, templatetext.Use]]], relied: Set[str],
           chain: Tuple[str, ...], proofs: Dict[int, List[Tuple[str, str, str]]], depends: Dict[int, Set[str]]) -> None:
    """Mark certain each row that a use in `run` (what runs whenever the template `name` renders) names beyond doubt. A certain use
    of an inclusion tag runs the tag, which renders its template, so what runs whenever that template renders runs too, by the
    same proof and with the files it read added to what the rows depend on. `chain` holds the templates being followed, so a tag
    whose template uses the tag again ends there."""
    for owner_file, use in run or ():
        if use.in_argument:
            continue
        found, contributing = usage.candidates(use)
        if len({id(row) for row in found}) != 1 or not all(usage.sure_library(library) for library in contributing) \
                or usage.may_shadow(use, contributing):
            continue
        row = found[0]
        row["reached"] = "certain"
        depends.setdefault(id(row), set()).update(relied)
        proofs.setdefault(id(row), []).append((view, name, f"{usage.relative(owner_file)}:{use.line}"))
        inclusion = usage.renders.get(id(row))
        if inclusion is not None and inclusion not in chain:
            inner, inner_relied = usage.proof_of(inclusion)
            _prove(usage, view, name, inner, relied | inner_relied, (*chain, inclusion), proofs, depends)


def annotate(rows: List[dict], usage: Optional[Usage], routed: Dict[str, List[str]]) -> Dict[int, List[Tuple[str, str, str]]]:
    """Set `may_run` (the templates that use the function, as `file:line`) and `reached` on each tag and filter row. The answer
    is, for each row made certain by `id(row)`, the (view, template name, file:line of the use) that proved it, which no command
    reads and a check against a trace can."""
    proofs: Dict[int, List[Tuple[str, str, str]]] = {}
    if usage is None:
        for row in rows:
            row["may_run"] = None
        return proofs
    seen: Dict[int, Dict[str, str]] = {id(row): {} for row in rows}
    for path in usage.templates.workspace_files():
        parsed = usage.parsed(path)
        if parsed is None:
            continue
        for use in parsed.uses:
            for row in usage.candidates(use)[0]:
                seen[id(row)].setdefault(usage.relative(path), f"{usage.relative(path)}:{use.line}")
    for row in rows:
        row["may_run"] = {"used_in": list(seen[id(row)].values()), "depends": {}}
    depends: Dict[int, Set[str]] = {}
    for view, names in sorted(routed.items()):
        for name in names:
            run, relied = usage.proof_of(name)
            _prove(usage, view, name, run, relied, (name,), proofs, depends)
    for row in rows:
        if row["reached"] == "certain":
            row["may_run"]["depends"] = usage.digests(depends[id(row)])
    return proofs

