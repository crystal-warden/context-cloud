"""Value flow: which project functions can arrive at a call through a value, and how sure the index is.

A call through a value is a call whose callee is a name, a parameter, an attribute or a subscript holding a value
rather than naming a definition: `fn()` for a parameter `fn`, `self.cb()`, `handlers["a"]()`, `make()()`. Context
Cloud's call graph records most of them as unknown with no candidate. This module answers, for each one, the set of the
project's functions that can arrive there, with a certainty and, for every target, a witness: the chain of flows from
the source to the call, each with its file and line. The rules are described in docs/value-flow.md.

**Sources.** A reference to a function, a method, a bound method (`self.m`, read through `self` in a method of the
class), a lambda or a nested function; `functools.partial` of one; a function a decorator hands back, when Context
Cloud resolves the decorator to project code (the decorator's own flows then say what it returns) or it is
`staticmethod`, `classmethod` or `functools.wraps(...)`.

**Flows.** An argument to a parameter at a call site Context Cloud certified (and at a call through a value this
module resolved, at that call's certainty); an assignment to a local or a module name; a function's return; a store
to and a load from an attribute of `self` in one class; a parameter's default; a closure's captured name; a store to
and a load from a dict, list or tuple indexed by a constant.

**Certainty.** A call is `certain` when every value that can arrive starts at a visible project source and passes only
through certified edges, and none passes through code outside the project, `getattr` or `setattr` with a computed
name, `*args` or `**kwargs`, an index that is not a constant, a global rebound elsewhere, or `eval` and `exec`;
`likely` when the only gap is a container indexed by a constant that has more than one store; `unknown` otherwise,
with the reason (`REASONS`). A path is never more certain than its weakest edge: a target's certainty is the lowest
of the edges on its chain.

The analysis is flow insensitive (every store to a holder may be what a load reads), so a `certain` set is complete,
not exact: a target in it can arrive, by some order of the program's statements, and nothing outside it can. Where
the parameters of a function come from is complete only when every way the function can be called is seen: it never
reaches code outside the project or a place the analysis does not follow, no call Context Cloud could not resolve
names it, it is not a special method called by an operator, and its class has no base outside the project. Otherwise
its parameters are unknown with the reason.

Assumptions, as for the call graph (README, "What certain means"): the code is as indexed, no code outside the index
patches what it reads, and in addition a `setattr` with a computed name on an object the analysis cannot place (not a
module, a class or `self`) does not store one of the project's functions where a call reads it.

The work is two passes. `extract` reads one file's syntax tree (Python's `ast`, no Jedi) into flows over named
holders, cached in `value_facts` by the file's hash. `solve` joins every file's flows with Context Cloud's certified
call edges and decorators, runs them to a fixed point and writes one `value_calls` row per call through a value.
`ValueFlow` reads those rows: a query is a lookup.
"""
from __future__ import annotations

import ast
import hashlib
import json
import sqlite3
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple

from contextcloud import sourcetext
from contextcloud.escape_kinds import OBJECT_PROTOCOLS, callee_object_kind, patch_target

VERSION = 5

VALUE_SCHEMA = """
-- Value flow (contextcloud/valueflow.py, docs/value-flow.md): one file's flows read off its syntax tree, kept by its hash
CREATE TABLE IF NOT EXISTS value_facts (
  file    TEXT NOT NULL,
  tier    TEXT NOT NULL,
  sha256  TEXT NOT NULL,
  version INTEGER NOT NULL,
  facts   TEXT NOT NULL,
  PRIMARY KEY (file, tier)
);
-- One row per call through a value: the call's span (as the interpreter reports a CALL), Context Cloud's own key for it
-- (the callee's last name, in characters; NULL for a subscript or a call), the project functions that can arrive, the
-- certainty and its reason, and per target the witness (the chain of flows, each with file and line).
CREATE TABLE IF NOT EXISTS value_calls (
  file          TEXT NOT NULL,
  tier          TEXT NOT NULL,
  line          INTEGER NOT NULL,
  col           INTEGER NOT NULL,
  end_line      INTEGER NOT NULL,
  end_col       INTEGER NOT NULL,
  name_line     INTEGER,
  name_col      INTEGER,
  caller        TEXT,
  form          TEXT NOT NULL,
  callee        TEXT NOT NULL,
  certainty     TEXT NOT NULL CHECK (certainty IN ('certain', 'likely', 'unknown')),
  reason        TEXT NOT NULL,
  detail        TEXT,
  targets       TEXT NOT NULL,
  witness       TEXT NOT NULL,
  cc_resolution TEXT,
  PRIMARY KEY (file, tier, line, col, end_line, end_col)
);
CREATE INDEX IF NOT EXISTS value_calls_name ON value_calls (file, tier, name_line, name_col);
CREATE INDEX IF NOT EXISTS value_calls_caller ON value_calls (caller, tier);
"""

# One certainty (certainty.py, spine): the ranks, their names and the reasons are the spine's, read here.
from contextcloud.certainty import CERTAIN, LIKELY, NAMES, REASONS, UNKNOWN  # noqa: E402
from contextcloud.certainty import ORDER as _ORDER  # noqa: E402
from contextcloud.certainty import rank as _certainty_rank  # noqa: E402
MAX_VALUES = 100        # values one holder carries before it is unknown

# Builtins that look at a value without calling it or keeping it.
HARMLESS = {
    "builtins.isinstance", "builtins.issubclass", "builtins.callable", "builtins.id", "builtins.hash", "builtins.len",
    "builtins.repr", "builtins.str", "builtins.print", "builtins.hasattr", "builtins.type", "builtins.bool",
    "builtins.ascii", "builtins.format", "builtins.dir", "inspect.isfunction", "inspect.ismethod",
    "inspect.iscoroutinefunction", "inspect.signature", "inspect.getattr_static",
}
# contextlib.contextmanager: the wrapper calls the generator function with the call's arguments when it is called
# (Lib/contextlib.py _GeneratorContextManager.__init__); a with statement on its result reads what the generator yields
TRANSPARENT_DECORATORS = {"builtins.staticmethod", "builtins.classmethod", "contextlib.contextmanager"}

# Containers: the methods of the builtin containers, by what
# they do with their container's elements. A call of one on a known container is followed; on anything else it is the
# call it was before (a call into outside code, or one the call graph did not certify).
CONTAINER_STORE_ONE = {"append": 0, "add": 0, "insert": 1, "appendleft": 0}   # the argument at this position is stored
CONTAINER_STORE_KEYED = {"__setitem__", "setdefault"}             # a key and a value are stored
CONTAINER_STORE_ITER = {"extend", "update", "symmetric_difference_update", "__iadd__", "__ior__", "extendleft"}
CONTAINER_READ = {"pop", "get", "__getitem__", "setdefault", "popleft", "result"}   # an element is returned
# fixes: an executor's future (SUBMITS) is a container of what the submitted function returns, read by .result()
CONTAINER_VIEW = {"values", "keys", "copy", "__iter__", "__reversed__", "__copy__"}   # the elements, as a container
CONTAINER_DERIVE = {"union", "intersection", "difference", "symmetric_difference", "__or__", "__and__", "__sub__",
                    "__add__", "__xor__"}
CONTAINER_NOOP = {"sort", "reverse", "clear", "remove", "discard", "index", "count", "__len__", "__contains__",
                  "isdisjoint", "issubset", "issuperset", "intersection_update", "difference_update", "rotate",
                  "move_to_end"}
CONTAINER_METHODS = (set(CONTAINER_STORE_ONE) | CONTAINER_STORE_KEYED | CONTAINER_STORE_ITER | CONTAINER_READ
                     | CONTAINER_VIEW | CONTAINER_DERIVE | CONTAINER_NOOP | {"items", "popitem"})
# Builtins that build a new container from the elements of their arguments, calling nothing given to them (a key or a
# default keyword, or a second argument to iter, makes them the outside call they were before).
CONTAINER_BUILDERS = {"builtins.list", "builtins.tuple", "builtins.set", "builtins.frozenset", "builtins.dict",
                      "builtins.sorted", "builtins.reversed", "builtins.iter", "builtins.enumerate", "builtins.zip",
                      # pass-through: containers outside the project that only keep what is stored in them (Lib/weakref.py
                      # holds weak references and calls nothing on its values; Lib/collections OrderedDict and deque)
                      "weakref.WeakValueDictionary", "weakref.WeakKeyDictionary", "weakref.WeakSet",
                      "collections.OrderedDict", "collections.deque"}
CONTAINER_PICKERS = {"builtins.next", "builtins.min", "builtins.max"}   # return an element, or an argument

# Pass-through callees (owner-approved): outside code that does nothing with some of its arguments but hand them, later,
# to a function it is also given. Those arguments go to that function's parameters instead of escaping; the function
# itself is handed to outside code as before. (function position, first handed position), or "thread" / "timer" for
# threading's keyword forms. Each with its reason, read off Lib:
PASS_THROUGH = {
    # Lib/concurrent/futures/thread.py _WorkItem.run: self.fn(*self.args, **self.kwargs); process.py likewise
    "concurrent.futures._base.Executor.submit": (0, 1), "concurrent.futures.thread.ThreadPoolExecutor.submit": (0, 1),
    "concurrent.futures.process.ProcessPoolExecutor.submit": (0, 1),
    # Lib/asyncio/base_events.py run_in_executor(executor, func, *args): executor.submit(func, *args)
    "asyncio.base_events.BaseEventLoop.run_in_executor": (1, 2), "asyncio.events.AbstractEventLoop.run_in_executor": (1, 2),
    # Lib/asyncio/events.py Handle._run: self._callback(*self._args)
    "asyncio.base_events.BaseEventLoop.call_soon": (0, 1), "asyncio.events.AbstractEventLoop.call_soon": (0, 1),
    "asyncio.base_events.BaseEventLoop.call_soon_threadsafe": (0, 1),
    "asyncio.events.AbstractEventLoop.call_soon_threadsafe": (0, 1),
    "asyncio.base_events.BaseEventLoop.call_later": (1, 2), "asyncio.events.AbstractEventLoop.call_later": (1, 2),
    "asyncio.base_events.BaseEventLoop.call_at": (1, 2), "asyncio.events.AbstractEventLoop.call_at": (1, 2),
    # Lib/asyncio/threads.py to_thread: loop.run_in_executor(None, functools.partial(func, *args, **kwargs))
    "asyncio.threads.to_thread": (0, 1), "asyncio.to_thread": (0, 1),
    # Lib/atexit: the function is called at exit with the arguments it was registered with
    "atexit.register": (0, 1),
    # Lib/unittest/case.py doCleanups and Lib/contextlib.py ExitStack.callback: function(*args, **kwargs)
    "unittest.case.TestCase.addCleanup": (0, 1), "unittest.case.TestCase.addClassCleanup": (0, 1),
    "unittest.case.addModuleCleanup": (0, 1), "contextlib.ExitStack.callback": (0, 1),
    "contextlib._BaseExitStack.callback": (0, 1), "contextlib.AsyncExitStack.push_async_callback": (0, 1),
    # pytest's raises(expected, func, *args, **kwargs) calls func(*args, **kwargs) once and keeps nothing (it returns an
    # ExceptionInfo); Lib/unittest/case.py _AssertRaisesBaseContext.handle calls callable_obj(*args, **kwargs) likewise
    "_pytest.raises.raises": (1, 2), "_pytest.python_api.raises": (1, 2),
    "unittest.case.TestCase.assertRaises": (1, 2), "unittest.case.TestCase.assertWarns": (1, 2),
    "unittest.case.TestCase.assertRaisesRegex": (2, 3), "unittest.case.TestCase.assertWarnsRegex": (2, 3),
    # Lib/threading.py Thread.run: self._target(*self._args, **self._kwargs); Timer.run: self.function(*args, **kwargs)
    "threading.Thread": "thread", "threading.Timer": "timer",
}
PASS_THROUGH_OWN_KEYWORDS = {"context"}     # asyncio's call_soon(..., context=...) is the loop's, not handed on
# Of these, the ones that call what they are given once, now, and keep nothing: a class handed to one is constructed
# there and the object is dropped, so the class does not escape (a function still does, for the gate's synchronous
# model, which reads where it was handed).
# fixes: Lib/concurrent/futures/thread.py ThreadPoolExecutor.submit keeps fn in a _WorkItem whose run() calls
# fn(*args, **kwargs) once and sets the future's result to what it returns (process.py the same, through a pickled
# copy); Future.result() hands that back. So fn is called only as handed on, and its return comes back through .result().
SUBMITS = {"concurrent.futures._base.Executor.submit", "concurrent.futures.thread.ThreadPoolExecutor.submit",
           "concurrent.futures.process.ProcessPoolExecutor.submit"}
# fixes: the outside callees that call a function only as handed on (passcall) and keep or hand back nothing of what it
# returns but through what the analysis follows: an executor's submit (its future, SUBMITS); a Thread or Timer, whose
# run() calls its target once with the arguments it was made with and drops the result (Lib/threading.py); atexit,
# whose registered callables run at exit with their arguments, results ignored; TestCase.addCleanup and its kin and
# ExitStack.callback, whose doCleanups and __exit__ call function(*args, **kwargs) and drop the result
# (Lib/unittest/case.py, Lib/contextlib.py); and the event loop's call_soon, call_later and call_at, whose Handle._run
# calls the callback and drops the result (Lib/asyncio/events.py). A function handed to one has every caller seen; it is
# still recorded as handed there. run_in_executor and to_thread are not among them: what they return comes back through
# an awaited future the analysis does not follow.
HANDED_ON = SUBMITS | {"threading.Thread", "threading.Timer", "atexit.register", "unittest.case.TestCase.addCleanup",
                       "unittest.case.TestCase.addClassCleanup", "unittest.case.addModuleCleanup",
                       "contextlib.ExitStack.callback", "contextlib._BaseExitStack.callback",
                       "asyncio.base_events.BaseEventLoop.call_soon", "asyncio.events.AbstractEventLoop.call_soon",
                       "asyncio.base_events.BaseEventLoop.call_soon_threadsafe",
                       "asyncio.events.AbstractEventLoop.call_soon_threadsafe",
                       "asyncio.base_events.BaseEventLoop.call_later", "asyncio.events.AbstractEventLoop.call_later",
                       "asyncio.base_events.BaseEventLoop.call_at", "asyncio.events.AbstractEventLoop.call_at"}
PASS_THROUGH_NOW = {"_pytest.raises.raises", "_pytest.python_api.raises", "unittest.case.TestCase.assertRaises",
                    "unittest.case.TestCase.assertWarns", "unittest.case.TestCase.assertRaisesRegex",
                    "unittest.case.TestCase.assertWarnsRegex"}
# Outside code that only iterates what it is given, never keeping or calling an element: a container passed to one does
# not escape.
ITERATES_ONLY = {"builtins.str.join", "builtins.bytes.join", "builtins.any", "builtins.all"}
# Outside code that reads an object's attributes by a computed name: every container held in an attribute may be read,
# and changed, where the analysis does not follow it.
READS_ANY_ATTRIBUTE = {"builtins.vars", "inspect.getmembers", "inspect.getmembers_static", "operator.attrgetter",
                       "builtins.object.__getattribute__", "inspect.getattr_static"}
DYNAMIC_SCOPE = {"eval", "exec", "locals", "vars", "globals"}
# Special methods whose callers are all seen: __init__ (constructions), and the context manager protocol, which the
# language runs at a with statement (followed: the target is __enter__'s return) and outside code runs only on an
# object handed to it (which escapes, and then every method's callers are not all seen).
SPECIAL_OK = {"__init__", "__enter__", "__exit__", "__aenter__", "__aexit__"}


_OUTSIDE: Dict[Tuple[Optional[str], str], Dict] = {}     # (the environment's interpreter, a class) -> what it holds
_OUTSIDE_FETCHES: Set[str] = set()     # outside classes whose source calls getattr with a computed name
_OUTSIDE_PYTHON: List[Optional[str]] = [None]   # the interpreter of the environment being solved (`solve`)


def _introspect(qualified: str) -> Dict:
    """What a standard library class (and its bases) holds, read by importing it in THIS interpreter: `names` (every
    name it defines or stores on self, None when not readable), `fetches` (its source calls getattr with a computed name:
    cmd.Cmd's do_*) and `new` (it defines __new__, or could not be read). The standard library is the environment's, so
    `_outside` runs this in the environment's interpreter when that is not the one running Context Cloud."""
    import importlib
    import inspect
    import sys as _sys
    names: Optional[Set[str]] = None
    fetches, defines_new = False, True
    module, _, name = qualified.rpartition(".")
    if module and module.split(".")[0] in getattr(_sys, "stdlib_module_names", ()):
        try:
            obj = importlib.import_module(module)
            for part in name.split("."):
                obj = getattr(obj, part)
            defines_new = any(k is not object and "__new__" in vars(k) for k in obj.__mro__)
            names = set()
            for klass in obj.__mro__:
                names |= set(vars(klass))
                if klass.__module__ == "builtins":
                    continue
                tree = ast.parse(inspect.getsource(klass))
                for node in ast.walk(tree):
                    if isinstance(node, ast.Attribute) and isinstance(node.ctx, (ast.Store, ast.Del)):
                        names.add(node.attr)
                    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr" \
                            and len(node.args) > 1 and not (isinstance(node.args[1], ast.Constant)
                                                            and isinstance(node.args[1].value, str)):
                        fetches = True
                    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in (
                            "setattr", "delattr") and len(node.args) > 1:
                        if not (isinstance(node.args[1], ast.Constant) and isinstance(node.args[1].value, str)):
                            names = None
                            break
                        names.add(node.args[1].value)
                if names is None:
                    break
        except Exception:  # noqa: BLE001 - not readable
            names, defines_new = None, True
    return {"names": None if names is None else sorted(names), "fetches": fetches, "new": defines_new}


def _run_in(python: str, arguments: List[str], payload) -> Optional[object]:
    """This module run in the interpreter at `python` (the project's own) as `_script(arguments)`, with `payload` as JSON
    on its input; its JSON answer, or None when it could not be run."""
    import subprocess
    if Path(python).is_dir():
        python = str(Path(python) / "bin" / "python")
    code = "import sys; sys.path.insert(0, sys.argv[1]); from contextcloud.valueflow import _script; _script(sys.argv[2:])"
    try:
        done = subprocess.run([python, "-I", "-c", code, str(Path(__file__).resolve().parent.parent), *arguments],
                              input=json.dumps(payload), capture_output=True, text=True, timeout=600, check=False)
        return json.loads(done.stdout) if done.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def _outside(qualified: str) -> Dict:
    """`_introspect` in the environment's interpreter (`_OUTSIDE_PYTHON`, set by `solve`), kept for the process. An
    interpreter that cannot be run reads nothing (unreadable is the conservative answer), never this one's library."""
    import os
    import sys as _sys
    python = _OUTSIDE_PYTHON[0]
    key = (python, qualified)
    if key not in _OUTSIDE:
        if python is None or os.path.realpath(python) == os.path.realpath(_sys.executable):
            found = _introspect(qualified)
        else:
            found = (_run_in(python, ["--outside"], [qualified]) or [None])[0] or {"names": None, "fetches": False, "new": True}
        _OUTSIDE[key] = found
        if found["fetches"]:
            _OUTSIDE_FETCHES.add(qualified)
    return _OUTSIDE[key]


def _outside_names(qualified: str) -> Optional[Set[str]]:
    """The names a standard library class (and its bases) defines or stores on self; None when not readable."""
    names = _outside(qualified)["names"]
    return None if names is None else set(names)


def escape_callee(esc: str) -> Optional[str]:
    """The outside callee an escape holder names (`esc:<reason>:[in a container, ]passed to <callee>`), or None."""
    detail = esc.split(":", 2)[2] if esc.count(":") >= 2 else ""
    if detail.startswith("in a container, "):
        detail = detail[len("in a container, "):]
    if not detail.startswith("passed to ") or detail.startswith("passed to the construction of "):
        return None
    return detail[len("passed to "):]


def _outside_defines_new(qualified: str) -> bool:
    """Whether a standard library class (or a base of it, but object) defines __new__; True when it cannot be read."""
    return _outside(qualified)["new"]


def _key(value) -> Optional[str]:
    """A constant index as a key: equal keys of Python's dict compare equal here (True is 1)."""
    if isinstance(value, bool):
        value = int(value)
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, (int, str, bytes)) or value is None:
        return repr(value)
    return None


def _owner(symbol: str) -> str:
    return symbol.rpartition(".")[0]


def _plain(fid: str) -> str:
    """The symbol a function id names (an id carries `@line` when a scope defines the name twice, or for a lambda)."""
    return fid.split("@", 1)[0]


# ------------------------------------------------------------------------------------------------ extraction

class _Scope:
    def __init__(self, kind: str, symbol: str, node, parent: Optional["_Scope"], fid: Optional[str] = None):
        self.kind, self.symbol, self.node, self.parent, self.fid = kind, symbol, node, parent, fid
        self.locals: Set[str] = set()
        self.globals: Set[str] = set()
        self.nonlocals: Set[str] = set()
        self.cls: Optional[str] = None       # for a method: its class
        self.self_name: Optional[str] = None  # the first parameter of a plain method


def _targets_names(target, out: Set[str]) -> None:
    if isinstance(target, ast.Name):
        out.add(target.id)
    elif isinstance(target, (ast.Tuple, ast.List)):
        for item in target.elts:
            _targets_names(item, out)
    elif isinstance(target, ast.Starred):
        _targets_names(target.value, out)


# -- unittest.mock.patch read by its syntax
#
# What Lib/unittest/mock.py's patch(target, new=DEFAULT, **kwargs) does, in 3.12 to 3.14: it imports the target's module
# by name and, in __enter__, makes a MagicMock (or an AsyncMock) from **kwargs when new is not given, sets the module's
# attribute to it (or to new) with setattr, and returns it; __exit__ sets the original back. A MagicMock called records
# its arguments on itself (call_args, call_args_list, mock_calls) and then raises its side_effect when that is an
# exception (a class or an instance: _is_exception, checked before anything else), returns the next item of an iterable
# one, calls a callable one with the arguments, and otherwise returns its return_value; it calls nothing else it is
# handed (wraps, spec and autospec aside, which are not read here). Two kinds are read off the syntax:
#
#   silent  patch("m.N") or patch("m.N", side_effect=<an exception>, return_value=...) as a with item, with no as target,
#           or with one whose every use in its scope is the root of an attribute store configuring the mock tree
#           (x.return_value.serve.side_effect = KeyboardInterrupt): the mock's call records are read by no code
#   new     patch("m.N", new) or patch("m.N", new=new) as a with item with no as target: new is set as the module's
#           attribute for the with statement and handed to nothing else (no code holds the _patch object)
#
# Every other use of patch is "other" and read as before.
_BUILTIN_EXCEPTIONS = frozenset(n for n in dir(__import__("builtins")) if isinstance(getattr(__import__("builtins"), n), type)
                                and issubclass(getattr(__import__("builtins"), n), BaseException))
_SILENT_KWARGS = {"side_effect", "return_value"}
_CONFIGURED = {"side_effect", "return_value"}


def _module_bindings(tree: ast.Module) -> Dict[str, int]:
    """How many times each name is bound anywhere in the module (any scope): a name bound once is the import's."""
    count: Dict[str, int] = defaultdict(int)
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            count[node.id] += 1
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            count[node.name] += 1
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                count[(alias.asname or alias.name).split(".")[0]] += 1
        elif isinstance(node, ast.arg):
            count[node.arg] += 1
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            for name in node.names:
                count[name] += 1
    return count


def _exceptionish(node: Optional[ast.AST], bound: Dict[str, int]) -> bool:
    """A constant, a builtin exception class, or a call of one: a side_effect the mock raises or returns, never calls."""
    if node is None or isinstance(node, ast.Constant):
        return True
    if isinstance(node, ast.Call):
        node = node.func
    return isinstance(node, ast.Name) and node.id in _BUILTIN_EXCEPTIONS and not bound.get(node.id)


def mock_patch_kinds(tree: ast.Module) -> Dict[int, tuple]:
    """id(call) -> (kind, where new is) for each call of unittest.mock.patch on a dotted string (see above)."""
    bound = _module_bindings(tree)
    patch_names, mock_names, unittest_names = set(), set(), set()
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module == "unittest.mock":
            patch_names |= {a.asname or a.name for a in node.names if a.name == "patch"}
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module == "unittest":
            mock_names |= {a.asname or a.name for a in node.names if a.name == "mock"}
        elif isinstance(node, ast.Import):
            for a in node.names:
                if a.name == "unittest.mock" and a.asname:
                    mock_names.add(a.asname)
                elif a.name in ("unittest", "unittest.mock") and not a.asname:
                    unittest_names.add("unittest")
    patch_names = {n for n in patch_names if bound.get(n) == 1}
    mock_names = {n for n in mock_names if bound.get(n) == 1}
    unittest_names = {n for n in unittest_names if bound.get(n, 0) <= 2}

    def is_patch(func: ast.AST) -> bool:
        if isinstance(func, ast.Name):
            return func.id in patch_names
        if isinstance(func, ast.Attribute) and func.attr == "patch":
            base = func.value
            if isinstance(base, ast.Name):
                return base.id in mock_names
            return isinstance(base, ast.Attribute) and base.attr == "mock" and isinstance(base.value, ast.Name) \
                and base.value.id in unittest_names
        return False

    if not (patch_names or mock_names or unittest_names):
        return {}
    parents: Dict[int, ast.AST] = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[id(child)] = node

    def scope_of(node: ast.AST) -> ast.AST:
        while id(node) in parents:
            node = parents[id(node)]
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                return node
        return tree

    def configured_only(var: ast.Name) -> bool:
        """Every use of the as target is the root of an attribute chain stored to with a value the mock never calls."""
        for node in ast.walk(scope_of(var)):
            if not isinstance(node, ast.Name) or node.id != var.id or node is var:
                continue
            if not isinstance(node.ctx, ast.Load):
                return False
            top = node
            while isinstance(parents.get(id(top)), ast.Attribute) and parents[id(top)].value is top:
                top = parents[id(top)]
            assign = parents.get(id(top))
            if top is node or not isinstance(top.ctx, ast.Store) or top.attr not in _CONFIGURED \
                    or not isinstance(assign, ast.Assign) or top not in assign.targets or len(assign.targets) != 1 \
                    or not _exceptionish(assign.value, bound):
                return False
        return True

    out: Dict[int, tuple] = {}
    for node in ast.walk(tree):
        if not isinstance(node, (ast.With, ast.AsyncWith)):
            continue
        for item in node.items:
            call = item.context_expr
            if not isinstance(call, ast.Call) or not is_patch(call.func) or not call.args \
                    or not isinstance(call.args[0], ast.Constant) or not isinstance(call.args[0].value, str) \
                    or "." not in call.args[0].value or any(isinstance(a, ast.Starred) for a in call.args) \
                    or any(k.arg is None for k in call.keywords):
                continue
            keys = {k.arg: k.value for k in call.keywords}
            if len(call.args) == 2 or "new" in keys:
                if item.optional_vars is None and len(call.args) <= 2 and set(keys) <= {"new"} \
                        and not (len(call.args) == 2 and "new" in keys):
                    out[id(call)] = ("new", 1 if len(call.args) == 2 else "new")
                continue
            if len(call.args) != 1 or not set(keys) <= _SILENT_KWARGS or not _exceptionish(keys.get("side_effect"), bound):
                continue
            var = item.optional_vars
            if var is None or (isinstance(var, ast.Name) and configured_only(var)):
                out[id(call)] = ("silent", None)
        for item in node.items:
            # fixes: patch.object(obj, "name", return_value=..., side_effect=<an exception>) as a with item with no as
            # target (or one only configuring the mock): obj.name is a MagicMock for the with statement whose records no
            # code reads, which calls nothing it is handed and returns return_value
            call = item.context_expr
            if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute) or call.func.attr != "object" \
                    or not is_patch(call.func.value) or len(call.args) != 2 or not isinstance(call.args[1], ast.Constant) \
                    or not isinstance(call.args[1].value, str) or any(isinstance(a, ast.Starred) for a in call.args) \
                    or any(k.arg is None for k in call.keywords):
                continue
            keys = {k.arg: k.value for k in call.keywords}
            if not set(keys) <= _SILENT_KWARGS or not _exceptionish(keys.get("side_effect"), bound):
                continue
            var = item.optional_vars
            if var is None or (isinstance(var, ast.Name) and configured_only(var)):
                out[id(call)] = ("silent_object", None)
    return out


def _mentions(tree, holder: str, name: str) -> bool:
    """Whether a fact tree names the holder, or reads an attribute of that name (["attr", base, name, ...])."""
    stack = [tree]
    while stack:
        x = stack.pop()
        if isinstance(x, str):
            if x == holder:
                return True
        elif isinstance(x, (list, tuple)):
            if len(x) >= 3 and x[0] == "attr" and x[2] == name:
                return True
            stack.extend(x)
        elif isinstance(x, dict):
            stack.extend(x.values())
    return False


def _bound_names(body: Iterable[ast.AST]) -> Tuple[Set[str], Set[str], Set[str]]:
    """Names a function or module body binds, its `global` and its `nonlocal` declarations, not looking into nested
    functions, classes or comprehensions (except a walrus inside a comprehension, which binds here)."""
    bound, globals_, nonlocals = set(), set(), set()
    stack = list(body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(node.name)
            stack.extend(node.decorator_list)
            if not isinstance(node, ast.ClassDef):
                stack.extend(d for d in node.args.defaults + node.args.kw_defaults if d is not None)
            else:
                stack.extend(node.bases)
                stack.extend(k.value for k in node.keywords)
            continue
        if isinstance(node, ast.Lambda):
            stack.extend(node.args.defaults)
            stack.extend(d for d in node.args.kw_defaults if d is not None)
            continue
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            for sub in ast.walk(node):
                if isinstance(sub, ast.NamedExpr) and isinstance(sub.target, ast.Name):
                    bound.add(sub.target.id)
            stack.append(node.generators[0].iter)
            continue
        if isinstance(node, ast.Global):
            globals_.update(node.names)
        elif isinstance(node, ast.Nonlocal):
            nonlocals.update(node.names)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            bound.add(node.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                if alias.name != "*":
                    bound.add(alias.asname or alias.name.split(".", 1)[0])
        elif isinstance(node, ast.ExceptHandler) and node.name:
            bound.add(node.name)
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
            bound.add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            bound.add(node.rest)
        stack.extend(ast.iter_child_nodes(node))
    return bound - globals_ - nonlocals, globals_, nonlocals


class _Extractor:
    """One file's flows, as JSON-ready lists over holders named by symbol:

    - `var:<scope>.<name>`: a local, a parameter or a module name; `ret:<function>`: what a function returns;
    - `attr:<class>.<name>`: an attribute of `self` stored in a method of the class; `cattr:<class>.<name>`: a name bound
      in the class's body;
    - `elem:<holder>|<key>`: an element of a container held by a holder, at a constant key.

    An expression is a small tree (`_expr`) the solver turns into holders and edges."""

    def __init__(self, text: str, file: str, module: str, package: bool):
        self.text, self.file, self.module, self.package = text, file, module, package
        self.lines = text.splitlines()
        self.functions: Dict[str, Dict] = {}
        self.classes: Dict[str, Dict] = {}
        self.flows: List[list] = []
        self.calls: List[Dict] = []
        self.imports: List[list] = []        # [holder, module, name or None, line]
        self.stars: List[list] = []          # [module scope holder prefix, imported module, line]
        self.container_uses: List[list] = []  # [holder, line, why]
        self.attr_stores: List[list] = []    # [base expr, name, line, value expr]: a store through another object
        self.self_stores: List[list] = []    # [class, name, line]
        self.attr_loads_other: List[list] = []  # [base expr, name, line]: a read that is not called
        self.getattrs: List[list] = []       # [base expr, line]: getattr with a computed name
        self.setattrs: List[list] = []       # [base expr, line]
        self.patches: List[list] = []        # [dotted, line]
        self.mock_patches: List[list] = []   # [dotted, line, kind]: unittest.mock.patch of a dotted name (lever)
        self.silent_objects: List[list] = []  # [base, name, line, return_value]: a silent patch.object (fixes)
        self.mock_kinds: Dict[int, tuple] = {}
        self.dynamic: Dict[str, int] = {}    # scope symbol -> line of eval/exec/locals/vars/globals
        self.globals_written: List[list] = []  # [holder, line]: a module name rebound inside a function
        self.uses_globals_dict: List[list] = []
        self.makers: List[list] = []         # [class, line]: a construction through cls, type(self) or __class__
        self.ids: Dict[str, int] = {}
        self.call_index = 0
        self.cstores: List[list] = []        # [kind, receiver expr, value expr, line, key expr or const flag]
        self.ostores: List[list] = []        # [base expr, name, line, value expr]: a store through an object
        self.ctr_index = 0

    # -- positions
    def char(self, line: int, byte_col: int) -> int:
        text = self.lines[line - 1] if 0 < line <= len(self.lines) else ""
        return byte_col if text.isascii() else len(text.encode()[:byte_col].decode(errors="ignore"))

    def step(self, kind: str, node, detail: str = "") -> list:
        return [kind, self.file, getattr(node, "lineno", 0), detail]

    # -- scopes
    def fid_for(self, symbol: str, node) -> str:
        if isinstance(node, ast.Lambda):
            return f"{symbol}@{node.lineno}:{node.col_offset}"
        seen = self.ids.get(symbol, 0)
        self.ids[symbol] = seen + 1
        return symbol if seen == 0 else f"{symbol}@{node.lineno}"

    def resolve(self, scope: _Scope, name: str) -> str:
        """The holder a name read in `scope` is, by Python's rules."""
        current, first = scope, True
        while current is not None:
            if current.kind == "module":
                return f"var:{self.module}.{name}"
            if current.kind == "class":
                if first and name in current.locals:
                    return f"cattr:{current.symbol}.{name}"
            elif current.kind == "comp":
                if name in current.locals:
                    return f"comp:{current.symbol}.{name}"
            else:
                if name in current.globals:
                    return f"var:{self.module}.{name}"
                if name in current.locals:
                    return f"var:{current.fid}.{name}"
            current, first = current.parent, False
        return f"var:{self.module}.{name}"

    def store_holder(self, scope: _Scope, name: str) -> str:
        if scope.kind == "function":
            if name in scope.globals:
                self.globals_written.append([f"var:{self.module}.{name}", 0])
                return f"var:{self.module}.{name}"
            if name in scope.nonlocals:
                return self.resolve(scope.parent, name)
            return f"var:{scope.fid}.{name}"
        if scope.kind == "class":
            return f"cattr:{scope.symbol}.{name}"
        if scope.kind == "comp":
            return f"comp:{scope.symbol}.{name}"
        return f"var:{self.module}.{name}"

    def self_class(self, scope: _Scope, name: str) -> Optional[str]:
        """The class whose instance `name` is, when it is the first parameter of a plain method (or captured from one)."""
        holder = self.resolve(scope, name)
        if not holder.startswith("var:"):
            return None
        fid, _, param = holder[4:].rpartition(".")
        info = self.functions.get(fid)
        if info and info.get("self") == param and info.get("method_of"):
            return info["method_of"]
        return None

    # -- the walk
    def run(self, tree: ast.Module) -> Dict:
        module_scope = _Scope("module", self.module, tree, None)
        module_scope.locals, _, _ = _bound_names(tree.body)
        self.mock_kinds = mock_patch_kinds(tree)
        self.body(tree.body, module_scope)
        return {"version": VERSION, "module": self.module, "file": self.file, "package": self.package,
                "functions": self.functions, "classes": self.classes, "flows": self.flows, "calls": self.calls,
                "imports": self.imports, "stars": self.stars, "container_uses": self.container_uses,
                "attr_stores": self.attr_stores, "self_stores": self.self_stores,
                "attr_loads_other": self.attr_loads_other, "getattrs": self.getattrs, "setattrs": self.setattrs,
                "patches": self.patches, "mock_patches": self.mock_patches, "silent_objects": self.silent_objects, "dynamic": self.dynamic, "globals_written": self.globals_written,
                "makers": self.makers, "cstores": self.cstores,
                "getfixturevalue": "getfixturevalue" in self.text, "ostores": self.ostores}

    def body(self, statements, scope: _Scope) -> None:
        for statement in statements:
            self.statement(statement, scope)

    def flow(self, dest: str, expr: list, step: list) -> None:
        if expr[0] != "c":
            self.flows.append([dest, expr, step])

    def sink(self, expr: list, reason: str, node, detail: str = "") -> None:
        if expr[0] not in ("c", "k", "obj", "lit"):
            self.flows.append([["esc", reason, detail], expr, self.step("escapes", node, detail)])

    def new_ctr(self) -> Tuple[str, str]:
        """A container made here (a display, a comprehension, a starred target): its id and the holder of its elements."""
        self.ctr_index += 1
        cid = f"{self.file}#c{self.ctr_index}"
        return cid, f"ctr:{cid}"

    def bind_target(self, target, value: list, scope: _Scope, node) -> None:
        """A target bound to a value: a name holds it, a tuple or list target unpacks it (each name an element, a starred
        name a new list of elements), an attribute or subscript stores it."""
        if isinstance(target, ast.Name):
            self.flow(self.store_holder(scope, target.id), value, self.step("assign", node, target.id))
        elif isinstance(target, (ast.Tuple, ast.List)):
            element = ["elts", value, node.lineno, "not_followed"]
            for sub in target.elts:
                if isinstance(sub, ast.Starred):
                    cid, bag = self.new_ctr()
                    self.flow(bag, element, self.step("container store", sub, "a starred target"))
                    self.bind_target(sub.value, ["ctr", cid, self.step("source", sub, "a starred target"), False],
                                     scope, node)
                else:
                    self.bind_target(sub, element, scope, node)
        elif isinstance(target, ast.Starred):
            self.bind_target(target.value, value, scope, node)
        else:
            self.assign_expr(target, value, scope, node)

    def define_function(self, node, scope: _Scope) -> str:
        """A def or a lambda: its record, its parameters' defaults, its body; returns its id."""
        name = "<lambda>" if isinstance(node, ast.Lambda) else node.name
        parent_symbol = scope.symbol if scope.kind != "comp" else self.enclosing(scope).symbol
        symbol = f"{parent_symbol}.{name}"
        fid = self.fid_for(symbol, node)
        args = node.args
        params = [[a.arg, "po"] for a in args.posonlyargs] + [[a.arg, "pk"] for a in args.args]
        if args.vararg:
            params.append([args.vararg.arg, "va"])
        params += [[a.arg, "ko"] for a in args.kwonlyargs]
        if args.kwarg:
            params.append([args.kwarg.arg, "kw"])
        decorators = [] if isinstance(node, ast.Lambda) else node.decorator_list
        names = {self.dotted(d) for d in decorators}
        method_of = scope.symbol if scope.kind == "class" else None
        static = "staticmethod" in names
        classmethod_ = "classmethod" in names
        first = params[0][0] if params and params[0][1] in ("po", "pk") else None
        generator = False
        if not isinstance(node, ast.Lambda):
            for sub in self.own_nodes(node):
                if isinstance(sub, (ast.Yield, ast.YieldFrom)):
                    generator = True
                    break
        first_line = min([node.lineno] + [d.lineno for d in decorators])
        fixture = None              # pass-through: a pytest fixture, by the name tests request it with
        for d in decorators:
            head = d.func if isinstance(d, ast.Call) else d
            if ast.unparse(head) in ("pytest.fixture", "fixture"):
                fixture = name
                for k in (d.keywords if isinstance(d, ast.Call) else []):
                    if k.arg == "name" and isinstance(k.value, ast.Constant) and isinstance(k.value.value, str):
                        fixture = k.value.value
        info = {"symbol": symbol, "line": node.lineno, "first_line": first_line, "params": params, "method_of": method_of,
                "static": static, "classmethod": classmethod_, "self": first if method_of and not static and
                not classmethod_ else None, "generator": generator,
                "async": isinstance(node, ast.AsyncFunctionDef), "lambda": isinstance(node, ast.Lambda),
                "fixture": fixture, "decorators": len(decorators),
                "cm": any(ast.unparse(d) in ("contextlib.contextmanager", "contextmanager") for d in decorators)}
        self.functions[fid] = info
        inner = _Scope("function", symbol, node, scope, fid)
        if isinstance(node, ast.Lambda):
            inner.locals = {p for p, _ in params}
        else:
            bound, inner.globals, inner.nonlocals = _bound_names(node.body)
            inner.locals = bound | {p for p, _ in params}
        for name in inner.globals:
            self.globals_written.append([f"var:{self.module}.{name}", node.lineno])
        # defaults are evaluated in the enclosing scope
        positional = args.posonlyargs + args.args
        for arg, default in zip(positional[len(positional) - len(args.defaults):], args.defaults):
            self.flow(f"var:{fid}.{arg.arg}", self.expr(default, scope), self.step("default", default, arg.arg))
        for arg, default in zip(args.kwonlyargs, args.kw_defaults):
            if default is not None:
                self.flow(f"var:{fid}.{arg.arg}", self.expr(default, scope), self.step("default", default, arg.arg))
        if isinstance(node, ast.Lambda):
            self.flow(f"ret:{fid}", self.expr(node.body, inner), self.step("return", node.body, "lambda"))
        else:
            self.body(node.body, inner)
        return fid

    @staticmethod
    def own_nodes(fn):
        stack = list(fn.body)
        while stack:
            node = stack.pop()
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                continue
            yield node
            stack.extend(ast.iter_child_nodes(node))

    @staticmethod
    def enclosing(scope: _Scope) -> _Scope:
        while scope.kind == "comp":
            scope = scope.parent
        return scope

    @staticmethod
    def dotted(node) -> str:
        if isinstance(node, ast.Call):
            node = node.func
        parts = []
        while isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        if isinstance(node, ast.Name):
            parts.append(node.id)
            return ".".join(reversed(parts)).rsplit(".", 1)[-1]
        return ""

    def decorated(self, node, scope: _Scope, value: list) -> list:
        """What a decorated definition's name holds: the function, through each decorator from the innermost."""
        for decorator in reversed(node.decorator_list):
            name_at = None
            if isinstance(decorator, ast.Name):
                name_at = [decorator.lineno, self.char(decorator.lineno, decorator.col_offset)]
            elif isinstance(decorator, ast.Attribute):
                name_at = [decorator.end_lineno, self.char(decorator.end_lineno,
                                                           decorator.end_col_offset - len(decorator.attr.encode()))]
            if isinstance(decorator, ast.Call):
                callee = self.expr(decorator, scope)
                kind = "factory"
            else:
                callee = self.expr(decorator, scope)
                kind = "name"
            self.call_index += 1
            cid = f"{self.file}#d{self.call_index}"
            self.calls.append({"id": cid, "deco": kind, "line": decorator.lineno, "col": decorator.col_offset,
                               "end_line": decorator.end_lineno, "end_col": decorator.end_col_offset,
                               "name_at": name_at, "form": "decorator", "text": ast.unparse(decorator)[:80],
                               "caller": None, "func": callee, "args": [value], "kw": {}, "star": False,
                               "record": False, "decorated": node.name})
            value = ["res", cid]
        return value

    def statement(self, node, scope: _Scope) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            fid = self.define_function(node, scope)
            value = ["fn", fid, self.step("source", node, f"def {node.name}")]
            if node.decorator_list:
                value = self.decorated(node, scope, value)
            self.flow(self.store_holder(scope, node.name), value, self.step("assign", node, node.name))
            return
        if isinstance(node, ast.ClassDef):
            symbol = f"{scope.symbol}.{node.name}" if scope.kind != "comp" else node.name
            for base in node.bases:
                self.harmless(base, scope)
            for keyword in node.keywords:
                self.harmless(keyword.value, scope)
            inner = _Scope("class", symbol, node, scope)
            bound, _, _ = _bound_names(node.body)
            inner.locals = bound
            methods = {}
            for statement in node.body:
                if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    methods[statement.name] = methods.get(statement.name, 0) + 1
            dataclass = self.dataclass_options(node)
            info = {"line": node.lineno, "bases": [self.base_text(b) for b in node.bases],
                    "keywords": [k.arg for k in node.keywords], "names": sorted(bound),
                    "methods": sorted(methods), "decorated": bool(node.decorator_list) and dataclass is None}
            if dataclass is not None:
                info["dataclass"] = dict(dataclass, fields=self.dataclass_fields(node, symbol, scope, dataclass))
            self.classes[symbol] = info
            self.body(node.body, inner)
            value = ["cls", symbol, self.step("source", node, f"class {node.name}")]
            if dataclass is not None:
                # objects: a dataclass is the class itself, with an __init__ that stores its fields
                for decorator in node.decorator_list:
                    self.harmless(decorator, scope)
                self.flow(self.store_holder(scope, node.name), value, self.step("assign", node, node.name))
                return
            for decorator in node.decorator_list:
                self.sink(value, "not_followed", decorator, "class decorator")
                self.harmless(decorator, scope)
                value = ["gap", "not_followed", f"class {node.name} is decorated", node.lineno]
            self.flow(self.store_holder(scope, node.name), value, self.step("assign", node, node.name))
            return
        if isinstance(node, ast.Return):
            if node.value is not None and scope.kind == "function":
                self.flow(f"ret:{scope.fid}", self.expr(node.value, scope), self.step("return", node, ""))
            elif node.value is not None:
                self.harmless(node.value, scope)
            return
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            if node.value is None:
                return
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                self.assign(target, node.value, scope, node)
            if len(targets) > 1:
                pass
            return
        if isinstance(node, ast.AugAssign):
            value = self.expr(node.value, scope)
            if isinstance(node.target, ast.Name):
                # containers: `lst += other` adds other's elements to the containers the name holds; anything else held
                # there makes the name not known (and what is added is lost), as before
                holder = self.store_holder(scope, node.target.id)
                self.container_uses.append([holder, node.lineno, "augmented assignment"])
                self.cstores.append(["aug", ["h", holder], value, node.lineno, value[0] in ("c", "k")])
            else:
                self.sink(value, "not_followed", node, "augmented assignment")
                self.store_other(node.target, ["gap", "not_followed", "augmented assignment", node.lineno], scope, node)
            return
        if isinstance(node, (ast.For, ast.AsyncFor)):
            # containers: the loop's target holds the elements of the containers iterated
            iterated = self.expr(node.iter, scope)
            self.iterated(node.iter, scope, node)
            self.bind_target(node.target, ["elts", iterated, node.lineno, "not_followed"], scope, node)
            self.body(node.body, scope)
            self.body(node.orelse, scope)
            return
        if isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                if item.optional_vars is not None:
                    # objects: the target is what the context manager's __enter__ (or __aenter__) returns
                    value = self.expr(item.context_expr, scope)
                    self.bind_target(item.optional_vars, ["enter", value, node.lineno, isinstance(node, ast.AsyncWith)],
                                     scope, node)
                else:
                    self.harmless(item.context_expr, scope)
            self.body(node.body, scope)
            return
        if isinstance(node, (ast.Try, getattr(ast, "TryStar", ast.Try))):
            self.body(node.body, scope)
            for handler in node.handlers:
                if handler.type is not None:
                    self.harmless(handler.type, scope)
                if handler.name:
                    self.flow(self.store_holder(scope, handler.name),
                              ["gap", "not_followed", "an exception", handler.lineno],
                              self.step("assign", handler, handler.name))
                self.body(handler.body, scope)
            self.body(node.orelse, scope)
            self.body(node.finalbody, scope)
            return
        if isinstance(node, (ast.If, ast.While)):
            self.harmless(node.test, scope)
            self.body(node.body, scope)
            self.body(node.orelse, scope)
            return
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    self.imports.append([self.store_holder(scope, alias.asname), alias.name, None, node.lineno])
                else:
                    top = alias.name.split(".", 1)[0]
                    self.imports.append([self.store_holder(scope, top), top, None, node.lineno])
            return
        if isinstance(node, ast.ImportFrom):
            base = self.absolute(node.module, node.level)
            for alias in node.names:
                if alias.name == "*":
                    self.stars.append([f"var:{self.module}", base, node.lineno])
                    continue
                self.imports.append([self.store_holder(scope, alias.asname or alias.name), base, alias.name,
                                     node.lineno])
            return
        if isinstance(node, ast.Expr):
            self.harmless(node.value, scope)
            return
        if isinstance(node, ast.Delete):
            for target in node.targets:
                if isinstance(target, ast.Subscript):
                    holder = self.container_holder(target.value, scope)
                    if holder:
                        self.container_uses.append([holder, node.lineno, "an element is deleted"])
                    self.harmless(target.slice, scope)
                elif isinstance(target, ast.Attribute):
                    self.store_other(target, ["gap", "rebound_global", "deleted", node.lineno], scope, node)
            return
        if isinstance(node, (ast.Raise, ast.Assert)):
            for child in ast.iter_child_nodes(node):
                self.harmless(child, scope)
            return
        if isinstance(node, ast.Match):
            self.harmless(node.subject, scope)
            for case in node.cases:
                names: Set[str] = set()
                for sub in ast.walk(case.pattern):
                    if isinstance(sub, (ast.MatchAs, ast.MatchStar)) and sub.name:
                        names.add(sub.name)
                    elif isinstance(sub, ast.MatchMapping) and sub.rest:
                        names.add(sub.rest)
                for name in sorted(names):
                    self.flow(self.store_holder(scope, name), ["gap", "not_followed", "a match capture", case.pattern.lineno],
                              self.step("assign", case.pattern, name))
                if case.guard is not None:
                    self.harmless(case.guard, scope)
                self.body(case.body, scope)
            return
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.expr):
                self.harmless(child, scope)
            elif isinstance(child, ast.stmt):
                self.statement(child, scope)

    def dataclass_options(self, node) -> Optional[Dict]:
        """{"init": bool, "kw_only": bool} for a class whose only decorator is dataclasses.dataclass, else None."""
        if len(node.decorator_list) != 1:
            return None
        deco = node.decorator_list[0]
        call = deco if isinstance(deco, ast.Call) else None
        head = call.func if call else deco
        text = ast.unparse(head)
        if text not in ("dataclass", "dataclasses.dataclass"):
            return None
        options = {"init": True, "kw_only": False}
        for k in (call.keywords if call else []):
            if k.arg in ("init", "kw_only"):
                if not isinstance(k.value, ast.Constant):
                    return None
                options[k.arg] = bool(k.value.value)
        if call and call.args:
            return None
        return options

    def dataclass_fields(self, node, symbol: str, scope: _Scope, options: Dict) -> List[list]:
        """[name, in __init__, keyword only] per field, in order; each default stored as the field's value."""
        fields, kw_only = [], options["kw_only"]
        for st in node.body:
            if not (isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name)):
                continue
            annotation = ast.unparse(st.annotation)
            if "ClassVar" in annotation:
                continue
            if annotation.endswith("KW_ONLY"):
                kw_only = True
                continue
            name, init, only, stored = st.target.id, True, kw_only, "InitVar" not in annotation
            holder = f"attrv:{symbol}.{name}"
            value = st.value
            if isinstance(value, ast.Call) and ast.unparse(value.func).rsplit(".", 1)[-1] == "field":
                for k in value.keywords:
                    if k.arg == "default" and stored:
                        self.flow(holder, self.expr(k.value, scope), self.step("attribute store", k.value, name))
                    elif k.arg == "default_factory" and stored:
                        factory = ast.unparse(k.value)
                        made = (["ctr", self.new_ctr()[0], self.step("source", k.value, factory), False]
                                if factory in ("list", "dict", "set", "tuple")
                                else ["gap", "not_followed", f"made by the default factory {factory[:40]}",
                                      st.lineno])
                        self.flow(holder, made, self.step("attribute store", k.value, name))
                    elif k.arg == "init" and isinstance(k.value, ast.Constant):
                        init = bool(k.value.value)
                    elif k.arg == "kw_only" and isinstance(k.value, ast.Constant):
                        only = bool(k.value.value)
            elif value is not None and stored:
                self.flow(holder, self.expr(value, scope), self.step("attribute store", value, name))
            if stored:
                self.self_stores.append([symbol, name, st.lineno])
            fields.append([name, init, only, stored])
        return fields

    def absolute(self, module: Optional[str], level: int) -> str:
        if not level:
            return module or ""
        parts = self.module.split(".")
        if not self.package:
            parts = parts[:-1]
        if level > 1:
            parts = parts[:len(parts) - (level - 1)]
        base = ".".join(parts)
        return f"{base}.{module}" if module and base else (module or base)

    def base_text(self, base) -> str:
        head = base.value if isinstance(base, ast.Subscript) else base
        parts = []
        while isinstance(head, ast.Attribute):
            parts.append(head.attr)
            head = head.value
        if isinstance(head, ast.Name):
            parts.append(head.id)
            return ".".join(reversed(parts))
        return "?"

    def unknown_targets(self, target, scope: _Scope, node, why: str) -> None:
        names: Set[str] = set()
        _targets_names(target, names)
        for name in sorted(names):
            self.flow(self.store_holder(scope, name), ["gap", "not_followed", why, node.lineno],
                      self.step("assign", node, name))
        for sub in ast.walk(target):
            if isinstance(sub, (ast.Attribute, ast.Subscript)) and isinstance(sub.ctx, ast.Store):
                self.store_other(sub, ["gap", "not_followed", why, node.lineno], scope, node)

    def iterated(self, node, scope: _Scope, at) -> None:
        holder = self.container_holder(node, scope)
        if holder:
            self.container_uses.append([holder, at.lineno, "iterated"])
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            holder = self.container_holder(node.func.value, scope)
            if holder:
                self.container_uses.append([holder, at.lineno, f".{node.func.attr}() iterated"])

    # -- assignment
    def literal(self, node) -> Optional[Dict[str, ast.AST]]:
        """A dict, list or tuple written out with constant keys: its elements by key, else None."""
        if isinstance(node, ast.Dict):
            out = {}
            for key, value in zip(node.keys, node.values):
                if key is None or not isinstance(key, ast.Constant) or _key(key.value) is None:
                    return None
                out[_key(key.value)] = value
            return out
        if isinstance(node, (ast.List, ast.Tuple)):
            if any(isinstance(e, ast.Starred) for e in node.elts):
                return None
            out = {}
            n = len(node.elts)
            for i, value in enumerate(node.elts):
                out[repr(i)] = value
                out[repr(i - n)] = value
            return out
        return None

    def assign(self, target, value_node, scope: _Scope, node) -> None:
        if isinstance(target, (ast.Tuple, ast.List)):
            if isinstance(value_node, (ast.Tuple, ast.List)) and len(value_node.elts) == len(target.elts) and not any(
                    isinstance(e, ast.Starred) for e in target.elts + value_node.elts):
                for t, v in zip(target.elts, value_node.elts):
                    self.assign(t, v, scope, node)
                return
            value = self.expr(value_node, scope)
            source = self.container_holder(value_node, scope)
            if source and not any(isinstance(e, ast.Starred) for e in target.elts):
                for i, t in enumerate(target.elts):
                    self.bind_target(t, ["sub", ["h", source], repr(i), node.lineno], scope, node)
                return
            # containers: each name of the target holds an element of what is unpacked
            self.bind_target(target, value, scope, node)
            return
        elements = self.literal(value_node)
        if elements is not None and isinstance(target, (ast.Name, ast.Attribute)):
            holder = self.target_holder(target, scope)
            if holder is not None:
                # the container written out: each element at its key (read precisely at a constant key while the
                # container stays where it is), and every element in the container's own holder (containers)
                cid, bag = self.new_ctr()
                read: Dict[int, list] = {}
                for key, element in elements.items():
                    if id(element) not in read:
                        read[id(element)] = self.expr(element, scope)
                        self.flow(bag, read[id(element)], self.step("container store", element, ""))
                    self.flow(f"elem:{holder}|{key}", read[id(element)],
                              self.step("container store", element, f"[{key}]"))
                made = ["ctr", cid, self.step("assign", node, "a container written out"), True,
                        "dict" if isinstance(value_node, ast.Dict) else ""]
                if isinstance(target, ast.Attribute):
                    self.assign_expr(target, made, scope, node)
                else:
                    self.flow(holder, made, self.step("assign", node, "a container written out"))
                return
        self.assign_expr(target, self.expr(value_node, scope), scope, node)

    def target_holder(self, target, scope: _Scope) -> Optional[str]:
        if isinstance(target, ast.Name):
            return self.store_holder(scope, target.id)
        if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name):
            cls = self.self_class(scope, target.value.id)
            if cls:
                return f"attr:{cls}.{target.attr}"
        return None

    def assign_expr(self, target, value: list, scope: _Scope, node) -> None:
        if isinstance(target, ast.Name):
            holder = self.store_holder(scope, target.id)
            if value[0] != "lit":
                self.flow(holder, value, self.step("assign", node, target.id))
            return
        if isinstance(target, ast.Starred):
            self.sink(value, "unpacking", node, "starred target")
            self.unknown_targets(target, scope, node, "a starred target")
            return
        if isinstance(target, ast.Attribute):
            if isinstance(target.value, ast.Name):
                cls = self.self_class(scope, target.value.id)
                if cls:
                    self.self_stores.append([cls, target.attr, node.lineno])
                    if value[0] != "lit":
                        self.flow(f"attrv:{cls}.{target.attr}", value, self.step("attribute store", node,
                                                                                 f"self.{target.attr}"))
                    return
            self.store_other(target, value, scope, node)
            return
        if isinstance(target, ast.Subscript):
            # containers: a store at any key adds the value (and a computed key) to the containers the receiver holds;
            # a receiver that is not a known container loses them (the solver sinks them)
            holder = self.container_holder(target.value, scope)
            index = self.const_index(target.slice)
            if holder and index is not None:
                if value[0] != "lit":
                    self.flow(f"elem:{holder}|{index}", value, self.step("container store", node, f"[{index}]"))
                self.cstores.append(["sub", ["h", holder], value, node.lineno, None])
                return
            key = self.expr(target.slice, scope) if index is None else None
            if holder:
                self.flows.append([f"cflag:{holder}", ["gap", "computed_index", "stored at an index that is not a constant",
                                                       node.lineno], self.step("container store", node, "")])
                receiver = ["h", holder]
            else:
                receiver = self.expr(target.value, scope)
            self.cstores.append(["sub", receiver, value, node.lineno, key])
            return
        self.sink(value, "not_followed", node, "stored")

    def store_other(self, target, value: list, scope: _Scope, node) -> None:
        """A store through an object that is not `self`: the attribute is rebound where the analysis cannot see."""
        if isinstance(target, ast.Attribute):
            base = self.expr(target.value, scope)
            if value[0] == "gap":
                self.attr_stores.append([base, target.attr, node.lineno])
                self.sink(value, "not_followed", node, f"stored as .{target.attr} of another object")
            else:
                # a store through an object (allocation sites): followed into the object's holder by the solver
                self.ostores.append([base, target.attr, node.lineno, value])
        elif isinstance(target, ast.Subscript):
            self.assign_expr(target, value, scope, node)
        else:
            self.sink(value, "not_followed", node, "stored")

    def const_index(self, node) -> Optional[str]:
        if isinstance(node, ast.Constant):
            return _key(node.value)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub) and isinstance(node.operand, ast.Constant) \
                and isinstance(node.operand.value, int) and not isinstance(node.operand.value, bool):
            return repr(-node.operand.value)
        return None

    def container_holder(self, node, scope: _Scope) -> Optional[str]:
        if isinstance(node, ast.Name):
            return self.resolve(scope, node.id)
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            cls = self.self_class(scope, node.value.id)
            if cls:
                return f"attr:{cls}.{node.attr}"
        return None

    # -- expressions
    def harmless(self, node, scope: _Scope) -> None:
        """An expression whose value is looked at, not kept or called: only what it contains matters."""
        if node is None:
            return
        if isinstance(node, (ast.Name, ast.Constant)):
            return
        self.expr(node, scope, harmless=True)

    def expr(self, node, scope: _Scope, harmless: bool = False, callee: bool = False) -> list:
        if isinstance(node, ast.Constant):
            return ["c"] if node.value is None else ["k"]
        if isinstance(node, ast.Name):
            return ["h", self.resolve(scope, node.id), self.step("load", node, node.id)]
        if isinstance(node, ast.Attribute):
            if isinstance(node.value, ast.Name):
                cls = self.self_class(scope, node.value.id)
                if cls and node.attr == "__dict__":
                    self.setattrs.append([["c"], node.lineno, cls])
                if cls:
                    return ["selfattr", cls, node.attr, node.lineno]
                holder = self.resolve(scope, node.value.id)
                if node.attr not in ("get", "keys", "__len__", "count", "index", "copy"):
                    self.container_uses.append([holder, node.lineno, f".{node.attr}"])
            elif isinstance(node.value, ast.Attribute) and isinstance(node.value.value, ast.Name):
                cls = self.self_class(scope, node.value.value.id)
                if cls and node.attr not in ("get", "keys", "__len__", "count", "index", "copy"):
                    self.container_uses.append([f"attr:{cls}.{node.value.attr}", node.lineno, f".{node.attr}"])
            base = self.expr(node.value, scope)
            if not harmless and not callee:
                self.attr_loads_other.append([base, node.attr, node.lineno])
            return ["attr", base, node.attr, node.lineno]
        if isinstance(node, ast.Subscript):
            holder = self.container_holder(node.value, scope)
            index = self.const_index(node.slice)
            if holder is None:
                inner = self.expr(node.value, scope)
                self.harmless(node.slice, scope)
                if inner[0] == "attr":
                    return ["subx", inner, index, node.lineno]
                return ["gap", "not_followed", "an element of a value the analysis does not follow", node.lineno]
            if index is None:
                self.harmless(node.slice, scope)
            return ["sub", ["h", holder], index, node.lineno]
        if isinstance(node, ast.Call):
            return self.call(node, scope)
        if isinstance(node, ast.Lambda):
            fid = self.define_function(node, scope)
            return ["fn", fid, self.step("source", node, "lambda")]
        if isinstance(node, ast.IfExp):
            self.harmless(node.test, scope)
            return ["u", [self.expr(node.body, scope), self.expr(node.orelse, scope)]]
        if isinstance(node, ast.BoolOp):
            return ["u", [self.expr(v, scope) for v in node.values]]
        if isinstance(node, ast.NamedExpr):
            value = self.expr(node.value, scope)
            target_scope = self.enclosing(scope)
            self.flow(self.store_holder(target_scope, node.target.id), value, self.step("assign", node, node.target.id))
            return value
        if isinstance(node, (ast.Compare, ast.JoinedStr, ast.FormattedValue)):
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.expr):
                    self.harmless(child, scope)
            return ["obj"]
        if isinstance(node, ast.UnaryOp):
            self.harmless(node.operand, scope)
            return ["obj"] if isinstance(node.op, ast.Not) else ["gap", "not_followed", "an operator", node.lineno]
        if isinstance(node, ast.BinOp):
            self.harmless(node.left, scope)
            self.harmless(node.right, scope)
            return ["gap", "not_followed", "an operator", node.lineno]
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            if harmless:
                for element in node.elts:
                    self.expr(element.value if isinstance(element, ast.Starred) else element, scope)
                return ["obj"]
            # containers: a display is a container whose elements are what it holds (a starred element's elements)
            cid, bag = self.new_ctr()
            for element in node.elts:
                if isinstance(element, ast.Starred):
                    self.flow(bag, ["elts", self.expr(element.value, scope), element.lineno, "unpacking"],
                              self.step("container store", element, "*"))
                else:
                    self.flow(bag, self.expr(element, scope), self.step("container store", element, ""))
            return ["ctr", cid, self.step("source", node, f"a {type(node).__name__.lower()} written out"), False]
        if isinstance(node, ast.Dict):
            if harmless:
                for key, value in zip(node.keys, node.values):
                    if key is not None:
                        self.harmless(key, scope)
                    self.expr(value, scope)
                return ["obj"]
            # a dict holds its keys and its values; `**other` adds other's
            cid, bag = self.new_ctr()
            for key, value in zip(node.keys, node.values):
                if key is None:
                    self.flow(bag, ["elts", self.expr(value, scope), value.lineno, "unpacking", "all"],
                              self.step("container store", value, "**"))
                    continue
                if not isinstance(key, ast.Constant):
                    self.flow(f"ctrk:{cid}", self.expr(key, scope), self.step("container store", key, "a key"))
                self.flow(bag, self.expr(value, scope), self.step("container store", value, ""))
            return ["ctr", cid, self.step("source", node, "a dict written out"), False, "dict"]
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            inner = _Scope("comp", f"{scope.symbol}.<comp>@{node.lineno}:{node.col_offset}", node, scope, scope.fid)
            names: Set[str] = set()
            for generator in node.generators:
                _targets_names(generator.target, names)
            inner.locals = names
            for i, generator in enumerate(node.generators):
                # containers: each target holds the elements of what its generator iterates
                iterated = self.expr(generator.iter, scope if i == 0 else inner)
                self.iterated(generator.iter, scope if i == 0 else inner, generator.iter)
                self.bind_target(generator.target, ["elts", iterated, generator.iter.lineno, "not_followed"], inner,
                                 generator.iter)
                for cond in generator.ifs:
                    self.harmless(cond, inner)
            parts = [node.key, node.value] if isinstance(node, ast.DictComp) else [node.elt]
            if harmless:
                for part in parts:
                    self.expr(part, inner)
                return ["obj"]
            cid, bag = self.new_ctr()
            for i, part in enumerate(parts):
                dest = f"ctrk:{cid}" if isinstance(node, ast.DictComp) and i == 0 else bag
                self.flow(dest, self.expr(part, inner), self.step("container store", part, "a comprehension's element"))
            return ["ctr", cid, self.step("source", node, f"a {type(node).__name__}"), False,
                    "dict" if isinstance(node, ast.DictComp) else ""]
        if isinstance(node, (ast.Yield, ast.YieldFrom)) and self.enclosing(scope).kind == "function":
            # generators: what a generator yields is an element of the generator object its call returns
            if node.value is not None:
                value = self.expr(node.value, scope)
                fid = self.enclosing(scope).fid
                if isinstance(node, ast.YieldFrom):
                    value = ["elts", value, node.lineno, "not_followed"]
                self.flow(f"yld:{fid}", value, self.step("yield", node, ""))
            return ["gap", "not_followed", "a value sent into a generator", node.lineno]
        if isinstance(node, (ast.Yield, ast.YieldFrom, ast.Await)):
            if node.value is not None:
                value = self.expr(node.value, scope)
                self.sink(value, "not_followed", node, type(node).__name__.lower())
            return ["gap", "not_followed", type(node).__name__.lower(), node.lineno]
        if isinstance(node, ast.Starred):
            value = self.expr(node.value, scope)
            self.sink(value, "unpacking", node, "starred")
            return ["gap", "unpacking", "starred", node.lineno]
        if isinstance(node, ast.Slice):
            for child in ast.iter_child_nodes(node):
                self.harmless(child, scope)
            return ["c"]
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.expr):
                value = self.expr(child, scope)
                self.sink(value, "not_followed", child, type(node).__name__)
        return ["gap", "not_followed", type(node).__name__, getattr(node, "lineno", 0)]

    def call(self, node: ast.Call, scope: _Scope) -> list:
        func = node.func
        self.call_index += 1
        cid = f"{self.file}#{self.call_index}"
        name_at, form, text = None, "other", ""
        if isinstance(func, ast.Name):
            name_at = [func.lineno, self.char(func.lineno, func.col_offset)]
            form, text = "name", func.id
            if func.id in DYNAMIC_SCOPE and self.resolve(scope, func.id) == f"var:{self.module}.{func.id}":
                where = self.enclosing(scope)
                if func.id in ("eval", "exec", "globals"):
                    _least(self.dynamic, self.module, node.lineno)
                if func.id in ("eval", "exec", "locals") or (func.id == "vars" and not node.args):
                    _least(self.dynamic, where.fid or self.module, node.lineno)
        elif isinstance(func, ast.Attribute):
            name_at = [func.end_lineno, self.char(func.end_lineno, func.end_col_offset - len(func.attr.encode()))]
            form = "attribute"
            if isinstance(func.value, ast.Name) and self.self_class(scope, func.value.id):
                form = "self_attribute"
            text = ast.unparse(func)[:120]
        elif isinstance(func, ast.Subscript):
            form, text = "subscript", ast.unparse(func)[:120]
        elif isinstance(func, ast.Call):
            form, text = "call", ast.unparse(func)[:120]
        else:
            text = ast.unparse(func)[:120]
        star = any(isinstance(a, ast.Starred) for a in node.args) or any(k.arg is None for k in node.keywords)
        starred = [i for i, a in enumerate(node.args) if isinstance(a, ast.Starred)]
        # `cls(...)`, `type(self)(...)`, `self.__class__(...)`: a construction of any class of the family, whose
        # __init__ then gets arguments no certified call shows
        maker = None
        if isinstance(func, ast.Name):
            holder = self.resolve(scope, func.id)
            fid, _, param = holder[4:].rpartition(".") if holder.startswith("var:") else ("", "", "")
            info = self.functions.get(fid)
            if info and info.get("classmethod") and info["params"] and info["params"][0][0] == param:
                maker = info["method_of"]
        elif isinstance(func, ast.Call) and isinstance(func.func, ast.Name) and func.func.id == "type" \
                and len(func.args) == 1 and isinstance(func.args[0], ast.Name):
            maker = self.self_class(scope, func.args[0].id)
        elif isinstance(func, ast.Attribute) and func.attr == "__class__" and isinstance(func.value, ast.Name):
            maker = self.self_class(scope, func.value.id)
        if maker:
            self.makers.append([maker, node.lineno])
        last = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
        site = {"id": cid, "line": node.lineno, "col": node.col_offset, "end_line": node.end_lineno,
                "end_col": node.end_col_offset, "name_at": name_at, "form": form, "text": text, "last": last,
                "caller": self.enclosing(scope).fid, "star": star, "starred": starred, "record": form != "other",
                "kw": {}}
        # getattr, setattr and patches: read by their syntax, then the call is followed as any other
        if last == "__setattr__" and len(node.args) >= 3 and form == "attribute":
            node = ast.Call(func=ast.Name(id="setattr", ctx=ast.Load()), args=node.args, keywords=node.keywords,
                            lineno=node.lineno, col_offset=node.col_offset, end_lineno=node.end_lineno,
                            end_col_offset=node.end_col_offset)
            last, form = "setattr", "name"
        if last in ("getattr", "setattr", "delattr") and len(node.args) >= 2 and form in ("name", "attribute"):
            name = node.args[1]
            base = self.expr(node.args[0], scope)
            constant = isinstance(name, ast.Constant) and isinstance(name.value, str)
            if last == "getattr" and form == "name":
                site.update({"func": ["h", self.resolve(scope, "getattr"), self.step("load", func, "getattr")],
                             "args": [], "special": "getattr"})
                self.calls.append(site)
                if constant:
                    found = ["attr", base, name.value, node.lineno]
                    if len(node.args) > 2:
                        found = ["u", [found, self.expr(node.args[2], scope)]]
                    return ["gate", cid, found]
                self.harmless(name, scope)
                cls = self.self_class(scope, node.args[0].id) if isinstance(node.args[0], ast.Name) else None
                self.getattrs.append([base, node.lineno, cls])
                if len(node.args) > 2:
                    self.sink(self.expr(node.args[2], scope), "computed_attribute", node, "getattr's default")
                return ["gate", cid, ["gap", "computed_attribute", "getattr with a computed name", node.lineno]]
            if last in ("setattr", "delattr"):
                value = self.expr(node.args[2], scope) if last == "setattr" and len(node.args) > 2 else ["c"]
                site.update({"func": self.expr(func, scope), "args": [], "special": last})
                self.calls.append(site)
                if constant:
                    if form == "name" and isinstance(node.args[0], ast.Name) and self.self_class(scope, node.args[0].id):
                        cls = self.self_class(scope, node.args[0].id)
                        self.self_stores.append([cls, name.value, node.lineno])
                        self.flow(f"attrv:{cls}.{name.value}", value if last == "setattr" else ["c"],
                                  self.step("attribute store", node, f"{last}(self, {name.value!r})"))
                    elif last == "setattr":
                        # a store through an object (allocation sites): followed into the object's holder
                        self.ostores.append([base, name.value, node.lineno, value])
                    else:
                        self.attr_stores.append([base, name.value, node.lineno])
                        self.sink(value, "not_followed", node, f"{last}(..., {name.value!r})")
                else:
                    self.harmless(name, scope)
                    cls = self.self_class(scope, node.args[0].id) if isinstance(node.args[0], ast.Name) else None
                    self.setattrs.append([base, node.lineno, cls])
                    self.sink(value, "computed_attribute", node, f"{last} with a computed name")
                return ["res", cid]
        if last in ("patch", "setattr", "delattr", "setitem") and node.args and isinstance(node.args[0], ast.Constant) \
                and isinstance(node.args[0].value, str) and "." in node.args[0].value:
            self.patches.append([node.args[0].value, node.lineno])
            if last == "patch":
                kind = self.mock_kinds.get(id(node), ("other", None))
                self.mock_patches.append([node.args[0].value, node.lineno, kind[0]])
                if kind[0] == "new":
                    site["patch_new"] = [node.args[0].value, kind[1]]
        if last in ("object", "swap_attr", "patch_object") and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant) \
                and isinstance(node.args[1].value, str):
            if self.mock_kinds.get(id(node), ("other", None))[0] == "silent_object":
                returned = next((k.value for k in node.keywords if k.arg == "return_value"), None)
                self.silent_objects.append([self.expr(node.args[0], scope), node.args[1].value, node.lineno,
                                            self.expr(returned, scope) if returned is not None else ["c"]])
                site["silent_object"] = True
            else:
                self.attr_stores.append([self.expr(node.args[0], scope), node.args[1].value, node.lineno])
        if last == "partial" and node.args:
            site["partial"] = True
        if isinstance(func, ast.Attribute) and func.attr == "get" and node.args:
            holder = self.container_holder(func.value, scope)
            index = self.const_index(node.args[0])
            if holder and index is not None:
                site["get"] = [holder, index]
        site["func"] = self.expr(func, scope, callee=True)
        site["args"] = [self.expr(a.value if isinstance(a, ast.Starred) else a, scope) for a in node.args]
        site["kw"] = {k.arg if k.arg is not None else f"**{i}": self.expr(k.value, scope)
                      for i, k in enumerate(node.keywords)}
        self.calls.append(site)
        return ["res", cid]


def _parse(text: str):
    """`ast.parse` as the declared environment reads it (pyparse); plain `ast.parse` where this module is run in the
    environment's own interpreter, which is that reading already."""
    try:
        from contextcloud import pyparse
    except ImportError:
        return ast.parse(text)
    return pyparse.parse(text)


def extract(text: str, file: str, module: str) -> Optional[Dict]:
    """One file's flows, or None when this interpreter cannot parse it."""
    try:
        tree = _parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return None
    package = Path(file).name == "__init__.py"
    try:
        return _Extractor(text, file, module, package).run(tree)
    except RecursionError:
        return None




# --------------------------------------------------------------------------------------------------- solving

class _Holder:
    __slots__ = ("values", "gaps", "out", "dyn")

    def __init__(self):
        self.values: Dict[tuple, tuple] = {}   # value -> (rank, step, the holder it came from)
        self.gaps: Dict[str, tuple] = {}       # reason -> (detail, step, the holder it came from)
        self.out: List[tuple] = []             # (destination, rank, step)
        self.dyn: List[list] = []              # constraints that read this holder's values as they arrive


def _least(held: Dict, key, value) -> None:
    """`held.setdefault(key, value)` that keeps the least value, so what is kept is not the first one the rules met."""
    if key not in held or value < held[key]:
        held[key] = value


def _sink(reason: str, detail: str) -> str:
    return f"esc:{reason}:{detail}"


class Solver:
    """Every file's flows over the whole repository, with Context Cloud's certified calls, run to a fixed point.

    A value is ("fn", function id, binding) with binding 0 (a plain function), 1 (a bound method: the first parameter
    is bound) or 2 (a functools.partial of it), ("cls", class, 0) or ("mod", module, 0). A gap is a reason, with the
    detail and the step that brought it. Each holder keeps, per value, the highest rank it arrived with and where from,
    so a witness is read back by following those links."""

    def __init__(self, facts: Dict[str, Dict], calls: Dict[tuple, list], decorators: Dict[tuple, tuple],
                 inherits: Dict[str, List[str]]):
        self.facts, self.cc, self.decorators, self.inherits = facts, calls, decorators, inherits
        self.holders: Dict[str, _Holder] = {}
        self.tmp = 0
        self.functions: Dict[str, Dict] = {}
        self.by_symbol: Dict[str, List[str]] = defaultdict(list)
        self.classes: Dict[str, Dict] = {}
        self.modules: Dict[str, str] = {}
        for file in sorted(facts):
            f = facts[file]
            self.modules[f["module"]] = file
            for fid, info in f["functions"].items():
                self.functions[fid] = dict(info, file=file)
                self.by_symbol[info["symbol"]].append(fid)
            for symbol, info in f["classes"].items():
                self.classes[symbol] = dict(info, file=file)
        self._bases: Dict[str, List[Optional[str]]] = {}
        self._mro: Dict[str, Optional[List[str]]] = {}
        self.children: Dict[str, Set[str]] = defaultdict(set)
        for cls in self.classes:
            for base in self.bases(cls):
                if base:
                    self.children[base].add(cls)
        self.sites: Dict[str, Dict] = {}
        self.callee_holder: Dict[str, str] = {}
        self.done: Dict[int, dict] = {}
        # what the prepare pass reads off every file
        self.kinds_of: Dict[str, Set[str]] = defaultdict(set)
        self.store_count: Dict[str, int] = defaultdict(int)
        self.static_kind: Dict[str, str] = {}
        self.alias_of: Dict[str, str] = {}
        self.stars: Dict[str, List[tuple]] = defaultdict(list)
        self.self_store_classes: Dict[str, Set[str]] = defaultdict(set)
        self.other_stores: Dict[str, str] = {}
        self.other_loads: Dict[str, str] = {}
        self.patched: Dict[str, str] = {}
        # lever: unittest.mock.patch by kind (mock_patch_kinds); a silent mock's holder and the calls it deferred
        self.patch_rows: Dict[str, int] = defaultdict(int)
        self.mock_rows: Dict[str, Dict[str, int]] = defaultdict(lambda: defaultdict(int))
        self.silent_holders: Dict[str, str] = {}
        self.silent_deferred: Dict[str, List[tuple]] = defaultdict(list)
        self.container_used: Dict[str, str] = {}
        self.container_flags: Dict[str, Tuple[str, str]] = {}
        self.nonliteral: Dict[str, str] = {}
        self.elem_store_count: Dict[str, int] = defaultdict(int)
        self.elems_of: Dict[str, Set[str]] = defaultdict(set)
        self.elem_loads: List[tuple] = []
        self.computed_loads: List[tuple] = []
        self.computed_target: Dict[tuple, str] = {}
        self.dynamic_scopes: Dict[str, str] = {}
        self.setattr_modules: Dict[str, str] = {}
        self.setattr_classes: Dict[str, str] = {}
        self.getattr_any: Optional[str] = None
        self.getattr_modules: Dict[str, str] = {}
        self.getattr_classes: Dict[str, str] = {}
        self.uncertified_targets: Dict[str, str] = {}
        self.uncertified_names: Dict[str, str] = {}
        self.unbound_done: Set[str] = set()
        self.incomplete: Dict[str, tuple] = {}
        self.overflow: Dict[tuple, str] = {}       # a value a full holder did not take, and that holder
        # containers
        self.ctr_escaped: Dict[str, str] = {}      # a container that reached an escape, and the escape
        self.ctr_holders: Set[str] = set()         # holders a container reached
        self.views: Set[str] = set()
        self.receivers: List[tuple] = []           # (receiver holder, constraint) of container calls and stores
        self.lost: Set[str] = set()                # container calls and stores read as before (once each)
        self.unknown_attr_reads: Dict[str, str] = {}   # attribute names read on a value the analysis does not follow
        self.invisible_attr: Dict[str, str] = {}   # self attributes read where no flow joins the reader to the store
        self.reads_any: Optional[str] = None       # outside code reading attributes by a computed name
        self.wraps_kept: List[tuple] = []          # fixes: (holder, wrapper fid, step) for @functools.wraps(fn)
        self.silent_attrs: Dict[str, list] = defaultdict(list)   # fixes: name -> [(file, line, return_value holder)]
        self.silent_reads: Dict[str, str] = {}     # fixes: a read's holder -> the silently patched name it reads
        self.silent_obj_deferred: Dict[str, list] = defaultdict(list)   # fixes: name -> [(site, handed)]
        self.silent_failed: Set[str] = set()
        self.wraps_done: Set[int] = set()
        # objects
        self.obj_escaped: Dict[tuple, str] = {}    # (class, family) of an object or class that reached an escape
        self.obj_done: Set[tuple] = set()
        self.computed_classes: Dict[str, str] = {}  # classes whose instances' attributes a computed getattr reads
        self.instance_reads: Set[str] = set()      # holders of an attribute read through an object, not a method
        self.obj_protocol: Dict[tuple, str] = {}   # (class, family) handed to a protocol callee -> the callee
        self.kept: Set[tuple] = set()              # (escape, value) kept for the gate to read, not escaping
        self.uncertified_name_sites: Dict[str, List[str]] = defaultdict(list)
        self.attr_readers: Dict[str, List[tuple]] = defaultdict(list)   # name -> (reader, reason) told of a store
        self.site_holders: Set[str] = set()
        self.dict_ctrs: Set[str] = set()           # containers that are dicts: iterating one gives its keys
        self.receiver_of: Dict[str, Optional[str]] = {}
        self.uncertified_sites: Dict[str, List[str]] = defaultdict(list)
        # results as facts (spine.write_derived): every flow into an escape, with the holder it came from and its step
        self.escape_edges: List[tuple] = []
        self.unbound_read = False                  # read_unbound has run: a holder made from now on is read as made

    # -- results as facts (spine.write_derived)
    def derived_values(self):
        for name, h in self.holders.items():
            for value, (rank, step, prev) in h.values.items():
                yield name, value[0], value[1], value[2], rank, step, prev

    def derived_gaps(self):
        for name, h in self.holders.items():
            for reason, (detail, step, prev) in h.gaps.items():
                yield name, reason, detail, step, prev

    # -- holders and edges: the store's primitives (derive.RoundSolver), which the rules below call. The earlier
    # worklist solver (`CONTEXTCLOUD_VALUEFLOW=fifo`) is retired.
    def _store_only(self, *_args, **_kwargs):
        raise NotImplementedError("value flow's rules run over a store of rounds: derive.RelSolver or derive.RoundSolver")

    allocation_sites = holder = enqueue = edge = watch = add_value = _keep_value = add_gap = push = run = _store_only

    # -- holders and edges

    def new_tmp(self, key: Optional[str] = None) -> str:
        """A holder for a value no name carries. Under the lattice semantics it is named by what makes it (`key`), so the
        name does not depend on the order the rules ran in; under the legacy one, by a counter."""
        if key is not None and getattr(self, "lattice", False):
            return "tmp:" + hashlib.blake2b(key.encode(), digest_size=8).hexdigest()
        self.tmp += 1
        return f"tmp:{self.tmp}"

    # -- containers
    @staticmethod
    def bag(cid: str) -> str:
        return f"ctr:{cid}"

    def container_escapes(self, esc: str, cid: str, step) -> None:
        """A container reached an escape: what it holds escapes with it, and what it holds is no longer known (code the
        analysis does not follow may add to it). Nested containers escape in turn."""
        self.ctr_escaped[cid] = esc
        reason, _, detail = esc[4:].partition(":")
        if detail.startswith("in a container, "):
            detail = detail[len("in a container, "):]
        bag = self.bag(cid)
        for holder in (bag, f"ctrk:{cid}"):
            self.add_gap(holder, reason if reason in _ORDER and reason != "container_stores" else "not_followed",
                         f"the container escapes: {detail}", step)
            self.edge(holder, _sink(reason, f"in a container, {detail}"), CERTAIN, step)

    def escape_container(self, value: tuple, rank: int, reason: str, detail: str, step) -> None:
        if value[1] not in self.ctr_escaped:
            self.add_value(_sink(reason, detail), value, rank, step)

    def elements(self, src: Optional[str], dst: str, file: str, line: int, reason: str = "not_followed",
                 cap: int = CERTAIN, mode: str = "") -> None:
        """dst receives the elements of the containers src holds (anything else src holds makes dst not known): what
        iterating them gives (a dict's keys), or with mode "all" a dict's keys and values (a mapping merged or spread)."""
        if src:
            self.watch(src, ["elements", dst, file, line, reason, cap, mode])

    def view(self, cid: str, kind: str) -> tuple:
        """A dict's items as a container of pairs, each pair a container of the dict's elements."""
        key = f"{cid}#{kind}"
        if key not in self.views:
            self.views.add(key)
            if kind == "pair":
                self.edge(self.bag(cid), self.bag(key), CERTAIN, None)
                self.edge(f"ctrk:{cid}", self.bag(key), CERTAIN, None)
            else:
                self.add_value(self.bag(key), self.view(cid, "pair"), CERTAIN, None)
        return ("ctr", key, 0)

    def container_call(self, site: Dict, value: tuple, rank: int, args, kws) -> None:
        """A builtin container's method called on a known container."""
        name, cid = site["last"], value[1]
        bag, res = self.bag(cid), f"res:{site['id']}"
        file, line = site["file"], site["line"]
        step = ["container call", file, line, f".{name}()"]
        if (name == "sort" and kws) or name not in CONTAINER_METHODS or site.get("star"):
            # sort(key=...) hands every element to the key; anything else is not a builtin container's method
            self.escape_container(value, rank, "outside_code", f"a container's .{name}() at {file}:{line}", step)
            self.container_call_lost(site, args, kws)
            return
        if name in CONTAINER_STORE_ONE:
            at = CONTAINER_STORE_ONE[name]
            if len(args) > at and args[at]:
                self.edge(args[at], bag, CERTAIN, step)
        if name in CONTAINER_STORE_KEYED:
            for a, dest in zip(args[:2], (f"ctrk:{cid}", bag)):
                if a:
                    self.edge(a, dest, CERTAIN, step)
        if name in CONTAINER_STORE_ITER:
            for a in args:
                self.elements(a, bag, file, line, mode="all" if name in ("update", "__ior__") else "")
                if name == "update" and a:      # a mapping's keys and values, or pairs: their elements
                    t = self.new_tmp(f"update|{site['id']}|{a}")
                    self.elements(a, t, file, line)
                    self.elements(t, bag, file, line)
            for a in kws.values():
                if a:
                    self.edge(a, bag, CERTAIN, step)
        if name in CONTAINER_READ:
            self.edge(bag, res, rank, step)
            if name in ("get", "pop") and len(args) > 1 and args[1]:
                self.edge(args[1], res, CERTAIN, step)
        if name in ("values", "keys"):
            made = ("ctr", f"{cid}#{name}", 0)
            self.edge(bag if name == "values" else f"ctrk:{cid}", self.bag(made[1]), rank, step)
            self.add_value(res, made, rank, step)
        elif name in CONTAINER_VIEW:
            self.add_value(res, value, rank, step)
        if name == "items":
            self.add_value(res, self.view(cid, "items"), rank, step)
        if name == "popitem":
            self.add_value(res, self.view(cid, "pair"), rank, step)
        if name in CONTAINER_DERIVE:
            made = ("ctr", f"{site['id']}#{cid}", 0)
            self.edge(bag, self.bag(made[1]), rank, step)
            self.edge(f"ctrk:{cid}", f"ctrk:{made[1]}", rank, step)
            for a in args:
                self.elements(a, self.bag(made[1]), file, line)
            self.add_value(res, made, CERTAIN, step)

    def container_call_lost(self, site: Dict, args, kws) -> None:
        """A container method's call whose receiver may not be a known container: read as it was before containers."""
        if site["id"] in self.lost:
            return
        self.lost.add(site["id"])
        if self.static_call(site, args, kws):
            return
        # the receiver as evaluated when the call was read (evaluating it again now would read a container load that
        # finish_containers no longer completes)
        recv = self.receiver_of.get(site["id"]) or self.eval(site["func"][1], site["file"])
        callee = self.new_tmp(f"callee|{site['id']}")
        if recv is None:
            self.add_gap(callee, "not_followed", "an attribute of a constant", ["gap", site["file"], site["line"], ""])
        else:
            self.watch(recv, ["attr", callee, site["func"][2], site["file"], site["func"][3], "not a container"])
        self.callee_holder[site["id"]] = callee
        self.value_call(site, callee, args, kws)
        self.uncertified_bookkeeping(site)

    def uncertified_bookkeeping(self, site: Dict) -> None:
        file = site["file"]
        for target, resolution, candidates, raw in self.cc_rows(site):
            for named in [raw, target] + list(candidates or []):
                if isinstance(named, str):
                    _least(self.uncertified_targets, named, f"{file}:{site['line']}")
                    self.uncertified_sites[named].append(site["id"])
        if site["form"] == "attribute" and site.get("last"):
            _least(self.uncertified_names, site["last"], f"{file}:{site['line']}")
            self.uncertified_name_sites[site["last"]].append(site["id"])

    def is_container_call(self, site: Dict) -> bool:
        """A call of a builtin container's method by name, on an expression (not self), that the call graph did not
        certify into the project."""
        func = site.get("func")
        # every method name: one a container does not have, called on a container, makes it escape (container_call)
        if site["form"] != "attribute" or not func or func[0] != "attr":
            return False
        rows = self.cc_rows(site)
        if rows and all(r[1] == "semantic" and r[0] for r in rows) and any(
                r[0] in self.by_symbol or r[0] in self.classes for r in rows):
            return False
        return True

    def stored_lost(self, sid: str, values: List[Optional[str]], file: str, line: int, why: str) -> None:
        if sid in self.lost:
            return
        self.lost.add(sid)
        for v in values:
            if v:
                self.edge(v, _sink("not_followed", f"stored in {why} at {file}:{line}"), CERTAIN,
                          ["container store", file, line, why])

    def builder(self, site: Dict, target: str, args, kws) -> None:
        """A builtin that builds a container from its arguments' elements, or picks one of them."""
        res, file, line = f"res:{site['id']}", site["file"], site["line"]
        step = ["call", file, line, site["text"]]
        if target in CONTAINER_PICKERS:
            if len(args) == 1:
                self.elements(args[0], res, file, line)
            else:
                for i, a in enumerate(args):
                    if a and (target != "builtins.next" or i > 0):
                        self.edge(a, res, CERTAIN, step)
                if target == "builtins.next" and args:
                    self.elements(args[0], res, file, line)
            return
        made = ("ctr", site["id"], 0)
        if target in ("builtins.dict", "collections.OrderedDict", "weakref.WeakValueDictionary",
                      "weakref.WeakKeyDictionary"):
            self.dict_ctrs.add(made[1])
        self.add_value(res, made, CERTAIN, step)
        bag = self.bag(made[1])
        if target in ("builtins.enumerate", "builtins.zip"):
            pair = ("ctr", f"{site['id']}#pair", 0)
            self.add_value(bag, pair, CERTAIN, step)
            bag = self.bag(pair[1])
        for a in args:
            self.elements(a, bag, file, line, mode="all" if made[1] in self.dict_ctrs else "")
            if target == "builtins.dict" and a:         # pairs: their elements
                t = self.new_tmp(f"pairs|{site['id']}|{a}")
                self.elements(a, t, file, line)
                self.elements(t, bag, file, line)
        for key, a in kws.items():
            if not a:
                continue
            if key.startswith("**"):
                self.elements(a, bag, file, line, "unpacking", mode="all")
            else:
                self.edge(a, bag, CERTAIN, step)

    def container_aliases(self) -> bool:
        """A container held where code the analysis does not follow can read it (an attribute read through an object
        not followed, a class attribute, a computed getattr or vars, a module read through an object not followed)
        escapes: that code may add to it and call what it holds."""
        changed = False
        anywhere = self.getattr_any or self.reads_any or self.unknown_attr_reads.get("__dict__")
        for name in sorted(self.ctr_holders):
            why = None
            if name.startswith("attr:"):
                # objects: an attribute is read invisibly only through an object that escaped (object_escapes: every
                # value its attributes hold escapes, a container with them), a computed getattr or setattr on an object
                # of the class, or a self read no flow joins to the store; a value the analysis lost is one that
                # escaped, so a read through it reads an escaped object
                cls, _, attr = name[5:].rpartition(".")
                if cls in self.getattr_classes or cls in self.setattr_classes:
                    why = f"{cls}'s attributes are read or written by a computed name at " \
                          f"{self.getattr_classes.get(cls) or self.setattr_classes.get(cls)}"
                elif attr in self.invisible_attr:
                    why = f"self.{attr} is read at {self.invisible_attr[attr]} where no flow joins it to the store"
            elif name.startswith("cattr:"):
                why = "a class attribute, read through lookups the analysis does not follow"
            elif name.startswith("var:"):
                symbol = name[4:]
                module, attr = _owner(symbol), symbol.rsplit(".", 1)[-1]
                if module in self.modules:
                    if module in self.getattr_modules:
                        why = f"getattr with a computed name on module {module} at {self.getattr_modules[module]}"
                    elif attr in self.unknown_attr_reads or attr in self.other_loads:
                        why = f".{attr} is read through an object the analysis does not follow at " \
                              f"{self.unknown_attr_reads.get(attr) or self.other_loads.get(attr)}"
            if not why:
                continue
            for value, (rank, _s, _p) in sorted(self.holders[name].values.items(), key=repr):
                if value[0] == "ctr" and value[1] not in self.ctr_escaped:
                    self.escape_container(value, rank, "not_followed", f"held by {name}: {why}",
                                          ["container", "", 0, why])
                    changed = True
        return changed

    def receivers_without_values(self) -> None:
        """A container call or store whose receiver holds nothing at all: what it stores is lost, as before."""
        for recv, constraint in self.receivers:
            h = self.holders.get(recv)
            if h is not None and (h.values or h.gaps):
                continue
            self.lose(constraint)

    def lose(self, constraint: list) -> None:
        kind = constraint[0]
        if kind == "cmethod":
            _, site, args, kws = constraint
            self.container_call_lost(site, args, kws)
        elif kind == "cstore":
            _, sid, values, file, line = constraint
            self.stored_lost(sid, values, file, line, "a container the analysis does not follow")
        elif kind == "bindcall":
            _, site, fid, args, kws = constraint
            done = self.done.setdefault(("bindcall", id(constraint)), {})
            if "lost" not in done:
                done["lost"] = 1
                self.bindcall_lost(site, fid, args, kws)
        elif kind == "ostore":
            _, sid, v, attr, file, line = constraint
            if sid not in self.lost:
                self.stored_elsewhere(attr, f"{file}:{line}")
                self.stored_lost(sid, [v], file, line, f".{attr} of an object not known")
        elif kind == "aug":
            _, sid, holder, value, _const, file, line = constraint
            if sid not in self.lost:
                self.add_gap(holder, "not_followed", "augmented assignment", ["assign", file, line, "augmented assignment"])
                self.stored_lost(sid, [value], file, line, "an augmented assignment")

    # -- pytest fixtures
    def fixtures_to_tests(self) -> None:
        """Pass-through: pytest calls a test function with, for each parameter, the value of the fixture of that name
        visible from its file (the same module, or a conftest.py in its directory or above). So a fixture's return
        goes to the parameters that request it; a parameter no project fixture names (a fixture outside the project,
        a parametrized argument) is not known."""
        self.by_fixture: Dict[str, List[str]] = defaultdict(list)
        for fid, info in self.functions.items():
            if info.get("fixture"):
                self.by_fixture[info["fixture"]].append(fid)
        self.dynamic_fixtures = any(f.get("getfixturevalue") for f in self.facts.values())

        def visible(fixture: str, test_file: str) -> bool:
            ffile = self.functions[fixture]["file"]
            if ffile == test_file:
                return True
            fdir, tdir = str(Path(ffile).parent), str(Path(test_file).parent)
            return Path(ffile).name == "conftest.py" and (fdir == "." or tdir == fdir or tdir.startswith(fdir + "/"))

        for fid, info in sorted(self.functions.items()):
            name = Path(info["file"]).name
            if not (info["symbol"].rsplit(".", 1)[-1].startswith("test") and not info.get("decorators")
                    and (name.startswith("test_") or name.endswith("_test.py"))):
                continue
            cls = info.get("method_of")
            if cls and self.classes.get(cls, {}).get("bases"):
                continue                    # a unittest-style class: no fixtures by parameter
            params = [p for p, k in info["params"] if k in ("po", "pk", "ko")]
            if cls:
                params = params[1:]
            step = ["fixture", info["file"], info["line"], "a pytest fixture's value"]
            for param in params:
                found = [fx for fx in self.by_fixture.get(param, []) if visible(fx, info["file"])]
                for fx in found:
                    if self.functions[fx]["generator"] or self.functions[fx]["async"]:
                        self.add_gap(f"var:{fid}.{param}", "not_followed", f"the fixture {fx} yields its value", step)
                    else:
                        self.edge(f"ret:{fx}", f"var:{fid}.{param}", CERTAIN, step)
                if not found:
                    self.add_gap(f"var:{fid}.{param}", "outside_code", f"{param}: a fixture outside the project or a "
                                                                        f"parametrized argument", step)

    def fixture_only(self, fid: str) -> bool:
        """A fixture function whose value reached no escape but its decorator: pytest only hands its return to the
        tests that request it (fixtures_to_tests), so what it returns does not escape."""
        info = self.functions.get(fid, {})
        if not info.get("fixture") or self.dynamic_fixtures:
            return False
        for name, h in self.holders.items():
            if not name.startswith("esc:") or not any(v[0] == "fn" and v[1] == fid for v in h.values):
                continue
            if not (("decorated by" in name and "pytest" in name)
                    or f"passed at {info['file']}:{info['first_line']} to a callee not known" in name):
                return False
        return True

    # -- objects
    def dataclass_init(self, cls: str) -> Optional[List[tuple]]:
        """The fields a dataclass's generated __init__ stores, (declaring class, name, keyword only), its bases' first;
        None when cls is not a dataclass whose __init__ is generated."""
        info = self.classes.get(cls, {}).get("dataclass")
        if not info or not info.get("init") or "__init__" in self.classes[cls]["methods"]:
            return None
        order = self.mro(cls)
        if order is None:
            return None
        fields: Dict[str, tuple] = {}
        for klass in reversed(order):
            dc = self.classes[klass].get("dataclass")
            if not dc:
                continue
            for name, init, only, stored in dc["fields"]:
                if init:
                    fields[name] = (klass if stored else None, name, only)
                else:
                    fields.pop(name, None)
        return list(fields.values())

    def site_holder(self, site: str, cls: str, name: str) -> str:
        """The holder of .name of the objects made at one allocation site (feeding the per-class holder, which reads
        through self and objects of no known site read)."""
        holder = f"attrs:{site}|{cls}.{name}"
        if holder not in self.site_holders:
            self.site_holders.add(holder)
            self.edge(holder, f"attr:{cls}.{name}", CERTAIN, None)
        return holder

    def store_fields(self, cls: str, fields: List[tuple], site: Dict, args, kws, rank: int, made: str = None) -> None:
        step = ["argument", site["file"], site["line"], f"constructs {cls}"]
        positional = [f for f in fields if not f[2]]
        named = {f[1]: f for f in fields}
        if site.get("star"):
            for owner, name, _only in fields:
                if owner:
                    self.add_gap(self.site_holder(made, owner, name) if made else f"attrv:{owner}.{name}", "unpacking",
                                 f"constructed with unpacking at {site['file']}:{site['line']}", step)
            for a in list(args) + list(kws.values()):
                if a:
                    self.edge(a, _sink("unpacking", f"into the construction of {cls}"), CERTAIN, step)
            return
        for i, a in enumerate(args):
            if not a:
                continue
            if i < len(positional) and positional[i][0]:
                owner, name = positional[i][0], positional[i][1]
                self.edge(a, self.site_holder(made, owner, name) if made else f"attr:{owner}.{name}", rank, step)
            elif i >= len(positional):
                self.edge(a, _sink("unpacking", f"into the construction of {cls}"), CERTAIN, step)
        for key, a in kws.items():
            if not a:
                continue
            field = named.get(key)
            if field and field[0]:
                self.edge(a, self.site_holder(made, field[0], key) if made else f"attr:{field[0]}.{key}", rank, step)
            elif not field:
                self.edge(a, _sink("unpacking", f"into the construction of {cls}"), CERTAIN, step)

    def instance_attribute(self, t: str, value: tuple, rank: int, attr: str, file: str, line: int, prev) -> None:
        """`obj.attr` read through an object of a project class (exactly the class, or one below it for `self`)."""
        cls, family = value[1], value[2] == 1
        site = value[2] if isinstance(value[2], str) else None
        step = ["attribute load", file, line, f".{attr} of an object of {cls}"]
        for klass in sorted(self.family(cls)) if family else [cls]:
            order = self.mro(klass) or self.pmro(klass)
            if order is None:
                self.add_gap(t, "outside_code", f"class {klass} has a base outside the project, which may bind .{attr}",
                             step, prev)
                continue
            if any(self.lookup(klass, hook)[0] == "def" for hook in ("__getattr__", "__getattribute__")):
                self.instance_reads.add(t)
                self.add_gap(t, "not_followed", f"class {klass} defines __getattr__ or __getattribute__", step, prev)
                continue
            fields = {name for k in order for name, *_r in (self.classes[k].get("dataclass") or {}).get("fields", [])}
            kind, found = ("absent", None) if attr in fields else self.lookup(klass, attr)
            if kind is None:
                self.add_gap(t, "outside_code", found, step, prev)
                continue
            if kind == "value":
                self.add_gap(t, "class_value", f"{attr} is bound in the body of class {found}", step, prev)
                continue
            if kind == "def":
                info = self.functions[found]
                if info["first_line"] != info["line"] and not (info["static"] or info["classmethod"]):
                    # fixes: a decorated method is what its decorators return, bound in the class body; read through an
                    # object, a plain function there is bound as a method, and anything else (a property, an object
                    # with __get__, a bound method, a value not known) is not followed (`bindmethod`)
                    self.watch(f"cattr:{info['method_of']}.{attr}", ["bindmethod", t, info["symbol"], step, prev, value])
                    self.method_patched(t, found, attr, step)
                    continue
                self.add_value(t, ("fn", found, 0 if info["static"] else 1), rank,
                               ["source", info["file"], info["line"], f"{info['symbol']} read through an object"], prev)
                self.method_patched(t, found, attr, step)
                continue
            self.instance_reads.add(t)
            storing = [k for k in order if k in self.self_store_classes.get(attr, set())]
            self.told_of_stores(t, attr, "attribute_elsewhere", step)
            if site:
                # allocation sites: what this object's class stores through self, and what was stored on objects made
                # at its site (by its construction, or through the object)
                for k in storing:
                    self.edge(f"attrv:{k}.{attr}", t, rank, step)
                for k in order:
                    self.edge(self.site_holder(site, k, attr), t, rank, step)
            else:
                if not storing:
                    self.add_gap(t, "not_followed", f"no class of {klass} stores .{attr}", step, prev)
                    continue
                for k in storing:
                    self.edge(f"attr:{k}.{attr}", t, rank, step)
            if klass in self.setattr_classes:
                self.add_gap(t, "computed_attribute", f"setattr with a computed name on an object of {klass} at "
                                                      f"{self.setattr_classes[klass]}", step, prev)

    def told_of_stores(self, t: str, name: str, reason: str, step) -> None:
        """A read of .name, told when a store through an object the analysis does not know may set it."""
        self.attr_readers[name].append((t, reason, step))
        if name in self.silent_attrs:
            # fixes: .name may be a silent mock patch.object set (`silent_objects`): a call through it is followed
            file, line, _r = (min(self.silent_attrs[name]) if getattr(self, "lattice", False) else self.silent_attrs[name][0])
            self.silent_reads[t] = name
            self.add_gap(t, "rebound_global", f".{name} may be a mock patch.object sets at {file}:{line}", step)
        if name in self.other_stores:
            self.add_gap(t, reason, f".{name} is stored through another object at {self.other_stores[name]}", step)

    def stored_elsewhere(self, name: str, where: str) -> None:
        held = self.other_stores.get(name)
        if held is not None and (where >= held or not getattr(self, "lattice", False)):
            return              # (the lattice semantics keeps the least place, and tells the readers again when it moves)
        self.other_stores[name] = where
        for t, reason, step in self.attr_readers.get(name, ()):
            self.add_gap(t, reason, f".{name} is stored through another object at {where}", step)

    def object_classes(self, cls: str, family: bool) -> Set[str]:
        """The classes an escaped object may be, and so whose attributes (their holders, by the classes that store
        them) it carries."""
        out: Set[str] = set()
        for klass in (self.family(cls) if family else {cls}):
            out |= set(self.mro(klass) or [klass])
        return out

    def object_escapes(self) -> bool:
        """An object (or a class, whose objects outside code may make) that reached an escape: outside code may call its
        methods with anything (their callers are not all seen), may rebind its attributes (their holders are not known),
        and may hand on what they hold (it escapes). A class whose objects' attributes a computed getattr reads: what
        they hold escapes."""
        changed = False
        by_class: Dict[str, List[str]] = defaultdict(list)           # every holder of a class's attributes
        by_site: Dict[tuple, List[str]] = defaultdict(list)          # (site, class) -> holders of that site
        for holder in self.holders:
            if holder.startswith("attr:") or holder.startswith("attrv:"):
                by_class[holder.split(":", 1)[1].rpartition(".")[0]].append(holder)
            elif holder.startswith("attrs:"):
                site, _, rest = holder[6:].partition("|")
                cls_ = rest.rpartition(".")[0]
                by_class[cls_].append(holder)
                by_site[(site, cls_)].append(holder)
        for (cls, family), callee in sorted(self.obj_protocol.items(), key=str):
            if ("protocol", cls, family) in self.obj_done or cls not in self.classes:
                continue
            self.obj_done.add(("protocol", cls, family))
            changed = True
            names = set(OBJECT_PROTOCOLS.get(callee) or ()) | (self.outside_bound(cls) or set())
            for klass in sorted(self.family(cls) if family else {cls}):
                for fid in self.by_class_methods(klass):
                    if self.functions[fid]["symbol"].rsplit(".", 1)[-1] in names:
                        self.mark(fid, "outside_code", f"{callee} may call the {klass} object's protocol methods", None)
        work = [(cls, tag, esc, "outside") for (cls, tag), esc in sorted(self.obj_escaped.items(), key=str)]
        work += [(cls, True, where, "computed") for cls, where in sorted(self.computed_classes.items())]
        for cls, tag, where, why in work:
            if (cls, tag, why) in self.obj_done or cls not in self.classes:
                continue
            self.obj_done.add((cls, tag, why))
            changed = True
            family = tag == 1
            site = tag if isinstance(tag, str) else None
            classes = self.object_classes(cls, family)
            if why == "outside":
                detail = f"an object of {cls} reaches outside code ({where[4:].partition(':')[2][:80]})"
                for klass in sorted(self.family(cls) if family else {cls}):
                    for fid in self.by_class_methods(klass):
                        self.mark(fid, "outside_code", detail, None)
            else:
                detail = f"a getattr with a computed name reads the attributes of an object of {cls} at {where}"
            if site:
                # allocation sites: an object made at one site rebinds its own attributes (that site's holders, and the
                # per-class ones, which reads through self see) and hands on what it holds (its site's values and what
                # its class stores through self); objects made at other sites are not touched
                gapped = [h for k in classes for h in by_site.get((site, k), [])] + \
                         [h for k in classes for h in by_class.get(k, ()) if h.startswith("attr:")]
                escaping = [h for k in classes for h in by_site.get((site, k), [])] + \
                           [h for k in classes for h in by_class.get(k, ()) if h.startswith("attrv:")]
            else:
                gapped = escaping = [h for k in classes for h in by_class.get(k, ())]
            for name in sorted(set(gapped)):
                if why == "outside":
                    self.add_gap(name, "outside_code", f"{detail}, which can rebind it", None)
            for name in sorted(set(escaping)):
                self.edge(name, _sink("not_followed" if why == "outside" else "computed_attribute",
                                      f"held by {name.split(':', 1)[1]}: {detail}"), CERTAIN, None)
        return changed

    def by_class_methods(self, cls: str) -> List[str]:
        if not hasattr(self, "_class_methods"):
            self._class_methods: Dict[str, List[str]] = defaultdict(list)
            for fid, info in self.functions.items():
                if info.get("method_of"):
                    self._class_methods[info["method_of"]].append(fid)
        out = []
        for klass in self.mro(cls) or [cls]:
            out += self._class_methods.get(klass, [])
        return sorted(out)

    # -- classes
    def bases(self, cls: str) -> List[Optional[str]]:
        """Each written base of a project class as a project class, or None for one outside the project or not known
        (Jedi's `inherits` edges name it; the base's last name as written picks among them)."""
        if cls in self._bases:
            return self._bases[cls]
        out: List[Optional[str]] = []
        jedi = self.inherits.get(cls, [])
        for text in self.classes[cls]["bases"]:
            if text == "object":
                continue
            found = None
            if text != "?" and not text.endswith("[]"):
                last = text.rsplit(".", 1)[-1]
                matches = sorted({b for b in jedi if b.rsplit(".", 1)[-1] == last})
                if len(matches) == 1 and matches[0] in self.classes:
                    found = matches[0]
            out.append(found)
        self._bases[cls] = out
        return out

    def outside_bound(self, cls: str) -> Optional[Set[str]]:
        """The names cls's outside bases (and their bases) define or store on self, read by importing them when they are
        in the standard library: their classes' namespaces and every `self.<name> =` in their source. None when any
        base cannot be read so."""
        cache = self.__dict__.setdefault("_outside_bound", {})
        if cls in cache:
            return cache[cls]
        cache[cls] = None
        names: Set[str] = set()
        seen, stack = set(), [cls]
        while stack:
            klass = stack.pop()
            if klass in seen:
                continue
            seen.add(klass)
            jedi = self.inherits.get(klass, [])
            for text, base in zip(self.classes[klass]["bases"], self.bases(klass)):
                if base is not None:
                    stack.append(base)
                    continue
                if text == "object":
                    continue
                last = text.rsplit(".", 1)[-1]
                outside = sorted({b for b in jedi if b.rsplit(".", 1)[-1] == last and b not in self.classes})
                found = _outside_names(outside[0]) if len(outside) == 1 else None
                if found is None:
                    return None
                names |= found
        cache[cls] = names
        return names

    def outside_new(self, cls: str) -> bool:
        """Whether an outside base of cls (or one not read) may define __new__: a construction of cls then may not
        return an object of cls. Read by importing standard library bases, as outside_bound does."""
        cache = self.__dict__.setdefault("_outside_new", {})
        if cls not in cache:
            cache[cls] = True
            if self.outside_bound(cls) is not None:
                found = False
                for klass in [cls] + [b for b in self.ancestors_of(cls)]:
                    jedi = self.inherits.get(klass, [])
                    for text, base in zip(self.classes[klass]["bases"], self.bases(klass)):
                        if base is None and text != "object":
                            last = text.rsplit(".", 1)[-1]
                            outside = sorted({b for b in jedi if b.rsplit(".", 1)[-1] == last and b not in self.classes})
                            found = found or (len(outside) != 1 or _outside_defines_new(outside[0]))
                cache[cls] = found
        return cache[cls]

    def outside_fetches(self, cls: str) -> bool:
        """Whether an outside base of cls fetches attributes by a computed name (so it may call any method)."""
        self.outside_bound(cls)          # reads the bases' sources
        for klass in [cls] + self.ancestors_of(cls):
            for b in self.inherits.get(klass, []):
                if b not in self.classes and b in _OUTSIDE_FETCHES:
                    return True
        return False

    def ancestors_of(self, cls: str) -> List[str]:
        out, stack = [], [cls]
        while stack:
            for b in self.bases(stack.pop()):
                if b and b not in out:
                    out.append(b)
                    stack.append(b)
        return out

    def pmro(self, cls: str) -> Optional[List[str]]:
        """The project classes of cls's method resolution order, when its outside bases are read by outside_bound."""
        info = self.classes[cls]
        if info.get("keywords") or info.get("decorated") or self.outside_bound(cls) is None:
            return None
        out, seen, queue = [], set(), [cls]
        while queue:                     # the project ancestors, nearest first (the outside ones are read by name)
            klass = queue.pop(0)
            if klass in seen:
                continue
            seen.add(klass)
            out.append(klass)
            queue += [b for b in self.bases(klass) if b]
        return out

    def mro(self, cls: str) -> Optional[List[str]]:
        """The class's method resolution order, when every class in it is the project's; None otherwise."""
        if cls in self._mro:
            return self._mro[cls]
        self._mro[cls] = None
        bases = self.bases(cls)
        if any(b is None for b in bases) or self.classes[cls].get("keywords") or self.classes[cls].get("decorated"):
            return None
        seqs = []
        for base in bases:
            m = self.mro(base)
            if m is None:
                return None
            seqs.append(list(m))
        seqs.append(list(bases))
        out = [cls]
        while True:
            seqs = [s for s in seqs if s]
            if not seqs:
                break
            for seq in seqs:
                head = seq[0]
                if not any(head in s[1:] for s in seqs):
                    break
            else:
                return None
            out.append(head)
            for s in seqs:
                if s and s[0] == head:
                    s.pop(0)
        self._mro[cls] = out
        return out

    def family(self, cls: str) -> Set[str]:
        seen, stack = {cls}, [cls]
        while stack:
            for child in self.children.get(stack.pop(), ()):
                if child not in seen:
                    seen.add(child)
                    stack.append(child)
        return seen

    def lookup(self, cls: str, name: str) -> Tuple[Optional[str], Optional[str]]:
        """`name` looked up on a project class: ("def", function id), ("value", class) for another binding in a class
        body, ("absent", None) when no class in its order binds it, or (None, why) when the order is not known."""
        order, bound = self.mro(cls), set()
        if order is None:
            # an outside base read by its names (outside_bound): a name it does not bind is the project's alone
            order = self.pmro(cls)
            bound = self.outside_bound(cls) if order is not None else None
            if order is None or bound is None:
                return None, f"class {cls} has a base outside the project or not known"
        for klass in order:
            info = self.classes[klass]
            if name in info["names"]:
                fids = [f for f in self.by_symbol.get(f"{klass}.{name}", ()) if self.functions[f]["method_of"] == klass]
                if len(fids) == 1 and name in info["methods"] and self.store_count.get(f"cattr:{klass}.{name}", 0) == 1:
                    return "def", fids[0]
                return "value", klass
        if name in bound:
            return None, f"an outside base of {cls} binds {name}"
        return "absent", None

    # -- expressions
    def eval(self, expr: list, file: str) -> Optional[str]:
        """A holder carrying an expression's value, or None when the value cannot be a function."""
        kind = expr[0]
        if kind == "c":
            return None
        if kind in ("k", "obj", "lit"):
            # a value that is not a function (a constant, a container, a comparison): calling it runs nothing, while a
            # method read from it is a builtin's
            if "const:obj" not in self.holders or getattr(self, "lattice", False):
                # (under the lattice semantics every file that reads one adds it, and the least step is kept)
                self.add_value("const:obj", ("obj", "a value that is not a function", 0), CERTAIN,
                               ["source", file, 0, "a value that is not a function"])
            return "const:obj"
        if kind == "h":
            return expr[1]
        if kind == "res":
            return f"res:{expr[1]}"
        if kind == "gate":
            return self.eval(expr[2], file)
        t = self.new_tmp(f"eval|{file}|{json.dumps(expr, default=str)}")
        if kind == "ctr":
            if len(expr) > 4 and expr[4] == "dict":
                self.dict_ctrs.add(expr[1])
            self.add_value(t, ("ctr", expr[1], 0), CERTAIN, expr[2])
        elif kind == "elts":
            self.elements(self.eval(expr[1], file), t, file, expr[2], expr[3], mode=expr[4] if len(expr) > 4 else "")
        elif kind == "enter":
            src = self.eval(expr[1], file)
            if src:
                self.watch(src, ["enter", t, file, expr[2], expr[3]])
        elif kind == "fn":
            self.add_value(t, ("fn", expr[1], 0), CERTAIN, expr[2])
        elif kind == "cls":
            self.add_value(t, ("cls", expr[1], 0), CERTAIN, expr[2])
        elif kind == "gap":
            self.add_gap(t, expr[1], expr[2], ["gap", file, expr[3], expr[2]])
        elif kind == "u":
            for part in expr[1]:
                h = self.eval(part, file)
                if h:
                    self.edge(h, t, CERTAIN, None)
        elif kind == "attr":
            base = self.eval(expr[1], file)
            if base is None:
                self.add_gap(t, "not_followed", "an attribute of a constant", ["gap", file, expr[3], ""])
            else:
                self.watch(base, ["attr", t, expr[2], file, expr[3]])
        elif kind == "selfattr":
            self.selfattr(t, expr[1], expr[2], file, expr[3])
        elif kind == "sub":
            self.subscript(t, expr[1][1], expr[2], file, expr[3])
        elif kind == "subx":
            base = self.eval(expr[1], file)
            if base is not None:
                self.watch(base, ["subx", t, expr[2], file, expr[3]])
            else:
                self.add_gap(t, "not_followed", "an element of a constant", ["gap", file, expr[3], ""])
        else:
            self.add_gap(t, "not_followed", kind, ["gap", file, 0, kind])
        return t

    def selfattr(self, t: str, cls: str, name: str, file: str, line: int) -> None:
        """`self.name` read in a method of `cls`: a method of the class (or of a class below it, whichever runs), or an
        attribute of self stored in this class alone."""
        step = ["attribute load", file, line, f"self.{name}"]
        family = sorted(self.family(cls))
        defs, absent = [], True
        for klass in family:
            kind, what = self.lookup(klass, name)
            if kind is None:
                self.add_gap(t, "outside_code", f"{what}: it may bind {name}", step)
                _least(self.invisible_attr, name, f"{file}:{line}")
                return
            if kind == "value":
                self.add_gap(t, "class_value", f"{name} is bound in the body of class {what}", step)
                _least(self.invisible_attr, name, f"{file}:{line}")
                return
            if kind == "def":
                defs.append(what)
        stores = self.self_store_classes.get(name, set())
        if defs:
            if stores:
                self.add_gap(t, "attribute_elsewhere", f"self.{name} is a method and also stored on self", step)
                _least(self.invisible_attr, name, f"{file}:{line}")
            for fid in sorted(set(defs)):
                info = self.functions[fid]
                self.add_value(t, ("fn", fid, 0 if info["static"] else 1), CERTAIN,
                               ["source", info["file"], info["line"], f"{info['symbol']} read as self.{name}"])
                self.method_patched(t, fid, name, step)
            return
        related = set()
        for klass in family:
            related |= set(self.mro(klass) or self.pmro(klass) or [klass])
        storing = stores & related
        if not storing:
            _least(self.invisible_attr, name, f"{file}:{line}")
            self.add_gap(t, "not_followed", f"self.{name} is stored by no class of {cls}", step)
            return
        # pass-through: self.x stored by any class an instance here can be (a base class's setUp, for instance): what
        # each of them stores, the union complete
        for klass in sorted(storing - {cls}):
            self.edge(f"attr:{klass}.{name}", t, CERTAIN, step)
        self.told_of_stores(t, name, "attribute_elsewhere", step)
        for klass in family:
            if klass in self.setattr_classes:
                self.add_gap(t, "computed_attribute", f"setattr with a computed name on an instance of {klass} at "
                                                      f"{self.setattr_classes[klass]}", step)
                break
        self.edge(f"attr:{cls}.{name}", t, CERTAIN, step)

    def method_patched(self, t: str, fid: str, name: str, step) -> None:
        info = self.functions[fid]
        self.told_of_stores(t, name, "rebound_global", step)
        if info["method_of"] in self.setattr_classes:
            self.add_gap(t, "computed_attribute", f"setattr with a computed name on {info['method_of']} at "
                                                  f"{self.setattr_classes[info['method_of']]}", step)
        if info["symbol"] in self.patched:
            self.add_gap(t, "rebound_global", f"{info['symbol']} is patched at {self.patched[info['symbol']]}", step)

    # -- containers
    def canonical(self, name: str) -> str:
        seen = set()
        while name in self.alias_of and name not in seen:
            seen.add(name)
            name = self.alias_of[name]
        return name

    def subscript(self, t: str, holder: str, key: Optional[str], file: str, line: int) -> None:
        holder = self.canonical(holder)
        if key is None:
            # containers: an index that is not a constant reads any element of the containers held there
            step = ["container load", file, line, "[an index that is not a constant]"]
            self.computed_loads.append((holder, step))
            self.computed_target[(holder, line, file)] = t
            return
        self.elem_loads.append((holder, key, t, ["container load", file, line, f"[{key}]"]))

    def container_escape(self, holder: str) -> Optional[Tuple[str, str]]:
        """Why a container's elements are not all its stores: what the holder itself is not sure of (a `**kwargs`, a
        rebound name), a store at a computed index, a use as a value (it may be changed there), a binding to something
        not written out, or, for an attribute, a read through another object."""
        own = self.holders.get(holder)
        if own is not None and own.gaps:
            reason, (detail, _s, _p) = min(own.gaps.items(), key=lambda kv: (_ORDER.get(kv[0], 99), kv[0]))
            return reason, f"the container is not known: {detail}"
        if holder in self.container_flags:
            return self.container_flags[holder]
        use = self.container_used.get(holder)
        if use:
            return "not_followed", f"the container is used as a value at {use}"
        for dst, _rank, step in self.holder(holder).out:
            if not (step and step[0] == "import"):
                where = f" at {step[1]}:{step[2]}" if step else ""
                return "not_followed", f"the container is used as a value{where}"
        if holder in self.nonliteral:
            return "not_followed", f"bound at {self.nonliteral[holder]} to a value the analysis does not follow"
        if holder.startswith("var:"):
            fid, _, name = holder[4:].rpartition(".")
            if fid in self.functions and name in {p for p, _k in self.functions[fid]["params"]}:
                return "not_followed", "the container is a parameter"
        if holder.startswith("attr:"):
            cls, _, name = holder[5:].rpartition(".")
            if name in self.other_loads:
                return "not_followed", f".{name} is read through another object at {self.other_loads[name]}"
            if name in self.other_stores:
                return "attribute_elsewhere", f".{name} is stored through another object at {self.other_stores[name]}"
            if self.self_store_classes.get(name, set()) - {cls}:
                return "attribute_elsewhere", f"self.{name} is stored by more than one class"
        return None

    def finish_containers(self) -> None:
        for holder, key, t, step in self.elem_loads:
            why = self.container_escape(holder)
            if why:
                # containers: a container that does not stay where it was written is read through what it holds (an
                # index reads its values, a dict's not its keys)
                self.elements(holder, t, step[1], step[2], mode="values")
                continue
            elem = f"elem:{holder}|{key}"
            count = self.elem_store_count.get(elem, 0)
            self.edge(elem, t, LIKELY if count > 1 else CERTAIN, step)
            if count > 1:
                self.add_gap(t, "container_stores", f"{holder.split(':', 1)[1]}[{key}] is stored {count} times", step)
        for holder, step in self.computed_loads:
            self.elements(holder, self.computed_target[(holder, step[2], step[1])], step[1], step[2], mode="values")

    # -- calls
    def cc_rows(self, site: Dict) -> List[tuple]:
        at = site.get("name_at")
        return self.cc.get((site["file"], at[0], at[1]), []) if at else []

    def gap_params(self, fid: str, reason: str, detail: str, step) -> None:
        for p, _k in self.functions[fid]["params"]:
            self.add_gap(f"var:{fid}.{p}", reason, detail, step)

    def map_arguments(self, fid: str, bound: int, site: Dict, args, kws, rank: int, via: str) -> None:
        info = self.functions[fid]
        params = info["params"]
        step = ["argument", site["file"], site["line"], f"{via} {info['symbol']}"]
        if bound == 2:
            reason = "not_followed" if bound == 2 else "unpacking"
            why = ("called through functools.partial" if bound == 2
                   else f"called with argument unpacking at {site['file']}:{site['line']}")
            self.gap_params(fid, reason, why, step)
            for a in list(args) + list(kws.values()):
                if a:
                    self.edge(a, _sink(reason, why), CERTAIN, step)
            return
        positional = [p for p, k in params if k in ("po", "pk")]
        if bound == 1:
            positional = positional[1:]
        kinds = {p: k for p, k in params}
        # containers: *args is a tuple of the extra positional arguments, **kwargs a dict of the extra keywords
        va = next((p for p, k in params if k == "va"), None)
        kw = next((p for p, k in params if k == "kw"), None)
        va_bag = self.bag(f"va:{fid}") if va else None
        kw_bag = self.bag(f"kw:{fid}") if kw else None
        if va:
            self.add_value(f"var:{fid}.{va}", ("ctr", f"va:{fid}", 0), CERTAIN, step)
        if kw:
            self.dict_ctrs.add(f"kw:{fid}")
            self.add_value(f"var:{fid}.{kw}", ("ctr", f"kw:{fid}", 0), CERTAIN, step)
        starred = set(site.get("starred") or ()) if site.get("star") else set()
        first = min(starred) if starred else None
        for i, a in enumerate(args):
            if a is None:
                continue
            if first is None or i < first:
                if i < len(positional):
                    self.edge(a, f"var:{fid}.{positional[i]}", rank, step)
                elif va_bag:
                    self.edge(a, va_bag, rank, step)
                else:
                    self.edge(a, _sink("unpacking", f"into the *args of {info['symbol']}"), CERTAIN, step)
                continue
            # at or after a spread (`*xs`), an argument may land in any later position
            dests = [f"var:{fid}.{p}" for p in positional[first:]] + ([va_bag] if va_bag else [])
            if not dests:
                self.edge(a, _sink("unpacking", f"into the *args of {info['symbol']}"), CERTAIN, step)
            for dest in dests:
                if i in starred:
                    self.elements(a, dest, site["file"], site["line"], "unpacking", rank)
                else:
                    self.edge(a, dest, rank, step)
        # fixes: the object a bound method is bound to is its first parameter, so no keyword lands there (Python raises
        # TypeError for a second value)
        selfp = next((p for p, k in params if k in ("po", "pk")), None) if bound == 1 else None
        for name, a in kws.items():
            if a is None:
                continue
            if name.startswith("**"):
                # a mapping spread: its elements may land in any keyword parameter or in **kwargs
                dests = [f"var:{fid}.{p}" for p, k in params if k in ("pk", "ko") and p != selfp] + \
                    ([kw_bag] if kw_bag else [])
                if not dests:
                    self.edge(a, _sink("unpacking", f"into the **kwargs of {info['symbol']}"), CERTAIN, step)
                for dest in dests:
                    self.elements(a, dest, site["file"], site["line"], "unpacking", rank, mode="all")
            elif kinds.get(name) in ("pk", "ko") and name != selfp:
                self.edge(a, f"var:{fid}.{name}", rank, step)
            elif name == selfp:
                continue
            elif kw_bag:
                self.edge(a, kw_bag, rank, step)
            else:
                self.edge(a, _sink("unpacking", f"into the **kwargs of {info['symbol']}"), CERTAIN, step)

    def call_target(self, site: Dict, value: tuple, rank: int, args, kws) -> None:
        """A call reaching one value: its arguments to the parameters, its return to the call's result."""
        res = f"res:{site['id']}"
        step = ["call", site["file"], site["line"], site["text"]]
        kind, what, bound = value
        if kind == "fn":
            info = self.functions.get(what)
            if info is None:
                return
            self.map_arguments(what, bound, site, args, kws, rank, "passed to")
            if info["generator"] and not info["async"]:
                self.generator_result(what, res, rank, step)
            elif info["generator"] or info["async"]:
                self.add_gap(res, "not_followed", f"{info['symbol']} returns a generator or a coroutine", step)
            else:
                self.edge(f"ret:{what}", res, rank, ["return", site["file"], site["line"], f"returned by {info['symbol']}"])
        elif kind == "cls":
            fields = self.dataclass_init(what)
            init_kind, init = self.lookup(what, "__init__")
            if fields is not None:
                self.store_fields(what, fields, site, args, kws, rank, site["id"])
            elif init_kind == "def":
                self.map_arguments(init, 1, site, args, kws, rank, "constructs")
            elif init_kind is None:
                for a in list(args) + list(kws.values()):
                    if a:
                        self.edge(a, _sink("outside_code", f"passed to the construction of {what}"), CERTAIN, step)
            if init_kind is None and self.outside_new(what):
                # an outside base that defines __new__ may return something other than an object of the class
                self.add_gap(res, "class_value", f"an instance of {what}", step)
            # objects: the instance is a value of its own, so where it goes (and whether it reaches outside code) is known
            self.add_value(res, ("inst", what, site["id"]), rank, step)     # allocation site: this construction
        elif kind == "inst":
            # calling an object runs its class's __call__
            call_kind, call = self.lookup(what, "__call__")
            if call_kind == "def" and value[2] != 1:
                self.map_arguments(call, 1, site, args, kws, rank, "calls")
                self.edge(f"ret:{call}", res, rank, ["return", site["file"], site["line"], f"returned by {call}"])
            else:
                for a in list(args) + list(kws.values()):
                    if a:
                        self.edge(a, _sink("not_followed", f"passed to a call of an object of {what}"), CERTAIN, step)
                self.add_gap(res, "class_value", f"a call of an object of {what}", step)
        elif kind == "mod":
            self.add_gap(res, "not_followed", f"a call of module {what}", step)

    def bound_at(self, site: Dict, info: Dict) -> Optional[int]:
        """Whether a certified call into a method binds its first parameter: 1 yes, 0 no, None when not told."""
        if not info["method_of"] or info["static"]:
            return 0
        if info["classmethod"]:
            return 1
        form, func = site["form"], site["func"]
        if form == "name":
            return 0 if not info["method_of"] else None
        if form == "self_attribute":
            return 1
        if func[0] == "attr":
            base = func[1]
            if base[0] == "res":
                return 1
            if base[0] == "h":
                kind = self.static_kind.get(base[1])
                if kind == "class":
                    return 0
                holder = base[1]
                if holder.startswith("var:"):
                    fid, _, p = holder[4:].rpartition(".")
                    if fid in self.functions and p in {q for q, _k in self.functions[fid]["params"]}:
                        return None
                if self.kinds_of.get(holder, set()) & {"cls", "import", "h", "attr"}:
                    return None
                return 1
        return None

    def static_call(self, site: Dict, args, kws) -> bool:
        """A call Context Cloud certified: its edges followed. False when it did not certify the call."""
        rows = self.cc_rows(site)
        if not rows or not all(r[1] == "semantic" and r[0] for r in rows):
            return False
        if any(r[3] is None for r in rows):
            # Jedi gave no answer and the call graph's own rule did (contextcloud/unwrap.py: a name bound once to
            # functools.partial(f, ...) targets f): the arguments of such a call are not f's own parameters in order (the
            # partial binds the leading ones), so the call is read as a call through the partial value, which follows
            # none of them (`map_arguments`, bound 2), as it was before the call graph certified it
            return False
        res = f"res:{site['id']}"
        step = ["call", site["file"], site["line"], site["text"]]
        for target, _resolution, _candidates, _raw in rows:
            if site.get("partial") and target == "functools.partial":
                first = args[0] if args else None
                if first:
                    t = self.new_tmp(f"partial|{site['id']}")
                    self.watch(first, ["partial", t, site["file"], site["line"]])
                    self.edge(t, res, CERTAIN, ["partial", site["file"], site["line"], "functools.partial"])
                # pass-through: what partial binds goes to the function's leading parameters
                if first:
                    self.watch(first, ["passcall", self.shifted(site, 1), args[1:], dict(kws), "functools.partial"])
                continue
            through = PASS_THROUGH.get(target)
            if through is not None and self.pass_through(site, target, through, args, kws):
                continue
            fids = self.by_symbol.get(target, [])
            if target in self.classes:
                self.call_target(site, ("cls", target, 0), CERTAIN, args, kws)
            elif len(fids) == 1:
                info = self.functions[fids[0]]
                bound = self.bound_at(site, info)
                receiver = site["func"][1] if site["func"][0] == "attr" else None
                held = self.eval(receiver, site["file"]) if bound is None and receiver is not None else None
                if held:
                    # objects: whether the call binds is told by what its receiver holds (an object: it binds)
                    constraint = ["bindcall", site, fids[0], args, kws]
                    self.receivers.append((held, constraint))
                    self.watch(held, constraint)
                    if info["generator"] and not info["async"]:
                        self.generator_result(fids[0], res, CERTAIN, step)
                    elif info["generator"] or info["async"]:
                        self.add_gap(res, "not_followed", f"{info['symbol']} returns a generator or a coroutine", step)
                    else:
                        self.edge(f"ret:{fids[0]}", res, CERTAIN, step)
                elif bound is None:
                    self.gap_params(fids[0], "not_followed", f"the call at {site['file']}:{site['line']} may or may "
                                                             f"not bind the first parameter", step)
                    for a in list(args) + list(kws.values()):
                        if a:
                            self.edge(a, _sink("not_followed", f"passed at {site['file']}:{site['line']}"), CERTAIN,
                                      step)
                    if info["generator"] and not info["async"]:
                        self.generator_result(fids[0], res, CERTAIN, step)
                    elif info["generator"] or info["async"]:
                        self.add_gap(res, "not_followed", f"{info['symbol']} returns a generator or a coroutine", step)
                    else:
                        self.edge(f"ret:{fids[0]}", res, CERTAIN, step)
                else:
                    self.call_target(site, ("fn", fids[0], bound), CERTAIN, args, kws)
            elif fids:
                for fid in fids:
                    self.gap_params(fid, "uncertified_edge", f"{target} is defined more than once", step)
                for a in list(args) + list(kws.values()):
                    if a:
                        self.edge(a, _sink("uncertified_edge", f"{target} is defined more than once"), CERTAIN, step)
                self.add_gap(res, "uncertified_edge", f"{target} is defined more than once", step)
            else:
                if target == "functools.wraps" and args and args[0] and self.wraps_decorated(site["id"]) is not None:
                    # fixes: `@functools.wraps(fn)` on a function: update_wrapper (Lib/functools.py) reads fn's
                    # attributes and keeps fn only as the wrapper's __wrapped__, calling nothing; fn reaches outside
                    # code only through that attribute (`wraps_kept`, completeness)
                    self.wraps_kept.append((args[0], self.wraps_decorated(site["id"]), step))
                    for a in list(args[1:]) + list(kws.values()):
                        if a:
                            self.edge(a, _sink("outside_code", f"passed to {target}"), CERTAIN, step)
                    self.add_gap(res, "outside_code", f"returned by {target}, outside the project", step)
                    continue
                if target in READS_ANY_ATTRIBUTE and (args or kws):
                    self.reads_any = self.reads_any or f"{site['file']}:{site['line']}"
                hooked = site.get("star") or any(k in ("key", "default") for k in kws) or (
                    target == "builtins.iter" and len(args) > 1)
                if (target in CONTAINER_BUILDERS or target in CONTAINER_PICKERS) and not hooked:
                    self.builder(site, target, args, kws)       # containers
                    continue
                if (target not in HARMLESS or target in READS_ANY_ATTRIBUTE) and target not in ITERATES_ONLY:
                    # fixes: a silent patch.object's return_value goes to the calls of the patched name (silent_reads)
                    handed_all = list(args) + ([] if site.get("silent_object") else list(kws.values()))
                    for i, a in enumerate(handed_all):
                        if a:     # spine: a patch target is handed under a callee name of its own (escape_kinds)
                            handed = patch_target(target, i) if i < len(args) else target
                            self.edge(a, _sink("outside_code", f"passed to {handed}"), CERTAIN, step)
                self.add_gap(res, "outside_code", f"returned by {target}, outside the project", step)
        return True

    @staticmethod
    def shifted(site: Dict, by: int) -> Dict:
        starred = [i - by for i in (site.get("starred") or ()) if i >= by]
        return dict(site, starred=starred, star=bool(starred) or any(k.startswith("**") for k in site.get("kw", {})))

    def pass_through(self, site: Dict, target: str, spec, args, kws) -> bool:
        """A pass-through callee (PASS_THROUGH): the function is handed to outside code as before; the arguments it is
        handed later go to its parameters. False when the function's place is not known (a spread before it)."""
        file, line = site["file"], site["line"]
        step = ["call", file, line, site["text"]]
        starred = set(site.get("starred") or ())
        rest: Dict[str, Optional[str]] = {}
        if spec in ("thread", "timer"):
            names = ("target", 1, "args", 3, "kwargs", 4) if spec == "thread" else ("function", 1, "args", 2, "kwargs", 3)
            if starred or any(k.startswith("**") for k in kws):
                return False
            fn = kws.get(names[0]) or (args[names[1]] if len(args) > names[1] else None)
            handed = kws.get(names[2]) or (args[names[3]] if len(args) > names[3] else None)
            mapping = kws.get(names[4]) or (args[names[5]] if len(args) > names[5] else None)
            new_args = [handed] if handed else []
            new_kws = {"**0": mapping} if mapping else {}
            new_site = dict(site, starred=[0] if handed else [], star=bool(handed or mapping), kw=new_kws)
            used = {names[1], names[3], names[5]}
            others = [a for i, a in enumerate(args) if i not in used] + [a for k, a in kws.items()
                                                                        if k not in (names[0], names[2], names[4])]
        else:
            fpos, apos = spec
            if any(i <= fpos for i in starred) or len(args) <= fpos:
                return False
            fn = args[fpos]
            new_args = args[apos:]
            new_kws = {k: a for k, a in kws.items() if k not in PASS_THROUGH_OWN_KEYWORDS}
            new_site = self.shifted(site, apos)
            others = [a for i, a in enumerate(args[:apos]) if i != fpos] + [a for k, a in kws.items()
                                                                           if k in PASS_THROUGH_OWN_KEYWORDS]
        if not fn:
            return False
        if target in SUBMITS:
            # fixes: the executor calls fn once as handed on, and the future it returns holds fn's return (SUBMITS); fn
            # is still recorded as handed to it (the gate reads where a function was submitted), but completeness does
            # not take that for callers not seen (HANDED_ON)
            self.edge(fn, _sink("outside_code", f"passed to {target}"), CERTAIN, step)
            for a in others:
                if a:
                    self.edge(a, _sink("outside_code", f"passed to {target}"), CERTAIN, step)
            future = f"fut:{site['id']}"
            if future not in self.views:
                self.views.add(future)
            self.watch(fn, ["futret", future, step])
            self.watch(fn, ["passcall", new_site, new_args, new_kws, target])
            self.add_value(f"res:{site['id']}", ("ctr", future, 0), CERTAIN, step)
            return True
        if target in PASS_THROUGH_NOW:
            self.watch(fn, ["sinkfns", _sink("outside_code", f"passed to {target}"), step])
            for a in others:            # the expected exception class: compared, never kept
                if a:
                    self.watch(a, ["sinkfns", _sink("outside_code", f"passed to {target}"), step])
        else:
            self.edge(fn, _sink("outside_code", f"passed to {target}"), CERTAIN, step)
            for a in others:
                if a:
                    self.edge(a, _sink("outside_code", f"passed to {target}"), CERTAIN, step)
        self.watch(fn, ["passcall", new_site, new_args, new_kws, target])
        self.add_gap(f"res:{site['id']}", "outside_code", f"returned by {target}, outside the project", step)
        return True

    # -- lever: unittest.mock.patch (mock_patch_kinds)
    def patch_new(self, site: Dict, args, kws):
        """patch(name, new) with no as target: new flows to the project module's name, and is handed to nothing else."""
        dotted, where = site["patch_new"]
        module, _, name = dotted.rpartition(".")
        if module not in self.modules or self.mock_rows[dotted]["new"] != self.patch_rows[dotted]:
            return args, kws
        args, kws = list(args), dict(kws)
        if isinstance(where, int):
            new = args[where] if where < len(args) else None
            if where < len(args):
                args[where] = None
        else:
            new = kws.pop("new", None)
        if new:
            self.edge(new, f"var:{module}.{name}", CERTAIN, ["assign", site["file"], site["line"], f"patch({dotted!r}, new)"])
        return args, kws

    def silent_reads_ok(self, module: str, name: str) -> bool:
        """The patched name is read nowhere but as the callee of a call: no import of it from another module, no star
        import of its module, no attribute read or store of that name through any object, no eval or exec in its
        module, no global rebinding of it, and its holder read only as a call's callee (its binding aside)."""
        holder = f"var:{module}.{name}"
        for file, f in self.facts.items():
            if any(m == module and n == name for _h, m, n, _l in f["imports"]):
                return False
            if any(source == module for _p, source, _l in f["stars"]):
                return False
            if any(n == name for _b, n, *_r in f["attr_stores"]) or any(n == name for _b, n, *_r in f["attr_loads_other"]) \
                    or any(n == name for _b, n, *_r in f["ostores"]):
                return False
            if any(h == holder for h, *_r in f["globals_written"]):
                return False
            if f["module"] == module and f["dynamic"]:
                return False
            strings, attrs = self._mention_index(file, f)
            if holder not in strings and name not in attrs:
                continue            # nothing below can name the holder or read the attribute (a filter, not a rule)
            rest = [f["flows"] and [[e, st] for _d, e, st in f["flows"]],
                    [[h, m, n] for h, m, n, _l in f["imports"] if h != holder], f["stars"], f["container_uses"],
                    f["cstores"], f["ostores"], f["getattrs"], f["setattrs"]]
            for site in f["calls"]:
                func = site.get("func")
                plain = isinstance(func, list) and len(func) >= 2 and func[0] == "h" and func[1] == holder
                rest.append([v for k, v in site.items() if k != "func" or not plain])
            if _mentions(rest, holder, name):
                return False
        return True

    def _mention_index(self, file: str, f: Dict) -> Tuple[Set[str], Set[str]]:
        """Every string, and every attribute name read (["attr", base, name, ...]), in the parts of a file's facts that
        silent_reads_ok searches, taken whole: a superset of what `_mentions` can find there, read once per file."""
        index = self.__dict__.setdefault("_mentions_by_file", {})
        found = index.get(file)
        if found is None:
            strings: Set[str] = set()
            attrs: Set[str] = set()
            stack = [f["flows"], f["imports"], f["stars"], f["container_uses"], f["cstores"], f["ostores"],
                     f["getattrs"], f["setattrs"], f["calls"]]
            while stack:
                x = stack.pop()
                if isinstance(x, str):
                    strings.add(x)
                elif isinstance(x, (list, tuple)):
                    if len(x) >= 3 and x[0] == "attr" and isinstance(x[2], str):
                        attrs.add(x[2])
                    stack.extend(x)
                elif isinstance(x, dict):
                    stack.extend(x.values())
            found = index[file] = (strings, attrs)
        return found

    def silent_now(self, name: str, h) -> bool:
        if name not in self.silent_holders or set(h.gaps) != {"rebound_global"}:
            return False
        module = self.silent_holders[name].rpartition(".")[0]
        attr = name.rsplit(".", 1)[-1]
        # the reads of a module's name the analysis does not see, as the container rule for module names reads them
        # (container_aliases): a computed getattr on the module, the name (or __dict__) read through a value not
        # followed; and, beyond that rule, vars() or inspect.getmembers anywhere, and eval or exec in the module
        return not (module in self.getattr_modules or self.reads_any
                    or any(a in self.unknown_attr_reads or a in self.other_loads for a in (attr, "__dict__"))
                    or any(name.startswith(p) for p in getattr(self, "dynamic_prefixes", {})))

    def silent_returned(self, file: str, line: int, returned) -> Optional[str]:
        """fixes: the holder of a silent patch.object's return_value, made once."""
        cache = self.__dict__.setdefault("_silent_returned", {})
        key = (file, line, json.dumps(returned))
        if key not in cache:
            cache[key] = self.eval(returned, file) if returned and returned[0] != "c" else None
        return cache[key]

    def silent_object_ok(self, name: str) -> bool:
        """fixes: the mocks patch.object sets for .name keep their records unread: .name is read nowhere but as a call's
        callee, and nothing reads attributes of values the analysis lost by a computed name (the mock is reachable only
        through the patched object, a patch target)."""
        if name in self.silent_failed:
            return False
        loads = self.__dict__.get("_loaded_names")
        if loads is None:
            loads = {n for f in self.facts.values() for _b, n, *_r in f["attr_loads_other"]}
            self.__dict__["_loaded_names"] = loads
        ok = not (self.getattr_any or self.reads_any or name in self.other_stores or name in self.unknown_attr_reads
                  or name in self.other_loads or name in loads)
        if not ok:
            self.silent_failed.add(name)
        return ok

    def silent_objects_check(self) -> bool:
        """fixes: a silently patched name that is no longer silent: what its calls deferred is handed to outside code and
        their results are not known, as before the rule."""
        changed = False
        for name in sorted(self.silent_obj_deferred):
            if self.silent_object_ok(name):
                continue
            for site, handed in self.silent_obj_deferred.pop(name):
                self.add_gap(f"res:{site['id']}", "uncertified_edge", f"the callee is not known (.{name} may be a mock)",
                             ["call", site["file"], site["line"], site["text"]])
                for a in handed:
                    self.edge(a, _sink("uncertified_edge", f"passed at {site['file']}:{site['line']} to a callee not "
                                                           f"known"), CERTAIN, None)
                changed = True
        return changed

    def silent_patches(self) -> bool:
        """A silent mock's holder that is no longer silent (a gap of another reason, or a read the solve found later):
        what its calls deferred is handed to outside code, as before the rule."""
        changed = self.silent_objects_check()
        for name in sorted(self.silent_holders):
            h = self.holders.get(name)
            if h is not None and self.silent_now(name, h):
                continue
            del self.silent_holders[name]
            for file, line, handed in self.silent_deferred.pop(name, []):
                for a in handed:
                    self.edge(a, _sink("uncertified_edge", f"passed at {file}:{line} to a callee not known"), CERTAIN,
                              None)
                changed = True
        return changed

    def value_call(self, site: Dict, callee: Optional[str], args, kws) -> None:
        if callee is None:
            self.add_gap(f"res:{site['id']}", "not_followed", "the callee is a constant", None)
            return
        self.watch(callee, ["call", site, args, kws])

    def decorator_call(self, site: Dict, args) -> None:
        res = f"res:{site['id']}"
        step = ["decorator", site["file"], site["line"], f"@{site['text']}"]
        fn = args[0] if args else None
        if site["deco"] == "name":
            at = site.get("name_at")
            target, resolution = self.decorators.get((site["file"], at[0], at[1]), (None, None)) if at else (None, None)
            if resolution == "semantic" and target:
                if target in TRANSPARENT_DECORATORS:
                    if fn:
                        self.edge(fn, res, CERTAIN, step)
                    return
                fids = self.by_symbol.get(target, [])
                if len(fids) == 1:
                    self.call_target(site, ("fn", fids[0], 0), CERTAIN, [fn], {})
                    return
                if target in self.classes:
                    self.call_target(site, ("cls", target, 0), CERTAIN, [fn], {})
                    return
                if fn:
                    self.edge(fn, _sink("outside_code", f"decorated by {target}"), CERTAIN, step)
                self.add_gap(res, "outside_code", f"decorated by {target}, outside the project", step)
                return
            # no certified decorator (the call graph may hold no edge for it at all): the decorator expression is read as
            # any call through a value is, so the functions it can hold get the decorated function as their argument
            self.add_gap(res, "uncertified_edge", f"the decorator {site['text']} is not certified", step)
            self.value_call(site, self.eval(site["func"], site["file"]), [fn], {})
            return
        factory = site["func"]
        if factory[0] == "res":
            inner = self.sites.get(factory[1])
            rows = self.cc_rows(inner) if inner else []
            if rows and all(r[1] == "semantic" for r in rows) and {r[0] for r in rows} == {"functools.wraps"}:
                if fn:
                    self.edge(fn, res, CERTAIN, step)
                return
        self.value_call(site, self.eval(factory, site["file"]), [fn], {})

    def dynamic(self, constraint: list, name: str, h: _Holder) -> None:
        kind = constraint[0]
        done = self.done.setdefault(id(constraint), {})
        fresh = [(v, r) for v, (r, _s, _p) in h.values.items() if done.get(v, 0) < r]
        for v, r in fresh:
            done[v] = r
        gaps = bool(h.gaps) and "gaps" not in done
        if gaps:
            done["gaps"] = 1
        new_gaps = [r for r in sorted(h.gaps) if ("gap", r) not in done]
        for r in new_gaps:
            done[("gap", r)] = 1
        if not fresh and not gaps and not new_gaps:
            return
        if kind in ("elements", "cmethod", "cstore", "aug", "enter", "passcall", "ostore", "sinkfns", "bindcall"):
            self.container_dynamic(constraint, name, h, fresh, gaps, new_gaps)
            return
        if kind == "futret":
            # fixes: what a submitted function returns is the element of its future (SUBMITS)
            _, future, step = constraint
            for value, rank in fresh:
                if value[0] == "fn" and value[2] in (0, 1) and value[1] in self.functions:
                    info = self.functions[value[1]]
                    if info["generator"] or info["async"]:
                        self.add_gap(self.bag(future), "not_followed", f"{info['symbol']} returns a generator or a "
                                                                        f"coroutine", step)
                    else:
                        self.edge(f"ret:{value[1]}", self.bag(future), rank, step)
                else:
                    self.add_gap(self.bag(future), "not_followed", "the submitted callable is not a known function", step)
            for reason in new_gaps:
                self.add_gap(self.bag(future), reason, "the submitted callable is not known", step)
            return
        if kind == "bindmethod":
            # fixes: a decorated method's class attribute read through an object (instance_attribute)
            _, t, symbol, step, prev, receiver = constraint
            for value, rank in fresh:
                vkind, what, binding = value
                if vkind == "fn" and binding == 0 and not self.functions[what]["static"] \
                        and not self.functions[what]["classmethod"]:
                    self.add_value(t, ("fn", what, 1), rank, ["source", self.functions[what]["file"],
                                                               self.functions[what]["line"],
                                                               f"{symbol} as decorated, read through an object"], prev)
                    # the wrapper is bound to the object it is read through: its first parameter holds that object (a
                    # method's own self is seeded with its class's objects; a decorator's closure is not)
                    params = [p for p, k in self.functions[what]["params"] if k in ("po", "pk")]
                    if params and not self.functions[what].get("method_of"):
                        self.add_value(f"var:{what}.{params[0]}", receiver, rank, step)
                else:
                    self.add_gap(t, "class_value", f"{symbol} is decorated and holds a value that is not a plain "
                                                   f"function", step, prev)
            for reason in new_gaps:
                detail = h.gaps[reason][0]
                self.add_gap(t, "class_value", f"{symbol} is decorated, and its decorated value is not known "
                                               f"({reason}: {detail})", step, prev)
            return
        if kind == "call":
            _, site, args, kws = constraint
            for value, rank in fresh:
                self.call_target(site, value, rank, args, kws)
            if gaps:
                reason, (detail, _s, _p) = min(h.gaps.items(), key=lambda kv: _ORDER.get(kv[0], 99))
                handed = [a for a in list(args) + list(kws.values()) if a]
                attr = self.silent_reads.get(name)
                if not (attr and set(h.gaps) == {"rebound_global"} and self.silent_object_ok(attr)):
                    self.add_gap(f"res:{site['id']}", "uncertified_edge", f"the callee is not known ({reason}: {detail})",
                                 ["call", site["file"], site["line"], site["text"]], name)
                if attr and set(h.gaps) == {"rebound_global"} and self.silent_object_ok(attr):
                    # fixes: the callee may be the silent mock patch.object set: it records what it is handed, calls none
                    # of it, and returns its return_value (Lib/unittest/mock.py, CallableMixin._execute_mock_call)
                    for file_, line_, returned in self.silent_attrs[attr]:
                        held = self.silent_returned(file_, line_, returned)
                        if held:
                            self.edge(held, f"res:{site['id']}", CERTAIN, ["call", site["file"], site["line"],
                                                                           f"the return_value set at {file_}:{line_}"])
                    self.silent_obj_deferred[attr].append((site, handed))
                    return
                if self.silent_now(name, h):
                    # lever: the callee is a project name or a silent mock patched over it, which records what it is
                    # handed and calls none of it, and whose records no code reads: nothing is handed to outside code
                    self.silent_deferred[name].append((site["file"], site["line"], handed))
                else:
                    for a in handed:
                        self.edge(a, _sink("uncertified_edge", f"passed at {site['file']}:{site['line']} to a callee "
                                                               f"not known"), CERTAIN, None)
        elif kind == "attr":
            _, t, attr, file, line = constraint[:5]
            step = ["attribute load", file, line, f".{attr}"]
            for value, rank in fresh:
                vkind, what, _b = value
                if vkind == "inst":
                    self.instance_attribute(t, value, rank, attr, file, line, name)
                    continue
                if vkind == "ctr":
                    if len(constraint) > 5:
                        continue        # a container's own method call, followed by container_call
                    # a container's method taken as a value: code the analysis does not follow may call it
                    self.add_gap(t, "not_followed", f".{attr} of a container, taken as a value", step)
                    self.escape_container(value, rank, "not_followed", f"its .{attr} is taken as a value at "
                                                                       f"{file}:{line}", step)
                elif vkind == "mod":
                    if f"{what}.{attr}" in self.modules:
                        self.add_value(t, ("mod", f"{what}.{attr}", 0), rank, step, name)
                    elif what in self.modules:
                        self.module_name_read(what, attr)
                        self.edge(f"var:{what}.{attr}", t, rank, step)
                    else:
                        self.add_gap(t, "outside_code", f"{what}.{attr} is outside the project", step)
                elif vkind == "cls":
                    found_kind, found = self.lookup(what, attr)
                    if found_kind == "def":
                        info = self.functions[found]
                        self.add_value(t, ("fn", found, 1 if info["classmethod"] else 0), rank,
                                       ["source", info["file"], info["line"], f"{info['symbol']} read as {what}.{attr}"])
                        self.method_patched(t, found, attr, step)
                    elif found_kind == "value":
                        self.add_gap(t, "class_value", f"{attr} is a value bound in the body of {found}", step)
                    else:
                        self.add_gap(t, "outside_code" if found_kind is None else "not_followed",
                                     found or f"{what} binds no {attr}", step)
                elif vkind == "obj":
                    self.add_gap(t, "outside_code", f".{attr} of a value that is not a function, a builtin's", step)
                else:
                    self.add_gap(t, "not_followed", f"an attribute of the function {_plain(what)}", step)
            if gaps:
                self.add_gap(t, "not_followed", f".{attr} of a value the analysis does not follow", step, name)
                _least(self.unknown_attr_reads, attr, f"{file}:{line}")
        elif kind == "load":
            _, attr, file, line = constraint
            if any(v[0] == "fn" for v, _r in fresh) or gaps:
                _least(self.other_loads, attr, f"{file}:{line}")
        elif kind == "subx":
            _, t, key, file, line = constraint
            self.add_gap(t, "not_followed", "an element of a value the analysis does not follow",
                         ["container load", file, line, f"[{key}]"], name)
        elif kind == "partial":
            _, t, file, line = constraint
            for value, rank in fresh:
                if value[0] == "fn":
                    self.add_value(t, ("fn", value[1], 2), rank, ["partial", file, line, "functools.partial of it"],
                                   name)
                else:
                    self.add_gap(t, "class_value", f"functools.partial of {value[0]} {value[1]}", None)
            if gaps:
                self.add_gap(t, "not_followed", "functools.partial of a value not known", None, name)
        elif kind == "store":
            _, attr, file, line = constraint
            step = ["assign", file, line, f".{attr} ="]
            for value, _rank in fresh:
                vkind, what, _b = value
                if vkind == "mod" and what in self.modules:
                    self.add_gap(f"var:{what}.{attr}", "rebound_global", f"rebound as {what}.{attr} at {file}:{line}",
                                 step)
                elif vkind == "cls":
                    _least(self.patched, f"{what}.{attr}", f"{file}:{line}")
        elif kind == "setattr":
            _, file, line = constraint
            for value, _rank in fresh:
                vkind, what, _b = value
                if vkind == "inst":
                    for klass in self.family(what):
                        _least(self.setattr_classes, klass, f"{file}:{line}")
                if vkind == "mod" and what in self.modules:
                    _least(self.setattr_modules, what, f"{file}:{line}")
                elif vkind == "cls":
                    for klass in self.family(what):
                        _least(self.setattr_classes, klass, f"{file}:{line}")
        elif kind == "getattr":
            _, file, line = constraint
            for value, _rank in fresh:
                vkind, what, _b = value
                if vkind == "ctr":
                    self.escape_container(value, _rank, "computed_attribute", f"getattr with a computed name at "
                                                                              f"{file}:{line}", None)
                if vkind == "inst":
                    for klass in self.family(what):
                        _least(self.getattr_classes, klass, f"{file}:{line}")
                        _least(self.computed_classes, klass, f"{file}:{line}")
                    continue
                if vkind == "mod" and what in self.modules:
                    _least(self.getattr_modules, what, f"{file}:{line}")
                elif vkind == "cls":
                    for klass in self.family(what):
                        _least(self.getattr_classes, klass, f"{file}:{line}")
                else:
                    self.getattr_any = self.getattr_any or f"{file}:{line}"
            if gaps:
                self.getattr_any = self.getattr_any or f"{file}:{line}"

    def container_dynamic(self, constraint: list, name: str, h: _Holder, fresh, gaps: bool, new_gaps) -> None:
        kind = constraint[0]
        if kind == "bindcall":
            _, site, fid, args, kws = constraint
            done = self.done.setdefault(("bindcall", id(constraint)), {})
            for value, rank in fresh:
                if value[0] == "inst" and "bound" not in done:
                    done["bound"] = 1
                    self.map_arguments(fid, 1, site, args, kws, CERTAIN, "passed to")
                elif value[0] != "inst" and "lost" not in done:
                    done["lost"] = 1
                    self.bindcall_lost(site, fid, args, kws)
            if new_gaps and "lost" not in done:
                done["lost"] = 1
                self.bindcall_lost(site, fid, args, kws)
            return
        if kind == "sinkfns":
            # everything handed but a class reaches the escape (through a holder of its own, so it is recorded)
            _, esc, step = constraint
            # named by what it carries, not by the constraint's address in memory (which differed from run to run, so
            # two solves of the same facts named the same rows differently: found by step 4's parity on pyjwt)
            ids = self.__dict__.setdefault("_sinkfns_ids", {})
            carrier = f"tmp:sinkfns:{ids.setdefault((name, esc, json.dumps(step)), len(ids) + 1)}"
            if getattr(self, "lattice", False):
                carrier = self.new_tmp(f"sinkfns|{name}|{esc}|{json.dumps(step)}")
            if carrier not in self.holders:
                self.edge(carrier, esc, CERTAIN, step)
            for value, rank in fresh:
                if value[0] != "cls":
                    self.add_value(carrier, value, rank, step, name)
            return
        if kind == "ostore":
            # a store through an object: into the holder of the objects made at its site (or of its class, when its
            # site is not known); through a module, class or anything not known, as before (it escapes, and every
            # read of the name is told)
            _, sid, v, attr, file, line = constraint
            step = ["attribute store", file, line, f".{attr} = (through an object)"]
            for value, rank in fresh:
                if value[0] == "inst" and isinstance(value[2], str):
                    if v:
                        self.edge(v, self.site_holder(value[2], value[1], attr), CERTAIN, step)
                elif value[0] == "inst":
                    for klass in sorted(self.family(value[1])) if value[2] == 1 else [value[1]]:
                        if v:
                            self.edge(v, f"attrv:{klass}.{attr}", CERTAIN, step)
                            if f"attrv:{klass}.{attr}" not in self.site_holders:
                                self.site_holders.add(f"attrv:{klass}.{attr}")
                                self.edge(f"attrv:{klass}.{attr}", f"attr:{klass}.{attr}", CERTAIN, None)
                        self.self_store_classes[attr].add(klass)
                else:
                    if value[0] == "mod" and value[1] in self.modules:
                        self.add_gap(f"var:{value[1]}.{attr}", "rebound_global", f"rebound as {value[1]}.{attr} at "
                                                                               f"{file}:{line}", step)
                    elif value[0] == "cls":
                        _least(self.patched, f"{value[1]}.{attr}", f"{file}:{line}")
                    self.lose(constraint)
            if new_gaps:
                self.lose(constraint)
            return
        if kind == "enter":
            _, t, file, line, is_async = constraint
            method = "__aenter__" if is_async else "__enter__"
            step = ["with", file, line, f"returned by {method}"]
            for value, rank in fresh:
                cm = value[0] == "ctr" and str(value[1]).startswith("gen:") and \
                    self.functions.get(str(value[1])[4:], {}).get("cm") and not is_async
                if cm:
                    # a contextlib.contextmanager generator: the target is what it yields
                    self.edge(self.bag(value[1]), t, rank, step)
                    continue
                if value[0] != "inst":
                    self.add_gap(t, "not_followed", f"a with statement on {value[0]} {_plain(str(value[1]))}", step, name)
                    continue
                for klass in sorted(self.family(value[1])) if value[2] == 1 else [value[1]]:
                    found, fid = self.lookup(klass, method)
                    if found == "def":
                        self.edge(f"ret:{fid}", t, rank, step)
                    else:
                        self.add_gap(t, "outside_code" if found is None else "not_followed",
                                     f"{klass}'s {method} is not the project's", step, name)
            for r in new_gaps:
                self.add_gap(t, "not_followed" if r == "class_value" else r,
                             f"a with statement on a value not known ({h.gaps[r][0]})", step, name)
            return
        if kind == "passcall":
            _, site, args, kws, via = constraint
            step = ["argument", site["file"], site["line"], f"handed on by {via}"]
            for value, rank in fresh:
                if value[0] == "fn" and value[2] in (0, 1) and value[1] in self.functions:
                    self.map_arguments(value[1], value[2], site, args, kws, rank, f"handed on by {via} to")
                elif value[0] == "cls":
                    self.call_target(dict(site, id=f"{site['id']}#pass"), value, rank, args, kws)
                else:
                    self.stored_lost(f"{site['id']}#pass", list(args) + list(kws.values()), site["file"],
                                     site["line"], f"what {via} hands to a callable not known")
            if new_gaps:
                self.stored_lost(f"{site['id']}#pass", list(args) + list(kws.values()), site["file"], site["line"],
                                 f"what {via} hands to a callable not known")
            return
        if kind == "elements":
            _, t, file, line, reason, cap = constraint[:6]
            mode = constraint[6] if len(constraint) > 6 else ""
            step = ["container load", file, line, "an element"]
            for value, rank in fresh:
                if value[0] == "ctr":
                    # iterating a dict gives its keys; merging or spreading a mapping gives its keys and values
                    if value[1] not in self.dict_ctrs or mode in ("all", "values"):
                        self.edge(self.bag(value[1]), t, min(rank, cap), step)
                    if mode != "values":
                        self.edge(f"ctrk:{value[1]}", t, min(rank, cap), step)
                elif value[0] == "obj":
                    self.add_value(t, value, min(rank, cap), step, name)
                else:
                    self.add_gap(t, reason, f"an element of {value[0]} {_plain(str(value[1]))}, not a container the "
                                            f"analysis follows", step, name)
            for r in new_gaps:
                detail = h.gaps[r][0]
                self.add_gap(t, reason if r == "class_value" else r, f"an element of a value not known ({detail})",
                             step, name)
        elif kind == "cmethod":
            _, site, args, kws = constraint
            for value, rank in fresh:
                if value[0] == "ctr":
                    self.container_call(site, value, rank, args, kws)
                else:
                    self.container_call_lost(site, args, kws)
            if new_gaps:
                self.container_call_lost(site, args, kws)
        elif kind == "cstore":
            _, sid, values, file, line = constraint
            step = ["container store", file, line, ""]
            for value, rank in fresh:
                if value[0] == "ctr":
                    # a dict's keys have a holder of their own: .values(), .get and [k] read what was stored
                    for v, dest in zip(values, (self.bag(value[1]), f"ctrk:{value[1]}")):
                        if v:
                            self.edge(v, dest, CERTAIN, step)
                else:
                    self.stored_lost(sid, values, file, line, "a container the analysis does not follow")
            if new_gaps:
                self.stored_lost(sid, values, file, line, "a container the analysis does not follow")
        elif kind == "aug":
            _, sid, holder, value_holder, const, file, line = constraint
            for value, rank in fresh:
                if value[0] == "ctr":
                    self.elements(value_holder, self.bag(value[1]), file, line)
                elif not (value[0] == "obj" and const):
                    self.lose(constraint)
            if new_gaps:
                self.lose(constraint)

    # -- module names
    def module_name_read(self, module: str, name: str) -> None:
        """A module name read: bound by nothing in the module, it is a builtin or a star import's."""
        holder = f"var:{module}.{name}"
        if holder in self.unbound_done or holder in self.kinds_of:
            return
        self.unbound_done.add(holder)
        file = self.modules.get(module, "")
        stars = self.stars.get(module, [])
        for source, line in stars:
            step = ["import", file, line, f"from {source} import *"]
            if source in self.modules:
                if not name.startswith("_"):
                    self.edge(f"var:{source}.{name}", holder, CERTAIN, step)
                    self.module_name_read(source, name)
            else:
                self.add_gap(holder, "outside_code", f"from {source} import * may bind {name}", step)
        if not stars:
            self.add_gap(holder, "outside_code", f"{name} is a builtin, or bound by nothing in {module}",
                         ["load", file, 0, name])

    # -- the solve
    def prepare(self) -> None:
        for file in sorted(self.facts):
            f = self.facts[file]
            for dest, expr, step in f["flows"]:
                if not isinstance(dest, str):
                    continue
                if dest.startswith("cflag:"):
                    _least(self.container_flags, dest[6:], ("computed_index", f"stored at an index that is not a "
                                                                      f"constant at {file}:{step[2]}"))
                    continue
                if dest.startswith("attrv:"):
                    dest = "attr:" + dest[6:]       # the per-class holder's bookkeeping
                kind = expr[0]
                if kind == "fn" and "<lambda>" in expr[1]:
                    kind = "lambda"
                elif kind == "ctr" and expr[3]:
                    kind = "lit"        # a container written out, assigned where it is read at constant keys
                self.kinds_of[dest].add(kind)
                self.store_count[dest] += 1
                if dest.startswith("elem:"):
                    self.elem_store_count[dest] += 1
                    self.elems_of[dest[5:].rsplit("|", 1)[0]].add(dest)
                elif kind not in ("lit", "c", "k") and not dest.startswith("ret:"):
                    _least(self.nonliteral, dest, f"{file}:{step[2]}")
            for holder, module, name, line in f["imports"]:
                self.kinds_of[holder].add("import")
                self.store_count[holder] += 1
            for _prefix, source, line in f["stars"]:
                self.stars[f["module"]].append((source, line))
            for cls, name, line in f["self_stores"]:
                self.self_store_classes[name].add(cls)
            for holder, line, why in f["container_uses"]:
                _least(self.container_used, holder, f"{file}:{line} ({why})")
            for scope, line in f["dynamic"].items():
                _least(self.dynamic_scopes, scope, f"{file}:{line}")
            for dotted, line in f["patches"]:
                _least(self.patched, dotted, f"{file}:{line}")
                self.patch_rows[dotted] += 1
            for dotted, line, kind in f.get("mock_patches", []):
                self.mock_rows[dotted][kind] += 1
            for _base, name, line in f["attr_stores"]:
                _least(self.other_stores, name, f"{file}:{line}")
            for base, name, line, returned in f.get("silent_objects", []):
                self.silent_attrs[name].append((file, line, returned))
            for base, line, cls in f["setattrs"]:
                if cls:
                    for klass in self.family(cls):
                        _least(self.setattr_classes, klass, f"{file}:{line}")
            for base, line, cls in f["getattrs"]:
                if cls:
                    for klass in self.family(cls):
                        _least(self.getattr_classes, klass, f"{file}:{line}")
        for holder, kinds in self.kinds_of.items():
            if kinds == {"cls"} and self.store_count[holder] == 1:
                self.static_kind[holder] = "class"
        for file in sorted(self.facts):
            for holder, module, name, line in self.facts[file]["imports"]:
                if name is not None and module in self.modules and f"{module}.{name}" not in self.modules \
                        and self.store_count[holder] == 1:
                    self.alias_of[holder] = f"var:{module}.{name}"
        changed = True
        while changed:
            changed = False
            for holder, source in self.alias_of.items():
                if self.static_kind.get(source) == "class" and self.static_kind.get(holder) != "class":
                    self.static_kind[holder] = "class"
                    changed = True

    def solve(self) -> None:
        self.prepare()
        facts = self.facts
        for file in sorted(facts):
            f = facts[file]
            for holder, module, name, line in f["imports"]:
                step = ["import", file, line, f"from {module} import {name}" if name else f"import {module}"]
                if name is None or f"{module}.{name}" in self.modules:
                    self.add_value(holder, ("mod", module if name is None else f"{module}.{name}", 0), CERTAIN, step)
                elif module in self.modules:
                    self.edge(f"var:{module}.{name}", holder, CERTAIN, step)
                    self.module_name_read(module, name)
                else:
                    self.add_gap(holder, "outside_code", f"{module}.{name} is outside the project", step)
            for holder, line in f["globals_written"]:
                if line:
                    self.add_gap(holder, "rebound_global", f"rebound by a global statement at {file}:{line}",
                                 ["assign", file, line, "global"])
            for base, name, line in f["attr_stores"]:
                h = self.eval(base, file)
                if h:
                    self.watch(h, ["store", name, file, line])
            for base, line, cls in f["setattrs"]:
                h = self.eval(base, file)
                if h and not cls:
                    self.watch(h, ["setattr", file, line])
            for base, line, cls in f["getattrs"]:
                if cls:
                    continue
                h = self.eval(base, file)
                if h:
                    self.watch(h, ["getattr", file, line])
                else:
                    self.getattr_any = self.getattr_any or f"{file}:{line}"
            for base, name, line in f["attr_loads_other"]:
                h = self.eval(base, file)
                if h:
                    self.watch(h, ["load", name, file, line])
        # a star import rebinds, in its module, every name the imported module exports: a name the module binds itself
        # is also what the star import binds (a project module's export), or may be (a module outside the project)
        for module, stars in sorted(self.stars.items()):
            own = sorted(h for h in self.kinds_of if h.startswith(f"var:{module}.") and "." not in h[len(module) + 5:])
            for source, line in stars:
                step = ["import", self.modules.get(module, ""), line, f"from {source} import *"]
                for holder in own:
                    name = holder.rsplit(".", 1)[-1]
                    if source in self.modules:
                        if not name.startswith("_") and f"var:{source}.{name}" in self.kinds_of:
                            self.edge(f"var:{source}.{name}", holder, CERTAIN, step)
                    else:
                        self.add_gap(holder, "outside_code", f"from {source} import * may rebind {name}", step)
        for dotted, where in sorted(self.patched.items()):
            module, _, name = dotted.rpartition(".")
            if module in self.modules:
                if self.mock_rows[dotted]["new"] == self.patch_rows[dotted]:
                    # lever: every patch of the name is patch(name, new) with no as target, whose new flows to the name
                    # at its site (sites below): every value the name can hold is seen, so it is not rebound unseen
                    continue
                self.add_gap(f"var:{module}.{name}", "rebound_global", f"patched at {where}", None)
                if self.mock_rows[dotted]["silent"] == self.patch_rows[dotted] and self.silent_reads_ok(module, name):
                    self.silent_holders[f"var:{module}.{name}"] = dotted
        for scope, where in sorted(self.dynamic_scopes.items()):
            self.dynamic_scope(scope, where)
        for file in sorted(facts):
            for dest, expr, step in facts[file]["flows"]:
                if isinstance(dest, str):
                    if dest.startswith("cflag:"):
                        continue
                    src = self.eval(expr, file)
                    if src:
                        self.edge(src, dest, CERTAIN, step)
                    if dest.startswith("attrv:") and dest not in self.site_holders:
                        self.site_holders.add(dest)
                        self.edge(dest, "attr:" + dest[6:], CERTAIN, None)
                else:
                    src = self.eval(expr, file)
                    if src:
                        self.edge(src, _sink(dest[1], f"{dest[2]} at {file}:{step[2]}"), CERTAIN, step)
        for file in sorted(facts):
            for site in facts[file]["calls"]:
                self.sites[site["id"]] = dict(site, file=file)
        for cid in sorted(self.sites, key=lambda c: (self.sites[c]["file"], self.sites[c]["line"], self.sites[c]["col"], c)):
            site = self.sites[cid]
            if site.get("special"):
                continue
            file = site["file"]
            args = [self.eval(a, file) for a in site.get("args", [])]
            kws = {k: self.eval(v, file) for k, v in site.get("kw", {}).items()}
            if site.get("patch_new"):
                args, kws = self.patch_new(site, args, kws)
            if site["form"] == "decorator":
                self.decorator_call(site, args)
                continue
            if site.get("get"):
                holder, index = site["get"]
                self.subscript(f"res:{cid}", holder, index, file, site["line"])
                if len(args) > 1 and args[1]:
                    self.edge(args[1], f"res:{cid}", CERTAIN, ["container load", file, site["line"], ".get default"])
                if site.get("record"):
                    self.callee_holder[cid] = self.eval(site["func"], file)
                continue
            if self.is_container_call(site):
                # containers: a builtin container's method, followed on the known containers its receiver holds
                recv = self.eval(site["func"][1], file)
                self.receiver_of[site["id"]] = recv
                if recv is None:
                    self.container_call_lost(site, args, kws)
                    continue
                constraint = ["cmethod", site, args, kws]
                self.receivers.append((recv, constraint))
                self.watch(recv, constraint)
                continue
            if self.static_call(site, args, kws):
                if site.get("record") and self.is_value_callee(site):
                    self.callee_holder[cid] = self.eval(site["func"], file)
                continue
            callee = self.eval(site["func"], file)
            self.callee_holder[cid] = callee
            self.value_call(site, callee, args, kws)
            self.uncertified_bookkeeping(site)
        for file in sorted(facts):
            for i, (kind, receiver, value, line, extra) in enumerate(facts[file].get("cstores", [])):
                sid = f"{file}#s{i}"
                recv = self.eval(receiver, file)
                stored = self.eval(value, file)
                if kind == "sub":
                    values = [stored, self.eval(extra, file) if extra else None]
                    constraint = ["cstore", sid, values, file, line]
                else:
                    constraint = ["aug", sid, recv, stored, extra, file, line]
                if recv is None:
                    self.lose(constraint)
                    continue
                self.receivers.append((recv, constraint))
                self.watch(recv, constraint)
        self.fixtures_to_tests()
        # objects: a method's first parameter holds an instance of its class, or of a class below it
        for fid, info in sorted(self.functions.items()):
            if info.get("self") and info.get("method_of") in self.classes:
                self.add_value(f"var:{fid}.{info['self']}", ("inst", info["method_of"], 1), CERTAIN,
                               ["source", info["file"], info["line"], f"self in {info['symbol']}"])
        for file in sorted(facts):
            for i, (base, attr, line, value) in enumerate(facts[file].get("ostores", [])):
                b, v = self.eval(base, file), self.eval(value, file)
                constraint = ["ostore", f"{file}#o{i}", v, attr, file, line]
                if b is None:
                    self.lose(constraint)
                    continue
                self.receivers.append((b, constraint))
                self.watch(b, constraint)
        self.read_unbound()
        self.run()
        self.finish_containers()
        self.run()
        self.receivers_without_values()
        self.run()
        for _round in range(100):
            changed = self.completeness()
            for klass, where in list(self.getattr_classes.items()):
                _least(self.computed_classes, klass, where)
            changed |= self.object_escapes()
            changed |= self.container_aliases()
            changed |= self.silent_patches()
            self.run()
            if not changed:
                break

    def dynamic_scope(self, scope: str, where: str) -> None:
        """eval, exec, locals() or vars() in a scope: every name of it may be rebound where no flow shows it."""
        prefix = f"var:{scope}."
        self.dynamic_prefixes = getattr(self, "dynamic_prefixes", {})
        self.dynamic_prefixes[prefix] = where

    def read_unbound(self) -> None:
        """Every module name read but bound by nothing, every name of a scope using eval or exec, every name of a module
        setattr writes by a computed name: the holders made so far now, and (spine) every holder made later as it
        is made, so the rule does not depend on the order the solver meets the program in."""
        self.unbound_read = True
        for name in sorted(self.holders):
            self.unbound_one(name)

    def unbound_one(self, name: str) -> None:
        if not name.startswith("var:"):
            return
        prefixes = getattr(self, "dynamic_prefixes", {})
        symbol = name[4:]
        module = _owner(symbol)
        if module in self.modules and name not in self.kinds_of:
            self.module_name_read(module, symbol.rsplit(".", 1)[-1])
        for prefix, where in prefixes.items():
            if name.startswith(prefix) and "." not in name[len(prefix):]:
                self.add_gap(name, "eval_exec", f"eval, exec, globals(), locals() or vars() at {where}",
                             ["gap", where.rsplit(":", 1)[0], int(where.rsplit(":", 1)[1]), "dynamic scope"])
                self.edge(name, _sink("eval_exec", f"in a scope using eval or exec at {where}"), CERTAIN, None)
        if module in self.setattr_modules:
            self.add_gap(name, "computed_attribute", f"setattr with a computed name on module {module} at "
                                                     f"{self.setattr_modules[module]}", None)

    def is_value_callee(self, site: Dict) -> bool:
        """Whether a call's callee reads a value rather than naming a definition."""
        form, func = site["form"], site["func"]
        if form in ("subscript", "call"):
            return True
        if form == "attribute" and self.callee_holder.get(site["id"]) in self.instance_reads:
            return True             # objects: an attribute (not a method) of an object, called
        if form == "name" and func[0] == "h":
            holder = func[1]
            if holder.startswith("var:"):
                fid, _, p = holder[4:].rpartition(".")
                if fid in self.functions and p in {q for q, _k in self.functions[fid]["params"]}:
                    return True
            kinds = self.kinds_of.get(holder, set())
            return bool(kinds - {"fn", "cls", "import"})
        if form == "self_attribute" and func[0] == "selfattr":
            cls, name = func[1], func[2]
            family = self.family(cls)
            related = set(family)
            for klass in family:
                related |= set(self.mro(klass) or [])
            if self.self_store_classes.get(name, set()) & related:
                return True
            return any(self.lookup(k, name)[0] == "value" for k in family)
        return False

    def completeness(self) -> bool:
        """The functions whose callers are not all seen: their parameters get the reason, what they return escapes."""
        changed = False
        for name in sorted(n for n in self.holders if n.startswith("esc:")):
            reason, _, detail = name[4:].partition(":")
            for value, (rank, step, prev) in sorted(self.holders[name].values.items(), key=repr):
                if (name, value) in self.kept:
                    continue
                kind, what, bound = value
                if kind == "fn" and detail.startswith("passed to ") and detail[len("passed to "):] in HANDED_ON:
                    continue        # fixes: called only as handed on (HANDED_ON)
                if kind == "fn":
                    changed |= self.mark(what, reason, f"{_plain(self.functions[what]['symbol'])} escapes: {detail}",
                                         step, ret=not self.fixture_only(what))
                elif kind == "cls":
                    found, init = self.lookup(what, "__init__")
                    if found == "def":
                        changed |= self.mark(init, reason, f"class {what} escapes: {detail}", step)
        for value, holder in sorted(self.overflow.items(), key=repr):
            kind, what, _b = value
            why = f"reaches {holder}, which more than {MAX_VALUES} values reach"
            if kind == "fn":
                changed |= self.mark(what, "not_followed", why, None)
            elif kind == "cls":
                found, init = self.lookup(what, "__init__")
                if found == "def":
                    changed |= self.mark(init, "not_followed", why, None)
        # lever: the classes some of whose objects (or the class itself) reached an escape; by the object design a value
        # the analysis lost is one that reached an escape, so a name read through it fetches a method of one of these
        lost = {k for k, _t in self.obj_escaped} | {k for k, _f in self.obj_protocol} | set(self.computed_classes)
        for fid in sorted(self.functions):
            if fid in self.incomplete:
                continue
            info = self.functions[fid]
            symbol, cls = info["symbol"], info["method_of"]
            name = symbol.rsplit(".", 1)[-1]
            why = None
            if symbol in self.uncertified_targets and not self.followed_everywhere(fid):
                why = ("uncertified_edge", f"a call Context Cloud did not certify names {symbol} at "
                                           f"{self.uncertified_targets[symbol]}")
            elif not info["lambda"] and name in self.uncertified_names and not self.name_followed(name):
                why = ("uncertified_edge", f"a call of .{name} at {self.uncertified_names[name]} is not certified")
            elif name.startswith("__") and name.endswith("__") and name not in SPECIAL_OK:
                why = ("not_followed", f"{name} is a special method, which the language calls")
            elif cls and self.mro(cls) is None and (self.outside_bound(cls) is None or name in self.outside_bound(cls)
                                                    or self.outside_fetches(cls)):
                # an outside base read by its names calls only the methods overriding a name it defines
                why = ("outside_code", f"class {cls} has a base outside the project, whose code may call its methods")
            elif cls and name != "__init__" and name in self.other_loads and self.may_be_lost(cls, lost):
                why = ("not_followed", f".{name} is read through an object the analysis does not follow at "
                                       f"{self.other_loads[name]}")
            elif cls and name != "__init__" and cls in self.getattr_classes:
                # objects: a computed getattr on an object of a known class fetches its methods; one on a value the
                # analysis lost reads an object it recorded as escaping, whose methods object_escapes marks
                why = ("computed_attribute", f"getattr with a computed name at {self.getattr_classes[cls]}")
            elif not cls and not info["lambda"] and _owner(symbol) in self.getattr_modules:
                why = ("computed_attribute", f"getattr with a computed name on module {_owner(symbol)} at "
                                             f"{self.getattr_modules[_owner(symbol)]}")
            if why:
                changed |= self.mark(fid, why[0], why[1], None)
        for file in sorted(self.facts):
            for maker, line in self.facts[file].get("makers", []):
                if maker not in self.classes:
                    continue
                for klass in sorted(self.family(maker)):
                    found, init = self.lookup(klass, "__init__")
                    if found == "def":
                        changed |= self.mark(init, "uncertified_edge", f"{klass} may be constructed through cls, "
                                                                       f"type(self) or __class__ at {file}:{line}", None)
        for cls in sorted(self.classes):
            if cls in self.uncertified_targets:
                found, init = self.lookup(cls, "__init__")
                if found == "def":
                    changed |= self.mark(init, "uncertified_edge", f"a construction of {cls} at "
                                                                   f"{self.uncertified_targets[cls]} is not certified", None)
        changed |= self.wraps_escapes()
        return changed

    def generator_result(self, fid: str, res: str, rank: int, step) -> None:
        """A generator's call returns a generator object: a container whose elements are what it yields."""
        gen = f"gen:{fid}"
        if gen not in self.views:
            self.views.add(gen)
            self.edge(f"yld:{fid}", self.bag(gen), CERTAIN, None)
        self.add_value(res, ("ctr", gen, 0), rank, step)

    def bindcall_lost(self, site: Dict, fid: str, args, kws) -> None:
        step = ["call", site["file"], site["line"], site["text"]]
        self.gap_params(fid, "not_followed", f"the call at {site['file']}:{site['line']} may or may not bind the "
                                             f"first parameter", step)
        for a in list(args) + list(kws.values()):
            if a:
                self.edge(a, _sink("not_followed", f"passed at {site['file']}:{site['line']}"), CERTAIN, step)

    def wraps_decorated(self, cid: str) -> Optional[str]:
        """fixes: the function a `functools.wraps(...)` call at `cid` decorates, when the call is a decorator's factory
        applied directly to a def (`@functools.wraps(fn)` over `def inner`), else None."""
        found = self.__dict__.get("_wraps_of")
        if found is None:
            found = {}
            for site in self.sites.values():
                func, args = site.get("func"), site.get("args") or []
                if site.get("deco") == "factory" and isinstance(func, list) and len(func) >= 2 and func[0] == "res" \
                        and args and isinstance(args[0], list) and args[0] and args[0][0] == "fn":
                    found[func[1]] = args[0][1]
            self.__dict__["_wraps_of"] = found
        return found.get(cid)

    def wrapped_readable(self) -> Optional[str]:
        """fixes: where project code reads __wrapped__ by name (an attribute read, or a call whose text names it). A read
        through a value the analysis lost (a computed getattr, vars(), a __dict__) is not counted: by the object design a
        lost value is one that reached an escape, and a wrapper that reached one makes its kept function escape anyway
        (`wraps_escapes`), the assumption the computed getattr rule already makes."""
        for file, f in sorted(self.facts.items()):
            for _b, name, line, *_r in f["attr_loads_other"]:
                if name == "__wrapped__":
                    return f"{file}:{line}"
        for site in self.sites.values():
            if "__wrapped__" in (site.get("text") or ""):
                return f"{site['file']}:{site['line']}"
        return None

    def wraps_escapes(self) -> bool:
        """fixes: a function functools.wraps kept escapes, as any value handed to it did before, when its wrapper's
        callers are not all seen (whoever holds the wrapper may read __wrapped__) or __wrapped__ may be read."""
        changed = False
        readable = self.wrapped_readable() if self.wraps_kept else None
        for i, (holder, wrapper, step) in enumerate(self.wraps_kept):
            if i in self.wraps_done:
                continue
            if readable or wrapper in self.incomplete:
                self.wraps_done.add(i)
                self.edge(holder, _sink("outside_code", "passed to functools.wraps"), CERTAIN, step)
                changed = True
        return changed

    def name_followed(self, name: str) -> bool:
        """Every call of .name the call graph did not certify is one value flow follows: its callee holds functions only,
        with nothing not known, so a method of that name is called there only as value flow says (its arguments seen)."""
        sites = self.uncertified_name_sites.get(name, [])
        if not sites:
            return False
        for cid in sites:
            held = self.callee_holder.get(cid) or ""
            h = self.holders.get(held)
            # fixes: a silent mock patch.object sets over the name runs nothing it is handed (silent_reads)
            silent = h is not None and set(h.gaps) == {"rebound_global"} and held in self.silent_reads \
                and self.silent_object_ok(self.silent_reads[held])
            if h is None or (h.gaps and not silent) or not h.values or any(v[0] != "fn" for v in h.values):
                return False
        return True

    def followed_everywhere(self, fid: str) -> bool:
        """Every call the call graph did not certify that names this function is one value flow follows: its callee
        holds this function, and only functions, with nothing not known, so its arguments and return are seen."""
        sites = self.uncertified_sites.get(self.functions[fid]["symbol"], [])
        if not sites:
            return False
        for cid in sites:
            name = self.callee_holder.get(cid) or ""
            h = self.holders.get(name)
            # lever: a silent mock patched over the name (silent_now) runs nothing it is handed: the call is followed
            silent = h is not None and set(h.gaps) == {"rebound_global"} and name in self.silent_reads \
                and self.silent_object_ok(self.silent_reads[name])     # fixes: a silent patch.object mock
            if h is None or (h.gaps and not self.silent_now(name, h) and not silent) \
                    or not any(v[0] == "fn" and v[1] == fid for v in h.values) \
                    or any(v[0] != "fn" for v in h.values):
                return False
        return True

    def may_be_lost(self, cls: str, lost: Set[str]) -> bool:
        """lever: an object whose method this is (an object of the class or of a class below it, or one counted with a
        class above it) may be one the analysis lost."""
        return bool((self.family(cls) | set(self.mro(cls) or [cls])) & lost)

    def mark(self, fid: str, reason: str, detail: str, step, ret: bool = True) -> bool:
        if fid in self.incomplete or fid not in self.functions:
            return False
        self.incomplete[fid] = (reason, detail, step)
        info = self.functions[fid]
        where = step or ["callers", info["file"], info["line"], detail]
        self.gap_params(fid, reason, detail, where)
        if ret:
            self.edge(f"ret:{fid}", _sink(reason, f"returned by {info['symbol']}, whose callers are not all seen"),
                      CERTAIN, where)
            if info["generator"]:
                self.edge(f"yld:{fid}", _sink(reason, f"yielded by {info['symbol']}, whose callers are not all seen"),
                          CERTAIN, where)
        return True


# ------------------------------------------------------------------------------------------------ the index

def _extract_in(python: str, root: Path, items: List[Tuple[str, str]]) -> Dict[str, Optional[Dict]]:
    """Files this interpreter cannot parse, read by the project's own interpreter (newer syntax), running this module
    there (`_run_in`)."""
    return _run_in(python, ["--extract", str(root)], items) or {}


def _tier_files(db: sqlite3.Connection, tier: str) -> List[Tuple[str, str, Optional[str], str]]:
    """(file, sha256, module, the tier its facts are kept in) for every file a tier's solve reads: the saved tier's
    files, or the editor's view (a buffer's working facts, the saved facts of every other file)."""
    if tier != "working":
        return [(f, s, m, tier) for f, s, m in db.execute(
            "SELECT file, sha256, module FROM files WHERE tier = ? ORDER BY file", (tier,))]
    return db.execute("SELECT file, sha256, module, tier FROM files WHERE tier = 'working' UNION ALL"
                      " SELECT file, sha256, module, tier FROM files s WHERE tier = 'saved' AND NOT EXISTS"
                      " (SELECT 1 FROM files w WHERE w.file = s.file AND w.tier = 'working') ORDER BY file").fetchall()


def _facts_for(db: sqlite3.Connection, root: Path, tier: str,
               python: Optional[str] = None) -> Tuple[Dict[str, Dict], Dict[str, str]]:
    """Every file's flows: from the spine's relations when its hash is the one indexed, else read off the file again
    (by the project's interpreter, `python`, when this one cannot parse it) and written as rows (spine.write_facts).
    For the working tier a buffer's flows are read off its text (`buffers`) and kept in the working tier; every other
    file's are the saved tier's."""
    from contextcloud import spine
    spine.ensure(db)
    spine.migrate(db)
    listing = _tier_files(db, tier)
    caches = {own: spine.read_facts(db, own) for own in {row[3] for row in listing} | {tier}}
    buffers = dict(db.execute("SELECT file, text FROM buffers")) if tier == "working" else {}
    out: Dict[str, Dict] = {}
    skipped: Dict[str, str] = {}
    live = set()
    retry: List[Tuple[str, str, str]] = []
    for file, sha, module, own in listing:
        if own == tier:
            live.add(file)
        hit = caches[own].get(file)
        if hit and hit[0] == sha and hit[1] == VERSION:
            facts = hit[2]
        else:
            if own == "working":
                text = buffers.get(file)
                if text is None:
                    skipped[file] = "no buffer text"
                    continue
            else:
                try:
                    data = sourcetext.data(root / file)
                except OSError:
                    skipped[file] = "not readable"
                    continue
                text = data.decode("utf-8", errors="replace")       # as the indexer reads it (workspace.read)
            if hashlib.sha256(text.encode()).hexdigest() != sha:
                skipped[file] = "the file on disk is not the one indexed"
                continue
            facts = extract(text, file, module)
            if facts is None and python and own != "working":
                # The project's interpreter reads the file from the disk, so it cannot read proposed text.
                if sourcetext.held(root / file) is None:
                    retry.append((file, module, sha))
                    continue
            spine.write_facts(db, file, own, sha, VERSION, module, facts)
        if facts is None:
            skipped[file] = "not parsed by this interpreter"
        else:
            out[file] = facts
    if retry:
        found = _extract_in(python, root, [(file, module) for file, module, _sha in retry])
        for file, module, sha in retry:
            facts = found.get(file)
            if file in found:
                spine.write_facts(db, file, tier, sha, VERSION, module, facts)
            if facts is None:
                skipped[file] = "not parsed by this interpreter or the project's"
            else:
                out[file] = facts
    for file in sorted(set(caches[tier]) - live):
        spine.delete_file(db, file, tier)
    return out, skipped


def _witness(solver: Solver, holder: str, value, limit: int = 60) -> List[Dict]:
    """The chain of flows that brought a value (or a gap, when `value` is a reason) to a holder, source first."""
    steps, name, seen = [], holder, set()
    while name is not None and name not in seen and len(steps) < limit:
        seen.add(name)
        h = solver.holders.get(name)
        if h is None:
            break
        entry = h.gaps.get(value) if isinstance(value, str) else h.values.get(value)
        if entry is None and not isinstance(value, str) and value[0] == "fn":
            # a partial of a function, or a bound method, came from the plain function
            entry = next((h.values[(value[0], value[1], b)] for b in (0, 1, 2) if (value[0], value[1], b) in h.values),
                         None)
            if entry is not None:
                value = next((value[0], value[1], b) for b in (0, 1, 2) if (value[0], value[1], b) in h.values)
        if entry is None:
            break
        step, prev = entry[1], entry[2]
        if step:
            item = {"kind": step[0], "file": step[1], "line": step[2], "detail": step[3]}
            if not steps or steps[-1] != item:
                steps.append(item)
        name = prev
    steps.reverse()
    return steps


def _rows(solver: Solver, tier: str) -> List[tuple]:
    rows, seen = [], set()
    for cid in sorted(solver.sites, key=lambda c: (solver.sites[c]["file"], solver.sites[c]["line"],
                                                   solver.sites[c]["col"], c)):
        site = solver.sites[cid]
        if not site.get("record") or site.get("special") or site["form"] == "decorator":
            continue
        if not solver.is_value_callee(site):
            continue
        span = (site["file"], site["line"], site["col"], site["end_line"], site["end_col"])
        if span in seen:            # an expression the extraction read twice (a patch's target): one call
            continue
        seen.add(span)
        rows_cc = solver.cc_rows(site)
        cc = None
        if rows_cc:
            cc = "semantic" if all(r[1] == "semantic" and r[0] for r in rows_cc) else \
                ("heuristic" if any(r[1] == "heuristic" for r in rows_cc) else "unknown")
        callee = solver.callee_holder.get(cid)
        h = solver.holders.get(callee) if callee else None
        targets, rank, reason, detail, witness = [], CERTAIN, "none", None, []
        if h is None:
            rank, reason, detail = UNKNOWN, "not_followed", "the callee is not a value the analysis follows"
        else:
            for value, (r, _s, _p) in sorted(h.values.items(), key=repr):
                if value[0] != "fn":
                    continue
                info = solver.functions[value[1]]
                targets.append({"target": _plain(info["symbol"]), "certainty": NAMES[r],
                                "file": info["file"], "line": info["first_line"],
                                "binding": ("function", "bound method", "functools.partial")[value[2]],
                                "witness": _witness(solver, callee, value)})
                rank = min(rank, r)
            others = sorted((v for v in h.values if v[0] in ("cls", "mod", "inst")), key=repr)
            gaps = sorted(h.gaps.items(), key=lambda kv: (_ORDER.get(kv[0], 99), kv[0]))
            hard = [(k, v) for k, v in gaps if k != "container_stores"]
            if hard:
                reason, (detail, _s, _p) = hard[0]
                rank = UNKNOWN
                witness = _witness(solver, callee, reason)
            elif others:
                kind, what, _b = others[0]
                rank, reason = UNKNOWN, "class_value"
                detail = f"the {'class' if kind == 'cls' else 'module'} {what} may be what is called"
            elif gaps:
                reason, (detail, _s, _p) = gaps[0]
                rank = min(rank, LIKELY)
                witness = _witness(solver, callee, reason)
            elif rank == LIKELY:
                reason, detail = "container_stores", "a target arrives through a container with more than one store"
            if not targets and rank != UNKNOWN:
                rank, reason = UNKNOWN, "not_followed"
                detail = "no value is seen arriving: the call runs only if something the analysis does not see calls it"
        targets.sort(key=lambda t: t["target"])
        name_at = site.get("name_at") or [None, None]
        rows.append((site["file"], tier, site["line"], site["col"], site["end_line"], site["end_col"], name_at[0],
                     name_at[1], site.get("caller"), site["form"], site["text"], NAMES[rank], reason, detail,
                     json.dumps(targets, separators=(",", ":"), sort_keys=True),
                     json.dumps(witness, separators=(",", ":"), sort_keys=True), cc))
    return rows


def _edge_source(tier: str) -> str:
    """The call graph's rows a tier's solve reads: the saved tier's, or the editor's view (working_edges)."""
    return "working_edges" if tier == "working" else "(SELECT * FROM edges WHERE tier = 'saved')"


def clear_working(db: sqlite3.Connection) -> Dict:
    """No buffer is open: the working tier's value flow is the saved tier's, so its own rows go (readers fall back)."""
    from contextcloud import spine
    spine.ensure(db)
    with db:
        db.execute("DELETE FROM value_calls WHERE tier = 'working'")
        for table in spine.DERIVED_TABLES + spine.BASE_TABLES:
            db.execute(f"DELETE FROM {table} WHERE tier = 'working'")
        db.execute("DELETE FROM meta WHERE key IN ('value_flow:working', 'value_flow_skipped:working')")
    return {"tier": "working", "buffers": 0, "calls": 0}


def call_states(db: sqlite3.Connection, tier: str) -> Dict[str, Dict[str, Tuple[str, str]]]:
    """Each call through a value's certainty and reason, per file, under a signature that survives lines moving: the
    caller, the callee as written and the form, and its place among the file's calls of that signature. A working tier
    with no rows of its own reads the saved tier's (clear_working)."""
    if tier == "working" and not db.execute("SELECT 1 FROM meta WHERE key = 'value_flow:working'").fetchone():
        tier = "saved"
    states: Dict[str, Dict[str, Tuple[str, str]]] = defaultdict(dict)
    seen: Dict[tuple, int] = defaultdict(int)
    try:
        rows = db.execute("SELECT file, caller, callee, form, certainty, reason FROM value_calls WHERE tier = ?"
                          " ORDER BY file, line, col, end_line, end_col", (tier,)).fetchall()
    except sqlite3.OperationalError:
        return {}
    for file, caller, callee, form, certainty, reason in rows:
        key = (file, caller or "", callee, form)
        seen[key] += 1
        states[file]["\x1f".join(["value_call", caller or "", callee, form, str(seen[key])])] = (certainty, reason)
    return dict(states)


def make_solver(facts, calls, decorators, inherits) -> Solver:
    """The solver: the relational one (the rounds as SQL, run by SQLite, or by DuckDB with CONTEXTCLOUD_ENGINE=duckdb).
    CONTEXTCLOUD_VALUEFLOW=python keeps the same rounds over Python dictionaries
    as the reference oracle (and for CONTEXTCLOUD_VALUEFLOW_PARITY); the earlier worklist
    solver (`fifo`) is retired."""
    import os
    from contextcloud import derive
    if os.environ.get("CONTEXTCLOUD_VALUEFLOW") == "python":
        return derive.RoundSolver(facts, calls, decorators, inherits)
    return derive.RelSolver(facts, calls, decorators, inherits)


def solve(db: sqlite3.Connection, root: Path, tier: str = "saved", python: Optional[str] = None) -> Dict:
    """Value flow over a tier's files, written to `value_calls`; returns the counts and the time taken. `python` is the
    project's interpreter, which reads a file this one cannot parse."""
    started = time.monotonic()
    if tier == "working" and not db.execute("SELECT 1 FROM files WHERE tier = 'working' LIMIT 1").fetchone():
        return clear_working(db)
    from contextcloud import external
    _OUTSIDE_PYTHON[0] = external.environment_executable(python)    # the standard library read is the environment's
    facts, skipped = _facts_for(db, Path(root), tier, python)
    if tier == "working" and db.in_transaction:
        # a buffer's facts are written now, so no write lock is held through the solve: the syntax stage writes from
        # another connection while the editor types (G2)
        db.commit()
    read = time.monotonic()
    edges = _edge_source(tier)
    calls: Dict[tuple, list] = defaultdict(list)
    for file, line, col, target, resolution, candidates, raw in db.execute(
            "SELECT file, line, col, target, resolution, candidates, raw_target FROM " + edges +
            " WHERE kind = 'calls' AND col IS NOT NULL"):
        calls[(file, line, col)].append((target, resolution, json.loads(candidates or "[]"), raw))
    decorators = {(file, line, col): (target, resolution) for file, line, col, target, resolution in db.execute(
        "SELECT file, line, col, target, resolution FROM " + edges + " WHERE kind = 'decorated_by'")}
    inherits: Dict[str, List[str]] = defaultdict(list)
    for subject, target in db.execute("SELECT subject, target FROM " + edges + " WHERE kind = 'inherits'"
                                      " AND resolution = 'semantic' AND target IS NOT NULL"):
        inherits[subject].append(target)
    solver = make_solver(facts, calls, decorators, inherits)
    solver.solve()
    solved = time.monotonic()
    rows = _rows(solver, tier)
    from contextcloud import spine
    with db:
        db.execute("DELETE FROM value_calls WHERE tier = ?", (tier,))
        db.executemany("INSERT OR REPLACE INTO value_calls VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       rows)
        derived = spine.write_derived(db, solver, tier, rows)
        db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                   (f"value_flow_skipped:{tier}", json.dumps(dict(sorted(skipped.items())))))
        counts: Dict[str, int] = defaultdict(int)
        new: Dict[str, int] = defaultdict(int)
        for row in rows:
            counts[row[11]] += 1
            if row[16] != "semantic":
                new[row[11]] += 1
        report = {"version": VERSION, "files": len(facts), "skipped": len(skipped), "skipped_files": dict(sorted(skipped.items())[:20]), "calls": len(rows),
                  "by_certainty": dict(sorted(counts.items())), "not_certified_by_the_call_graph": dict(sorted(new.items())),
                  "seconds": {"read": round(read - started, 2), "solve": round(solved - read, 2),
                              "write": round(time.monotonic() - solved, 2)}, "holders": len(solver.holders),
                  "derived": derived, "solver": solver.stats() if hasattr(solver, "stats") else {"store": "fifo"}}
        db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (f"value_flow:{tier}", json.dumps(report)))
    import os
    if os.environ.get("CONTEXTCLOUD_VALUEFLOW_PARITY") == "1":
        mine = _outputs(solver, rows)
        del solver
        report["parity"] = parity(mine, facts, calls, decorators, inherits, tier)
        _log_parity(db, tier, report["parity"])
    return report


def _digest_rows(rows: Iterable) -> Tuple[str, Set[int]]:
    """A digest of rows in order, and each row's own hash (to count the rows that differ without keeping them)."""
    whole = hashlib.sha256()
    each: Set[int] = set()
    for row in rows:
        text = json.dumps(row, sort_keys=True, default=str).encode()
        whole.update(text)
        each.add(int.from_bytes(hashlib.blake2b(text, digest_size=8).digest(), "big"))
    return whole.hexdigest(), each


def _outputs(solver: "Solver", rows: List[tuple]) -> Dict:
    """What a solve derived, kept to compare: value_calls' rows whole, the values, gaps and escape flows as digests."""
    values = _digest_rows(solver.derived_values()) if hasattr(solver, "derived_values") else None
    gaps = _digest_rows(solver.derived_gaps()) if hasattr(solver, "derived_gaps") else None
    escapes = _digest_rows(sorted({(s, e, json.dumps(st)) for s, e, st in solver.escape_edges}))
    return {"store": solver.stats()["store"] if hasattr(solver, "stats") else "fifo", "rows": sorted(rows),
            "values": values, "gaps": gaps, "escapes": escapes}


def parity(mine: Dict, facts, calls, decorators, inherits, tier: str) -> Dict:
    """Solve the same facts with the alternate round store (the SQL relations when
    the Python dictionaries solved them, else the dictionaries), and compare every derived row. Agreement is every
    value_calls row (witness and detail included), every value, gap and escape flow the same."""
    from contextcloud import derive
    started = time.monotonic()
    other = derive.RoundSolver(facts, calls, decorators, inherits) if mine["store"] != "python" else \
        derive.RelSolver(facts, calls, decorators, inherits)
    other.solve()
    theirs = _outputs(other, _rows(other, tier))
    out: Dict = {"stores": [mine["store"], theirs["store"]], "value_calls": len(mine["rows"])}
    a, b = set(map(tuple, mine["rows"])), set(map(tuple, theirs["rows"]))
    out["value_calls_differ"] = len(a ^ b)
    out["sample"] = [list(r[:12]) for r in sorted(a ^ b)[:5]]
    for key in ("values", "gaps", "escapes"):
        if mine[key] is None or theirs[key] is None:
            continue
        out[key] = len(mine[key][1])
        out[f"{key}_differ"] = 0 if mine[key][0] == theirs[key][0] else max(1, len(mine[key][1] ^ theirs[key][1]))
    out["agree"] = not any(v for k, v in out.items() if k.endswith("_differ"))
    out["seconds"] = round(time.monotonic() - started, 2)
    return out


def _log_parity(db: sqlite3.Connection, tier: str, result: Dict) -> None:
    """Every parity check is an event (`value_flow_parity`, a timing mark of the log: no session, no facts), and a line
    of CONTEXTCLOUD_VALUEFLOW_PARITY_LOG when it names a file, so a run over many indexes can be read in one place."""
    import os
    try:
        from contextcloud.events import EventLog
        EventLog(db).record("value_flow_parity", "", tier, detail=json.dumps(result, default=str))
        db.commit()
    except sqlite3.Error:
        pass
    path = os.environ.get("CONTEXTCLOUD_VALUEFLOW_PARITY_LOG")
    if path:
        with open(path, "a") as handle:
            handle.write(json.dumps(dict(result, tier=tier, index=_db_path(db)), default=str) + "\n")


def _db_path(db: sqlite3.Connection) -> Optional[str]:
    try:
        return db.execute("PRAGMA database_list").fetchone()[2]
    except sqlite3.Error:
        return None


# ------------------------------------------------------------------------------------------------ queries

class ValueFlow:
    """The questions a gate asks, answered from the index by lookup: which functions can this call site run, and is f
    on a call path with g. A call Context Cloud certified keeps its answer; a call through a value gets this module's,
    with its certainty and witness. Nothing is computed here but a search over stored rows."""

    def __init__(self, db: sqlite3.Connection, tier: str = "saved"):
        self.db, self.asked = db, tier
        # the working tier's rows when a buffer is open and its value flow was derived, else the saved tier's;
        # the call graph's rows of the editor's view either way
        self.tier = "working" if tier == "working" and db.execute(
            "SELECT 1 FROM meta WHERE key = 'value_flow:working'").fetchone() else "saved"
        self._edges = _edge_source(tier)
        self._symbols = "working_symbols" if tier == "working" else "(SELECT * FROM symbols WHERE tier = 'saved')"
        self._graph: Optional[Dict[str, List[tuple]]] = None

    def ready(self) -> bool:
        return self.db.execute("SELECT 1 FROM meta WHERE key = ?", (f"value_flow:{self.tier}",)).fetchone() is not None

    def _value_row(self, row) -> Dict:
        (file, line, col, end_line, end_col, name_line, name_col, caller, form, callee, certainty, reason, detail,
         targets, witness, cc) = row
        return {"file": file, "line": line, "col": col, "end_line": end_line, "end_col": end_col, "caller": caller,
                "form": form, "callee": callee, "certainty": certainty, "reason": reason, "detail": detail,
                "targets": json.loads(targets), "witness": json.loads(witness), "call_graph": cc,
                "answered_by": "value flow"}

    _COLUMNS = ("file, line, col, end_line, end_col, name_line, name_col, caller, form, callee, certainty, reason, detail,"
                " targets, witness, cc_resolution")

    def site(self, file: str, line: int, col: Optional[int] = None) -> Optional[Dict]:
        """What a call can run. `col` is Context Cloud's own key (the column, in characters, of the callee's last name);
        without it, the one call through a value on the line (a subscript call has no name). A call the call graph
        certified answers with its certified targets; a call through a value with this module's row; None when the
        index holds no call there."""
        edges = []
        if col is not None:
            edges = self.db.execute("SELECT target, resolution, candidates, note, subject FROM " + self._edges +
                                    " WHERE kind = 'calls' AND file = ? AND line = ? AND col = ?",
                                    (file, line, col)).fetchall()
        if edges and all(r[1] == "semantic" and r[0] for r in edges):
            return {"file": file, "line": line, "col": col, "caller": edges[0][4], "certainty": "certain",
                    "reason": "none", "targets": [{"target": r[0], "certainty": "certain", "witness": []} for r in edges],
                    "answered_by": "call graph"}
        if col is not None:
            rows = self.db.execute(f"SELECT {self._COLUMNS} FROM value_calls WHERE tier = ? AND file = ? AND name_line = ?"
                                   " AND name_col = ?", (self.tier, file, line, col)).fetchall()
        else:
            rows = self.db.execute(f"SELECT {self._COLUMNS} FROM value_calls WHERE tier = ? AND file = ? AND line = ?",
                                   (self.tier, file, line)).fetchall()
            if len(rows) != 1:
                rows = [r for r in rows if r[5] is None]
        if len(rows) == 1:
            return self._value_row(rows[0])
        if edges:
            return {"file": file, "line": line, "col": col, "caller": edges[0][4], "certainty": "unknown",
                    "reason": "uncertified_edge", "detail": edges[0][3],
                    "targets": [{"target": c, "certainty": edges[0][1], "witness": []}
                                for r in edges for c in json.loads(r[2] or "[]")], "answered_by": "call graph"}
        return None

    def value_calls(self, caller: Optional[str] = None) -> List[Dict]:
        if caller is None:
            rows = self.db.execute(f"SELECT {self._COLUMNS} FROM value_calls WHERE tier = ? ORDER BY file, line, col",
                                   (self.tier,)).fetchall()
        else:
            rows = self.db.execute(f"SELECT {self._COLUMNS} FROM value_calls WHERE tier = ? AND caller = ?"
                                   " ORDER BY file, line, col", (self.tier, caller)).fetchall()
        return [self._value_row(r) for r in rows]

    def graph(self) -> Dict[str, List[tuple]]:
        """caller -> [(callee, rank, evidence)]: the call graph's edges, a certified call at its certainty and a candidate
        at most heuristic, with the value flow's targets for the calls the call graph did not certify."""
        if self._graph is not None:
            return self._graph
        graph: Dict[str, List[tuple]] = defaultdict(list)
        classes = {s for (s,) in self.db.execute("SELECT symbol FROM " + self._symbols + " WHERE symbol_kind = 'class'")}
        valued = set()
        for file, name_line, name_col, line, col, end_line, end_col, caller, certainty, targets, cc in self.db.execute(
                "SELECT file, name_line, name_col, line, col, end_line, end_col, caller, certainty, targets, cc_resolution"
                " FROM value_calls WHERE tier = ?", (self.tier,)):
            if cc == "semantic" or not caller:
                continue
            valued.add((file, name_line, name_col))
            for target in json.loads(targets):
                rank = min(_certainty_rank(certainty), _certainty_rank(target["certainty"]))
                graph[caller].append((target["target"], rank, {"at": f"{file}:{line}:{col}", "by": "value flow",
                                                               "certainty": NAMES[rank]}))
        for file, line, col, subject, target, resolution, candidates in self.db.execute(
                "SELECT file, line, col, subject, target, resolution, candidates FROM " + self._edges +
                " WHERE kind = 'calls'"):
            if not subject or (file, line, col) in valued:
                continue
            evidence = {"at": f"{file}:{line}:{col}", "by": "call graph"}
            if resolution == "semantic" and target:
                for callee in ([target, f"{target}.__init__"] if target in classes else [target]):
                    graph[subject].append((callee, CERTAIN, dict(evidence, certainty="certain")))
            else:
                for callee in json.loads(candidates or "[]"):
                    if isinstance(callee, str):
                        graph[subject].append((callee, min(LIKELY, _certainty_rank(resolution)), dict(evidence, certainty=resolution)))
        self._graph = graph
        return graph

    def path(self, start: str, goal: str) -> Dict:
        """The strongest call path from `start` to `goal` (a function, or a prefix: a class or a module), its certainty
        the weakest edge on it, with every edge's evidence; `none` when no edge chain joins them."""
        graph = self.graph()
        reached = lambda node: node == goal or node.startswith(goal + ".")
        for level in (CERTAIN, LIKELY, UNKNOWN):
            parent: Dict[str, Optional[tuple]] = {start: None}
            queue = deque([start])
            while queue:
                node = queue.popleft()
                if reached(node) and node != start:
                    edges, cur = [], node
                    while parent[cur] is not None:
                        prev, ev = parent[cur]
                        edges.append(dict(ev, call=cur, caller=prev))
                        cur = prev
                    edges.reverse()
                    return {"certainty": NAMES[level], "path": [start] + [e["call"] for e in edges], "edges": edges}
                for callee, rank, evidence in graph.get(node, ()):
                    if rank >= level and callee not in parent:
                        parent[callee] = (node, evidence)
                        queue.append(callee)
        return {"certainty": "none", "path": [], "edges": []}

    def on_path(self, f: str, g: str) -> Dict:
        """Is f on a call path with g: the stronger of f reaching g and g reaching f."""
        forward, backward = self.path(f, g), self.path(g, f)
        order = {"certain": 3, "likely": 2, "unknown": 1, "none": 0}
        best = forward if order[forward["certainty"]] >= order[backward["certainty"]] else backward
        return dict(best, direction="f calls g" if best is forward else "g calls f")


def _script(arguments: List[str]) -> None:
    """The module run in another interpreter (`_run_in`): `--extract <root>` reads each (file, module) given as JSON on
    the input and writes its flows; `--outside` introspects each qualified class name given, in that interpreter."""
    import sys
    if len(arguments) == 2 and arguments[0] == "--extract":
        base = Path(arguments[1])
        result = {}
        for rel, mod in json.loads(sys.stdin.read()):
            try:
                result[rel] = extract((base / rel).read_bytes().decode("utf-8", errors="replace"), rel, mod)
            except OSError:
                result[rel] = None
        sys.stdout.write(json.dumps(result, separators=(",", ":")))
    elif arguments == ["--outside"]:
        sys.stdout.write(json.dumps([_introspect(name) for name in json.loads(sys.stdin.read())]))


if __name__ == "__main__":
    import sys
    _script(sys.argv[1:])
