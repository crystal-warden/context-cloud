# SPDX-License-Identifier: Apache-2.0
"""The node kinds the reach walks have a rule for, as an allowlist.

`reaches` reads every project file for what its rules need: the calls the index records, the names and attributes
read as values, the texts that spell a name, the imports, the class statements, and what reflection may reach
(contextcloud/implicit.py). A rule covers only the kinds of node it was written for. So every node kind of the
running Python's `ast` module is named in `WALK_RULES` with the rule that covers it, and a file that holds a node of
any other kind (one a later Python adds) makes every answer that would be `no` read `unknown`
(`unsupported_construct`, with the kind named), since every `no` rests on every indexed file. The rules, with what each
covers and why:

  call          A call. The index records a call in every position (an argument, a default, a decorator, a class
                base or keyword, an f string, a comprehension, a `match`, a `with`, an `except`), and both walks follow
                it, and a call that looks its function up by name takes every function of that name.
  name          A name read, stored or deleted. A name read as a value makes every function of its last name
                implicitly run, and a name the index resolves to outside code or a builtin is read by the reflection
                allowlist (`implicit.dynamic_code`).
  attribute     An attribute read, stored or deleted. A special attribute or one of a frame, a traceback, a
                generator, a coroutine, a code object or a cell is read by the reflection allowlist, an attribute of
                outside code by the outside names allowlist, and any other runs what its object holds under that
                name, which the name lookup and value rules take.
  text          A constant. A text that spells a dotted name reads its last name as a value, and a text that spells
                a reflective name reads `unknown`. Any other constant runs nothing.
  match keyword A class pattern of `match`. Its keywords read those attributes of the subject as values. Its class is
                a name or attribute, read by those rules.
  binding       A def, a class, a parameter, `global`, `nonlocal`, a walrus, a type parameter, a capture or star
                pattern, a keyword argument's name, a `with` or `except` target, a comprehension clause. Each binds a
                name to a value an expression gives, which the other rules read. A def and a class are also walked as
                scopes (a class statement runs its body).
  import        An import. It runs the module's top level code (`implicit.import_runs`), binds names the walk reads,
                and an import of outside code is read by the outside names allowlist.
  construct     An operator, a comparison, a subscript, a slice, a display, a comprehension, a conditional, an f
                string's parts, `await`, `yield`, `yield from`, a lambda, an assignment, an augmented assignment,
                `del`, `raise`, `assert`, `if`, `while`, `for`, `with`, `try`, `match` and its other patterns,
                `return`, an expression statement, `pass`, `break`, `continue`, a starred value, and a module. Each
                runs only special methods and protocol names of its operands, which are implicitly run, and what its
                children run, which the other rules read.
  lazy          A `type` alias statement. Its value runs only when `__value__` is read, which the reflection
                allowlist reads `unknown`.
  token         An operator, comparison, boolean or unary token, an expression context, a type comment. It holds no
                code.
  abstract      A base class of the node kinds. The parser never makes one.
  deprecated    A deprecated alias the parser no longer makes (`Index`, `ExtSlice`, `Suite`, `Param`, `AugLoad`,
                `AugStore`, the constant aliases).
"""
from __future__ import annotations

import ast
import functools
from typing import Dict, Optional, Tuple

_TOKENS = ("Add", "Sub", "Mult", "MatMult", "Div", "Mod", "Pow", "LShift", "RShift", "BitOr", "BitXor", "BitAnd",
           "FloorDiv", "And", "Or", "Invert", "Not", "UAdd", "USub", "Eq", "NotEq", "Lt", "LtE", "Gt", "GtE", "Is",
           "IsNot", "In", "NotIn", "Load", "Store", "Del", "TypeIgnore")
_CONSTRUCTS = ("BinOp", "UnaryOp", "BoolOp", "Compare", "Subscript", "Slice", "Dict", "Set", "List", "Tuple",
               "ListComp", "SetComp", "DictComp", "GeneratorExp", "IfExp", "JoinedStr", "FormattedValue", "Await",
               "Yield", "YieldFrom", "Lambda", "Assign", "AugAssign", "AnnAssign", "Delete", "Raise", "Assert", "If", "While",
               "For", "AsyncFor", "With", "AsyncWith", "Try", "TryStar", "Match", "match_case", "MatchValue",
               "MatchSingleton", "MatchSequence", "MatchMapping", "MatchOr", "Return", "Expr", "Pass", "Break",
               "Continue", "Starred", "Module", "Interactive", "Expression", "FunctionType")
_BINDINGS = ("FunctionDef", "AsyncFunctionDef", "ClassDef", "arg", "arguments", "Global", "Nonlocal", "NamedExpr",
             "TypeVar", "ParamSpec", "TypeVarTuple", "MatchAs", "MatchStar", "keyword", "withitem", "ExceptHandler",
             "comprehension")
_ABSTRACT = ("AST", "mod", "stmt", "expr", "expr_context", "boolop", "operator", "unaryop", "cmpop", "excepthandler",
             "pattern", "type_ignore", "type_param", "slice")
_DEPRECATED = ("Index", "ExtSlice", "Suite", "Param", "AugLoad", "AugStore", "Num", "Str", "Bytes", "NameConstant",
               "Ellipsis", "_ast_Ellipsis")

# node kind -> the rule that covers it (the module docstring says what each covers); any other kind reads `unknown`
WALK_RULES: Dict[str, str] = {
    **{kind: "token" for kind in _TOKENS},
    **{kind: "construct" for kind in _CONSTRUCTS},
    **{kind: "binding" for kind in _BINDINGS},
    **{kind: "abstract" for kind in _ABSTRACT},
    **{kind: "deprecated" for kind in _DEPRECATED},
    "Call": "call", "Name": "name", "Attribute": "attribute", "Constant": "text", "MatchClass": "match keyword",
    "Import": "import", "ImportFrom": "import", "alias": "import", "TypeAlias": "lazy",
}


def unsupported(tree: ast.AST):
    """The first node of `tree` whose kind has no rule, or None."""
    for node in ast.walk(tree):
        if type(node).__name__ not in WALK_RULES:
            return node
    return None


# ---------------------------------------------------------------- reflection, by allowlist
#
# A file reads as free of reflection only when every name it reads and every attribute it loads is one these lists
# allow. A value is reached in Python only by a name, an attribute, a subscript of a value so reached, or outside code.
# So the rule reads each of them:
#   a builtin name     any builtin but `UNSAFE_BUILTINS`, which run text or hand out a namespace
#   a special name     a dunder name only from `SAFE_NAMES` (`__name__`, `__file__`), never `__builtins__` or `__spec__`
#   an outside name    an import of outside code, or a name or attribute chain the index resolves to outside code, only
#                      when `outside_allowed` allows it: a module of `OUTSIDE_MODULES` (its public names but those
#                      excluded, `main` and any private name) or a name of `OUTSIDE_NAMES`. An outside module read as
#                      a value (not the head of an attribute) is not allowed, nor a store into outside code's state
#                      of anything but a constant (`sys.stdin = Stdin()`, `json._default_encoder = ...`).
#   a special attribute  a dunder attribute only from `SAFE_DUNDERS` (special methods, which are implicitly run, and
#                      plain data such as `__name__`, `__mro__`), never `__dict__`, `__globals__`, `__self__`,
#                      `__getstate__`, `__setattr__` or another of `UNSAFE_DUNDERS`
#   a frame attribute  never one of `FRAME_ATTRIBUTES`, the attributes of a frame, a traceback, a generator, a
#                      coroutine, a code object or a cell that lead to a frame or a namespace
#   a text             never one that holds an unsafe dunder or a frame attribute as a word, since a lookup by text
#                      (`getattr(f, '__globals__')`) reaches it with no attribute node
#   a lookup function  `getattr`, `attrgetter`, `methodcaller` only called, with constant names
# Any other attribute is a plain name on a value, which runs only what the value holds under that name: the name lookup
# and value rules take that. The lists are closed: the special and frame names are fixed by the language and taken
# from the running Python, and an outside name not listed is refused, so a module, a name or an alias nobody read
# reads `unknown`.
import builtins as _builtins_module
import types as _types

UNSAFE_BUILTINS = frozenset({"exec", "eval", "compile", "__import__", "globals", "locals", "vars", "dir", "breakpoint",
                             "help", "__build_class__", "__loader__", "__spec__", "__builtins__"})
LOOKUP_NAMES = frozenset({"getattr", "attrgetter", "methodcaller"})
SAFE_NAMES = frozenset({"__name__", "__file__", "__doc__", "__package__", "__debug__", "__qualname__", "__module__",
                        "__class__", "__annotations__", "__all__", "__version__", "__path__"})
UNSAFE_DUNDERS = frozenset({"__getattribute__", "__getattr__", "__setattr__", "__delattr__", "__dir__", "__getstate__",
                            "__setstate__", "__reduce__", "__reduce_ex__", "__subclasses__", "__dict__", "__globals__",
                            "__builtins__", "__self__", "__code__", "__closure__", "__traceback__", "__loader__",
                            "__spec__", "__import__", "__build_class__", "__getnewargs__", "__getnewargs_ex__",
                            "__value__"})
_EXTRA_DUNDERS = ("__enter__", "__exit__", "__aenter__", "__aexit__", "__await__", "__aiter__", "__anext__",
                  "__fspath__", "__missing__", "__length_hint__", "__set_name__", "__class_getitem__", "__prepare__",
                  "__instancecheck__", "__subclasscheck__", "__get__", "__set__", "__delete__", "__post_init__",
                  "__copy__", "__deepcopy__", "__round__", "__trunc__", "__floor__", "__ceil__", "__index__",
                  "__bytes__", "__complex__", "__buffer__", "__release_buffer__", "__match_args__", "__slots__",
                  "__wrapped__", "__all__", "__version__", "__path__", "__file__", "__annotations__",
                  "__mro_entries__", "__orig_bases__", "__parameters__", "__args__", "__origin__", "__func__",
                  "__defaults__", "__kwdefaults__", "__cause__", "__context__", "__suppress_context__", "__notes__",
                  "__objclass__", "__text_signature__", "__type_params__", "__dataclass_fields__", "__bool__",
                  "__call__", "__del__", "__iter__", "__next__", "__reversed__", "__contains__", "__len__",
                  "__getitem__", "__setitem__", "__delitem__")
_DUNDER_HOLDERS = (object, int, float, complex, str, bytes, bytearray, list, tuple, dict, set, frozenset, type,
                   _types.FunctionType, BaseException, property, range, slice, memoryview, _types.GeneratorType,
                   _types.ModuleType, staticmethod, classmethod)
SAFE_DUNDERS = frozenset({n for t in _DUNDER_HOLDERS for n in dir(t) if n.startswith("__") and n.endswith("__")}
                         | set(_EXTRA_DUNDERS) | SAFE_NAMES) - UNSAFE_DUNDERS


def _frame_attributes() -> frozenset:
    def gen():
        yield 1

    async def coro():
        pass

    async def agen():
        yield 1

    holders = [_types.FrameType, _types.TracebackType, _types.GeneratorType, _types.CoroutineType,
               _types.AsyncGeneratorType, _types.CodeType, _types.CellType]
    names = {n for t in holders for n in dir(t) if n.startswith(("f_", "tb_", "gi_", "cr_", "ag_", "co_"))}
    return frozenset(names | {"cell_contents"})


FRAME_ATTRIBUTES = _frame_attributes()

# outside modules whose public names a project file may read, with the names each one keeps out: none of them runs a
# text, looks a name up, hands out a namespace or a frame, or keeps a value other outside code calls later by a plain
# name, but those named
OUTSIDE_MODULES = {
    "__future__": (), "math": (), "cmath": (), "numbers": (), "decimal": (), "fractions": (), "statistics": (),
    "random": (), "secrets": (), "itertools": (), "operator": (), "heapq": (), "bisect": (), "array": (),
    "collections": (), "collections.abc": (), "abc": (), "enum": (), "dataclasses": (), "contextlib": (),
    "functools": ("singledispatch", "singledispatchmethod"), "typing": ("get_type_hints",), "copy": (),
    "re": (), "string": ("Formatter",), "textwrap": (), "difflib": (), "unicodedata": (), "keyword": (),
    "shlex": (), "pprint": (), "reprlib": (), "json": (), "csv": (), "struct": (), "binascii": (), "base64": (),
    "hashlib": (), "hmac": (), "zlib": (), "gzip": (), "bz2": (), "lzma": (), "zipfile": (), "tarfile": (),
    "uuid": (), "time": (), "datetime": (), "calendar": (), "zoneinfo": (), "locale": (), "io": (),
    "os": (), "os.path": (), "posixpath": (), "ntpath": (), "pathlib": (), "glob": (), "fnmatch": (),
    "shutil": (), "tempfile": (), "stat": (), "errno": (), "platform": (), "getpass": (), "subprocess": (),
    "signal": (), "atexit": (), "threading": ("settrace", "setprofile", "settrace_all_threads",
                                               "setprofile_all_threads"),
    "queue": (), "weakref": (), "warnings": (), "logging": ("config", "setLoggerClass", "setLogRecordFactory"),
    "logging.handlers": (), "argparse": (), "traceback": (), "socket": (), "select": (), "selectors": (),
    "ssl": (), "sqlite3": (), "urllib.parse": (), "html": (), "html.parser": (),
}
# single names of outside modules that are not allowed whole
OUTSIDE_NAMES = frozenset({
    "sys.argv", "sys.exit", "sys.stdout", "sys.stderr", "sys.stdin", "sys.path", "sys.platform", "sys.version",
    "sys.version_info", "sys.executable", "sys.maxsize", "sys.byteorder", "sys.getrecursionlimit",
    "sys.setrecursionlimit", "sys.getsizeof", "sys.flags", "sys.implementation", "sys.float_info", "sys.int_info",
    "sys.exc_info", "sys.exception", "sys.getdefaultencoding", "sys.getfilesystemencoding", "sys.intern",
    "sys.prefix", "sys.base_prefix", "sys.exec_prefix", "sys.hexversion", "sys.stdlib_module_names",
    "sys.builtin_module_names", "sys.orig_argv", "sys.maxunicode", "sys.api_version", "sys.dont_write_bytecode",
    "sys.is_finalizing", "sys.getrefcount", "sys.getswitchinterval", "sys.setswitchinterval", "sys.thread_info",
    "sys.warnoptions", "os.environ",
})


def outside_allowed(dotted: str) -> bool:
    """A project file may read the outside name `dotted` (a module, or a name of one, as the index resolves it)."""
    if dotted.startswith("builtins."):
        rest = dotted[len("builtins."):].split(".")
        return rest[0] not in UNSAFE_BUILTINS and not any(p.startswith("_") and not (p.startswith("__") and
                                                                                     p in SAFE_DUNDERS) for p in rest)
    parts = dotted.split(".")
    for i in range(len(parts), 0, -1):
        if ".".join(parts[:i]) in OUTSIDE_NAMES:
            return True
    for i in range(len(parts), 0, -1):
        module = ".".join(parts[:i])
        if module in OUTSIDE_MODULES:
            rest = parts[i:]
            if rest and rest[0] in OUTSIDE_MODULES[module]:
                return False
            if any(p == "main" or (p.startswith("_") and p not in SAFE_DUNDERS) for p in rest):
                return False
            return _steps_allowed(module, rest)
    return False


@functools.lru_cache(maxsize=None)
def is_module_value(dotted: str) -> bool:
    """The outside name `dotted` is a module on the running Python. A module read as a value hands out every module
    it imports (`os.path.os`), so no chain may end at one."""
    import importlib
    import types
    try:
        return isinstance(importlib.import_module(dotted), types.ModuleType)
    except Exception:   # noqa: BLE001
        pass
    parent, _, last = dotted.rpartition(".")
    try:
        return bool(parent) and isinstance(getattr(importlib.import_module(parent), last), types.ModuleType)
    except Exception:   # noqa: BLE001
        return False


def _steps_allowed(module: str, rest) -> bool:
    """Each step of `rest` below the listed `module`, resolved on the running Python, is a name the module itself
    gives: never a module it imports (`os.sys`, `gzip.builtins`, `dataclasses.inspect`), which the lists name on their
    own or leave out, and never an unsafe builtin under another spelling. A step the running Python lacks is not
    allowed."""
    import importlib
    import types
    try:
        value = importlib.import_module(module)
    except Exception:   # noqa: BLE001 - a module this Python lacks allows nothing
        return False
    unsafe = {id(getattr(_builtins_module, n)) for n in UNSAFE_BUILTINS if hasattr(_builtins_module, n)}
    for part in rest:
        try:
            value = getattr(value, part)
        except Exception:   # noqa: BLE001
            return False
        if isinstance(value, types.ModuleType) or id(value) in unsafe or not _fixed(value):
            return False
    return True


def _fixed(value) -> bool:
    """A value a chain may name: a function, method or class (whose attributes a store would change, which the store
    rule reads), a `typing` form that refuses a new attribute, or an immutable constant. A mutable value an outside module
    holds (`warnings.filters`, `logging.root`, `copy.dispatch_table`) is state other outside code reads later, and a
    method call on it (`warnings.filters.insert`) stores into it, so a chain may not name it. The constants are closed
    by exact type: `IMMUTABLE_TYPES` are built in types whose instances hold no attributes and no other value that can
    change (a test sets an attribute on a sample of each and expects it refused), and a subclass of one is not
    accepted, since its instances may (an enum member, a `tzinfo` subclass, a flag)."""
    import inspect
    if inspect.isroutine(value) or inspect.isclass(value) or isinstance(value, (staticmethod, classmethod, property)):
        return True
    if type(value).__module__ == "typing" and _refuses_attributes(value):
        return True
    if type(value) in (tuple, frozenset):
        return all(_fixed(v) for v in value)
    return type(value) in IMMUTABLE_TYPES


def _refuses_attributes(value) -> bool:
    """`value` refuses a new attribute (tried on the value in this process, and taken back if it took it)."""
    try:
        setattr(value, "contextcloud_probe", None)
    except Exception:   # noqa: BLE001
        return True
    try:
        delattr(value, "contextcloud_probe")
    except Exception:   # noqa: BLE001
        pass
    return False


def _immutable_types() -> tuple:
    import datetime
    import re as _re
    return (int, float, complex, str, bytes, bool, type(None), range, _re.Pattern, datetime.timezone, datetime.date,
            datetime.time, datetime.datetime, datetime.timedelta)


IMMUTABLE_TYPES = _immutable_types()


_WORD = __import__("re").compile(r"[A-Za-z_]\w*")


def _text_words(value) -> set:
    text = value.decode("latin-1") if isinstance(value, bytes) else value
    return set(_WORD.findall(text))


def _unsafe_name(name: str) -> bool:
    """A name no project file may read under any spelling: an unsafe or unlisted special name, a frame attribute, an
    unsafe builtin, or a lookup function."""
    if name.startswith("__") and name.endswith("__") and name not in SAFE_DUNDERS:
        return True
    return name in FRAME_ATTRIBUTES or name in UNSAFE_BUILTINS


def _chain(node: ast.AST):
    """The Name an attribute chain starts from and the attribute names after it, or (None, [])."""
    attrs = []
    while isinstance(node, ast.Attribute):
        attrs.append(node.attr)
        node = node.value
    return (node, list(reversed(attrs))) if isinstance(node, ast.Name) else (None, [])


def reflection(tree: ast.AST, outside_of, is_project_module, project=None,
               module: Optional[str] = None) -> Optional[Tuple[ast.AST, str]]:
    """The first node of `tree` the reflection allowlist does not allow, with what it reaches, or None.
    `outside_of(name_node)` is the outside name the index resolves a Name to (None for project code, a local or an
    unresolved name), and `is_project_module(dotted)` says whether an import names project code. `project`
    (`projectnames.ProjectNames`) and the file's own `module` name let an attribute chain that starts at project code
    (a module, a package or a class) be read as the outside chain it hands out, step by step, and refused when it
    cannot be resolved."""
    parents = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[id(child)] = node
    called = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    for node in ast.walk(tree):
        # an import in a class body binds a class attribute, which an instance, a subclass or an alias of the class hands
        # out, so a module an import binds reaches a value without a name read
        if isinstance(node, ast.ClassDef):
            stack = list(node.body)
            while stack:
                child = stack.pop()
                if isinstance(child, (ast.Import, ast.ImportFrom)):
                    return child, "an import in a class body"
                if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                    stack.extend(ast.iter_child_nodes(child))
    bound: Dict[str, str] = {}             # a name an import of outside code binds in this file -> what it names
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            # every name an import spells, of project code or not, relative or not, is read by the special, frame and
            # builtin lists (`from shapes import __dict__` hands out the module's namespace)
            for alias in node.names:
                for part in alias.name.split("."):
                    if _unsafe_name(part):
                        return node, part
        if isinstance(node, ast.Import):
            for alias in node.names:
                if not is_project_module(alias.name):
                    if not (outside_allowed(alias.name) or
                            any(n.startswith(alias.name + ".") for n in OUTSIDE_NAMES)):
                        return node, f"import {alias.name}"
                    bound[alias.asname or alias.name.split(".")[0]] = alias.name if alias.asname else \
                        alias.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom) and not node.level and not is_project_module(node.module or ""):
            for alias in node.names:
                if alias.name == "*":
                    if (node.module or "") not in OUTSIDE_MODULES or OUTSIDE_MODULES[node.module or ""]:
                        return node, f"from {node.module} import *"
                    continue
                full = f"{node.module}.{alias.name}"
                if not outside_allowed(full) or (alias.name in LOOKUP_NAMES and alias.asname not in (None, alias.name)):
                    return node, f"from {node.module} import {alias.name}"
                bound[alias.asname or alias.name] = full

    heads: Dict[str, list] = {}            # a name this file binds to project code -> what it may be
    if project is not None and module is not None:
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                for local, values in project.import_values(node, module).items():
                    if local == "*":
                        continue
                    if isinstance(node, ast.Import) and not any(v[0] == "module" for v in values):
                        continue
                    if any(v[0] == "unknown" for v in values):
                        return node, f"an import of {local} that cannot be resolved"
                    heads.setdefault(local, []).extend(v for v in values if v[0] != "outside")
                    gave = {v[1] for v in values if v[0] == "outside"}
                    if isinstance(node, ast.ImportFrom) and gave:
                        if len(gave) > 1:
                            return node, f"an import of {local} that names {sorted(gave)[0]} and others"
                        bound[local] = gave.pop()

    def outside(name: ast.Name) -> Optional[str]:
        return outside_of(name) or bound.get(name.id)

    def stored(node: ast.AST) -> bool:
        parent = parents.get(id(node))
        while isinstance(parent, (ast.Tuple, ast.List, ast.Starred)):
            parent = parents.get(id(parent))
        if isinstance(parent, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            return not isinstance(parent.value, ast.Constant)
        return isinstance(parent, ast.Delete) and isinstance(node, ast.Attribute)

    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            if node.id in UNSAFE_BUILTINS or (node.id.startswith("__") and node.id.endswith("__") and
                                              node.id not in SAFE_DUNDERS):
                return node, node.id
            if node.id in LOOKUP_NAMES and isinstance(node.ctx, ast.Load) and id(node) not in called:
                return node, node.id               # a lookup function handed on, run later under another name
            target = outside(node)
            if not target and isinstance(node.ctx, ast.Load) and not isinstance(parents.get(id(node)), ast.Attribute):
                for value in heads.get(node.id, ()):
                    if value[0] == "module":
                        return node, f"the module {value[1]} read as a value"
            if target and isinstance(node.ctx, ast.Load) and not isinstance(parents.get(id(node)), ast.Attribute):
                if target in OUTSIDE_MODULES or target.split(".")[0] in ("sys", "builtins") and \
                        target in ("sys", "builtins") or not outside_allowed(target) or is_module_value(target):
                    return node, target            # an outside module, or a name not allowed, read as a value
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__") and node.attr.endswith("__") and node.attr not in SAFE_DUNDERS:
                return node, node.attr
            if node.attr in FRAME_ATTRIBUTES:
                return node, node.attr
            head, attrs = _chain(node)
            target = outside(head) if head is not None else None
            if target:
                dotted = ".".join([target] + attrs)
                if not outside_allowed(dotted):
                    return node, dotted
                if not (isinstance(parents.get(id(node)), ast.Attribute) and parents[id(node)].value is node) and \
                        is_module_value(dotted):
                    return node, dotted            # a module read as a value hands out every module it imports
                if isinstance(node.ctx, (ast.Store, ast.Del)) and stored(node):
                    return node, f"a store into {dotted}"
            elif head is not None and head.id in heads and not (
                    isinstance(parents.get(id(node)), ast.Attribute) and parents[id(node)].value is node):
                reached = project.refusal(heads[head.id], attrs, isinstance(node.ctx, (ast.Store, ast.Del)) and
                                          stored(node))
                if reached:
                    return node, reached
        elif isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store):
            head, attrs = _chain(node.value) if isinstance(node.value, ast.Attribute) else \
                ((node.value, []) if isinstance(node.value, ast.Name) else (None, []))
            target = outside(head) if head is not None else None
            if target and stored(node):
                return node, f"a store into {'.'.join([target] + attrs)}[...]"
        elif isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
            words = _text_words(node.value)
            bad = words & (UNSAFE_DUNDERS | FRAME_ATTRIBUTES)
            if bad:
                return node, sorted(bad)[0]
        elif isinstance(node, ast.Call) and _computed_lookup(node):
            return node, "a lookup by a computed name"
        elif isinstance(node, ast.MatchClass):
            for name in node.kwd_attrs:          # `case object(__dict__=ns)` reads that attribute of the subject
                if _unsafe_name(name):
                    return node, name
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names = [t.id if isinstance(t, ast.Name) else t.attr if isinstance(t, ast.Attribute) else None
                     for t in targets]
            if "__match_args__" in names and not _constant_texts(node.value):
                return node, "a computed __match_args__"   # a class pattern then reads an attribute by that name
    return None


def _constant_texts(value) -> bool:
    """A tuple or list of string constants (`__match_args__ = ('x', 'y')`)."""
    return isinstance(value, (ast.Tuple, ast.List)) and all(
        isinstance(e, ast.Constant) and isinstance(e.value, str) for e in value.elts)


def _computed_lookup(call: ast.Call) -> bool:
    """`getattr(x, name)` with a name that is not a constant string, or `operator.attrgetter` or `methodcaller` with
    one."""
    func = call.func
    name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None
    if name == "getattr":
        names = call.args[1:2]
    elif name in ("attrgetter", "methodcaller"):
        names = call.args[:1] if name == "methodcaller" else call.args
    else:
        return False
    return not names or any(not (isinstance(n, ast.Constant) and isinstance(n.value, str)) for n in names) or \
        any(isinstance(a, ast.Starred) for a in call.args)
