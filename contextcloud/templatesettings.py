"""Where Django looks for templates and which template libraries it knows, read from the settings text and never run.

A settings module's `TEMPLATES` names the engine's template directories (`DIRS`), whether each installed app's `templates`
folder is searched (`APP_DIRS`, or an `app_directories` loader in `OPTIONS["loaders"]`), the libraries a template can load by a
name of its own (`OPTIONS["libraries"]`, `{"name": "dotted.module"}`) and the modules whose tags and filters every template has
without a `{% load %}` (`OPTIONS["builtins"]`).

`read_engine` returns the engine only when the text settles all of it: `TEMPLATES` is bound once, by one plain assignment of a
literal list holding one entry, whose BACKEND is Django's, and every `DIRS` entry is a path the reader can compute from the
module's own location (`Path(__file__).resolve().parent.parent / "templates"`, `os.path.join(BASE_DIR, "templates")` and the
like) that lies inside the workspace or the environment's packages. Anything else, such as another engine beside it, a loader
Django does not ship, or a directory taken from the environment, gives None, because a template name could then resolve to a
file this reader cannot see.

`Templates` then answers `candidates(name)`, the files a template name may mean in Django's search order, and `resolve(name)`,
the one file when the text proves it: the engine and every installed app are read, and exactly one directory holds the name.
"""
from __future__ import annotations

import ast
import posixpath
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from contextcloud import settingsinherit

FILESYSTEM_LOADER = "django.template.loaders.filesystem.Loader"
APP_LOADER = "django.template.loaders.app_directories.Loader"
CACHED_LOADER = "django.template.loaders.cached.Loader"
TEMPLATE_SUFFIXES = (".html", ".txt")
PATH_CALLS = frozenset(("pathlib.Path", "pathlib.PurePath", "pathlib.PosixPath", "pathlib.PurePosixPath"))
PATH_FUNCTIONS = frozenset(("abspath", "realpath", "normpath", "dirname", "join", "expanduser"))


@dataclass
class Engine:
    directories: List[str]                          # absolute directories of DIRS, in order
    app_directories: bool
    order: Tuple[str, ...]                          # "directories" and "app_directories", in the order they are searched
    libraries: Dict[str, str]                       # OPTIONS["libraries"]
    builtins: List[str]                             # OPTIONS["builtins"]
    file: str = ""                                  # the settings file the engine is written in


# -- evaluating a path expression ------------------------------------------------------------------------------------------------

def _imports(tree: ast.Module) -> Dict[str, Optional[str]]:
    """{name: the dotted name it imports} for the imports anywhere outside a function, None for a name that is bound more than
    once to different things. A star import is not followed, since a settings module ends with one only to pull in local overrides
    and never to rebind `Path` or `os`."""
    found: Dict[str, Optional[str]] = {}

    def bind(name: str, dotted: str) -> None:
        found[name] = dotted if found.get(name, dotted) == dotted else None

    pending: List[ast.AST] = list(tree.body)
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(node, ast.Import):
            for alias in node.names:
                bind(alias.asname or alias.name.split(".")[0], alias.name if alias.asname else alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for alias in node.names:
                bind(alias.asname or alias.name, f"{node.module}.{alias.name}")
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in found:
                    found[target.id] = None
        pending.extend(ast.iter_child_nodes(node))
    return found


class _Paths:
    """The few path expressions a settings module uses for a directory, computed from the module's own file."""

    def __init__(self, tree: ast.Module, settings_file: str) -> None:
        self.settings_file = settings_file
        self.imports = _imports(tree)
        self.names: Dict[str, ast.expr] = {}
        for stmt in tree.body:
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
                self.names[stmt.targets[0].id] = stmt.value
            elif isinstance(stmt, ast.AugAssign) and isinstance(stmt.target, ast.Name):
                self.names.pop(stmt.target.id, None)        # a name changed afterwards is not read

    def evaluate(self, expr, depth: int = 0) -> Optional[str]:
        """The path (a `/` separated string) the expression computes, or None when it is anything else."""
        if depth > 20:
            return None
        if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
            return expr.value
        if isinstance(expr, ast.Name):
            if expr.id == "__file__":
                return self.settings_file
            return self.evaluate(self.names[expr.id], depth + 1) if expr.id in self.names else None
        if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Div):
            left, right = self.evaluate(expr.left, depth + 1), self.evaluate(expr.right, depth + 1)
            return None if left is None or right is None else _join(left, right)
        if isinstance(expr, ast.Attribute) and expr.attr == "parent":
            inner = self.evaluate(expr.value, depth + 1)
            return None if inner is None else posixpath.dirname(inner)
        if isinstance(expr, ast.Subscript) and isinstance(expr.value, ast.Attribute) and expr.value.attr == "parents" \
                and isinstance(expr.slice, ast.Constant) and isinstance(expr.slice.value, int) and expr.slice.value >= 0:
            inner = self.evaluate(expr.value.value, depth + 1)
            if inner is None:
                return None
            for _step in range(expr.slice.value + 1):
                inner = posixpath.dirname(inner)
            return inner
        if isinstance(expr, ast.Call):
            return self._call(expr, depth)
        return None

    def _call(self, call: ast.Call, depth: int) -> Optional[str]:
        if call.keywords:
            return None
        function = call.func
        if isinstance(function, ast.Attribute) and function.attr in ("resolve", "absolute") and not call.args:
            return self.evaluate(function.value, depth + 1)
        if isinstance(function, ast.Attribute) and function.attr == "joinpath":
            parts = [self.evaluate(function.value, depth + 1)] + [self.evaluate(argument, depth + 1) for argument in call.args]
            return None if any(part is None for part in parts) else _join(*parts)
        dotted = self._dotted(function)
        if dotted in PATH_CALLS or (isinstance(function, ast.Name) and function.id == "str" and len(call.args) == 1):
            parts = [self.evaluate(argument, depth + 1) for argument in call.args]
            return None if not parts or any(part is None for part in parts) else _join(*parts)
        if dotted is not None and dotted.split(".")[-1] in PATH_FUNCTIONS and dotted.rsplit(".", 1)[0] in ("os.path", "posixpath"):
            parts = [self.evaluate(argument, depth + 1) for argument in call.args]
            if not parts or any(part is None for part in parts):
                return None
            function_name = dotted.rsplit(".", 1)[1]
            if function_name == "join":
                return _join(*parts)
            if function_name == "dirname":
                return posixpath.dirname(parts[0]) if len(parts) == 1 else None
            if function_name == "expanduser":
                return None
            return parts[0] if len(parts) == 1 else None
        return None


    def _dotted(self, expr) -> Optional[str]:
        """The dotted name of a name or attribute chain through the module's imports (`os.path.join`, `Path`)."""
        parts: List[str] = []
        while isinstance(expr, ast.Attribute):
            parts.append(expr.attr)
            expr = expr.value
        if not isinstance(expr, ast.Name) or self.imports.get(expr.id) is None:
            return None
        return ".".join([self.imports[expr.id], *reversed(parts)])


def _join(*parts: str) -> str:
    return posixpath.normpath(posixpath.join(*parts))


def _inside(path: str, folders: List[str]) -> bool:
    return any(path == folder or path.startswith(folder.rstrip("/") + "/") for folder in folders)


# -- reading the engine ------------------------------------------------------------------------------------------------------------

def _text(node) -> Optional[str]:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _mentions(node, name: str) -> bool:
    return any(isinstance(inner, ast.Name) and inner.id == name for inner in ast.walk(node))


def _loaders(node) -> Optional[List[str]]:
    """The loader names of a literal `loaders` list, a cached loader's nested list flattened into its place; None otherwise."""
    if not isinstance(node, (ast.List, ast.Tuple)):
        return None
    found: List[str] = []
    for item in node.elts:
        text = _text(item)
        if text is not None:
            found.append(text)
        elif isinstance(item, (ast.List, ast.Tuple)) and len(item.elts) == 2 and _text(item.elts[0]) == CACHED_LOADER:
            inner = _loaders(item.elts[1])
            if inner is None:
                return None
            found += inner
        else:
            return None
    return [name for name in found if name != CACHED_LOADER]


def read_engine(tree: ast.Module, file: str, root: str, folders: List[str]) -> Optional[Engine]:
    """The engine `TEMPLATES` of this settings module settles, or None as the module docstring says."""
    statements = [stmt for stmt in tree.body if _mentions(stmt, "TEMPLATES")]
    if len(statements) != 1 or not isinstance(statements[0], ast.Assign) or len(statements[0].targets) != 1 \
            or not isinstance(statements[0].targets[0], ast.Name) or statements[0].targets[0].id != "TEMPLATES":
        return None
    if settingsinherit.merges_after(tree.body, tree.body.index(statements[0])):
        return None                 # a star import or a merge at run time after TEMPLATES may rebind it
    listing = statements[0].value
    if not isinstance(listing, (ast.List, ast.Tuple)) or len(listing.elts) != 1 or not isinstance(listing.elts[0], ast.Dict):
        return None
    entry = {_text(key): value for key, value in zip(listing.elts[0].keys, listing.elts[0].values)}
    backend = _text(entry.get("BACKEND"))
    if backend is None or not backend.endswith("django.DjangoTemplates") or None in entry:
        return None
    paths = _Paths(tree, posixpath.join(root, file))
    directories: List[str] = []
    given = entry.get("DIRS")
    if given is not None:
        if not isinstance(given, (ast.List, ast.Tuple)):
            return None
        for item in given.elts:
            found = paths.evaluate(item)
            if found is None or not posixpath.isabs(found) or not _inside(found, folders):
                return None
            directories.append(found)
    app_flag = entry.get("APP_DIRS")
    if app_flag is not None and not (isinstance(app_flag, ast.Constant) and isinstance(app_flag.value, bool)):
        return None
    options = entry.get("OPTIONS")
    if options is not None and not isinstance(options, ast.Dict):
        return None
    option = {_text(key): value for key, value in zip(options.keys, options.values)} if options is not None else {}
    if None in option:
        return None
    app_directories = bool(app_flag is not None and app_flag.value)
    order: Tuple[str, ...] = ("directories", "app_directories") if app_directories else ("directories",)
    if "loaders" in option:
        names = _loaders(option["loaders"])
        if names is None or any(name not in (FILESYSTEM_LOADER, APP_LOADER) for name in names):
            return None
        order = tuple("directories" if name == FILESYSTEM_LOADER else "app_directories" for name in names)
        app_directories = "app_directories" in order
    libraries: Dict[str, str] = {}
    if "libraries" in option:
        if not isinstance(option["libraries"], ast.Dict):
            return None
        for key, value in zip(option["libraries"].keys, option["libraries"].values):
            if _text(key) is None or _text(value) is None:
                return None
            libraries[_text(key)] = _text(value)
    builtins: List[str] = []
    if "builtins" in option:
        if not isinstance(option["builtins"], (ast.List, ast.Tuple)) or any(_text(item) is None for item in option["builtins"].elts):
            return None
        builtins = [_text(item) for item in option["builtins"].elts]
    return Engine(directories, app_directories, order, libraries, builtins, file)


# -- searching for a template name ---------------------------------------------------------------------------------------------------

def app_directory(folders: List[str], entry: str) -> Optional[Path]:
    """The package folder of an INSTALLED_APPS entry: the longest dotted prefix of it that is a folder in the workspace or the
    environment (an entry naming an AppConfig class stops at its package)."""
    parts = entry.split(".")
    for count in range(len(parts), 0, -1):
        for folder in folders:
            candidate = Path(folder, *parts[:count])
            if candidate.is_dir():
                return candidate
    return None


@dataclass
class Templates:
    """The template search of one engine over the installed apps."""
    engine: Engine
    app_folders: List[Path]                         # the `templates` folder of each installed app that has one, in order
    complete: bool                                  # every installed app was found, so no hidden folder can hold the name
    root: str
    _files: Dict[str, List[Path]] = field(default_factory=dict)

    def _folders(self) -> List[Path]:
        found: List[Path] = []
        for place in self.engine.order:
            found += [Path(d) for d in self.engine.directories] if place == "directories" else self.app_folders
        return found

    def probes(self, name: str) -> List[Path]:
        """Every place the search looks for `name`, in order, whether a file is there or not."""
        parts = posixpath.normpath(name).split("/") if name and not name.startswith("/") else []
        if parts and ".." not in parts and name == posixpath.normpath(name):
            return [Path(folder, *parts) for folder in self._folders()]
        return []

    def candidates(self, name: str) -> List[Path]:
        """The files `name` may mean, one per folder that holds it, in Django's search order."""
        if name not in self._files:
            self._files[name] = [place for place in self.probes(name) if place.is_file()]
        return self._files[name]

    def resolve(self, name: str) -> Optional[Path]:
        """The one file `name` means, when the text proves it: nothing about the search is unread and one folder holds it."""
        found = self.candidates(name)
        return found[0] if self.complete and len(found) == 1 else None

    def workspace_folders(self) -> List[str]:
        """The folders of the search that lie inside the workspace, relative to it, whether or not they hold a file yet."""
        found: List[str] = []
        for folder in self._folders():
            if _inside(str(folder), [self.root]):
                relative = posixpath.relpath(str(folder), self.root)
                if relative not in found and not relative.startswith(".."):
                    found.append(relative)
        return found

    def workspace_files(self) -> List[Path]:
        """The `.html` and `.txt` files under the folders inside the workspace, each once, in a fixed order."""
        seen: Dict[str, Path] = {}
        for folder in self._folders():
            if not _inside(str(folder), [self.root]) or not folder.is_dir():
                continue
            for path in sorted(folder.rglob("*")):
                if path.suffix in TEMPLATE_SUFFIXES and path.is_file():
                    seen.setdefault(str(path), path)
        return list(seen.values())


def build(engine: Engine, apps: List[str], apps_read: bool, folders: List[str], root: str) -> Templates:
    app_folders: List[Path] = []
    found_all = apps_read
    if engine.app_directories:
        for entry in apps:
            folder = app_directory(folders, entry)
            if folder is None:
                found_all = False
            elif Path(folder, "templates").is_dir():
                app_folders.append(Path(folder, "templates"))
    return Templates(engine, app_folders, found_all, root)
