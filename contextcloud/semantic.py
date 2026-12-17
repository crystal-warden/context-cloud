"""The semantic layer: Jedi resolves each syntax site to the symbol it names, and this module decides
how certain that answer is.

The rule is the spike's gate: a target is `semantic` only when static analysis establishes exactly
one definition, `heuristic` when it offers several, `unknown` when it offers none. Jedi is set to
infer only from what the code declares. By default it also infers a parameter's type from the call
sites it can find, which turns "this parameter could be anything" into a confident single answer; that
is the plausible but unsound guess the gate exists to refuse, so it is switched off.
"""
from __future__ import annotations

import gc
import os
import pickle
import tempfile
import threading
import time
import weakref
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

import jedi
import parso.cache

jedi.settings.dynamic_params = False
jedi.settings.dynamic_params_for_other_modules = False
jedi.settings.dynamic_array_additions = False
# Jedi's isinstance narrowing is not static. It narrows a name in the else suite of an `isinstance` test to the tested class,
# an elif's else to the elif's class, a name nested in a loop in the else suite, and any name in a function after an
# `assert isinstance` that stands in another branch. Each gives a certain call on a class the object is not. So it is off,
# and a parameter an `isinstance` test narrows has no type, which makes its calls unknown (docs/django-apps.md, 16 December).
jedi.settings.dynamic_flow_information = False


def _save_parse_atomically(hashed_grammar, path, item, cache_path=None) -> None:
    """parso keeps each parsed module as a pickle on disk and writes it in place, so a process reading it while another
    writes loads half a file, the load fails, and every site that needed the module turns `unknown`. With a save's
    dependents resolved in several processes at once that happened in about one walk in five; the incremental check found it. The
    pickle is written beside its place and renamed over it, so a reader sees the old file or the new one, whole."""
    target = parso.cache._get_hashed_path(hashed_grammar, path, cache_path=cache_path)
    fd, temporary = tempfile.mkstemp(dir=os.path.dirname(target), prefix=".partial-", suffix=".pkl")
    try:
        with os.fdopen(fd, "wb") as handle:
            pickle.dump(item, handle, pickle.HIGHEST_PROTOCOL)
        os.replace(temporary, target)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


if hasattr(parso.cache, "_save_to_file_system") and hasattr(parso.cache, "_get_hashed_path"):
    parso.cache._save_to_file_system = _save_parse_atomically


def _keep_parse(hashed_grammar, path, item) -> None:
    """parso's own `_set_cache_item` without its collection. parso keeps every parsed module in
    `parser_cache`, and once that holds `_CACHED_SIZE_TRIGGER` modules (600) the next parse drops every module not used
    for ten minutes. It dates a module by its file's modification time, not by when it was parsed, so a file whose time
    is old (all of a `git archive`, the standard library, an installed package) counts as unused the moment it is parsed,
    the file being resolved among them. Jedi still holds those modules, and the next name it looks up in one fails inside
    Jedi with `KeyError` (`get_parso_cache_node`): on PrismPath every site after that point in whichever file was being
    resolved when the count crossed 600 turned `unknown`. Here a module is dated by when it was parsed or loaded, and
    the collection runs only between resolutions (`_collect_parses`), where no Jedi holds a module it could drop."""
    item.last_used = time.time()
    parso.cache.parser_cache.setdefault(hashed_grammar, {})[path] = item


def _collect_parses() -> None:
    """parso's bound on its cache, applied as parso applies it (past `_CACHED_SIZE_TRIGGER` modules, drop those not used
    for `_CACHED_FILE_MINIMUM_SURVIVAL`), but only when no resolver is alive. The caller holds `_resolving`."""
    cache = parso.cache.parser_cache
    if _live or sum(len(items) for items in cache.values()) < parso.cache._CACHED_SIZE_TRIGGER:
        return
    cutoff = time.time() - parso.cache._CACHED_FILE_MINIMUM_SURVIVAL
    for items in cache.values():
        for path in [path for path, item in list(items.items()) if item.last_used <= cutoff]:
            items.pop(path, None)


_KEPT = hasattr(parso.cache, "_set_cache_item") and hasattr(parso.cache, "_CACHED_SIZE_TRIGGER") and \
    hasattr(parso.cache, "_CACHED_FILE_MINIMUM_SURVIVAL")
if _KEPT:
    parso.cache._set_cache_item = _keep_parse


def _name_of_position(self, position):
    """parso's `PythonMixin.get_name_of_position` by binary search. Jedi asks it
    for the name at every position `goto` and `infer` are given, and parso's own walks the module from its first node
    until it reaches the position, so a question costs time in proportion to the code before it and a file's resolution
    grows with the square of its length (59% of a full index under the profiler). This finds the first leaf whose end
    is at or after the position by parso's `get_leaf_for_position` and returns it if it is a name; otherwise the next
    leaves that still hold the position are tried, so a name starting where an operator ends (`a.b` at `b`) is found,
    and when two leaves hold the position the earlier name wins, as in parso's walk, which visits leaves in source order
    and returns the first name with `start_pos <= position <= end_pos`. A position outside the node answers `None`, as
    parso's walk does, where `get_leaf_for_position` raises. tests/test_name_lookup.py checks that it returns the same
    Name as parso's for every name position of several real files."""
    try:
        leaf = self.get_leaf_for_position(position)
    except (ValueError, IndexError):
        return None
    while leaf is not None and leaf.start_pos <= position <= leaf.end_pos:
        if leaf.type == "name":
            return leaf
        leaf = leaf.get_next_leaf()
    return None


try:
    from parso.python import tree as _parso_tree
    PARSO_NAME_OF_POSITION = _parso_tree.PythonMixin.get_name_of_position     # parso's own, kept for the test
    if hasattr(_parso_tree.BaseNode, "get_leaf_for_position"):
        _parso_tree.PythonMixin.get_name_of_position = _name_of_position
except (ImportError, AttributeError):     # a parso without these keeps its own lookup
    PARSO_NAME_OF_POSITION = None

_environments: dict = {}


def _environment(path: str):
    """One Jedi environment per interpreter path, kept for the process. Jedi's `Project(environment_path=...)` makes a
    new `Environment` for every project, and each one starts the interpreter to read its version and again for its
    compiled-object subprocess (one to three seconds for CPython 3.14 from a build tree), so a resolver per file paid
    that twice a file; Jedi caches its own default environment the same way (`get_cached_default_environment`)."""
    env = _environments.get(path)
    if env is None:
        env = _environments[path] = jedi.create_environment(path, safe=False)
    return env


_live: "weakref.WeakSet" = weakref.WeakSet()     # the resolvers whose Jedi may still read a module from parso's cache
_resolving = threading.RLock()     # reentrant: a resolver released inside the lock (by the collector) runs `_released`
_idle = threading.Condition(_resolving)
_deferred: list = []               # forgettings that wait for the last resolver alive to be released
FORGET_WAIT = 30.0                 # how long a forgetting waits for another thread's resolvers before it is deferred


def _alive() -> bool:
    return any(True for _ in _live)


def _ours() -> bool:
    """Whether a resolver this thread made is alive: then waiting for it would never end."""
    me = threading.get_ident()
    return any(resolver.thread == me for resolver in _live)


def _run_deferred() -> None:
    """The forgettings deferred while resolvers were alive, once none is. The caller holds `_resolving`."""
    while _deferred and not _alive():
        _deferred.pop(0)()


def _released() -> None:
    """A resolver is gone: a deferred forgetting may run now, and a thread waiting to forget may go on."""
    with _idle:
        _run_deferred()
        _idle.notify_all()


def _collect_released() -> None:
    """Release the resolvers nothing uses any more but a reference cycle. A site Jedi raises on leaves its traceback in a
    cycle that holds the resolver's frames, so a resolver can stay in `_live` after its resolution returned, until the
    garbage collector next runs; a forgetting would then be deferred, and the next resolution would read the parses it
    was to drop, with facts that depend on when the collector ran. The young generations first, the whole heap only when
    a resolver is still held."""
    gc.collect(1)
    if _alive():
        gc.collect()


def forget_parses_between_resolutions(forget) -> bool:
    """Run `forget` (which drops Jedi's and parso's cached parses) only when no resolver is alive, as `_collect_parses`
    applies parso's bound. A resolver alive on another thread may still look a module up in the cache,
    and a module forgotten under it fails inside Jedi with `KeyError` (`get_parso_cache_node`), so this waits for those
    to be released, and no resolver can start while it forgets. When a resolver of this thread is alive, or another
    thread's outlives `FORGET_WAIT`, the forgetting is deferred until the last one is released. True when it ran now."""
    deadline = time.monotonic() + FORGET_WAIT
    with _idle:
        if _alive():
            _collect_released()
        while _alive():
            remaining = deadline - time.monotonic()
            if _ours() or remaining <= 0:
                _deferred.append(forget)
                return False
            _idle.wait(remaining)
        forget()
        return True


class _InOrder(frozenset):
    """A frozenset that iterates in the order its values were first given. Jedi keeps the values a name may hold in a
    `ValueSet`, a frozenset of objects hashed by their identity, so it visits them in the order of their addresses in
    memory, which changes from one resolution to the next. Its answers depend on that order wherever a recursion guard
    or a cached answer still being computed cuts an inference short: `_lazy_annotationlib` in `typing.py` holds a module
    and an instance, and whichever is followed first decides whether `nm_tpl` comes back as a class or as nothing (the
    scaling test's second bug). Kept in the order inference met them, the values are visited the same way every time,
    so the same text against the same files always gets the same facts."""
    __slots__ = ("order",)

    def __new__(cls, values):
        order = tuple(dict.fromkeys(values))
        self = frozenset.__new__(cls, order)
        self.order = order
        return self

    def __iter__(self):
        return iter(self.order)


def _values_init(self, iterable) -> None:
    self._set = _InOrder(iterable)


def _values_from_sets(cls, sets):
    order: dict = {}
    for values in sets:
        order.update(dict.fromkeys(values._set if isinstance(values, ValueSet) else values))
    return cls._from_frozen_set(_InOrder(order))


def _values_or(self, other):
    return self._from_frozen_set(_InOrder((*self._set, *other._set)))


def _values_and(self, other):
    return self._from_frozen_set(_InOrder(value for value in self._set if value in other._set))


try:
    from jedi.inference.base_value import ValueSet
except ImportError:     # another Jedi: its own order stands
    ValueSet = None
if ValueSet is not None and hasattr(ValueSet, "_from_frozen_set"):
    ValueSet.__init__ = _values_init
    ValueSet.from_sets = classmethod(_values_from_sets)
    ValueSet.__or__ = _values_or
    ValueSet.__and__ = _values_and


def _insertion_ordered_set(iterable=()):
    """`set(...)` that keeps the order its members arrive in. `Script.goto` and `Script.infer` make their answers unique
    "in an API sense" with a set of `Name`s, which compare equal by where they are defined (`start_pos`, `module_path`,
    `name`) and not by how they were reached: `value.as_integer_ratio()` over an `int`, a `bool` and a subclass of
    `int` yields a compiled `int.as_integer_ratio` and a compiled `bool.as_integer_ratio`, both with no position and no
    module, so they are one name to the set, and the one it kept was the first it iterated, which is decided by hashes
    that contain the inference state (an address) and so changes from one process to the next. The identifier of the
    kept name is the fact (`builtins.int.as_integer_ratio` or `builtins.bool.as_integer_ratio`), so the facts of
    test_long.py differed between two runs. Kept in the order inference met them, it is the first met every time."""
    return dict.fromkeys(iterable)


try:
    import jedi.api as _jedi_api
    if getattr(_jedi_api, "__file__", None) and "set" not in vars(_jedi_api):
        _jedi_api.set = _insertion_ordered_set      # the module's own `set`, found before the builtin one
except ImportError:
    pass


@dataclass
class Resolution:
    target: Optional[str]
    resolution: str            # semantic, heuristic, unknown
    candidates: List[str]
    module_path: Optional[str] = field(default=None, compare=False)   # the file the one target is in, when semantic


UNKNOWN = Resolution(None, "unknown", [])


def _in_place_order(names) -> list:
    """Jedi's names in the order of where they are defined. `Script.goto` sorts its names and then puts them through a
    set, and a name hashes with its inference state, an object hashed by its address, so the order changes from one
    resolution to the next: the flows a file records came out in a different order, and of two names for one target (a
    stub's and a source's) a different one gave the target's file (`_decide`)."""
    return sorted(names, key=lambda name: (str(name.module_path or ""), name.line or 0, name.column or 0, name.name,
                                           name.type))


def _describe(error: BaseException) -> str:
    return f"{type(error).__name__}: {error}"[:300]


def identifier(name) -> str | None:
    """The dotted identifier of a Jedi name. Jedi gives a parameter no full name, though its function
    has one, so a parameter is named from its enclosing function: `pricing.scaled.rate`."""
    if name.full_name:
        return name.full_name
    try:
        parent = name.parent()
    except Exception:
        return None
    if parent is not None and parent.full_name and parent.type in ("function", "class"):
        return f"{parent.full_name}.{name.name}"
    return None


def _decide(names) -> Resolution:
    names = list(names)
    full = sorted({ident for ident in (identifier(name) for name in names) if ident})
    if len(full) == 1:
        path = next((name.module_path for name in names if identifier(name) == full[0]), None)
        return Resolution(full[0], "semantic", full, str(path) if path else None)
    if len(full) > 1:
        return Resolution(None, "heuristic", full)
    return UNKNOWN


class Resolver:
    """One file's text resolved against a project root. The text may be an unsaved buffer: Jedi reads
    the buffer for this file and the other files from disk.

    A site Jedi raises on is answered `unknown`, as a site it cannot follow is, but it is counted (`failures`, with the
    first error in `failure`), so the index can say the file was not read in full rather than look like a file whose
    calls are all unknown."""

    def __init__(self, root: Path, path: Path, text: str, sys_path: tuple = (), environment_path: Optional[str] = None) -> None:
        # The root is the one import root: modules are named from it, and nothing about where this
        # process runs from leaks into resolution. `sys_path` adds directories holding the project's
        # dependencies when they are not installed in the environment Jedi runs against.
        # `environment_path` points Jedi at another interpreter's environment (a project's own virtual
        # environment), so what resolves is what that environment holds, not what this process has.
        options = {"environment": _environment(environment_path)} if environment_path else {}
        self.failures = 0
        self.failure: Optional[str] = None
        self.thread = threading.get_ident()
        with _resolving:
            _run_deferred()
            if _KEPT:
                _collect_parses()
            _live.add(self)
            weakref.finalize(self, _released)
        self.project = jedi.Project(str(root), added_sys_path=[str(root), *map(str, sys_path)], smart_sys_path=False)
        self.script = jedi.Script(text, path=str(path), project=self.project, **options)

    def reached_modules(self) -> Optional[set]:
        """The dotted names of every module Jedi loaded while resolving this file's sites so far, or None when this
        Jedi keeps no such cache (the caller then takes the file to reach every module)."""
        try:
            cache = self.script._inference_state.module_cache._name_cache
        except AttributeError:
            return None
        return {".".join(names) for names, values in cache.items() if names and values}

    def _failed(self, error: BaseException) -> None:
        self.failures += 1
        if self.failure is None:
            self.failure = _describe(error)

    def goto(self, line: int, col: int, follow_imports: bool = False) -> list:
        """Jedi's names for the name at a position, or none when Jedi raises (counted as a failure)."""
        try:
            return _in_place_order(self.script.goto(line, col, follow_imports=follow_imports))
        except Exception as error:
            self._failed(error)
            return []

    def binding(self, line: int, col: int) -> Resolution:
        """What a name refers to, following imports: the definition a read or an import binds to."""
        try:
            return _decide(_in_place_order(self.script.goto(line, col, follow_imports=True)))
        except Exception as error:
            self._failed(error)
            return UNKNOWN

    def binding_kind(self, line: int, col: int) -> tuple:
        """The binding a name refers to and the kind of definition it is (`param`, `statement`,
        `function`, `class`, `module`), or (None, None) when there is not exactly one."""
        try:
            names = _in_place_order(self.script.goto(line, col, follow_imports=True))
        except Exception as error:
            self._failed(error)
            return None, None
        if len(names) != 1:
            return None, None
        return identifier(names[0]), names[0].type

    def value(self, line: int, col: int) -> Resolution:
        """What a name evaluates to: the function or class a call reaches, through local aliases."""
        try:
            names = self.script.infer(line, col)
        except Exception as error:
            self._failed(error)
            return UNKNOWN
        callables = [name for name in names if name.type in ("function", "class")]
        if names and len(callables) != len(names):
            return Resolution(None, "heuristic", sorted({name.full_name or name.name for name in names}))
        return _decide(callables)

    def names_a_class(self, line: int, col: int) -> bool:
        """Whether what a name evaluates to may be a class (or Jedi raises): the second asking of an empty call answer is
        taken only for functions (indexer.facts_and_reaches)."""
        try:
            names = self.script.infer(line, col)
        except Exception as error:
            self._failed(error)
            return True
        return any(name.type == "class" for name in names)

    def instance_type(self, line: int, col: int) -> Resolution:
        """The class of the object a name holds, if statically certain."""
        try:
            names = self.script.infer(line, col)
        except Exception as error:
            self._failed(error)
            return UNKNOWN
        classes = [name for name in names if name.type in ("instance", "class")]
        if names and len(classes) != len(names):
            return Resolution(None, "heuristic", sorted({name.full_name or name.name for name in names}))
        if any(name.type != "instance" for name in classes):
            return Resolution(None, "heuristic", sorted({name.full_name for name in classes if name.full_name}))
        return _decide(classes)

    def receiver_types(self, line: int, col: int) -> List[str]:
        """The classes a receiver may hold, as the declared types say (`Optional[Response]` is NoneType and Response).
        Empty when Jedi infers nothing."""
        try:
            names = self.script.infer(line, col)
        except Exception as error:
            self._failed(error)
            return []
        return sorted({name.full_name or name.name for name in names})
