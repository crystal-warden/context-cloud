"""Which definition a call through `self`, `cls` or `super()` runs, for the `overridable` rule (store.certify).

A call `self.m()` in a method of class C runs the first definition of `m` in the method resolution order (MRO) of the
object's class, and the object is an instance of C or of a class below C. So the definitions that can run are found by
walking the MRO of C and of every class below C in the repository: an override in C or below it counts, and so does any
class that multiple inheritance places before the definition Jedi found (a mixin listed before C, a sibling of C that a
class below C also inherits). An override in a class beside C (another subclass of C's base, that no class below C
inherits) cannot run there. `super().m()` in C runs the first definition after C in the same MROs.

Before the narrowing the rule asked whether any class below the class of the definition Jedi found overrides it, so one
override of `unittest.TestCase.assertEqual` anywhere made every `self.assertEqual` in every test class unknown.
Calls through any other receiver (a parameter, `obj: Base`) keep that question, asked over the same
MROs, which adds the case a mixin placed before the base defines the name.

The walk is over the repository's classes and their bases as written (store._overrides reads them as the repository binds
their names), with the assumptions the rule over the whole repository made: a class outside the repository binds none of
the repository's names (a builtin class's own members are read from Python), and a base that is an import from outside
the repository is a class outside it. What the narrowing adds is knowing every class below C, so a class whose bases are
not all known (an expression, a variable, a name bound to something that is not a class) may be below any class: a call
of a name it binds, itself or through the part of its MRO the walk can read, is unknown. And it assumes the first
parameter is an instance of C or of a class below it, so it falls back to the question over the whole repository when a
method may be called with an object of any class: read through a class by name (`Square.report(circle)`, `Circle.lent =
Square.lent`, `types.MethodType(Square.bound, circle)`), read through `cls` or `__class__`, decorated by a decorator of
the repository that does not hand it back (or a wrapper calling it with the wrapper's own arguments), or a method of a
class whose instances have `__class__` assigned; a metaclass's `cls` is a class made with it, unknown when another class
binds the name. Not followed: a class held in another name (`klass = Square; klass.report(circle)`, `type(obj).report`,
`getattr(Square, name)`, `vars(Square)`), and `__class__` assigned through an object of unknown class.

Three things the class statements do not show are read from the `flows` rows of classfacts.py. A class made by
`type(name, bases, namespace)` is held as below its bases, binding the names a literal namespace lists and any name
otherwise (dynamicclasses.py). A class whose metaclass is not shown to leave the namespace alone and call no method has
no proved `self` (metaclasses.py). A model has the names Django writes onto it as it is built (`get_<field>_display`,
`get_next_by_<field>`, a reverse accessor, `get_absolute_url`), which `runs` answers as another definition
(djangoinstalls.py).
"""
from __future__ import annotations

import builtins
import re
from typing import Dict, Iterable, List, Optional, Set, Tuple

from contextcloud import djangoinstalls, dynamicclasses, metaclasses

# Decorators that hand the method itself to Python's attribute machinery (or wrap it and call it with the same arguments),
# so the first parameter stays the object or class the method was looked up on.
BENIGN_DECORATORS = (
    "builtins.classmethod", "builtins.staticmethod", "builtins.property", "functools.cached_property",
    "abc.abstractmethod", "abc.abstractproperty", "abc.abstractclassmethod", "abc.abstractstaticmethod",
    "typing.override", "typing_extensions.override", "typing.final", "typing_extensions.final",
    "typing.overload", "typing_extensions.overload", "contextlib.contextmanager", "contextlib.asynccontextmanager",
)
BENIGN_PREFIXES = ("builtins.property.", "functools.cached_property.")
# Names that hold a class rather than an instance by convention: a method read through one is read through a class.
CLASS_HOLDERS = frozenset(("cls", "klass", "kls", "mcs", "mcls", "metacls", "__class__"))
UNSURE = "?"
EXPLICIT_SUPER = re.compile(r"super\(\s*([A-Za-z_][A-Za-z0-9_]*)\s*,\s*([A-Za-z_][A-Za-z0-9_]*)\s*\)\.")


def _owner(symbol: str) -> str:
    return symbol.rsplit(".", 1)[0] if "." in symbol else ""


class Overrides:
    def __init__(self, classes: Set[str], bases: Iterable[Tuple[str, str, int, int]], opaque: Set[str], hidden: Set[str],
                 members: Dict[str, Set[str]], any_member: Set[str],
                 class_reads: Iterable[Tuple[str, str, str, int]], decorators: Dict[str, List[Tuple[Optional[str], bool]]],
                 aliases: Dict[str, Set[str]], class_writes: List[Tuple[str, str]], facts=None, reader=None,
                 module_of: Optional[Dict[str, str]] = None, env=None):
        """`bases`: (class, base, line, col) for each base followed; `opaque`: the repository's classes with a base that
        is not; `hidden`: those of them that may be below any class; `members`: the names each repository class binds
        itself (its methods, class-level names, attributes written through the class); `any_member`: classes written
        through a computed name; `class_reads`: (name, attribute, file, line) for each `Name.attribute` read in the
        repository; `decorators`: each method's decorators, as (resolved or None, whether it hands the method back called
        with the same arguments); `aliases`: the class-level names each method is bound to besides its own;
        `class_writes`: (site, class) for each assignment to `__class__` of an instance of that class or one below it;
        `facts`: the classfacts.ClassFacts rows (classes made by `type()`, metaclasses, model fields); `reader`, `module_of`
        and `env` read the names in them as the repository and the environment bind them."""
        self.facts, self.reader, self.module_of, self.env = facts, reader, module_of or {}, env
        self.classes, self.opaque, self.hidden = classes, opaque, hidden
        self.members, self.any_member = members, any_member
        self.decorators, self.aliases = decorators, aliases
        self.class_writes = sorted(set(class_writes))
        ordered: Dict[str, List[Tuple[int, int, str]]] = {}
        for cls, base, line, col in bases:
            ordered.setdefault(cls, []).append((line or 0, col or 0, base))
        self.bases = {cls: [b for _l, _c, b in sorted(set(rows))] for cls, rows in ordered.items()}
        self._children: Dict[str, Set[str]] = {}
        for cls, parents in self.bases.items():
            for parent in parents:
                self._children.setdefault(parent, set()).add(cls)
        self._caches: Dict[str, dict] = {}
        short: Dict[str, Set[str]] = {}
        for cls in classes:
            short.setdefault(cls.rsplit(".", 1)[-1], set()).add(cls)
        # (class, name) a method may be read through a class as, and the names read through `cls`-like holders
        self.read_through: Dict[Tuple[str, str], str] = {}
        self.read_by_holder: Dict[str, str] = {}
        for name, attribute, file, line in class_reads:
            site = f"{file}:{line}"
            if name in CLASS_HOLDERS:
                self.read_by_holder.setdefault(attribute, site)
                continue
            for cls in short.get(name, ()):
                for above in {cls} | self.ancestors(cls):
                    self.read_through.setdefault((above, attribute), site)

    def _memo(self, kind: str, key, compute, store: bool = True):
        """The answer of `compute` for `key`, kept for the life of this object (`store`: whether to keep it). Every
        answer the walk keeps goes through here, so the incremental certification (incremental.LiveOverrides) can
        record what each one read."""
        cache = self._caches.setdefault(kind, {})
        if key in cache:
            return cache[key]
        value = compute()
        if store:
            cache[key] = value
        return value

    # ----------------------------------------------------------------------------------------------------- the MRO
    def _closure(self, cls: str, step: Dict[str, Iterable[str]]) -> Set[str]:
        seen: Set[str] = set()
        todo = list(step.get(cls, ()))
        while todo:
            c = todo.pop()
            if c not in seen:
                seen.add(c)
                todo.extend(step.get(c, ()))
        return seen

    def descendants(self, cls: str) -> Set[str]:
        return self._memo("below", cls, lambda: self._closure(cls, self._children))

    def ancestors(self, cls: str) -> Set[str]:
        return self._memo("above", cls, lambda: self._closure(cls, self.bases))

    def mro(self, cls: str, stack: frozenset = frozenset()) -> Optional[List[str]]:
        """C3 over the bases followed; a class outside the repository is itself alone (its bases are not read).
        None when the bases cannot be linearized (Python would refuse the class) or inherit in a cycle, and for an
        `opaque` class, whose order is not known: a base bound to one of several classes (`from billing import Ledger`
        and then `from orders import *`, both binding `Ledger`) makes the class a subclass of one of them, not of their
        merge, and which one Python binds is not read here. An order is kept when it is asked for itself, not on the way
        to another's (`stack`), where a cycle may cut it short."""
        return self._memo("mro", cls, lambda: self._mro_of(cls, stack), store=not stack)

    def _mro_of(self, cls: str, stack: frozenset) -> Optional[List[str]]:
        if cls not in self.classes:
            return [cls]
        if cls in stack or cls in self.opaque:
            return None
        seqs = []
        for base in self.bases.get(cls, ()):
            order = self.mro(base, stack | {cls})
            if order is None:
                return None
            seqs.append(list(order))
        seqs.append(list(self.bases.get(cls, ())))
        out = [cls]
        while True:
            seqs = [s for s in seqs if s]
            if not seqs:
                break
            head = next((s[0] for s in seqs if not any(s[0] in t[1:] for t in seqs)), None)
            if head is None:
                out = None
                break
            out.append(head)
            for s in seqs:
                if s[0] == head:
                    s.pop(0)
        return out

    def runs(self, cls: str, name: str, owner: str, after: Optional[str] = None, seen_by_jedi: Optional[str] = None) -> str:
        """The class whose `name` an instance of `cls` runs (after `after` in the MRO, for `super()`): `owner`, a class of
        the repository or a builtin class; UNSURE when the MRO cannot be linearized, a class in it overrides attribute
        lookup itself (`__getattribute__`), or the walk does not reach `owner`."""
        return self._memo("runs", (cls, name, owner, after, seen_by_jedi),
                          lambda: self._walk(cls, name, owner, after, seen_by_jedi))

    def _walk(self, cls, name, owner, after, seen_by_jedi) -> str:
        """As the rule over the whole repository assumes, a class outside the repository and a base Jedi did not follow
        bind nothing of the repository's names, except a builtin class, whose own members are this Python's (`dict.get`).
        `seen_by_jedi` is kept for the cache key: the MRO Jedi read when it answered."""
        order = self.mro(cls)
        if order is None:
            return UNSURE
        if after is None and any("__getattribute__" in self.members.get(c, ()) for c in order if c in self.classes):
            return UNSURE         # an instance's own lookup; `super()` looks up through the super object, not this
        if owner == "builtins.object" and all(c in self.classes for c in order):
            # Every class ends in `object`, and an order made only of the repository's classes names none of the classes
            # that bind the name before it, so the walk can say who runs it (a mixin with no base, a class below it).
            order = order + [owner]
        if after is not None:
            if after not in order:
                return UNSURE
            order = order[order.index(after) + 1:]
        # A definition outside the repository that the walk does not reach (`BaseException.__init__` above `Exception`,
        # whose bases are not read) is found past the first class outside the repository: from there on the lookup is
        # in code Jedi answered from, unless a class of the repository later in the order binds the name, which may stand
        # before the definition among the bases not read (`class D(C, Other)` with `Other` below the same outside class).
        beyond = owner not in self.classes and owner not in order
        for at, c in enumerate(order):
            if c in self.classes and djangoinstalls.writes(self, c, name):
                return djangoinstalls.INSTALLED + c
            if c == owner:
                return owner
            if c in self.classes:
                if name in self.members.get(c, ()) or c in self.any_member:
                    return c
                continue
            if beyond:
                later = [x for x in order[at + 1:] if x in self.classes and (
                    name in self.members.get(x, ()) or x in self.any_member)]
                return later[0] if later else owner
            if c.startswith("builtins.") and isinstance(getattr(builtins, c[len("builtins."):], None), type):
                if name in vars(getattr(builtins, c[len("builtins."):])):
                    return c
        return UNSURE

    # ------------------------------------------------------------------------------------------------- the checks
    def hidden_below(self, name: str, owner: str) -> Optional[str]:
        """A class that may be below any class (a base the index does not follow) and binds `name`, itself or through a
        class in the part of its MRO the walk can read (`class Temp(base, Mixin, TestCase)` with `base` unknown runs
        `Mixin`'s before `TestCase`'s), other than `owner`; or None."""
        return self._memo("hidden", (name, owner), lambda: self._hidden_binder(name, owner))

    def _hidden_binder(self, name: str, owner: str) -> Optional[str]:
        for c in sorted(self.hidden):
            binders = [b for b in (self.mro(c) or [c]) if b in self.classes and b != owner and (
                name in self.members.get(b, ()) or b in self.any_member)]
            if binders:
                return c if binders[0] == c else f"{c} (through {binders[0]})"
        return None

    def _hidden_reason(self, name: str, owner: str) -> Optional[str]:
        found = self.hidden_below(name, owner)
        return f"{found}, whose bases are not all known, binds {name}" if found else dynamicclasses.reason(self, name, owner)

    def below(self, cls: str) -> List[str]:
        return [cls] + sorted(self.descendants(cls))

    def _differs(self, start: str, name: str, owner: str, after: Optional[str], seen_by_jedi: Optional[str],
                 definite: bool = False) -> Optional[str]:
        """In words, the first class at or below `start` whose instances may not run `owner`'s `name`, or None; with
        `definite`, only a class that runs another definition the walk names."""
        return self._memo("check", (start, name, owner, after, seen_by_jedi, definite),
                          lambda: self._first_differing(start, name, owner, after, seen_by_jedi, definite))

    def _first_differing(self, start, name, owner, after, seen_by_jedi, definite) -> Optional[str]:
        for cls in self.below(start):
            ran = self.runs(cls, name, owner, after, seen_by_jedi)
            if ran != owner and not (definite and ran == UNSURE):
                if ran.startswith(djangoinstalls.INSTALLED):
                    return djangoinstalls.reason(self, ran[len(djangoinstalls.INSTALLED):], name)
                return (f"{cls} runs {ran}.{name}" if ran != UNSURE else
                        f"which {name} {cls} runs cannot be read from the repository")
        return None

    def escapes(self, method: str) -> Optional[str]:
        """Why the first parameter of `method` may be an object of any class, or None."""
        cls, _, short = method.rpartition(".")
        decorators = self.decorators.get(method, [])
        classmethod = any(deco == "builtins.classmethod" for deco, _ in decorators)
        for deco, harmless in decorators:
            if deco is None or not (harmless or deco in BENIGN_DECORATORS or deco.startswith(BENIGN_PREFIXES)):
                return (f"{method} is decorated by {deco or 'a decorator that does not resolve'}, which may call it with an "
                        "object of any class")
        if classmethod:
            return None
        for name in {short} | self.aliases.get(method, set()):
            site = self.read_through.get((cls, name))
            if site:
                return f"{cls}.{name} is read through a class at {site}, so it may be called with an object of any class"
            site = self.read_by_holder.get(name)
            if site:
                return f"{name} is read through a class held in a name at {site}"
        site = self.reclassed().get(cls)
        if site:
            return f"an object whose methods include {cls}'s may change class while they run (__class__ is assigned at {site})"
        return None

    def binders(self, name: str) -> List[str]:
        """The repository's classes that bind `name` themselves (a method, a class-level name, an attribute written
        through the class), or any name (written through a computed name), sorted."""
        return self._memo("binders", name, lambda: sorted(
            c for c in self.classes if name in self.members.get(c, ()) or c in self.any_member
            or djangoinstalls.writes(self, c, name)))

    def through_escaped(self, method: str, target: str) -> Optional[str]:
        """Why a call of `target` through the first parameter of `method` may run something else when that parameter may
        be an object of any class (`escapes`): under the closed world, any class of the repository other than the
        target's that binds the name may be that object (`Account.go(AccountOther())`, where `AccountOther` is no
        subclass of `Account` and binds `apply`, runs `AccountOther.apply` for `self.apply()` in `go`). The question
        over the target's class and the classes below it (`through_any`) does not see a class beside or unrelated."""
        owner, _, name = target.rpartition(".")
        why = self.escapes(method) if owner else None
        if not why:
            return None
        others = [c for c in self.binders(name) if c != owner]
        if not others:
            return None
        return f"{why}, and {others[0]} binds {name}" + (f" (and {len(others) - 1} more)" if len(others) > 1 else "")

    def reclassed(self) -> Dict[str, str]:
        """The classes whose methods may be running on an object when its `__class__` is assigned: every class in the
        MRO of the class written through, or of a class below it, with the site."""
        return self._memo("reclassed", None, self._reclassed_now)

    def _reclassed_now(self) -> Dict[str, str]:
        found: Dict[str, str] = {}
        for site, cls in self.class_writes:
            for below in self.below(cls):
                for c in self.mro(below) or [below]:
                    found.setdefault(c, site)
        return found

    def confined(self, kinds: Iterable[str], owner: str, name: str, env) -> bool:
        """Whether an object of one of the repository's classes `kinds`, or of a class of the repository below one, runs
        `owner`'s `name` where `owner` is a class of the environment (envclasses.py): every such class reaches `owner`, and
        no class in its bases, the repository's and the environment's, binds `name` besides `owner` and what `owner`
        inherits. False when a class asked is not the repository's, has a base the index does not follow, an order that
        cannot be read, a base of the environment the scan lost, or computes attributes (`__getattribute__`)."""
        return self._memo("confined", (tuple(sorted(kinds)), owner, name),
                          lambda: self._confined_now(sorted(kinds), owner, name, env))

    def _confined_now(self, kinds, owner: str, name: str, env) -> bool:
        beyond = {owner} | env.ancestors(owner)
        reclassed = self.reclassed()
        for kind in kinds:
            if kind not in self.classes:
                return False
            for cls in self.below(kind):
                if cls in self.hidden or cls in self.opaque or cls in reclassed or self.mro(cls) is None:
                    return False
                above, todo = set(), [cls, *self.ancestors(cls)]
                while todo:
                    c = todo.pop()
                    if c in above:
                        continue
                    above.add(c)
                    if c not in self.classes:
                        if env.lost(c) or not (env.knows(c) or c.startswith("builtins.")):
                            return False
                        todo.extend(env.bases(c))
                if owner not in above:
                    return False
                for c in above:
                    if c in self.classes:
                        if "__getattribute__" in self.members.get(c, ()) or c in self.any_member:
                            return False
                        if c not in beyond and name in self.members.get(c, ()):
                            return False
                    elif env.knows(c):
                        if "__getattribute__" in env.names(c):
                            return False
                        if c not in beyond and name in env.names(c):
                            return False
                    elif c not in beyond and c.startswith("builtins.") and name in env.names(c):
                        return False
        return True

    def through_self(self, method: str, target: str) -> Tuple[bool, Optional[str]]:
        """(narrowed, reason): whether the narrowing applies to a call of `target` through the first parameter of
        `method`, and when it does, why the call may run something else (None: it cannot)."""
        cls = _owner(method)
        owner, _, name = target.rpartition(".")
        if cls not in self.classes or not owner:
            return False, None
        if "builtins.type" in self.ancestors(cls):
            # A metaclass's `cls` is a class made with it, whose own MRO is searched before the metaclass's: any class of
            # the repository that binds the name may be it.
            related = set(self.below(cls)) | self.ancestors(cls)
            binds = sorted(c for c in self.classes if name in self.members.get(c, ()) and c not in related)
            if binds:
                return True, f"{cls} is a metaclass, and a class made with it runs its own {name}, as {binds[0]} binds it"
        unproved = metaclasses.unproved(self, cls)
        if unproved:
            return True, f"self in {method} is not shown to be an instance of {cls}, since {unproved}"
        if self.escapes(method) or not self.reached(cls, owner):
            return False, None
        return True, self._hidden_reason(name, owner) or self._differs(cls, name, owner, None, cls)

    def through_super(self, method: str, callee_text: Optional[str], first: Optional[str], target: str) -> Optional[str]:
        """Why `super().name()` in `method` may run something other than `target`, or None. Only the forms that mean the
        method's own class are read (`super()`, `super(C, self)`); another stays as Jedi answered."""
        cls = _owner(method)
        owner, _, name = target.rpartition(".")
        if cls not in self.classes or not owner or not callee_text:
            return None
        if not callee_text.startswith("super()."):
            match = EXPLICIT_SUPER.match(callee_text)
            if not match or match.group(1) != cls.rsplit(".", 1)[-1] or (first and match.group(2) != first.rsplit(".", 1)[-1]):
                return None
        unproved = metaclasses.unproved(self, cls)
        if unproved:
            return f"self in {method} is not shown to be an instance of {cls}, since {unproved}"
        if not self.reached(cls, owner):
            return None
        return self._hidden_reason(name, owner) or self._differs(cls, name, owner, cls, cls)

    def reached(self, cls: str, owner: str) -> bool:
        """Whether `owner` is a class whose members `cls`'s lookup may reach: in its MRO, or outside the repository
        above a class outside it that the MRO holds. A target owned by anything else (a class held in an attribute,
        `self.factory()` reaching a class nested in a function) is not a method found through the MRO."""
        order = self.mro(cls)
        if order is None:
            return True                 # the walk answers unsure
        if owner == "builtins.object":
            return True                 # every class ends in object, a mixin with no base included
        if owner in order:
            return True
        return owner not in self.classes and any(c not in self.classes for c in order[1:])

    def rebound(self, method: str, name: str, plain: Set[str]) -> Optional[str]:
        """Why `self.name` (or `cls.name`) in `method` may be bound differently for an object that is not exactly a
        `method`'s class, or None: two classes the object may be run different bindings of the class-level attribute
        `name`, so whatever Jedi followed it to (the base's class, function or module) is not what the call reaches.
        `plain` are the classes that bind `name` other than by a `def`; none of them, and the question is the one `runs`
        and `through_self` already ask (an override of a method). The classes are those of `method`'s MRO and below, or
        every class that binds the name when the method may run with an object of any class (`escapes`)."""
        return self._memo("rebound", (method, name), lambda: self._rebound_now(method, name, plain))

    def _rebound_now(self, method: str, name: str, plain: Set[str]) -> Optional[str]:
        cls = _owner(method)
        if cls not in self.classes or "builtins.type" in self.ancestors(cls):
            return None
        binders = self.binders(name)
        if not any(b in plain for b in binders):
            return None
        if self.escapes(method):
            return (f"{method} may run with an object of any class, and {len(binders)} classes bind {name}: "
                    + ", ".join(binders[:3])) if len(binders) > 1 else None
        first: Dict[str, Optional[str]] = {}
        for c in self.below(cls):
            order = self.mro(c)
            if order is None:
                return f"which {name} {c} binds cannot be read from the repository"
            first[c] = next((b for b in order if b in self.classes and (
                name in self.members.get(b, ()) or b in self.any_member)), None)
        found = set(first.values())
        if len(found) > 1:
            by = sorted(c for c, b in first.items() if b != first[cls])
            return (f"{name} is bound differently below {cls}: {cls} reads {first[cls] or 'a binding outside the repository'}"
                    f", {by[0]} reads {first[by[0]] or 'a binding outside the repository'}")
        return self._hidden_reason(name, first[cls] or "")

    def through_any(self, target: str) -> Optional[str]:
        """Why a call of `target` through any object of its class or a class below may run something else: the rule
        over the whole repository, asked over the MROs, with its assumptions (a class it cannot place, or whose order
        it cannot read, is not counted, as before the narrowing), so it adds only an override the walk names (a mixin
        placed before the definition)."""
        owner, _, name = target.rpartition(".")
        if not owner:
            return None
        return self._differs(owner, name, owner, None, owner, definite=True)
