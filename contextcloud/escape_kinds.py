"""The escape kinds of outside callees: one source of truth for Context Cloud's value flow.

Each entry classifies what an outside function may do with a callable or project object passed to it, and carries its
reason.

  INERT, INERT_PREFIXES, NOT_INERT, INERT_SUFFIXES, HOOK_KEYWORDS   calls that never call a value they are given
  SYNC_EAGER, SYNC_LAZY                                             calls that run what they are given only inside
  OBJECT_PROTOCOLS, OBJECT_KEEPERS, object_kind                     what outside code may later do with a project object
  OBJECT_RETURNS                                                    inert calls that hand an argument back
"""
from __future__ import annotations

from typing import Optional

# A callable handed to one of these runs only inside that call (version 2, round 1): the call site that receives the
# value is on the path, nothing later. Lazy ones (they return an iterator that calls it when consumed) count only where
# the iterator is consumed at once (an argument of a consuming builtin, or the iterable of a for or comprehension).
SYNC_EAGER = {
    "builtins.sorted", "builtins.min", "builtins.max", "builtins.list.sort", "functools.reduce",
    "heapq.nsmallest", "heapq.nlargest", "bisect.bisect_left", "bisect.bisect_right", "bisect.bisect",
    "bisect.insort_left", "bisect.insort_right", "bisect.insort", "re.sub", "re.subn", "re.Pattern.sub",
    "re.Pattern.subn", "builtins.any", "builtins.all", "builtins.sum", "_pytest.raises.raises",
    # round 3: int, float, abs and round moved to INERT (they take numbers or strings and call no value given)
    # round 2: hmac.new calls its digestmod while it builds the inner and outer hashes, inside the call; the HMAC
    # object keeps hash objects, not the callable (Lib/hmac.py)
    "hmac.new", "hmac.HMAC",
}
SYNC_LAZY = {
    "builtins.map", "builtins.filter", "builtins.zip", "builtins.enumerate", "builtins.reversed", "builtins.iter",
    "itertools.accumulate", "itertools.groupby", "itertools.filterfalse", "itertools.takewhile",
    "itertools.dropwhile", "itertools.starmap", "itertools.chain", "itertools.islice", "itertools.compress",
}
LAZY_NAMES = {t.rsplit(".", 1)[-1] for t in SYNC_LAZY}

# Round 2: calls into outside code known never to call a value they are given, so they cannot run a function kept by
# outside code. Each may still run a project special method of a value handed to it (hashing, comparing, formatting,
# len), so such a call keeps an edge to the project's special methods. Each entry carries its reason.
INERT = {
    "hmac.compare_digest": "compares two bytes or str values",
    "hashlib.md5": "hashes bytes", "hashlib.sha1": "hashes bytes", "hashlib.sha224": "hashes bytes",
    "hashlib.sha256": "hashes bytes", "hashlib.sha384": "hashes bytes", "hashlib.sha512": "hashes bytes",
    "hashlib.blake2b": "hashes bytes", "hashlib.blake2s": "hashes bytes", "hashlib.new": "hashes bytes by name",
    "builtins.isinstance": "reads the type (a metaclass __instancecheck__ is a special method)",
    "builtins.issubclass": "reads the type (a metaclass __subclasscheck__ is a special method)",
    "builtins.len": "calls __len__ only",
    # round 3: storing calls that call nothing while they run (what they store is modelled by its kind, above)
    "atexit.register": "stores the function for interpreter exit and calls nothing now",
    "atexit.unregister": "removes a stored function and calls nothing",
    "threading.Thread": "stores the target; it runs only after .start()",
    "threading.Timer": "stores the function; it runs only after .start()",
    "weakref.finalize": "stores the function and calls nothing now (it stays any-time, behind <opaque>)",
    "signal.signal": "installs the handler and calls nothing now (it stays any-time, behind <opaque>)",
    "builtins.int":"takes a number or a string (__int__, __index__, __trunc__ are special methods)",
    "builtins.float": "takes a number or a string (__float__, __index__ are special methods)",
    "builtins.abs": "calls __abs__ only",
    "builtins.round": "calls __round__ only",
    "builtins.hash": "calls __hash__ only",
    "builtins.id": "reads the identity",
    "builtins.repr": "calls __repr__ only",
    "builtins.format": "calls __format__ only",
    "builtins.callable": "reads the type",
    "builtins.str": "calls __str__ or __repr__ only",
    "builtins.bytes": "copies a bytes-like value or calls __bytes__",
    "builtins.bool": "calls __bool__ or __len__ only",
    "builtins.tuple": "copies an iterable (iteration is special methods)",
    "builtins.list": "copies an iterable (iteration is special methods)",
    "builtins.set": "copies an iterable (hashing is special methods)",
    "builtins.frozenset": "copies an iterable (hashing is special methods)",
    "builtins.range": "takes integers",
    "builtins.object": "takes nothing",
    # last round: super(C, self) builds a proxy for the next class in self's order and calls nothing (Objects/typeobject.c)
    "builtins.super": "builds a proxy for the next class in self's order and calls nothing",
    "typing.cast": "returns its argument",
    # Removed in the round 2 safety audit, each because it calls an ordinary method of its argument that a project
    # subclass could define (not only special methods): typing.get_args (reads __origin__ and __args__ through
    # get_origin, attribute reads a property could serve), json.dumps (calls .items() of a dict subclass), json.loads
    # (calls .decode() of a bytes argument), base64.b64decode and urlsafe_b64decode (call .encode() of a str
    # argument), os.path.join, dirname and basename (call str methods such as endswith and rfind on the argument),
    # urllib.parse.urlparse (calls str methods on the argument).
    "base64.b64encode": "encodes bytes through the buffer protocol",
    "base64.urlsafe_b64encode": "encodes bytes through the buffer protocol (translate is called on its own result)",
    "binascii.hexlify": "encodes bytes through the buffer protocol",
    "binascii.unhexlify": "decodes ASCII in C",
    "time.time": "reads the clock",
    "time.monotonic": "reads the clock",
    "calendar.timegm": "takes a tuple of numbers (slicing and arithmetic are special methods)",
    "datetime.timedelta": "takes numbers (__index__ and __float__ are special methods)",
    "re.compile": "compiles a pattern in C",
    "re.match": "matches a pattern in C (re.sub and re.subn call a positional repl: they are synchronous, not inert)",
    "re.search": "matches a pattern in C",
    "re.fullmatch": "matches a pattern in C",
    "re.Match.group": "reads a match",
    "builtins.dict.get": "reads a key (hashing and comparing are special methods)",
    "builtins.dict.keys": "returns a view",
    "builtins.dict.values": "returns a view",
    "builtins.dict.items": "returns a view",
    "builtins.dict.copy": "copies references",
    "builtins.dict.pop": "removes a key",
    "builtins.list.append": "stores a reference and calls nothing (the store is value flow's to follow)",
    "builtins.list.index": "compares items (special methods)",
    "builtins.list.count": "compares items (special methods)",
    "builtins.set.add": "hashes (special methods)",
}
# Every method of these immutable value types is inert in the same sense (str.translate calls the table's
# __getitem__, a special method), except those in NOT_INERT: str.format and format_map read attributes and items
# named in the format string ("{0.name}"), and an attribute read can run a property. The C
# hashing module and HMAC objects take bytes and digest names, never a callable (hmac.new itself is not here: its
# digestmod may be one; nor hashlib.file_digest, whose digest may be one), and Context Cloud names hashlib's
# functions and hmac.compare_digest by their C home (_hashlib.openssl_sha256, _hashlib.compare_digest).
INERT_PREFIXES = ("builtins.str.", "builtins.bytes.", "builtins.int.", "builtins.float.", "_hashlib.",
                  "hmac.HMAC.")
NOT_INERT = {"builtins.str.format", "builtins.str.format_map"}
# A builtin exception class only stores its arguments.
INERT_SUFFIXES = ("Error", "Exception")
# Keyword arguments that hand outside code a value it calls; a call passing one (or **kwargs) is never inert.
HOOK_KEYWORDS = {"default", "cls", "object_hook", "object_pairs_hook", "parse_float", "parse_int", "parse_constant",
                 "opener", "key", "file"}

_HANDLER = {"emit", "handle", "format", "filter", "flush", "close", "acquire", "release", "createLock", "handleError",
            "setFormatter", "setLevel", "formatTime", "formatException", "formatStack", "usesTime", "formatMessage",
            "getMessage"}
OBJECT_PROTOCOLS = {
    # Lib/logging/__init__.py: a handler is called by every logger call (handle, filter, emit, format, flush, close,
    # acquire, release, handleError); a filter's filter; a formatter's format and its helpers
    "logging.Logger.addHandler": _HANDLER, "logging.Logger.addFilter": {"filter"},
    "logging.Handler.addFilter": {"filter"}, "logging.Handler.setFormatter": _HANDLER,
    "logging.Filterer.addFilter": {"filter"}, "logging.basicConfig": _HANDLER,
    # a logger call's message and arguments are formatted with %, str() and repr(): special methods only
    "logging.Logger.debug": set(), "logging.Logger.info": set(), "logging.Logger.warning": set(),
    "logging.Logger.error": set(), "logging.Logger.exception": set(), "logging.Logger.critical": set(),
    "logging.Logger.log": set(), "logging.debug": set(), "logging.info": set(), "logging.warning": set(),
    "logging.error": set(), "logging.exception": set(), "logging.critical": set(), "logging.log": set(),
    # Lib/json/encoder.py: a dict subclass is read through items() (and keys() when sorted); an encoder class passed as
    # cls is constructed and its default, encode and iterencode run
    "json.dumps": {"items", "keys", "default", "encode", "iterencode"},
    "json.dump": {"items", "keys", "default", "encode", "iterencode"},
    "json.loads": {"decode", "raw_decode"}, "json.load": {"decode", "raw_decode", "read"},
    # a queue or deque keeps the object and calls nothing on it; it comes back to project code
    "queue.Queue.put": set(), "queue.Queue.put_nowait": set(), "queue.SimpleQueue.put": set(),
    "collections.deque.append": set(), "collections.deque.appendleft": set(),
    # unittest's assertions compare and format their arguments: special methods only
    "unittest.case.TestCase.assertEqual": set(), "unittest.case.TestCase.assertNotEqual": set(),
    "unittest.case.TestCase.assertIs": set(), "unittest.case.TestCase.assertIsNot": set(),
    "unittest.case.TestCase.assertIn": set(), "unittest.case.TestCase.assertNotIn": set(),
    "unittest.case.TestCase.assertIsInstance": set(), "unittest.case.TestCase.assertTrue": set(),
    "unittest.case.TestCase.assertFalse": set(), "unittest.case.TestCase.assertIsNone": set(),
    "unittest.case.TestCase.assertIsNotNone": set(), "unittest.case.TestCase.assertGreater": set(),
    "unittest.case.TestCase.assertLess": set(), "unittest.case.TestCase.assertCountEqual": set(),
    # threading.Thread's args and kwargs are handed to its target (project code, followed), nothing else
    "threading.Thread": set(),
}
# Spine, WP5: the patch target. unittest.mock.patch.object(target, name, ...) reads one attribute of its first argument by
# name, sets it to the mock and sets it back (Lib/unittest/mock.py: _patch.get_original reads target.__dict__ and
# getattr(target, name); __enter__ setattr; __exit__ setattr or delattr). It calls none of the target's methods: on the
# target only the attribute protocol's special methods run (__getattribute__, __getattr__, __setattr__, __delattr__,
# which the gate keeps on <opaque> already), and the original value it reads is set back, never called. So the
# argument at this position is handed under a callee name of its own, "<callee>#target", a protocol that calls no
# ordinary method. What else the call is handed (new, return_value, side_effect, wraps) is kept by the mock and handed
# to whoever calls it: it escapes as before. The attribute it rebinds is recorded as a store through another object
# (valueflow's attr_stores), so every read of that name is told.
PATCH_TARGETS = {"unittest.mock._patcher.object": 0}
for _callee in PATCH_TARGETS:
    OBJECT_PROTOCOLS[_callee + "#target"] = set()


def patch_target(target: Optional[str], position: int) -> Optional[str]:
    """The callee name an argument is handed under: `<callee>#target` for a patch target, else the callee."""
    return f"{target}#target" if target in PATCH_TARGETS and PATCH_TARGETS[target] == position else target


# Inert callees that keep what they are given (calling nothing now): an object kept there may be handed on later.
OBJECT_KEEPERS = {"builtins.list.append", "builtins.set.add", "atexit.register", "threading.Timer", "weakref.finalize",
                  "signal.signal"}


# Inert calls that hand back an argument (or a value stored with it), so an object handed to one comes back where value
# flow does not follow it: for objects these are not "none".
OBJECT_RETURNS = {"typing.cast", "builtins.dict.get", "builtins.dict.pop", "builtins.dict.copy", "builtins.dict.keys",
                  "builtins.dict.values", "builtins.dict.items", "builtins.tuple", "builtins.list", "builtins.set",
                  "builtins.frozenset"}

def _inert_target(target: Optional[str]) -> bool:
    if not target or target in NOT_INERT:
        return False
    if target in INERT or target.startswith(INERT_PREFIXES) or target in SYNC_EAGER or target in SYNC_LAZY:
        return True
    rest = target[len("builtins."):] if target.startswith("builtins.") else ""
    return bool(rest) and "." not in rest and rest.endswith(INERT_SUFFIXES)


def object_kind(kind: str, target: Optional[str]) -> str:
    """none, protocol or any: what outside code may later do with a project object that reached an escape."""
    if target in OBJECT_PROTOCOLS:
        return "protocol"
    if target in OBJECT_KEEPERS or target in OBJECT_RETURNS:
        return "any"
    if kind in ("sync", "transparent", "runner") or _inert_target(target):
        return "none"
    return "any"


def callee_object_kind(target: Optional[str]) -> str:
    """For value flow: none (calls and keeps nothing of an object: no escape), protocol (may later call the methods
    OBJECT_PROTOCOLS names), or any, for an object handed to this outside callee."""
    if target in SYNC_EAGER or target in SYNC_LAZY:
        # a synchronous callee hands what it is given to a callable (a key, map's function), whose parameters value flow
        # does not follow there: for value flow an object handed to one escapes (the gate reads it as running no
        # ordinary method of the object, which holds)
        return "any"
    found = object_kind("storing", target)
    if found == "protocol" and not OBJECT_PROTOCOLS.get(target):
        return "none"
    return found
