"""Witnesses: for a certified call, the assumptions its certainty rests on, each with the evidence that holds today and what
would break it (docs/evidence.md, "Witnesses").

**Computed on read, stored nowhere.** A witness is made from the tables certification itself reads: the incremental
engine's state for the connection and tier (`incremental.State`, the same `_Rules` object that judged the call, its
`names`, `patched`, `overrides`, `decorated` ... tables) and the index's `symbols` and `files`. No new table and no index
format. If the connection has no state yet (a fresh process), the first witness builds it, which is one full certification
of the tier; every witness after is a few lookups. The rules' own judgement is run again on the call as a check: a call
certification holds as certain that the rules would now judge otherwise raises `Disagreement`, so a witness cannot say
"holds" about something certification does not.

**One assumption per rule the call passed** (`store.RULES`), where the rule has something to say about this call: the
rule, the claim in words, the evidence (counts and `file:line` places), what would break it, and where there is a plain
edit that breaks it (`violation`, which `contextcloud.falsify` applies and re-indexes). For a call that is not certain, the
witness names the rule that downgraded it and its note, so the answer exists for every edge.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Dict, List, Optional, Tuple

from contextcloud import incremental
from contextcloud.store import DESCRIPTORS, _interface, _Names, _owner, preloaded_modules

# The rules a one-line witness (the context packs') leaves out, because they hold of nearly every call and say little.
QUIET = ("descriptor", "loaded", "protocol", "interface", "declared", "unbound", "returned", "stale")

# The order in which `counter_witness` chooses the smallest change to the known semantic world that breaks certainty:
# an override in an existing workspace subclass < a new subclass < a second definition in the defining file < a patch from
# another file < a workspace module shadowing an outside module; ties break by fewest files touched, then rule order.
COUNTER_ORDER = ("override_existing", "override_new", "second_definition", "patch", "shadow")


class Disagreement(AssertionError):
    """The rules judge a call that certification holds as certain otherwise: the witness would be wrong."""


_writable: Dict[int, bool] = {}


def _check_writable(db: sqlite3.Connection) -> None:
    """Certification rewrites the edges' answers, so a witness needs a connection that can write (the indexer's). A
    read-only one raises `sqlite3.OperationalError` at once, not after building the tables."""
    key = id(db)
    if key not in _writable and db.in_transaction:
        _writable[key] = True            # a writing transaction is open already
    if key not in _writable:
        try:
            db.execute("BEGIN IMMEDIATE")
            db.rollback()
            _writable[key] = True
        except sqlite3.OperationalError:
            _writable[key] = False
    if not _writable[key]:
        raise sqlite3.OperationalError("a witness needs a writable connection to the index (certification rewrites answers)")


def _state(db: sqlite3.Connection, tier: str):
    """The engine's state for this connection and tier, made if the process has none (one full certification)."""
    state = incremental.state_of(db, tier)
    if state is None or not state.ready:
        _check_writable(db)
        state = incremental.State(db, tier)
        incremental._states[(id(db), tier)] = state
    if not state.stored:
        state.certify(db)      # a no-op when no file's row moved since it was last certified
    return state


def read_stored_certification(db: sqlite3.Connection) -> bool:
    """Prepare a connection that cannot write to give witnesses of the saved tier from the answers the last certification
    stored. True when they are current (incremental.holds_stored), so no certification runs and the index is not
    written. False when they are not, and the caller then works on a copy it may certify."""
    return incremental.read_stored(db, "saved")


def _views(tier: str):
    if tier == "working":
        return "working_edges", "working_symbols"
    return "(SELECT * FROM edges WHERE tier = 'saved')", "(SELECT * FROM symbols WHERE tier = 'saved')"


def _places(db, sym_view: str, symbol: str, limit: int = 4) -> List[str]:
    return [f"{f}:{l}" for f, l in db.execute(
        f"SELECT file, line FROM {sym_view} WHERE symbol = ? ORDER BY file, line LIMIT ?", (symbol, limit))]


def _kind(db, sym_view: str, symbol: str) -> Optional[str]:
    row = db.execute(f"SELECT symbol_kind FROM {sym_view} WHERE symbol = ? LIMIT 1", (symbol,)).fetchone()
    return row[0] if row else None


def _listed(items, limit: int = 6) -> str:
    items = list(items)
    return ", ".join(items[:limit]) + (f" and {len(items) - limit} more" if len(items) > limit else "")


def _assumption(rule: str, claim: str, evidence: List[str], locations: List[str], breaks: str, short: Optional[str] = None,
                violation: Optional[Dict] = None) -> Dict:
    return {"rule": rule, "claim": claim, "evidence": evidence, "locations": locations, "breaks": breaks,
            "short": short, "violation": violation}


def _row(db, view: str, file: str, line: int, col: Optional[int]) -> List[tuple]:
    sql = (f"SELECT 0, raw_target, via, via_binding, receiver_types, receiver_from, file, line, col, name, subject,"
           f" target, resolution, note, raw_resolution, outside, dist, dist_version, candidates, receiver_class, binding FROM {view}"
           " WHERE kind = 'calls' AND file = ? AND line = ?")
    args = [file, line]
    if col is not None:
        sql += " AND col = ?"
        args.append(col)
    return db.execute(sql + " ORDER BY col", args).fetchall()


def witness(db: sqlite3.Connection, tier: str, file: str, line: int, col: Optional[int] = None) -> Optional[Dict]:
    """The witness of the call at `file:line` (and `col`, the column of the callee's name; the first call of the line that
    is certain, else the first, when it is not given). None when the line has no call. See the module docstring."""
    found = witnesses(db, tier, file, line, col)
    if not found:
        return None
    certain = [w for w in found if w["certified"]]
    pick = (certain or found)[0]
    if len(found) > 1:
        pick = {**pick, "others_on_line": [w["col"] for w in found if w is not pick and not (w["col"] == pick["col"])]}
    return pick


def witnesses(db: sqlite3.Connection, tier: str, file: str, line: int, col: Optional[int] = None) -> List[Dict]:
    """Every call at the line (or the one at `col`), each with its witness."""
    if tier == "working" and not db.execute("SELECT 1 FROM files WHERE tier = 'working' LIMIT 1").fetchone():
        tier = "saved"           # no buffer: the working view is the saved one
    edge_view, sym_view = _views(tier)
    rows = _row(db, edge_view, file, line, col)
    if not rows:
        return []
    state = _state(db, "working" if tier == "working" else "saved")
    files = db.execute("SELECT count(*) FROM files WHERE tier = 'saved'").fetchone()[0]
    return [_one(db, state, sym_view, r, files, tier) for r in rows]


def _one(db, state, sym_view: str, r: tuple, files: int, tier: str) -> Dict:
    judged, (target, resolution, note, raw_resolution, outside, dist, dist_version, cands) = (*r[:11], r[19], r[20]), r[11:19]
    base = {"file": r[6], "line": r[7], "col": r[8], "tier": tier, "caller": r[10], "call": r[9]}
    rules = state.rules
    # the flows of the call's callee, which the rule on the receiver's class reads (the engine keeps them only while it judges)
    rules.callee_flows = state._callee_flows(state._read(
        db, {r[6]: state._signatures(db)[r[6]][0]}, only_callees=True).values()) if raw_resolution == "semantic" else {}
    try:
        return _judged(db, state, sym_view, r, files, tier, judged, target, resolution, note, raw_resolution, outside,
                       dist, dist_version, cands, base)
    finally:
        rules.callee_flows = {}


def _judged(db, state, sym_view, r, files, tier, judged, target, resolution, note, raw_resolution, outside, dist,
            dist_version, cands, base) -> Dict:
    rules = state.rules
    unwrapped = bool(note) and note.startswith("unwrapped:")
    if unwrapped and resolution == "semantic":
        # contextcloud/unwrap.py made this call certain after the rules ran, from Jedi's wrapper or stub or from nothing:
        # the usual assumptions are read for the target it chose, and its note is one more, with what would break it
        judged = (judged[0], target, *judged[2:])
        assumptions = _assumptions(db, state, sym_view, judged, outside, dist, dist_version, files)
        from contextcloud import djangoruntime
        breaks = {djangoruntime.ADMIN_SITE_NOTE: "the admin site or the method written to from outside, an admin config that "
                                                 "names another default_site, a Django whose DefaultAdminSite differs",
                  djangoruntime.VIEW_REQUEST_NOTE: "a call of the view, processor or middleware with another object, a decorator "
                                                   "that changes the request, a middleware that passes on another request, "
                                                   "a write to GET, POST or session, a request class below HttpRequest, "
                                                   "another SESSION_ENGINE"}
        assumptions.append(_assumption(
            "unwrapped", note, [note], [f"{r[6]}:{r[7]}"],
            next((text for prefix, text in breaks.items() if note.startswith(prefix)),
                 "a manager declared by the model or a base, the name bound again, the class or module written to from outside"),
            short=note.split(": ", 1)[1].split(";")[0][:80]))
        base.update(certified=True, certainty="semantic", target=target, assumptions=assumptions,
                    summary=one_line({"certified": True, "assumptions": assumptions}))
        return base
    found = rules.judge(judged) if raw_resolution == "semantic" else None
    if resolution != "semantic":
        rule = "unwrapped" if unwrapped else (found[1] if found else None) or (
            note.split(":", 1)[0] if note and ":" in note else None)
        base.update(certified=False, certainty=resolution, rule=rule, raw_target=r[1], note=note,
                    candidates=json.loads(cands) if cands else [],
                    reason=(f"downgraded by the `{rule}` rule: {note}" if rule else
                            f"not resolved to one definition: {note or 'Jedi gave no certain answer'}"))
        return base
    if found is not None:
        raise Disagreement(f"{r[6]}:{r[7]}: the rules now judge {r[1]} as {found[1]} ({found[-1]}), "
                           "which certification holds as certain")
    assumptions = _assumptions(db, state, sym_view, judged, outside, dist, dist_version, files)
    base.update(certified=True, certainty="semantic", target=target, assumptions=assumptions,
                summary=one_line({"certified": True, "assumptions": assumptions}))
    return base


def one_line(w: Dict, limit: int = 4) -> str:
    """A compact witness for a context pack: the assumptions that carry information, in a line."""
    if not w.get("certified"):
        return ""
    parts = [a["short"] for a in w["assumptions"] if a.get("short") and a["rule"] not in QUIET]
    return "; ".join(parts[:limit])


def _assumptions(db, state, sym_view, row, outside, dist, dist_version, files) -> List[Dict]:
    _rowid, target, via, via_binding, receiver_types, receiver_from, cfile, cline, ccol, callee, caller = row[:11]
    receiver_class = row[11] if len(row) > 11 else None
    variable = row[12] if len(row) > 12 else None
    R = state.rules
    names, module_of = R.names, R.module_of
    at = f"{cfile}:{cline}"
    owner = _owner(target)
    short = target.rsplit(".", 1)[-1]
    out: List[Dict] = []
    defs = _places(db, sym_view, target)
    kind = _kind(db, sym_view, target)
    shown = target if not outside else f"{target} ({dist or outside})"

    # what the call reads: as in _Rules.judge
    read, bindings, holder_made = None, set(), None
    if via == "name" and callee:
        read = names.read(module_of.get(cfile), caller, callee)
    elif via == "module" and via_binding in R.modules and callee and "." in callee:
        read = f"{via_binding}.{callee.rsplit('.', 1)[-1]}"
    elif via == "receiver_call" and via_binding:
        holder_made = names.read(module_of.get(cfile), caller, via_binding)
    elif via is None and callee and "." in callee and callee.split(".", 1)[0].isidentifier():
        holder_made = names.read(module_of.get(cfile), caller, callee.split(".", 1)[0])
    if read:
        bindings = names.identities(_owner(read), read.rsplit(".", 1)[-1])
    bound = via_binding if via == "name" and via_binding else target

    # rebound
    ev, locs = [], list(defs)
    if outside:
        ev.append(f"{target} is outside the workspace ({dist or outside} {dist_version or ''}).".replace(" .", "."))
        ev.append("the rule reads the workspace only; a workspace definition of the name would be found as a second binding")
        locs = locs or [f"{cfile}:{cline}"]
    else:
        count = max(len(defs), 1)
        ev.append(f"{target} has {count} definition in the workspace" + (f": {_listed(defs)}" if defs else ""))
    if read:
        ev.append(f"the name `{callee}` read at {at} is bound once, as {read}: " + _Names.describe(bindings or {("def", read, 0)}))
    if holder_made:
        ev.append(f"the receiver is made from {holder_made}, bound once")
        locs += _places(db, sym_view, holder_made, 2)
    out.append(_assumption(
        "rebound", f"{target} has one definition" + (f", and `{callee}` is bound once where it is read" if read else ""),
        ev, locs or [at],
        f"a second definition of {bound}, or an import or star import binding the same name to something else",
        short=f"{short} defined once ({defs[0] if defs else at})",
        violation={"kind": "second_definition", "symbol": bound, "file": defs[0].split(":")[0] if defs else None}))

    # patched
    guarded = sorted({s for s in (target, via_binding if via == "name" else None, read) if s}
                     | ({f"{variable}.{short}"} if variable else set()))
    writes_any = R.patched_any.get(owner) if hasattr(R.patched_any, "get") else None
    if writes_any is None and variable and hasattr(R.patched_any, "get"):
        writes_any = R.patched_any.get(variable)
    ev = [f"no assignment, deletion or patch of {_listed(guarded)} in {files} indexed files",
          f"no write by a computed name (setattr, globals()[name], mock.patch.object) on {owner}"]
    held = json.loads(receiver_types) if receiver_types else []
    if len(held) == 1 and held[0] in R.classes and callee and "." in callee:
        ev.append(f"{held[0]}.{callee.rsplit('.', 1)[-1]} is not assigned through an instance more than once or beside the "
                  "class's own definition")
    if writes_any:
        raise Disagreement(f"{at}: {owner} has computed writes {writes_any} yet the call is certain")
    out.append(_assumption(
        "patched", f"{target} is never assigned, deleted or patched", ev, defs or [at],
        f"any assignment, deletion or patch of {target} (`{owner}.{short} = ...`, setattr, delattr, monkeypatch.setattr, "
        f"mock.patch), or a write to {owner} by a computed name",
        short=f"no patch of {short} in {files} files", violation=({"kind": "patch", "symbol": target, "owner": owner} if owner in R.modules or owner in R.classes else None)))

    # unbound
    if via in ("name", "module") and callee:
        module = via_binding if via == "module" else module_of.get(cfile)
        stars = R.names.stars.get(module, []) if hasattr(R.names, "stars") else []
        out.append(_assumption(
            "unbound", f"no star import leaves `{callee.rsplit('.', 1)[-1]}` out between the call and its definition",
            [f"{module} has {len(stars)} star import(s)" + (f": {_listed(s for _k, s in stars)}" if stars else "")
             + "; none stands between the call and the definition (the name is bound where it is read)"],
            defs or [at], "a star import of a module whose __all__ leaves the name out, standing in place of its definition",
            violation=None))

    # returned
    starts = sorted({s for s in (via_binding, read, target) if s})
    decos = [(s, d) for s in starts for d in R.decorated.get(s, ())]
    flows = R.callee_flows.get((cfile, cline, ccol), ()) if isinstance(R.callee_flows, dict) else ()
    ev = ([f"{s} is decorated by {d[0]} at {d[1]}:{d[2]}, whose returns read no name bound twice or patched" for s, d in decos]
          or [f"no function of the repository that returns a decorator or factory result is on the way to {short}"])
    out.append(_assumption(
        "returned", "no return on the way to the callee reads a name bound more than once or patched", ev,
        [f"{d[1]}:{d[2]}" for _s, d in decos] or defs or [at],
        "a decorator or factory on the way that returns a name bound twice or patched",
        short=f"{len(decos)} decorator(s) on the path checked" if decos else None))

    # overridable, below a class of the environment (the standard library, an installed package): the judgement of
    # `_Rules.through_environment`, which reads the environment's classes (envclasses.py) and not the index
    env = getattr(R, "envclasses", None)
    if (env is not None and target and owner and owner not in R.classes and env.knows(owner) and callee and "." in callee
            and callee.rsplit(".", 1)[-1] == short and not (via == "receiver_call" and via_binding == "super")):
        made = R.exact_classes(via, via_binding, callee, cfile, cline, ccol, environment=True)
        if made:
            out.append(_assumption(
                "overridable", f"the receiver is made by the program from {_listed(sorted(made))}, each of which runs {target}",
                [f"every value the receiver can hold is a construction of {_listed(sorted(made))}; each one's method "
                 f"resolution order, read from {env.origin(owner)} where the class is its, reaches {owner} first for {short}"],
                defs or [at],
                f"another value reaching the receiver, or a class binding {short} before {owner} in the order of "
                f"{_listed(sorted(made))}",
                short=f"made from {_listed(sorted(made))}, which runs {owner}'s {short}"))
        elif (not owner.startswith("builtins.") and via != "param" and receiver_class
              and R.overrides.confined(json.loads(receiver_class), owner, short, env)):
            kinds = sorted(json.loads(receiver_class))
            out.append(_assumption(
                "overridable", f"no class that the receiver may be binds {short} before {owner}",
                [f"the receiver is a {_listed(kinds)}, the repository's, and so are the classes below it; each one's bases, "
                 f"the repository's and {env.origin(owner)}'s, reach {owner}, and none besides {owner} and what {owner} "
                 f"inherits binds {short}"],
                defs or [at],
                f"a class of the repository below {_listed(kinds)}, or a base of one, that binds {short} before {owner}, "
                f"or an object of another class held where the receiver is",
                short=f"the receiver is a {_listed(kinds)}, whose classes do not override {short}"))
        elif not owner.startswith("builtins."):
            below = sorted(env.descendants(owner))
            out.append(_assumption(
                "overridable", f"no class of the environment below {owner} runs another {short}",
                [f"{len(below)} class(es) below {owner} in {env.origin(owner)} were read, none binds {short} itself or "
                 f"through a class it inherits besides {owner} and what {owner} inherits"],
                defs or [at],
                f"an installed package or the standard library defining a subclass of {owner} that binds {short} "
                "(an upgrade, a new package)",
                short=f"{len(below)} subclasses of {owner} in the environment, none binds {short}"))

    # overridable: the judgement's three paths (through a parameter, through an object of one known class, through super())
    if via == "param" and target and owner:
        ov = R.overrides
        function = _owner(via_binding) if via_binding else None
        narrowed = bool(function and function in R.methods and R.first_parameter.get(function) == via_binding
                        and function not in R.static and via_binding not in R.multiply_defined
                        and ov.through_self(function, target)[0])
        root = _owner(function) if narrowed else owner
        below = sorted(ov.descendants(root)) if (root in R.classes or narrowed) else sorted(ov.descendants(root))
        sites = [p for c in below for p in _places(db, sym_view, c, 1)]
        ev = [f"{len(below)} class(es) below {root} checked, none runs another {short}" + (f": {_listed(sites)}" if sites else "")
              if below else f"{root} has no subclass in the workspace"]
        if narrowed:
            ev.append(f"called through the first parameter of {function}, so the object is a {root} or a class below it; the "
                      f"method resolution orders of those classes were searched for another {short}")
            if not ov.escapes(function):
                ev.append(f"{function} is not read through a class by name, nor decorated in a way that changes its object")
        else:
            ev.append(f"reached through a parameter ({via_binding}): every class of the workspace below {root} may be the object")
        if ov.hidden:
            ev.append(f"{len(ov.hidden)} class(es) whose bases the index cannot read were considered, none binds {short}")
        out.append(_assumption(
            "overridable", f"no class {root} may be, or any below it, runs another {short} than {target}", ev,
            (defs + sites) or [at],
            f"a subclass of {root} defining {short}, a class-level name or an attribute write binding {short} on a class "
            f"below {root}, or a mixin placed before {owner} in a method resolution order",
            short=(f"{len(below)} subclasses of {root}, none overrides {short}" if below else f"{root} has no subclass"),
            violation={"kind": "override", "owner": root, "name": short, "symbol": target,
                       **({"subclass": below[0]} if below else {})}))
    elif via != "param" and target and owner and not (via == "receiver_call" and via_binding == "super"):
        held_class = None
        if via == "receiver_call" and via_binding:
            maker = names.read(module_of.get(cfile), caller, via_binding)
            found = names.identities(_owner(maker), via_binding) if maker else set()
            held_class = next(iter(found))[1] if len(found) == 1 and next(iter(found))[0] == "def" else None
        elif len(held) == 1:
            held_class = held[0]
        if held_class in R.classes and held_class != owner:
            order = R.overrides.mro(held_class) or [held_class]
            out.append(_assumption(
                "overridable", f"the object is a {held_class}, which runs {target}",
                [f"the object is a {held_class}; its method resolution order is {_listed(order)}; the first class in it "
                 f"binding {short} is {owner}"],
                (_places(db, sym_view, held_class, 1) + defs) or [at],
                f"{held_class}, or a class before {owner} in its method resolution order, binding {short} (a def, a class "
                "level name, an attribute write)",
                short=f"a {held_class}: its first {short} is {owner}'s",
                violation={"kind": "patch", "symbol": f"{held_class}.{short}", "owner": held_class}))
    if via in (None, "receiver_call") and target and owner and callee and "." in callee and not (
            via == "receiver_call" and via_binding == "super"):
        exact = R.exact_classes(via, via_binding, callee, cfile, cline, ccol)
        if exact:
            out.append(_assumption(
                "overridable", f"the receiver is made by the program from {_listed(sorted(exact))}, each of which runs {target}",
                [f"every value the receiver can hold is a construction of {_listed(sorted(exact))}; each one's method "
                 f"resolution order reaches {owner} first for {short}"],
                (_places(db, sym_view, sorted(exact)[0], 1) + defs) or [at],
                f"another value reaching the receiver (a parameter, a return of another class), or a class binding {short} "
                f"before {owner} in the order of {_listed(sorted(exact))}",
                short=f"made from {_listed(sorted(exact))}, which runs {owner}'s {short}"))
        elif owner in R.classes:
            below = sorted(R.overrides.descendants(owner))
            out.append(_assumption(
                "overridable", f"no class below {owner} runs another {short}, so the receiver's class does not matter",
                [f"no class below {owner} binds {short}, itself or through its method resolution order"],
                defs or [at], f"a subclass of {owner} defining {short}, or binding it at class level or as an attribute",
                short=f"no subclass of {owner} overrides {short}",
                violation={"kind": "override", "owner": owner, "name": short, "symbol": target,
                           **({"subclass": below[0]} if below else {})}))
    if via == "receiver_call" and via_binding == "super" and target and owner:
        out.append(_assumption(
            "overridable", f"super() in {caller} reaches {target}",
            [f"the classes after {_owner(caller)} in its method resolution orders bind {short} first at {owner}"],
            defs or [at], f"a class between {_owner(caller)} and {owner} in a method resolution order binding {short}"))

    # parameter
    if via == "name" and callee:
        out.append(_assumption(
            "parameter", f"`{callee}` is not a parameter, whose value its callers would choose",
            [f"`{callee}` resolves to {bound}" + (f", a {kind}" if kind else "") + f", not to a parameter of {caller}"],
            defs or [at], f"making `{callee}` a parameter of {caller} (def {caller.rsplit('.', 1)[-1]}({callee}=...))"))

    # descriptor
    out.append(_assumption(
        "descriptor", "the call reaches the function itself, not classmethod, staticmethod or property machinery",
        [f"resolved to {target}" + (f", a {kind}" if kind else "") + f", not to {', '.join(d.rstrip('.') for d in DESCRIPTORS)}"],
        defs or [at], "wrapping the function in classmethod, staticmethod or property so Jedi resolves to the wrapper"))

    # loaded
    out.append(_assumption(
        "loaded", "the callee does not come from code loaded by name at run time",
        [f"{len(R.loaded_sites)} call(s) in the index read a loaded value; this one does not"
         + (f" (its callee flows from {_listed(s for _k, s in flows)})" if flows else "")],
        [at], "assigning the callee from importlib.import_module, __import__, an entry point's load or sys.modules"))

    # protocol, interface
    if "." in target and owner not in R.modules:
        bases = sorted(R.parents.get(owner, ())) if hasattr(R.parents, "get") else []
        out.append(_assumption(
            "protocol", f"{owner} is not a Protocol",
            [f"{owner}" + (f" inherits {_listed(bases)}" if bases else " has no repository bases") + "; "
             f"{len(R.protocols)} Protocol class(es) in the index, not this one"],
            (_places(db, sym_view, owner, 1) or defs or [at]), f"{owner} inheriting typing.Protocol"))
        if _interface(target) is None:
            out.append(_assumption(
                "interface", f"{owner} is not an abstract interface class of typing, collections.abc or io",
                [f"{owner} is not among the interface classes of typing, collections.abc and io"],
                (_places(db, sym_view, owner, 1) or defs or [at]), "the call resolving to an abstract interface class"))

    # declared
    if receiver_from or held:
        ev = []
        if held:
            ev.append(f"the receiver is declared as {held[0]} alone, not a Union or Optional of several classes")
        if receiver_from:
            ev.append(f"the receiver is what {receiver_from} returns: {R.returns.get(receiver_from, 'declared without Any or a Protocol')}")
        out.append(_assumption("declared", "the receiver's class is known, not left open by Any, a Protocol or a Union", ev,
                               [at], "a return or annotation widening the receiver to Any, a Protocol or several classes"))

    # shadowed, stale
    if outside:
        top = target.split(".", 1)[0]
        if top in preloaded_modules(db):
            out.append(_assumption(
                "shadowed", f"{top} is held by the interpreter before it searches any folder",
                [f"{top} is among the modules the interpreter has loaded when a program starts; a workspace module of that "
                 "name would not replace it"], [at], f"{top} no longer being loaded at start (another Python)",
                short=f"{top} is never replaced"))
        else:
            out.append(_assumption(
                "shadowed", f"no workspace module is named {top}",
                [f"{len(R.modules)} workspace module(s), none named {top}, which a program started from the workspace "
                 "would import instead"], [at], f"a workspace module or package named {top}",
                short=f"no workspace module shadows {top}", violation={"kind": "shadow", "top": top}))
    if outside == "package":
        out.append(_assumption(
            "stale", f"read against {dist} {dist_version}, which is still installed",
            [f"{dist} {dist_version} is in the environment table with the hash the edge was read against"], [at],
            f"{dist} being upgraded, downgraded or removed from the environment"))
    return out


def _short(symbol: str) -> str:
    return symbol.rsplit(".", 1)[-1]


def _home(db, symbol: str) -> Optional[Tuple[str, str]]:
    """(file, kind) of a symbol's definition in the saved tier."""
    row = db.execute("SELECT file, symbol_kind FROM symbols WHERE tier = 'saved' AND symbol = ? ORDER BY file, line LIMIT 1",
                     (symbol,)).fetchone()
    return (row[0], row[1]) if row else None


def edit_for(db, violation: Dict) -> Optional[Dict[str, Tuple[str, str]]]:
    """The edit that breaks an assumption, as {file: ("append" | "new", text)}, or None when no plain edit does."""
    if "kind" not in violation and all(isinstance(v, (tuple, list)) and len(v) == 2 for v in violation.values()):
        return {k: (v[0], v[1]) for k, v in violation.items()}
    kind = violation["kind"]
    if kind == "shadow":
        return {f"{violation['top']}.py": ("new", "# a workspace module with the name of an installed one\n")}
    symbol = violation.get("symbol") or ""
    if kind == "second_definition":
        home = _home(db, symbol)
        if not home:
            return None
        file, symbol_kind = home
        module = db.execute("SELECT module FROM files WHERE tier = 'saved' AND file = ?", (file,)).fetchone()[0]
        dotted = symbol[len(module) + 1:] if symbol.startswith(module + ".") else None
        if not dotted or "." in dotted or symbol_kind not in ("function", "class"):
            return None
        text = (f"\n\ndef {dotted}(*args, **kwargs):\n    return None\n" if symbol_kind == "function" else
                f"\n\nclass {dotted}:\n    pass\n")
        return {file: ("append", text)}
    if kind == "patch":
        owner = violation.get("owner") or ""
        row = db.execute("SELECT f.module, s.symbol_kind FROM files f JOIN symbols s ON s.file = f.file AND s.tier = f.tier "
                         "WHERE s.tier = 'saved' AND s.symbol = ? LIMIT 1", (owner,)).fetchone()
        if row is None:
            module = db.execute("SELECT module FROM files WHERE tier = 'saved' AND module = ?", (owner,)).fetchone()
            path = f"{owner}.{_short(symbol)}" if module else None
            imports = owner
        else:
            path = f"{owner}.{_short(symbol)}"
            imports = row[0]
        if not path or not (path.startswith(imports + ".") or path == imports):
            return None
        return {"zz_witness_patch.py": ("new", f"import {imports}\n\n{path} = lambda *args, **kwargs: None\n")}
    if kind == "override":
        sub = violation.get("subclass")
        if sub:
            smod = db.execute("SELECT f.file, f.module FROM files f JOIN symbols s ON s.file = f.file AND s.tier = f.tier "
                              "WHERE s.tier = 'saved' AND s.symbol = ? LIMIT 1", (sub,)).fetchone()
            if smod and sub.startswith(smod[1] + "."):
                return {smod[0]: ("append", f"\n\n{sub[len(smod[1]) + 1:]}.{violation['name']} = lambda self, *args, **kwargs: None\n")}
        owner = violation["owner"]
        omod = db.execute("SELECT f.file, f.module FROM files f JOIN symbols s ON s.file = f.file AND s.tier = f.tier "
                          "WHERE s.tier = 'saved' AND s.symbol = ? LIMIT 1", (owner,)).fetchone()
        if not omod or not owner.startswith(omod[1] + "."):
            return None
        return {"zz_witness_override.py": ("new", f"import {omod[1]}\n\n\nclass ZzWitnessSub({omod[1]}.{owner[len(omod[1]) + 1:]}):\n"
                                                  f"    def {violation['name']}(self, *args, **kwargs):\n        return None\n")}
    return None


def violation_kind(violation: Dict) -> str:
    """Which entry of `COUNTER_ORDER` a `violation` dict belongs to."""
    kind = violation["kind"]
    if kind == "override":
        return "override_existing" if violation.get("subclass") else "override_new"
    return kind


def _candidate(db: sqlite3.Connection, state, files: int, target: str, a: Dict, idx: int) -> Optional[Tuple[tuple, Dict]]:
    v = a.get("violation")
    if not v:
        return None
    edit = edit_for(db, v)
    if edit is None:
        return None
    ckind = violation_kind(v)
    rank = COUNTER_ORDER.index(ckind)
    if v["kind"] == "override":
        owner, name, sub = v["owner"], v["name"], v.get("subclass")
        below = sorted(state.rules.overrides.descendants(owner))
        n = len(below)
        if sub:
            change = f"a subclass of {owner} ({sub}) defines {name}"
            today = f"{owner} has {n} {'subclass' if n == 1 else 'subclasses'} in {files} files ({_listed(below, 3)}); none defines {name}"
            seen = "indexed"
        else:
            change = f"a subclass of {owner} defines {name}"
            today = f"{owner} has 0 subclasses in {files} files; none defines {name}"
            seen = "outside"
    elif v["kind"] == "second_definition":
        symbol = v["symbol"]
        file = v.get("file") or next(iter(edit))
        change = f"a second definition of {symbol} is added in {file}"
        today = a["evidence"][0]
        seen = "indexed"
    elif v["kind"] == "patch":
        symbol, owner = v["symbol"], v["owner"]
        change = (f"{symbol} is bound or patched on {owner}" if a["rule"] == "overridable" else
                  f"{symbol} is assigned, deleted or patched")
        today = a["evidence"][0]
        seen = "outside"
    else:
        top = v["top"]
        change = f"a workspace module named {top} shadows {target}"
        today = a["evidence"][0]
        seen = "indexed"
    item = {"rule": a["rule"], "kind": ckind, "change": change, "today": today, "seen": seen,
            "files": len(edit), "violation": v, "edit": edit}
    return (rank, len(edit), idx), item


def counter_witness(db: sqlite3.Connection, tier: str, file: str, line: int, col: Optional[int] = None) -> Optional[Dict]:
    """The smallest change to the known semantic world that invalidates a certain call's claim, whether the index would
    see that change (`indexed` or `outside`), what the index holds today, and the ordered alternatives. None when there
    is no certified call at the place or none of its assumptions has an applicable violation edit."""
    w = witness(db, tier, file, line, col)
    if not w or not w.get("certified"):
        return None
    eff_tier = "working" if (tier == "working" and db.execute("SELECT 1 FROM files WHERE tier = 'working' LIMIT 1").fetchone()) else "saved"
    state = _state(db, eff_tier)
    files = db.execute("SELECT count(*) FROM files WHERE tier = 'saved'").fetchone()[0]
    scored = [c for idx, a in enumerate(w["assumptions"])
              if (c := _candidate(db, state, files, w["target"], a, idx)) is not None]
    if not scored:
        return None
    scored.sort(key=lambda pair: pair[0])
    ordered = [item for _key, item in scored]
    best, alternatives = ordered[0], ordered[1:]
    out = {
        "file": w["file"], "line": w["line"], "col": w["col"], "tier": w["tier"],
        "caller": w["caller"], "call": w["call"], "target": w["target"],
        "certified": True, "certainty": "semantic",
        "claim": f"{w['caller']} calls {w['call']} -> {w['target']}",
        "rule": best["rule"], "kind": best["kind"],
        "change": best["change"], "today": best["today"], "seen": best["seen"],
        "violation": best["violation"], "edit": best["edit"],
        "alternatives": alternatives,
    }
    out["summary"] = counter_as_text(out)
    if "others_on_line" in w:
        out["others_on_line"] = w["others_on_line"]
    return out


def counter_as_text(cw: Optional[Dict]) -> str:
    """A counter-witness in one line: what would invalidate certainty, whether the index sees it, and what holds today."""
    if cw is None:
        return "no counter-witness at that place"
    return f"certain unless {cw['change']} ({cw['seen']}); today: {cw['today']}"


def as_text(w: Optional[Dict]) -> str:
    """A witness (or counter-witness) for a person or a model."""
    if w is None:
        return "no call at that place"
    if "change" in w and "assumptions" not in w:
        return counter_as_text(w)
    head = f"{w['file']}:{w['line']}:{w['col']}  {w['caller']} calls {w['call']}"
    if not w["certified"]:
        return f"{head}\n  {w['certainty']}: {w['reason']}"
    lines = [f"{head}  ->  {w['target']}  (certain)"]
    for a in w["assumptions"]:
        lines.append(f"  [{a['rule']}] {a['claim']}")
        lines += [f"      evidence: {e}" for e in a["evidence"]]
        lines.append(f"      breaks if: {a['breaks']}")
    return "\n".join(lines)


# -- one witness for value flow (spine) ---------------------------------------------------------------------------

def value_witness(db: sqlite3.Connection, tier: str, file: str, line: int, col: Optional[int] = None) -> Optional[Dict]:
    """A call through a value's witness in the call graph's shape, rebuilt from the derived rows (spine.rebuild_chain):
    per target an assumption whose evidence is the chain of flows and whose places are its lines, so as_text and
    falsify read it as they read the call graph's."""
    from contextcloud import spine
    from contextcloud.falsify import BINDINGS
    row = db.execute("SELECT v.file, v.line, v.col, v.end_line, v.end_col, v.caller, v.callee, v.certainty, v.reason,"
                     " v.detail, v.targets, h.holder FROM value_calls v LEFT JOIN vf_call_holders h ON h.tier = v.tier"
                     " AND h.file = v.file AND h.line = v.line AND h.col = v.col AND h.end_line = v.end_line"
                     " AND h.end_col = v.end_col WHERE v.tier = ? AND v.file = ? AND (v.name_line = ? OR v.line = ?)"
                     " AND (? IS NULL OR v.name_col = ? OR v.col = ?) ORDER BY v.line, v.col",
                     (tier, file, line, line, col, col, col)).fetchone()
    if row is None:
        return None
    f, l, c, _el, _ec, caller, callee, certainty, reason, detail, targets, holder = row
    fids = {}
    for target, fid in db.execute("SELECT target, fid FROM vf_call_targets WHERE tier = ? AND file = ? AND line = ?"
                                  " AND col = ?", (tier, f, l, c)):
        fids.setdefault(target, []).append(fid)
    assumptions = []
    for t in json.loads(targets):
        fid = fids[t["target"]].pop(0) if fids.get(t["target"]) else None
        chain = spine.rebuild_chain(db, tier, holder, ["fn", fid, BINDINGS[t["binding"]]]) if holder and fid else []
        assumptions.append(_assumption(
            "value flow", f"{t['target']} ({t['binding']}) can arrive here, {t['certainty']}",
            [f"{s['kind']} at {s['file']}:{s['line']}: {s['detail']}" for s in chain] or ["no chain recorded"],
            [f"{s['file']}:{s['line']}" for s in chain if s["file"] and s["line"]],
            "a flow on this chain changes, or a store the analysis does not see reaches the holder"))
    return {"file": f, "line": l, "col": c, "caller": caller, "call": callee, "certified": certainty == "certain",
            "certainty": certainty, "reason": reason if certainty != "certain" else None, "detail": detail,
            "target": ", ".join(t["target"] for t in json.loads(targets)), "assumptions": assumptions}
