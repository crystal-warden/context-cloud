"""The spine's relations: value flow's base facts as rows, and what its solver derives as rows.

Until this module, value flow kept one JSON blob per file (`value_facts.facts`) and wrote only `value_calls`, with each
target list and witness as JSON. Nothing it read or derived could be joined with the call graph's `edges` in SQL. Here
the same facts are relations, keyed `(file, tier)` and replaced per file in one transaction as before, and the solver's
results (the values each holder carries, the escapes each value reached, the objects made, the targets of each call
through a value) are written where the next analysis reads them.

Base relations (written by `write_facts`, from `valueflow.extract`):

  vf_files      one row per file read: its hash, the extraction's version, its module, whether it parsed
  vf_functions  every function, lambda and method, by its value-flow id (`fid`)
  vf_params     its parameters, in order, with their kind (po, pk, va, ko, kw)
  vf_classes    every class, and vf_bases its bases as written
  vf_flows      one flow per row: a destination holder (or a sink), the expression flowing there, the step
  vf_sites      one call site per row, at the call graph's own key (name_line, name_col) and the interpreter's span
  vf_args       the arguments of each call site, positional by position and keywords by name
  vf_imports    import bindings
  vf_items      the per-file lists the solver reads besides (stores, reads through other objects, computed getattr
                and setattr, patches, dynamic scopes, global writes, constructions through cls, container stores and
                uses, star imports), one row each with its holder, name and line as columns

An expression (a small tree: `["h", holder, step]`, `["attr", base, name, line]`, ...) is kept as JSON text in its
column: it is one value of the relation, the solver's unit of reading.

Derived relations (written by `write_derived`, from a finished solve):

  vf_values          the values a holder carries: kind (fn, cls, inst, ctr, mod, obj), what, binding, the rank it
                     arrived with, the step and the holder it came from (so a witness is a walk over rows)
  vf_gaps            the reasons a holder is not known, with detail, step and the holder it came from
  vf_reached_escape  every flow into an escape (`esc:` holder): the holder it came from, the escape, the step
  vf_objects         each object (allocation site or class-wide) with whether and where it reached an escape
  vf_call_targets    per call through a value, one row per target, joinable with `edges` on (file, name_line,
                     name_col) = (file, line, col)
"""
from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from typing import Dict, Iterable, List, Optional, Tuple

SPINE_SCHEMA = """
CREATE TABLE IF NOT EXISTS vf_files (
  file TEXT NOT NULL, tier TEXT NOT NULL, sha256 TEXT NOT NULL, version INTEGER NOT NULL, module TEXT,
  package INTEGER, getfixturevalue INTEGER, parsed INTEGER NOT NULL,
  PRIMARY KEY (file, tier)
);
CREATE TABLE IF NOT EXISTS vf_functions (
  file TEXT NOT NULL, tier TEXT NOT NULL, seq INTEGER NOT NULL, fid TEXT NOT NULL, symbol TEXT NOT NULL,
  line INTEGER, first_line INTEGER, method_of TEXT, self_param TEXT, static INTEGER, classmethod INTEGER,
  generator INTEGER, is_async INTEGER, is_lambda INTEGER, fixture TEXT, decorators INTEGER, cm INTEGER,
  PRIMARY KEY (file, tier, fid)
);
CREATE INDEX IF NOT EXISTS vf_functions_symbol ON vf_functions (tier, symbol);
CREATE TABLE IF NOT EXISTS vf_params (
  file TEXT NOT NULL, tier TEXT NOT NULL, fid TEXT NOT NULL, pos INTEGER NOT NULL, name TEXT NOT NULL,
  kind TEXT NOT NULL,
  PRIMARY KEY (file, tier, fid, pos)
);
CREATE TABLE IF NOT EXISTS vf_classes (
  file TEXT NOT NULL, tier TEXT NOT NULL, seq INTEGER NOT NULL, symbol TEXT NOT NULL, line INTEGER,
  keywords TEXT, names TEXT, methods TEXT, decorated INTEGER, dataclass TEXT,
  PRIMARY KEY (file, tier, symbol)
);
CREATE TABLE IF NOT EXISTS vf_bases (
  file TEXT NOT NULL, tier TEXT NOT NULL, symbol TEXT NOT NULL, pos INTEGER NOT NULL, text TEXT NOT NULL,
  PRIMARY KEY (file, tier, symbol, pos)
);
CREATE TABLE IF NOT EXISTS vf_flows (
  file TEXT NOT NULL, tier TEXT NOT NULL, seq INTEGER NOT NULL, dest TEXT, sink TEXT, expr TEXT NOT NULL,
  step TEXT,
  PRIMARY KEY (file, tier, seq)
);
CREATE INDEX IF NOT EXISTS vf_flows_dest ON vf_flows (tier, dest);
CREATE TABLE IF NOT EXISTS vf_sites (
  file TEXT NOT NULL, tier TEXT NOT NULL, seq INTEGER NOT NULL, id TEXT NOT NULL, form TEXT NOT NULL,
  line INTEGER, col INTEGER, end_line INTEGER, end_col INTEGER, name_line INTEGER, name_col INTEGER,
  caller TEXT, text TEXT, last TEXT, record INTEGER, star INTEGER, func TEXT, extra TEXT,
  PRIMARY KEY (file, tier, seq)
);
CREATE INDEX IF NOT EXISTS vf_sites_name ON vf_sites (file, tier, name_line, name_col);
CREATE TABLE IF NOT EXISTS vf_args (
  file TEXT NOT NULL, tier TEXT NOT NULL, site TEXT NOT NULL, pos INTEGER NOT NULL, keyword TEXT,
  expr TEXT,
  PRIMARY KEY (file, tier, site, pos)
);
CREATE TABLE IF NOT EXISTS vf_imports (
  file TEXT NOT NULL, tier TEXT NOT NULL, seq INTEGER NOT NULL, holder TEXT NOT NULL, module TEXT,
  name TEXT, line INTEGER,
  PRIMARY KEY (file, tier, seq)
);
CREATE TABLE IF NOT EXISTS vf_items (
  file TEXT NOT NULL, tier TEXT NOT NULL, kind TEXT NOT NULL, seq INTEGER NOT NULL, holder TEXT, name TEXT,
  line INTEGER, row TEXT NOT NULL,
  PRIMARY KEY (file, tier, kind, seq)
);
-- derived (write_derived): holders and steps interned, so a value's row is small integers
CREATE TABLE IF NOT EXISTS vf_holders (
  tier TEXT NOT NULL, id INTEGER NOT NULL, name TEXT NOT NULL, PRIMARY KEY (tier, id)
);
CREATE INDEX IF NOT EXISTS vf_holders_name ON vf_holders (tier, name);
CREATE TABLE IF NOT EXISTS vf_steps (
  tier TEXT NOT NULL, id INTEGER NOT NULL, kind TEXT, file TEXT, line INTEGER, detail TEXT, PRIMARY KEY (tier, id)
);
CREATE TABLE IF NOT EXISTS vf_values (
  tier TEXT NOT NULL, holder INTEGER NOT NULL, kind TEXT NOT NULL, what TEXT NOT NULL, binding TEXT NOT NULL,
  rank INTEGER NOT NULL, step INTEGER, prev INTEGER
);
CREATE INDEX IF NOT EXISTS vf_values_holder ON vf_values (tier, holder);
CREATE TABLE IF NOT EXISTS vf_gaps (
  tier TEXT NOT NULL, holder INTEGER NOT NULL, reason TEXT NOT NULL, detail TEXT, step INTEGER, prev INTEGER
);
CREATE INDEX IF NOT EXISTS vf_gaps_holder ON vf_gaps (tier, holder);
CREATE TABLE IF NOT EXISTS vf_reached_escape (
  tier TEXT NOT NULL, src INTEGER NOT NULL, esc INTEGER NOT NULL, reason TEXT NOT NULL, step INTEGER
);
CREATE INDEX IF NOT EXISTS vf_reached_escape_src ON vf_reached_escape (tier, src);
CREATE TABLE IF NOT EXISTS vf_objects (
  tier TEXT NOT NULL, class TEXT NOT NULL, site TEXT NOT NULL, esc TEXT, protocol TEXT
);
CREATE TABLE IF NOT EXISTS vf_call_targets (
  tier TEXT NOT NULL, file TEXT NOT NULL, line INTEGER NOT NULL, col INTEGER NOT NULL, end_line INTEGER NOT NULL,
  end_col INTEGER NOT NULL, name_line INTEGER, name_col INTEGER, caller TEXT, target TEXT NOT NULL,
  certainty TEXT NOT NULL, binding TEXT, call_certainty TEXT NOT NULL, reason TEXT NOT NULL, fid TEXT, holder TEXT
);
CREATE TABLE IF NOT EXISTS vf_call_holders (
  tier TEXT NOT NULL, file TEXT NOT NULL, line INTEGER NOT NULL, col INTEGER NOT NULL, end_line INTEGER NOT NULL,
  end_col INTEGER NOT NULL, holder TEXT,
  PRIMARY KEY (tier, file, line, col, end_line, end_col)
);
CREATE INDEX IF NOT EXISTS vf_call_targets_name ON vf_call_targets (file, tier, name_line, name_col);
CREATE INDEX IF NOT EXISTS vf_call_targets_caller ON vf_call_targets (tier, caller);
"""

# one calls relation (results are facts, connected check 4): the call graph's call edges and, beside them, every target
# of a certain call through a value the call graph did not certify, read by reachability with no special case
CALLS_VIEW = """
CREATE VIEW IF NOT EXISTS spine_calls AS
SELECT e.tier, e.file, e.line, e.subject, e.name, e.target, e.resolution, e.candidates, e.raw_target, e.note,
       'call graph' AS answered_by, e.rowid AS seq, 0 AS seq2
FROM edges e WHERE e.kind = 'calls'
UNION ALL
SELECT t.tier, t.file, t.line, t.caller, v.callee, t.target, 'semantic', '[]', NULL,
       'a call through a value, resolved by value flow', 'value flow', v.rowid, t.rowid
FROM vf_call_targets t JOIN value_calls v ON v.tier = t.tier AND v.file = t.file AND v.line = t.line
  AND v.col = t.col AND v.end_line = t.end_line AND v.end_col = t.end_col
WHERE t.call_certainty = 'certain' AND (v.cc_resolution IS NULL OR v.cc_resolution <> 'semantic')
  AND t.caller IS NOT NULL;
"""

BASE_TABLES = ("vf_files", "vf_functions", "vf_params", "vf_classes", "vf_bases", "vf_flows", "vf_sites", "vf_args",
               "vf_imports", "vf_items")
DERIVED_TABLES = ("vf_call_holders", "vf_holders", "vf_steps", "vf_values", "vf_gaps", "vf_reached_escape", "vf_objects", "vf_call_targets")

# the per-file lists kept in vf_items, with the positions of their holder, name and line columns
ITEMS = {
    "stars": (0, 1, 2), "container_uses": (0, 2, 1), "attr_stores": (None, 1, 2), "self_stores": (0, 1, 2),
    "attr_loads_other": (None, 1, 2), "getattrs": (None, None, 1), "setattrs": (None, None, 1),
    "patches": (None, 0, 1), "mock_patches": (None, 0, 1), "globals_written": (0, None, 1), "makers": (0, None, 1),
    "cstores": (None, 0, 3),
    "ostores": (None, 1, 2), "dynamic": (0, None, 1),
    "silent_objects": (None, 1, 2),     # fixes: a silent patch.object (valueflow.mock_patch_kinds); kept, or a second
                                        # solve, reading the facts back from these rows, lost them
}
_SITE_COLUMNS = ("id", "form", "line", "col", "end_line", "end_col", "caller", "text", "last", "record", "star",
                 "func")
_FUNCTION_FLAGS = (("static", "static"), ("classmethod", "classmethod"), ("generator", "generator"),
                   ("is_async", "async"), ("is_lambda", "lambda"), ("cm", "cm"))


def _j(value) -> Optional[str]:
    return None if value is None else json.dumps(value, separators=(",", ":"))


def _b(value) -> Optional[int]:
    return None if value is None else int(bool(value))


def ensure(db: sqlite3.Connection) -> None:
    db.executescript(SPINE_SCHEMA)
    have = db.execute("SELECT 1 FROM sqlite_master WHERE name = 'edges'").fetchone() and \
        db.execute("SELECT 1 FROM sqlite_master WHERE name = 'value_calls'").fetchone()
    if have:
        db.executescript(CALLS_VIEW)


def delete_file(db: sqlite3.Connection, file: str, tier: str) -> None:
    for table in BASE_TABLES:
        db.execute(f"DELETE FROM {table} WHERE file = ? AND tier = ?", (file, tier))


def write_facts(db: sqlite3.Connection, file: str, tier: str, sha: str, version: int, module: Optional[str],
                facts: Optional[Dict]) -> None:
    """One file's facts as rows, replacing what the file had (the caller holds the transaction)."""
    delete_file(db, file, tier)
    if facts is None:
        db.execute("INSERT INTO vf_files VALUES (?, ?, ?, ?, ?, NULL, NULL, 0)", (file, tier, sha, version, module))
        return
    db.execute("INSERT INTO vf_files VALUES (?, ?, ?, ?, ?, ?, ?, 1)",
               (file, tier, sha, version, facts["module"], _b(facts["package"]), _b(facts.get("getfixturevalue"))))
    fn_rows, param_rows = [], []
    for seq, (fid, info) in enumerate(facts["functions"].items()):
        fn_rows.append((file, tier, seq, fid, info["symbol"], info["line"], info["first_line"], info["method_of"],
                        info["self"], *(_b(info[k]) for _c, k in _FUNCTION_FLAGS[:5]), info["fixture"],
                        info["decorators"], _b(info["cm"])))
        for pos, (name, kind) in enumerate(info["params"]):
            param_rows.append((file, tier, fid, pos, name, kind))
    db.executemany("INSERT INTO vf_functions (file, tier, seq, fid, symbol, line, first_line, method_of, self_param,"
                   " static, classmethod, generator, is_async, is_lambda, fixture, decorators, cm)"
                   " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", fn_rows)
    db.executemany("INSERT INTO vf_params VALUES (?, ?, ?, ?, ?, ?)", param_rows)
    class_rows, base_rows = [], []
    for seq, (symbol, info) in enumerate(facts["classes"].items()):
        class_rows.append((file, tier, seq, symbol, info["line"], _j(info["keywords"]), _j(info["names"]),
                           _j(info["methods"]), _b(info["decorated"]),
                           _j(info["dataclass"]) if "dataclass" in info else None))
        for pos, text in enumerate(info["bases"]):
            base_rows.append((file, tier, symbol, pos, text))
    db.executemany("INSERT INTO vf_classes VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", class_rows)
    db.executemany("INSERT INTO vf_bases VALUES (?, ?, ?, ?, ?)", base_rows)
    db.executemany("INSERT INTO vf_flows VALUES (?, ?, ?, ?, ?, ?, ?)",
                   [(file, tier, seq, dest if isinstance(dest, str) else None,
                     None if isinstance(dest, str) else _j(dest), _j(expr), _j(step))
                    for seq, (dest, expr, step) in enumerate(facts["flows"])])
    site_rows, arg_rows = [], []
    for seq, site in enumerate(facts["calls"]):
        name_at = site.get("name_at")
        extra = {k: v for k, v in site.items() if k not in _SITE_COLUMNS and k not in ("name_at", "args", "kw")}
        site_rows.append((file, tier, seq, site["id"], site["form"], site["line"], site["col"], site["end_line"],
                          site["end_col"], name_at[0] if name_at else None, name_at[1] if name_at else None,
                          site.get("caller"), site.get("text"), site.get("last"), _b(site.get("record")),
                          _b(site.get("star")), _j(site.get("func")),
                          _j({"keys": list(site), "name_at": "name_at" in site, **extra})))
        args = site.get("args", [])
        for pos, expr in enumerate(args):
            arg_rows.append((file, tier, site["id"], pos, None, _j(expr)))
        for i, (key, expr) in enumerate(site.get("kw", {}).items()):
            arg_rows.append((file, tier, site["id"], len(args) + i, key, _j(expr)))
    db.executemany("INSERT INTO vf_sites VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", site_rows)
    db.executemany("INSERT INTO vf_args VALUES (?, ?, ?, ?, ?, ?)", arg_rows)
    db.executemany("INSERT INTO vf_imports VALUES (?, ?, ?, ?, ?, ?, ?)",
                   [(file, tier, seq, holder, module_, name, line)
                    for seq, (holder, module_, name, line) in enumerate(facts["imports"])])
    item_rows = []
    for kind, (h, n, l) in ITEMS.items():
        rows = facts[kind].items() if kind == "dynamic" else facts[kind]
        for seq, row in enumerate(rows):
            row = list(row)
            pick = lambda i: (row[i] if i is not None and i < len(row) and not isinstance(row[i], (list, dict))
                              else None)
            item_rows.append((file, tier, kind, seq, pick(h), pick(n), pick(l), _j(row)))
    db.executemany("INSERT INTO vf_items VALUES (?, ?, ?, ?, ?, ?, ?, ?)", item_rows)


def read_facts(db: sqlite3.Connection, tier: str) -> Dict[str, Tuple[str, int, Optional[Dict]]]:
    """Every file's facts as `extract` gave them, rebuilt from the rows: file -> (sha256, version, facts or None)."""
    out: Dict[str, Tuple[str, int, Optional[Dict]]] = {}
    facts: Dict[str, Dict] = {}
    for file, sha, version, module, package, fixture_value, parsed in db.execute(
            "SELECT file, sha256, version, module, package, getfixturevalue, parsed FROM vf_files WHERE tier = ?",
            (tier,)):
        if not parsed:
            out[file] = (sha, version, None)
            continue
        f = {"version": version, "module": module, "file": file, "package": bool(package), "functions": {},
             "classes": {}, "flows": [], "calls": [], "imports": []}
        for kind in ITEMS:
            f[kind] = {} if kind == "dynamic" else []
        f["getfixturevalue"] = bool(fixture_value)
        facts[file] = f
        out[file] = (sha, version, f)
    params: Dict[tuple, list] = defaultdict(list)
    for file, fid, name, kind in db.execute(
            "SELECT file, fid, name, kind FROM vf_params WHERE tier = ? ORDER BY file, fid, pos", (tier,)):
        params[(file, fid)].append([name, kind])
    for row in db.execute(
            "SELECT file, fid, symbol, line, first_line, method_of, self_param, static, classmethod, generator,"
            " is_async, is_lambda, fixture, decorators, cm FROM vf_functions WHERE tier = ? ORDER BY file, seq",
            (tier,)):
        (file, fid, symbol, line, first_line, method_of, self_param, static, classmethod, generator, is_async,
         is_lambda, fixture, decorators, cm) = row
        if file not in facts:
            continue
        facts[file]["functions"][fid] = {
            "symbol": symbol, "line": line, "first_line": first_line, "params": params.get((file, fid), []),
            "method_of": method_of, "static": bool(static), "classmethod": bool(classmethod), "self": self_param,
            "generator": bool(generator), "async": bool(is_async), "lambda": bool(is_lambda), "fixture": fixture,
            "decorators": decorators, "cm": bool(cm)}
    bases: Dict[tuple, list] = defaultdict(list)
    for file, symbol, text in db.execute(
            "SELECT file, symbol, text FROM vf_bases WHERE tier = ? ORDER BY file, symbol, pos", (tier,)):
        bases[(file, symbol)].append(text)
    for file, symbol, line, keywords, names, methods, decorated, dataclass in db.execute(
            "SELECT file, symbol, line, keywords, names, methods, decorated, dataclass FROM vf_classes WHERE tier = ?"
            " ORDER BY file, seq", (tier,)):
        info = {"line": line, "bases": bases.get((file, symbol), []), "keywords": json.loads(keywords),
                "names": json.loads(names), "methods": json.loads(methods), "decorated": bool(decorated)}
        if dataclass is not None:
            info["dataclass"] = json.loads(dataclass)
        if file in facts:
            facts[file]["classes"][symbol] = info
    for file, dest, sink, expr, step in db.execute(
            "SELECT file, dest, sink, expr, step FROM vf_flows WHERE tier = ? ORDER BY file, seq", (tier,)):
        if file not in facts:
            continue
        facts[file]["flows"].append([dest if sink is None else json.loads(sink), json.loads(expr),
                                     json.loads(step) if step is not None else None])
    args: Dict[tuple, list] = defaultdict(list)
    for file, site, keyword, expr in db.execute(
            "SELECT file, site, keyword, expr FROM vf_args WHERE tier = ? ORDER BY file, site, pos", (tier,)):
        args[(file, site)].append((keyword, json.loads(expr) if expr is not None else None))
    for row in db.execute(
            "SELECT file, id, form, line, col, end_line, end_col, name_line, name_col, caller, text, last, record,"
            " star, func, extra FROM vf_sites WHERE tier = ? ORDER BY file, seq", (tier,)):
        (file, sid, form, line, col, end_line, end_col, name_line, name_col, caller, text, last, record, star, func,
         extra) = row
        if file not in facts:
            continue
        extra = json.loads(extra)
        keys = extra.pop("keys")
        has_name = extra.pop("name_at")
        given = {"id": sid, "form": form, "line": line, "col": col, "end_line": end_line, "end_col": end_col,
                 "caller": caller, "text": text, "last": last,
                 "record": None if record is None else bool(record), "star": None if star is None else bool(star),
                 "func": json.loads(func) if func is not None else None,
                 "name_at": [name_line, name_col] if name_line is not None or name_col is not None else None}
        found = args.get((file, sid), [])
        given["args"] = [expr for keyword, expr in found if keyword is None]
        given["kw"] = {keyword: expr for keyword, expr in found if keyword is not None}
        given.update(extra)
        site = {k: given[k] for k in keys}
        if not has_name:
            site.pop("name_at", None)
        facts[file]["calls"].append(site)
    for file, holder, module, name, line in db.execute(
            "SELECT file, holder, module, name, line FROM vf_imports WHERE tier = ? ORDER BY file, seq", (tier,)):
        if file in facts:
            facts[file]["imports"].append([holder, module, name, line])
    for file, kind, row in db.execute(
            "SELECT file, kind, row FROM vf_items WHERE tier = ? ORDER BY file, kind, seq", (tier,)):
        if file not in facts:
            continue
        value = json.loads(row)
        if kind == "dynamic":
            facts[file]["dynamic"][value[0]] = value[1]
        else:
            facts[file][kind].append(value)
    return out


def migrate(db: sqlite3.Connection) -> int:
    """An index made before the relations: its value_facts blobs become rows, once, and the blobs are dropped."""
    have = db.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'value_facts'").fetchone()
    if have is None:
        return 0
    if db.execute("SELECT 1 FROM vf_files LIMIT 1").fetchone() is not None \
            or db.execute("SELECT 1 FROM value_facts LIMIT 1").fetchone() is None:
        return 0
    from contextcloud.valueflow import VERSION
    moved = 0
    modules = {(f, t): m for f, t, m in db.execute("SELECT file, tier, module FROM files")}
    for file, tier, sha, version, facts in db.execute(
            "SELECT file, tier, sha256, version, facts FROM value_facts WHERE version = ?", (VERSION,)).fetchall():
        write_facts(db, file, tier, sha, version, modules.get((file, tier)), json.loads(facts))
        moved += 1
    db.execute("DELETE FROM value_facts")
    return moved


def _plain_symbol(symbol: str) -> str:
    from contextcloud.valueflow import _plain
    return _plain(symbol)


def _step(step) -> Tuple[Optional[str], Optional[str], Optional[int], Optional[str]]:
    if isinstance(step, (list, tuple)) and len(step) > 3:
        return step[0], step[1], step[2], step[3]
    return None, None, None, None


class _Interner:
    def __init__(self):
        self.ids: Dict = {}

    def __call__(self, key) -> Optional[int]:
        if key is None:
            return None
        found = self.ids.get(key)
        if found is None:
            found = self.ids[key] = len(self.ids) + 1
        return found


def write_derived(db: sqlite3.Connection, solver, tier: str, rows: List[tuple]) -> Dict[str, int]:
    """What a finished solve derived, as rows (the caller holds the transaction): the values and gaps of every holder,
    every flow into an escape, the objects, and the targets of every call through a value (`rows`, value_calls')."""
    for table in DERIVED_TABLES:
        db.execute(f"DELETE FROM {table} WHERE tier = ?", (tier,))
    counts: Dict[str, int] = {}
    holder_id, step_id = _Interner(), _Interner()

    def sid(step):
        if not isinstance(step, (list, tuple)) or len(step) < 4:
            return None
        return step_id((step[0], step[1], step[2], step[3]))

    def flush(sql, batch):
        db.executemany(sql, batch)
        return len(batch)

    batch: List[tuple] = []
    n = 0
    sql = "INSERT INTO vf_values VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
    for holder, kind, what, binding, rank, step, prev in solver.derived_values():
        batch.append((tier, holder_id(holder), kind, str(what), json.dumps(binding), rank, sid(step), holder_id(prev)))
        if len(batch) >= 100000:
            n += flush(sql, batch)
            batch = []
    counts["vf_values"] = n + flush(sql, batch)
    gaps = [(tier, holder_id(holder), reason, detail, sid(step), holder_id(prev))
            for holder, reason, detail, step, prev in solver.derived_gaps()]
    counts["vf_gaps"] = flush("INSERT INTO vf_gaps VALUES (?, ?, ?, ?, ?, ?)", gaps)
    escapes = set()
    for src, esc, step in solver.escape_edges:
        escapes.add((tier, holder_id(src), holder_id(esc), esc[4:].partition(":")[0], sid(step)))
    counts["vf_reached_escape"] = flush("INSERT INTO vf_reached_escape VALUES (?, ?, ?, ?, ?)", sorted(escapes))
    objects = {}
    for (cls, tag), esc in solver.obj_escaped.items():
        objects[(cls, json.dumps(tag))] = [esc, None]
    for (cls, family), callee in solver.obj_protocol.items():
        objects.setdefault((cls, json.dumps("family" if family else "class")), [None, None])[1] = callee
    for cls, site in solver.allocation_sites():
        objects.setdefault((cls, json.dumps(site)), [None, None])
    counts["vf_objects"] = flush("INSERT INTO vf_objects VALUES (?, ?, ?, ?, ?)",
                                 [(tier, cls, tag, esc, protocol) for (cls, tag), (esc, protocol) in sorted(objects.items())])
    # the callee holder of each call (as _rows reads it) and, per target, the function id: a witness is then a walk
    callee_of: Dict[tuple, Optional[str]] = {}
    for cid in sorted(solver.sites, key=lambda c: (solver.sites[c]["file"], solver.sites[c]["line"],
                                                   solver.sites[c]["col"], c)):
        site = solver.sites[cid]
        span = (site["file"], site["line"], site["col"], site["end_line"], site["end_col"])
        callee_of.setdefault(span, solver.callee_holder.get(cid))
    targets, call_holders = [], []
    for row in rows:
        call_holders.append((tier, row[0], row[2], row[3], row[4], row[5],
                             callee_of.get((row[0], row[2], row[3], row[4], row[5]))))
        (file, _tier, line, col, end_line, end_col, name_line, name_col, caller, _form, _callee, certainty, reason,
         _detail, found, _witness, _cc) = row
        holder = callee_of.get((file, line, col, end_line, end_col))
        h = solver.holders.get(holder) if holder else None
        fids: Dict[str, List[str]] = {}
        for value in (h.values if h is not None else {}):
            if value[0] == "fn" and value[1] in solver.functions:
                fids.setdefault(_plain_symbol(solver.functions[value[1]]["symbol"]), []).append(value[1])
        pending = {k: sorted(v) for k, v in fids.items()}
        for t in json.loads(found):
            fid = pending[t["target"]].pop(0) if pending.get(t["target"]) else None
            targets.append((tier, file, line, col, end_line, end_col, name_line, name_col, caller, t["target"],
                            t["certainty"], t["binding"], certainty, reason, fid, holder))
    counts["vf_call_targets"] = flush("INSERT INTO vf_call_targets VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                      targets)
    counts["vf_call_holders"] = flush("INSERT OR REPLACE INTO vf_call_holders VALUES (?, ?, ?, ?, ?, ?, ?)", call_holders)
    counts["vf_holders"] = flush("INSERT INTO vf_holders VALUES (?, ?, ?)",
                                 [(tier, i, name) for name, i in holder_id.ids.items()])
    counts["vf_steps"] = flush("INSERT INTO vf_steps VALUES (?, ?, ?, ?, ?, ?)",
                               [(tier, i, *key) for key, i in step_id.ids.items()])
    return counts


# -- witnesses read back from the derived relations (one witness, WP6) ------------------------------------------------

def rebuild_chain(db: sqlite3.Connection, tier: str, holder: str, value, limit: int = 60) -> Optional[List[Dict]]:
    """The chain of flows that brought a value (a [kind, what, binding] list, or a gap's reason) to a holder, source
    first, walked over vf_values (or vf_gaps) by each row's prev: what valueflow._witness reads off the solver's state,
    read here off the rows. None when the holder is not in the relations."""
    hid = lambda name: (db.execute("SELECT id FROM vf_holders WHERE tier = ? AND name = ?", (tier, name)).fetchone()
                        or [None])[0]
    def step_of(sid):
        if sid is None:
            return None
        row = db.execute("SELECT kind, file, line, detail FROM vf_steps WHERE tier = ? AND id = ?", (tier, sid)).fetchone()
        return list(row) if row else None
    current = hid(holder)
    if current is None:
        return None
    steps, seen = [], set()
    gap = isinstance(value, str)
    while current is not None and current not in seen and len(steps) < limit:
        seen.add(current)
        if gap:
            row = db.execute("SELECT step, prev FROM vf_gaps WHERE tier = ? AND holder = ? AND reason = ?",
                             (tier, current, value)).fetchone()
        else:
            kind, what, binding = value
            row = db.execute("SELECT step, prev FROM vf_values WHERE tier = ? AND holder = ? AND kind = ? AND what = ?"
                             " AND binding = ?", (tier, current, kind, str(what), json.dumps(binding))).fetchone()
            if row is None and kind == "fn":
                # a partial of a function, or a bound method, came from the plain function
                for b in (0, 1, 2):
                    row = db.execute("SELECT step, prev FROM vf_values WHERE tier = ? AND holder = ? AND kind = ?"
                                     " AND what = ? AND binding = ?", (tier, current, kind, str(what), json.dumps(b))
                                     ).fetchone()
                    if row is not None:
                        value = [kind, what, b]
                        break
        if row is None:
            break
        step = step_of(row[0])
        if step:
            item = {"kind": step[0], "file": step[1], "line": step[2], "detail": step[3]}
            if not steps or steps[-1] != item:
                steps.append(item)
        current = row[1]
    steps.reverse()
    return steps
