"""The relational solver: value flow's fixed point with its holders, values, gaps and edges as relations, and the
propagation written once as SQL (docs/value-flow.md).

Before the spine, `valueflow.Solver` ran a worklist: a holder whose values changed was dequeued and its values pushed
along its edges at once, so what a full holder took (the first MAX_VALUES values to arrive), which holders existed when
a rule looked, and which step a value kept all followed the order it met the program in. Here the same rules run in
rounds, with every change of a round moved together and the rules then run on what moved:

  e(src, dst, rank, step)            a flow edge, capped at a rank (a value is never more certain than its weakest edge)
  val(h, v, rank, step, prev, kept)  a value a holder carries, at the best rank it arrived with, and where from
  gap(h, reason, detail, step, prev) a reason the holder is not known
  dval, dgap                         what moved in the last round (semi-naive evaluation)

One round (`ROUND`): every moved value and gap flows along every edge from its holder, every new edge carries what its
source already holds, a value keeps the highest rank it arrives with (a tie: the lowest step, then the lowest source),
and a holder takes at most MAX_VALUES values, the highest ranked first, then by value (the rest escape, as before).
Between rounds the reference's rules (`Solver.dynamic`, the same code) run on the holders that moved, in holder order,
and buffer new edges, values and gaps for the next round. The phases (containers finished, completeness, objects
escaping) run between fixed points as before.

The rounds have two stores with one driver (`RoundSolver`):

  SqlStore   the relations above, moved by the SQL text in SCHEMA and ROUND: the solver (since step 8 of the plan),
             run by SQLite (default) or DuckDB (CONTEXTCLOUD_ENGINE=duckdb; in memory, bounded by
             CONTEXTCLOUD_DUCKDB_MEMORY)
  PyStore    dictionaries: the reference evaluator until parity, kept one milestone as the differential test's oracle,
             CONTEXTCLOUD_VALUEFLOW=python

The semantics of a holder's values (CONTEXTCLOUD_VF_SEMANTICS, `lattice` by default, `legacy` the cap it replaced):

  A holder's values are a lattice element: a set of at most MAX_VALUES values, or MANY. The join is the union, MANY when it
  has more than MAX_VALUES values, and MANY joined with anything is MANY; bottom is the empty set. A flow edge from A to B
  joins A into B, so B is MANY when A is. A MANY holder keeps no value and carries the gap `not_followed` ("more than
  MAX_VALUES values can arrive"), which is what a rule reading it already treats as a value not known (a call through it
  is not known, a read of an attribute or an element of it is not known); what arrives at it reaches an escape named for
  it, as what a full holder did not take did before. A value's rank at a holder is the best (highest: CERTAIN is 3, LIKELY 2)
  over its arrivals, each arrival's rank being the lesser of its source's rank and its edge's, so it is monotone.
  Ties are broken by content, never by the order things were interned or derived in: among arrivals of equal rank the
  witness is the one with the least step by (file, line, kind, detail) (the step carries no column), then the least
  source holder by name; a gap keeps the least (step, source, detail). Places the rules remember as the first met (where
  a store through another object was) are the least. Holders no name carries are named by what makes them (a hash of
  it), not by a counter.
  Which holders are MANY: a pass runs with the holders found so far MANY from the start and cuts off any holder more than
  MAX_VALUES values reach (and any a flow edge leaves a MANY holder into); the passes repeat until one finds none, and
  that pass derived nothing from a MANY holder's values, so no row depends on which of them were met before it was. The
  rows are the same under any order of the facts, the rules and the rounds (tests/test_vf_order.py). Most programs have
  no MANY holder: their first pass is the result.

Each SqlStore statement has its PyStore twin doing the same row for row, so the two give the same rows, witnesses and
detail texts included. The worklist solver before the spine (`fifo`) was retired at step 8.

What is SQL and what is not, plainly: the propagation, the rank rule, the cap and the bookkeeping of what moved are SQL.
The rules that make edges from values (call resolution, argument binding, attribute lookup through a class's method
resolution order, containers, objects) are still the reference's Python, reading the relations through `_View`: they
are the next to move.
"""
from __future__ import annotations

import os
import random
import sqlite3
import time
from collections import defaultdict
from typing import Dict, Iterable, List, Optional, Tuple

from contextcloud import valueflow as vf
from contextcloud.escape_kinds import callee_object_kind

# -- the SQL, engine neutral (SQLite 3.33+ and DuckDB 1.x run the same text) ------------------------------------------

SCHEMA = [
    "CREATE TABLE e (src INTEGER NOT NULL, dst INTEGER NOT NULL, rank INTEGER NOT NULL, step INTEGER,"
    " PRIMARY KEY (src, dst, rank))",
    "CREATE TABLE val (h INTEGER NOT NULL, v INTEGER NOT NULL, rank INTEGER NOT NULL, step INTEGER, prev INTEGER,"
    " kept INTEGER NOT NULL, PRIMARY KEY (h, v))",
    "CREATE TABLE gap (h INTEGER NOT NULL, reason TEXT NOT NULL, detail INTEGER, step INTEGER, prev INTEGER,"
    " PRIMARY KEY (h, reason))",
    "CREATE TABLE hesc (h INTEGER PRIMARY KEY)",              # escape holders (`esc:`)
    "CREATE TABLE vspec (v INTEGER PRIMARY KEY)",             # values an escape reads by kind (ctr, inst, cls)
    "CREATE TABLE vctr (v INTEGER PRIMARY KEY)",              # container values
    "CREATE TABLE pe (src INTEGER, dst INTEGER, rank INTEGER, step INTEGER)",
    "CREATE TABLE ne (src INTEGER, dst INTEGER, rank INTEGER, step INTEGER)",
    "CREATE TABLE cand (h INTEGER, v INTEGER, rank INTEGER, step INTEGER, prev INTEGER, plain INTEGER)",
    "CREATE TABLE gcand (h INTEGER, reason TEXT, detail INTEGER, step INTEGER, prev INTEGER)",
    "CREATE TABLE best (h INTEGER, v INTEGER, rank INTEGER, step INTEGER, prev INTEGER)",
    "CREATE TABLE fresh (h INTEGER, v INTEGER, rank INTEGER, step INTEGER, prev INTEGER)",
    "CREATE TABLE full_h (h INTEGER PRIMARY KEY)",
    "CREATE TABLE dval (h INTEGER, v INTEGER, rank INTEGER)",
    "CREATE TABLE dgap (h INTEGER, reason TEXT)",
    "CREATE INDEX e_src ON e (src)",
    "CREATE INDEX dval_h ON dval (h)",
    "CREATE INDEX dgap_h ON dgap (h)",
]

ROUND = {
    # new edges: the ones not already held
    "new_edges": "INSERT INTO ne SELECT src, dst, rank, MIN(step) FROM pe p WHERE NOT EXISTS"
                 " (SELECT 1 FROM e WHERE e.src = p.src AND e.dst = p.dst AND e.rank = p.rank) GROUP BY src, dst, rank",
    "keep_edges": "INSERT INTO e SELECT src, dst, rank, step FROM ne ORDER BY src, dst, rank",
    # what changed flows along every edge of its holder; a new edge carries what its source already holds
    "flow_values": "INSERT INTO cand SELECT e.dst, d.v, CASE WHEN d.rank < e.rank THEN d.rank ELSE e.rank END,"
                   " e.step, d.h, 0 FROM dval d JOIN e ON e.src = d.h",
    "carry_values": "INSERT INTO cand SELECT ne.dst, val.v, CASE WHEN val.rank < ne.rank THEN val.rank ELSE ne.rank END,"
                    " ne.step, ne.src, 0 FROM ne JOIN val ON val.h = ne.src",
    "flow_gaps": "INSERT INTO gcand SELECT e.dst, d.reason, g.detail, e.step, d.h FROM dgap d"
                 " JOIN gap g ON g.h = d.h AND g.reason = d.reason JOIN e ON e.src = d.h",
    "carry_gaps": "INSERT INTO gcand SELECT ne.dst, gap.reason, gap.detail, ne.step, ne.src FROM ne"
                  " JOIN gap ON gap.h = ne.src",
    # a container, an object or a class arriving at an escape is read by the escape's kind (Python: special_arrivals)
    "special": "SELECT DISTINCT h, v, rank, step, prev FROM cand WHERE plain = 0 AND h IN (SELECT h FROM hesc)"
               " AND v IN (SELECT v FROM vspec) ORDER BY h, v, rank DESC, step NULLS FIRST, prev NULLS FIRST",
    "drop_special": "DELETE FROM cand WHERE plain = 0 AND h IN (SELECT h FROM hesc) AND v IN (SELECT v FROM vspec)",
    # the best arrival of each value at each holder: the highest rank, then the lowest step
    "best": "INSERT INTO best SELECT h, v, rank, step, prev FROM (SELECT h, v, rank, step, prev, ROW_NUMBER() OVER"
            " (PARTITION BY h, v ORDER BY rank DESC, step NULLS FIRST, prev NULLS FIRST) AS n FROM cand) WHERE n = 1",
    # a value already held keeps the higher rank (a kept value is the escape's record, never raised)
    "raised": "INSERT INTO dval SELECT b.h, b.v, b.rank FROM best b JOIN val ON val.h = b.h AND val.v = b.v"
              " WHERE b.rank > val.rank AND val.kept = 0",
    "raise": "UPDATE val SET rank = b.rank, step = b.step, prev = b.prev FROM best b WHERE val.h = b.h"
             " AND val.v = b.v AND b.rank > val.rank AND val.kept = 0",
    "fresh": "INSERT INTO fresh SELECT b.h, b.v, b.rank, b.step, b.prev FROM best b WHERE NOT EXISTS"
             " (SELECT 1 FROM val WHERE val.h = b.h AND val.v = b.v)",
    # a holder takes at most MAX_VALUES values: the holders that would pass it are handled one by one (Python)
    "full": "INSERT INTO full_h SELECT f.h FROM fresh f GROUP BY f.h HAVING COUNT(*) +"
            " (SELECT COUNT(*) FROM val WHERE val.h = f.h) > {max_values}",
    "take": "INSERT INTO val SELECT h, v, rank, step, prev, 0 FROM fresh WHERE h NOT IN (SELECT h FROM full_h)",
    "took": "INSERT INTO dval SELECT h, v, rank FROM fresh WHERE h NOT IN (SELECT h FROM full_h)",
    # a gap arrives once per reason, its first detail kept (the lowest step here)
    "dgap": "INSERT INTO dgap SELECT g.h, g.reason FROM (SELECT DISTINCT h, reason FROM gcand) g WHERE NOT EXISTS"
            " (SELECT 1 FROM gap WHERE gap.h = g.h AND gap.reason = g.reason)",
    "gaps_new": "INSERT INTO gap SELECT h, reason, detail, step, prev FROM (SELECT h, reason, detail, step, prev,"
                " ROW_NUMBER() OVER (PARTITION BY h, reason ORDER BY step NULLS FIRST, prev NULLS FIRST,"
                " detail NULLS FIRST) AS n FROM gcand g"
                " WHERE NOT EXISTS (SELECT 1 FROM gap WHERE gap.h = g.h AND gap.reason = g.reason)) WHERE n = 1",
}
CLEAR_DELTA = ["DELETE FROM dval", "DELETE FROM dgap"]
CLEAR_ROUND = ["DELETE FROM pe", "DELETE FROM ne", "DELETE FROM cand", "DELETE FROM gcand", "DELETE FROM best",
               "DELETE FROM fresh", "DELETE FROM full_h"]


class SqliteEngine:
    name = "sqlite"

    def __init__(self, schema=None):
        self.db = sqlite3.connect(":memory:")
        self.db.execute("PRAGMA journal_mode = OFF")
        self.db.execute("PRAGMA synchronous = OFF")
        self.db.execute("PRAGMA temp_store = MEMORY")
        for statement in (schema or SCHEMA):
            self.db.execute(statement)

    def run(self, sql: str, args: tuple = ()) -> None:
        self.db.execute(sql, args)

    def many(self, table: str, columns: int, rows: List[tuple]) -> None:
        if rows:
            self.db.executemany(f"INSERT INTO {table} VALUES ({', '.join('?' * columns)})", rows)

    def query(self, sql: str, args: tuple = ()) -> List[tuple]:
        return self.db.execute(sql, args).fetchall()

    def close(self) -> None:
        self.db.close()


class DuckEngine:
    """The same text under DuckDB, in memory, bounded by `CONTEXTCLOUD_DUCKDB_MEMORY` (default 8GB). Rows from Python
    go in as multi-row VALUES statements, since DuckDB's executemany is row at a time and the venv has no numpy."""
    name = "duckdb"

    def __init__(self, schema=None):
        import duckdb
        self.db = duckdb.connect(":memory:", config={"memory_limit": os.environ.get("CONTEXTCLOUD_DUCKDB_MEMORY", "8GB"),
                                                     "preserve_insertion_order": True})
        for statement in (schema or SCHEMA):
            self.db.execute(statement)

    def run(self, sql: str, args: tuple = ()) -> None:
        self.db.execute(sql, list(args))

    def many(self, table: str, columns: int, rows: List[tuple]) -> None:
        if not rows:
            return

        def lit(x) -> str:
            if x is None:
                return "NULL"
            if isinstance(x, str):
                return "'" + x.replace("'", "''") + "'"
            return str(int(x))
        for i in range(0, len(rows), 2000):
            chunk = rows[i:i + 2000]
            self.db.execute(f"INSERT INTO {table} VALUES " + ", ".join("(" + ", ".join(lit(x) for x in r) + ")"
                                                                      for r in chunk))

    def query(self, sql: str, args: tuple = ()) -> List[tuple]:
        return self.db.execute(sql, list(args)).fetchall()

    def close(self) -> None:
        self.db.close()


class SqlStore:
    """The round's relations in a SQL engine (SQLite by default, DuckDB with CONTEXTCLOUD_ENGINE=duckdb)."""

    def __init__(self, which: Optional[str] = None, schema=None):
        which = which or os.environ.get("CONTEXTCLOUD_ENGINE", "sqlite")
        self.eng = DuckEngine(schema) if which == "duckdb" else SqliteEngine(schema)
        self.name = self.eng.name
        self.marks: Dict[str, List[tuple]] = {"hesc": [], "vspec": [], "vctr": []}

    def close(self) -> None:
        self.eng.close()

    def mark_escape(self, hid: int) -> None:
        self.marks["hesc"].append((hid,))

    def mark_value(self, vid: int, kind: str) -> None:
        if kind in ("ctr", "inst", "cls"):
            self.marks["vspec"].append((vid,))
        if kind == "ctr":
            self.marks["vctr"].append((vid,))

    def _marks(self) -> None:
        for table, rows in self.marks.items():
            if rows:
                self.eng.many(table, 1, rows)
                self.marks[table] = []

    def begin(self, pe, pv, pg) -> None:
        eng = self.eng
        self._marks()
        eng.many("pe", 4, pe)
        eng.many("cand", 6, pv)
        eng.many("gcand", 5, pg)
        for sql in ("new_edges", "keep_edges", "flow_values", "carry_values", "flow_gaps", "carry_gaps"):
            eng.run(ROUND[sql])
        for sql in CLEAR_DELTA:
            eng.run(sql)

    def specials(self) -> List[tuple]:
        rows = self.eng.query(ROUND["special"])
        if rows:
            self.eng.run(ROUND["drop_special"])
        return rows

    def add_cand(self, rows) -> None:
        self.eng.many("cand", 6, rows)

    def keep(self, rows, cap: int) -> None:
        for hid, vid, rank, step, prev in rows:
            count = self.eng.query("SELECT COUNT(*) FROM val WHERE h = ?", (hid,))[0][0]
            if count < cap and not self.eng.query("SELECT 1 FROM val WHERE h = ? AND v = ?", (hid, vid)):
                self.eng.run("INSERT INTO val VALUES (?, ?, ?, ?, ?, 1)", (hid, vid, rank, step, prev))

    def merge(self, cap: int) -> List[int]:
        eng = self.eng
        for sql in ("best", "raised", "raise", "fresh"):
            eng.run(ROUND[sql])
        eng.run(ROUND["full"].format(max_values=cap))
        eng.run(ROUND["take"])
        eng.run(ROUND["took"])
        full = [h for (h,) in eng.query("SELECT h FROM full_h ORDER BY h")]
        # the arrivals at every full holder, read in one statement (fresh has no index: one scan, not one per holder)
        self.full_fresh = defaultdict(list)
        if full:
            for h, v, rank, step, prev in eng.query("SELECT h, v, rank, step, prev FROM fresh WHERE h IN"
                                                    " (SELECT h FROM full_h) ORDER BY h, rank DESC, v"):
                self.full_fresh[h].append((v, rank, step, prev))
        return full

    def full_rows(self, hid: int) -> Tuple[int, List[tuple]]:
        have = self.eng.query("SELECT COUNT(*) FROM val WHERE h = ?", (hid,))[0][0]
        return have, self.full_fresh.get(hid, [])

    def take(self, hid: int, rows, delta: bool = True) -> None:
        self.eng.many("val", 6, [(hid, v, rank, step, prev, 0) for v, rank, step, prev in rows])
        if delta:
            self.eng.many("dval", 3, [(hid, v, rank) for v, rank, _s, _p in rows])

    def end(self) -> set:
        eng = self.eng
        eng.run(ROUND["dgap"])
        eng.run(ROUND["gaps_new"])
        for sql in CLEAR_ROUND:
            eng.run(sql)
        moved = {h for (h,) in eng.query("SELECT DISTINCT h FROM dval")}
        moved |= {h for (h,) in eng.query("SELECT DISTINCT h FROM dgap")}
        return moved

    def has_delta(self) -> bool:
        return bool(self.eng.query("SELECT 1 FROM dval LIMIT 1") or self.eng.query("SELECT 1 FROM dgap LIMIT 1"))

    @staticmethod
    def _chunks(ids: List[int], size: int = 900):
        for i in range(0, len(ids), size):
            yield ids[i:i + size]

    def values(self, ids: List[int]) -> Dict[int, List[tuple]]:
        out: Dict[int, List[tuple]] = defaultdict(list)
        for chunk in self._chunks(sorted(set(ids))):
            marks = ", ".join("?" * len(chunk))
            for row in self.eng.query(f"SELECT h, v, rank, step, prev FROM val WHERE h IN ({marks}) ORDER BY h, v",
                                      tuple(chunk)):
                out[row[0]].append(row[1:])
        return out

    def gaps(self, ids: List[int]) -> Dict[int, List[tuple]]:
        out: Dict[int, List[tuple]] = defaultdict(list)
        for chunk in self._chunks(sorted(set(ids))):
            marks = ", ".join("?" * len(chunk))
            for row in self.eng.query(f"SELECT h, reason, detail, step, prev FROM gap WHERE h IN ({marks})"
                                      " ORDER BY h, reason", tuple(chunk)):
                out[row[0]].append(row[1:])
        return out

    def out(self, hid: int) -> List[tuple]:
        return self.eng.query("SELECT dst, rank, step FROM e WHERE src = ? ORDER BY dst, rank", (hid,))

    def ctr_holders(self) -> List[int]:
        self._marks()
        return [h for (h,) in self.eng.query("SELECT DISTINCT h FROM val WHERE kept = 0 AND v IN (SELECT v FROM vctr)"
                                             " ORDER BY h")]

    def escapes_holding(self, vids: List[int]) -> List[int]:
        self._marks()
        marks = ", ".join("?" * len(vids))
        return [h for (h,) in self.eng.query(f"SELECT DISTINCT h FROM val WHERE v IN ({marks}) AND h IN"
                                             f" (SELECT h FROM hesc) ORDER BY h", tuple(vids))]

    def all_values(self):
        return self.eng.query("SELECT h, v, rank, step, prev FROM val ORDER BY h, v")

    def all_gaps(self):
        return self.eng.query("SELECT h, reason, detail, step, prev FROM gap ORDER BY h, reason")

    def distinct_values(self) -> List[int]:
        return [v for (v,) in self.eng.query("SELECT DISTINCT v FROM val ORDER BY v")]

    def counts(self) -> Dict[str, int]:
        return {t: self.eng.query(f"SELECT COUNT(*) FROM {t}")[0][0] for t in ("e", "val", "gap")}


def _null_first(x) -> tuple:
    return (0, 0) if x is None else (1, x)


class PyStore:
    """The same rounds over Python dictionaries: the differential oracle (CONTEXTCLOUD_VALUEFLOW=python). Each method
    does what the SqlStore statement of the same name does, row for row, in the same order."""
    name = "python"

    def __init__(self):
        self.e: Dict[int, Dict[tuple, Optional[int]]] = defaultdict(dict)    # src -> (dst, rank) -> step
        self.val: Dict[int, Dict[int, list]] = defaultdict(dict)             # h -> v -> [rank, step, prev, kept]
        self.gap: Dict[int, Dict[str, tuple]] = defaultdict(dict)            # h -> reason -> (detail, step, prev)
        self.esc: set = set()
        self.spec: set = set()
        self.ctr: set = set()
        self.dval: List[tuple] = []
        self.dgap: List[tuple] = []
        self.cand: List[tuple] = []
        self.gcand: List[tuple] = []
        self.fresh: Dict[int, List[tuple]] = {}

    def close(self) -> None:
        pass

    def mark_escape(self, hid: int) -> None:
        self.esc.add(hid)

    def mark_value(self, vid: int, kind: str) -> None:
        if kind in ("ctr", "inst", "cls"):
            self.spec.add(vid)
        if kind == "ctr":
            self.ctr.add(vid)

    def begin(self, pe, pv, pg) -> None:
        new: Dict[tuple, Optional[int]] = {}
        for src, dst, rank, step in pe:
            key = (src, dst, rank)
            if (dst, rank) in self.e.get(src, ()):
                continue
            if key not in new:
                new[key] = step
            elif step is not None and (new[key] is None or step < new[key]):
                new[key] = step
        ne = [(src, dst, rank, step) for (src, dst, rank), step in sorted(new.items())]
        for src, dst, rank, step in ne:
            self.e[src][(dst, rank)] = step
        cand = [tuple(r) for r in pv]
        for h, v, rank in self.dval:
            for (dst, erank), step in self.e.get(h, {}).items():
                cand.append((dst, v, rank if rank < erank else erank, step, h, 0))
        for src, dst, rank, step in ne:
            for v, (vrank, _s, _p, _k) in self.val.get(src, {}).items():
                cand.append((dst, v, vrank if vrank < rank else rank, step, src, 0))
        gcand = [tuple(r) for r in pg]
        for h, reason in self.dgap:
            detail = self.gap[h][reason][0]
            for (dst, _erank), step in self.e.get(h, {}).items():
                gcand.append((dst, reason, detail, step, h))
        for src, dst, rank, step in ne:
            for reason, (detail, _s, _p) in self.gap.get(src, {}).items():
                gcand.append((dst, reason, detail, step, src))
        self.cand, self.gcand = cand, gcand
        self.dval, self.dgap = [], []

    def specials(self) -> List[tuple]:
        found, rest = [], []
        for row in self.cand:
            (found if row[5] == 0 and row[0] in self.esc and row[1] in self.spec else rest).append(row)
        self.cand = rest
        return sorted({row[:5] for row in found}, key=lambda r: (r[0], r[1], -r[2], _null_first(r[3]),
                                                                  _null_first(r[4])))

    def add_cand(self, rows) -> None:
        self.cand.extend(rows)

    def keep(self, rows, cap: int) -> None:
        for hid, vid, rank, step, prev in rows:
            held = self.val[hid]
            if len(held) < cap and vid not in held:
                held[vid] = [rank, step, prev, 1]

    def merge(self, cap: int) -> List[int]:
        best: Dict[tuple, tuple] = {}
        for h, v, rank, step, prev, _plain in self.cand:
            key = (-rank, _null_first(step), _null_first(prev))
            found = best.get((h, v))
            if found is None or key < found[0]:
                best[(h, v)] = (key, rank, step, prev)
        fresh: Dict[int, List[tuple]] = defaultdict(list)
        for (h, v), (_key, rank, step, prev) in best.items():
            held = self.val.get(h)
            old = held.get(v) if held else None
            if old is not None:
                if rank > old[0] and not old[3]:
                    self.dval.append((h, v, rank))
                    old[0], old[1], old[2] = rank, step, prev
            else:
                fresh[h].append((v, rank, step, prev))
        full = []
        for h, rows in fresh.items():
            if len(rows) + len(self.val.get(h, ())) > cap:
                full.append(h)
            else:
                self.take(h, rows)
        self.fresh = {h: fresh[h] for h in full}
        return sorted(full)

    def full_rows(self, hid: int) -> Tuple[int, List[tuple]]:
        rows = sorted(self.fresh.get(hid, []), key=lambda r: (-r[1], r[0]))
        return len(self.val.get(hid, ())), rows

    def take(self, hid: int, rows, delta: bool = True) -> None:
        held = self.val[hid]
        for v, rank, step, prev in rows:
            held[v] = [rank, step, prev, 0]
            if delta:
                self.dval.append((hid, v, rank))

    def end(self) -> set:
        best: Dict[tuple, tuple] = {}
        for h, reason, detail, step, prev in self.gcand:
            if reason in self.gap.get(h, ()):
                continue
            key = (_null_first(step), _null_first(prev), _null_first(detail))
            found = best.get((h, reason))
            if found is None or key < found[0]:
                best[(h, reason)] = (key, detail, step, prev)
        for (h, reason), (_key, detail, step, prev) in best.items():
            self.gap[h][reason] = (detail, step, prev)
            self.dgap.append((h, reason))
        self.cand, self.gcand, self.fresh = [], [], {}
        return {h for h, _v, _r in self.dval} | {h for h, _r in self.dgap}

    def has_delta(self) -> bool:
        return bool(self.dval or self.dgap)

    def values(self, ids: List[int]) -> Dict[int, List[tuple]]:
        return {h: [(v, r[0], r[1], r[2]) for v, r in sorted(self.val[h].items())] for h in set(ids) if self.val.get(h)}

    def gaps(self, ids: List[int]) -> Dict[int, List[tuple]]:
        return {h: [(reason, *g) for reason, g in sorted(self.gap[h].items())] for h in set(ids) if self.gap.get(h)}

    def out(self, hid: int) -> List[tuple]:
        return sorted((dst, rank, step) for (dst, rank), step in self.e.get(hid, {}).items())

    def ctr_holders(self) -> List[int]:
        return sorted(h for h, held in self.val.items() if any(v in self.ctr and not r[3] for v, r in held.items()))

    def escapes_holding(self, vids: List[int]) -> List[int]:
        wanted = set(vids)
        return sorted(h for h in self.esc if wanted & set(self.val.get(h, ())))

    def all_values(self):
        for h in sorted(self.val):
            for v, r in sorted(self.val[h].items()):
                yield h, v, r[0], r[1], r[2]

    def all_gaps(self):
        for h in sorted(self.gap):
            for reason, g in sorted(self.gap[h].items()):
                yield (h, reason, *g)

    def distinct_values(self) -> List[int]:
        return sorted({v for held in self.val.values() for v in held})

    def counts(self) -> Dict[str, int]:
        return {"e": sum(len(x) for x in self.e.values()), "val": sum(len(x) for x in self.val.values()),
                "gap": sum(len(x) for x in self.gap.values())}


# -- the lattice semantics (docs/value-flow.md): a holder's values are a set of at most MAX_VALUES values or MANY ---------

MANY_DETAIL = f"more than {vf.MAX_VALUES} values can arrive"


def _step_key(step) -> tuple:
    """A witness step by its content: (file path, line, kind, detail), the absent step first. The step carries no column,
    so the detail text takes its place after the kind."""
    if not step:
        return ("", -1, "", "")
    cells = list(step) + [None] * (4 - len(step))
    kind, file, line, detail = cells[:4]
    return ("" if file is None else str(file), line if isinstance(line, int) else 0,
            "" if kind is None else str(kind), "" if detail is None else str(detail))


SCHEMA_LATTICE = [
    # an edge is a row per step it was derived with, so which step the best arrival keeps does not depend on which came first
    "CREATE TABLE e (src INTEGER NOT NULL, dst INTEGER NOT NULL, rank INTEGER NOT NULL, step INTEGER NOT NULL,"
    " PRIMARY KEY (src, dst, rank, step))",
    "CREATE TABLE val (h INTEGER NOT NULL, v INTEGER NOT NULL, rank INTEGER NOT NULL, step INTEGER NOT NULL,"
    " prev INTEGER NOT NULL, kept INTEGER NOT NULL, PRIMARY KEY (h, v))",
    "CREATE TABLE gap (h INTEGER NOT NULL, reason TEXT NOT NULL, detail INTEGER NOT NULL, step INTEGER NOT NULL,"
    " prev INTEGER NOT NULL, PRIMARY KEY (h, reason))",
    # content of what the ids stand for, so a tie is broken by the step's and the holder's own text
    "CREATE TABLE stp (id INTEGER PRIMARY KEY, file TEXT NOT NULL, line INTEGER NOT NULL, kind TEXT NOT NULL, detail TEXT NOT NULL)",
    "CREATE TABLE hn (id INTEGER PRIMARY KEY, name TEXT NOT NULL)",
    "CREATE TABLE txt (id INTEGER PRIMARY KEY, text TEXT NOT NULL)",
    "CREATE TABLE many (h INTEGER PRIMARY KEY, sink INTEGER NOT NULL)",
    "CREATE TABLE win (h INTEGER, v INTEGER, rank INTEGER, step INTEGER, prev INTEGER)",
    "CREATE TABLE gwin (h INTEGER, reason TEXT, detail INTEGER, step INTEGER, prev INTEGER)",
    "CREATE TABLE dropped (v INTEGER, name TEXT)",
] + [t for t in SCHEMA if not t.startswith(("CREATE TABLE e ", "CREATE TABLE val ", "CREATE TABLE gap ", "CREATE TABLE cand ",
                                            "CREATE TABLE gcand ", "CREATE TABLE best ", "CREATE TABLE fresh ", "CREATE TABLE pe ",
                                            "CREATE TABLE ne "))] + [
    "CREATE TABLE pe (src INTEGER, dst INTEGER, rank INTEGER, step INTEGER)",
    "CREATE TABLE ne (src INTEGER, dst INTEGER, rank INTEGER, step INTEGER)",
    "CREATE TABLE cand (h INTEGER, v INTEGER, rank INTEGER, step INTEGER, prev INTEGER, plain INTEGER)",
    "CREATE TABLE gcand (h INTEGER, reason TEXT, detail INTEGER, step INTEGER, prev INTEGER)",
    "CREATE TABLE best (h INTEGER, v INTEGER, rank INTEGER, step INTEGER, prev INTEGER)",
    "CREATE TABLE fresh (h INTEGER, v INTEGER, rank INTEGER, step INTEGER, prev INTEGER)",
    "CREATE INDEX best_hv ON best (h, v)", "CREATE INDEX gcand_hr ON gcand (h, reason)",
    "CREATE INDEX gwin_hr ON gwin (h, reason)", "CREATE INDEX win_hv ON win (h, v)",
    "INSERT INTO stp VALUES (0, '', -1, '', '')", "INSERT INTO hn VALUES (0, '')", "INSERT INTO txt VALUES (0, '')",
]

# the order of two arrivals of one value, or of one gap: its step's content, then the holder it came from by name
_STEP_ORDER = "s.file, s.line, s.kind, s.detail, p.name"
ROUND_LATTICE = {
    "new_edges": "INSERT INTO ne SELECT DISTINCT src, dst, rank, step FROM pe p WHERE NOT EXISTS"
                 " (SELECT 1 FROM e WHERE e.src = p.src AND e.dst = p.dst AND e.rank = p.rank AND e.step = p.step)",
    "keep_edges": "INSERT INTO e SELECT src, dst, rank, step FROM ne",
    "flow_values": ROUND["flow_values"],
    "carry_values": ROUND["carry_values"],
    "flow_gaps": ROUND["flow_gaps"],
    "carry_gaps": ROUND["carry_gaps"],
    # what arrives at a holder that is MANY is not kept: it reaches the escape named for the holder, and the holder is told
    "sink": "INSERT INTO cand SELECT m.sink, c.v, c.rank, c.step, c.h, 0 FROM cand c JOIN many m ON m.h = c.h WHERE m.sink > 0",
    "dropped": "INSERT INTO dropped SELECT c.v, MIN(n.name) FROM cand c JOIN many m ON m.h = c.h JOIN hn n ON n.id = c.h GROUP BY c.v",
    "drop_many": "DELETE FROM cand WHERE h IN (SELECT h FROM many)",
    "best": "INSERT INTO best SELECT h, v, rank, step, prev FROM (SELECT c.h, c.v, c.rank, c.step, c.prev, ROW_NUMBER() OVER"
            " (PARTITION BY c.h, c.v ORDER BY c.rank DESC, " + _STEP_ORDER + ") AS n FROM cand c JOIN stp s ON s.id = c.step"
            " JOIN hn p ON p.id = c.prev) WHERE n = 1",
    "best_kept": "DELETE FROM best WHERE EXISTS (SELECT 1 FROM val WHERE val.h = best.h AND val.v = best.v AND val.kept = 1)",
    # a value held keeps the best arrival over all rounds: the highest rank, then the least step by content
    "win": "INSERT INTO win SELECT h, v, rank, step, prev FROM (SELECT u.h, u.v, u.rank, u.step, u.prev, ROW_NUMBER() OVER"
           " (PARTITION BY u.h, u.v ORDER BY u.rank DESC, " + _STEP_ORDER + ") AS n FROM (SELECT h, v, rank, step, prev FROM best"
           " UNION ALL SELECT val.h, val.v, val.rank, val.step, val.prev FROM val JOIN best ON best.h = val.h AND best.v = val.v) u"
           " JOIN stp s ON s.id = u.step JOIN hn p ON p.id = u.prev) WHERE n = 1",
    "raised": "INSERT INTO dval SELECT w.h, w.v, w.rank FROM win w JOIN val ON val.h = w.h AND val.v = w.v WHERE w.rank > val.rank",
    "raise": "UPDATE val SET rank = w.rank, step = w.step, prev = w.prev FROM win w WHERE val.h = w.h AND val.v = w.v"
             " AND (w.rank <> val.rank OR w.step <> val.step OR w.prev <> val.prev)",
    "fresh": "INSERT INTO fresh SELECT b.h, b.v, b.rank, b.step, b.prev FROM best b WHERE NOT EXISTS"
             " (SELECT 1 FROM val WHERE val.h = b.h AND val.v = b.v)",
    "take": "INSERT INTO val SELECT h, v, rank, step, prev, 0 FROM fresh",
    "took": "INSERT INTO dval SELECT h, v, rank FROM fresh",
    # a gap keeps the least (step, holder, detail) over all arrivals; a gap that changed moves again, so what it flowed to follows
    "gwin": "INSERT INTO gwin SELECT h, reason, detail, step, prev FROM (SELECT u.h, u.reason, u.detail, u.step, u.prev, ROW_NUMBER() OVER"
            " (PARTITION BY u.h, u.reason ORDER BY " + _STEP_ORDER + ", t.text) AS n FROM (SELECT h, reason, detail, step, prev FROM gcand"
            " UNION ALL SELECT g.h, g.reason, g.detail, g.step, g.prev FROM gap g JOIN (SELECT DISTINCT h, reason FROM gcand) c"
            " ON c.h = g.h AND c.reason = g.reason) u JOIN stp s ON s.id = u.step JOIN hn p ON p.id = u.prev"
            " JOIN txt t ON t.id = u.detail) WHERE n = 1",
    "dgap": "INSERT INTO dgap SELECT w.h, w.reason FROM gwin w LEFT JOIN gap ON gap.h = w.h AND gap.reason = w.reason"
            " WHERE gap.h IS NULL OR gap.detail <> w.detail OR gap.step <> w.step OR gap.prev <> w.prev",
    "gap_update": "UPDATE gap SET detail = w.detail, step = w.step, prev = w.prev FROM gwin w WHERE gap.h = w.h AND gap.reason = w.reason"
                  " AND (gap.detail <> w.detail OR gap.step <> w.step OR gap.prev <> w.prev)",
    "gap_new": "INSERT INTO gap SELECT w.h, w.reason, w.detail, w.step, w.prev FROM gwin w WHERE NOT EXISTS"
               " (SELECT 1 FROM gap WHERE gap.h = w.h AND gap.reason = w.reason)",
}
CLEAR_ROUND_LATTICE = CLEAR_ROUND + ["DELETE FROM win", "DELETE FROM gwin"]


class LatticeSqlStore(SqlStore):
    """`SqlStore` under the lattice semantics: a holder keeps every value that arrives unless it is MANY (named by the
    solver before the pass), then it keeps none and tells the escape named for it; ties between arrivals are broken by
    content, so the rows do not depend on the order anything was derived in."""
    lattice = True

    def __init__(self, which: Optional[str] = None):
        super().__init__(which, SCHEMA_LATTICE)
        self.marks.update({"stp": [], "hn": [], "txt": [], "many": []})
        self.dropped: Dict[int, str] = {}

    def add_step(self, sid: int, step) -> None:
        self.marks["stp"].append((sid, *_step_key(step)))

    def add_name(self, hid: int, name: str) -> None:
        self.marks["hn"].append((hid, name))

    def add_text(self, tid: int, text: str) -> None:
        self.marks["txt"].append((tid, text))

    def mark_many(self, hid: int, sink: int) -> None:
        self.marks["many"].append((hid, sink))

    def _marks(self) -> None:
        for table, rows in self.marks.items():
            if rows:
                self.eng.many(table, len(rows[0]), rows)
                self.marks[table] = []

    def _route(self, sink: bool) -> None:
        eng = self.eng
        if not eng.query("SELECT 1 FROM many LIMIT 1"):
            return
        if sink:
            eng.run(ROUND_LATTICE["sink"])
        eng.run("DELETE FROM dropped")
        eng.run(ROUND_LATTICE["dropped"])
        for v, name in eng.query("SELECT v, name FROM dropped"):
            if v not in self.dropped or name < self.dropped[v]:
                self.dropped[v] = name
        eng.run(ROUND_LATTICE["drop_many"])

    def begin(self, pe, pv, pg) -> None:
        eng = self.eng
        self._marks()
        eng.many("pe", 4, pe)
        eng.many("cand", 6, pv)
        eng.many("gcand", 5, pg)
        for sql in ("new_edges", "keep_edges", "flow_values", "carry_values", "flow_gaps", "carry_gaps"):
            eng.run(ROUND_LATTICE[sql])
        for sql in CLEAR_DELTA:
            eng.run(sql)
        self._route(True)

    def keep(self, rows, cap: int) -> None:
        for hid, vid, rank, step, prev in rows:
            if not self.eng.query("SELECT 1 FROM many WHERE h = ?", (hid,)) and \
                    not self.eng.query("SELECT 1 FROM val WHERE h = ? AND v = ?", (hid, vid)):
                self.eng.run("INSERT INTO val VALUES (?, ?, ?, ?, ?, 1)", (hid, vid, rank, step, prev))

    def merge(self, cap: int) -> List[int]:
        eng = self.eng
        self._route(False)
        for sql in ("best", "best_kept", "win", "raised", "raise", "fresh", "take", "took"):
            eng.run(ROUND_LATTICE[sql])
        # a holder that more than `cap` values reach is MANY from now on in this pass (the solver runs again with it MANY
        # from the start): its values are dropped, and what flows from it was derived already and is discarded with the pass
        over = [h for (h,) in eng.query("SELECT h FROM val WHERE h NOT IN (SELECT h FROM many) GROUP BY h HAVING COUNT(*) > ?", (cap,))]
        if over:
            eng.many("many", 2, [(h, -1) for h in over])
            eng.run("DELETE FROM val WHERE h IN (SELECT h FROM many WHERE sink = -1)")
            eng.run("DELETE FROM dval WHERE h IN (SELECT h FROM many WHERE sink = -1)")
        return []

    def end(self) -> set:
        eng = self.eng
        for sql in ("gwin", "dgap", "gap_update", "gap_new"):
            eng.run(ROUND_LATTICE[sql])
        for sql in CLEAR_ROUND_LATTICE:
            eng.run(sql)
        moved = {h for (h,) in eng.query("SELECT DISTINCT h FROM dval")}
        moved |= {h for (h,) in eng.query("SELECT DISTINCT h FROM dgap")}
        return moved

    def drain_dropped(self) -> Dict[int, str]:
        out, self.dropped = self.dropped, {}
        return out

    def over(self, cap: int) -> List[int]:
        """The holders that are MANY and were not told so: those that more than `cap` values reached in this pass, and
        those a flow edge leaves a MANY holder into."""
        self._marks()
        rows = self.eng.query("SELECT h FROM many WHERE sink = -1 UNION SELECT DISTINCT dst FROM e WHERE src IN (SELECT h FROM many)"
                              " AND dst NOT IN (SELECT h FROM many) ORDER BY 1")
        return [h for (h,) in rows]


class LatticePyStore(PyStore):
    """`PyStore` under the lattice semantics (the oracle of `LatticeSqlStore`, statement for statement)."""
    lattice = True

    def __init__(self):
        super().__init__()
        self.e = defaultdict(set)           # src -> {(dst, rank, step)}
        self.many: Dict[int, int] = {}      # a holder that is MANY -> the escape holder named for it (0: it is one)
        self.dropped: Dict[int, str] = {}
        self.steps, self.hname, self.texts = [None], [None], [None]

    def bind(self, steps, hname, texts) -> None:
        self.steps, self.hname, self.texts = steps, hname, texts

    def add_step(self, sid: int, step) -> None:
        pass

    add_name = add_text = add_step

    def mark_many(self, hid: int, sink: int) -> None:
        self.many[hid] = sink

    def _wk(self, step: int, prev: int) -> tuple:
        return (_step_key(self.steps[step] if step else None), (self.hname[prev] if prev else "") or "")

    def _route(self, cand: List[tuple], sink: bool) -> List[tuple]:
        if not self.many:
            return cand
        keep, extra = [], []
        for row in cand:
            m = self.many.get(row[0])
            if m is None:
                keep.append(row)
                continue
            name = self.hname[row[0]]
            if row[1] not in self.dropped or name < self.dropped[row[1]]:
                self.dropped[row[1]] = name
            if m > 0 and sink:
                extra.append((m, row[1], row[2], row[3], row[0], 0))
        return keep + extra

    def begin(self, pe, pv, pg) -> None:
        new = set()
        for src, dst, rank, step in pe:
            if (dst, rank, step) not in self.e.get(src, ()):
                new.add((src, dst, rank, step))
        ne = sorted(new)
        for src, dst, rank, step in ne:
            self.e[src].add((dst, rank, step))
        cand = [tuple(r) for r in pv]
        for h, v, rank in self.dval:
            for dst, erank, step in self.e.get(h, ()):
                cand.append((dst, v, rank if rank < erank else erank, step, h, 0))
        for src, dst, rank, step in ne:
            for v, (vrank, _s, _p, _k) in self.val.get(src, {}).items():
                cand.append((dst, v, vrank if vrank < rank else rank, step, src, 0))
        gcand = [tuple(r) for r in pg]
        for h, reason in self.dgap:
            detail = self.gap[h][reason][0]
            for _dst, _erank, step in self.e.get(h, ()):
                gcand.append((_dst, reason, detail, step, h))
        for src, dst, rank, step in ne:
            for reason, (detail, _s, _p) in self.gap.get(src, {}).items():
                gcand.append((dst, reason, detail, step, src))
        self.cand, self.gcand = self._route(cand, True), gcand
        self.dval, self.dgap = [], []

    def keep(self, rows, cap: int) -> None:
        for hid, vid, rank, step, prev in rows:
            held = self.val[hid]
            if hid not in self.many and vid not in held:
                held[vid] = [rank, step, prev, 1]

    def merge(self, cap: int) -> List[int]:
        best: Dict[tuple, tuple] = {}
        for h, v, rank, step, prev, _plain in self._route(self.cand, False):
            key = (-rank, self._wk(step, prev))
            found = best.get((h, v))
            if found is None or key < found[0]:
                best[(h, v)] = (key, rank, step, prev)
        for (h, v), (key, rank, step, prev) in sorted(best.items()):
            old = self.val[h].get(v) if h in self.val else None
            if old is None:
                self.take(h, [(v, rank, step, prev)])
            elif not old[3] and key < (-old[0], self._wk(old[1], old[2])):
                if rank > old[0]:
                    self.dval.append((h, v, rank))
                old[0], old[1], old[2] = rank, step, prev
        for h in sorted(h for h, held in self.val.items() if h not in self.many and len(held) > cap):
            self.many[h] = -1               # MANY from now on in this pass: its values are dropped (see LatticeSqlStore.merge)
            self.val[h] = {}
            self.dval = [d for d in self.dval if d[0] != h]
        return []

    def end(self) -> set:
        best: Dict[tuple, tuple] = {}
        for h, reason, detail, step, prev in self.gcand:
            key = (self._wk(step, prev), self.texts[detail] or "")
            found = best.get((h, reason))
            if found is None or key < found[0]:
                best[(h, reason)] = (key, detail, step, prev)
        for (h, reason), (key, detail, step, prev) in sorted(best.items()):
            old = self.gap[h].get(reason)
            if old is None or key < (self._wk(old[1], old[2]), self.texts[old[0]] or ""):
                self.gap[h][reason] = (detail, step, prev)
                self.dgap.append((h, reason))
        self.cand, self.gcand, self.fresh = [], [], {}
        return {h for h, _v, _r in self.dval} | {h for h, _r in self.dgap}

    def drain_dropped(self) -> Dict[int, str]:
        out, self.dropped = self.dropped, {}
        return out

    def over(self, cap: int) -> List[int]:
        found = {h for h, sink in self.many.items() if sink == -1}
        for src in self.many:
            found |= {dst for dst, _r, _s in self.e.get(src, ()) if dst not in self.many}
        return sorted(found)

    def out(self, hid: int) -> List[tuple]:
        return sorted(self.e.get(hid, ()))

    def counts(self) -> Dict[str, int]:
        return {"e": sum(len(x) for x in self.e.values()), "val": sum(len(x) for x in self.val.values()),
                "gap": sum(len(x) for x in self.gap.values())}


def store_for(which: str, lattice: bool = False):
    if lattice:
        return LatticePyStore() if which == "python" else LatticeSqlStore()
    return PyStore() if which == "python" else SqlStore()


# -- holders read back from the relations -----------------------------------------------------------------------------

class _View:
    """A holder as the reference's rules read it (`values`, `gaps`, `out`), loaded from the relations."""
    __slots__ = ("solver", "hid", "_values", "_gaps")

    def __init__(self, solver: "RelSolver", hid: int, values=None, gaps=None):
        self.solver, self.hid, self._values, self._gaps = solver, hid, values, gaps

    @property
    def values(self) -> Dict[tuple, tuple]:
        if self._values is None:
            self._values = self.solver._load_values([self.hid]).get(self.hid, {})
        return self._values

    @property
    def gaps(self) -> Dict[str, tuple]:
        if self._gaps is None:
            self._gaps = self.solver._load_gaps([self.hid]).get(self.hid, {})
        return self._gaps

    @property
    def out(self) -> List[tuple]:
        return self.solver._out(self.hid)


class _HolderMap:
    """`solver.holders`: every holder named so far (interned), read through views."""

    def __init__(self, solver: "RelSolver"):
        self.s = solver
        self.cache: Dict[int, _View] = {}
        self.epoch = -1

    def _fresh(self):
        """Views of holders a round changed are read again; the others stay as read."""
        stale = self.s.stale
        if stale:
            for hid in stale:
                self.cache.pop(hid, None)
            self.s.stale = set()

    def __contains__(self, name) -> bool:
        hid = self.s.hid.get(name)
        return hid is not None and hid in self.s.created

    def __len__(self) -> int:
        return len(self.s.created)

    def __iter__(self):
        return iter([self.s.hname[h] for h in sorted(self.s.created)])

    def get(self, name, default=None):
        hid = self.s.hid.get(name)
        if hid is None or hid not in self.s.created:
            return default
        self._fresh()
        view = self.cache.get(hid)
        if view is None:
            view = self.cache[hid] = _View(self.s, hid)
        return view

    def __getitem__(self, name):
        found = self.get(name)
        if found is None:
            raise KeyError(name)
        return found

    def prefetch(self, names: Iterable[str]) -> None:
        self.s.flush()
        self._fresh()
        ids = [self.s.hid[n] for n in names if n in self]
        ids = [i for i in ids if i not in self.cache or self.cache[i]._values is None]
        values, gaps = self.s._load_values(ids), self.s._load_gaps(ids)
        for i in ids:
            self.cache[i] = _View(self.s, i, values.get(i, {}), gaps.get(i, {}))

    def items(self):
        names = list(self)
        self.prefetch(names)
        for name in names:
            yield name, self.get(name)

    def values(self):
        for _name, view in self.items():
            yield view


# -- the solver ---------------------------------------------------------------------------------------------------

class _Created(set):
    """The holders made so far; one made after read_unbound is read as made (Solver.unbound_one), as the reference's."""

    def __init__(self, solver):
        super().__init__()
        self.solver = solver

    def add(self, hid) -> None:
        if hid not in self:
            super().add(hid)
            if self.solver.unbound_read:
                self.solver.unbound_one(self.solver.hname[hid])

    def __ior__(self, other):
        for hid in sorted(other):
            self.add(hid)
        return self


class RoundSolver(vf.Solver):
    """The reference's rules over a store of rounds: `PyStore` (dictionaries, the reference evaluator) or `SqlStore`
    (relations, SQLite or DuckDB). The driver, the interning and the order rules run in are the same for both, so the two
    differ only in where the rows live and what moves them."""

    def __init__(self, *args, store: str = "python", many=(), semantics: Optional[str] = None,
                 shuffle: Optional[int] = None, **kwargs):
        super().__init__(*args, **kwargs)
        self._ctor = (args, dict(kwargs, shuffle=shuffle), store, semantics)
        self.semantics = semantics or os.environ.get("CONTEXTCLOUD_VF_SEMANTICS", "lattice")
        self.lattice = self.semantics != "legacy"
        self.many_names = frozenset(many)          # the holders that are MANY in this pass (the lattice semantics)
        self.store = store_for(store, self.lattice)
        self.passes = 1
        # a test's lever (tests/test_vf_order.py): every order the rounds could take is shuffled by this generator
        self.shuffle = random.Random(shuffle) if shuffle is not None else None
        self.hid: Dict[str, int] = {}
        self.hname: List[Optional[str]] = [None]
        self.vid: Dict[tuple, int] = {}
        self.vals: List[Optional[tuple]] = [None]
        self.step_id: Dict[tuple, int] = {}
        self.steps: List[Optional[list]] = [None]
        self.text_id: Dict[str, int] = {}
        self.texts: List[Optional[str]] = [None]
        if self.lattice and hasattr(self.store, "bind"):
            self.store.bind(self.steps, self.hname, self.texts)
        self.dyn: Dict[int, List[list]] = defaultdict(list)
        self.holders = _HolderMap(self)
        self.pe: List[tuple] = []
        self.pv: List[tuple] = []
        self.pg: List[tuple] = []
        self.pk: List[tuple] = []          # kept values (an escape's record), written as they come
        self.watched_new: List[tuple] = []
        self.changed: set = set()          # holders whose values or gaps changed since their rules last ran
        self.created = _Created(self)      # the holders the reference would have made (a source, a receiver, a watch)
        self.delta = False
        self.epoch = 0
        self.stale: set = set()            # holders whose rows changed since their views were read
        self.rounds = 0
        self.dispatches = 0
        self.store_seconds = 0.0
        self.rule_seconds = 0.0

    # -- interning
    def h(self, name: str) -> int:
        found = self.hid.get(name)
        if found is None:
            found = self.hid[name] = len(self.hname)
            self.hname.append(name)
            if name.startswith("esc:"):
                self.store.mark_escape(found)
            if self.lattice:
                self.store.add_name(found, name)
                if name in self.many_names:
                    self._make_many(found, name)
        return found

    def _make_many(self, hid: int, name: str) -> None:
        """A holder that is MANY: it keeps no value and is not known (a gap, as a holder past the cap was), and what
        arrives at it reaches the escape named for it (an escape holder has none)."""
        sink = 0 if name.startswith("esc:") else self.h(vf._sink("not_followed", f"{MANY_DETAIL} at {name}"))
        self.store.mark_many(hid, sink)
        self.pg.append((hid, "not_followed", self.t(MANY_DETAIL), 0, 0))
        self.created.add(hid)

    def v(self, value: tuple) -> int:
        found = self.vid.get(value)
        if found is None:
            found = self.vid[value] = len(self.vals)
            self.vals.append(value)
            self.store.mark_value(found, value[0])
        return found

    def s(self, step) -> Optional[int]:
        if step is None:
            return 0 if self.lattice else None
        key = tuple(step)
        found = self.step_id.get(key)
        if found is None:
            found = self.step_id[key] = len(self.steps)
            self.steps.append(step)
            if self.lattice:
                self.store.add_step(found, step)
        return found

    def t(self, text: Optional[str]) -> Optional[int]:
        if text is None:
            return 0 if self.lattice else None
        found = self.text_id.get(text)
        if found is None:
            found = self.text_id[text] = len(self.texts)
            self.texts.append(text)
            if self.lattice:
                self.store.add_text(found, text)
        return found

    def _p(self, prev) -> Optional[int]:
        """The holder a value or gap came from, or none (0 under the lattice semantics, where nothing is null)."""
        return self.h(prev) if prev is not None else (0 if self.lattice else None)

    # -- the reference's primitives, buffered for the next round
    def holder(self, name: str):
        self.created.add(self.h(name))
        return self.holders.get(name)

    def enqueue(self, name: str) -> None:
        pass

    def edge(self, src: str, dst: str, rank: int, step) -> None:
        if dst.startswith("esc:"):
            self.escape_edges.append((src, dst, step))
        src_id = self.h(src)
        self.created.add(src_id)
        self.pe.append((src_id, self.h(dst), rank, self.s(step)))

    def watch(self, src: str, constraint: list) -> None:
        hid = self.h(src)
        self.created.add(hid)
        self.dyn[hid].append(constraint)
        self.watched_new.append((hid, constraint))

    def add_value(self, name: str, value: tuple, rank: int, step, prev=None) -> None:
        hid = self.h(name)
        self.created.add(hid)
        self.pv.append((hid, self.v(value), rank, self.s(step), self._p(prev), 0))

    def add_gap(self, name: str, reason: str, detail: str, step, prev=None) -> None:
        hid = self.h(name)
        self.created.add(hid)
        self.pg.append((hid, reason, self.t(detail), self.s(step), self._p(prev)))

    def _keep_value(self, name: str, value: tuple, rank: int, step, prev) -> None:
        self.kept.add((name, value))
        self.created.add(self.h(name))
        self.pk.append((self.h(name), self.v(value), rank, self.s(step), self._p(prev)))

    def push(self, src, h, dst, rank, step) -> None:      # never called: rounds move values
        raise AssertionError("push is a round in this solver")

    def special_arrival(self, hid: int, vid: int, rank: int, step: Optional[int], prev: Optional[int]) -> bool:
        """The reference's add_value for a container, object or class arriving at an escape; True when the value is
        then taken as any value is (False: kept as the escape's record)."""
        name, value = self.hname[hid], self.vals[vid]
        stepv = self.steps[step] if step else None
        prevn = self.hname[prev] if prev else None
        esc_callee = vf.escape_callee(name)
        kind = callee_object_kind(esc_callee) if esc_callee else "any"
        if kind == "none":
            self._keep_value(name, value, rank, stepv, prevn)
            return False
        if kind == "protocol" and value[0] in ("inst", "cls"):
            self.obj_protocol.setdefault((value[1], value[0] == "cls" or value[2] == 1), esc_callee)
            self._keep_value(name, value, rank, stepv, prevn)
            return False
        if value[0] == "ctr":
            if value[1] not in self.ctr_escaped:
                self.container_escapes(name, value[1], stepv)
        elif value[0] in ("inst", "cls"):
            tag = value[2] if value[0] == "inst" and isinstance(value[2], str) else (
                1 if value[0] == "cls" or value[2] == 1 else 0)
            self.obj_escaped.setdefault((value[1], tag), name)
        return True

    # -- reading back
    def _load_values(self, ids: List[int]) -> Dict[int, Dict[tuple, tuple]]:
        out: Dict[int, Dict[tuple, tuple]] = defaultdict(dict)
        for h, rows in self.store.values(ids).items():
            for v, rank, step, prev in rows:
                out[h][self.vals[v]] = (rank, self.steps[step] if step else None, self.hname[prev] if prev else None)
        return out

    def _load_gaps(self, ids: List[int]) -> Dict[int, Dict[str, tuple]]:
        out: Dict[int, Dict[str, tuple]] = defaultdict(dict)
        for h, rows in self.store.gaps(ids).items():
            for reason, detail, step, prev in rows:
                out[h][reason] = (self.texts[detail] if detail else None, self.steps[step] if step else None,
                                  self.hname[prev] if prev else None)
        return out

    def _out(self, hid: int) -> List[tuple]:
        self.flush()
        return [(self.hname[dst], rank, self.steps[step] if step else None) for dst, rank, step in self.store.out(hid)]

    # -- one round, and the fixed point
    def _pending(self) -> bool:
        return bool(self.pe or self.pv or self.pg or self.pk)

    def flush(self) -> bool:
        """Move every buffered edge, value and gap and every change one round; True when anything moved."""
        if not (self._pending() or self.delta):
            return False
        started = time.monotonic()
        store = self.store
        self.rounds += 1
        self.epoch += 1
        pe, pv, pg = self.pe, self.pv, self.pg
        self.pe, self.pv, self.pg = [], [], []
        if self.shuffle:
            for rows in (pe, pv, pg):
                self.shuffle.shuffle(rows)
        store.begin(pe, pv, pg)
        special = store.specials()
        if special:
            if self.lattice:        # in the order of their content, so which arrival names an escape's container is not the order met
                special.sort(key=lambda r: (self.hname[r[0]], repr(self.vals[r[1]]), -r[2],
                                            _step_key(self.steps[r[3]] if r[3] else None),
                                            (self.hname[r[4]] if r[4] else "") or ""))
            taken = [(h, v, r, st, p, 1) for h, v, r, st, p in special if self.special_arrival(h, v, r, st, p)]
            store.add_cand(taken)
        if self.pk:         # kept values: recorded in the escape, never raised, never moved, within the cap
            store.keep(self.pk, vf.MAX_VALUES)
            self.stale.update(row[0] for row in self.pk)
            self.pk = []
        for hid in store.merge(vf.MAX_VALUES):
            self._full_holder(hid)
        if self.lattice:
            for vid, name in store.drain_dropped().items():
                if self.vals[vid][0] in ("fn", "cls") and (self.vals[vid] not in self.overflow
                                                            or name < self.overflow[self.vals[vid]]):
                    self.overflow[self.vals[vid]] = name
        moved = store.end()
        self.stale |= moved
        self.delta = bool(moved)
        self.changed |= moved
        self.created |= moved
        self.store_seconds += time.monotonic() - started
        return True

    def _full_holder(self, hid: int) -> None:
        """A holder the round would take past MAX_VALUES: it takes the best arrivals up to the cap (by rank, then by
        value, so not by the order values were first met), the rest escape and the holder is not known (the reference's add_value on a full holder)."""
        have, rows = self.store.full_rows(hid)
        rows = sorted(rows, key=lambda r: (-r[1], repr(self.vals[r[0]])))     # by rank, then by the value itself
        room = max(0, vf.MAX_VALUES - have)
        take, rest = rows[:room], rows[room:]
        self.store.take(hid, take)
        name = self.hname[hid]
        for vid, rank, step, prev in rest:
            value = self.vals[vid]
            stepv = self.steps[step] if step else None
            self.add_gap(name, "not_followed", f"more than {vf.MAX_VALUES} values can arrive", stepv,
                         self.hname[prev] if prev else None)
            if value not in self.overflow and not name.startswith("esc:"):
                t = self.new_tmp()
                tid = self.h(t)
                self.created.add(tid)
                self.store.take(tid, [(vid, rank, step, prev)], delta=False)
                self.stale.add(tid)
                self.edge(t, vf._sink("not_followed", f"more than {vf.MAX_VALUES} values can arrive at {name}"),
                          vf.CERTAIN, stepv)
            self.overflow.setdefault(value, name)

    def solve(self) -> None:
        """The lattice semantics: a holder that more than MAX_VALUES values reach is MANY. A pass runs with the holders found
        so far MANY from the start, and a holder it sees pass the cap (or a flow edge leaving a MANY holder into it) is
        added, until a pass finds none; that pass derived nothing from any value of a holder that is MANY, so no row
        depends on which of a MANY holder's values were met before it was. Most programs have none: their first pass is the
        result."""
        if not self.lattice:
            return super().solve()
        super().solve()
        over = self._over_names() - self.many_names
        if not over:
            return
        many, passes = set(self.many_names), self.passes
        last = self
        while over:
            many |= over
            args, kwargs, store, semantics = self._ctor
            nxt = type(self)(*args, store=store, many=many, semantics=semantics, **kwargs)
            nxt.passes = passes = passes + 1
            vf.Solver.solve(nxt)
            if last is not self:
                last.store.close()
            last, over = nxt, nxt._over_names() - many
        self.store.close()
        self.__dict__ = last.__dict__

    def _over_names(self) -> set:
        self.flush()
        return {self.hname[h] for h in self.store.over(vf.MAX_VALUES)}

    def run(self) -> None:
        while True:
            self.flush()
            work: Dict[int, List[list]] = {}
            changed = sorted(self.changed)
            if self.shuffle:
                self.shuffle.shuffle(changed)
            for hid in changed:
                found = self.dyn.get(hid)
                if found:
                    work[hid] = list(found)
                    if self.shuffle:
                        self.shuffle.shuffle(work[hid])
            self.changed = set()
            listed_ids = {hid: {id(c) for c in found} for hid, found in work.items()}
            for hid, constraint in self.watched_new:
                listed = work.setdefault(hid, [])
                ids = listed_ids.setdefault(hid, set())
                if id(constraint) not in ids:
                    ids.add(id(constraint))
                    listed.append(constraint)
            self.watched_new = []
            if not work:
                if not self._pending() and not self.delta:
                    return
                continue
            started = time.monotonic()
            self.holders.prefetch([self.hname[h] for h in work])
            views = {h: self.holders.get(self.hname[h]) for h in work}
            order = sorted(work)
            if self.shuffle:
                self.shuffle.shuffle(order)
            for hid in order:
                name = self.hname[hid]
                for constraint in work[hid]:
                    self.dispatches += 1
                    self.dynamic(constraint, name, views[hid])
            self.rule_seconds += time.monotonic() - started

    # -- phases that read many holders at once
    def completeness(self) -> bool:
        self.flush()
        self.holders.prefetch([self.hname[h] for h in sorted(self.created) if self.hname[h].startswith("esc:")])
        return super().completeness()

    def container_aliases(self) -> bool:
        self.flush()
        self.ctr_holders = {self.hname[h] for h in self.store.ctr_holders()}
        return super().container_aliases()

    def receivers_without_values(self) -> None:
        self.flush()
        self.holders.prefetch([recv for recv, _c in self.receivers])
        super().receivers_without_values()

    def fixture_only(self, fid: str) -> bool:
        info = self.functions.get(fid, {})
        if not info.get("fixture") or self.dynamic_fixtures:
            return False
        vids = [i for b in (0, 1, 2) for i in [self.vid.get(("fn", fid, b))] if i]
        if not vids:
            return True
        for h in self.store.escapes_holding(vids):
            name = self.hname[h]
            if not (("decorated by" in name and "pytest" in name)
                    or f"passed at {info['file']}:{info['first_line']} to a callee not known" in name):
                return False
        return True

    def object_escapes(self) -> bool:
        self.flush()
        return super().object_escapes()

    def silent_patches(self) -> bool:
        self.flush()
        self.holders.prefetch(sorted(self.silent_holders))
        return super().silent_patches()

    def finish_containers(self) -> None:
        self.flush()
        self.holders.prefetch([holder for holder, _k, _t, _s in self.elem_loads])
        super().finish_containers()

    # -- results as facts
    def derived_values(self):
        self.flush()
        for h, v, rank, step, prev in self.store.all_values():
            value = self.vals[v]
            yield (self.hname[h], value[0], value[1], value[2], rank, self.steps[step] if step else None,
                   self.hname[prev] if prev else None)

    def derived_gaps(self):
        self.flush()
        for h, reason, detail, step, prev in self.store.all_gaps():
            yield (self.hname[h], reason, self.texts[detail] if detail else None, self.steps[step] if step else None,
                   self.hname[prev] if prev else None)

    def allocation_sites(self):
        self.flush()
        found = set()
        for v in self.store.distinct_values():
            value = self.vals[v]
            if value[0] == "inst" and isinstance(value[2], str):
                found.add((value[1], value[2]))
        return sorted(found)

    def stats(self) -> Dict:
        return {"store": self.store.name, "rounds": self.rounds, "dispatches": self.dispatches,
                "store_seconds": round(self.store_seconds, 2), "rule_seconds": round(self.rule_seconds, 2),
                "holders": len(self.created), "values": len(self.vals) - 1, "steps": len(self.steps) - 1,
                "semantics": self.semantics, "many": len(self.many_names), "passes": self.passes,
                **self.store.counts()}


class RelSolver(RoundSolver):
    """The relational solver: the rounds in SQL (the default; CONTEXTCLOUD_VALUEFLOW=sql names it too)."""

    def __init__(self, *args, store: str = "sql", **kwargs):
        super().__init__(*args, store=store, **kwargs)
