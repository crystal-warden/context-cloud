"""The indexer: a file's text in, its facts out, written to the live index in one transaction.

The saved tier follows the files on disk. A changed or deleted file is re-indexed, and so is every
file whose facts depended on it (an edge into one of its modules, or an edge not yet resolved), so a
rename or a deletion leaves no stale relationship behind. The working tier holds an unsaved buffer:
its facts are computed from the buffer's text against the other files as they are on disk, and the
saved tier is not touched.
"""
from __future__ import annotations

import ast
import hashlib
import io
import itertools
import os
import re
import time
import tokenize
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional

import jedi
import parso

from contextcloud import astsyntax, classfacts, entrypoints, external, incremental, interface, links, loaded, receiverflow, workspace
from contextcloud import sourcetext
from contextcloud.edge_evidence import EvidencePass, configured
from contextcloud.relatedmanagers import STUB_ANSWERS
from contextcloud.semantic import Resolution, Resolver, forget_parses_between_resolutions
from contextcloud.store import Store, certify, changed_by_certification, home_module
from contextcloud import valueflow
from contextcloud.overrides import CLASS_HOLDERS as CLASS_HOLDER_NAMES
from contextcloud.syntax import FileSyntax, Parser
from contextcloud import pyparse

_TYPE_COMMENT = re.compile(r"#\s*type\s*:")
# What loads plugins from package metadata: a call resolved to one of these starts an entry point chain.
ENTRY_POINT_SOURCES = {"importlib.metadata.entry_points", "importlib_metadata.entry_points", "pkg_resources.iter_entry_points"}


def module_name(file: str) -> str:
    parts = Path(file).with_suffix("").parts
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _lambda_parameters(tree) -> set:
    """(line, column) of every lambda parameter in a file's tree, empty when it has none or Python cannot read it."""
    found = set()
    for node in ast.walk(tree) if tree is not None else ():
        if isinstance(node, ast.Lambda):
            for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs, node.args.vararg, node.args.kwarg):
                if arg is not None:
                    found.add((arg.lineno, arg.col_offset))
    return found


def absolute_module(written: Optional[str], file: str) -> Optional[str]:
    """A module or name as an import writes it, made absolute from the importing file: `.mod.f` in `pkg/sub.py` is
    `pkg.mod.f`, `..` in `pkg/a/__init__.py` is `pkg`. None when it climbs above the root."""
    if not written or not written.startswith("."):
        return written
    dots = len(written) - len(written.lstrip("."))
    module = module_name(file)
    package = module.split(".") if Path(file).name == "__init__.py" else module.split(".")[:-1]
    if dots - 1 > len(package):
        return None
    base = package[:len(package) - (dots - 1)]
    rest = written[dots:]
    return ".".join([*base, *([rest] if rest else [])]) or None


_STRING_STARTS, _STRING_ENDS = ("FSTRING_START", "TSTRING_START"), ("FSTRING_END", "TSTRING_END")


def code_shape(text: str) -> str:
    """A hash of a file's code as Python reads it: its tokens without their positions, comments or blank lines. Two
    texts with one shape mean the same to every file that imports them. A type comment (`# type: str`) is code to Jedi
    and is kept; a text the tokenizer cannot read is its own shape. The shape does not depend on the interpreter that
    reads it: tokens are named, not numbered (the numbers move between versions), and an f-string, which 3.12 splits
    into pieces and 3.11 reads as one string, is one string."""
    digest = hashlib.sha256()
    lines = None
    inside, begun = 0, None
    try:
        for token in tokenize.generate_tokens(io.StringIO(text).readline):
            name = tokenize.tok_name.get(token.type, str(token.type))
            if name in _STRING_STARTS:
                inside += 1
                if inside == 1:
                    begun = token.start
                continue
            if name in _STRING_ENDS:
                inside -= 1
                if inside == 0:
                    lines = lines or io.StringIO(text).readlines()
                    (r1, c1), (r2, c2) = begun, token.end
                    piece = lines[r1 - 1][c1:c2] if r1 == r2 else (
                        lines[r1 - 1][c1:] + "".join(lines[r1:r2 - 1]) + lines[r2 - 1][:c2])
                    digest.update(f"STRING\x00{piece}\x01".encode())
                continue
            if inside:
                continue
            if token.type == tokenize.NL or (token.type == tokenize.COMMENT and not _TYPE_COMMENT.match(token.string)):
                continue
            digest.update(f"{name}\x00{token.string}\x01".encode())
    except (tokenize.TokenError, SyntaxError, ValueError):
        return "text:" + hashlib.sha256(text.encode()).hexdigest()
    return digest.hexdigest()


def _ast_or_none(text: str):
    try:
        return pyparse.parse(text)
    except (SyntaxError, ValueError):
        return None


def _own_returns(fn) -> List:
    """The `return` statements of a function, not of the functions inside it."""
    found, todo = [], list(fn.body)
    while todo:
        node = todo.pop()
        if isinstance(node, ast.Return) and node.value is not None:
            found.append(node)
        elif not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            todo.extend(ast.iter_child_nodes(node))
    return found


def _dotted_name(node) -> Optional[str]:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        inner = _dotted_name(node.value)
        return f"{inner}.{node.attr}" if inner else None
    return None


PASSING = {"functools.wraps", "wraps", "functools.update_wrapper", "update_wrapper", "isinstance", "issubclass", "hasattr",
           "getattr", "callable", "inspect.iscoroutinefunction", "asyncio.iscoroutinefunction", "inspect.isclass",
           "inspect.isfunction", "inspect.signature"}


def _passes_through(fn) -> bool:
    """Whether a function, used as a decorator, hands back the function it is given or a wrapper that calls it with the
    wrapper's own arguments, and does nothing else with it (no registry, no other call): then the decorated method is
    still called with the object it was looked up on, as `overridable` assumes (overrides.py)."""
    params = fn.args.posonlyargs + fn.args.args
    if not params:
        return False
    given = params[0].arg
    nested = {n.name for n in ast.walk(fn) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n is not fn}
    ok = True

    def own(f) -> set:
        a = f.args
        names = {x.arg for x in a.posonlyargs + a.args + a.kwonlyargs}
        return names | {x.arg for x in (a.vararg, a.kwarg) if x is not None}

    def visit(node, parent, inner) -> None:
        nonlocal ok
        if not ok:
            return
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)) and node is not fn:
            inner = node
        if isinstance(node, ast.Name) and node.id == given:
            if isinstance(node.ctx, ast.Store):
                ok = isinstance(parent, ast.Assign) and isinstance(parent.value, ast.Name) and parent.value.id in nested
            elif isinstance(parent, ast.Return) or (isinstance(parent, ast.Attribute) and parent.value is node):
                pass
            elif isinstance(parent, ast.Call) and parent.func is node:
                mine = own(inner) - {given}
                ok = inner is not fn and all(
                    (isinstance(a, ast.Starred) and isinstance(a.value, ast.Name) and a.value.id in mine)
                    or (isinstance(a, ast.Name) and a.id in mine) for a in parent.args) and all(
                    isinstance(k.value, ast.Name) and k.value.id in mine for k in parent.keywords)
            elif isinstance(parent, ast.Call) and _dotted_name(parent.func) in PASSING:
                pass
            else:
                ok = False
        for child in ast.iter_child_nodes(node):
            visit(child, node, inner)

    for statement in fn.body:
        visit(statement, fn, fn)
    for deco in fn.decorator_list:
        visit(deco, fn, fn)
    return ok


def _class_reads(tree, module: str) -> List[Dict]:
    """`Square.report` read in the file (`Square.report(circle)`, `Circle.lent = Square.lent`, `map(Square.area, shapes)`):
    a method read through a class rather than an instance, whose first parameter is then whatever the caller passes, so
    `overridable` does not narrow the calls through `self` in it to the classes below its own (overrides.py). Recorded as
    `flows` rows `class_read` (the name read through, the attribute) at the first site of each pair, by syntax only: the
    name is read as written (and as imported, for `from shapes import Square as Sq`), a class or a class held in `cls`,
    and certification matches it to the repository's classes.
    `self.x` is read through an instance and left out, and so are names bound only by a function, an assignment, a
    parameter or a plain `import`, which hold an instance, a function or a module (a class held in one is not followed).

    With them, every base of every class as written, a row `class_base` (the class, the base): a dotted name as written
    (`unittest.TestCase`, at its last name, where the `inherits` edge is), a subscripted one with `[]` (`Generic[T]`),
    and `?` for any other expression (`make_base()`, `namedtuple(...)`), which may make the class a subclass of any
    class. Certification reads the names as the repository binds them where Jedi did not follow a base, or where the name
    is bound more than once.

    And each function (and each name a lambda is assigned to), a row `return_shape` per value it returns or yields that is
    not a constant (the function, the value as `call:Name` or `?`, or `none` when there is no such value) at its line, for the rule that asks whether Jedi followed every
    value a call's receiver can come from."""
    if tree is None:
        return []
    opaque: List[Dict] = []

    def scopes(node, scope: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                qual = f"{scope}.{child.name}"
                if isinstance(child, ast.ClassDef):
                    for base in child.bases:
                        head = base.value if isinstance(base, ast.Subscript) else base
                        if isinstance(head, (ast.Name, ast.Attribute)) and _dotted_name(head):
                            text = _dotted_name(head) + ("[]" if head is not base else "")
                            line, col = ((head.end_lineno, head.end_col_offset - len(head.attr))
                                         if isinstance(head, ast.Attribute) else (head.lineno, head.col_offset))
                        else:
                            text, line, col = "?", base.lineno, base.col_offset
                        opaque.append({"kind": "flows", "line": line, "col": col, "subject": None,
                                       "binding": "class_base", "name": qual, "target": text})
                else:
                    # how the function hands back what it decorates: `passes` when it is a pass-through decorator, and
                    # what it returns (a function defined in it, a name, a call), for decorator factories
                    if _passes_through(child):
                        opaque.append({"kind": "flows", "line": child.lineno, "col": child.col_offset, "subject": None,
                                       "binding": "decorator_shape", "name": qual, "target": "passes"})
                    inside = {n.name for n in child.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
                    for node in _own_returns(child):
                        value = node.value
                        if isinstance(value, ast.Name):
                            text = f"def:{qual}.{value.id}" if value.id in inside else f"name:{value.id}"
                        elif isinstance(value, ast.Call) and _dotted_name(value.func):
                            text = f"call:{_dotted_name(value.func)}"
                        else:
                            text = "?"
                        opaque.append({"kind": "flows", "line": node.lineno, "col": node.col_offset, "subject": None,
                                       "binding": "decorator_returns", "name": qual, "target": text})
                    # the values it returns, when more than one is not a constant, for the rule that asks whether Jedi
                    # followed all of them (receiverflow.return_alternatives, store._Rules.through_unproved_receiver)
                    for line, text in receiverflow.return_alternatives(child):
                        opaque.append({"kind": "flows", "line": line, "col": 0, "subject": None,
                                       "binding": "return_shape", "name": qual, "target": text})
                scopes(child, qual)
            else:
                if (isinstance(child, ast.Assign) and isinstance(child.value, ast.Lambda) and len(child.targets) == 1
                        and isinstance(child.targets[0], ast.Name)):
                    # `pick = lambda c: A() if c else make()`: the lambda's values, as a function's `return_shape`
                    for line, text in receiverflow.lambda_alternatives(child.value):
                        opaque.append({"kind": "flows", "line": line, "col": 0, "subject": None,
                                       "binding": "return_shape", "name": f"{scope}.{child.targets[0].id}", "target": text})
                scopes(child, scope)

    scopes(tree, module)
    classes, functions, modules, others = set(), set(), set(), set()
    renamed: Dict[str, set] = {}      # `from shapes import Square as Sq`: Sq is read as Square
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            classes.add(node.name)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            functions.add(node.name)
            for arg in node.args.posonlyargs + node.args.args + node.args.kwonlyargs:
                others.add(arg.arg)
            for arg in (node.args.vararg, node.args.kwarg):
                if arg is not None:
                    others.add(arg.arg)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                modules.add(alias.asname or alias.name.split(".", 1)[0])
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                classes.add(alias.asname or alias.name)       # may be a class
                if alias.asname:
                    renamed.setdefault(alias.asname, set()).add(alias.name)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            others.add(node.id)
        elif isinstance(node, ast.Lambda):
            for arg in node.args.posonlyargs + node.args.args + node.args.kwonlyargs:
                others.add(arg.arg)
    not_a_class = (functions | modules | others) - classes
    first: Dict[tuple, tuple] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Attribute) or not isinstance(node.ctx, ast.Load):
            continue
        base = node.value
        if isinstance(base, ast.Name):
            name = base.id
            if name == "self" or (name in not_a_class and name not in CLASS_HOLDER_NAMES):
                continue
        elif isinstance(base, ast.Attribute):
            name = base.attr                  # `shapes.Square.report`, `self.__class__.report`
        else:
            continue
        for read in {name} | renamed.get(name, set()):
            key = (read, node.attr)
            if key not in first or (node.lineno, node.col_offset) < first[key]:
                first[key] = (node.lineno, node.col_offset)
    return opaque + classfacts.rows(tree, module) + [
        {"kind": "flows", "line": line, "col": col, "subject": None, "binding": "class_read", "name": name,
         "target": attribute} for (name, attribute), (line, col) in sorted(first.items())]


def _attribute_at(tree, line: int, col: int):
    """The `x.m` attribute node whose `m` starts at (line, col). Jedi counts characters and ast bytes, so the caller asks
    only for a line that is all ASCII."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.end_lineno == line and node.end_col_offset - len(node.attr) == col:
            return node
    return None


def _assigned_call(tree, line: int, col: int):
    """The call a plain `name = f(...)` assigns, when the name defined at (line, col) is its only target."""
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.lineno == line and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if len(targets) == 1 and isinstance(targets[0], ast.Name) and targets[0].col_offset == col:
                return node.value
    return None


def _forget_cached_parses(within: Iterable = ()) -> None:
    """Jedi and parso cache parsed modules by path and modification time. Two saves inside one clock
    tick would otherwise be read as one, and a dependent would be resolved against the old file.

    With `within` (the workspace and the dependency folders an indexer was given), only the parses of files under those
    folders are forgotten, and the rest (the standard library, typeshed's stubs, installed packages) is kept for the next
    sync, which saves every process that resolves after a save from parsing them again. That is right only while
    the environment is unchanged: an installer can keep a file's old modification time, so a sync that sees the
    environment change (against the index's record, or against what this process last read, `_note_environment`)
    forgets everything.

    It runs only between resolutions: while a resolver is alive on another thread (the live proxy's
    resolution thread beside a save, or any caller resolving on threads), Jedi may still look a module up in parso's cache,
    and one forgotten under it fails with `KeyError`. So the forgetting waits for those resolvers, or is deferred until the
    last is released (`semantic.forget_parses_between_resolutions`)."""
    folders = tuple(within)
    forget_parses_between_resolutions(lambda: _forget_now(folders))


def _forget_now(within: tuple) -> None:
    time_caches = getattr(jedi.cache, "_time_caches", None)
    prefixes = tuple(os.path.join(os.fspath(folder), "") for folder in within)
    if not prefixes or time_caches is None:
        jedi.cache.clear_time_caches(delete_all=True)
        parso.cache.parser_cache.clear()
        return
    for cache in time_caches.values():
        cache.clear()
    for items in parso.cache.parser_cache.values():
        for path in [path for path in items if path is None or os.fspath(path).startswith(prefixes)]:
            del items[path]


_syncs = itertools.count(1)      # each sync_saved's generation, for the workers' caches (resolvepool)
_last_full = [0]                 # the generation that last forgot every cached parse (the environment changed)
_seen_environment: List = [None, False]   # the environment this process last read, and whether it has moved since


def _note_environment(env: external.Environment) -> None:
    """Remember what this process has read the environment to be, and whether that changed: what was parsed before
    may have been an older version of a package (resolvepool, `_forget_cached_parses`)."""
    seen = (env.python_version, tuple(env.site_dirs), tuple(env.stdlib_dirs),
            tuple(sorted((d.key, d.version, d.location) for d in env.dists.values())))
    if _seen_environment[0] is not None and _seen_environment[0] != seen:
        _seen_environment[1] = True
    _seen_environment[0] = seen


def default_workers() -> int:
    """The worker processes a sync may resolve files in: `CONTEXTCLOUD_WORKERS` (a number, or `auto` for the machine's
    size), else none here; when the variable is unset a sync of many files starts a pool of its own accord
    (`Indexer._submit`, `resolvepool.AUTO_POOL_FILES`), which a set variable, 0 included, never allows."""
    value = os.environ.get("CONTEXTCLOUD_WORKERS", "0").strip().lower()
    if value == "auto":
        from contextcloud.resolvepool import auto_workers
        return auto_workers()
    try:
        return max(0, int(value))
    except ValueError:
        return 0


class Indexer:
    def __init__(self, root: Path, store: Store, parser: Optional[Parser] = None, sys_path: tuple = (),
                 environment_path: Optional[str] = None, max_file_bytes: Optional[int] = workspace.MAX_FILE_BYTES,
                 workers: Optional[int] = None, evidence: Optional[Iterable] = None,
                 link_resolvers: Optional[Iterable[str]] = None) -> None:
        self.root = root.resolve()
        self.store = store
        if store is not None:     # a resolver worker holds none
            store.set_meta(root=str(self.root))     # where `unwrap` reads the workspace's modules for what the call graph lacks
        self.parser = parser or Parser()
        self.sys_path = tuple(sys_path)     # dependency directories Jedi resolves into; never indexed
        self.environment_path = environment_path
        self.max_file_bytes = max_file_bytes   # None: no cap (a dependency's code staged for reachability)
        self._placed: Dict[str, bool] = {}       # a definition's file, and whether it is in the workspace (`_in_workspace`)
        self._described: Optional[Dict] = None  # the search path, asked of Jedi once (external.discover)
        self.env: Optional[external.Environment] = None
        # Worker processes for the files a sync reads again (resolvepool); 0 or 1 resolves them here, in order.
        self.workers = default_workers() if workers is None else workers
        # Neither the caller nor CONTEXTCLOUD_WORKERS chose: a sync that resolves many files may use a pool sized to the
        # machine (resolvepool.auto_workers); an explicit choice, 0 included, is never overridden.
        self.auto_pool = workers is None and "CONTEXTCLOUD_WORKERS" not in os.environ
        # Other engines asked after Context Cloud resolves a file (edge_evidence.py): `evidence` (engine names, or engine
        # objects for tests), else `CONTEXTCLOUD_EVIDENCE`; none by default. Their answers never change a certainty.
        self.evidence = EvidencePass(self.root, configured() if evidence is None else evidence)
        # The working tier's value flow is derived after a buffer's resolution: here, inline, unless the caller
        # (the proxy's worker) derives it later as a job of its own, so a resolution waits for nothing more than before.
        self.defer_working_flow = False
        # Link resolvers (links.py), named `package.module:function`: `link_resolvers`, else `CONTEXTCLOUD_LINKS`, else none.
        # Kept as names because the worker processes load them by name.
        self.link_resolver_names = tuple(links.configured_names() if link_resolvers is None else link_resolvers)
        self._link_resolvers: Optional[list] = None

    def declare_environment(self) -> None:
        """Python reads files as the project's environment does, not as the interpreter running Context Cloud does
        (pyparse), and the environment is asked once."""
        if self._described is None:
            self._described = external.discover(self.root, self.environment_path, self.sys_path)
        pyparse.declare(self._described.get("python_version"))

    def environment(self) -> external.Environment:
        """The installed distributions as they are now, read again from their metadata (the search path is asked once)."""
        self.declare_environment()
        self.env = external.Environment.from_description(self._described, self.root)
        _note_environment(self.env)
        return self.env

    # -- module bookkeeping
    def _modules(self, tier: str) -> List[str]:
        files = set(self.store.files("saved")) | set(self.store.files(tier))
        return sorted({module_name(file) for file in files} | {module_name(f) for f in self._disk_files()})

    def _disk_files(self) -> List[str]:
        """The workspace's own Python files (workspace.python_files): no link, nothing outside the root or ignored."""
        return workspace.python_files(self.root, max_bytes=self.max_file_bytes)[0]

    def _read(self, file: str) -> Optional[str]:
        """A file's text, or None when the map does not read it (gone, a link, outside the root, over the size cap). A
        file the command overlays reads as the proposed text (sourcetext.py), which its caller has already confined."""
        proposed = sourcetext.held(self.root / file)
        if proposed is not None:
            return proposed
        try:
            return workspace.read(self.root, file, self.max_file_bytes)
        except (workspace.Refused, OSError):
            return None

    def _own_module(self, target: Optional[str], modules: List[str]) -> Optional[str]:
        # The longest module that is the target or that the target lies inside, looked up by the target's dotted
        # prefixes in the modules as a set (store.home_module) rather than by testing every module for every edge.
        return home_module(self._module_set(modules), target, itself=True) if target else None

    def _module_set(self, modules: List[str]) -> frozenset:
        """`modules` as a set, kept for the list it was made from: every edge of a file is asked against one list."""
        held = getattr(self, "_module_set_of", None)
        if held is None or held[0] is not modules or held[1] != len(modules):
            held = self._module_set_of = (modules, len(modules), frozenset(modules))
        return held[2]

    def _target_module(self, target: Optional[str], modules: List[str]) -> Optional[str]:
        if not target:
            return None
        return self._own_module(target, modules) or target.split(".", 1)[0]

    def _credited(self, resolution: Resolution, modules: List[str]) -> Optional[str]:
        """The workspace module a resolved target is credited to: the one its dotted name falls in (`_own_module`), and
        only when the definition Jedi returned is in the workspace. Jedi searches the workspace after the environment's
        path, so in a workspace with its own `queue.py`, `queue.Queue` is the standard library's, read from its file:
        named by its dotted prefix alone it would be credited to the workspace's `queue`, which defines no `Queue` (the
        scaling test's first bug). A target Jedi found outside the workspace is outside, as `Environment.place` says
        where; whether the workspace's module replaces it when the program runs is certification's question (`shadowed`)."""
        module = self._own_module(resolution.target, modules)
        if module is None or resolution.resolution != "semantic" or self._in_workspace(resolution.module_path):
            return module     # a candidate (a gate's link, a heuristic answer) names its module as it is written
        return None

    def _in_workspace(self, module_path: Optional[str]) -> bool:
        """Whether a definition's file is in the workspace (under the root, not in a dependency folder given to the
        indexer). A definition with no file (compiled into the interpreter) is not."""
        if not module_path:
            return False
        known = self._placed.get(module_path)
        if known is None:
            path = Path(module_path).resolve()
            known = (path.is_relative_to(self.root) and not any(path.is_relative_to(Path(d).resolve()) for d in self.sys_path)
                     and not external.in_package_folder(str(path), str(self.root)))     # a venv inside the project is not its code
            self._placed[module_path] = known
        return known

    # -- one file
    def facts(self, file: str, text: str, tier: str) -> tuple:
        """(module, error_nodes, symbols, edges), and the sites Jedi raised on."""
        module, error_nodes, symbols, edges, _reaches, resolver_errors = self.facts_and_reaches(file, text, tier)
        return module, error_nodes, symbols, edges, resolver_errors

    def facts_and_reaches(self, file: str, text: str, tier: str, modules: Optional[List[str]] = None) -> tuple:
        """A file's facts, the workspace modules Jedi read to find them (`reaches`), and the number of sites Jedi raised on
        (each answered `unknown`, the file then recorded as not read in full). The modules are the ones it imports, and the
        ones those lead to wherever inference went through them (what `util.use()` returns is what `core.helper`
        returns, so a file calling `use` reaches `core`). A change to any module a file reaches may change its facts;
        a module it does not reach was never consulted."""
        module = module_name(file)
        self.declare_environment()
        syntax: FileSyntax = self.parser.analyze(text, module)
        if syntax.error_nodes:
            # parso stops at syntax it does not know (`match`, `except*`, `type X = ...`); Python's own parser reads the
            # file instead. When it cannot either, parso's partial reading stands and the file is marked unread in part.
            syntax = astsyntax.analyze(text, module) or syntax
        resolver = Resolver(self.root, self.root / file, text, self.sys_path, self.environment_path)
        # The workspace's modules: the caller may give them when it resolves many files against one state of the disk.
        modules = self._modules(tier) if modules is None else modules
        env = self.env or self.environment()

        def edge(kind, line, col, resolution: Resolution, subject=None, name=None, binding=None) -> Dict:
            credited = self._credited(resolution, modules)
            record = {"kind": kind, "line": line, "col": col, "subject": subject, "name": name, "binding": binding,
                      "target": resolution.target,
                      "target_module": credited or (resolution.target or "").split(".", 1)[0] or None,
                      "resolution": resolution.resolution, "candidates": resolution.candidates}
            # A binding that leaves the workspace keeps its target and says where it landed.
            if resolution.resolution == "semantic" and resolution.target and not credited:
                place = env.place(resolution.module_path, resolution.target)
                if place:
                    record.update(zip(("outside", "dist", "dist_version", "dist_hash"), place))
            return record

        symbols = [(d.symbol, d.symbol_kind, d.line, d.col) for d in syntax.definitions]
        edges: List[Dict] = []
        tree, text_lines = None, []   # Python's own tree of the text, read when a call's receiver needs it
        receivers = []                # calls into the repository through a plain name, whose class is asked for last
        lambda_params = None          # where the file's lambdas' parameters are, read when a call goes through one
        for site in syntax.imports:
            edges.append(edge("imports", site.line, site.col, resolver.binding(site.line, site.col), name=site.local_name))
        def call_record(resolver, call, resolution) -> Dict:
            nonlocal tree, text_lines, lambda_params
            # A call resolved outside the code base (builtins, the standard library) is kept, marked by
            # its module. What certification needs: the binding a bare name callee goes through, and
            # whether the receiver of `x.m()` is a parameter, whose runtime class the caller decides.
            via, via_binding, variable = None, None, None
            if call.name_col is not None:
                via_binding, kind = resolver.binding_kind(call.line, call.name_col)
                via = "name"
                if kind == "param" and via_binding:
                    # Jedi names a lambda's parameter after the function around the lambda (`make.fn` for `lambda fn=fn:
                    # fn()`), the name of that function's own variable; it is marked as a lambda's, for the `parameter` rule
                    if tree is None:
                        tree, text_lines = _ast_or_none(text), text.splitlines()
                    if lambda_params is None:
                        lambda_params = _lambda_parameters(tree)
                    names = resolver.goto(call.line, call.name_col, follow_imports=True)
                    if len(names) == 1 and (names[0].line, names[0].column) in lambda_params:
                        owner, _, short = via_binding.rpartition(".")
                        via_binding = f"{owner}.<lambda>.{short}"
            elif call.receiver_col is not None:
                bound, kind = resolver.binding_kind(call.receiver_line or call.line, call.receiver_col)
                if kind == "param":
                    via, via_binding = "param", bound
                elif kind == "module" and bound in modules:
                    via, via_binding = "module", bound      # `orders.charge()` reads the module's name `charge`
                elif kind == "statement" and bound and bound.rpartition(".")[0] in modules:
                    variable = bound                        # `logger.info()` reads an attribute of a module's variable
            elif call.receiver_callee is not None:
                # `Ledger().handler()`: the receiver is made by calling the name `Ledger`, whose bindings certification reads
                via, via_binding = "receiver_call", call.receiver_callee
            record = edge("calls", call.line, call.col, resolution, subject=call.caller, name=call.callee_text)
            record.update(via=via, via_binding=via_binding)
            if variable:
                record["binding"] = variable                # what an attribute written to the variable would patch
            if (call.receiver_col is not None and resolution.resolution == "semantic"
                    and self._credited(resolution, modules)):
                receivers.append((record, call.receiver_line or call.line, call.receiver_col))
            if record.get("outside") in ("package", "stdlib") and call.col is not None and call.receiver_at is not None:
                # every class Jedi infers for the receiver (the name that ends it: `x`, `tool` in `self.tool`, `C` in
                # `C()`), which `overridable` reads to see which classes of the environment can be below it
                at_end = resolver.receiver_types(*call.receiver_at)
                if at_end:
                    record["receiver_class"] = at_end
            if call.col is not None and call.owner_at is not None and ".objects." not in call.callee_text and (
                    resolution.resolution == "unknown" or (resolution.target or "").startswith(STUB_ANSWERS)):
                # `topic.entry_set.order_by()`: Jedi has no type for `entry_set`, or types it as a class only its plugin's
                # stub has. The class of `topic` is what says whether `entry_set` is a related manager (`unwrap`).
                held = resolver.receiver_types(*call.owner_at)
                if held:
                    record["owner_class"] = held
            if record.get("outside") == "package" and call.col is not None:
                # The declared type of the receiver decides the next hop: `Optional[Response]` holds one of two classes,
                # and what `anything()` returns, declared as Any, holds no declared class at all.
                if call.receiver_col is not None:
                    kinds = resolver.receiver_types(call.receiver_line or call.line, call.receiver_col)
                    if len(kinds) > 1:
                        record["receiver_types"] = kinds
            if record.get("outside") == "package" and call.col is not None:
                if tree is None:
                    tree, text_lines = _ast_or_none(text), text.splitlines()
                if text_lines[call.line - 1:call.line] and text_lines[call.line - 1].isascii():
                    record["receiver_from"] = self._receiver_from(tree, resolver, call.line, call.col, modules)
            return record

        empty = []                    # calls Jedi gave no answer at all, asked again below
        for call in syntax.calls:
            resolution = resolver.value(call.line, call.col) if call.col is not None else Resolution(None, "unknown", [])
            edges.append(call_record(resolver, call, resolution))
            if call.col is not None and resolution.resolution == "unknown" and not resolution.candidates:
                empty.append((len(edges) - 1, call))
        # A call Jedi gave no answer for, in the file's one Jedi, is asked again of a Jedi of its own after the others: Jedi's
        # recursion guard keeps an empty answer for a name it met while inferring something else (a module function
        # called in a recursive function came back empty after the file's earlier calls, and right when asked first),
        # so an empty answer may be the guard's and not Jedi's. Only empty answers are asked again, after the call loop,
        # so no answer the first Jedi gives changes; what the second gives goes through certification as any answer does.
        retry = Resolver(self.root, self.root / file, text, self.sys_path, self.environment_path) if empty else None
        # Taken only when Jedi's second answer names functions, not classes: on the standard library the second Jedi
        # answered `self.cls(...)` and `self.type2test(...)` with the base class's class attribute (108 calls the oracle
        # saw run a subclass's class instead), a rebinding in subclass bodies certification does not read for classes.
        for at, call in empty:
            again = retry.value(call.line, call.col)
            if (again.resolution != "unknown" or again.candidates) and not retry.names_a_class(call.line, call.col):
                edges[at] = call_record(retry, call, again)
        self._plugin_edges(text, edges, env)
        link_reads = self._link_edges(file, text, module, modules, edge, edges)
        for site in syntax.decorators:
            # The function the decorator evaluates to, through imports, aliases and assignments
            # (`auth_required = requires_auth`): what requirements check for. A name that does not resolve
            # to one function is left unresolved, never guessed.
            edges.append(edge("decorated_by", site.line, site.col, resolver.value(site.line, site.col), subject=site.symbol))
        for base in syntax.bases:
            edges.append(edge("inherits", base.line, base.col, resolver.binding(base.line, base.col), subject=base.cls))
        for read in syntax.reads:
            edges.append(edge("references", read.line, read.col, resolver.binding(read.line, read.col), name=read.name))
        for write in syntax.writes:
            if write.binding_target is not None:
                bound = write.binding_target          # a patch by string names the object as text
                object_type = Resolution(None, "unknown", [])
            elif write.binding_col is None:
                bound = None
                object_type = Resolution(None, "unknown", [])
            elif write.binding_dotted:
                # `orders.Ledger.apply = ...` writes through the module or class its last name is; through anything else
                # (`self.client.timeout = ...`) the write is kept as it was, written through no binding
                bound, kind = resolver.binding_kind(write.line, write.binding_col)
                if kind not in ("module", "class"):
                    edges.append(edge("writes_attribute", write.line, None, Resolution(None, "unknown", []),
                                      subject=write.function, name=write.attribute, binding=None))
                    continue
                object_type = resolver.instance_type(write.line, write.binding_col)
            else:
                bound = resolver.binding(write.line, write.binding_col).target
                object_type = resolver.instance_type(write.line, write.binding_col)
            edges.append(edge("writes_attribute", write.line, write.binding_col, object_type,
                              subject=write.function, name=write.attribute, binding=bound))
        # Where values come from, for the `loaded` rule (store.certify), written to their own table, not as edges. Last,
        # so the names it asks Jedi for cannot change any answer above through Jedi's caches.
        edges += loaded.flow_edges(text, resolver, tree, edges, symbols, module)
        # The methods read through a class by name, for `overridable` (store.certify, overrides.py).
        edges += _class_reads(tree if tree is not None else _ast_or_none(text), module)
        # What each import binds, for certification (store.certify, `rebound`): an import binds its name as a definition
        # does. Recorded with the flows, as where names come from: the name bound (`import`, scope.name) and what it binds as
        # written, made absolute; a star import binds the exporting module's names (its `__all__`, else those without a
        # leading underscore), which certification reads across the repository.
        for site in syntax.imports:
            if site.scope and site.source:
                edges.append({"kind": "flows", "line": site.line, "col": site.col, "subject": f"{site.scope}.{site.local_name}",
                              "binding": "import", "name": "source", "target": absolute_module(site.source, file) or "?"})
        for star in syntax.stars:
            source = absolute_module(star.module, file)
            if source:
                edges.append({"kind": "flows", "line": star.line, "col": star.col, "subject": star.scope, "binding": "star",
                              "name": "module" if source in modules else "outside", "target": source})
        if syntax.exports is not None:
            for name in ["", *syntax.exports]:
                edges.append({"kind": "flows", "line": None, "col": None, "subject": module, "binding": "exports",
                              "name": "name" if name else ("open" if syntax.exports_open else "declared"), "target": name})
        # The repository class the receiver of `obj.handler()` holds, when Jedi knows it: certification checks whether that
        # class's attribute is assigned through an instance elsewhere (`obj.handler = refund`). Jedi's answers depend on
        # what it inferred before (its caches keep what a recursive inference found): asked in the call loop, a receiver
        # turned two later calls of a PrismPath file unknown, and asked after the other answers, `self` came back empty
        # in whole files. So the receivers are asked of a Jedi of their own, after everything else.
        held_resolver = Resolver(self.root, self.root / file, text, self.sys_path, self.environment_path) if receivers else None
        for record, line, col in receivers:
            held = held_resolver.instance_type(line, col)
            if held.resolution == "semantic" and self._credited(held, modules):
                record["receiver_types"] = [held.target]
        if held_resolver is not None:
            resolver.failures += held_resolver.failures
            resolver.failure = resolver.failure or held_resolver.failure
        known = set(modules)
        reached = resolver.reached_modules()
        if reached is not None and retry is not None:
            again_reached = retry.reached_modules()
            reached = None if again_reached is None else reached | again_reached
        reaches = {name for name in (known if reached is None else reached) if name in known and name != module}
        # The installed packages Jedi read for this file, by their top-level module: an upgrade of one re-reads the file.
        for name in reached or ():
            top = name.split(".", 1)[0]
            if name not in known and top not in known and env.dist_of_top(top) is not None:
                reaches.add(top)
        # A file another file's links were read from: this file is read again when that one changes.
        reaches.update(name for name in map(module_name, link_reads) if name in known and name != module)
        # The sites Jedi raised on: each was answered `unknown`, and the file is recorded as not read in
        # full, so it does not pass for a file whose calls are all unknown.
        return module, syntax.error_nodes, symbols, edges, sorted(reaches), resolver.failures

    def _receiver_from(self, tree, resolver: Resolver, line: int, col: int, modules: List[str]) -> Optional[str]:
        """For `x.m()` (col at `m`), the function outside the workspace whose return value `x` is: a call written in place
        (`f().m()`), or a name assigned once from a call (`x = f()`, found through Jedi's binding of `x`)."""
        if tree is None:
            return None
        attribute = _attribute_at(tree, line, col)
        if attribute is None:
            return None
        value = attribute.value
        if isinstance(value, ast.Name):
            bound, kind = resolver.binding_kind(value.lineno, value.col_offset)
            if kind != "statement":
                return None
            names = resolver.goto(value.lineno, value.col_offset)
            if len(names) != 1 or names[0].line is None:
                return None
            value = _assigned_call(tree, names[0].line, names[0].column)
        if not isinstance(value, ast.Call):
            return None
        func = value.func
        if isinstance(func, ast.Name):
            at = (func.lineno, func.col_offset)
        elif isinstance(func, ast.Attribute) and func.end_lineno is not None:
            at = (func.end_lineno, func.end_col_offset - len(func.attr))
        else:
            return None
        resolution = resolver.value(*at)
        if resolution.resolution != "semantic" or not resolution.target or self._credited(resolution, modules):
            return None
        return resolution.target

    def _plugin_edges(self, text: str, edges: List[Dict], env: external.Environment) -> None:
        """A call through an object loaded from an entry point gets the targets the installed distributions declare
        for its group, as heuristic candidates with their reason; never semantic, even with one, since an install can add
        another. A group nobody declares, or one not written as a literal, stays unknown with its reason."""
        lines = {e["line"] for e in edges if e["kind"] == "calls" and e["resolution"] == "semantic"
                 and e["target"] in ENTRY_POINT_SOURCES}
        for call in entrypoints.plugin_calls(text, lines):
            if call.group is None:
                resolution, candidates = "unknown", []
                note = ("the entry point group is not written as a literal, so which plugins it loads cannot be read from "
                        "package metadata")
            else:
                declared = [(d, n, v) for d, n, v in env.entry_points(call.group) if call.name is None or n == call.name]
                found = {}
                for dist, name, value in sorted(declared, key=lambda item: entrypoints.target_of(item[2])):
                    target = entrypoints.target_of(value) + (f".{call.attribute}" if call.attribute else "")
                    found.setdefault(target, f"{target} declared by plugin {dist.name} {dist.version} in its package "
                                             f"metadata (entry point '{name}' in group '{call.group}')")
                candidates = sorted(found)
                if candidates:
                    resolution = "heuristic"
                    note = "; ".join(found[t] for t in candidates) + \
                        "; a package installed later can add more, so this is likely, not certain"
                else:
                    resolution = "unknown"
                    named = f" named '{call.name}'" if call.name else ""
                    note = (f"no installed package declares an entry point{named} in group '{call.group}'; what runs here "
                            "depends on what is installed when it runs")
            for e in edges:
                if e["kind"] != "calls" or e["line"] != call.line or e["resolution"] == "semantic":
                    continue
                if (call.callee_text is not None and e["name"] == call.callee_text) or (call.callee_text is None and e["col"] is None):
                    e.update(target=None, target_module=None, resolution=resolution, candidates=candidates, via="entry_point",
                             via_binding=note, outside=None, dist=None, dist_version=None,
                             dist_hash=env.plugins_fingerprint())

    def _loaded_link_resolvers(self) -> list:
        if self._link_resolvers is None:
            self._link_resolvers = [links.load(name) for name in self.link_resolver_names]
        return self._link_resolvers

    def _link_edges(self, file: str, text: str, module: str, modules: List[str], edge, edges: List[Dict]) -> List[str]:
        """The links the configured resolvers find in a file, written into `edges` as `heuristic` calls with their reason in
        `via_binding`. A call Jedi left unresolved on the same line, written the same way, is replaced by the link.
        Returns the other files the resolvers read, so the caller records that this file depends on them."""
        found, reads = [], []
        known = set(modules)
        for resolver in self._loaded_link_resolvers():
            result = resolver(file, text, module, known, self._read)
            found += result.links
            reads += [path for path in result.reads if path not in reads]
        direct = {(link.line, link.text) for link in found if link.direct}
        edges[:] = [e for e in edges if not (e["kind"] == "calls" and e["resolution"] != "semantic"
                                             and (e["line"], e["name"]) in direct)]
        for link in found:
            record = edge("calls", link.line, None, Resolution(link.target, "heuristic", [link.target]),
                          subject=link.subject, name=link.text)
            record.update(via="link", via_binding=link.note)
            edges.append(record)
        return reads

    def index_text(self, file: str, text: str, tier: str, revision: int, modules: Optional[List[str]] = None) -> tuple:
        facts = self.facts_and_reaches(file, text, tier, modules)
        self._write(file, tier, revision, hashlib.sha256(text.encode()).hexdigest(), code_shape(text), facts)
        return facts

    def _write(self, file: str, tier: str, revision: int, sha256: str, shape: str, facts: tuple) -> None:
        module, error_nodes, symbols, edges, reaches, resolver_errors = facts
        self.store.replace_file(file, tier, revision, module, sha256, error_nodes, symbols, edges, shape=shape,
                                reaches=reaches, resolver_errors=resolver_errors)

    def _own_folders(self) -> tuple:
        """The folders whose files a save can change without the environment changing: the workspace, and the dependency
        folders the indexer was given."""
        return (self.root, *(Path(folder) for folder in self.sys_path))

    def _resolve_many(self, files: List[str], tier: str, modules: List[str], generation: tuple,
                      texts: Optional[Dict[str, str]] = None):
        """Each file's (file, (sha256, shape, facts)) in the order given, or (file, None) for a file not read; from the
        worker pool when there is one and more than one file, else here. A generator: the pool starts on the first files
        as soon as it is called (`_submit`), and the caller writes each result as it comes, in order."""
        futures = self._submit(files, tier, modules, generation, texts)

        def here(file: str):
            text = texts.get(file) if texts else None
            text = self._read(file) if text is None else text
            if text is None:
                return None
            return hashlib.sha256(text.encode()).hexdigest(), code_shape(text), self.facts_and_reaches(file, text, tier, modules)

        if futures is None:
            return ((file, here(file)) for file in files)
        from contextcloud import resolvepool
        return resolvepool.results(futures, here)

    def _submit(self, files: List[str], tier: str, modules: List[str], generation: tuple,
                texts: Optional[Dict[str, str]] = None) -> Optional[list]:
        from contextcloud import resolvepool
        workers = self.workers
        if workers < 2 and self.auto_pool and len(files) >= resolvepool.AUTO_POOL_FILES:
            workers = resolvepool.auto_workers()
        if workers < 2 or len(files) < 2:
            return None
        pool = resolvepool.shared(workers)
        if pool is None:
            return None
        config = (str(self.root), tuple(map(str, self.sys_path)), self.environment_path, self.max_file_bytes,
                  self.link_resolver_names)
        return pool.submit(config, generation, self.env, modules, files, tier, texts)

    # -- the saved tier follows the disk
    def sync_saved(self, changed: Iterable[str], deleted: Iterable[str] = (), note: str = "save",
                   on_saved: Optional[Callable[[Dict], None]] = None, evidence_later: bool = False) -> Dict:
        """Re-index the changed files, then every file whose facts may follow from them, once.

        A file's facts depend on every module Jedi read to find them, not only the ones it imports: `app.py` calls
        `.upper()` on what `util.use()` returns, which is what `core.helper` returns, so a change to `core` changes
        `app.py`. Those modules are recorded as the file's `reaches` when it is indexed, and the files read again are
        the ones that reach a changed or deleted module or have an edge into it, the ones with an unresolved edge a new
        name may resolve, and, when a module appears, the files that spell its name (an import that was waiting for
        it, a test naming it by string). A change that leaves a file's code as it was (comments and blank lines only,
        so its tokens are the same) changes nothing another file can read, and reaches no other file.

        The order is the person's: the changed files first, then the open buffers the save reaches, then the
        dependents. With `on_saved`, the saved tier is certified as soon as the changed files are written and the
        callback is told, so the file just saved is queryable before what reaches it is read again; that
        certification reads the dependents as they were, and the one at the end reads them as they are now. The
        dependents are resolved in worker processes when the indexer has them (`workers`), while this process
        resolves the buffers, and are written here, in the sequential order, by this process alone.

        The other engines (edge_evidence.py) are asked last, at every file this save wrote. With `evidence_later` they are
        not asked here: the result's `evidence_pending` names what to ask, `evidence_after_save` asks it, and until then
        the edit log leaves those files' contest status as it was (the live path, so a save is not held up by them)."""
        clock = time.monotonic()
        timings: Dict[str, float] = {}

        def lap(name: str) -> None:
            nonlocal clock
            now = time.monotonic()
            timings[name] = round((now - clock) * 1000, 1)
            clock = now

        env = self.environment()
        moved = external.changes(self.store.db, env)
        # A generation names this sync for the workers' caches: (process, sync, the last sync that forgot everything).
        sync = next(_syncs)
        if _seen_environment[1] or external.any_change(moved) or moved["plugins_changed"]:
            _last_full[0] = sync
            _seen_environment[1] = False
        generation = (os.getpid(), sync, _last_full[0])
        _forget_cached_parses(() if _last_full[0] == sync else self._own_folders())
        changed, deleted = sorted(set(changed)), sorted(set(deleted))
        # A template file under a folder the template pass searched is not code to index. Its change moves what that pass reads, and
        # the certification at the end of this sync runs the pass again, so it only has to be kept out of the files below.
        from contextcloud import djangoregistered
        templates = [file for file in changed + deleted if djangoregistered.is_template_file(self.store.db, file)]
        changed = [file for file in changed if file not in templates]
        deleted = [file for file in deleted if file not in templates]
        # A path the map does not read (a link, outside the root, over the size cap) is not in the index, whatever was
        # there before: it counts as deleted.
        texts = {file: self._read(file) for file in changed}
        refused = sorted(file for file, text in texts.items() if text is None)
        changed = [file for file in changed if texts[file] is not None]
        deleted = sorted(set(deleted) | set(refused))
        revision = self.store.new_revision("saved", note)
        events = self.store.events
        # The event log: a full index is a first reading, a file the saved tier did not hold is new.
        stored_before = set(self.store.files("saved"))
        full = note == "full index" or not stored_before
        before = self.store.symbols_of(changed + deleted, "saved")
        known_modules = {module_name(file) for file in self.store.files("saved")}
        old_shapes = self.store.shapes(changed, "saved")
        for file in deleted:
            self.store.remove_file(file, "saved")
            if file in stored_before:
                events.record("deleted", file, "saved", revision)
        # Every file of this sync is resolved against one state of the disk, so the workspace's modules are read once.
        modules = self._modules("saved")
        reshaped = []
        failed: Dict[str, int] = {}      # the sites Jedi raised on, by file
        asked: Dict[str, list] = {}      # the files written, with their edges, for the other engines (edge_evidence.py)
        for file, (sha256, shape, facts) in self._resolve_many(changed, "saved", modules, generation, texts):
            self._write(file, "saved", revision, sha256, shape, facts)
            asked[file] = facts[3]
            if facts[5]:
                failed[file] = facts[5]
            events.record("indexed" if full else "saved", file, "saved", revision, text=texts[file], sha256=sha256,
                          error_nodes=facts[1], facts=(facts[2], facts[3]), new_file=file not in stored_before and not full)
            if old_shapes.get(file) != shape:
                reshaped.append(file)
        added = {symbol.rsplit(".", 1)[-1] for symbol in self.store.symbols_of(changed, "saved") - before}
        done = changed + deleted
        found = set(self.store.dependents([module_name(file) for file in reshaped + deleted], added, "saved",
                                          exclude=done))
        new_modules = {module_name(file) for file in changed if module_name(file) not in known_modules}
        if new_modules:
            found |= self._naming(new_modules, exclude=set(done))
        # The files that reach a package whose version or sources changed (its edges, and the `reaches` table), the
        # files whose plugin candidates or standard-library edges were read against another environment, and those that
        # spell a module newly installed.
        if moved["tops"]:
            found |= set(self.store.dependents(moved["tops"], set(), "saved", exclude=done))
        found |= set(moved["files"]) - set(done)
        if moved["new_tops"]:
            found |= self._naming(set(moved["new_tops"]), exclude=set(done))
        lap("changed")
        early = None              # the saved tier's certification at `on_saved`, and what it read beside the edges
        if on_saved is not None:
            inputs = self._certify_inputs()
            early = (certify(self.store.db, "saved"), inputs)
            lap("changed_certified")
            on_saved({"changed": changed, "deleted": deleted, "timings_ms": dict(timings)})
            clock = time.monotonic()
        # The dependents start in the workers now; the buffers are resolved here meanwhile.
        pending = self._resolve_many(sorted(found), "saved", modules, generation)
        buffers, copied = self._reresolve_buffers([module_name(file) for file in reshaped + deleted], added, new_modules,
                                                  saved={file: texts[file] for file in changed})
        lap("buffers")
        dependents = []
        for file, result in pending:
            if result is not None:
                early = None      # a dependent written after it: the saved tier is certified again at the end
                self._write(file, "saved", revision, *result)
                asked[file] = result[2][3]
                if result[2][5]:
                    failed[file] = result[2][5]
                events.record("dependent", file, "saved", revision, sha256=result[0], error_nodes=result[2][1],
                              facts=(result[2][2], result[2][3]), only_if_changed=True)
                dependents.append(file)
        lap("dependents")
        pending = None
        if self.evidence.active:
            # Other engines, after Context Cloud has resolved everything this save wrote, never before the saved file is
            # queryable: told of the save first, then asked at every file written (edge_evidence.py).
            pending = {"changed": changed, "deleted": deleted, "created": [f for f in changed if f not in stored_before],
                       "saved": sorted(asked), "buffers": [f for f in buffers if f not in copied], "copied": copied}
            if evidence_later:
                self.store.events.evidence_pending |= {(f, "saved") for f in asked} | {(f, "working") for f in buffers}
            else:
                self._saved_evidence(pending)
                pending = None
                lap("evidence")
        self.store.record_environment(env, self.store.reached_dists())
        surface = interface.refresh(self.store.db, env)
        # Certification reads the whole repository, so a save runs it once per tier that changed: the saved tier's run at
        # `on_saved` stands when nothing it reads changed after it (no dependent written, the environment and the
        # interface as they were), and the working tier is certified only while a buffer is open.
        if early is not None and early[1] == self._certify_inputs():
            certified = {"saved": early[0], "working": self._certify_working(early[0])}
        else:
            certified = self.certify()
        # what certification moved, here and in files this save did not touch: one pass over both tiers, timed
        # on its own and counted in `finish` as before
        started = time.monotonic()
        events.recertified(("saved", "working"), changed=self._certified_files(("saved", "working")))
        timings["certainty"] = round((time.monotonic() - started) * 1000, 1)
        events.prune()          # the log's bound, kept here and when the editor is idle, never in the syntax stage
        lap("finish")
        # value flow over the saved tier, after its certification: it reads the certified calls (valueflow.py); and the
        # working tier's again when a buffer is open, since the saved files it reads may have changed
        value_flow = self.derive_value_flow("saved")
        if value_flow is not None:
            if self.store.db.execute("SELECT 1 FROM files WHERE tier = 'working' LIMIT 1").fetchone():
                if self.defer_working_flow:
                    value_flow["working"] = "deferred"
                else:
                    value_flow["working"] = self.derive_value_flow("working")
            lap("value_flow")
        return {"revision": revision, "changed": changed, "deleted": deleted, "reindexed_dependents": dependents,
                "evidence_pending": pending,
                "refused": refused, "templates": sorted(set(templates)), "resolver_errors": dict(sorted(failed.items())), "reresolved_buffers": buffers, "buffers_as_saved": copied, "certified": certified,
                "environment": {"changed": moved["changed"], "plugins_changed": moved["plugins_changed"]},
                "interface": surface, "value_flow": value_flow, "timings_ms": timings}

    def derive_value_flow(self, tier: str, detail: Optional[str] = None) -> Optional[Dict]:
        """Value flow derived again for a tier (valueflow.solve), and every call through a value whose certainty or
        reason moved recorded in the edit log as certification's moves are (events.value_calls_moved). The working
        tier with no buffer open drops its own rows (its value flow is the saved tier's). None when value flow is off."""
        if os.environ.get("CONTEXTCLOUD_VALUEFLOW", "1") == "0":
            return None
        db = self.store.db
        before = valueflow.call_states(db, tier)
        report = valueflow.solve(db, self.root, tier, self.environment_path)
        moved = self.store.events.value_calls_moved(tier, before, valueflow.call_states(db, tier), detail)
        report["certainty_changes"] = len(moved)
        return report

    def check_environment(self) -> Dict:
        """Read the environment again and mark what no longer holds: an edge into a package whose version or
        sources changed, or a plugin call read against other declared plugins, is unknown (stale) until its file is read
        again, which the next `sync_saved` does. Nothing is re-indexed here."""
        env = self.environment()
        moved = external.changes(self.store.db, env)
        self.store.record_environment(env, self.store.reached_dists())
        self.certify()
        self.store.events.recertified(("saved", "working"), detail="the environment changed",
                                      changed=self._certified_files(("saved", "working")))
        return {"changed": moved["changed"], "plugins_changed": moved["plugins_changed"], "files": moved["files"]}

    def _reresolve_buffers(self, modules: List[str], added: set, new_modules: set,
                           saved: Optional[Dict[str, str]] = None) -> tuple:
        """An unsaved buffer is resolved against the files on disk, so a save can change its facts as it changes a saved
        file's: the buffers that reach a changed or deleted module (their `reaches` and edges in the working tier), that
        have an unresolved edge a new name may resolve, or whose text spells a module that has just appeared, are
        resolved again from their text, in a new working revision. A buffer the save does not touch keeps its facts.

        A stale buffer whose text is the text just saved for its file (`saved`, the usual case: the editor saved what it
        holds) is not resolved again: its saved facts were just resolved from that text against the same disk, so they
        are copied into the working tier. That holds only while both tiers see the same workspace modules (no buffer of
        a file that is not on disk); otherwise it is resolved like the rest. Returns the buffers brought up to date and,
        of them, the ones copied."""
        buffers = self.store.buffers()
        if not buffers:
            return [], []
        stale = set(self.store.dependents(modules, added, "working", exclude=[]))
        if new_modules:
            stale |= {file for file, text in buffers.items() if self._spells(new_modules, text)}
        stale &= set(buffers)
        if not stale:
            return [], []
        revision = self.store.new_revision("working", "buffers after save: " + ", ".join(sorted(stale)))
        working = self._modules("working")
        same = {file for file in stale if saved and saved.get(file) == buffers[file]}
        if same and working != self._modules("saved"):
            same = set()
        for file in sorted(stale):
            if file in same:
                self.store.copy_file(file, "saved", "working", revision)
                facts = self.store.events.stored_facts(file, "working")
            else:
                found = self.index_text(file, buffers[file], "working", revision, modules=working)
                facts = (found[2], found[3])
            self.store.set_buffer(file, revision, buffers[file])
            # a buffer resolved again after a save is a resolved stage too; logged only when its facts changed
            self.store.events.record("resolved", file, "working", revision, text=buffers[file], facts=facts,
                                     only_if_changed=True, detail="read again after a save")
        return sorted(stale), sorted(same)

    @staticmethod
    def _module_pattern(modules: set) -> "re.Pattern":
        words = sorted({m for m in modules} | {m.rsplit(".", 1)[-1] for m in modules}, key=len, reverse=True)
        return re.compile(r"(?<![\w.])(?:" + "|".join(re.escape(w) for w in words) + r")(?!\w)")

    def _spells(self, modules: set, text: str) -> bool:
        return bool(self._module_pattern(modules).search(text))

    def _naming(self, modules: set, exclude: set) -> set:
        """The files whose text spells one of these module names (dotted, or its last part as a word)."""
        pattern = self._module_pattern(modules)
        out = set()
        for file in self._disk_files():
            if file in exclude:
                continue
            text = self._read(file)
            if text is not None and pattern.search(text):
                out.add(file)
        return out

    def certify(self) -> dict:
        """Both tiers, after any change: a save can change what an unsaved buffer's calls may reach."""
        saved = certify(self.store.db, "saved")
        return {"saved": saved, "working": self._certify_working(saved)}

    def _certify_working(self, like: dict) -> dict:
        """The working tier's certification, run only while it holds a file (an open buffer). With none, every row it
        would change is in a tier that holds no rows, so it is skipped and counts nothing, though it would read the
        whole repository through the working views to find that."""
        if self.store.db.execute("SELECT 1 FROM files WHERE tier = 'working' LIMIT 1").fetchone() is None:
            return dict.fromkeys(like, 0)     # the rules the saved tier's certification counted, none applied
        return certify(self.store.db, "working")

    def warm_certification(self) -> Dict:
        """Make what incremental certification keeps for both tiers (incremental.warm), so the first save and the first
        buffer resolution after a start do not certify the whole repository. The live path does it while the editor is
        idle."""
        started = time.monotonic()
        done = incremental.warm(self.store.db)
        self.store.db.commit()
        return {"ms": round((time.monotonic() - started) * 1000, 1), "tiers": done}

    def _certify_inputs(self) -> tuple:
        """What certification reads besides the tier's own facts: the environment as recorded, the index's meta and the
        interface's units. A save that changes none of these and writes no file after the saved tier was certified
        leaves that certification standing."""
        db = self.store.db
        return (db.execute("SELECT * FROM environment ORDER BY dist").fetchall(),
                db.execute("SELECT key, value FROM meta WHERE key NOT LIKE ? ORDER BY key",   # the stamp is a certification's output
                           (incremental.STAMP_PREFIX + "%",)).fetchall(),
                db.execute("SELECT * FROM interface_keys ORDER BY unit").fetchall())

    def _certified_files(self, tiers: tuple) -> Dict[str, Optional[set]]:
        """For the edit log's `recertified` pass: per tier, the files whose edges the certifications since the last
        pass wrote (None: every file's), so the pass reads those files and the ones resolved since, and no other."""
        return changed_by_certification(self.store.db, tiers)

    def index_all(self) -> Dict:
        return self.sync_saved(self._disk_files(), note="full index")

    # -- the working tier holds unsaved buffers
    def set_working(self, file: str, text: str, version: Optional[int] = None, serial: Optional[int] = None) -> int:
        """An editor's unsaved buffer for a file under the root; a path outside it (or through a link) is Refused."""
        workspace.confined(self.root, file)
        _forget_cached_parses()
        return self.write_working(file, text, self.facts_and_reaches(file, text, "working"), version, serial)

    def ask_evidence(self, file: str, text: str, tier: str, facts: tuple) -> Dict[str, list]:
        """The other engines' answers at a file's call sites (edge_evidence.py), from resolved facts: for a caller that
        asks before it writes (the proxy, outside the lock the syntax stage takes). Empty when none is configured."""
        return self.evidence.ask(file, tier, text, facts[3]) if self.evidence.active else {}

    def _file_evidence(self, file: str, tier: str) -> None:
        """Ask the other engines at one file's call sites as the index holds them: the buffer's text in the working tier,
        the disk's in the saved tier, and only while that text is the one the facts were resolved from."""
        row = self.store.db.execute("SELECT sha256, revision FROM files WHERE file = ? AND tier = ?", (file, tier)).fetchone()
        if row is None:
            return
        if tier == "working":
            found = self.store.db.execute("SELECT text FROM buffers WHERE file = ?", (file,)).fetchone()
            text = found[0] if found else None
        else:
            text = self._read(file)
        if text is None or hashlib.sha256(text.encode()).hexdigest() != row[0]:
            return                       # the text moved on since: its own resolution asks again
        edges = [{"kind": "calls", "line": l, "col": c, "name": n} for l, c, n in self.store.db.execute(
            "SELECT line, col, name FROM edges WHERE file = ? AND tier = ? AND kind = 'calls'", (file, tier))]
        self.store.replace_evidence(file, tier, row[1], self.evidence.ask(file, tier, text, edges))

    def _saved_evidence(self, pending: Dict) -> None:
        self.evidence.saved(pending["changed"], pending["deleted"], pending["created"])
        for file in pending["saved"]:
            self._file_evidence(file, "saved")
        for file in pending["buffers"]:
            self._file_evidence(file, "working")
        for file in pending["copied"]:
            # a buffer whose text is the file just saved has the saved facts, and so the saved answers
            self.store.copy_evidence(file, "saved", "working")

    def evidence_begin(self, pending: List[Dict]) -> List[tuple]:
        """For saves made with `evidence_later`: tell each engine of every save, in order, and return the steps still to
        do, one file each, as (file, tier, kind), `ask` or `copy`; `evidence_step` does one, `evidence_finish` ends."""
        for one in pending:
            self.evidence.saved(one["changed"], one["deleted"], one["created"])
        steps, seen = [], set()
        for one in pending:
            for file in one["saved"]:
                steps.append((file, "saved", "ask"))
        for one in pending:
            steps += [(f, "working", "ask") for f in one["buffers"]] + [(f, "working", "copy") for f in one["copied"]]
        out = []
        for step in steps:
            if step[:2] not in seen:
                seen.add(step[:2])
                out.append(step)
        return out

    def evidence_step(self, step: tuple) -> None:
        file, tier, kind = step
        if kind == "copy":
            self.store.copy_evidence(file, "saved", "working")
        else:
            self._file_evidence(file, tier)

    def evidence_finish(self, steps: List[tuple]) -> List[Dict]:
        """The files' answers are in: the edit log compares their contest status now that it is known."""
        self.store.events.evidence_pending -= {step[:2] for step in steps}
        changed = self._certified_files(("saved", "working"))
        for file, tier, _kind in steps:
            if changed[tier] is not None:
                changed[tier].add(file)
        return self.store.events.recertified(("saved", "working"), detail="another engine's answers arrived",
                                             changed=changed)

    def evidence_after_save(self, pending: List[Dict]) -> Dict:
        """The other engines asked, all at once, for saves made with `evidence_later`."""
        started = time.monotonic()
        steps = self.evidence_begin(pending)
        for step in steps:
            self.evidence_step(step)
        moved = self.evidence_finish(steps)
        return {"files": len(steps), "certainty_changes": len(moved), "ms": round((time.monotonic() - started) * 1000, 1),
                "engines_ms": self.evidence.take_timings()}

    def write_working(self, file: str, text: str, facts: tuple, version: Optional[int] = None,
                      serial: Optional[int] = None, evidence: Optional[Dict[str, list]] = None) -> int:
        """A buffer's resolved facts written, certified, and logged as its `resolved` event with the diff against its
        last resolved state (or its saved file's): the stage whose facts are certain. The other engines' answers
        (`evidence`, from `ask_evidence`; asked here when not given) are written with the facts, before certification, so
        the log sees a call become contested at the stage that made it so."""
        if evidence is None:
            evidence = self.ask_evidence(file, text, "working", facts)
        revision = self.store.new_revision("working", f"buffer {file}")
        self._write(file, "working", revision, hashlib.sha256(text.encode()).hexdigest(), code_shape(text), facts)
        if evidence:
            self.store.replace_evidence(file, "working", revision, evidence)
        self.store.set_buffer(file, revision, text)
        # A buffer changes the working view only; the saved tier's certification reads saved facts alone.
        certify(self.store.db, "working")
        self.store.events.record("resolved", file, "working", revision, version, serial, text=text,
                                 error_nodes=facts[1], facts=(facts[2], facts[3]))
        # what that certification moved, in this buffer and in the other buffers (a patch typed here, say)
        self.store.events.recertified(("working",), changed=self._certified_files(("working",)))
        if not self.defer_working_flow:
            self.derive_value_flow("working")
        return revision

    def opened(self, file: str, text: str, version: Optional[int] = None) -> None:
        """An editor opened a document: logged (it starts a session when none is open); the index is not changed."""
        self.store.events.record("opened", file, None, None, version, text=text)

    def closed(self, file: str, version: Optional[int] = None) -> None:
        """An editor closed a document: its buffer is gone, the working view certified again, the close logged."""
        self.clear_working(file)
        certify(self.store.db, "working")
        self.store.db.commit()
        self.store.events.record("closed", file, None, None, version)
        # a buffer's patch or override goes with it: the other buffers' calls it moved move back
        self.store.events.recertified(("working",), changed=self._certified_files(("working",)))
        if not self.defer_working_flow:
            self.derive_value_flow("working")

    def syntax_facts(self, file: str, text: str) -> tuple:
        """A file's facts as written, without Jedi: its definitions exactly, and every import, call, read, write, base and
        decorator at its site with no target, `unknown`. Nothing is claimed that resolution has not established."""
        module = module_name(file)
        self.declare_environment()
        syntax: FileSyntax = self.parser.analyze(text, module)
        if syntax.error_nodes:
            syntax = astsyntax.analyze(text, module) or syntax

        def edge(kind, line, col, subject=None, name=None, binding=None) -> Dict:
            return {"kind": kind, "line": line, "col": col, "subject": subject, "name": name, "binding": binding,
                    "target": None, "target_module": None, "resolution": "unknown", "candidates": []}

        symbols = [(d.symbol, d.symbol_kind, d.line, d.col) for d in syntax.definitions]
        edges: List[Dict] = [edge("imports", s.line, s.col, name=s.local_name) for s in syntax.imports]
        edges += [edge("calls", c.line, c.col, subject=c.caller, name=c.callee_text) for c in syntax.calls]
        edges += [edge("decorated_by", s.line, s.col, subject=s.symbol) for s in syntax.decorators]
        edges += [edge("inherits", b.line, b.col, subject=b.cls) for b in syntax.bases]
        edges += [edge("references", r.line, r.col, name=r.name) for r in syntax.reads]
        edges += [edge("writes_attribute", w.line, w.binding_col, subject=w.function, name=w.attribute)
                  for w in syntax.writes]
        return module, syntax.error_nodes, symbols, edges

    def set_working_syntax(self, file: str, text: str, version: Optional[int] = None, serial: Optional[int] = None,
                           detail=None) -> int:
        """The first, fast stage of a buffer (the live path): its syntax facts at once, every relationship
        `unknown` with the note `pending` until `set_working` resolves the same text. The modules the file reached when
        it was last resolved are kept, so a save in between still finds the buffer."""
        workspace.confined(self.root, file)
        module, error_nodes, symbols, edges = self.syntax_facts(file, text)
        reaches = [row[0] for row in self.store.db.execute(
            "SELECT module FROM reaches WHERE file = ? AND tier = 'working'", (file,))]
        if not reaches:
            reaches = [row[0] for row in self.store.db.execute(
                "SELECT module FROM reaches WHERE file = ? AND tier = 'saved'", (file,))]
        # The flows from the file's last resolved state are kept too: without them a call elsewhere through this file's
        # loaded values would read as certain until the buffer is resolved.
        edges += self.store.flow_records(file, "working") or self.store.flow_records(file, "saved")
        revision = self.store.new_revision("working", f"buffer {file} (syntax)")
        self.store.replace_file(file, "working", revision, module, hashlib.sha256(text.encode()).hexdigest(),
                                error_nodes, symbols, edges, shape=code_shape(text), reaches=reaches)
        with self.store.db:
            self.store.db.execute("UPDATE edges SET note = 'pending: resolved after a pause' WHERE file = ? AND tier ="
                                  " 'working'", (file,))
        self.store.set_buffer(file, revision, text)
        # its event carries no diff: every relationship is pending, and a diff here would call each one changed
        self.store.events.record("syntax", file, "working", revision, version, serial, text=text,
                                 error_nodes=error_nodes, detail=detail)
        return revision

    def clear_working(self, file: str) -> None:
        self.store.remove_file(file, "working")
