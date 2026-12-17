"""Evidence per edge from other engines, and the narrow `contested` status.

**The verdict stays Context Cloud's.** A call's certainty is what Jedi and certification decided: `semantic`,
`heuristic` or `unknown`. Another engine's answer is kept beside it, per engine, and never changes it: a second engine
never upgrades an unknown or a heuristic call (on every probe site where Pyrefly or scip-python claimed what Context
Cloud withheld, they were wrong).

**Contested** is one thing only: Context Cloud is certain (`semantic`) and another engine names a *different definite
target inside the repository*. An engine that says `none` (it does not know), gives `candidates`, names a target
outside the repository, or is unavailable contests nothing. Contested is derived from this table when an answer is
read (`contests`), never stored on the edge, so it cannot drift from the evidence; a contested edge is still `semantic`
in every gate, and is counted apart.

**The table.** `edge_evidence` holds one engine's answer at one call site of one file in one tier, keyed by
(file, tier, line, col, engine): the site as `edges` stores a call (its line and the column of its callee name), the
engine's status (`definite`, `candidates`, `none`), its target, the target's file and line, the engine's version and
snapshot, the hash of the text the answer was read against, the revision, and when it was recorded. A site an engine
could not answer (`unavailable`) is not recorded, and an engine that is down records nothing, so its absence is never
mistaken for disagreement. A file's rows go when its facts are replaced (`Store.replace_file`), exactly as its edges
do: a re-index or a buffer change leaves no stale answer, and a row is read only while its hash is the file's.

**Engines.** Pyrefly (`engines/pyrefly.py`) is live: the indexer asks it after Context Cloud resolves a file, in the
saved sync (the changed files, the dependents, the buffers read again) and at a buffer's resolution after a pause,
never in the syntax stage. It is off unless configured: `CONTEXTCLOUD_EVIDENCE=pyrefly`, or `Indexer(evidence=...)`.
scip-python is batch, saved tier only: `record_scip` imports `scip.scip_edges` results (`audit.py` runs it).
"""
from __future__ import annotations

from contextcloud import sourcetext
import hashlib
import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

EVIDENCE_SCHEMA = """
-- One engine's answer at one call site: the site as `edges` stores a call, keyed like a file's edges,
-- so a re-index or a buffer change replaces it. `sha256` is the text it was read against.
CREATE TABLE IF NOT EXISTS edge_evidence (
  file        TEXT NOT NULL,
  tier        TEXT NOT NULL CHECK (tier IN ('saved', 'working')),
  line        INTEGER NOT NULL,
  col         INTEGER NOT NULL,
  name        TEXT,               -- the callee as written at the site (edges.name)
  engine      TEXT NOT NULL,      -- pyrefly, scip-python
  status      TEXT NOT NULL CHECK (status IN ('definite', 'candidates', 'none')),
  target      TEXT,               -- the one target, in the store's symbol form, when definite
  target_file TEXT,
  target_line INTEGER,
  targets     TEXT NOT NULL DEFAULT '[]',   -- JSON: every target named, [{target, file, line, outside}]
  outside     INTEGER NOT NULL DEFAULT 0,   -- the definite target is outside the repository
  why         TEXT,               -- the engine's reason for `none` or `candidates`
  version     TEXT,               -- the engine and its version
  snapshot    TEXT,               -- the engine's own state: Pyrefly's snapshot, scip-python's index
  sha256      TEXT NOT NULL,
  revision    INTEGER,
  recorded_at TEXT NOT NULL DEFAULT (datetime('now')),
  PRIMARY KEY (file, tier, line, col, engine)
);
"""

ENV = "CONTEXTCLOUD_EVIDENCE"
LIVE_ENGINES = ("pyrefly",)
LABELS = {"pyrefly": "Pyrefly", "scip-python": "scip-python"}
CONTESTED = "contested"            # the word for a contested call, beside certain, likely, can't tell
COLUMNS = ("file", "tier", "line", "col", "name", "engine", "status", "target", "target_file", "target_line", "targets",
           "outside", "why", "version", "snapshot", "sha256", "revision")


def label(engine: str) -> str:
    return LABELS.get(engine, engine)


def configured(value: Optional[str] = None) -> Tuple[str, ...]:
    """The live engines asked for: `CONTEXTCLOUD_EVIDENCE` (a comma separated list, `pyrefly` the one there is), none
    when unset, empty, `0` or `off`."""
    value = os.environ.get(ENV, "") if value is None else value
    names = [part.strip().lower() for part in value.split(",") if part.strip()]
    if any(n in ("0", "off", "none", "false") for n in names):
        return ()
    return tuple(n for n in names if n in LIVE_ENGINES)


# ----------------------------------------------------------------------------------------------- recording

def rows_from_answers(answers: Iterable, engine: str, version: Optional[str], snapshot, sha256: str,
                      names: Optional[Dict[Tuple[int, int], str]] = None) -> List[Dict]:
    """Rows for the table from an engine's answers (`engines.pyrefly.Answer`, or their `as_dict()`): `unavailable` is
    no answer and is left out."""
    rows = []
    for answer in answers:
        a = answer.as_dict() if hasattr(answer, "as_dict") else dict(answer)
        if a.get("status") not in ("definite", "candidates", "none") or a.get("col") is None:
            continue
        targets = [{"target": t.get("target"), "file": t.get("file"), "line": t.get("line"),
                    "outside": bool(t.get("outside"))} for t in a.get("targets") or []]
        one = targets[0] if a["status"] == "definite" and targets else {}
        rows.append({"line": a["line"], "col": a["col"], "name": (names or {}).get((a["line"], a["col"])),
                     "engine": engine, "status": a["status"], "target": one.get("target"),
                     "target_file": one.get("file"), "target_line": one.get("line"), "targets": json.dumps(targets),
                     "outside": int(bool(one.get("outside"))), "why": a.get("why"), "version": version,
                     "snapshot": None if snapshot is None else str(snapshot), "sha256": sha256})
    return rows


def write_rows(db: sqlite3.Connection, file: str, tier: str, revision: Optional[int], by_engine: Dict[str, List[Dict]]) -> None:
    """Each engine's rows for one file and tier, replacing what that engine had recorded there."""
    with db:
        for engine, rows in by_engine.items():
            db.execute("DELETE FROM edge_evidence WHERE file = ? AND tier = ? AND engine = ?", (file, tier, engine))
            db.executemany(f"INSERT OR REPLACE INTO edge_evidence ({', '.join(COLUMNS)}) VALUES "
                           f"({', '.join('?' * len(COLUMNS))})",
                           [tuple({**r, "file": file, "tier": tier, "revision": revision}.get(c) for c in COLUMNS)
                            for r in rows])


def call_sites(edges: Iterable[Dict]) -> List[Tuple[int, int, Optional[str]]]:
    """The call sites an engine is asked about: every call with a callee name (a column), once each."""
    seen, out = set(), []
    for e in edges:
        if e.get("kind") == "calls" and e.get("col") is not None and (e["line"], e["col"]) not in seen:
            seen.add((e["line"], e["col"]))
            out.append((e["line"], e["col"], e.get("name")))
    return out


class EvidencePass:
    """The live engines an indexer asks after it resolves a file. Each engine starts on first use and is kept; an engine
    that cannot start, or stops, is asked nothing more and records nothing. `engines` are names (`pyrefly`) or engine
    objects with the adapter's interface (`name`, `available`, `version`, `snapshot`, `resolve_calls`, `set_buffer`,
    `drop_buffer`, `saved`, `close`), for tests."""

    def __init__(self, root: Path, engines: Iterable = ()) -> None:
        self.root = Path(root).resolve()
        self.wanted = list(engines)
        self._engines: Dict[str, object] = {}
        self.timings: Dict[str, float] = {}          # seconds spent asking, by engine, since the last `take_timings`
        self.reasons: Dict[str, str] = {}

    @property
    def active(self) -> bool:
        return bool(self.wanted)

    def _get(self, wanted) -> Optional[object]:
        name = wanted if isinstance(wanted, str) else getattr(wanted, "name", "engine")
        engine = self._engines.get(name)
        if engine is None:
            if isinstance(wanted, str):
                if wanted == "pyrefly":
                    from contextcloud.engines.pyrefly import PyreflyEngine
                    engine = PyreflyEngine(self.root)
                else:
                    return None
            else:
                engine = wanted
            engine._evidence_fresh = True             # started for this pass: it has read the disk as it is now
            self._engines[name] = engine
        if not getattr(engine, "available", False):
            self.reasons[name] = getattr(engine, "reason", None) or "unavailable"
            return None
        return engine

    def engines(self) -> List[Tuple[str, object]]:
        out = []
        for wanted in self.wanted:
            engine = self._get(wanted)
            if engine is not None:
                out.append((getattr(engine, "name", wanted), engine))
        return out

    def saved(self, changed: Iterable[str] = (), deleted: Iterable[str] = (), created: Iterable[str] = ()) -> None:
        """Files written or removed on disk, told to every live engine that read the disk before them."""
        changed, deleted, created = list(changed), list(deleted), list(created)
        for name, engine in self.engines():
            if getattr(engine, "_evidence_fresh", False):
                engine._evidence_fresh = False
                continue
            engine.saved([f for f in changed if f not in created], deleted, created)

    def ask(self, file: str, tier: str, text: str, edges: Iterable[Dict]) -> Dict[str, List[Dict]]:
        """Each live engine's rows for the call sites among `edges` (one file's, in `tier`). A working buffer is shown
        to the engine for the question and taken back after it, so the engine never answers the saved tier from a
        buffer's text, and other files are read as saved, as Context Cloud's working tier reads them. An engine that is
        down, or goes down mid-way, gives no rows at all (not empty rows: nothing is replaced)."""
        sites = call_sites(edges)
        names = {(line, col): name for line, col, name in sites}
        sha256 = hashlib.sha256(text.encode()).hexdigest()
        out: Dict[str, List[Dict]] = {}
        for name, engine in self.engines():
            started = time.perf_counter()
            engine._evidence_fresh = False           # it has been asked: a later save must be told to it
            buffered = tier == "working" and engine.set_buffer(file, text)
            try:
                answers = engine.resolve_calls(file, [(line, col) for line, col, _ in sites]) if sites else []
            finally:
                if buffered:
                    engine.drop_buffer(file)
            self.timings[name] = self.timings.get(name, 0.0) + time.perf_counter() - started
            if not getattr(engine, "available", False) or (tier == "working" and not buffered):
                self.reasons[name] = getattr(engine, "reason", None) or "unavailable"
                continue
            out[name] = rows_from_answers(answers, name, getattr(engine, "version", None),
                                          getattr(engine, "snapshot", None), sha256, names)
        return out

    def warm(self, file: str, sites: Sequence[Tuple[int, int]]) -> None:
        """Start the engines and have them read `file` (one question, its answer dropped): an engine that checks a file
        lazily pays that on its first question, which would otherwise land on the first resolution after a pause."""
        for name, engine in self.engines():
            engine._evidence_fresh = False           # it has read the disk: a later save must be told to it
            if sites:
                engine.resolve_calls(file, list(sites)[:1])

    def take_timings(self) -> Dict[str, float]:
        timings, self.timings = {k: round(v * 1000, 1) for k, v in self.timings.items()}, {}
        return timings

    def close(self) -> None:
        for engine in self._engines.values():
            try:
                engine.close()
            except Exception:
                pass
        self._engines = {}


# ----------------------------------------------------------------------------------------------- scip-python

def record_scip(db: sqlite3.Connection, root: Path, scip_edges: Iterable[Dict], version: str,
                snapshot: Optional[str] = None, revision: Optional[int] = None) -> Dict[str, int]:
    """scip-python's call shaped edges (`scip.scip_edges`, from an index of `root` as saved) as evidence in the
    saved tier, at Context Cloud's call sites. A site is matched by file, line and the column of the callee name
    (scip-python's occurrence range starts at the name, in UTF-16 units, converted here); a definite edge names its
    target, a call naming a variable or a module is `none`, and several targets at one site are `candidates`. Each
    file's rows are read against its text as it is in `root` now, so they count only while the saved tier holds that
    text. Returns counts: sites recorded by status, and edges that matched no call site of Context Cloud's."""
    from contextcloud.engines.pyrefly import from_utf16
    root = Path(root)
    by_site: Dict[Tuple[str, int, int], List[Dict]] = {}
    lines_of: Dict[str, List[str]] = {}
    texts: Dict[str, Optional[str]] = {}
    for e in scip_edges:
        if not e.get("called"):
            continue
        file = e["file"]
        if file not in texts:
            try:
                texts[file] = sourcetext.text(root / file)
            except (OSError, UnicodeDecodeError):
                texts[file] = None
            lines_of[file] = (texts[file] or "").splitlines()
        if texts[file] is None:
            continue
        line_text = lines_of[file][e["line"] - 1] if 0 < e["line"] <= len(lines_of[file]) else ""
        by_site.setdefault((file, e["line"], from_utf16(line_text, e["col"])), []).append(e)
    sites = {}
    for file in texts:
        sites[file] = {(line, col): name for line, col, name in db.execute(
            "SELECT line, col, name FROM edges WHERE tier = 'saved' AND file = ? AND kind = 'calls' AND col IS NOT NULL",
            (file,))}
    counts = {"definite": 0, "candidates": 0, "none": 0, "unmatched": 0}
    rows: Dict[str, List[Dict]] = {file: [] for file in texts if texts[file] is not None}
    for (file, line, col), found in sorted(by_site.items()):
        if (line, col) not in sites.get(file, {}):
            counts["unmatched"] += len(found)
            continue
        targets = sorted({e["callee"] for e in found if e.get("definite") and e.get("callee")})
        status = "definite" if len(targets) == 1 else "candidates" if targets else "none"
        counts[status] += 1
        why = None if targets else "; ".join(sorted({e.get("raw", "") for e in found}))
        rows[file].append({"line": line, "col": col, "name": sites[file][(line, col)], "engine": "scip-python",
                           "status": status, "target": targets[0] if status == "definite" else None,
                           "target_file": None, "target_line": None,
                           "targets": json.dumps([{"target": t, "file": None, "line": None, "outside": False}
                                                  for t in targets]),
                           "outside": 0, "why": why, "version": version, "snapshot": snapshot,
                           "sha256": hashlib.sha256(texts[file].encode()).hexdigest()})
    for file, file_rows in rows.items():
        write_rows(db, file, "saved", revision, {"scip-python": file_rows})
    return counts


# ----------------------------------------------------------------------------------------------- reading

def _view(table: str, tier: str) -> str:
    if tier == "saved":
        return f"(SELECT * FROM {table} WHERE tier = 'saved')"
    return (f"(SELECT * FROM {table} WHERE tier = 'working' UNION ALL SELECT * FROM {table} t WHERE tier = 'saved' AND "
            f"NOT EXISTS (SELECT 1 FROM files f WHERE f.file = t.file AND f.tier = 'working'))")


CONTESTS = """
SELECT e.file, e.tier, e.line, e.col, e.subject, e.name, e.target, e.raw_target, e.raw_resolution, e.via, e.via_binding,
       e.outside, e.dist, e.dist_version, e.kind
FROM {edges} e
WHERE e.kind = 'calls' AND e.resolution = 'semantic' AND e.target IS NOT NULL AND EXISTS (
  SELECT 1 FROM edge_evidence ev JOIN files f ON f.file = ev.file AND f.tier = ev.tier AND f.sha256 = ev.sha256
  WHERE ev.file = e.file AND ev.tier = e.tier AND ev.line = e.line AND ev.col = e.col AND ev.status = 'definite'
    AND ev.outside = 0 AND ev.target IS NOT NULL AND ev.target <> e.target)
"""
EVIDENCE_AT = """
SELECT ev.engine, ev.status, ev.target, ev.target_file, ev.target_line, ev.targets, ev.outside, ev.why, ev.version,
       ev.snapshot, ev.recorded_at
FROM edge_evidence ev JOIN files f ON f.file = ev.file AND f.tier = ev.tier AND f.sha256 = ev.sha256
WHERE ev.file = ? AND ev.tier = ? AND ev.line = ? AND ev.col = ? ORDER BY ev.engine
"""


def answer_disagrees(answer: Dict) -> bool:
    """True when an engine names a definite different target inside the repository."""
    return (answer["status"] == "definite" and not answer["agrees"]
            and not answer.get("outside") and answer.get("target") is not None)


def answers_at(db: sqlite3.Connection, tier: str, file: str, line: int, col: int,
               target: Optional[str], accepted: Optional[Iterable[str]] = None) -> List[Dict]:
    """Every engine's current answer at one call site, each marked with whether it agrees with `target`."""
    allowed = set(accepted) if accepted is not None else ({target} if target is not None else set())
    try:
        rows = db.execute(EVIDENCE_AT, (file, tier, line, col)).fetchall()
    except sqlite3.OperationalError:
        return []
    answers = []
    for (engine, status, etarget, efile, eline, targets, eoutside, why, version, snapshot, recorded_at) in rows:
        answer = {"engine": engine, "label": label(engine), "version": version, "status": status,
                  "agrees": status == "definite" and etarget is not None and etarget in allowed,
                  "recorded_at": recorded_at}
        if status == "definite":
            answer.update(target=etarget, target_file=efile, target_line=eline, outside=bool(eoutside))
        elif status == "candidates":
            listed = json.loads(targets or "[]")
            answer["targets"] = [t["target"] for t in listed]
            # the targets inside the repository that the accepted ones do not hold: each is one the call may run
            answer["others"] = sorted({t["target"] for t in listed if t.get("target") and not t.get("outside")}
                                      - allowed)
        if why:
            answer["why"] = why
        if snapshot is not None:
            answer["snapshot"] = snapshot
        answers.append(answer)
    return answers


def _evidence_site(db: sqlite3.Connection, tier: str, edge: Dict) -> Tuple[str, int, int, Optional[int], Optional[int]]:
    if "file" in edge:
        file, line, col = edge["file"], edge["line"], edge["col"]
    else:
        file, line_s, col_s = edge["at"].rsplit(":", 2)
        line, col = int(line_s), int(col_s)
    if edge.get("by") == "value flow":
        try:
            row = db.execute(
                "SELECT name_line, name_col FROM value_calls WHERE tier = ? AND file = ? AND line = ? AND col = ? LIMIT 1",
                (tier, file, line, col),
            ).fetchone()
        except sqlite3.OperationalError:
            row = None
        if row is not None and row[0] is not None and row[1] is not None:
            return file, line, col, row[0], row[1]
        return file, line, col, None, None
    return file, line, col, line, col


def _accepted_targets(db: sqlite3.Connection, tier: str, file: str, line: int, col: int, target: str) -> set:
    allowed = {target}
    if target.endswith(".__init__"):
        cls = target[:-9]
        try:
            row = db.execute(
                "SELECT 1 FROM edges WHERE tier = ? AND file = ? AND line = ? AND col = ? AND kind = 'calls' "
                "AND resolution = 'semantic' AND target = ? LIMIT 1",
                (tier, file, line, col, cls),
            ).fetchone()
        except sqlite3.OperationalError:
            row = None
        if row is not None:
            allowed.add(cls)
    return allowed


def _agreement(db: sqlite3.Connection, items: Sequence[Dict], tier: str = "saved") -> Dict:
    """Engine verdicts across a call path or reach closure, reusing `answers_at` and `answer_disagrees`. An engine
    disagrees at a site where it names a definite different target inside the repository, or names several targets
    (`candidates`) of which some inside the repository are not Context Cloud's: each such target is a disagreeing
    edge. Unlike `contests`, which stays narrow, a reach is cross checked against every target an engine names."""
    if not items:
        return {"engines": [], "engines_agree": 0, "engines_disagree": 0}
    try:
        has_evidence = db.execute("SELECT 1 FROM edge_evidence WHERE tier = ? LIMIT 1", (tier,)).fetchone()
    except sqlite3.OperationalError:
        has_evidence = None
    if has_evidence is None:
        return {"engines": [], "engines_agree": 0, "engines_disagree": 0}
    per_item = []
    seen = set()
    for item in items:
        file, line, col, ev_line, ev_col = _evidence_site(db, tier, item)
        if ev_line is None or ev_col is None:
            by_engine: Dict[str, Dict] = {}
        else:
            raw_targets = ([t for t in item["targets"] if t] if "targets" in item
                           else ([item["call"]] if item.get("call") else []))
            allowed = set()
            for target in raw_targets:
                allowed.update(_accepted_targets(db, tier, file, ev_line, ev_col, target))
            primary = raw_targets[0] if len(raw_targets) == 1 else None
            by_engine = {a["engine"]: a for a in answers_at(db, tier, file, ev_line, ev_col, primary, accepted=allowed)}
        seen.update(by_engine)
        per_item.append((item, file, line, col, by_engine))
    entries = []
    for name in sorted(seen):
        agrees_all = True
        disagreeing = []
        for item, file, line, col, by_engine in per_item:
            answer = by_engine.get(name)
            if answer is None:
                agrees_all = False
            elif answer_disagrees(answer):
                agrees_all = False
                disagreeing.append({"caller": item["caller"], "call": item["call"], "file": file, "line": line,
                                    "col": col, "target": answer["target"]})
            elif answer.get("others"):
                # several targets, some inside the repository that Context Cloud does not name: each disagrees
                agrees_all = False
                disagreeing += [{"caller": item["caller"], "call": item["call"], "file": file, "line": line,
                                 "col": col, "target": other} for other in answer["others"]]
            elif not answer["agrees"]:
                agrees_all = False
        if disagreeing:
            verdict = "disagree"
        elif agrees_all:
            verdict = "agree"
        else:
            verdict = "no_answer"
        entries.append({"engine": name, "verdict": verdict, "edges": disagreeing})
    return {"engines": entries,
            "engines_agree": sum(1 for e in entries if e["verdict"] == "agree"),
            "engines_disagree": sum(1 for e in entries if e["verdict"] == "disagree")}


def path_agreement(db: sqlite3.Connection, edges: Sequence[Dict], tier: str = "saved") -> Dict:
    """Engine verdicts across a call path, reusing `answers_at` and `answer_disagrees`."""
    return _agreement(db, edges, tier)


def reach_agreement(db: sqlite3.Connection, sites: Sequence[Dict], tier: str = "saved") -> Dict:
    """Engine verdicts across every call site in a reach closure, reusing `answers_at` and `answer_disagrees`."""
    return _agreement(db, sites, tier)


def contests(db: sqlite3.Connection, tier: str = "saved", file: Optional[str] = None,
             symbol: Optional[str] = None, own: bool = False, files: Optional[Iterable[str]] = None) -> List[Dict]:
    """Every contested call in the tier's view (or one file's, or those whose target is `symbol` by Context Cloud or by
    any engine), each with every engine's answer at the site, why Context Cloud believed its own, and where to trace
    it. The one place contested is derived: `where` (the MCP server and the answers module) and the context packs read it here. An index
    made before the table has none. With `own`, only the tier's own calls are read (not the saved ones the working view
    shows), as the edit log wants them. With `files`, only those files' calls (none when it is empty)."""
    sql = CONTESTS.format(edges=f"(SELECT * FROM edges WHERE tier = '{tier}')" if own else _view("edges", tier))
    params: List = []
    if file is not None:
        sql += " AND e.file = ?"
        params.append(file)
    if files is not None:
        wanted = sorted(set(files))
        if not wanted:
            return []
        if len(wanted) > 800:
            return [c for at in range(0, len(wanted), 800)
                    for c in contests(db, tier, file, symbol, own, wanted[at:at + 800])]
        sql += f" AND e.file IN ({','.join('?' * len(wanted))})"
        params += wanted
    if symbol is not None:
        sql += (" AND (e.target = ? OR EXISTS (SELECT 1 FROM edge_evidence x WHERE x.file = e.file AND x.tier = e.tier"
                " AND x.line = e.line AND x.col = e.col AND x.status = 'definite' AND x.target = ?))")
        params += [symbol, symbol]
    sql += " ORDER BY e.file, e.line, e.col"
    try:
        rows = db.execute(sql, params).fetchall()
    except sqlite3.OperationalError:
        return []
    out = []
    for (cfile, ctier, line, col, subject, name, target, raw_target, raw_resolution, via, via_binding, outside, dist,
         dist_version, kind) in rows:
        answers = answers_at(db, ctier, cfile, line, col, target)
        edge = {"file": cfile, "tier": ctier, "line": line, "col": col, "subject": subject, "name": name, "target": target,
                "raw_target": raw_target, "via": via, "via_binding": via_binding, "outside": outside, "dist": dist,
                "dist_version": dist_version}
        contest = {"file": cfile, "line": line, "col": col, "tier": ctier, "caller": subject, "call": name,
                   "status": CONTESTED,
                   "context_cloud": {"target": target, "certainty": "semantic", "why": why_certain(edge, db)},
                   "engines": answers, "trace": f"{cfile}:{line}"}
        # a model's traced verdicts (model_audit.py) beside the contest, never part of it: a model's reading, not proof
        from contextcloud.model_audit import verdicts
        contest["model"] = verdicts(db, contest)
        contest["note"] = contest_note(contest)
        out.append(contest)
    return out


def contested_at(db: sqlite3.Connection, tier: str = "saved", file: Optional[str] = None,
                 symbol: Optional[str] = None) -> Dict[Tuple[str, int, Optional[int]], Dict]:
    """`contests` by (file, line, col)."""
    return {(c["file"], c["line"], c["col"]): c for c in contests(db, tier, file, symbol)}


def why_certain(edge: Dict, db: Optional[sqlite3.Connection] = None) -> List[str]:
    """Why Context Cloud believed its own answer: Jedi's resolution, and each certification rule it passed
    (`store.certify`), said for this call.

    With a connection that can certify (`db`: the indexer's own), this is a view over the call's witness
    (`witness.witness`): one line per assumption, its claim and the first evidence, so the two never drift. Without one (a
    read-only connection, which cannot build the rules' tables) the same rules are said from the edge alone, below."""
    if db is not None and edge.get("file") and edge.get("line") is not None:
        try:
            from contextcloud import witness
            witness_record = witness.witness(db, edge.get("tier") or "saved", edge["file"], edge["line"], edge.get("col"))
        except (sqlite3.DatabaseError, witness.Disagreement):
            witness_record = None           # no connection that can certify, or tables edited behind the engine's back: say it from the edge
        if witness_record and witness_record.get("certified"):
            return ([f"Jedi resolved `{edge.get('name') or witness_record['target']}` to {edge.get('raw_target') or witness_record['target']}"]
                    + [f"{a['rule']}: no; {a['claim']} ({a['evidence'][0]})" for a in witness_record["assumptions"]])
    target = edge["target"]
    owner = target.rsplit(".", 1)[0]
    reasons = [f"Jedi resolved `{edge.get('name') or target}` to {edge.get('raw_target') or target}"]
    if edge.get("via") == "name" and edge.get("via_binding"):
        reasons.append(f"rebound: no; {edge['via_binding']} has one definition in the repository")
    else:
        reasons.append(f"rebound: no; {target} has one definition in the repository")
    reasons.append(f"patched: no; no code in the repository assigns, deletes or patches {target}")
    reasons.append(f"parameter: no; `{edge.get('name') or target}` is not a parameter, whose value its callers would choose")
    reasons.append("unbound: no; no star import that leaves the name out of its __all__ stands between the call and "
                   "its definition")
    reasons.append("returned: no; no function's return on the way to the callee reads a name bound more than once or patched")
    if edge.get("via") == "param":
        reasons.append(f"overridable: no; the receiver is a parameter ({edge.get('via_binding')}) and no class it may be "
                       f"in the repository (through self or cls, the caller's class and the classes below it) binds "
                       f"{target.rsplit('.', 1)[-1]} before {target}")
    reasons.append("receiver: no; nothing in the file's text shows the receiver may be a name a loop binds again, a changed "
                   "or reordered container position, an element picked at run time, or an object a __new__ or a "
                   "metaclass builds")
    reasons.append("loaded: no; the callee does not come from code loaded by name at run time")
    reasons.append(f"protocol: no; {owner} is not a Protocol")
    reasons.append(f"interface: no; {owner} is not an abstract interface class of typing, collections.abc or io, whose "
                   "methods a concrete class runs as its own")
    reasons.append(f"compiled: no; {target} is not named as a builtin for a class of a compiled module, which a program "
                   "reaches as the module's own class or its pure Python twin")
    reasons.append(f"synthetic: no; {target} is not defined in a stub inside Jedi's own folder, which no program runs")
    reasons.append("declared: no; the receiver's class is not left open by a return declared as Any or a Protocol")
    reasons.append("descriptor: no; it reaches the function itself, not classmethod, staticmethod or property machinery")
    if edge.get("outside"):
        reasons.append(f"shadowed: no; no workspace module has the name of {target.split('.', 1)[0]}, which a program "
                       "started from the workspace would import instead")
    if edge.get("outside") == "package":
        reasons.append(f"stale: no; read against {edge.get('dist')} {edge.get('dist_version')}, which is still installed")
    return reasons


def contest_note(contest: Dict) -> str:
    """The plain note a model reads beside a contested call."""
    others = [a for a in contest["engines"] if answer_disagrees(a)]
    named = " and ".join(a["label"] + (f" ({a['version']})" if a.get("version") else "") + f" names {a['target']}"
                         + (f" at {a['target_file']}:{a['target_line']}" if a.get("target_file") else "") for a in others)
    return (f"contested: Context Cloud resolves this call to {contest['context_cloud']['target']} with certainty, and "
            f"{named}. Context Cloud's answer stands as its verdict, but the claim is contested: trace the call at "
            f"{contest['trace']} yourself to settle it."
            + "".join(" " + v["note"] for v in contest.get("model") or []))


def short_note(contest: Dict) -> str:
    """`contested: Pyrefly names X`, for the edit log."""
    others = [a for a in contest["engines"] if answer_disagrees(a)]
    return "contested: " + "; ".join(f"{a['label']} names {a['target']}" for a in others)


def contest_lines(contest: Dict) -> List[str]:
    """A contested call for a model, line by line: both engines' answers, why Context Cloud believed its own, and where
    to trace it."""
    out = [f"CONTESTED at {contest['trace']}: the claim is contested, and you may trace it yourself."]
    out.append(f"  Context Cloud: {contest['context_cloud']['target']} (semantic, certain), because:")
    out += [f"    - {reason}" for reason in contest["context_cloud"]["why"]]
    for a in contest["engines"]:
        version = f" ({a['version']})" if a.get("version") else ""
        if a["status"] == "definite":
            where = f" at {a['target_file']}:{a['target_line']}" if a.get("target_file") else ""
            verdict = "agrees" if a["agrees"] else "names a different target"
            out.append(f"  {a['label']}{version}: {a['target']}{where} ({verdict})")
        elif a["status"] == "candidates":
            out.append(f"  {a['label']}{version}: one of {', '.join(a.get('targets', []))} (no single target)")
        else:
            out.append(f"  {a['label']}{version}: no target ({a.get('why') or 'it does not know'})")
    if contest.get("model"):
        from contextcloud.model_audit import verdict_lines
        for v in contest["model"]:
            out += verdict_lines(v)
    out.append(f"  Trace: {contest['trace']}. Context Cloud's answer is still its verdict; nothing here is hidden.")
    return out


def contested_pairs(db: sqlite3.Connection, tier: str,
                    files: Optional[Iterable[str]] = None) -> List[Tuple[str, str, Tuple[str, str]]]:
    """For the edit log (events.recertified): each contested call in `tier` itself (not the view) as (file, the edge's
    signature, ('semantic', 'contested: Pyrefly names X')), so a call becoming or ceasing to be contested is recorded as
    a certainty change is. With `files`, only those files' calls are read (the ones the pass compares)."""
    out = []
    # the tier's own calls: reading the working view would read every saved call to keep none of them
    for c in contests(db, tier, own=tier in ("saved", "working"), files=files):
        if c["tier"] != tier:
            continue
        row = db.execute("SELECT kind, subject, name, raw_target, raw_resolution FROM edges WHERE file = ? AND tier = ?"
                         " AND line = ? AND col = ? AND kind = 'calls'", (c["file"], tier, c["line"], c["col"])).fetchone()
        if row is None:
            continue
        kind, subject, name, raw_target, raw_resolution = row
        signature = "\x1f".join([kind, subject or "", name or "", raw_target or "", raw_resolution or ""])
        out.append((c["file"], signature, ("semantic", short_note(c))))
    return out


def count(db: sqlite3.Connection, tier: str = "saved") -> int:
    return len(contests(db, tier))
