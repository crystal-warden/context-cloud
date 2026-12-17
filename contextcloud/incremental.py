"""Incremental certification.

`store.certify` applies rules over the whole repository to every call Jedi resolved, and the full certification reads
every symbol, edge and flow of the tier each time (`store.certify_full`, kept as it was). This module keeps, per database
connection and tier, the tables those rules read (who binds which name, what is patched, each class's bases and members,
the flows a value passes through) and a record of what each call's answer read, and on the next certification it reads
again only the files that changed, updates the tables from them, and judges again only the calls whose answer read
something that changed. The answers match full certification row for row (`tests/test_incremental_certify.py`).

**What a change is.** A file's facts in the tier's view (its working facts while it has a buffer, else its saved ones)
change when its row in `files` does (a new revision, text or module), which every write of facts makes. The tables are
kept as the sum of what each file gives them (`Agg`), so a changed file takes its old part out and puts its new part in,
and a key whose value is not the same afterwards is a changed key, named by its table's tag (`("pa", "pkg.f")`: what
patches `pkg.f`). A table read by iterating it is a key too (`(tag, ALL)`), which any change to the table changes.

**What an answer read.** Every table the rules read is a `TDict` or a `TSet`, which notes each key looked up into the
current frame; the memoized walks (`_Names.identities`, the method resolution order, `Overrides.runs` ...) note what they
read into a `Node` of their own and hand it to whoever asks, so a call that reuses an answer depends on what the answer
read. A call is judged again when any key it or its nodes read changed, and so is every call of a changed file. A part a
file gives a table that depends on another table (an attribute write is a patch only when its target is a class or a
module; a base is read through the repository's names) carries its node too, and is computed again when it is hit.

**When it certifies everything.** The full certification runs instead (and the tables are rebuilt) when there is no
state for the connection yet (`warm` makes it ahead of the first edit), when the environment, the index's meta, the
interface or the set of workspace modules changed (a module added or removed, a package or the Python version changed),
when many files changed at once, and when a change touches something global: a star import added or removed, a computed
attribute name (`setattr(obj, name, v)`), an attribute written through a class (`Class.m = f`, `setattr(Class, "m", f)`),
an assignment to `__class__`, or a property decorator. The fixed point of `loaded` is kept and walked again when a
changed flow could reach it.
"""
from __future__ import annotations

import gc
import json
import sqlite3
import sys
import time
import weakref
from collections import Counter
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple

from contextcloud import loaded, receiverflow
from contextcloud.classfacts import ROW_KINDS, ClassFacts
from contextcloud.overrides import CLASS_HOLDERS, Overrides
from contextcloud.store import (CALL_ROWS, HEURISTIC, OFFERED, OVERLOAD, PROTOCOL, RESET, RULES, UNKNOWN,
                                _ancestors, _class_write,
                                _ClassFacts, _decorates, _descendants, _Names, _owner, _Rules, _shadowed, _stale,
                                environment_classes,
                                _write_into, stdlib_modules)

ALL = "\x00*"            # the key that stands for a whole table: read by iterating it, changed by any change to it
CAP = 65536              # a node that read more keys than this keeps their tables instead (each table's ALL)
BUCKET = 64              # a node that read more keys than this keeps its symbols by their last part (`_bucketed`)
SFX = "sfx"              # the tag of those keys
FULL_SHARE = 0.25        # more changed files than this share of the view: certify everything


# -------------------------------------------------------------------------------------------------- what was read
_frames: List[Tuple[set, set]] = []      # the keys and nodes read by the answer being computed, innermost last


class Node:
    """The keys a memoized answer read, itself and through the answers it reused. Interned: two answers that read the
    same keys share one."""
    __slots__ = ("keys", "__weakref__")


_pool: "weakref.WeakValueDictionary" = weakref.WeakValueDictionary()


def _note(tag: str, key) -> None:
    if _frames:
        _frames[-1][0].add((tag, key))


def _push() -> None:
    _frames.append((set(), set()))


def _collapse(keys: set) -> set:
    """The tables of a set of keys too large to keep: each table's ALL, and SYM_ALL for the keys named by a symbol."""
    return {SYM_ALL if type(key) is str else (key[0], ALL) for key in keys}


def _bucketed(keys: Iterable) -> set:
    """Each symbol key as the last part of its dotted name (`pkg.C.m` as `("sfx", "m")`): an answer that read the same
    name in thousands of classes keeps one key for it, not one per class. A change to any symbol also changes its last
    part (`State._keys`), so what is judged again is a superset of what the symbol keys would judge."""
    found = {(SFX, _intern(key.rpartition(".")[2])) if type(key) is str else key for key in keys}
    if len(found) > BUCKET:
        # what remains is keys of the other tables (a class, a module): a table read this widely stands for itself
        tags = Counter(key[0] for key in found if type(key) is tuple and key[1] != ALL and key[0] != SFX)
        wide = {tag for tag, count in tags.items() if count > BUCKET // 2}
        if wide:
            found = {(key[0], ALL) if type(key) is tuple and key[0] in wide else key for key in found}
    return found


def _keys_of(direct: set, refs: set) -> frozenset:
    if len(direct) > CAP:
        direct = _collapse(direct)
    keys = _interned(direct)
    for node in refs:
        keys |= node.keys
    if len(keys) > BUCKET:
        keys = frozenset(_bucketed(keys))
    if len(keys) > CAP:
        keys = frozenset(_collapse(set(keys)))
    return keys


def _pop_node() -> Node:
    direct, refs = _frames.pop()
    keys = _keys_of(direct, refs)
    node = _pool.get(keys)
    if node is None:
        node = Node()
        node.keys = keys
        _pool[keys] = node
    if _frames:
        _frames[-1][1].add(node)
    return node


def tracked_memo(self, kind: str, key, compute: Callable, store: bool = True):
    """`_memo` for the live tables: the answer with the node of what it read, which a caller that reuses it is given. An
    answer is kept across certifications until a key it read changes (`State._invalidate`)."""
    cache = self._caches.get(kind)
    if cache is None:
        cache = self._caches[kind] = {}
    hit = cache.get(key)
    if hit is not None:
        if _frames:
            _frames[-1][1].add(hit[1])
        return hit[0]
    _push()
    try:
        value = compute()
    finally:
        node = _pop_node()
    if store:
        cache[key] = (value, node)
        self._state._entry(node, cache, key)
    return value


def _quietly(compute: Callable):
    """`compute`'s answer without noting what it read (the caller notes a summary key instead): with no frame open the
    tables note nothing, and a memoized answer computed on the way still records its own node."""
    saved = _frames[:]
    del _frames[:]
    try:
        return compute()
    finally:
        _frames[:] = saved


_intern = sys.intern
SYM_ALL = ("sym", ALL)


def _symbol_key(key):
    """The key a lookup in a table named by symbols notes: the symbol itself, shared by every such table (a change to
    `pkg.f` in any of them is a change to `pkg.f`; interned when a record is made, so records share one string). A pair
    (`(scope, name)`, `(class, attribute)`) is the dotted name it stands for."""
    kind = type(key)
    if kind is str:
        return key
    if kind is tuple and len(key) == 2 and type(key[0]) is str and type(key[1]) is str:
        return key[0] + "." + key[1]
    return None if key is None else ("sym", key)


def _interned(keys: set) -> frozenset:
    return frozenset([_intern(key) if type(key) is str else key for key in keys])


class TDict(dict):
    """A table the rules read, noting each key looked up (`(tag, key)`, or the symbol for a table named by symbols) and
    a whole read as (`tag`, ALL). The engine writes it with dict's own methods, which note nothing."""
    __slots__ = ("tag", "sym")

    def __init__(self, tag: str, sym: bool = True) -> None:
        super().__init__()
        self.tag, self.sym = tag, sym

    def _one(self, key) -> None:
        read = _frames[-1][0]
        if (self.tag, ALL) in read:
            return      # the whole table was read by this answer: a change to any key of it changes (tag, ALL)
        noted = _symbol_key(key) if self.sym else (self.tag, key)
        if noted is not None:
            read.add(noted)

    def __contains__(self, key) -> bool:
        if _frames:
            self._one(key)
        return dict.__contains__(self, key)

    def __getitem__(self, key):
        if _frames:
            self._one(key)
        return dict.__getitem__(self, key)

    def get(self, key, default=None):
        if _frames:
            self._one(key)
        return dict.get(self, key, default)

    def _whole(self) -> None:
        if _frames:
            _frames[-1][0].add((self.tag, ALL))

    def __iter__(self):
        self._whole()
        return dict.__iter__(self)

    def __len__(self) -> int:
        self._whole()
        return dict.__len__(self)

    def keys(self):
        self._whole()
        return dict.keys(self)

    def values(self):
        self._whole()
        return dict.values(self)

    def items(self):
        self._whole()
        return dict.items(self)


class TSet(set):
    """A set the rules read: a membership test notes the item (as `TDict` does), anything that reads the whole set
    (`tag`, ALL), including set operations with this set on either side."""
    __slots__ = ("tag", "sym")

    def __init__(self, tag: str, sym: bool = True) -> None:
        super().__init__()
        self.tag, self.sym = tag, sym

    def __contains__(self, item) -> bool:
        if _frames:
            read = _frames[-1][0]
            if (self.tag, ALL) not in read:
                noted = _symbol_key(item) if self.sym else (self.tag, item)
                if noted is not None:
                    read.add(noted)
        return set.__contains__(self, item)

    def _whole(self) -> None:
        if _frames:
            _frames[-1][0].add((self.tag, ALL))

    def __iter__(self):
        self._whole()
        return set.__iter__(self)

    def __len__(self) -> int:
        self._whole()
        return set.__len__(self)


def _whole_op(name: str):
    plain = getattr(set, name)

    def op(self, *args):
        self._whole()
        return plain(set(set.__iter__(self)), *args)
    op.__name__ = name
    return op


for _name in ("__and__", "__rand__", "__or__", "__ror__", "__sub__", "__rsub__", "__xor__", "__rxor__", "__le__",
              "__lt__", "__ge__", "__gt__", "union", "intersection", "difference", "symmetric_difference", "issubset",
              "issuperset", "isdisjoint", "copy"):
    setattr(TSet, _name, _whole_op(_name))


class MembersDict(TDict):
    """`State.members`: a class's `MemberSet`, or nothing for a class that binds no name. A hit notes no key of its own,
    because the set notes each name asked of it (`pkg.C.m`) and anything that reads it whole; only a class that has no
    set notes it, so that giving it its first name changes the answer. (Every class's whole key, as every other table
    notes, put one key per class below an answer that asked about a name in each.)"""
    __slots__ = ()

    def get(self, key, default=None):
        found = dict.get(self, key)
        if found is None:
            if _frames:
                self._one(key)
            return default
        return found


class MemberSet(frozenset):
    """The names a class binds itself (`Overrides.members`): a test of one name notes the dotted name (`pkg.C.m`), so a
    method added to a class changes only the answers that asked about that name."""
    __slots__ = ("owner",)

    def __new__(cls, owner: str, names: Iterable[str]):
        made = frozenset.__new__(cls, names)
        made.owner = owner
        return made

    def __contains__(self, name) -> bool:
        if _frames and type(name) is str:
            _frames[-1][0].add(self.owner + "." + name)
        return frozenset.__contains__(self, name)

    def __iter__(self):
        _note("m", ALL)
        return frozenset.__iter__(self)

    def __len__(self) -> int:
        _note("m", ALL)
        return frozenset.__len__(self)


class Record:
    """What one call's judgment read: the keys it read itself and the nodes of the answers it reused."""
    __slots__ = ("rowid", "file", "direct", "refs")

    def __init__(self, rowid: int, file: str, direct: tuple, refs: tuple) -> None:
        self.rowid, self.file, self.direct, self.refs = rowid, file, direct, refs


def _madd(index: dict, key, value) -> bool:
    """Add `value` under `key` of an index that holds one value bare and several in a set (no value is a set): most keys
    of the indexes here are read by one record or node. True when the key is new."""
    held = index.get(key, _MISSING)
    if held is _MISSING:
        index[key] = value
        return True
    if type(held) is set:
        held.add(value)
    elif held is not value:
        index[key] = {held, value}
    return False


def _mdiscard(index: dict, key, value) -> bool:
    """Take `value` out from under `key` (`_madd`). True when the key holds nothing more."""
    held = index.get(key, _MISSING)
    if held is _MISSING:
        return False
    if type(held) is set:
        held.discard(value)
        if len(held) == 1:
            index[key] = next(iter(held))
        return False
    if held is value:
        del index[key]
        return True
    return False


def _mvalues(index: dict, key):
    held = index.get(key, _MISSING)
    if held is _MISSING:
        return ()
    return held if type(held) is set else (held,)


def _put(table, key, value) -> bool:
    """Set `key` of a table without noting a read; `value` None removes it. Whether the table changed."""
    if isinstance(table, set):
        had = set.__contains__(table, key)
        if value is None:
            if had:
                set.discard(table, key)
            return had
        if not had:
            set.add(table, key)
        return not had
    old = dict.get(table, key, _MISSING)
    if value is None:
        if old is _MISSING:
            return False
        dict.__delitem__(table, key)
        return True
    if old is not _MISSING and old == value:
        return False
    dict.__setitem__(table, key, value)
    return True


_MISSING = object()


class _One:
    """The part of the one file that gives a key its value (most keys have one)."""
    __slots__ = ("file", "part")

    def __init__(self, file: str, part) -> None:
        self.file, self.part = file, part


class Agg:
    """A table whose value at a key combines the parts files give it (`combine` of the parts, or None when the key has no
    value). `put` replaces one file's parts and says which keys' values changed."""

    def __init__(self, table, combine: Callable) -> None:
        self.table, self.combine = table, combine
        self.parts: Dict = {}        # key -> _One, or {file: part} when several files give it a part
        self.of_file: Dict = {}      # file -> {key: part}
        self.pending: Optional[set] = None   # while every file is put at once: the keys to combine when they all are

    def _set(self, key, file: str, now) -> None:
        held = self.parts.get(key)
        if now is _MISSING:
            if type(held) is dict:
                held.pop(file, None)
                if len(held) == 1:
                    (other, part), = held.items()
                    self.parts[key] = _One(other, part)
            elif held is not None and held.file == file:
                del self.parts[key]
        elif held is None:
            self.parts[key] = _One(file, now)
        elif type(held) is dict:
            held[file] = now
        elif held.file == file:
            held.part = now
        else:
            self.parts[key] = {held.file: held.part, file: now}

    def _value(self, key):
        held = self.parts.get(key)
        if held is None:
            return None
        return self.combine(list(held.values()) if type(held) is dict else [held.part])

    def put(self, file: str, new: dict, changed: set) -> None:
        old = self.of_file.pop(file, None) or {}
        if new:
            self.of_file[file] = new
        for key in (old.keys() | new.keys()) if old else new.keys():
            was, now = old.get(key, _MISSING), new.get(key, _MISSING)
            if was is not _MISSING and now is not _MISSING and was == now:
                continue
            self._set(key, file, now)
            if self.pending is not None:
                self.pending.add(key)
                continue
            if _put(self.table, key, self._value(key)):
                changed.add(key)

    def settle(self, changed: set) -> None:
        """Combine the keys put while every file was being put (a full certification), each once."""
        pending, self.pending = self.pending, None
        for key in pending or ():
            if _put(self.table, key, self._value(key)):
                changed.add(key)


def _sum(parts: list):
    return sum(parts)


def _present(parts: list):
    return True if sum(parts) > 0 else None


def _union(parts: list):
    return frozenset().union(*parts)


def _ordered(parts: list):
    """The items of every part in the order full certification reads them (`(rank, rowid)`)."""
    if len(parts) == 1:
        return [item for _order, item in parts[0]]
    return [item for _order, item in sorted((entry for part in parts for entry in part), key=lambda e: e[0])]


def _first(parts: list):
    return min((entry for part in parts for entry in part), key=lambda e: e[0])[1]


def _sorted_sites(parts: list):
    return sorted(site for part in parts for site in part)


def _declared(parts: list):
    listed: set = set()
    more = False
    for names, opened in parts:
        listed |= names
        more = more or opened
    return (frozenset(listed), more)


def _union_list(parts: list):
    return sorted(frozenset().union(*parts))


# ------------------------------------------------------------------------------------------- the live rule objects
class LiveNames(_Names):
    """`_Names` over the engine's tables, whose answers record what they read."""
    _memo = tracked_memo

    def __init__(self, state: "State") -> None:   # noqa: the tables are the state's, not read from the database
        self.modules, self.classes = state.modules, state.classes
        self.defs, self.imports, self.stars = state.defs, state.imports, state.stars
        self.declared, self.at_module = state.declared, state.at_module
        self._caches = {}


class _ReadThrough:
    """`Overrides.read_through` asked one key at a time: the first `Name.attribute` read (in the order full certification
    reads them) whose `Name` is a class of that short name at or below the class asked about."""

    def __init__(self, overrides: "LiveOverrides", reads: TDict, short: TDict) -> None:
        self.overrides, self.reads, self.short = overrides, reads, short

    def get(self, key, default=None):
        found = self.overrides._memo("read_through", key, lambda: self._first(*key))
        return default if found is None else found

    def _first(self, cls: str, name: str) -> Optional[str]:
        for holder, site in self.reads.get(name, ()):
            for c in self.short.get(holder, ()):
                if c == cls or cls in self.overrides.ancestors(c):
                    return site
        return None


class LiveOverrides(Overrides):
    """`Overrides` over the engine's tables (overrides.py), whose answers record what they read."""
    _memo = tracked_memo

    def __init__(self, state: "State") -> None:   # noqa: the tables are kept by the state
        self.classes, self.opaque, self.hidden = state.classes, state.opaque, state.hidden
        self.members, self.any_member = state.members, state.any_member
        self.decorators, self.aliases = state.decorators, state.aliases
        self.class_writes = sorted(state.class_writes)
        self.bases, self._children = state.bases, state.class_children
        self.read_through = _ReadThrough(self, state.class_reads, state.short)
        self.read_by_holder = state.read_by_holder
        self._reclassed_table = state.reclassed
        # how classes are made (classfacts.py): a change to any such row certifies everything, so they are not tracked
        self.facts = ClassFacts(list(state.class_fact_rows))
        self.reader, self.module_of, self.env = state.reader, state.module_of, state.envclasses
        self._caches = {}

    def hidden_below(self, name: str, owner: str) -> Optional[str]:
        """Read with every class whose bases are not all known, so it notes one key for them all, ("hid", ALL), which
        the engine changes when any class in their orders changes (`State._hidden_changed`)."""
        cache = self._caches.setdefault("hidden", {})
        key = (name, owner)
        if key not in cache:
            cache[key] = _quietly(lambda: self._hidden_binder(name, owner))
        _note("hid", ALL)
        return cache[key]

    def reclassed(self) -> Dict[str, str]:
        return self._reclassed_table

    def _hidden_binder(self, name: str, owner: str) -> Optional[str]:
        """`Overrides._hidden_binder` over the tables read directly: what it reads is summarized by ("hid", ALL)."""
        classes, members, any_member = self.classes, self.members, self.any_member
        for c in sorted(set.__iter__(self.hidden)):
            binders = [b for b in (self.mro(c) or [c]) if set.__contains__(classes, b) and b != owner and (
                frozenset.__contains__(dict.get(members, b, frozenset()), name) or set.__contains__(any_member, b))]
            if binders:
                return c if binders[0] == c else f"{c} (through {binders[0]})"
        return None


class LiveOverridden:
    """`overridden` asked one target at a time: the classes at or below the target's class that bind its name. The full
    certification makes the whole table from every class's ancestors; this is the same question asked the other way."""

    def __init__(self, rules: "LiveRules") -> None:
        self.rules = rules

    def _list(self, target: str) -> list:
        return self.rules._memo("overridden", target, lambda: self._binders(target))

    def _binders(self, target: str) -> list:
        owner, _, short = target.rpartition(".") if target else ("", "", "")
        if not owner:
            return []
        rules = self.rules
        return [f"{c}.{short}" for c in rules.descendants(owner) if c in rules.classes
                and short in rules.own_methods.get(c, ())]

    def __contains__(self, target) -> bool:
        return bool(self._list(target)) if target else False

    def __getitem__(self, target):
        found = self._list(target)
        if not found:
            raise KeyError(target)
        return found


class LiveRules(_Rules):
    _memo = tracked_memo

    def ancestors(self, cls):
        return self._memo("ancestors", cls, lambda: _ancestors(self.parents, cls))

    def descendants(self, cls):
        return self._memo("descendants", cls, lambda: _descendants(self.children, cls))


# -------------------------------------------------------------------------------------------------------- reading
class Facts:
    """One file's rows in the tier's view, as certification reads them, each with the order full certification reads it
    in (`(rank, rowid)`: a working row before a saved one, then by rowid)."""
    __slots__ = ("file", "tier", "symbols", "edges", "calls_any", "calls_judged", "flows")

    def __init__(self, file: str, tier: str) -> None:
        self.file, self.tier = file, tier
        self.symbols: list = []         # (order, symbol, kind, line, col)
        self.edges: list = []           # (order, kind, line, col, subject, name, binding, target, resolution, raw_target,
        #                                  raw_resolution)
        self.calls_any: set = set()     # (line, col) of every call
        self.calls_judged: set = set()  # (line, col) of the calls of the tier being certified that Jedi resolved
        self.flows: list = []           # (order, line, col, holder_kind, holder, source_kind, source)


def _chunks(items: list, size: int = 800):
    for at in range(0, len(items), size):
        yield items[at:at + size]


def _modules(db: sqlite3.Connection, view: str) -> Tuple[set, dict]:
    """The workspace's modules and the module of each file, as certification reads them (`store.certify_full`)."""
    modules = {row[0] for row in db.execute(
        "SELECT module FROM files WHERE tier = 'saved' UNION SELECT module FROM files WHERE tier = ?", (view,))}
    module_of = dict(db.execute("SELECT file, module FROM files WHERE tier = 'saved'"))
    module_of.update(db.execute("SELECT file, module FROM files WHERE tier = ?", (view,)))
    return modules, module_of


def _env_fingerprint(db: sqlite3.Connection, view: str) -> tuple:
    """What certification reads besides the facts of the view: the workspace's modules and the module of each file, the
    environment, the index's meta and the interface. When any of it changes, everything is certified again."""
    modules, module_of = _modules(db, view)
    return (frozenset(modules), tuple(sorted(module_of.items())),
            tuple(db.execute("SELECT * FROM environment ORDER BY dist").fetchall()),
            tuple(db.execute("SELECT key, value FROM meta WHERE key IN ('environment', 'python_version', 'plugins')"
                             " ORDER BY key").fetchall()),
            tuple(db.execute("SELECT unit, dist, version, hash, source, symbols FROM interface_keys ORDER BY unit")
                  .fetchall()))


# ---------------------------------------------------------------------------------------------------------- state
class State:
    """What one tier's certification of one connection keeps between runs."""

    def __init__(self, db: sqlite3.Connection, tier: str) -> None:
        self.db, self.tier = db, tier
        self.view = "working" if tier == "working" else "saved"
        self.ready = False
        self.stored = False                 # made by `read_stored`: the answers on the edges are the last certification's
        self.pending: Set[str] = set()      # files another certification changed (the saved tier's, for the working view)
        self.runs = {"full": 0, "incremental": 0, "files": 0, "judged": 0}
        self.last: dict = {}
        # the files whose edges the certifications since `take_changed` wrote (the edit log compares those files' certainty
        # and no other's, events.recertified); None after a full certification, which writes every file's
        self.changed_files: Optional[Set[str]] = set()

    # ---------------------------------------------------------------------------------------------- the tables
    def _empty(self) -> None:
        self.symbol_count: dict = {}
        self.nonparam: dict = {}
        self.overloads: dict = {}
        self.classes, self.methods, self.parameters = TSet("cls"), TSet("met"), TSet("prm")
        self.first_parameter = TDict("fp")
        # the properties, the star imports and the writes by a computed name: any change to them certifies everything
        # (`_Global`), so a lookup in them is not recorded
        self.static, self.cached = TSet("st"), set()
        self.decorated = TDict("dec")
        self.parents = TDict("par", sym=False)
        self.imports, self.stars, self.declared = TDict("ni"), {}, TDict("ndl", sym=False)
        self.return_flows, self.value_flows = TDict("rf"), TDict("vf")
        self.passes, self.returned = TSet("pas"), TDict("ret")
        self.return_shapes = TDict("rsh")
        self.class_reads, self.read_by_holder = TDict("rba", sym=False), TDict("rbh", sym=False)
        self.loaded_sites = TDict("ls", sym=False)
        self.loaded_of: Dict[str, list] = {}
        self.by_source: dict = {}
        self.seeds: dict = {}
        self.defs, self.multiply_defined, self.symbol_names = TDict("nd"), TSet("md"), TSet("sn")
        self.children, self.protocols = TDict("chi", sym=False), TSet("pro")
        self.at_module = TDict("nam", sym=False)
        self._at_module_count: Dict[str, Counter] = {}
        self.short = TDict("sh", sym=False)
        self.patched, self.patched_any, self.instance_writes = TDict("pa"), {}, TDict("iw")
        self.class_write_set: dict = {}
        self.class_fact_rows: dict = {}
        self.aliases, self.decorators = TDict("oal"), TDict("odc")
        self.base_rows: dict = {}
        self.bases, self.hidden, self.opaque = TDict("ob", sym=False), TSet("oh"), TSet("oo")
        self.members, self.any_member, self.class_children = MembersDict("om", sym=False), TSet("oa", sym=False), TDict("oc", sym=False)
        self.reclassed = TDict("rcl", sym=False)
        self.class_writes: Set[tuple] = set()
        self._hidden_closure: Set[str] = set()
        self.marked: dict = {}
        self.l3_inputs: Dict[str, dict] = {}       # file -> the rows its dependent parts are made from
        self.l3_nodes: Dict[str, Dict[str, Node]] = {}
        self.aggs = {
            "symbol_count": Agg(self.symbol_count, _sum),
            "nonparam": Agg(self.nonparam, _present),
            "class": Agg(self.classes, _present), "method": Agg(self.methods, _present),
            "parameter": Agg(self.parameters, _present),
            "first_parameter": Agg(self.first_parameter, _first),
            "overloads": Agg(self.overloads, _sum),
            "static": Agg(self.static, _present), "cached": Agg(self.cached, _present),
            "decorated": Agg(self.decorated, _ordered),
            "parents": Agg(self.parents, _union),
            "imports": Agg(self.imports, _union), "stars": Agg(self.stars, _ordered),
            "declared": Agg(self.declared, _declared),
            "return_flows": Agg(self.return_flows, _ordered), "value_flows": Agg(self.value_flows, _ordered),
            "passes": Agg(self.passes, _present), "returned": Agg(self.returned, _ordered),
            "return_shapes": Agg(self.return_shapes, _ordered),
            "class_reads": Agg(self.class_reads, _ordered), "read_by_holder": Agg(self.read_by_holder, _first),
            "patched": Agg(self.patched, _sorted_sites), "patched_any": Agg(self.patched_any, _sorted_sites),
            "instance_writes": Agg(self.instance_writes, _union),
            "class_writes": Agg(self.class_write_set, _present),
            "class_fact_rows": Agg(self.class_fact_rows, _present),
            "aliases": Agg(self.aliases, _union), "decorators": Agg(self.decorators, _ordered),
            "base_rows": Agg(self.base_rows, _union),
            "hidden": Agg(self.hidden, _present), "opaque": Agg(self.opaque, _present),
            "by_source": Agg(self.by_source, _ordered), "seeds": Agg(self.seeds, _ordered),
        }
        self.tags = {"class": "cls", "method": "met", "parameter": "prm", "first_parameter": "fp", "static": "st",
                     "cached": "cac", "decorated": "dec", "parents": "par", "imports": "ni", "stars": "ns",
                     "declared": "ndl", "return_flows": "rf", "value_flows": "vf", "passes": "pas", "returned": "ret",
                     "return_shapes": "rsh", "class_reads": "rba", "read_by_holder": "rbh", "patched": "pa", "patched_any": "pany",
                     "instance_writes": "iw", "aliases": "oal", "decorators": "odc", "hidden": "oh", "opaque": "oo"}
        # the calls judged, by what they read
        self.record_of: Dict[int, "Record"] = {}      # rowid -> what its judgment read
        self.key_groups: Dict[object, object] = {}    # key -> the records that read it themselves (`_madd`)
        self.node_groups: Dict[Node, object] = {}     # node -> the records that reused its answer
        self.entries: Dict[Node, list] = {}           # node -> the memoized answers it is the record of
        self.key_nodes: Dict[object, Set[Node]] = {}  # key -> the nodes kept (by an answer, a record, a file) that read it
        self.node_refs: Dict[Node, int] = {}
        self.judged_of: Dict[str, Set[int]] = {}      # file -> rowids judged
        self.codes: Dict[int, tuple] = {}             # rowid -> (rule, shadowed, stale) for an edge a rule changed
        self.codes_of: Dict[str, Set[int]] = {}
        self.counts: Counter = Counter()
        self.signatures: dict = {}
        self.fingerprint: tuple = ()
        self._parents_seen: dict = {}
        self._nonparam_by_owner: Dict[str, Counter] = {}
        self._patched_by_owner: Dict[str, Counter] = {}

    # ------------------------------------------------------------------------------------------------- observing
    def _signatures(self, db: sqlite3.Connection) -> Dict[str, tuple]:
        """Each file of the view with the row of `files` it is read through."""
        found: Dict[str, tuple] = {}
        for file, tier, revision, sha256, module, errors, failures in db.execute(
                "SELECT file, tier, revision, sha256, module, error_nodes, resolver_errors FROM files"):
            if tier == self.view or (tier == "saved" and file not in found):
                found[file] = (tier, revision, sha256, module, errors, failures)
        return found

    # ----------------------------------------------------------------------------------------------------- a run
    def certify(self, db: sqlite3.Connection, full: bool = False) -> dict:
        # The tables are millions of small objects that live as long as the connection: the cyclic collector's passes
        # over them while a certification allocates more cost more than the certification (2.6 times, 1,770 files), and
        # nothing made here is a cycle to collect, so it is paused for the run.
        paused = gc.isenabled()
        gc.disable()
        try:
            changes = self._certify(db, full)
        finally:
            if paused:
                gc.enable()
        from contextcloud import unwrap
        unwrap.apply(db, self.tier)
        from contextcloud import getmodel
        getmodel.apply(db, self.tier)
        from contextcloud import urlconf
        urlconf.apply(db, self.tier)
        from contextcloud import runtimeentries
        runtimeentries.apply(db, self.tier)
        from contextcloud import djangoregistered
        djangoregistered.apply(db, self.tier)
        from contextcloud import abstractrelations, adminsite, viewrequest
        adminsite.apply(db, self.tier)
        viewrequest.apply(db, self.tier)
        abstractrelations.apply(db, self.tier)
        from contextcloud import attributewrites
        attributewrites.apply(db, self.tier)
        return changes

    def _certify(self, db: sqlite3.Connection, full: bool) -> dict:
        with db:
            fingerprint = _env_fingerprint(db, self.view)
            signatures = self._signatures(db)
            dirty = None
            why = "asked" if full else None
            if not why and not self.ready:
                why = "first"
            if not why and fingerprint != self.fingerprint:
                why = "environment, interface or modules changed"
            if not why:
                dirty = {f for f in signatures.keys() | self.signatures.keys()
                         if signatures.get(f) != self.signatures.get(f)} | self.pending
                if len(dirty) > max(8, FULL_SHARE * len(signatures)):
                    why = f"{len(dirty)} files changed"
            if why is None:
                try:
                    changes = self._incremental(db, sorted(dirty), signatures)
                except _Global as reason:
                    why = str(reason)
            if why is not None:
                changes = self._full(db, signatures, why)
            self.fingerprint, self.signatures, self.pending = fingerprint, signatures, set()
            return changes

    # ------------------------------------------------------------------------------------------- the full path
    def _globals(self, db: sqlite3.Connection) -> None:
        """What every rule reads that is not a file's: kept as they are until the next full certification (a change to
        any of them is a change of `_env_fingerprint`)."""
        self.modules, self.module_of = _modules(db, self.view)
        self.outside_tops = {"builtins"} | stdlib_modules(db)
        for (tops,) in db.execute("SELECT tops FROM environment"):
            self.outside_tops |= set(json.loads(tops))
        self.envclasses = environment_classes(db, self.modules)
        self.returns = dict(db.execute("SELECT symbol, returns FROM interface WHERE returns IS NOT NULL"))
        self.interface_protocols = {row[0] for row in db.execute(
            "SELECT DISTINCT symbol FROM interface WHERE protocol = 1")}

    def _full(self, db: sqlite3.Connection, signatures: dict, why: str) -> dict:
        clock = [time.perf_counter()]
        timings: Dict[str, float] = {}

        def lap(name: str) -> None:
            now = time.perf_counter()
            timings[name] = round((now - clock[0]) * 1000, 1)
            clock[0] = now
        noticed = self._snapshot(db) if self.tier == "saved" else None
        picks, facts = self._build_tables(db, signatures, lap)
        rows = db.execute(CALL_ROWS + " WHERE tier = ? AND kind = 'calls' AND raw_resolution = 'semantic'",
                          (self.tier,)).fetchall()
        self.rules.callee_flows = self._callee_flows(facts.values())
        del facts
        judged = self._judge(rows)
        self.rules.callee_flows = {}
        lap("judge")
        db.execute(RESET + " WHERE tier = ?", (self.tier,))
        self._write_judged(db, judged)
        shadowed = _shadowed(db, self.tier, self.view, self.modules)
        stale = _stale(db, self.tier)
        self.codes, self.codes_of, self.counts = {}, {}, Counter()
        self._recode(db, {row[0]: row[6] for row in rows}, judged, shadowed, stale)
        if noticed is not None:
            self._notify(db, noticed)
        lap("write")
        self.ready = True
        self.changed_files = None
        self.runs["full"] += 1
        self.last = {"mode": "full", "why": why, "files": len(picks), "judged": len(rows), "ms": timings}
        return self._totals()

    def _build_tables(self, db: sqlite3.Connection, signatures: dict, lap: Callable) -> Tuple[dict, Dict[str, Facts]]:
        """Every table the rules and the witnesses read, made from the index's rows and nothing written back. The full
        certification judges and writes after it, and `read_stored` stops here."""
        self._empty()
        self.ready = False
        self._globals(db)
        for symbol in self.interface_protocols:
            set.add(self.protocols, symbol)
        picks = {file: sig[0] for file, sig in signatures.items()}
        facts = self._read(db, picks, everything=True)
        lap("read")
        changed: Dict[str, set] = {}
        self._take_files(db, facts, picks, changed, full=True)
        self._derive(changed)
        lap("tables")
        self._make_live()
        self._dependent_parts(set(facts), changed)
        lap("dependent_parts")
        self._class_tables(changed)
        self._summaries(changed)
        lap("class_tables")
        return picks, facts

    def read_stored(self, db: sqlite3.Connection) -> None:
        """Make the tables the rules read for a connection that may not write, and judge and write nothing: the edges'
        answers are those the last certification stored (`holds_stored` says whether they are still current). A witness
        for one call reads only these tables, so the certification of every other call is skipped."""
        paused = gc.isenabled()
        gc.disable()
        try:
            self._build_tables(db, self._signatures(db), lambda name: None)
        finally:
            if paused:
                gc.enable()
        self.ready = True
        self.stored = True

    def _snapshot(self, db: sqlite3.Connection) -> dict:
        return {row[0]: row[1:] for row in db.execute(
            "SELECT rowid, file, target, resolution FROM edges WHERE tier = 'saved'"
            " AND kind IN ('decorated_by', 'writes_attribute', 'inherits')")}

    def _notify(self, db: sqlite3.Connection, before: dict) -> None:
        """The working view reads the saved tier's certified bases, decorators and writes; the files a full certification
        of the saved tier changed them in are read again there."""
        after = self._snapshot(db)
        moved = {row[0] for rowid, row in after.items() if before.get(rowid) != row}
        working = _states.get((id(db), "working"))
        if working is not None and working.db is db and moved:
            working.pending |= moved

    # ------------------------------------------------------------------------------------ the incremental path
    def _incremental(self, db: sqlite3.Connection, dirty: List[str], signatures: dict) -> dict:
        clock = [time.perf_counter()]
        timings: Dict[str, float] = {}

        def lap(name: str) -> None:
            now = time.perf_counter()
            timings[name] = round((now - clock[0]) * 1000, 1)
            clock[0] = now
        picks = {file: signatures[file][0] for file in dirty if file in signatures}
        facts = self._read(db, picks)
        lap('read')
        changed: Dict[str, set] = {}
        self._take_files(db, facts, {file: picks.get(file) for file in dirty}, changed)
        self._derive(changed)
        lap('tables')
        early = self._keys(changed)
        touched = self._invalidate(early)
        # the files whose dependent parts read a changed key, beside the changed files themselves
        hit = {file for file, nodes in self.l3_nodes.items() if file not in picks and any(
            node in touched for node in nodes.values())}
        self._dependent_parts(set(picks) | hit, changed, gone=[file for file in dirty if file not in signatures])
        lap('dependent_parts')
        self._class_tables(changed)
        later = self._keys(changed)
        touched |= self._invalidate(later - early)
        self._summaries(changed)
        keys = self._keys(changed)
        touched |= self._invalidate(keys - later)
        lap('class_tables')
        # The calls to judge again: every call of a changed file, and every call whose answer read a changed key. The
        # changed files' rows were written again, so what was kept of them goes first (a rowid may have been reused).
        for file in dirty:
            for rowid in list(self.judged_of.pop(file, ())):
                self._unrecord(rowid)
            for rowid in list(self.codes_of.get(file, ())):
                self._uncode(rowid)
        again: Set[int] = set()
        for key in keys:
            again.update(record.rowid for record in _mvalues(self.key_groups, key))
        for node in touched:
            again.update(record.rowid for record in _mvalues(self.node_groups, node))
        lap("find")
        own = sorted(file for file in picks if picks[file] == self.tier)
        rows = []
        for part in _chunks(own):
            rows += db.execute(CALL_ROWS + f" WHERE tier = ? AND kind = 'calls' AND raw_resolution = 'semantic' AND file IN"
                               f" ({','.join('?' * len(part))})", (self.tier, *part)).fetchall()
        for part in _chunks(sorted(again)):
            rows += db.execute(CALL_ROWS + f" WHERE tier = ? AND rowid IN ({','.join('?' * len(part))})",
                               (self.tier, *part)).fetchall()
        files = {row[6] for row in rows}
        self.rules.callee_flows = self._callee_flows(
            [facts[f] for f in files if f in facts]
            + list(self._read(db, {f: signatures[f][0] for f in files if f not in facts}, only_callees=True).values()))
        judged = self._judge(rows)
        self.rules.callee_flows = {}
        lap('judge')
        # what certification writes, for these edges only: reset, the rules' downgrades, then shadowed and stale
        rowids = {row[0] for row in rows}
        for part in _chunks(own):
            rowids |= {r[0] for r in db.execute(f"SELECT rowid FROM edges WHERE tier = ? AND file IN"
                                                f" ({','.join('?' * len(part))})", (self.tier, *part))}
        for rowid in rowids:
            self._uncode(rowid)
        db.execute("CREATE TEMP TABLE IF NOT EXISTS cc_rows (r INTEGER PRIMARY KEY)")
        db.execute("DELETE FROM temp.cc_rows")
        db.executemany("INSERT INTO temp.cc_rows VALUES (?)", [(r,) for r in rowids])
        within = " AND rowid IN (SELECT r FROM temp.cc_rows)"
        db.execute(RESET + " WHERE tier = ?" + within, (self.tier,))
        self._write_judged(db, judged)
        shadowed = _shadowed(db, self.tier, self.view, self.modules, within)
        stale = _stale(db, self.tier, within)
        self._recode(db, {row[0]: row[6] for row in rows}, judged, shadowed, stale)
        lap('write')
        if self.changed_files is not None:
            self.changed_files |= files | set(own)
        self.runs["incremental"] += 1
        self.runs["files"] += len(dirty)
        self.runs["judged"] += len(rows)
        self.last = {"mode": "incremental", "files": len(dirty), "dependent_files": len(hit), "judged": len(rows),
                     "keys": len(keys), "ms": timings}
        return self._totals()

    # ---------------------------------------------------------------------------------------------- reading rows
    def _read(self, db: sqlite3.Connection, picks: Dict[str, str], everything: bool = False,
              only_callees: bool = False) -> Dict[str, Facts]:
        facts = {file: Facts(file, tier) for file, tier in picks.items()}
        by_tier: Dict[str, List[str]] = {}
        for file, tier in picks.items():
            by_tier.setdefault(tier, []).append(file)
        # the order full certification reads rows in: a working row before a saved one, then by rowid, as one number
        rank = {"working": 0, "saved": 1 << 48} if self.view == "working" else {"saved": 0}
        for tier, files in by_tier.items():
            r = rank[tier]
            wanted = None if everything else files
            for where, params in self._where(tier, wanted):
                if not only_callees:
                    for rowid, file, symbol, kind, line, col in db.execute(
                            "SELECT rowid, file, symbol, symbol_kind, line, col FROM symbols" + where, params):
                        fx = facts.get(file)
                        if fx is not None and fx.tier == tier:
                            fx.symbols.append((r | rowid, symbol, kind, line, col))
                    for row in db.execute(
                            "SELECT rowid, file, kind, line, col, subject, name, binding, target, resolution, raw_target,"
                            " raw_resolution FROM edges" + where + " AND kind IN ('decorated_by', 'writes_attribute',"
                            " 'inherits')", params):
                        fx = facts.get(row[1])
                        if fx is not None and fx.tier == tier:
                            fx.edges.append((r | row[0],) + row[2:])
                    for file, line, col, raw in db.execute(
                            "SELECT file, line, col, raw_resolution FROM edges" + where + " AND kind = 'calls'", params):
                        fx = facts.get(file)
                        if fx is not None and fx.tier == tier:
                            fx.calls_any.add((line, col))
                            if tier == self.tier and raw == "semantic":
                                fx.calls_judged.add((line, col))
                flows = "SELECT rowid, file, line, col, holder_kind, holder, source_kind, source FROM flows" + where + (
                    " AND holder_kind = 'callee'" if only_callees else "")
                for rowid, file, line, col, hk, holder, sk, source in db.execute(flows, params):
                    fx = facts.get(file)
                    if fx is not None and fx.tier == tier:
                        fx.flows.append((r | rowid, line, col, hk, holder, sk, source))
        return facts

    @staticmethod
    def _where(tier: str, files: Optional[List[str]]):
        if files is None:
            yield " WHERE tier = ?", (tier,)
            return
        for part in _chunks(sorted(files)):
            yield f" WHERE tier = ? AND file IN ({','.join('?' * len(part))})", (tier, *part)

    # ------------------------------------------------------------------------------- the files' own parts (level 1)
    def _take_files(self, db: sqlite3.Connection, facts: Dict[str, Facts], picks: Dict[str, Optional[str]],
                    changed: Dict[str, set], full: bool = False) -> None:
        """Each changed file's parts of the tables that depend on nothing but its rows; a file gone gives none."""
        if full:
            for agg in self.aggs.values():
                agg.pending = set()
        for file in picks:
            fx = facts.get(file)
            parts = self._parts(fx) if fx is not None else {}
            for name, agg in self.aggs.items():
                if name in DEPENDENT or name in LOADED:
                    continue
                agg.put(file, parts.get(name) or {}, changed.setdefault(name, set()))
            # the rows the dependent parts are made from
            if fx is None:
                self.l3_inputs.pop(file, None)
            else:
                self.l3_inputs[file] = parts["_inputs"]
        if full:
            for name, agg in self.aggs.items():
                if name not in DEPENDENT and name not in LOADED:
                    agg.settle(changed.setdefault(name, set()))
        if changed.get("stars") and not full:
            raise _Global("a star import changed")
        if changed.get("cached") and not full:
            raise _Global("a property changed")
        if changed.get("class_fact_rows") and not full:
            raise _Global("how a class is made changed (type(), a metaclass, a model field)")
        # loaded: the holders whose value may be code loaded by name, a fixed point over every file's flows, read once
        # the properties are known (a property's access is its return)
        cached = set(self.cached)
        for file in picks:
            fx = facts.get(file)
            parts = self._loaded_parts(fx, cached) if fx is not None else {}
            for name in LOADED:
                self.aggs[name].put(file, parts.get(name) or {}, changed.setdefault(name, set()))
        if full:
            for name in LOADED:
                self.aggs[name].settle(changed.setdefault(name, set()))
        if full or changed.get("seeds") or any(key in self.marked for key in changed.get("by_source", ())):
            marked = self._traverse()
            if marked != self.marked:
                self.marked = marked
                if not full:
                    self._all_loaded_sites(db, cached, changed)
                    return
        for file in picks:
            for site in self.loaded_of.pop(file, ()):
                if _put(self.loaded_sites, site, None):
                    changed.setdefault("loaded_sites", set()).add(site)
            fx = facts.get(file)
            if fx is not None:
                self._loaded(fx, cached, changed)

    def _loaded_parts(self, fx: Facts, cached: set) -> dict:
        """A file's part of `loaded.tainted`'s fixed point: each source with the holders it flows into, and the loaders."""
        by_source: dict = {}
        seeds: list = []
        for order, _line, _col, hk, holder, sk, source in fx.flows:
            if hk in ("import", "star", "exports", "callee") or holder is None:
                continue
            if sk == "loader":
                seeds.append((order, ((hk, holder), source)))
                continue
            read = loaded._as_holder(sk, source, cached)
            if read is not None:
                by_source.setdefault(read, []).append((order, (hk, holder)))
        for read in by_source:
            by_source[read].sort(key=lambda e: e[0])
        seeds.sort(key=lambda e: e[0])
        return {"by_source": by_source, "seeds": {"*": seeds} if seeds else {}}

    def _traverse(self) -> dict:
        """`loaded.tainted` over the kept tables: the loaders in the order full certification reads them, then the holders
        each marked one flows into, last marked first."""
        marked: dict = {}
        work: list = []
        for key, source in dict.get(self.seeds, "*", ()):
            if key not in marked:
                marked[key] = ("loader", source)
                work.append(key)
        while work:
            done = work.pop()
            for key in dict.get(self.by_source, done, ()):
                if key not in marked:
                    marked[key] = done
                    work.append(key)
        return marked

    def _loaded(self, fx: Facts, cached: set, changed: Dict[str, set]) -> None:
        rows = sorted(((order, line, col, sk, source) for order, line, col, hk, _holder, sk, source in fx.flows
                       if hk == "callee"), key=lambda r: r[0])
        sites = loaded.loaded_callees(((fx.file, line, col, sk, source) for _o, line, col, sk, source in rows),
                                      self.marked, cached)
        for site, why in sites.items():
            if _put(self.loaded_sites, site, why):
                changed.setdefault("loaded_sites", set()).add(site)
        if sites:
            self.loaded_of[fx.file] = list(sites)

    def _all_loaded_sites(self, db: sqlite3.Connection, cached: set, changed: Dict[str, set]) -> None:
        """Every call whose callee reads a loaded value, read again from every file (the fixed point moved)."""
        flow_view = "working_flows" if self.view == "working" else "(SELECT * FROM flows WHERE tier = 'saved')"
        rows = db.execute(f"SELECT file, line, col, source_kind, source FROM {flow_view} WHERE holder_kind = 'callee'")
        sites = loaded.loaded_callees(rows, self.marked, cached)
        for site in set(dict.keys(self.loaded_sites)) | set(sites):
            if _put(self.loaded_sites, site, sites.get(site)):
                changed.setdefault("loaded_sites", set()).add(site)
        self.loaded_of = {}
        for site in sites:
            self.loaded_of.setdefault(site[0], []).append(site)

    def _parts(self, fx: Facts) -> dict:
        file, tier = fx.file, fx.tier
        own = tier == self.tier     # the rows certification resets before it reads them: Jedi's answer
        count: Counter = Counter()
        nonparam: Counter = Counter()
        kinds = {"class": Counter(), "method": Counter(), "parameter": Counter()}
        first: dict = {}
        for order, symbol, kind, line, col in fx.symbols:
            count[symbol] += 1
            if kind in kinds:
                kinds[kind][symbol] += 1
            if kind != "parameter":
                nonparam[symbol] = 1
            else:
                first.setdefault(_owner(symbol), []).append(((line, col, order), symbol))
        overloads: Counter = Counter()
        static: dict = {}
        cached: dict = {}
        decorated: dict = {}
        decorators_raw: list = []
        parents: dict = {}
        writes: list = []
        class_writes: list = []
        jedi: dict = {}
        for order, kind, line, col, subject, name, binding, target, resolution, raw_target, raw_resolution in sorted(
                fx.edges, key=lambda e: e[0]):
            if own:
                target, resolution = raw_target, raw_resolution
            if kind == "decorated_by":
                if target in OVERLOAD:
                    overloads[subject] += 1
                if target == "builtins.staticmethod":
                    static[subject] = 1
                if target in loaded.PROPERTY_DECORATORS:
                    cached[subject] = 1
                if raw_resolution == "semantic" and _decorates(raw_target):
                    decorated.setdefault(subject, []).append(
                        (order, (raw_target, file, line, (line, col) in fx.calls_judged)))
                decorators_raw.append((order, subject, raw_target if raw_resolution == "semantic" else None,
                                       (line, col) in fx.calls_any))
            elif kind == "writes_attribute":
                if binding is not None:
                    writes.append((binding, name, f"{file}:{line}", target if resolution == "semantic" else None))
                if name == "__class__":
                    class_writes.append((f"{file}:{line}", subject, binding, raw_target, raw_resolution))
            elif kind == "inherits":
                if resolution == "semantic":
                    parents.setdefault(subject, set()).add(target)
                jedi[(line, col)] = target if resolution == "semantic" else None
        imports: dict = {}
        stars: dict = {}
        declared: dict = {}
        returns: dict = {}
        values: dict = {}
        passes: dict = {}
        returned: dict = {}
        shapes: dict = {}
        reads: dict = {}
        by_holder: dict = {}
        aliases: list = []
        bases: list = []
        made: dict = {}
        for order, line, col, hk, holder, sk, source in fx.flows:
            if hk in ROW_KINDS:
                made[(hk, file, line, col, sk, source)] = 1
            elif hk == "import":
                scope, _, name = holder.rpartition(".")
                imports.setdefault((scope, name), set()).add(source if source != "?" else f"?{file}:{line}")
            elif hk == "star":
                stars.setdefault(holder, []).append((order, (sk, source)))
            elif hk == "exports":
                listed, more = declared.get(holder, (set(), False))
                declared[holder] = (listed | ({source} if sk == "name" else set()), more or sk == "open")
            elif hk in ("return", "value") and holder is not None:
                (returns if hk == "return" else values).setdefault(holder, []).append((order, (sk, source, file, line)))
                if hk == "value" and sk == "value":
                    aliases.append((holder, source))
            elif hk == "decorator_shape":
                passes[sk] = 1
            elif hk == "decorator_returns":
                returned.setdefault(sk, []).append((order, (file, source)))
            elif hk == "return_shape":
                shapes.setdefault(sk, []).append((order, (file, line, source)))
            elif hk == "class_read":
                site = f"{file}:{line}"
                if sk in CLASS_HOLDERS:
                    by_holder.setdefault(source, []).append((order, site))
                else:
                    reads.setdefault(source, []).append((order, (sk, site)))
            elif hk == "class_base":
                bases.append((order, line, col, sk, source))
        for holder in returns:
            returns[holder].sort(key=lambda e: e[0])
        for holder in values:
            values[holder].sort(key=lambda e: e[0])
        for listed in (decorated, stars, returned, shapes, reads, by_holder):
            for key in listed:
                listed[key].sort(key=lambda e: e[0])
        bases.sort(key=lambda e: e[0])
        decorators_raw.sort(key=lambda e: e[0])
        return {"symbol_count": dict(count), "nonparam": dict(nonparam),
                "class": dict(kinds["class"]), "method": dict(kinds["method"]), "parameter": dict(kinds["parameter"]),
                "first_parameter": first, "overloads": dict(overloads), "static": static, "cached": cached,
                "decorated": decorated, "parents": {k: frozenset(v) for k, v in parents.items()},
                "imports": {k: frozenset(v) for k, v in imports.items()}, "stars": stars,
                "declared": {k: (frozenset(v[0]), v[1]) for k, v in declared.items()},
                "return_flows": returns, "value_flows": values, "passes": passes, "returned": returned,
                "return_shapes": shapes, "class_reads": reads, "read_by_holder": by_holder, "class_fact_rows": made,
                "_inputs": {"writes": writes, "class_writes": class_writes, "aliases": aliases,
                            "decorators": decorators_raw, "bases": bases, "jedi": jedi}}

    @staticmethod
    def _callee_flows(facts: Iterable[Facts]) -> dict:
        found: dict = {}
        for fx in facts:
            for _order, line, col, hk, _holder, sk, source in sorted(fx.flows, key=lambda r: r[0]):
                if hk == "callee":
                    found.setdefault((fx.file, line, col), []).append((sk, source))
        return found

    # --------------------------------------------------------------------------------- derived tables (level 2)
    def _derive(self, changed: Dict[str, set]) -> None:
        """The tables made from other tables' keys: the definitions and their counts, the bindings of each module, the
        classes below each class and the protocols."""
        symbols = changed.get("symbol_count", set()) | changed.get("overloads", set())
        for symbol in symbols:
            count = dict.get(self.symbol_count, symbol, 0)
            over = dict.get(self.overloads, symbol, 0)
            if _put(self.defs, symbol, max(1, count - over) if count else None):
                changed.setdefault("defs", set()).add(symbol)
            if _put(self.multiply_defined, symbol, True if count > 1 and count - over > 1 else None):
                changed.setdefault("multiply_defined", set()).add(symbol)
            if _put(self.symbol_names, symbol, True if count else None):
                changed.setdefault("symbol_names", set()).add(symbol)
        for symbol in changed.get("symbol_names", ()):
            owner = _owner(symbol)
            if owner in self.modules:
                self._at_module_name(owner, symbol[len(owner) + 1:], set.__contains__(self.symbol_names, symbol), changed)
        for scope, name in changed.get("imports", ()):
            if scope in self.modules:
                self._at_module_name(scope, name, dict.__contains__(self.imports, (scope, name)), changed, kind="import")
        for child in changed.get("parents", ()):
            old = self._parents_seen.pop(child, frozenset())
            new = dict.get(self.parents, child, frozenset())
            if new:
                self._parents_seen[child] = new
            for parent in old ^ new:
                kids = set(dict.get(self.children, parent, ()))
                if parent in new:
                    kids.add(child)
                else:
                    kids.discard(child)
                if _put(self.children, parent, frozenset(kids) if kids else None):
                    changed.setdefault("children", set()).add(parent)
            is_protocol = bool(new & set(PROTOCOL)) or child in self.interface_protocols
            if _put(self.protocols, child, True if is_protocol else None):
                changed.setdefault("protocols", set()).add(child)
        for cls in changed.get("class", ()):
            short = cls.rsplit(".", 1)[-1]
            group = set(dict.get(self.short, short, ()))
            if set.__contains__(self.classes, cls):
                group.add(cls)
            else:
                group.discard(cls)
            if _put(self.short, short, frozenset(group) if group else None):
                changed.setdefault("short", set()).add(short)

    def _at_module_name(self, module: str, name: str, present: bool, changed: Dict[str, set], kind: str = "def") -> None:
        counted = self._at_module_count.setdefault(module, Counter())
        counted[(kind, name)] = 1 if present else 0
        if not counted[(kind, name)]:
            del counted[(kind, name)]
        names = frozenset(n for _k, n in counted)
        if _put(self.at_module, module, names if names else None):
            changed.setdefault("at_module", set()).add(module)

    def _make_live(self) -> None:
        """The objects the rules read, over the state's tables (once per full certification)."""
        self.names = LiveNames(self)
        self.reader = _ClassFacts(self.names, self.modules, self.classes, self.module_of, self.passes, self.returned)
        self.overrides = LiveOverrides(self)
        self.rules = LiveRules(
            envclasses=self.envclasses, multiply_defined=self.multiply_defined, modules=self.modules, classes=self.classes, patched=self.patched,
            patched_any=self.patched_any, instance_writes=self.instance_writes, parents=self.parents,
            children=self.children, protocols=self.protocols, methods=self.methods, parameters=self.parameters,
            first_parameter=self.first_parameter, static=self.static, own_methods=self.members, names=self.names,
            module_of=self.module_of, loaded_sites=self.loaded_sites, overrides=self.overrides, returns=self.returns,
            symbol_names=self.symbol_names, return_flows=self.return_flows, value_flows=self.value_flows,
            callee_flows={}, decorated=self.decorated, cached=self.cached, _caches={}, return_shapes=self.return_shapes,
            receiver_flow=receiverflow.ReceiverFlow(self.db, self.tier))
        self.rules.overridden = LiveOverridden(self.rules)
        self.entries, self.key_nodes, self.node_refs = {}, {}, {}
        for live in (self.names, self.overrides, self.rules):
            live._state = self

    # --------------------------------------------------------- parts that depend on other tables (level 3)
    def _dependent_parts(self, files: Set[str], changed: Dict[str, set], gone: Iterable[str] = ()) -> None:
        """The parts a file gives the tables that read other tables: its attribute writes (a patch only when written
        through a module or class), its assignments to `__class__`, its class-level aliases of methods, its methods'
        decorators and its classes' bases. Each records what it read, and is made again when that changes."""
        for file in gone:
            for node in self.l3_nodes.pop(file, {}).values():
                self._unref(node)
            for name in DEPENDENT:
                self.aggs[name].put(file, {}, changed.setdefault(name, set()))
        for file in sorted(files):
            inputs = self.l3_inputs.get(file)
            if inputs is None:
                continue
            nodes: Dict[str, Node] = {}
            parts = {}
            _push()
            try:
                patched: dict = {}
                patched_any: dict = {}
                instance_writes: dict = {}
                for binding, name, site, held in inputs["writes"]:
                    _write_into(binding, name, site, held, self.classes, self.modules, self.outside_tops, patched,
                                patched_any, instance_writes, self.names)
                parts["patched"] = patched
                parts["patched_any"] = patched_any
                parts["instance_writes"] = {k: frozenset(v) for k, v in instance_writes.items()}
            finally:
                nodes["writes"] = _pop_node()
            _push()
            try:
                found: list = []
                for site, function, binding, held, resolution in inputs["class_writes"]:
                    _class_write(site, function, binding, held, resolution, self.methods, self.first_parameter,
                                 self.classes, found)
                parts["class_writes"] = {entry: 1 for entry in found}
                aliases: dict = {}
                for holder, source in inputs["aliases"]:
                    if source in self.methods and _owner(holder) in self.classes:
                        aliases.setdefault(source, set()).add(holder.rsplit(".", 1)[-1])
                parts["aliases"] = {k: frozenset(v) for k, v in aliases.items()}
            finally:
                nodes["members"] = _pop_node()
            _push()
            try:
                decorators: dict = {}
                for order, subject, deco, factory in inputs["decorators"]:
                    if subject in self.methods:
                        decorators.setdefault(subject, []).append(
                            (order, (deco, deco is not None and self.reader.harmless(deco, factory))))
                parts["decorators"] = decorators
            finally:
                nodes["decorators"] = _pop_node()
            _push()
            try:
                bases: list = []
                hidden: set = set()
                opaque: set = set()
                for _order, line, col, child, text in inputs["bases"]:
                    self.reader.base(file, line, col, child, text, inputs["jedi"].get((line, col)), bases, hidden, opaque)
                rows: dict = {}
                for child, parent, line, col in bases:
                    rows.setdefault(child, set()).add((line or 0, col or 0, parent))
                parts["base_rows"] = {k: frozenset(v) for k, v in rows.items()}
                parts["hidden"] = {c: 1 for c in hidden}
                parts["opaque"] = {c: 1 for c in opaque}
            finally:
                nodes["bases"] = _pop_node()
            for node in self.l3_nodes.get(file, {}).values():
                self._unref(node)
            for node in nodes.values():
                self._ref(node)
            self.l3_nodes[file] = nodes
            for name in DEPENDENT:
                self.aggs[name].put(file, parts.get(name) or {}, changed.setdefault(name, set()))
        for name in DEPENDENT:
            if self.aggs[name].pending is not None:
                self.aggs[name].settle(changed.setdefault(name, set()))
        if self.ready:
            if changed.get("patched_any"):
                raise _Global("an attribute written by a computed name changed")
            if changed.get("class_writes"):
                raise _Global("an assignment to __class__ changed")
            if any(_owner(key) in self.classes for key in changed.get("patched", ())):
                raise _Global("an attribute written through a class changed")

    # ----------------------------------------------------------------------------- the class tables (level 4)
    def _class_tables(self, changed: Dict[str, set]) -> None:
        """What each class binds itself (its members), the classes below each in `overridable`'s walk, and the classes
        any of whose attributes a computed name may write."""
        owners = {_owner(s) for s in changed.get("nonparam", ())} | {_owner(k) for k in changed.get("patched", ())} \
            | set(changed.get("class", ()))
        for symbol in changed.get("nonparam", ()):
            owner, _, short = symbol.rpartition(".")
            counted = self._nonparam_by_owner.setdefault(owner, Counter())
            if dict.__contains__(self.nonparam, symbol):
                counted[short] = 1
            else:
                counted.pop(short, None)
                if not counted:
                    del self._nonparam_by_owner[owner]
        for key in changed.get("patched", ()):
            owner, _, short = key.rpartition(".")
            counted = self._patched_by_owner.setdefault(owner, Counter())
            if dict.__contains__(self.patched, key):
                counted[short] = 1
            else:
                counted.pop(short, None)
                if not counted:
                    del self._patched_by_owner[owner]
        for owner in owners:
            if owner is None:
                continue
            names = set()
            if set.__contains__(self.classes, owner):
                names = set(self._nonparam_by_owner.get(owner, ())) | set(self._patched_by_owner.get(owner, ()))
            old = dict.get(self.members, owner)
            if _put(self.members, owner, MemberSet(owner, names) if names else None):
                changed.setdefault("members", set()).add(owner)
                for name in (set(old or ()) ^ names) if old is not None else names:
                    changed.setdefault("member_names", set()).add((owner, name))
        for key in set(changed.get("patched_any", ())) | set(changed.get("class", ())):
            if _put(self.any_member, key, True if (dict.__contains__(self.patched_any, key)
                                                   and set.__contains__(self.classes, key)) else None):
                changed.setdefault("any_member", set()).add(key)
        for cls in changed.get("base_rows", ()):
            rows = dict.get(self.base_rows, cls)
            new = [b for _l, _c, b in sorted(rows)] if rows else None
            old = dict.get(self.bases, cls) or []
            if _put(self.bases, cls, new):
                changed.setdefault("bases", set()).add(cls)
                for parent in set(old) ^ set(new or ()):
                    kids = set(dict.get(self.class_children, parent, ()))
                    if parent in (new or ()):
                        kids.add(cls)
                    else:
                        kids.discard(cls)
                    if _put(self.class_children, parent, frozenset(kids) if kids else None):
                        changed.setdefault("class_children", set()).add(parent)
        for entry in changed.get("class_writes", ()):
            if dict.__contains__(self.class_write_set, entry):
                self.class_writes.add(entry)
            else:
                self.class_writes.discard(entry)
        self.overrides.class_writes = sorted(self.class_writes)

    def _summaries(self, changed: Dict[str, set]) -> None:
        """The two answers read over many classes at once: which classes may change class (`__class__` assigned), and
        the classes whose bases are not all known with every class in their orders (`hidden_below`)."""
        overrides = self.overrides
        now = _quietly(overrides._reclassed_now)
        for cls in set(dict.keys(self.reclassed)) | set(now):
            if _put(self.reclassed, cls, now.get(cls)):
                changed.setdefault("reclassed", set()).add(cls)
        closure: Set[str] = set()
        for c in set.__iter__(self.hidden):
            closure |= set(_quietly(lambda: overrides.mro(c)) or [c])
        moved = set(changed.get("class", ())) | set(changed.get("bases", ())) | set(changed.get("members", ())) \
            | {c for c, _n in changed.get("member_names", ())} | set(changed.get("any_member", ()))
        if changed.get("hidden") or moved & (closure | self._hidden_closure):
            changed.setdefault("hid", set()).add(ALL)
        self._hidden_closure = closure

    def _keys(self, changed: Dict[str, set]) -> Set:
        """The keys a run changed, as the tables note them: each changed key (the symbol, for a table named by symbols),
        and each changed table's ALL."""
        keys: Set = set()
        for name, found in changed.items():
            if not found:
                continue
            tag = TAGS.get(name)
            if tag is None:
                continue
            keys.add((tag, ALL))
            if tag in PLAIN_TAGS:
                keys |= {(tag, key) for key in found}
                continue
            keys.add(SYM_ALL)
            for key in found:
                noted = _symbol_key(key)
                if noted is not None:
                    keys.add(noted)
                    if type(noted) is str:
                        keys.add((SFX, noted.rpartition(".")[2]))
            keys.add((SFX, ALL))
        return keys

    def _ref(self, node: Node) -> None:
        """A node is kept (by a memoized answer, a call's record or a file's dependent part): index it by its keys."""
        count = self.node_refs.get(node, 0)
        if not count:
            for key in node.keys:
                _madd(self.key_nodes, key, node)
        self.node_refs[node] = count + 1

    def _unref(self, node: Node) -> None:
        count = self.node_refs.get(node, 0) - 1
        if count > 0:
            self.node_refs[node] = count
            return
        self.node_refs.pop(node, None)
        for key in node.keys:
            _mdiscard(self.key_nodes, key, node)

    def _entry(self, node: Node, cache: dict, key) -> None:
        entries = self.entries.get(node)
        if entries is None:
            self.entries[node] = [(cache, key)]
            self._ref(node)
        else:
            entries.append((cache, key))

    def _invalidate(self, keys: Set) -> Set[Node]:
        """The nodes that read a changed key; the answers they record are dropped from the memo caches."""
        touched: Set[Node] = set()
        for key in keys:
            touched.update(_mvalues(self.key_nodes, key))
        for node in touched:
            entries = self.entries.pop(node, None)
            if entries is None:
                continue
            for cache, key in entries:
                hit = cache.get(key)
                if hit is not None and hit[1] is node:
                    del cache[key]
            self._unref(node)
        if ("hid", ALL) in keys:
            self.overrides._caches.pop("hidden", None)
        return touched

    # ----------------------------------------------------------------------------------------- judging the calls
    def _judge(self, rows: list) -> Dict[int, tuple]:
        verdicts: Dict[int, tuple] = {}
        rules = self.rules
        key_groups, node_groups = self.key_groups, self.node_groups
        for row in rows:
            rowid = row[0]
            _push()
            try:
                found = rules.judge(row)
            finally:
                direct, refs = _frames.pop()
            self._unrecord(rowid)
            if len(direct) > CAP:
                direct = _collapse(direct)
            elif len(direct) > BUCKET:
                direct = _bucketed(direct)
            record = Record(rowid, row[6], tuple([_intern(k) if type(k) is str else k for k in direct]), tuple(refs))
            self.record_of[rowid] = record
            for key in record.direct:
                _madd(key_groups, key, record)
            for node in record.refs:
                if _madd(node_groups, node, record):
                    self._ref(node)
            self.judged_of.setdefault(row[6], set()).add(rowid)
            verdicts[rowid] = found
        return verdicts

    def _unrecord(self, rowid: int) -> None:
        record = self.record_of.pop(rowid, None)
        if record is None:
            return
        for key in record.direct:
            _mdiscard(self.key_groups, key, record)
        for node in record.refs:
            if _mdiscard(self.node_groups, node, record):
                self._unref(node)

    @staticmethod
    def _write_judged(db: sqlite3.Connection, verdicts: Dict[int, tuple]) -> None:
        heuristic, unknown, offered = [], [], []
        for rowid, found in verdicts.items():
            if found is None:
                continue
            if found[0] == "heuristic":
                heuristic.append((found[2], found[3], rowid))
            else:
                unknown.append((found[2], rowid))
                if len(found) > 3:
                    offered.append((found[3], rowid))
        db.executemany(HEURISTIC, heuristic)
        db.executemany(UNKNOWN, unknown)
        db.executemany(OFFERED, offered)

    # ------------------------------------------------------------------------------------------------ the counts
    def _uncode(self, rowid: int) -> None:
        code = self.codes.pop(rowid, None)
        if code is None:
            return
        file, rule, shadowed, stale = code
        if rule:
            self.counts[rule] -= 1
        self.counts["shadowed"] -= shadowed
        self.counts["stale"] -= stale
        held = self.codes_of.get(file)
        if held is not None:
            held.discard(rowid)
            if not held:
                del self.codes_of[file]

    def _recode(self, db: sqlite3.Connection, file_of: Dict[int, str], verdicts: Dict[int, tuple], shadowed: List[int],
                stale: List[int]) -> None:
        """What each edge a rule changed counts toward the totals (`certify`'s answer), kept per edge so a run that
        judges some edges again can take theirs out and put the new ones in."""
        shadow_count, stale_count = Counter(shadowed), Counter(stale)
        coded = {rowid for rowid, found in verdicts.items() if found is not None} | set(shadow_count) | set(stale_count)
        missing = sorted(rowid for rowid in coded if rowid not in file_of)
        for part in _chunks(missing):
            file_of.update(db.execute(f"SELECT rowid, file FROM edges WHERE rowid IN ({','.join('?' * len(part))})",
                                      part))
        for rowid in coded:
            found = verdicts.get(rowid)
            rule = found[1] if found is not None else None
            file = file_of[rowid]
            self.codes[rowid] = (file, rule, shadow_count[rowid], stale_count[rowid])
            self.codes_of.setdefault(file, set()).add(rowid)
            if rule:
                self.counts[rule] += 1
            self.counts["shadowed"] += shadow_count[rowid]
            self.counts["stale"] += stale_count[rowid]

    def _totals(self) -> dict:
        return {rule: self.counts.get(rule, 0) for rule in RULES}


# the tables whose parts read other tables (level 3), made in `_dependent_parts`
DEPENDENT = ("patched", "patched_any", "instance_writes", "class_writes", "aliases", "decorators", "base_rows", "hidden",
             "opaque")
TAGS = {"class": "cls", "method": "met", "parameter": "prm", "first_parameter": "fp", "static": "st", "cached": "cac",
        "decorated": "dec", "parents": "par", "imports": "ni", "stars": "ns", "declared": "ndl",
        "return_flows": "rf", "value_flows": "vf", "passes": "pas", "returned": "ret", "return_shapes": "rsh",
        "class_reads": "rba", "read_by_holder": "rbh", "patched": "pa", "patched_any": "pany", "instance_writes": "iw", "aliases": "oal",
        "decorators": "odc", "hidden": "oh", "opaque": "oo", "defs": "nd", "multiply_defined": "md",
        "symbol_names": "sn", "children": "chi", "protocols": "pro", "at_module": "nam", "short": "sh",
        "members": "om", "member_names": "m", "any_member": "oa", "bases": "ob", "class_children": "oc",
        "reclassed": "rcl", "hid": "hid", "loaded_sites": "ls"}
# the tables not named by symbols: their keys are noted with their tag
# and those whose key is a module or a class holding many names (its bindings, members, bases, subclasses), which
# change whenever one of those names does and would otherwise read as a change to the module or class itself
PLAIN_TAGS = {"rba", "rbh", "sh", "ls", "hid", "nam", "om", "oc", "chi", "ob", "par", "ns", "ndl", "rcl", "oa"}
# the tables of `loaded`'s fixed point, made once the properties are known
LOADED = ("by_source", "seeds")


# -- the answers a certification stored ------------------------------------------------------------------------------
STAMP_PREFIX = "certified:"      # meta key per tier, written by `store.certify`, read by `holds_stored`
_code_digest: Optional[str] = None


def _code_fingerprint() -> str:
    """One digest over this package's own source, so an answer certified by other code is never taken as current. Made
    once per process."""
    global _code_digest
    if _code_digest is None:
        import hashlib
        from pathlib import Path
        digest = hashlib.sha256()
        root = Path(__file__).resolve().parent
        for path in sorted(root.rglob("*.py")):
            digest.update(str(path.relative_to(root)).encode("utf-8") + b"\0" + path.read_bytes() + b"\0")
        _code_digest = digest.hexdigest()
    return _code_digest


def stamp_of(db: sqlite3.Connection, tier: str) -> str:
    """What the certification of `tier` read, as one digest: the code that certifies, every file of the view with the
    row of `files` it is read through, and what `_env_fingerprint` holds. The stamp stored beside the answers equals this
    one exactly while nothing a certification reads has moved since it ran."""
    import hashlib
    view = "working" if tier == "working" else "saved"
    found: Dict[str, tuple] = {}
    for row in db.execute("SELECT file, tier, revision, sha256, module, error_nodes, resolver_errors FROM files"):
        if row[1] == view or (row[1] == "saved" and row[0] not in found):
            found[row[0]] = row[1:]
    modules, *environment = _env_fingerprint(db, view)       # a frozenset prints in an order that changes per process
    reading = repr((_code_fingerprint(), sorted(found.items()), sorted(modules), environment))
    return hashlib.sha256(reading.encode("utf-8")).hexdigest()


def record_stamp(db: sqlite3.Connection, tier: str) -> None:
    """Keep, in the index, what the certification that just finished read (the saved tier's only, the one a witness is
    asked about). Written when it changed, so a certification that moved nothing writes nothing."""
    if tier != "saved":
        return
    now = stamp_of(db, tier)
    row = db.execute("SELECT value FROM meta WHERE key = ?", (STAMP_PREFIX + tier,)).fetchone()
    if row is None or row[0] != now:
        with db:
            db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (STAMP_PREFIX + tier, now))


def holds_stored(db: sqlite3.Connection, tier: str) -> bool:
    """True when the answers on the saved tier's edges are those a certification by this code would give now, because the
    certification that wrote them read exactly what the index holds today. An index with no stamp (made before stamps),
    or one whose files, environment or certifying code moved, is not, and its answers must be certified again."""
    if tier != "saved":
        return False
    row = db.execute("SELECT value FROM meta WHERE key = ?", (STAMP_PREFIX + tier,)).fetchone()
    return row is not None and row[0] == stamp_of(db, tier)


def read_stored(db: sqlite3.Connection, tier: str) -> bool:
    """Keep, for this connection, the tables a witness reads, made without certifying or writing, when the stored answers
    are current (`holds_stored`). False, and nothing kept, when they are not."""
    if not holds_stored(db, tier):
        return False
    state = State(db, tier)
    state.read_stored(db)
    _states[(id(db), tier)] = state
    return True


class _Global(Exception):
    """A change the incremental path does not follow: certify everything."""


# ------------------------------------------------------------------------------------------------ the entry points
_states: Dict[Tuple[int, str], State] = {}
KEEP = 8


def certify(db: sqlite3.Connection, tier: str, full: bool = False) -> dict:
    """Certify one tier, incrementally when the state kept for this connection allows it (module docstring)."""
    key = (id(db), tier)
    state = _states.get(key)
    if state is None or state.db is not db:
        state = State(db, tier)
        _states[key] = state
        while len(_states) > KEEP:
            del _states[next(iter(_states))]
    if tier == "working" and db.execute("SELECT 1 FROM files WHERE tier = 'working' LIMIT 1").fetchone() is None:
        # no buffer: no edge to certify, and nothing to keep up to date until one opens
        return dict.fromkeys(RULES, 0)
    return state.certify(db, full=full)


def warm(db: sqlite3.Connection) -> Dict[str, dict]:
    """Make what is kept for both tiers of a connection now (each a full certification the first time), so the first
    save and the first buffer resolution after a process starts are incremental. The working tier is certified even with
    no buffer open (it has no edge to write then, only the tables to keep). Nothing is kept while certification is
    asked to be full every time (`store.FULL_ENV`)."""
    import os
    from contextcloud.store import FULL_ENV
    if os.environ.get(FULL_ENV) == "full":
        return {}
    done = {}
    for tier in ("saved", "working"):
        state = state_of(db, tier)
        if state is None:
            state = State(db, tier)
            _states[(id(db), tier)] = state
        if not state.ready:
            state.certify(db)
        done[tier] = dict(state.last)
    while len(_states) > KEEP:
        del _states[next(iter(_states))]
    return done


def forget(db: sqlite3.Connection) -> None:
    """Drop what is kept for a connection (it is closing): the next certification of it is a full one."""
    for key in [k for k, s in _states.items() if s.db is db]:
        del _states[key]
    _unkept.difference_update(key for key in _unkept if key[0] == id(db))


_unkept: Set[Tuple[int, str]] = set()     # (connection, tier) certified from scratch outside any state (`mark_full`)


def mark_full(db: sqlite3.Connection, tier: str) -> None:
    """A tier was certified by `store.certify_full` directly (CONTEXTCLOUD_CERTIFY=full): every file's edges were
    written, which `take_changed` reports as None."""
    _unkept.add((id(db), tier))


def take_changed(db: sqlite3.Connection, tier: str) -> Optional[Set[str]]:
    """The files whose edges the certifications of `tier` wrote since this was last asked, for the edit log's
    `recertified` pass (events.py): None when a full certification wrote every file's, an empty set when none ran. The
    state keeps counting from empty."""
    if (id(db), tier) in _unkept:
        _unkept.discard((id(db), tier))
        state = state_of(db, tier)
        if state is not None:
            state.changed_files = set()
        return None
    state = state_of(db, tier)
    if state is None:
        return set()
    found, state.changed_files = state.changed_files, set()
    return found


def state_of(db: sqlite3.Connection, tier: str) -> Optional[State]:
    state = _states.get((id(db), tier))
    return state if state is not None and state.db is db else None
