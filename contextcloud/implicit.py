# SPDX-License-Identifier: Apache-2.0
"""What code may run without a call that names it, and which calls into outside code are known to run nothing else.

`reaches` uses both. A function is implicitly run when the language or outside code may run it without a call the call
graph sees. These are the kinds, each with why it is in the set.

  special method      Every method named like `__lt__`. An operator, a comparison, a format, a truth test, a hash, an
                      iteration, a `with`, a descriptor, a constructor, `raise` of a class, a store that drops the last
                      reference (`__del__`) and a metaclass run one.
  protocol name       Every method named `keys`, `items`, `get`, `mro`, `send`, `throw`, `close`, `write` or `flush`.
                      `dict(m)`, `**m` and `dict.update` call `keys`, the mapping protocol and `json` call `items`, a
                      mapping pattern of `match` calls `get`, a metaclass's `mro` runs when a class is made, `yield
                      from` calls `send`, `throw` and `close` on what it delegates to, and `print` calls `write` and
                      `flush` on its file.
  generator           Every generator function and coroutine (a def with `yield`, an `async def`). Its body runs when
                      what it returned is iterated or awaited, which no call names.
  bound special       Every function a class binds under a special name by assignment (`__iter__ = each`), found by
                      every name the assigned value spells, by last name. A value that is not a plain name or attribute
                      adds every method of the class as well.
  decorated           Every decorated function other than a static or class method, and its decorator, whose result
                      runs in its place.
  outside based       Every method of a class with a base outside the index that is not a builtin type, and of every
                      class below it. The outside base's own methods may call any method by name (`json.JSONEncoder`
                      calls `default`). A builtin type's methods call only special methods and the protocol names.
  builtin based       Every method of a class below a builtin type whose name is a method of that type. Code that
                      takes a value as the builtin type may call any of its methods by name (`bisect.insort` calls
                      `insert`, `os.path` calls methods of `str`).
  anonymous holder    Every def, class or module whose own code holds a lambda or a generator expression. Their code
                      is the holder's (the index gives their calls to it) and runs whenever the value is called or
                      iterated, wherever that is, as a generator's body does.
  handed              Every function or method of the index whose name is read as a value, not called, anywhere in the
                      project (module level, a class body, a function, a decorator, a default value), every one a
                      lambda names, every one imported in a class body or under another name, and every one whose
                      name a text spells, by last name. Python can bind a value to any name without the index seeing
                      the name (a computed `setattr`, `globals()`, `locals()`, an assignment expression or an import
                      in a class body, a dict handed to `type`), a special method among them, and then the language
                      runs it. A function can reach such a binding only as a value, so every function read as a value is
                      in the set. A function the index cannot name, reached through reflection, is `dynamic` below.

Reflection reaches a function without its name, and code run from a string binds names the index never sees. A file
reads as free of both only by an allowlist (contextcloud/walkrules.py `reflection`): every builtin name it reads but
the few that run text or hand out a namespace, a special name or attribute only from a safe list, no attribute of a
frame, a traceback, a generator, a coroutine, a code object or a cell, no text that spells one of those, every outside
name it imports or reads on a list of outside modules and names read for this, no outside module read as a value, and
no store into outside state of anything but a constant. Anything else anywhere in the project makes `reaches` read
`unknown` (`dynamic_code`, with what it reaches). A name a text spells (`getattr(w, 'rank')`,
`operator.methodcaller('run')`) is read as a value (`handed`), so the function of that name is implicitly run.

A call into outside code is `pure` when the code is known to run, of what it is handed, nothing but implicitly run
functions and the functions handed to it as values (which the walk follows as function values). `PURE_BUILTINS` and
`PURE_MODULES` list them, less `NOT_PURE`, and a method of a builtin type other than one that looks an attribute up by
a name (`__getattribute__`, `__getattr__`) is pure. The list is the only outside code a walk passes through without
reading `unknown`, and tests/test_pure_probes.py holds every name of it on the running Python by probes. Pure code
handed a class of the index may build it and call any method of what it builds, so such a call is not pure. Any other
call into outside code, whatever it is handed, constants or nothing at all, may look a function up by a name in a text
(`timeit`, `cProfile`, `operator.methodcaller`) or run a method of a value that global state holds (`input` reads
`sys.stdin`), which cannot be bounded, so `reaches` reads `unknown` (`outside_call`) for it.

An import of a project module runs that module's top level code the first time, and a class statement runs the class's
body, though no call names either. `import_runs` gives both walks an edge for each (`module import`, `class body`).
"""
from __future__ import annotations

import ast
import json
import builtins
import re
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple

from contextcloud import sourcetext
from contextcloud import projectnames
from contextcloud import walkrules

PROTOCOL_NAMES = ("keys", "items", "get", "mro", "send", "throw", "close", "write", "flush")
# the methods of the builtin types that look an attribute up by a name they are handed
LOOKUP_METHODS = frozenset({"__getattribute__", "__getattr__"})
_DUNDER = re.compile(r"__\w+__")
_DOTTED_NAME = re.compile(r"[A-Za-z_]\w*(\.[A-Za-z_]\w*)*")
_BUILTIN_TYPES = frozenset(n for n in dir(builtins) if isinstance(getattr(builtins, n), type))
# the methods of the builtin types a value no name says is most often an instance of
BUILTIN_METHODS = frozenset(n for t in (str, bytes, bytearray, list, dict, set, frozenset, tuple, int, float, complex)
                            for n in dir(t))
# builtins that run, of what they are handed, only special methods, protocol names and the functions handed to them
PURE_BUILTINS = frozenset({
    "abs", "all", "any", "ascii", "bin", "bool", "bytearray", "bytes", "callable", "chr", "classmethod", "complex",
    "dict", "divmod", "enumerate", "filter", "float", "format", "frozenset", "hasattr", "hash", "hex", "id", "int",
    "isinstance", "issubclass", "iter", "len", "list", "map", "max", "memoryview", "min", "next", "object", "oct",
    "open", "ord", "pow", "print", "property", "range", "repr", "reversed", "round", "set", "slice", "sorted",
    "staticmethod", "str", "sum", "super", "tuple", "type", "zip", "aiter", "anext",
})
# modules (or single functions of one) whose public functions and classes run, of what they are handed, only special
# methods, protocol names and the functions handed to them. A name is pure only when it is a public function or class
# of one of these modules on the running Python, or a public method of such a class (`public_callables`), and is not
# in `NOT_PURE`. tests/test_pure_probes.py runs every one of them against probe objects whose plain methods record a
# call, with the probe handed in every position, as the object of a method, and as `sys.stdin`, `sys.stdout` and
# `sys.stderr`, and fails if any calls back. An entry that calls back is off the list. A value they take as a builtin
# type may be a project subclass of it, whose overrides of that type's methods are implicitly run (`builtin based`).
# `input` reads `sys.stdin`, so it is not a pure builtin.
PURE_MODULES = ("math", "cmath", "re", "string", "os.path", "posixpath", "ntpath", "json", "time", "datetime", "random",
                "itertools", "functools", "collections", "hashlib", "hmac.compare_digest", "base64", "binascii",
                "struct", "bisect", "heapq", "decimal", "uuid", "shlex.quote", "shlex.join", "fnmatch", "glob",
                "keyword", "unicodedata", "zlib", "array", "dataclasses", "enum.auto", "typing.cast", "operator.add",
                "operator.sub", "operator.mul", "operator.eq", "operator.lt", "operator.itemgetter")
# functions and classes of the modules above that call a plain method of what they are handed or of their own object
# (found by the probes, or by the review of rules version 6), or evaluate a text
NOT_PURE = ("json.load", "json.detect_encoding", "json.JSONDecodeError", "json.JSONDecoder", "json.JSONEncoder",
            "array.array.fromfile", "base64.encode", "base64.decode", "hashlib.file_digest", "string.capwords",
            "string.Formatter", "string.Template", "re.Scanner", "random.Random", "random.SystemRandom",
            "bisect.insort", "bisect.insort_left", "bisect.insort_right", "functools.singledispatch",
            "functools.singledispatchmethod", "functools.update_wrapper", "functools.wraps", "dataclasses.asdict",
            "dataclasses.astuple", "dataclasses.fields", "dataclasses.replace", "collections.ChainMap",
            "collections.Counter", "collections.UserDict", "collections.UserList", "collections.UserString",
            "uuid.UUID", "base64.main", "uuid.main", "random._test")   # command line entries read sys.argv and sys.stdin
# the builtin types whose methods are pure, each held by the probes on a sample value
BUILTIN_SAMPLES = ("str", "bytes", "bytearray", "list", "dict", "set", "frozenset", "tuple", "int", "float", "complex",
                   "bool", "object", "range", "slice", "memoryview")
# pure code with a parameter that takes a class it builds and calls a plain method of (`json.dumps(o, cls=Encoder)`
# calls `encode`): a call that gives that parameter, or may through `**`, is not pure, whatever names the class
CLASS_PARAMETERS = {"json.dumps": "cls", "json.dump": "cls", "json.loads": "cls"}
# builtins that never build or call a class they are handed (a class handed to any other pure code is not pure)
TAKE_CLASSES = ("builtins.isinstance", "builtins.issubclass", "builtins.super", "typing.cast")


def pure(target: Optional[str]) -> bool:
    """Outside code `target` (a full name as the index ties a call to it) is known to run nothing but implicitly run
    functions and the functions it is handed."""
    if not target:
        return False
    if target.startswith("builtins."):
        rest = target[len("builtins."):].split(".")
        if len(rest) == 2:
            return rest[0] in BUILTIN_SAMPLES and rest[1] not in LOOKUP_METHODS
        return len(rest) == 1 and rest[0] in PURE_BUILTINS
    if any(target == m or target.startswith(m + ".") for m in NOT_PURE):
        return False
    for m in PURE_MODULES:
        if target == m or target.startswith(m + "."):
            module, _, name = m.rpartition(".") if "." in m and m not in _MODULE_ENTRIES else (m, "", "")
            rest = target[len(m) + 1:].split(".") if target != m else []
            if name:                    # a single function of a module
                return not rest
            if not rest or len(rest) > 2 or any(p.startswith("_") for p in rest):
                return False
            return rest[0] in public_callables(module)
    return False


# the entries of PURE_MODULES that name a whole module (the others name one function of a module)
_MODULE_ENTRIES = frozenset({"os.path"})


def public_callables(module: str) -> frozenset:
    """The public functions and classes of an outside module on the running Python (not its submodules), cached."""
    if module not in _PUBLIC:
        import importlib
        import inspect
        try:
            mod = importlib.import_module(module)
            _PUBLIC[module] = frozenset(n for n in dir(mod) if not n.startswith("_") and callable(getattr(mod, n))
                                        and not inspect.ismodule(getattr(mod, n)))
        except Exception:   # noqa: BLE001 - a module this Python lacks names nothing pure
            _PUBLIC[module] = frozenset()
    return _PUBLIC[module]


_PUBLIC: Dict[str, frozenset] = {}


def last_names(symbol: str) -> List[str]:
    """The names code outside a class may reach `symbol` by: its last name, and for a private name (`__rank` of class
    `Loud`) the mangled name Python stores it under (`_Loud__rank`), which a value read or a text spells."""
    parts = symbol.rsplit(".", 2)
    last = parts[-1]
    if len(parts) == 3 and last.startswith("__") and not last.endswith("__") and parts[-2].strip("_"):
        return [last, f"_{parts[-2].lstrip('_')}{last}"]
    return [last]


class Sources:
    """The indexed files' text as the disk holds it, parsed once ({} when the repository root is not known)."""

    def __init__(self, repo: Optional[str]):
        self.repo = repo
        self._trees: Dict[str, Optional[ast.AST]] = {}

    def tree(self, file: str) -> Optional[ast.AST]:
        if file not in self._trees:
            try:
                self._trees[file] = ast.parse(sourcetext.text(Path(self.repo, file))) if self.repo else None
            except (OSError, SyntaxError, ValueError, RecursionError):
                self._trees[file] = None
        return self._trees[file]


def _node_of(tree: ast.AST, dotted: List[str]) -> Optional[ast.AST]:
    """The def or class at the dotted path (below the module) in `tree`, looked for in each body and its compound
    statements, never inside another def."""
    node = tree
    for part in dotted:
        found = None
        stack = list(ast.iter_child_nodes(node))
        while stack:
            child = stack.pop(0)
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if child.name == part:
                    found = child
                    break
                continue
            stack.extend(ast.iter_child_nodes(child))
        if found is None:
            return None
        node = found
    return node


def implicitly_run(db, sources: Sources) -> Dict[str, str]:
    """{function: where it is defined} for every function of the index that is implicitly run (the module docstring).
    A file that cannot be read when it must be makes every function of it implicitly run."""
    places = {sym: (file, f"{file}:{line or 0}:{col or 0}") for sym, file, line, col in db.execute(
        "SELECT symbol, file, line, col FROM symbols WHERE tier = 'saved' AND symbol_kind IN ('function', 'method')")}
    kinds: Dict[str, str] = {}
    files: Dict[str, str] = {}
    for sym, kind, file in db.execute("SELECT symbol, symbol_kind, file FROM symbols WHERE tier = 'saved'"):
        kinds.setdefault(sym, kind)
        files.setdefault(sym, file)
    modules = dict(db.execute("SELECT file, module FROM files WHERE tier = 'saved'"))
    found: Dict[str, str] = {}

    def add(sym: str) -> None:
        if sym in places:
            found.setdefault(sym, places[sym][1])

    def methods(cls: str) -> List[str]:
        return [m for m in places if m.startswith(cls + ".") and m.count(".") == cls.count(".") + 1]

    for sym in places:
        last = sym.rsplit(".", 1)[-1]
        if _DUNDER.fullmatch(last) or last in PROTOCOL_NAMES:
            add(sym)
    for subject, target in db.execute("SELECT subject, target FROM edges WHERE tier = 'saved' AND kind = 'decorated_by'"
                                      " AND subject IS NOT NULL"):
        if target in ("builtins.staticmethod", "builtins.classmethod"):
            continue
        add(subject)
        if target:
            add(target)
    # generators and coroutines: from value flow's table where it read the file, else from the file
    read: Set[str] = set()
    try:
        for (file,) in db.execute("SELECT file FROM vf_files WHERE tier = 'saved' AND parsed = 1"):
            read.add(file)
        for (sym,) in db.execute("SELECT symbol FROM vf_functions WHERE tier = 'saved' AND (generator = 1 OR is_async = 1)"):
            add(sym)
    except Exception:   # noqa: BLE001 - an index without value flow's tables: read every file
        read = set()
    for sym, (file, _at) in places.items():
        if file in read:
            continue
        tree = sources.tree(file)
        module = modules.get(file, "")
        rest = sym[len(module) + 1:].split(".") if module and sym.startswith(module + ".") else None
        node = _node_of(tree, rest) if tree is not None and rest else None
        if node is None:
            add(sym)                      # cannot be read: taken as run
            continue
        if isinstance(node, ast.AsyncFunctionDef) or _yields(node):
            add(sym)
    # functions a class binds under a special name by assignment
    by_last: Dict[str, List[str]] = {}
    for sym in places:
        for last in last_names(sym):
            by_last.setdefault(last, []).append(sym)
    for sym, kind in kinds.items():
        last = sym.rsplit(".", 1)[-1]
        cls = sym.rsplit(".", 1)[0] if "." in sym else ""
        if kind != "variable" or not _DUNDER.fullmatch(last) or kinds.get(cls) != "class":
            continue
        tree = sources.tree(files[sym])
        module = modules.get(files[sym], "")
        node = _node_of(tree, cls[len(module) + 1:].split(".")) if tree is not None and module and \
            cls.startswith(module + ".") else None
        values = [s.value for s in node.body if isinstance(s, (ast.Assign, ast.AnnAssign)) and s.value is not None
                  and any(isinstance(t, ast.Name) and t.id == last
                          for t in (s.targets if isinstance(s, ast.Assign) else [s.target]))] if node else None
        if not values:
            for m in methods(cls):
                add(m)
            continue
        for value in values:
            plain = isinstance(value, (ast.Name, ast.Attribute))
            for part in ast.walk(value):
                name = part.id if isinstance(part, ast.Name) else part.attr if isinstance(part, ast.Attribute) else None
                for target in by_last.get(name or "", ()):
                    add(target)
            if not plain:
                for m in methods(cls):
                    add(m)
    # methods of a class with a base outside the index that is not a builtin type, and of the classes below it
    classes = {s for s, k in kinds.items() if k == "class"}
    below: Dict[str, Set[str]] = {}
    outside_based: Set[str] = set()
    for subject, target in db.execute("SELECT subject, target FROM edges WHERE tier = 'saved' AND kind = 'inherits'"
                                      " AND subject IS NOT NULL"):
        if target in classes:
            below.setdefault(target, set()).add(subject)
        elif not (target or "").startswith("builtins."):
            outside_based.add(subject)
    todo = list(outside_based)
    while todo:
        cls = todo.pop()
        for sub in below.get(cls, ()):
            if sub not in outside_based:
                outside_based.add(sub)
                todo.append(sub)
    for cls in sorted(outside_based):
        for m in methods(cls):
            add(m)
    # overrides of a builtin type's methods in a class below that type: code that takes a value as the builtin type
    # may call any of its methods by name (`bisect.insort` calls `insert`, `os.path` calls `str` methods)
    builtin_based: Dict[str, Set[str]] = {}
    for subject, target in db.execute("SELECT subject, target FROM edges WHERE tier = 'saved' AND kind = 'inherits'"
                                      " AND subject IS NOT NULL AND target LIKE 'builtins.%'"):
        name = target[len("builtins."):]
        if name in _BUILTIN_TYPES:
            builtin_based.setdefault(subject, set()).update(dir(getattr(builtins, name)))
    todo = list(builtin_based)
    while todo:
        cls = todo.pop()
        for sub in below.get(cls, ()):
            names = builtin_based.setdefault(sub, set())
            if not builtin_based[cls] <= names:
                names.update(builtin_based[cls])
                todo.append(sub)
    for cls, names in sorted(builtin_based.items()):
        for m in methods(cls):
            if m.rsplit(".", 1)[-1] in names:
                add(m)
    # functions read as a value anywhere in the project, and every function a lambda names
    for file in sorted(set(modules)):
        tree = sources.tree(file)
        if tree is None:
            for sym, (f, _at) in places.items():
                if f == file:
                    add(sym)              # cannot be read: taken as run
            continue
        for name in _values(tree):
            for target in by_last.get(name, ()):
                add(target)
        # a scope that holds a lambda or a generator expression: their code is the scope's (the index gives their
        # calls to it) and runs when the value is called or iterated, wherever that is
        module = modules.get(file, "")
        for scope, line, col in _anonymous_holders(tree, module):
            found.setdefault(scope, f"{file}:{line}:{col}")
    return found


STARTUP_NAMES = ("sitecustomize.py", "usercustomize.py")


def startup_files(repo: Optional[str]) -> List[str]:
    """Every `.pth`, `sitecustomize.py` or `usercustomize.py` anywhere in the project (not in a virtual environment,
    a hidden directory or `__pycache__`), as paths below `repo`. The interpreter runs each at startup when its directory
    is a site directory, before any project code, so what it binds no rule of the walk reads. With no repository
    known, the answer cannot be shown free of them, so one stands for it."""
    import os
    if not repo:
        return ["(repository not known)"]
    out: List[str] = []
    for here, dirs, names in os.walk(repo):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d != "__pycache__" and
                         not os.path.exists(os.path.join(here, d, "pyvenv.cfg")))
        rel = os.path.relpath(here, repo)
        out += [os.path.normpath(os.path.join(rel, n)) for n in sorted(names)
                if n.endswith(".pth") or n in STARTUP_NAMES]
    return out


def _shadowing(db) -> Optional[Tuple[str, str]]:
    """(file, name) of the first project module whose top level name, or last name at any depth (`app/types.py`,
    `pkg/json.py`), is a standard library module's or a listed outside module's: the program may run with any
    directory on the path, as the import rule assumes, so an import of that name may load either, and what the walk
    reads of either is not what runs."""
    from contextcloud import walkrules
    outside = set(sys.stdlib_module_names) | {m.split(".")[0] for m in walkrules.OUTSIDE_MODULES}
    for file, module in db.execute("SELECT file, module FROM files WHERE tier = 'saved' ORDER BY file"):
        for name in (module.split(".")[0], module.rsplit(".", 1)[-1]):
            if name in outside:
                return file, name
    return None


def _anonymous_holders(tree: ast.AST, module: str) -> List[Tuple[str, int, int]]:
    """(the scope as the index spells it, line, column) of every lambda and generator expression of `tree`: the def,
    class or module whose own code holds it."""
    out: List[Tuple[str, int, int]] = []

    def visit(node: ast.AST, scope: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                args = getattr(child, "args", None)
                for part in child.decorator_list + list(getattr(args, "defaults", [])) + \
                        list(getattr(args, "kw_defaults", [])) + list(getattr(child, "bases", [])):
                    if part is not None:
                        visit(part, scope)       # decorators, defaults and bases run in the scope around
                inner = f"{scope}.{child.name}" if scope else child.name
                for part in child.body:
                    visit(part, inner)
                continue
            if isinstance(child, (ast.Lambda, ast.GeneratorExp)):
                out.append((scope, child.lineno, child.col_offset))
            visit(child, scope)

    visit(tree, module)
    return out


def _values(tree: ast.AST) -> Set[str]:
    """The last names a file reads as a value and does not call there, and every name a lambda's body reads."""
    called: Set[int] = set()
    lambdas: Set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            called.add(id(node.func))
        elif isinstance(node, ast.Lambda):
            lambdas.update(id(n) for n in ast.walk(node.body))
    out: Set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.MatchClass):
            out.update(node.kwd_attrs)      # `case object(loud=fn)` reads the attribute `loud` and binds it
            continue
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            name = node.id
        elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
            name = node.attr
        else:
            continue
        if id(node) not in called or id(node) in lambdas:
            out.add(name)
    # a text that spells a name (`'rank'`, `'shapes.loud'`) may be looked up by it (`getattr(w, 'rank')`,
    # `operator.methodcaller('run')`, `object.__getattribute__`), which reads that name as a value without a Name
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and _DOTTED_NAME.fullmatch(node.value):
            out.add(node.value.rsplit(".", 1)[-1])
    # an import binds a value too: in a class body it binds a class attribute, and under another name (`as`) it binds
    # a name the function does not have, a special one among them
    in_class: Set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            stack = list(node.body)
            while stack:
                child = stack.pop()
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                    continue
                in_class.add(id(child))
                stack.extend(ast.iter_child_nodes(child))
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                if id(node) in in_class or (alias.asname and alias.asname != alias.name.rsplit(".", 1)[-1]):
                    out.add(alias.name.rsplit(".", 1)[-1])
    return out


def dynamic_code(db, sources: Sources,
                 files: Optional[Iterable[str]] = None) -> Optional[Tuple[str, str, Optional[str]]]:
    """(reason, `file:line:col`, what) of the first node in the project the reflection allowlist does not allow
    (`walkrules.reflection`, reason `dynamic_code`, what it reaches), or of the first node of a kind the walk has no
    rule for (`walkrules.WALK_RULES`, reason `unsupported_construct`, the kind), or None. A file that cannot be read
    is taken to hold one. A name is read as the index resolves it, so `import sys as s` and `s.modules` is
    `sys.modules`. `files`, when given, are the indexed files read (a contract statement reads them outside the test
    roots); else every indexed file."""
    resolved: Dict[str, Dict[Tuple[int, int], str]] = {}
    for file, line, col, target in db.execute(
            "SELECT file, line, col, target FROM edges WHERE tier = 'saved' AND kind = 'references'"
            " AND outside IS NOT NULL AND target IS NOT NULL"):
        resolved.setdefault(file, {})[(line, col or 0)] = target
    known = {m for (m,) in db.execute("SELECT module FROM files WHERE tier = 'saved'")}
    tops = {m.split(".")[0] for m in known}
    tails = {".".join(m.split(".")[i:]) for m in known for i in range(1, m.count(".") + 1)}

    def is_project_module(dotted: str) -> bool:
        """An import of project code: a module of the index or a package above one, or the end of a module's name
        (the program may run with that module's directory on the path) unless it may also be the standard
        library's, which the outside allowlist then reads."""
        if not dotted:
            return False
        if dotted in known or dotted.split(".")[0] in tops:
            return True
        return dotted in tails and dotted.split(".")[0] not in sys.stdlib_module_names

    found = startup_files(sources.repo)
    if found:                       # code the interpreter runs at startup, before any project code
        return ("unsupported_construct", f"{found[0]}:0:0", "startup file")
    modules = {m: (f, f.endswith("__init__.py")) for m, f in db.execute(
        "SELECT module, file FROM files WHERE tier = 'saved'")}
    project = projectnames.ProjectNames(modules, sources.tree, is_project_module)
    module_of = {f: m for m, (f, _) in modules.items()}
    shadowed = _shadowing(db)
    if shadowed:                    # a project module an import of the standard library or listed code may load
        return ("unsupported_construct", f"{shadowed[0]}:0:0", f"module shadows {shadowed[1]}")
    listed = [f for (f,) in db.execute("SELECT file FROM files WHERE tier = 'saved' ORDER BY file")]
    for file in (listed if files is None else sorted(set(files) & set(listed))):
        if not file.endswith(".py"):
            continue
        tree = sources.tree(file)
        if tree is None:
            return ("dynamic_code", f"{file}:0:0", None)
        node = walkrules.unsupported(tree)
        if node is not None:          # a node kind the walk has no rule for
            return ("unsupported_construct", f"{file}:{getattr(node, 'lineno', 0)}:{getattr(node, 'col_offset', 0)}",
                    type(node).__name__)
        here = resolved.get(file, {})
        found = walkrules.reflection(tree, lambda name: here.get((name.lineno, name.col_offset)), is_project_module,
                                     project, module_of.get(file))
        if found is not None:
            node, what = found
            return ("dynamic_code", f"{file}:{getattr(node, 'lineno', 0)}:{getattr(node, 'col_offset', 0)}", what)
    return None


def _yields(fn: ast.AST) -> bool:
    """A def's own body holds `yield` or `yield from` (not a nested def's or lambda's)."""
    stack = list(ast.iter_child_nodes(fn))
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.Yield, ast.YieldFrom)):
            return True
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            continue
        stack.extend(ast.iter_child_nodes(node))
    return False


def _calls_at(tree: ast.AST) -> Dict[Tuple[int, int], ast.Call]:
    """Every call of the tree by where the index places it: the line and column of the called name (for an attribute,
    of the attribute's own name)."""
    out: Dict[Tuple[int, int], ast.Call] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Attribute) and func.end_lineno is not None and func.end_col_offset is not None:
                out[(func.end_lineno, func.end_col_offset - len(func.attr))] = node
                out.setdefault((node.lineno, node.col_offset), node)
            else:
                out[(node.lineno, node.col_offset)] = node
    return out


def outside_calls(db, callers: Iterable[str], sources: Sources) -> List[Dict]:
    """The calls of `callers` into outside code that are not pure, whatever they are handed, and those that are pure
    but handed a class of the index (other than by `TAKE_CLASSES`), each as {caller, name, target, file, line, col}.
    Outside code that is not pure may look a function up by a name in a text it is handed or holds (`timeit`,
    `operator.methodcaller`, `cProfile`), or run a method of a value that global state holds (`input` reads
    `sys.stdin`), with constants or nothing handed. A call whose text cannot be read counts."""
    wanted = set(callers)
    classes = {s.rsplit(".", 1)[-1] for (s,) in db.execute(
        "SELECT symbol FROM symbols WHERE tier = 'saved' AND symbol_kind = 'class'")}
    project = {s for (s,) in db.execute("SELECT symbol FROM symbols WHERE tier = 'saved'")} | \
        {m for (m,) in db.execute("SELECT module FROM files WHERE tier = 'saved'")}
    out: List[Dict] = []
    calls: Dict[str, Dict[Tuple[int, int], ast.Call]] = {}
    rows = []
    for file, line, col, subject, name, target, outside, candidates in db.execute(
            "SELECT file, line, col, subject, name, target, outside, candidates FROM edges WHERE tier = 'saved'"
            " AND kind = 'calls'"):
        if subject not in wanted:
            continue
        if outside is not None:
            rows.append((file, line, col, subject, name, target))
        elif target is None:
            # a call the index left without a target, whose candidates are outside code, may run any of them
            try:
                named = [c for c in json.loads(candidates or "[]") if isinstance(c, str)]
            except ValueError:
                named = []
            for candidate in named:
                parts = candidate.split(".")
                if not any(".".join(parts[:i]) in project for i in range(1, len(parts) + 1)):
                    rows.append((file, line, col, subject, name, candidate))
    for file, line, col, subject, name, target in rows:
        if file not in calls:
            tree = sources.tree(file)
            calls[file] = _calls_at(tree) if tree is not None else {}
        node = calls[file].get((line, col))
        if pure(target) and not (target not in TAKE_CLASSES and (node is None or _hands_a_class(node, classes))) and \
                not (target in CLASS_PARAMETERS and _may_give(node, CLASS_PARAMETERS[target])):
            continue
        out.append({"caller": subject, "name": name, "target": target, "file": file, "line": line, "col": col})
    return out


def _may_give(call: ast.Call, parameter: str) -> bool:
    """The call gives the keyword `parameter`, or may through `**`."""
    return any(k.arg in (parameter, None) for k in call.keywords)


def _hands_a_class(call: ast.Call, classes: Set[str]) -> bool:
    """The call is handed, as an argument, a name or attribute whose last name is a class of the index. Code handed a
    class may build it and call any method of what it builds (`json.dumps(o, cls=Encoder)` calls `encode`)."""
    for value in list(call.args) + [k.value for k in call.keywords]:
        if isinstance(value, ast.Starred):
            value = value.value
        last = value.id if isinstance(value, ast.Name) else value.attr if isinstance(value, ast.Attribute) else None
        if last in classes:
            return True
    return False


def import_runs(db, sources: Sources) -> List[Tuple[str, str, str, str]]:
    """What a scope runs by an import or a class statement, which no call names, as (scope, what it runs,
    `file:line:col`, how). A scope is a function or method as the index spells it, a class (its body), or a module (its
    top level code, the caller the index gives a call there). An import of a project module, anywhere (in a function,
    a class body or at the top of a module, absolute or relative, plain, `from` or `*`), runs the top level code of
    that module and of each package above it the first time, so the scope runs each of them (`module import`). A
    class statement runs the class's body where the statement is, so the scope runs the class (`class body`). The
    program may run with any directory on the path (`python tools/main.py` puts `tools` there), so a name the
    statement spells may be every module of the index whose name ends in it after a dot (`import boot` may be
    `tools.boot`). A star import of a package imports the submodules its `__all__` names, so it may run every
    submodule of that package. An import may also call project code through the import system's hooks
    (`sys.meta_path`), which reach them only through names `dynamic_code` reads."""
    modules = dict(db.execute("SELECT file, module FROM files WHERE tier = 'saved'"))
    known = set(modules.values())
    packages = {m for f, m in modules.items() if f.endswith("__init__.py")}
    tails: Dict[str, Set[str]] = {}        # a dotted name -> the modules whose name ends in it after a dot
    for module in known:
        parts = module.split(".")
        for i in range(1, len(parts)):
            tails.setdefault(".".join(parts[i:]), set()).add(module)
    out: List[Tuple[str, str, str, str]] = []
    for file, module in sorted(modules.items()):
        if not file.endswith(".py"):
            continue
        tree = sources.tree(file)
        if tree is None:
            continue                  # a file that cannot be read reads `unknown` (`dynamic_code`)
        package = module if file.endswith("__init__.py") else module.rpartition(".")[0]

        def runs(node: ast.AST) -> List[str]:
            names: List[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            else:
                base = node.module or ""
                if node.level:
                    parts = package.split(".") if package else []
                    if node.level - 1 > len(parts):
                        return []
                    parts = parts[:len(parts) - (node.level - 1)]
                    base = ".".join(p for p in parts + ([node.module] if node.module else []) if p)
                names = [base] + [f"{base}.{alias.name}" if base else alias.name for alias in node.names
                                  if alias.name != "*"]
            found = []
            for name in names:
                parts = name.split(".")
                for i in range(1, len(parts) + 1):
                    prefix = ".".join(parts[:i])
                    # the module as the index names it, or one whose name ends in it: the program may run with the
                    # importing file's own directory, or any other, on the path (`python tools/main.py`)
                    for module in [prefix] + sorted(tails.get(prefix, ())):
                        if module in known and module not in found:
                            found.append(module)
            if isinstance(node, ast.ImportFrom) and any(alias.name == "*" for alias in node.names):
                # a star import of a package imports the submodules its `__all__` names: every submodule may run
                for name in list(found):
                    if name in packages:
                        found += [m for m in sorted(known) if m.startswith(name + ".") and m not in found]
            return found

        def visit(node: ast.AST, scope: str) -> None:
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    visit(child, f"{scope}.{child.name}")
                elif isinstance(child, ast.ClassDef):
                    inner = f"{scope}.{child.name}"
                    out.append((scope, inner, f"{file}:{child.lineno}:{child.col_offset}", "class body"))
                    visit(child, inner)
                elif isinstance(child, (ast.Import, ast.ImportFrom)):
                    for name in runs(child):
                        out.append((scope, name, f"{file}:{child.lineno}:{child.col_offset}", "module import"))
                else:
                    visit(child, scope)

        visit(tree, module)
    return out
