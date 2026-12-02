"""The live index, in SQLite.

One schema for every file: a file is a partition of the facts, not a table of its own, so the
cross file questions are plain joins. Every fact carries its tier (`saved` for the files on disk,
`working` for an unsaved editor buffer), the revision that wrote it, its source position, and how
it was resolved (`semantic`, `heuristic`, `unknown`).

The working view is the editor's world: a file with an unsaved buffer is seen through its working
facts, every other file through its saved facts. The saved tier never sees a working fact.
"""
from __future__ import annotations

import builtins
import json
import os
import re
import sqlite3
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set

from contextcloud.edge_evidence import EVIDENCE_SCHEMA
from contextcloud.formats.store import FORMATS_SCHEMA
from contextcloud.model_audit import MODEL_SCHEMA
from contextcloud.overrides import UNSURE
from contextcloud.events import EVENTS_SCHEMA, EventLog
from contextcloud.valueflow import VALUE_SCHEMA
from contextcloud.syntax import ANY_ATTRIBUTE

SCHEMA = """
CREATE TABLE IF NOT EXISTS revisions (
  revision   INTEGER PRIMARY KEY,
  tier       TEXT NOT NULL CHECK (tier IN ('saved', 'working')),
  note       TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS files (
  file      TEXT NOT NULL,
  tier      TEXT NOT NULL CHECK (tier IN ('saved', 'working')),
  module    TEXT NOT NULL,
  sha256    TEXT NOT NULL,
  revision  INTEGER NOT NULL REFERENCES revisions(revision),
  error_nodes INTEGER NOT NULL DEFAULT 0,
  -- sites Jedi raised on while resolving the file: each is `unknown`, and the file was not read in full
  resolver_errors INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (file, tier)
);
-- Declarations: functions, classes, methods, parameters, variables.
CREATE TABLE IF NOT EXISTS symbols (
  file        TEXT NOT NULL,
  tier        TEXT NOT NULL,
  revision    INTEGER NOT NULL,
  symbol      TEXT NOT NULL,
  symbol_kind TEXT NOT NULL,
  line        INTEGER NOT NULL,
  col         INTEGER NOT NULL
);
-- Relationships from a site in a file to a target symbol: imports, calls, references, writes_attribute.
-- `subject` is the enclosing scope (caller, function); `name` is the name at the site (the local name
-- an import binds, the name read, the attribute written); `binding` is the name written through.
CREATE TABLE IF NOT EXISTS edges (
  file          TEXT NOT NULL,
  tier          TEXT NOT NULL,
  revision      INTEGER NOT NULL,
  kind          TEXT NOT NULL CHECK (kind IN ('imports', 'calls', 'references', 'writes_attribute', 'inherits',
                                           'decorated_by')),
  line          INTEGER NOT NULL,
  col           INTEGER,
  subject       TEXT,
  name          TEXT,
  binding       TEXT,
  target        TEXT,
  target_module TEXT,
  resolution    TEXT NOT NULL CHECK (resolution IN ('semantic', 'heuristic', 'unknown')),
  candidates    TEXT NOT NULL DEFAULT '[]',
  -- Jedi's own answer, before certification; `target` and `resolution` above are the certified ones.
  raw_target     TEXT,
  raw_resolution TEXT NOT NULL,
  raw_module     TEXT,
  -- the certification rule that changed the answer, if one did
  note          TEXT,
  -- for a call: `param` when the receiver of `x.m()` is a parameter, `name` when the callee is a bare name, `gate` for a
  -- lesson test's link through the harness, `entry_point` for a plugin loaded from package metadata (O6)
  via           TEXT,
  via_binding   TEXT,
  -- where Jedi's target lives when it is not the workspace (D3 O1): `package`, `stdlib`, or `outside` (code on the path
  -- no distribution owns), with the distribution, its version and a hash of its sources it was read against (O2). For an
  -- `entry_point` call, `dist_hash` is the hash of the environment's declared plugins it was read against.
  outside       TEXT,
  dist          TEXT,
  dist_version  TEXT,
  dist_hash     TEXT,
  -- for `x.m()` into code outside the workspace: the classes the receiver may hold by its declared type, when several
  -- (for `x.m()` into the workspace: the one repository class Jedi says `x` holds, for the `patched` rule),
  -- and the outside function whose return value the receiver is (`r = requests.get(u); r.json()`), whose declared
  -- return type then decides how certain the call is (D3 O3)
  receiver_types TEXT,
  receiver_from  TEXT,
  -- for `x.m()` into code outside the workspace: every class Jedi infers for the receiver (the one `m` was looked up on),
  -- which `overridable` reads to see that no class of the environment that overrides `m` can be below it
  receiver_class TEXT
);
-- Where values flow from (contextcloud/loaded.py), for the `loaded` certification rule: a holder (a function's `return`,
-- an assigned `value`, a container's `items` or `return_items`, a call's `callee` at the call's position) and one source
-- of its value (another holder by kind and name, `access` of a function read as an attribute, or `loader`: code chosen by
-- name at run time).
CREATE TABLE IF NOT EXISTS flows (
  file        TEXT NOT NULL,
  tier        TEXT NOT NULL,
  line        INTEGER,
  col         INTEGER,
  holder_kind TEXT NOT NULL,
  holder      TEXT,
  source_kind TEXT NOT NULL,
  source      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS flows_file ON flows (file, tier);
-- A hash of each file's code without comments or positions (indexer.code_shape): a save that leaves it as it was
-- changes nothing an importer reads.
CREATE TABLE IF NOT EXISTS shapes (
  file  TEXT NOT NULL,
  tier  TEXT NOT NULL,
  shape TEXT NOT NULL,
  PRIMARY KEY (file, tier)
);
-- The workspace modules Jedi read to find a file's facts, beyond those its edges name (indexer.facts_and_reaches): a
-- change to any of them may change the file's facts.
CREATE TABLE IF NOT EXISTS reaches (
  file   TEXT NOT NULL,
  tier   TEXT NOT NULL,
  module TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS reaches_module ON reaches (module, tier);
-- The text of each unsaved buffer, so context for the working tier shows the code being typed.
CREATE TABLE IF NOT EXISTS buffers (
  file     TEXT PRIMARY KEY,
  revision INTEGER NOT NULL,
  text     TEXT NOT NULL
);
-- The environment as last observed (D3 O2): every installed distribution on the search path, the version and source
-- hash it had, and the folder it is in. An edge whose (dist, dist_version, dist_hash) no longer matches is stale.
CREATE TABLE IF NOT EXISTS environment (
  dist     TEXT PRIMARY KEY,      -- the canonical name (lower case, dashes)
  name     TEXT NOT NULL,         -- as its metadata spells it
  version  TEXT NOT NULL,
  hash     TEXT,                  -- computed for the distributions an edge reaches
  location TEXT NOT NULL,
  tops     TEXT NOT NULL,         -- JSON: the top-level modules it installs
  typed    INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
-- The declared public interface of the packages and standard-library modules the workspace uses (D3 O3): symbols without
-- bodies, from stubs, a py.typed package's sources or `__all__`, keyed by the unit's (distribution, version, hash).
CREATE TABLE IF NOT EXISTS interface (
  unit        TEXT NOT NULL,      -- a distribution's canonical name, or `python:<module>` for the standard library
  dist        TEXT NOT NULL,
  version     TEXT,
  symbol      TEXT NOT NULL,
  kind        TEXT NOT NULL,      -- function, method, class, variable
  signature   TEXT NOT NULL,      -- one line per overload
  doc         TEXT,               -- the docstring's first line
  returns     TEXT,               -- the declared return type, as written
  overloads   INTEGER NOT NULL DEFAULT 1,
  protocol    INTEGER NOT NULL DEFAULT 0,
  source      TEXT NOT NULL,      -- stubs, typeshed, typed, __all__
  source_dist TEXT,               -- the stubs distribution, when the surface came from one
  file        TEXT,               -- the file it is declared in, relative to its folder
  line        INTEGER
);
CREATE INDEX IF NOT EXISTS interface_symbol ON interface (symbol);
CREATE TABLE IF NOT EXISTS interface_keys (
  unit     TEXT PRIMARY KEY,
  dist     TEXT NOT NULL,
  version  TEXT,
  hash     TEXT,
  source   TEXT NOT NULL,         -- as in interface, or `none` when the package declares nothing readable
  symbols  INTEGER NOT NULL,
  seconds  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS edges_file ON edges (file, tier);
CREATE INDEX IF NOT EXISTS edges_target ON edges (target_module, tier);
CREATE INDEX IF NOT EXISTS symbols_file ON symbols (file, tier);
CREATE INDEX IF NOT EXISTS symbols_symbol ON symbols (symbol);

-- The editor's view: working facts for files with an unsaved buffer, saved facts for the rest.
CREATE VIEW IF NOT EXISTS working_symbols AS
  SELECT * FROM symbols WHERE tier = 'working'
  UNION ALL
  SELECT * FROM symbols s WHERE tier = 'saved'
    AND NOT EXISTS (SELECT 1 FROM files f WHERE f.file = s.file AND f.tier = 'working');
CREATE VIEW IF NOT EXISTS working_flows AS
  SELECT * FROM flows WHERE tier = 'working'
  UNION ALL
  SELECT * FROM flows w WHERE tier = 'saved'
    AND NOT EXISTS (SELECT 1 FROM files f WHERE f.file = w.file AND f.tier = 'working');
CREATE VIEW IF NOT EXISTS working_edges AS
  SELECT * FROM edges WHERE tier = 'working'
  UNION ALL
  SELECT * FROM edges e WHERE tier = 'saved'
    AND NOT EXISTS (SELECT 1 FROM files f WHERE f.file = e.file AND f.tier = 'working');
"""


EDGE_COLUMNS_ADDED = ("outside", "dist", "dist_version", "dist_hash", "receiver_types", "receiver_from",
                      "receiver_class")


class Store:
    def __init__(self, path: Path) -> None:
        self.path = path
        # The index holds the code's text and structure: only its owner reads it.
        fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
        os.close(fd)
        os.chmod(str(path), 0o600)
        # A server may call from worker threads; callers serialize access (the MCP server holds a lock).
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.executescript(SCHEMA)
        self.db.executescript(EVENTS_SCHEMA)
        # other engines' answers per call site (edge_evidence.py); an index made before it gets the table here
        self.db.executescript(EVIDENCE_SCHEMA)
        # a model's verdicts at contested calls (model_audit.py), its own kind of evidence, read by no gate
        self.db.executescript(MODEL_SCHEMA)
        # cross-language format contracts (formats/), read only by `formats`; an older index gets them here
        self.db.executescript(FORMATS_SCHEMA)
        # value flow (valueflow.py): the functions a call through a value can run, written after each saved sync
        self.db.executescript(VALUE_SCHEMA)
        # the spine's relations (spine.py): value flow's facts and results as rows; an older index's blobs move once
        from contextcloud import spine
        spine.ensure(self.db)
        if spine.migrate(self.db):
            self.db.commit()
        # the edit event log (A8), beside the revisions: one row per stage of a file's text
        self.events = EventLog(self.db)
        # An index made before a column existed gets it, in the schema's order, so positional inserts line up.
        have = {row[1] for row in self.db.execute("PRAGMA table_info(edges)")}
        for column in EDGE_COLUMNS_ADDED:
            if column not in have:
                self.db.execute(f"ALTER TABLE edges ADD COLUMN {column} TEXT")
        if "resolver_errors" not in {row[1] for row in self.db.execute("PRAGMA table_info(files)")}:
            self.db.execute("ALTER TABLE files ADD COLUMN resolver_errors INTEGER NOT NULL DEFAULT 0")

    def close(self) -> None:
        from contextcloud import incremental
        incremental.forget(self.db)       # what incremental certification kept for this connection
        self.db.close()

    def new_revision(self, tier: str, note: str) -> int:
        cursor = self.db.execute("INSERT INTO revisions (tier, note) VALUES (?, ?)", (tier, note))
        return int(cursor.lastrowid)

    def replace_file(self, file: str, tier: str, revision: int, module: str, sha256: str, error_nodes: int,
                     symbols: Iterable[tuple], edges: Iterable[dict], shape: Optional[str] = None,
                     reaches: Iterable[str] = (), resolver_errors: int = 0) -> None:
        """Every fact of one file in one tier, replaced in one transaction: a stale fact cannot survive
        a re-index, and a reader never sees a file half written. The `flows` records among the edges go to their own
        table (loaded.py): they say where values come from, not what a site names."""
        edges = list(edges)
        flows = [e for e in edges if e["kind"] == "flows"]
        edges = [e for e in edges if e["kind"] != "flows"]
        with self.db:
            self.db.execute("DELETE FROM flows WHERE file = ? AND tier = ?", (file, tier))
            self.db.executemany("INSERT INTO flows VALUES (?, ?, ?, ?, ?, ?, ?, ?)", [
                (file, tier, f["line"], f["col"], f["binding"], f["subject"], f["name"], f["target"]) for f in flows])
            self.db.execute("DELETE FROM symbols WHERE file = ? AND tier = ?", (file, tier))
            self.db.execute("DELETE FROM edges WHERE file = ? AND tier = ?", (file, tier))
            # other engines' answers were about the facts replaced here: they go with them (edge_evidence.py)
            self.db.execute("DELETE FROM edge_evidence WHERE file = ? AND tier = ?", (file, tier))
            self.db.execute("INSERT OR REPLACE INTO files (file, tier, module, sha256, revision, error_nodes, resolver_errors)"
                            " VALUES (?, ?, ?, ?, ?, ?, ?)", (file, tier, module, sha256, revision, error_nodes,
                                                             resolver_errors))
            self.db.execute("DELETE FROM shapes WHERE file = ? AND tier = ?", (file, tier))
            if shape is not None:
                self.db.execute("INSERT INTO shapes VALUES (?, ?, ?)", (file, tier, shape))
            self.db.execute("DELETE FROM reaches WHERE file = ? AND tier = ?", (file, tier))
            self.db.executemany("INSERT INTO reaches VALUES (?, ?, ?)", [(file, tier, m) for m in reaches])
            self.db.executemany("INSERT INTO symbols VALUES (?, ?, ?, ?, ?, ?, ?)",
                                [(file, tier, revision, *row) for row in symbols])
            self.db.executemany(
                "INSERT INTO edges VALUES (:file, :tier, :revision, :kind, :line, :col, :subject, :name, :binding,"
                " :target, :target_module, :resolution, :candidates, :target, :resolution, :target_module, NULL, :via,"
                " :via_binding, :outside, :dist, :dist_version, :dist_hash, :receiver_types, :receiver_from, :receiver_class)",
                [{"via": None, "via_binding": None, "outside": None, "dist": None, "dist_version": None, "dist_hash": None,
                  "receiver_from": None,
                  **edge, "receiver_types": json.dumps(edge["receiver_types"]) if edge.get("receiver_types") else None,
                  "receiver_class": json.dumps(edge["receiver_class"]) if edge.get("receiver_class") else None,
                  "file": file, "tier": tier, "revision": revision,
                  "candidates": json.dumps(edge.get("candidates", []))} for edge in edges])

    def copy_file(self, file: str, source: str, tier: str, revision: int) -> None:
        """One file's facts in `source` written to `tier` as they are, in one transaction: a buffer whose text is the
        file just saved has the saved facts (B3), since both were resolved from that text against the same disk."""
        with self.db:
            for table in ("symbols", "edges", "files", "shapes", "reaches", "flows", "edge_evidence"):
                columns = [row[1] for row in self.db.execute(f"PRAGMA table_info({table})")]
                picked = ["?" if c in ("tier", "revision") else c for c in columns]
                params = [tier if c == "tier" else revision for c in columns if c in ("tier", "revision")]
                self.db.execute(f"DELETE FROM {table} WHERE file = ? AND tier = ?", (file, tier))
                self.db.execute(f"INSERT INTO {table} ({', '.join(columns)}) SELECT {', '.join(picked)} FROM {table}"
                                f" WHERE file = ? AND tier = ?", (*params, file, source))

    def remove_file(self, file: str, tier: str) -> None:
        with self.db:
            # a model's verdicts are kept through a re-read (each is shown only while every text it was shown is
            # unchanged, model_audit.verdicts), and go with the file
            for table in ("symbols", "edges", "files", "shapes", "reaches", "flows", "edge_evidence", "model_evidence"):
                self.db.execute(f"DELETE FROM {table} WHERE file = ? AND tier = ?", (file, tier))
            if tier == "working":
                self.db.execute("DELETE FROM buffers WHERE file = ?", (file,))

    def replace_evidence(self, file: str, tier: str, revision: Optional[int], by_engine: dict) -> None:
        """Each engine's answers at one file's call sites in one tier (edge_evidence.py), replacing that engine's."""
        from contextcloud.edge_evidence import write_rows
        write_rows(self.db, file, tier, revision, by_engine)

    def copy_evidence(self, file: str, source: str, tier: str) -> None:
        """One file's evidence in `source` written to `tier` as it is (a buffer whose facts were copied, `copy_file`)."""
        with self.db:
            columns = [row[1] for row in self.db.execute("PRAGMA table_info(edge_evidence)")]
            picked = ["?" if c == "tier" else c for c in columns]
            self.db.execute("DELETE FROM edge_evidence WHERE file = ? AND tier = ?", (file, tier))
            self.db.execute(f"INSERT INTO edge_evidence ({', '.join(columns)}) SELECT {', '.join(picked)} FROM edge_evidence"
                            f" WHERE file = ? AND tier = ?", (tier, file, source))

    # -- the environment the edges were read against (D3 O2)
    def meta(self) -> dict:
        return dict(self.db.execute("SELECT key, value FROM meta"))

    def set_meta(self, **values: str) -> None:
        with self.db:
            self.db.executemany("INSERT OR REPLACE INTO meta VALUES (?, ?)", list(values.items()))

    def record_environment(self, environment, hashed: Iterable[str]) -> None:
        """The environment as observed now: every distribution, with its source hash for those in `hashed` (canonical
        names: the ones an edge reaches), the search path it was read from, the Python version and the plugins' hash."""
        hashed = set(hashed)
        with self.db:
            self.db.execute("DELETE FROM environment")
            self.db.executemany("INSERT INTO environment VALUES (?, ?, ?, ?, ?, ?, ?)", [
                (d.key, d.name, d.version, d.source_hash() if d.key in hashed else None, d.location, json.dumps(d.tops),
                 int(d.typed)) for d in environment.dists.values()])
            self.db.executemany("INSERT OR REPLACE INTO meta VALUES (?, ?)", [
                ("environment", json.dumps(environment.describe())), ("python_version", environment.python_version),
                ("plugins", environment.plugins_fingerprint())])

    def reached_dists(self) -> set:
        """The canonical names of the distributions any edge was read against."""
        from contextcloud.external import canonical
        return {canonical(row[0]) for row in self.db.execute("SELECT DISTINCT dist FROM edges WHERE outside = 'package'")}

    def flow_records(self, file: str, tier: str) -> List[dict]:
        """A file's `flows` as the records the indexer writes, to keep them through a stage that does not resolve."""
        return [{"kind": "flows", "line": line, "col": col, "binding": holder_kind, "subject": holder, "name": source_kind,
                 "target": source} for line, col, holder_kind, holder, source_kind, source in self.db.execute(
                    "SELECT line, col, holder_kind, holder, source_kind, source FROM flows WHERE file = ? AND tier = ?",
                    (file, tier))]

    def set_buffer(self, file: str, revision: int, text: str) -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO buffers VALUES (?, ?, ?)", (file, revision, text))

    def buffers(self) -> dict:
        """Every unsaved buffer's text, by file."""
        return dict(self.db.execute("SELECT file, text FROM buffers"))

    def files(self, tier: str) -> List[str]:
        return [row[0] for row in self.db.execute("SELECT file FROM files WHERE tier = ? ORDER BY file", (tier,))]

    def module_of(self, file: str, tier: str) -> Optional[str]:
        row = self.db.execute("SELECT module FROM files WHERE file = ? AND tier = ?", (file, tier)).fetchone()
        return row[0] if row else None

    def shapes(self, files: List[str], tier: str) -> dict:
        if not files:
            return {}
        marks = ",".join("?" * len(files))
        return dict(self.db.execute(f"SELECT file, shape FROM shapes WHERE tier = ? AND file IN ({marks})", (tier, *files)))

    def symbols_of(self, files: List[str], tier: str) -> set:
        if not files:
            return set()
        marks = ",".join("?" * len(files))
        return {row[0] for row in self.db.execute(
            f"SELECT symbol FROM symbols WHERE tier = ? AND file IN ({marks})", (tier, *files))}

    def dependents(self, modules: List[str], added_names: set, tier: str, exclude: List[str]) -> List[str]:
        """Files whose facts may change when these modules change: any file with an edge into one of
        them (an import, a call, a read; its resolution or the inference through it may change), any file
        that reached one of them while it was indexed (Jedi read it to infer a value, two imports away), and
        any file with an unresolved edge whose name ends in a name the change newly defines (the new
        definition may resolve it). Until October 2026 every file with any unresolved edge was a
        dependent, which on real code is nearly every file: one save re-indexed 63 of 71."""
        found = set()
        if modules:
            marks = ",".join("?" * len(modules))
            found |= {row[0] for row in self.db.execute(
                f"SELECT DISTINCT file FROM edges WHERE tier = ? AND (target_module IN ({marks})"
                f" OR raw_module IN ({marks}))", (tier, *modules, *modules))}
            found |= {row[0] for row in self.db.execute(
                f"SELECT DISTINCT file FROM reaches WHERE tier = ? AND module IN ({marks})", (tier, *modules))}
        if added_names:
            for file, name in self.db.execute(
                    "SELECT DISTINCT file, name FROM edges WHERE tier = ? AND resolution <> 'semantic' AND name IS NOT NULL",
                    (tier,)):
                if name.rsplit(".", 1)[-1] in added_names:
                    found.add(file)
        return sorted(found - set(exclude))


OVERLOAD = ("typing.overload", "typing_extensions.overload")
PROTOCOL = ("typing.Protocol", "typing_extensions.Protocol")


def certify(db: sqlite3.Connection, tier: str) -> dict:
    """Certify one tier: the rules of `certify_full`, applied again only where a change can move their answer
    (contextcloud/incremental.py keeps, per connection and tier, the tables the rules read and what each call's answer
    read), with the answers and counts `certify_full` gives. The first certification of a connection, and any after a
    change the incremental path does not follow (the environment, the set of modules, a star import ...), is a full
    one."""
    from contextcloud import incremental
    if os.environ.get(FULL_ENV) == "full":
        incremental.mark_full(db, tier)
        return certify_full(db, tier)
    return incremental.certify(db, tier)


def changed_by_certification(db: sqlite3.Connection, tiers: Iterable[str]) -> Dict[str, Optional[Set[str]]]:
    """For the edit log: per tier, the files whose edges the certifications since the last call wrote, None when a full
    certification wrote every file's (incremental.take_changed)."""
    from contextcloud import incremental
    return {tier: incremental.take_changed(db, tier) for tier in tiers}


# `CONTEXTCLOUD_CERTIFY=full` certifies every tier from scratch every time, as before incremental certification: a
# reference baseline and a way out if the incremental path is ever in doubt.
FULL_ENV = "CONTEXTCLOUD_CERTIFY"


def certify_full(db: sqlite3.Connection, tier: str) -> dict:
    """Rules over the whole repository that Jedi, resolving one site at a time, cannot see. Each rule
    turns a definite call into an unknown (or, for `declared`, a heuristic) one and says why; Jedi's answer is kept
    beside it.

    - **rebound**: the callee is reached through a name with more than one definition in the
      repository (rebinding at module level, a conditional definition). A `typing.overload` group is one
      definition: its `@overload` signatures and the implementation are not rebindings. An import binds a name as a
      definition does, though the contract records it as an `imports` fact (`_Names`): a name bound by a definition and
      an import, by imports of two different things, or by two star imports that both export it, is bound more than
      once, and so is a star-imported name its exporting module binds twice. The rules test the name the call reads (the
      caller's `charge`, found as Python looks it up, or `orders.charge` for `orders.charge()`), as well as the target
      Jedi followed it to: `charge = settle` then `charge()` reads `charge`, which may be patched though `settle` is not.
    - **unbound**: the callee is a name read where only star imports bind it, and Jedi followed it into a star-imported
      module that does not export it (its `__all__` leaves it out).
    - **returned**: the callee is reached through a function's return of a name (a decorator or a factory returning a
      global), and a name the value passes through on the way is bound more than once or patched.
    - **patched**: the callee is an attribute some module assigns or removes from outside (`module.f = other`,
      `Class.m = other`, or by name: `monkeypatch.setattr(module, "f", other)`,
      `monkeypatch.setattr("pkg.mod.f", other)`, `monkeypatch.delattr(module, "f")`,
      `monkeypatch.delattr("pkg.mod.f")`, `mock.patch("pkg.mod.f")`, `mock.patch.object(Class, "m")`,
      `mock.patch.multiple(target, a=..., b=...)`, `setattr(module, "f", other)`,
      `delattr(module, "f")`, `globals()["f"] = other`, a write through a dotted name `pkg.mod.Class.m = other`; the syntax
      layer records each as an attribute write), so which
      function runs depends on whether that code ran. An attribute name that is not a string literal
      (`setattr(module, name, other)`, `delattr(Class, name)`, `mock.patch.object(module, name)`) follows simple
      constants, else assumes any attribute: when the name is provably one constant (a variable assigned a single
      string literal and bound nowhere else in its scope) the write is of that attribute; otherwise it may be of any
      attribute of that module or class, and every call into that module's or class's attributes is unknown, with
      the line of the write in its reason. A computed name through an instance (`setattr(self, key, value)`), and a
      dotted path that is not a string literal (`mock.patch(target)`), are not followed. An attribute assigned
      through an instance counts for calls through instances of that class (`obj.handler = refund` beside
      `self.handler = charge` in `__init__`): when the receiver holds a repository class whose attribute is assigned
      through an instance more than once, or once beside the class's own definition of it, the call is unknown.
      A workspace assignment to an installed package's or the standard library's attribute counts too: the
      rule ran over the code that does it.
    - **overridable**: the callee is a method reached through a parameter, and a class the object may be runs another
      definition of it, so the runtime class decides; the overridden method may be a package's (`class
      Mine(requests.Session)` overriding `send`). What a class binds itself counts as an override, not only its `def`s:
      a class-level name (`use = soft_use`) and an attribute written through the class (`Mallet.use = soft_use`).
      Through the first parameter of a method of C (`self`, `cls`) the object is an instance of C or of a class below C,
      so only the first definitions in the method resolution orders of C and of the classes below it count (an
      override in C or below, or in a class multiple inheritance places before the definition, as a mixin); an
      override beside C does not. Through any other parameter the classes below the target's class count, asked over
      the same orders. `super()` (or `super(C, self)`) in C reads the same orders after C. A call on an object of one
      known class (`Wrench().use()`) runs the first definition in that class's order. The narrowing falls back to the
      question over the target's class when the method may run with an object of another class (read through a class
      by name, `Square.report(circle)`; decorated by a decorator of the repository that does not hand it back or a
      wrapper calling it with the same arguments; `__class__` assigned to an object of its class), and then any class of
      the repository that binds the name counts, not only one below the target's: `Account.go(AccountOther())` runs
      `AccountOther.apply` for `self.apply()` in `go` though `AccountOther` is no subclass of `Account`. A base is read as the
      repository binds its names, and a class whose base is an expression (`make_base()`), a variable or a name bound to
      something that is not a class may be below any class (contextcloud/overrides.py). Calling a
      method's first parameter itself (`return cls()` in a classmethod) constructs the class the method was called on,
      which is uncertain the same way when the class has a subclass in the repository.
    - **parameter**: the callee is a parameter called by its name (`def make(fn=charge): return fn()`), which is
      whatever its callers pass; Jedi answers from the default or the annotation, and a caller can pass another.
    - **descriptor**: Jedi resolved the call to the descriptor machinery of `classmethod`,
      `staticmethod` or `property` (`builtins.classmethod.__get__`), the wrapper rather than the
      function it wraps.
    - **loaded**: the callee is reached through a value that may be code loaded by name when the program runs
      (`importlib.import_module`, `__import__`, `importlib.util.module_from_spec`, an entry point's `.load()`,
      `pkgutil.resolve_name`, `sys.modules`, `getattr` on such a value, a registry filled from one), however many hops
      the value passes through on the way: a property, an attribute or a variable assigned from it, a function's return.
      `config.validate_fn(proj)`, where `validate_fn` is a property returning `self.plugin.validate` and `plugin` is
      `BrowserGate()` or `import_module(name)`, is not `BrowserGate.validate`: the module loaded may define its own. Jedi
      types only the branch it can read, so it answers with one candidate; the rule reads where the value came from
      (loaded.py records each file's holders and their sources, and the fixed point here joins them across the
      repository). A call to the loading function itself (`load_gate(name)`) stays certain; what is called on its result
      is not. The flows followed are listed in loaded.py, and what is not followed there (a lambda, an operator, a
      parameter's caller) leaves a call as certain as it was without the rule.
    - **protocol**: the callee is a method of a `typing.Protocol` class (the workspace's, or one a package
      declares), which says what an object offers, not which class it is.
    - **interface**: the callee is a method of an abstract interface class of `typing`, `collections.abc` or `io`
      (`typing.IO.write`, `typing.MutableMapping.update`), which Jedi names from typeshed's declarations when the
      receiver is a builtin or an open file; what runs is the object's own class's method (`dict.update`,
      `TextIOWrapper.write`), so the call is heuristic with Jedi's answer as its candidate.
    - **declared**: the callee is outside the workspace and the receiver's declared type is one of several
      classes (a Union, an Optional): which class it is depends on the run, so the call is heuristic.
    - **shadowed**: any edge Jedi resolved outside the workspace (the standard library, an installed package) into a
      module whose top-level name a workspace module also has, `queue.Queue()` beside a workspace `queue.py`. Jedi
      searches the workspace after the environment's path; Python, running a program from the root, searches the
      program's folder first and imports the workspace's module, so the edge is unknown, naming the file. A module the
      interpreter holds before it searches any folder (compiled in, frozen, imported while it starts) is never replaced
      and keeps its answer (`_shadowed`).
    - **stale** (D3 O2): any edge read against a version or source hash of a package, or a Python version, or a
      set of declared plugins, that the environment no longer has is unknown until its file is read again.

    No rule speaks about the inside of a package: they run over the repository only, and an edge into a
    package keeps Jedi's binding with its distribution and version (`outside`, `dist`, `dist_version`).

    The rules start from the raw answers every time, so a fix in the code lifts a downgrade on the next
    certification. A file with an unsaved buffer is certified in the working view, every other in the
    saved view. This reads the whole repository each time and keeps nothing; `certify` gives its answers incrementally."""
    view = "working" if tier == "working" else "saved"
    sym_view = "working_symbols" if view == "working" else "(SELECT * FROM symbols WHERE tier = 'saved')"
    edge_view = "working_edges" if view == "working" else "(SELECT * FROM edges WHERE tier = 'saved')"
    with db:
        db.execute(RESET + " WHERE tier = ?", (tier,))
        overloads = dict(db.execute(
            f"SELECT subject, count(*) FROM {edge_view} WHERE kind = 'decorated_by' AND target IN (?, ?) GROUP BY subject",
            OVERLOAD))
        multiply_defined = {symbol for symbol, count in db.execute(
            f"SELECT symbol, count(*) FROM {sym_view} GROUP BY symbol HAVING count(*) > 1")
            if count - overloads.get(symbol, 0) > 1}
        modules = {row[0] for row in db.execute(
            f"SELECT module FROM files WHERE tier = 'saved' UNION SELECT module FROM files WHERE tier = ?", (view,))}
        classes = {row[0] for row in db.execute(f"SELECT symbol FROM {sym_view} WHERE symbol_kind = 'class'")}
        outside_tops = {"builtins"} | stdlib_modules(db)
        for (tops,) in db.execute("SELECT tops FROM environment"):
            outside_tops |= set(json.loads(tops))
        patched: dict = {}
        patched_any: dict = {}       # a module or class any of whose attributes a computed name may assign
        instance_writes: dict = {}   # (class, attribute) -> the sites assigning it through an instance of the class
        for binding, name, wfile, wline, held in db.execute(
                f"SELECT binding, name, file, line, CASE WHEN resolution = 'semantic' THEN target END FROM {edge_view}"
                " WHERE kind = 'writes_attribute' AND binding IS NOT NULL"):
            _write_into(binding, name, f"{wfile}:{wline}", held, classes, modules, outside_tops, patched, patched_any,
                        instance_writes)
        parents = {}
        protocols = set()
        for child, parent in db.execute(
                f"SELECT subject, target FROM {edge_view} WHERE kind = 'inherits' AND resolution = 'semantic'"):
            parents.setdefault(child, set()).add(parent)
            if parent in PROTOCOL:
                protocols.add(child)
        protocols |= {row[0] for row in db.execute("SELECT DISTINCT symbol FROM interface WHERE protocol = 1")}
        methods = {row[0] for row in db.execute(f"SELECT symbol FROM {sym_view} WHERE symbol_kind = 'method'")}
        # parameter: a function's parameters, and the first of a method that is not a staticmethod (`self`, `cls`)
        parameters, first_parameter = set(), {}
        for symbol, _line, _col in sorted(db.execute(
                f"SELECT symbol, line, col FROM {sym_view} WHERE symbol_kind = 'parameter'"), key=lambda r: (r[1], r[2])):
            parameters.add(symbol)
            first_parameter.setdefault(_owner(symbol), symbol)
        static = {row[0] for row in db.execute(
            f"SELECT subject FROM {edge_view} WHERE kind = 'decorated_by' AND target = 'builtins.staticmethod'")}

        children: dict = {}
        for child, ps in parents.items():
            for parent in ps:
                children.setdefault(parent, set()).add(child)

        # A method `cls.m` overrides `ancestor.m` for every ancestor, the workspace's or a package's: a call Jedi resolved
        # to the ancestor's method through a parameter may run the subclass's. What a class binds itself counts, not only
        # its methods: a class-level name (`use = soft_use`) and an attribute written through the class (`Mallet.use =
        # soft_use`) override an inherited method as a `def` does.
        overridden: dict = {}
        own_methods: dict = {}
        for (symbol,) in db.execute(f"SELECT DISTINCT symbol FROM {sym_view} WHERE symbol_kind <> 'parameter'"):
            owner, _, short = symbol.rpartition(".")
            if owner in classes:
                own_methods.setdefault(owner, set()).add(short)
        for written in patched:
            owner, _, short = written.rpartition(".")
            if owner in classes:
                own_methods.setdefault(owner, set()).add(short)
        for cls in classes:
            for ancestor in _ancestors(parents, cls):
                for short in own_methods.get(cls, ()):
                    overridden.setdefault(f"{ancestor}.{short}", []).append(f"{cls}.{short}")

        # loaded: the holders whose value may be code chosen by name at run time, and the calls whose callee reads one.
        from contextcloud import loaded
        flow_view = "working_flows" if view == "working" else "(SELECT * FROM flows WHERE tier = 'saved')"
        cached = {row[0] for row in db.execute(
            f"SELECT subject FROM {edge_view} WHERE kind = 'decorated_by' AND target IN (?, ?)", loaded.PROPERTY_DECORATORS)}
        marked = loaded.tainted(db.execute(f"SELECT holder_kind, holder, source_kind, source FROM {flow_view}"
                                           f" WHERE holder_kind NOT IN ('import', 'star', 'exports')"), cached)
        names = _Names(db, sym_view, edge_view, flow_view, modules, classes, overloads)
        module_of = dict(db.execute(f"SELECT file, module FROM files WHERE tier = 'saved'"))
        module_of.update(db.execute(f"SELECT file, module FROM files WHERE tier = ?", (view,)))
        callee_rows = db.execute(
            f"SELECT file, line, col, source_kind, source FROM {flow_view} WHERE holder_kind = 'callee'").fetchall()
        loaded_sites = loaded.loaded_callees(callee_rows, marked, cached)
        overrides = _overrides(db, view, edge_view, classes, methods, own_methods, patched_any, names, module_of, modules,
                               first_parameter)

        returns = dict(db.execute("SELECT symbol, returns FROM interface WHERE returns IS NOT NULL"))
        symbol_names = {row[0] for row in db.execute(f"SELECT DISTINCT symbol FROM {sym_view}")}
        return_flows: dict = {}
        value_flows: dict = {}
        for holder_kind, holder, source_kind, source, ffile, fline in db.execute(
                f"SELECT holder_kind, holder, source_kind, source, file, line FROM {flow_view}"
                " WHERE holder_kind IN ('return', 'value') AND holder IS NOT NULL"):
            (return_flows if holder_kind == "return" else value_flows).setdefault(holder, []).append(
                (source_kind, source, ffile, fline))
        callee_flows: dict = {}
        for ffile, fline, fcol, source_kind, source in callee_rows:
            callee_flows.setdefault((ffile, fline, fcol), []).append((source_kind, source))

        rows = db.execute(CALL_ROWS + " WHERE tier = ? AND kind = 'calls' AND raw_resolution = 'semantic'",
                          (tier,)).fetchall()
        call_sites = {(r[6], r[7], r[8]) for r in rows}
        decorated: dict = {}
        for subject, deco, dfile, dline, dcol in db.execute(
                f"SELECT subject, raw_target, file, line, col FROM {edge_view}"
                " WHERE kind = 'decorated_by' AND raw_resolution = 'semantic'"):
            if _decorates(deco):
                decorated.setdefault(subject, []).append((deco, dfile, dline, (dfile, dline, dcol) in call_sites))

        rules = _Rules(envclasses=environment_classes(db, modules),
                       multiply_defined=multiply_defined, modules=modules, classes=classes, patched=patched,
                       patched_any=patched_any, instance_writes=instance_writes, parents=parents, children=children,
                       protocols=protocols, methods=methods, parameters=parameters, first_parameter=first_parameter,
                       static=static, overridden=overridden, own_methods=own_methods, names=names, module_of=module_of,
                       loaded_sites=loaded_sites, overrides=overrides, returns=returns, symbol_names=symbol_names,
                       return_flows=return_flows, value_flows=value_flows, callee_flows=callee_flows,
                       decorated=decorated, cached=cached)
        changes = dict.fromkeys(RULES, 0)
        heuristic: list = []     # (candidates, note, rowid) of the calls made heuristic
        unknown: list = []       # (note, rowid) of the calls made unknown
        offered: list = []       # (candidates, rowid) of the unknown calls that offer one
        for row in rows:
            found = rules.judge(row)
            if found is None:
                continue
            changes[found[1]] += 1
            if found[0] == "heuristic":
                heuristic.append((found[2], found[3], row[0]))
            else:
                unknown.append((found[2], row[0]))
                if len(found) > 3:
                    offered.append((found[3], row[0]))
        # The downgrades are written together, not one statement per edge; the
        # loop reads no edge and downgrades each edge once, so the rows written are the same.
        db.executemany(HEURISTIC, heuristic)
        db.executemany(UNKNOWN, unknown)
        db.executemany(OFFERED, offered)
        changes["shadowed"] = len(_shadowed(db, tier, view, modules))
        changes["stale"] = len(_stale(db, tier))
    from contextcloud import unwrap
    unwrap.apply(db, tier)
    from contextcloud import getmodel
    getmodel.apply(db, tier)
    return changes


# Certification starts from Jedi's answers: every edge of the tier reset to its raw target, before the rules run.
RESET = ("UPDATE edges SET target = raw_target, resolution = raw_resolution,"
         " note = CASE WHEN via = 'entry_point' THEN via_binding END,"
         " target_module = COALESCE(target_module, raw_module)")
OFFERED = "UPDATE edges SET candidates = ? WHERE rowid = ?"
HEURISTIC = "UPDATE edges SET target = NULL, resolution = 'heuristic', candidates = ?, note = ? WHERE rowid = ?"
UNKNOWN = "UPDATE edges SET target = NULL, target_module = NULL, resolution = 'unknown', note = ? WHERE rowid = ?"
# The calls the rules judge, each as `_Rules.judge` reads it.
CALL_ROWS = ("SELECT rowid, raw_target, via, via_binding, receiver_types, receiver_from, file, line, col, name, subject, outside,"
             " receiver_class, binding FROM edges")
RULES = ("rebound", "patched", "unbound", "returned", "overridable", "parameter", "descriptor", "loaded", "protocol",
         "interface", "compiled", "synthetic", "declared", "shadowed", "stale")
# interface: the modules whose classes describe what an object offers, as a Protocol does, and whose methods Jedi names
# from typeshed's declarations when the receiver is a builtin or an open file (`typing.MutableMapping.update` for a dict's
# `update`, `typing.IO.write` for what `open()` returns), while the concrete class's own method runs.
_FIRST_ATTRIBUTE = re.compile(r"([A-Za-z_]\w*)\.([A-Za-z_]\w*)")
_PLAIN_RECEIVER = re.compile(r"[A-Za-z_]\w*\.[A-Za-z_]\w*")
_CALLED = re.compile(r"[A-Za-z_][\w.]*\(")


def _made_receiver(callee: str) -> bool:
    """Whether the callee text is a method read from the result of one call, `logging.Handler(...).close`: a dotted name,
    its arguments in balanced parentheses, then one attribute."""
    start = _CALLED.match(callee)
    if not start:
        return False
    depth = 0
    for at in range(start.end() - 1, len(callee)):
        depth += (callee[at] == "(") - (callee[at] == ")")
        if depth == 0:
            return re.fullmatch(r"\.[A-Za-z_]\w*", callee[at + 1:]) is not None
    return False
INTERFACE_MODULES = ("typing", "typing_extensions", "_collections_abc", "collections.abc", "_typeshed")
INTERFACE_CLASSES = ("io.IOBase", "io.RawIOBase", "io.BufferedIOBase", "io.TextIOBase", "io._IOBase", "io._RawIOBase",
                     "io._BufferedIOBase", "io._TextIOBase")


def _compiled(target: Optional[str]) -> bool:
    """Whether a target is named `builtins.X...` for an X that is not in `builtins`: Jedi's name for a class of a compiled
    module (`datetime`'s C classes, `_lru_cache_wrapper`), which no running interpreter holds under that name."""
    parts = (target or "").split(".")
    return len(parts) >= 2 and parts[0] == "builtins" and not hasattr(builtins, parts[1])


def _interface(target: Optional[str]) -> Optional[str]:
    """The abstract interface class a target is a method of, if it is one (`typing.IO.write` -> `typing.IO`)."""
    if not target or target.count(".") < 2:
        return None
    owner = target.rsplit(".", 1)[0]
    module, _, cls = owner.rpartition(".")
    if owner in INTERFACE_CLASSES or (module in INTERFACE_MODULES and cls[:1].isupper()):
        return owner
    return None
DESCRIPTORS = ("builtins.classmethod.", "builtins.staticmethod.", "builtins.property.")
# Classes defined only in a stub inside Jedi's folder, whatever the edge's placement says: `unwrap` rewrites the placement
# of a call it makes certain, and a certification of that call again must not take Jedi's stub for a definition.
STUB_ONLY_CLASSES = ("django.db.models.query._BaseQuerySet",)


def _write_into(binding, name, site, held, classes, modules, outside_tops, patched, patched_any, instance_writes) -> None:
    """One attribute write, into the tables `patched` reads: through an instance of a repository class (`self.handler =
    charge`), or from outside a module or class (`module.f = other`, a computed name: any attribute)."""
    if held in classes and binding not in modules and binding not in classes and name != ANY_ATTRIBUTE:
        instance_writes.setdefault((held, name), set()).add(site)
    if binding in modules or binding in classes or _owner(binding) in modules or (
            binding.split(".", 1)[0] in outside_tops and binding.split(".", 1)[0] not in modules):
        if name == ANY_ATTRIBUTE:
            patched_any.setdefault(binding, []).append(site)
        else:
            patched.setdefault(f"{binding}.{name}", []).append(site)


def _decorates(deco: Optional[str]) -> bool:
    """Whether a decorator is one `returned` follows: not an overload signature, nor the descriptor machinery."""
    from contextcloud import loaded
    return bool(deco) and deco not in OVERLOAD and deco not in (
        "builtins.staticmethod", "builtins.classmethod", *loaded.PROPERTY_DECORATORS)


def _ancestors(parents, cls, seen=None):
    seen = seen or set()
    for parent in parents.get(cls, ()):
        if parent not in seen:
            seen.add(parent)
            _ancestors(parents, parent, seen)
    return seen


def _descendants(children, cls, seen=None):
    seen = seen if seen is not None else set()
    for child in children.get(cls, ()):
        if child not in seen:
            seen.add(child)
            _descendants(children, child, seen)
    return seen


class _Rules:
    """The rules applied to one call, over the tables certification reads from the whole repository (`certify`'s
    docstring says what each rule is). The full certification and the incremental one (contextcloud/incremental.py) build
    the same tables and judge each call here, so a rule is written once."""

    def __init__(self, **tables) -> None:
        self.__dict__.update(tables)

    def ancestors(self, cls):
        return _ancestors(self.parents, cls)

    def descendants(self, cls):
        return _descendants(self.children, cls)

    def through_parameter(self, target, via_binding):
        """parameter: a call through a parameter (`def make(fn=charge): return fn()`) calls whatever the caller passed;
        Jedi answers from the default or the annotation, which a caller can replace. The first parameter of a method
        (`cls()` in a classmethod) is the class or instance the method was called on: certain unless a subclass in
        the repository may be it (overridable)."""
        function = _owner(via_binding)
        name = via_binding.rsplit(".", 1)[-1]
        if function.endswith(".<lambda>"):
            return "parameter", f"; {name} is a parameter of a lambda in {_owner(function)}, which is whatever its callers pass"
        if function not in self.methods or self.first_parameter.get(function) != via_binding or function in self.static:
            return "parameter", f"; {name} is a parameter of {function}, which is whatever its callers pass"
        below = self.descendants(target) if target in self.classes else set()
        if below:
            return "overridable", (f"; called through {name} in {function}, which may be a subclass: "
                                   + ", ".join(sorted(below)))
        if target in self.overridden:
            return "overridable", "; overridden by " + ", ".join(sorted(self.overridden[target]))
        return None

    def through_receiver(self, target, via_binding):
        """overridable, for a call through a parameter: through the first parameter of a method of C (`self`, `cls`),
        the definitions in the MROs of C and the classes below it (overrides.py); through any other, those of the
        target's class and the classes below it."""
        overridden, overrides = self.overridden, self.overrides
        if not via_binding:
            return ("overridable", "; overridden by " + ", ".join(sorted(overridden[target]))) if (
                target in overridden) else None
        function = _owner(via_binding)
        name = via_binding.rsplit(".", 1)[-1]
        escaped = None
        if (function in self.methods and self.first_parameter.get(function) == via_binding and function not in self.static
                and via_binding not in self.multiply_defined):
            narrowed, why = overrides.through_self(function, target)
            if narrowed:
                return ("overridable", f"; called through {name} in {function}, and {why}") if why else None
            # the method may run with an object of any class (read through a class by name, decorated ...): a class of
            # the repository that is no subclass of the target's and binds the name may be that object
            escaped = overrides.through_escaped(function, target)
        if target in overridden:
            return "overridable", "; overridden by " + ", ".join(sorted(overridden[target]))
        why = overrides.through_any(target)
        if why:
            return "overridable", f"; reached through {name} in {function}, and {why}"
        return ("overridable", f"; called through {name} in {function}, and {escaped}") if escaped else None

    def through_object(self, via, via_binding, receiver_types, caller, cfile, target):
        """A call on an object of one known class (`Wrench().use()`, `tool.use()` where `tool = Wrench()`) runs the first
        definition in that class's MRO, which is not Jedi's when the class or one before the definition binds the name
        itself in a way Jedi does not read (`Wrench.use = soft_use`)."""
        names = self.names
        if via == "receiver_call" and via_binding:
            maker = names.read(self.module_of.get(cfile), caller, via_binding)
            found = names.identities(_owner(maker), via_binding) if maker else set()
            held = next(iter(found))[1] if len(found) == 1 and next(iter(found))[0] == "def" else None
        else:
            kinds = json.loads(receiver_types) if receiver_types else []
            held = kinds[0] if len(kinds) == 1 else None
        owner, _, short = target.rpartition(".")
        if held not in self.classes or held == owner:
            return None
        ran = self.overrides.runs(held, short, owner, None, held)
        if ran == owner:
            return None
        if f"{ran}.{short}" in self.patched:
            return "patched", f"; the object is a {held}, whose {short} is assigned at " + ", ".join(
                sorted(self.patched[f"{ran}.{short}"]))
        if ran == UNSURE:
            return "overridable", f"; the object is a {held}, and which {short} it runs cannot be read from the repository"
        return "overridable", f"; the object is a {held}, which runs {ran}.{short}"

    def through_class_attribute(self, caller, callee, cfile, cline, ccol):
        """overridable, for a call whose callee is read through a class attribute of the first parameter (`self.maker()`,
        `self.pathmodule.exists()`, `cls.widget.render()`, or `P = self.cls` and then `P()`) that a class below binds
        differently: Jedi followed the attribute to one class's value (a class, a function, a module), and the object's
        class decides which one the call reaches. Methods are `overridable`'s own question; this one is the attributes
        that hold what is called."""
        first = self.first_parameter.get(caller)
        if not first or not callee or caller not in self.methods or caller in self.static:
            return None
        names = []
        match = _FIRST_ATTRIBUTE.match(callee)
        if match and match.group(1) == first.rsplit(".", 1)[-1]:
            names.append(match.group(2))
        names += self._attributes_read(caller, cfile, cline, ccol)
        for name in names:
            plain = {c for c in self.overrides.binders(name) if f"{c}.{name}" not in self.methods}
            why = self.overrides.rebound(caller, name, plain)
            if why:
                return "overridable", f"; {name} is a class attribute read through {first.rsplit('.', 1)[-1]}, and {why}"
        return None

    def _attributes_read(self, caller, cfile, cline, ccol, limit: int = 40):
        """The class attributes of the caller's class (or a class related to it) that the callee's value is read from,
        through the names it is assigned to (`P = self.cls`, then `P(...)`): the flows' holders of the form
        `Class.attribute`, found from the callee's value through at most `limit` holders."""
        cls = _owner(caller)
        if cls not in self.classes:
            return []
        related = None
        todo = [src for kind, src in self.callee_flows.get((cfile, cline, ccol), ()) if kind == "value"]
        seen, found = set(), []
        while todo and len(seen) < limit:
            holder = todo.pop()
            if holder in seen:
                continue
            seen.add(holder)
            owner, _, name = holder.rpartition(".")
            if owner in self.classes and holder not in self.methods:
                if related is None:
                    related = {cls} | self.overrides.ancestors(cls) | self.overrides.descendants(cls)
                if owner in related:
                    found.append(name)
            todo += [src for kind, src, _f, _l in self.value_flows.get(holder, ()) if kind == "value"]
        return found

    def exact_classes(self, via, via_binding, callee, cfile, cline, ccol, environment: bool = False) -> Optional[set]:
        """The repository classes the receiver of `x.m()` or `f(...).m()` is made from, when the program shows it: `x`
        a name whose every value is a construction of a class (`x = Wrench()`, through other names and through functions
        that return only constructions), or the call `Wrench(...).m()`. None when anything else can be the receiver: a
        parameter, an attribute of an object (`self.tool`, which any code with the object may assign), an element, a
        value the flows do not follow, or a declared type (`def make() -> Tool`, an annotation, a default). With
        `environment`, a class of the environment (`logging.StreamHandler()`) is a construction too."""
        env = self.envclasses if environment else None
        if via == "receiver_call":
            if not via_binding or not callee or not callee.startswith(via_binding + "("):
                return None
        elif via is not None or not callee or not (
                _PLAIN_RECEIVER.fullmatch(callee) or (env is not None and _made_receiver(callee))):
            return None
        sources = [(kind, source) for kind, source in self.callee_flows.get((cfile, cline, ccol), ()) if kind != "access"]
        found: set = set()
        seen: set = set()

        def walk(kind: str, symbol: str) -> bool:
            if symbol in self.classes or (env is not None and env.knows(symbol)):
                found.add(symbol)
                return True
            if kind not in ("value", "return") or (kind, symbol) in seen:
                return kind in ("value", "return") and (kind, symbol) in seen
            seen.add((kind, symbol))
            flows = (self.return_flows if kind == "return" else self.value_flows).get(symbol)
            if not flows:
                return False
            return all(env is not None and noise(sk, src) or sk in ("value", "return") and walk(sk, src)
                       for sk, src, _f, _l in flows)

        def noise(kind: str, symbol: str) -> bool:
            """What reading `logging.Handler()` adds besides the class: the module read (`logging`) and the name it was
            imported as in the scope (`app.build.logging`, bound by an import alone), which hold no value of their own."""
            if kind == "items":
                return True
            if kind != "value":
                return False
            if "." not in symbol:
                return symbol in env.origins or symbol in self.modules
            scope, _, name = symbol.rpartition(".")
            read = self.names.read(self.module_of.get(cfile), scope, name)
            ids = self.names.identities(_owner(read), name) if read else set()
            return bool(ids) and all(i[0] in ("import", "module") for i in ids)

        if env is not None:
            sources = [(k, s) for k, s in sources if not noise(k, s)]
        return found if sources and all(walk(k, s) for k, s in sources) and found else None

    def through_declared(self, target, via, via_binding, callee, cfile, cline, ccol):
        """overridable, for a call on an object whose class the program does not show: Jedi names the class from a
        declaration (an attribute's default, an annotation, a declared or stub return type, a list's element) and the
        object may be an instance of a class below it that overrides the method. Not asked when the receiver is shown to
        be made from classes that all run the target (`exact_classes`), as `b = Base(); b.step()` is. Asked of the repository's
        own classes: a builtin's or a package's subclass in the repository is below `list` or `Session`, but a literal or a
        constructor call made the receiver there, which the flows do not carry."""
        owner, _, short = target.rpartition(".")
        if not owner or not callee or "." not in callee:
            return None
        exact = self.exact_classes(via, via_binding, callee, cfile, cline, ccol)
        ran = sorted(c for c in (exact or ()) if self.overrides.runs(c, short, owner, None, c) != owner)
        if owner not in self.classes:
            # a class outside the repository: only an object shown to be made from a repository class that runs its own
            # (a `QueryDict` for `dict.__delitem__`), not a receiver whose class is declared
            if ran:
                return "overridable", f"; the object is made from {ran[0]}, which runs its own {short}, not {owner}'s"
            return None
        why = None
        if target in self.overridden:
            why = "overridden by " + ", ".join(sorted(self.overridden[target]))
        else:
            why = self.overrides.through_any(target) or self.overrides._hidden_reason(short, owner)
        if not why or (exact and not ran):
            return None
        return "overridable", f"; the receiver's class is known only from a declaration or not at all, and {why}"

    def through_environment(self, target, via, via_binding, callee, cfile, cline, ccol, receiver_class=None):
        """overridable, for a method of a class of the environment (the standard library, an installed package: envclasses.py)
        called on an object whose class may be below the method's: a class of the environment below the method's class binds
        the name (`logging.FileHandler.close` below `logging.Handler.close`), and the object may be one. Not asked when the
        object is the first parameter of a workspace method the narrowed rule covers (it is an instance of that class or of
        one below it, never of the environment's), nor when the receiver is shown to be made from classes that all run the
        target (`h = logging.Handler(); h.close()`, `exact_classes`), nor when the classes Jedi infers for the receiver are
        all the repository's, and none of them or of the repository's classes below them has a class of the environment
        among its bases that binds the name besides `owner` and its own bases (`Overrides.confined`: an `AbstractBaseUser`
        overrides `save`, a `Check` is not one). A receiver made from classes that run another
        definition is not certain either, whether it is the workspace's class or the environment's. A builtin's method is
        asked of the receivers the program makes only (`collections.OrderedDict().update`): the classes below `dict` that
        bind `update` are many, and a receiver the flows do not show is a literal far more often than a `Counter`."""
        env = self.envclasses
        owner, _, short = target.rpartition(".")
        if env is None or not owner or not callee or "." not in callee or callee.rsplit(".", 1)[-1] != short:
            return None
        if owner in self.classes or not env.knows(owner) or _interface(target):
            return None
        if via == "param":
            function = _owner(via_binding)
            if (function in self.methods and self.first_parameter.get(function) == via_binding
                    and function not in self.static and via_binding not in self.multiply_defined
                    and self.overrides.through_self(function, target)[0]):
                return None
        exact = self.exact_classes(via, via_binding, callee, cfile, cline, ccol, environment=True)
        if exact:
            ran = []
            for c in sorted(exact):
                got = env.runs(c, short, owner) if c not in self.classes else self.overrides.runs(c, short, owner, None, c)
                if got != owner:
                    ran.append((c, got))
            if not ran:
                return None
            c, got = ran[0]
            what = f"which cannot be read" if got == UNSURE else f"which runs {got}.{short}"
            return "overridable", f"; the object is made from {c}, {what}, not {owner}'s ({env.origin(owner)})"
        if owner.startswith("builtins."):
            return None
        if env.reads_through(owner, short):
            return "overridable", (f"; {owner} ({env.origin(owner)}) binds no {short} itself or in a class it inherits, so the "
                                   "definition that runs is reached another way, by __getattr__ or a stub")
        if via != "param" and receiver_class and self.overrides.confined(json.loads(receiver_class), owner, short, env):
            return None
        found = env.differs(owner, short)
        if not found:
            return None
        return "overridable", (f"; the receiver's class is known only from a declaration or not at all, and {found[1]} "
                               f"(in {env.origin(found[0])}), so an object of {owner} may run it")

    def assigned_through_instance(self, receiver_types, via, callee):
        """patched, through an instance: `obj.handler()` where `obj` holds a repository class whose attribute `handler`
        is assigned through an instance (`self.handler = charge` in `__init__`, `obj.handler = refund` elsewhere) more
        than once, or once beside the class's own definition of it. Jedi follows the assignments it reads in the
        class's methods; which one the object holds when called depends on what ran. A receiver that is a parameter
        may hold a subclass, whose assignments count too."""
        held = json.loads(receiver_types) if receiver_types else []
        if len(held) != 1 or held[0] not in self.classes or not callee or "." not in callee:
            return None
        cls, attribute = held[0], callee.rsplit(".", 1)[-1]
        above = {cls} | self.ancestors(cls)
        related = above | (self.descendants(cls) if via == "param" else set())
        instance_writes = self.instance_writes
        sites = sorted(set().union(*(instance_writes.get((c, attribute), set()) for c in related)))
        own = sorted(f"{c}.{attribute}" for c in above if f"{c}.{attribute}" in self.symbol_names)
        if not sites or len(sites) + len(own) < 2:
            return None
        return (f"; {cls}'s attribute {attribute} is assigned through an instance at " + ", ".join(sites)
                + (f" and defined as {own[0]}" if own else ""))

    def name_in_return(self, source: str, rfile: str, rline: int, func: str) -> Optional[str]:
        names, modules, multiply_defined = self.names, self.modules, self.multiply_defined
        patched, patched_any = self.patched, self.patched_any
        rmod = self.module_of.get(rfile)
        owner = _owner(source)
        bound = (names.read(rmod, owner, source.rsplit(".", 1)[-1])
                 if rmod and source.startswith(rmod + ".") and owner not in self.classes else
                 source if owner in modules else None)
        if bound:
            found = names.identities(_owner(bound), bound.rsplit(".", 1)[-1])
            if len(found) > 1:
                return (f"; returned through {func} at {rfile}:{rline}, which reads {bound}, bound more than once: "
                        + _Names.describe(found))
        if (bound and bound in multiply_defined) or source in multiply_defined:
            bad = bound if bound in multiply_defined else source
            return f"; returned through {func} at {rfile}:{rline}, which reads {bad}, defined more than once"
        if owner in modules and source != bound:
            found = names.identities(owner, source.rsplit(".", 1)[-1])
            if len(found) > 1:
                return (f"; returned through {func} at {rfile}:{rline}, which reads {source}, bound more than once: "
                        + _Names.describe(found))
        for sym in ((bound, source) if bound and bound != source else (source,)):
            if sym in patched:
                return (f"; returned through {func} at {rfile}:{rline}, which reads {sym}, assigned at "
                        + ", ".join(sorted(patched[sym])))
            if _owner(sym) in patched_any:
                return (f"; returned through {func} at {rfile}:{rline}, which reads {sym}, and any attribute of "
                        f"{_owner(sym)} may be assigned at " + ", ".join(sorted(patched_any[_owner(sym)]))
                        + ", where the name is computed")
        return None

    def through_return(self, target, via_binding, read, bindings, receiver_types, callee, cfile, cline, ccol):
        """returned: the callee is reached through a function's return of a name (a decorator or a factory
        returning a global), and a name the value passes through on the way is bound more than once or patched."""
        decorated, cached, name_in_return = self.decorated, self.cached, self.name_in_return
        value_flows, return_flows = self.value_flows, self.return_flows
        starts = {s for s in (via_binding, read) if s} | {b[1] for b in bindings if b[0] == "def"}
        held = json.loads(receiver_types) if receiver_types else []
        if len(held) == 1 and held[0] in self.classes and callee and "." in callee:
            attr = callee.rsplit(".", 1)[-1]
            starts |= {f"{c}.{attr}" for c in ({held[0]} | self.ancestors(held[0]))}
        todo, seen = [], set()
        for sym in sorted(starts):
            for deco, dfile, dline, fac in decorated.get(sym, ()):
                if found := name_in_return(deco, dfile, dline, sym):
                    return found
                todo.append(("return", deco, fac))
        for sk, src in self.callee_flows.get((cfile, cline, ccol), ()):
            if sk == "return" or (sk == "access" and src in cached):
                todo.append(("return", src, False))
            elif sk in ("value", "access"):
                todo.append(("value", src, False))
        while todo:
            kind, sym, fac = todo.pop()
            if (kind, sym, fac) in seen:
                continue
            seen.add((kind, sym, fac))
            if kind == "value":
                for deco, dfile, dline, dfac in decorated.get(sym, ()):
                    if found := name_in_return(deco, dfile, dline, sym):
                        return found
                    todo.append(("return", deco, dfac))
                for sk, src, _vf, _vl in value_flows.get(sym, ()):
                    if sk == "return" or (sk == "access" and src in cached):
                        todo.append(("return", src, False))
                    elif sk in ("value", "access"):
                        todo.append(("value", src, False))
            elif kind == "return" and sym != target:
                for sk, src, rf, rl in return_flows.get(sym, ()):
                    if sk in ("value", "access"):
                        if found := name_in_return(src, rf, rl, sym):
                            return found
                        todo.append(("value_ret", src, sym))
                        for deco, dfile, dline, dfac in decorated.get(src, ()):
                            if found := name_in_return(deco, dfile, dline, src):
                                return found
                            todo.append(("return", deco, dfac))
                        if (sk == "access" and src in cached) or (fac and src != target):
                            todo.append(("return", src, False))
                    elif sk == "return" and src != target:
                        todo.append(("return", src, False))
            elif kind == "value_ret":
                for sk, src, vf, vl in value_flows.get(sym, ()):
                    if sk in ("value", "access"):
                        if found := name_in_return(src, vf, vl, fac):
                            return found
                        todo.append(("value_ret", src, fac))
                    elif sk == "return" and src != target:
                        todo.append(("return", src, False))
        return None

    def through_synthetic(self, target):
        """synthetic: Jedi's own folder defined the target (its Django plugin resolves a model manager's `create` to
        `_BaseQuerySet.create`, a class in a bundled stub that no code defines), so no program runs it. The call is
        unknown, and the workspace's class of the same name without the underscore and the `Base` (`QuerySet`), where it
        defines the method, is offered as its candidate: what runs here is the manager's generated method forwarding to it."""
        owner, _, short = target.rpartition(".")
        module, _, klass = owner.rpartition(".")
        stem = klass.lstrip("_")
        offered = [f"{module}.{name}.{short}" for name in dict.fromkeys((stem, stem.removeprefix("Base")))
                   if name and f"{module}.{name}.{short}" in self.symbol_names]
        note = (f"synthetic: raw {target}; {owner} is defined only in a stub inside Jedi's own folder (its plugin's), which no "
                "program runs" + (f"; the workspace's {offered[0]} is the nearest definition" if offered else ""))
        return ("unknown", "synthetic", note, json.dumps(offered))

    def judge(self, row) -> Optional[tuple]:
        """One call's certification: None when it stays as Jedi answered, ("unknown", rule, note) or ("heuristic", rule,
        candidates, note). `row` is a `CALL_ROWS` row."""
        _rowid, target, via, via_binding, receiver_types, receiver_from, cfile, cline, ccol, callee, caller = row[:11]
        placed = row[11] if len(row) > 11 else None
        receiver_class = row[12] if len(row) > 12 else None
        variable = row[13] if len(row) > 13 else None
        if (placed == "synthetic" or target and target.rpartition(".")[0] in STUB_ONLY_CLASSES) and target:
            return self.through_synthetic(target)
        names, module_of, modules = self.names, self.module_of, self.modules
        multiply_defined, patched, patched_any = self.multiply_defined, self.patched, self.patched_any
        rule, detail = None, ""
        # The name the call reads, which is not always what Jedi followed it to: `charge()` reads the caller's
        # `charge` (bound by a def and by `from main import settle as charge`), `orders.charge()` reads the module's.
        read, bindings = None, set()
        if via == "name" and callee:
            read = names.read(module_of.get(cfile), caller, callee)
        elif via == "module" and via_binding in modules and callee and "." in callee:
            read = f"{via_binding}.{callee.rsplit('.', 1)[-1]}"
        elif via == "receiver_call" and via_binding:
            # `Ledger().handler()`: which class `Ledger()` makes is as certain as the name `Ledger` is bound
            maker = names.read(module_of.get(cfile), caller, via_binding)
            if maker and len(names.identities(_owner(maker), via_binding)) > 1:
                rule = "rebound"
                detail = (f"; the receiver is made by calling {maker}, which is bound more than once: "
                          + _Names.describe(names.identities(_owner(maker), via_binding)))
        elif via is None and callee and "." in callee and callee.split(".", 1)[0].isidentifier():
            # `Ledger.go(obj)`: the receiver is the module-level name `Ledger`, as certain as that name is bound
            holder = callee.split(".", 1)[0]
            maker = names.read(module_of.get(cfile), caller, holder)
            if maker and _owner(maker) in modules and len(names.identities(_owner(maker), holder)) > 1:
                rule = "rebound"
                detail = (f"; the receiver is {maker}, which is bound more than once: "
                          + _Names.describe(names.identities(_owner(maker), holder)))
        if read:
            bindings = names.identities(_owner(read), read.rsplit(".", 1)[-1])
        if rule:
            pass                  # decided above, by the name the receiver is made from
        elif target and target.startswith(DESCRIPTORS):
            rule = "descriptor"
        elif via == "name" and via_binding in multiply_defined:
            rule, detail = "rebound", f"; {via_binding} is defined more than once"
        elif target in multiply_defined:
            rule, detail = "rebound", f"; {target} is defined more than once"
        elif target in patched or (via == "name" and via_binding in patched):
            where = patched.get(target) or patched.get(via_binding)
            rule, detail = "patched", "; assigned at " + ", ".join(sorted(where))
        elif _owner(target) in patched_any or (via == "name" and _owner(via_binding) in patched_any):
            owner = _owner(target) if _owner(target) in patched_any else _owner(via_binding)
            rule, detail = "patched", (f"; any attribute of {owner} may be assigned at "
                                       + ", ".join(sorted(patched_any[owner])) + ", where the name is computed")
        elif read and len(bindings) > 1:
            rule, detail = "rebound", f"; {read} is bound more than once: " + _Names.describe(bindings)
        elif read and read in patched:
            rule, detail = "patched", "; assigned at " + ", ".join(sorted(patched[read]))
        elif read and _owner(read) in patched_any:
            rule, detail = "patched", (f"; any attribute of {_owner(read)} may be assigned at "
                                       + ", ".join(sorted(patched_any[_owner(read)])) + ", where the name is computed")
        elif via in ("name", "module") and callee and (star := names.wrong_star(
                via_binding if via == "module" else module_of.get(cfile), read, target, callee.rsplit(".", 1)[-1])):
            rule, detail = "unbound", (f"; the star import of {star} does not bind {callee.rsplit('.', 1)[-1]}: it binds "
                                       "only what the module exports (its __all__, else its names without a leading "
                                       "underscore)")
        elif variable and callee and "." in callee and (
                variable in patched_any or f"{variable}.{callee.rsplit('.', 1)[-1]}" in patched):
            where = patched.get(f"{variable}.{callee.rsplit('.', 1)[-1]}") or patched_any[variable]
            rule, detail = "patched", f"; {callee.rsplit('.', 1)[-1]} of {variable} is assigned at " + ", ".join(sorted(where))
        elif found := self.assigned_through_instance(receiver_types, via, callee):
            rule, detail = "patched", found
        elif found := self.through_return(target, via_binding, read, bindings, receiver_types, callee, cfile, cline,
                                          ccol):
            rule, detail = "returned", found
        elif via == "name" and via_binding and (via_binding in self.parameters or ".<lambda>." in via_binding) and (
                found := self.through_parameter(target, via_binding)):
            rule, detail = found
        elif via == "param" and target and (found := self.through_receiver(target, via_binding)):
            rule, detail = found
        elif via != "param" and target and (found := self.through_object(via, via_binding, receiver_types, caller, cfile,
                                                                          target)):
            rule, detail = found
        elif via in (None, "receiver_call") and not (via == "receiver_call" and via_binding == "super") and target and (
                found := self.through_declared(target, via, via_binding, callee, cfile, cline, ccol)):
            rule, detail = found
        elif via != "name" and target and not (via == "receiver_call" and via_binding == "super") and (
                found := self.through_environment(target, via, via_binding, callee, cfile, cline, ccol,
                                                  receiver_class)):
            rule, detail = found
        elif target and callee and (
                found := self.through_class_attribute(caller, callee, cfile, cline, ccol)):
            rule, detail = found
        elif via == "receiver_call" and via_binding == "super" and target and (found := self.overrides.through_super(
                caller, callee, self.first_parameter.get(caller), target)):
            rule, detail = "overridable", f"; called through super() in {caller}, and {found}"
        elif (cfile, cline, ccol) in self.loaded_sites:
            rule, detail = "loaded", (f"; the callee comes from {self.loaded_sites[(cfile, cline, ccol)]}, code loaded "
                                      "by name when the program runs, which may define its own")
        elif target and target.rsplit(".", 1)[0] in self.protocols:
            owner = target.rsplit(".", 1)[0]
            rule, detail = "protocol", f"; {owner} is a Protocol, which says what an object offers, not which class it is"
        elif _compiled(target):
            return ("heuristic", "compiled", json.dumps([target]),
                    f"compiled: raw {target}; Jedi names a class of a compiled module as if it were a builtin, and the "
                    "class a program reaches is the module's own or its pure Python twin, chosen when it is imported "
                    "(datetime.datetime or _pydatetime.datetime)")
        elif owner := _interface(target):
            return ("heuristic", "interface", json.dumps([target]),
                    f"interface: raw {target}; {owner} is an abstract interface class, which says what an object offers, "
                    "and the object's own class runs its own method (a dict's update, a file's write)")
        elif receiver_from and receiver_from in self.returns and _vague(self.returns[receiver_from], receiver_from,
                                                                         self.protocols):
            declared = self.returns[receiver_from]
            if re.search(r"\bAny\b", declared) or _vague(declared, receiver_from, self.protocols) == "protocol":
                rule, detail = "declared", (f"; the receiver is what {receiver_from} returns, declared as {declared}, "
                                            "so its class is not declared")
            else:
                return ("heuristic", "declared", json.dumps([target]),
                        f"declared: raw {target}; the receiver is what {receiver_from} returns, declared as {declared}, "
                        "so which class it is depends on the run")
        elif receiver_types and len(json.loads(receiver_types)) > 1:
            kinds = ", ".join(json.loads(receiver_types))
            return ("heuristic", "declared", json.dumps([target]),
                    f"declared: raw {target}; the object is declared as one of {kinds}, so which class it is depends on "
                    "the run")
        if rule:
            # The module goes with the target: an unknown call is not "outside the repository".
            return "unknown", rule, f"{rule}: raw {target}{detail}"
        return None


ENVCLASSES_ENV = "CONTEXTCLOUD_ENVCLASSES"


def environment_classes(db: sqlite3.Connection, modules: set):
    """The classes of the environment the index was read against (envclasses.py), without the modules a workspace module
    replaces; None when the index has no environment, or `CONTEXTCLOUD_ENVCLASSES=off`."""
    if os.environ.get(ENVCLASSES_ENV) == "off":
        return None
    described = db.execute("SELECT value FROM meta WHERE key = 'environment'").fetchone()
    if not described:
        return None
    from contextcloud import envclasses
    found = envclasses.load(json.loads(described[0]))
    return found.with_workspace(modules) if found is not None else None


def preloaded_modules(db: sqlite3.Connection) -> list:
    """The modules the interpreter holds before it searches any folder, which a workspace module never replaces."""
    described = db.execute("SELECT value FROM meta WHERE key = 'environment'").fetchone()
    preloaded = json.loads(described[0]).get("preloaded") if described else None
    if preloaded is None:
        from contextcloud.external import _own_preloaded
        preloaded = _own_preloaded()
    return list(preloaded)


def stdlib_modules(db: sqlite3.Connection) -> set:
    """The standard library's top-level names as the environment's own interpreter lists them, stored with the index
    (external.stdlib_modules); an index written before that holds none and takes this interpreter's."""
    described = db.execute("SELECT value FROM meta WHERE key = 'environment'").fetchone()
    names = json.loads(described[0]).get("stdlib_modules") if described else None
    if names is None:
        from contextcloud.external import _own_stdlib_modules
        names = _own_stdlib_modules()
    return set(names)


def _shadowed(db: sqlite3.Connection, tier: str, view: str, modules: set, within: str = "") -> List[int]:
    """shadowed: the target Jedi found is outside the workspace (the standard library, an installed package) in a module
    whose top-level name a workspace module also has (`queue.py` beside `import queue`). Jedi searches the workspace
    after the environment's path, but Python, running a program from the workspace's root (`python main.py`,
    `python -m pkg.main`, a test runner started there), searches the program's folder first, so `import queue` imports
    the workspace's `queue.py`, and what Jedi read is not what runs. The edge is unknown, with the file that replaces the
    module in its reason. A module the interpreter holds before it searches any folder (compiled in, frozen, or imported
    while it starts: `sys`, `os`, `io`, the environment's `preloaded`, external.PRELOADED_PROBE) is never replaced, and its
    edges keep their answer. Returns the edges made unknown; `within` restricts it to some edges (an SQL condition on
    `rowid`, contextcloud/incremental.py)."""
    tops = {module for module in modules if "." not in module}
    if not tops:
        return []
    tops -= set(preloaded_modules(db))
    if not tops:
        return []
    file_of: dict = {}
    for module, file in db.execute("SELECT module, file FROM files WHERE tier = 'saved' AND module IN"
                                   f" ({','.join('?' * len(tops))})", sorted(tops)):
        file_of[module] = file
    for module, file in db.execute("SELECT module, file FROM files WHERE tier = ?", (view,)):
        if module in tops:
            file_of[module] = file
    where = {"stdlib": "the standard library's", "package": "the installed package's"}
    downgrades = []
    for rowid, target, outside in db.execute("SELECT rowid, target, outside FROM edges WHERE tier = ? AND resolution ="
                                             " 'semantic' AND outside IS NOT NULL AND target IS NOT NULL" + within, (tier,)):
        top = target.split(".", 1)[0]
        if top in tops:
            downgrades.append((f"shadowed: raw {target}; the workspace's {file_of.get(top, top)} has the name of "
                               f"{where.get(outside, 'the')} {top}, and a program started from the workspace imports the "
                               "workspace's, not the one this was read in", rowid))
    db.executemany("UPDATE edges SET target = NULL, target_module = NULL, resolution = 'unknown', note = ? WHERE rowid = ?",
                   downgrades)
    # A call through the module's name that Jedi could not follow (`queue.drain()`, the workspace's own function, looked
    # for in the standard library's `queue`) is unknown already; it says why, which is the same reason.
    outside_tops = stdlib_modules(db)
    for (installed,) in db.execute("SELECT tops FROM environment"):
        outside_tops |= set(json.loads(installed))
    reasons = []
    for rowid, name, via_binding in db.execute(
            "SELECT rowid, name, via_binding FROM edges WHERE tier = ? AND kind = 'calls' AND resolution = 'unknown'"
            " AND raw_resolution = 'unknown' AND note IS NULL AND via = 'module' AND via_binding IS NOT NULL" + within,
            (tier,)):
        top = via_binding.split(".", 1)[0]
        if top in tops and top in outside_tops:
            reasons.append((f"shadowed: raw nothing; the workspace's {file_of.get(top, top)} has the name of a module "
                            f"outside it, {top}, which is the one this was read in, though a program started from the "
                            "workspace imports the workspace's", rowid))
    db.executemany("UPDATE edges SET note = ? WHERE rowid = ?", reasons)
    return [rowid for _note, rowid in downgrades]


class _Names:
    """What binds each name of the repository, for `rebound` and `unbound`. A name is bound by each definition of it
    (`symbols`), by each import that binds it (`flows` rows `import`: the name in its scope, and what it binds as written)
    and by each star import of a module that exports it (`flows` rows `star` and `exports`). The contract counts an import
    as an `imports` fact and not a definition; for certainty an import is a binding like
    any other, so a name bound by a definition and an import, by two imports of different things, or by two star imports
    exporting it, is bound more than once. Two bindings of the same thing (the same definition reached through two imports,
    a star import of a name the module itself imported from where the other import did) count once."""

    def __init__(self, db, sym_view: str, edge_view: str, flow_view: str, modules: set, classes: set, overloads: dict):
        self.modules, self.classes = modules, classes
        self.defs: dict = {}
        for symbol, count in db.execute(f"SELECT symbol, count(*) FROM {sym_view} GROUP BY symbol"):
            self.defs[symbol] = max(1, count - overloads.get(symbol, 0))
        self.imports: dict = {}       # (scope, name) -> what each import binds, as written and made absolute
        self.stars: dict = {}         # module -> [(module | outside, the module star-imported)]
        self.declared: dict = {}      # module -> (the names its __all__ lists, whether it may list more)
        for holder_kind, holder, source_kind, source, file, line in db.execute(
                f"SELECT holder_kind, holder, source_kind, source, file, line FROM {flow_view}"
                " WHERE holder_kind IN ('import', 'star', 'exports')"):
            if holder_kind == "import":
                scope, _, name = holder.rpartition(".")
                self.imports.setdefault((scope, name), set()).add(source if source != "?" else f"?{file}:{line}")
            elif holder_kind == "star":
                self.stars.setdefault(holder, []).append((source_kind, source))
            else:
                listed, more = self.declared.get(holder, (set(), False))
                self.declared[holder] = (listed | ({source} if source_kind == "name" else set()), more or source_kind == "open")
        self.at_module: dict = {}     # module -> the names it binds itself, by definition or import
        for symbol in self.defs:
            owner = _owner(symbol)
            if owner in modules:
                self.at_module.setdefault(owner, set()).add(symbol[len(owner) + 1:])
        for scope, name in self.imports:
            if scope in modules:
                self.at_module.setdefault(scope, set()).add(name)
        self._caches: dict = {}

    def _memo(self, kind: str, key, compute, store: bool = True):
        """The answer of `compute` for `key`, kept for the life of this object when `store` (an answer reached inside
        another, where a cycle may cut it short, is not). The incremental certification (incremental.LiveNames) records
        here what each answer read."""
        cache = self._caches.setdefault(kind, {})
        if key in cache:
            return cache[key]
        value = compute()
        if store:
            cache[key] = value
        return value

    def exports(self, module: str, stack: frozenset = frozenset()) -> set:
        """The names `from module import *` binds: its `__all__`, else its names without a leading underscore."""
        return self._memo("exports", module, lambda: self._exported(module, stack), store=not stack)

    def _exported(self, module: str, stack: frozenset) -> set:
        listed, more = self.declared.get(module, (None, True))
        if listed is not None and not more:
            found = set(listed)
        else:
            found = {name for name in self.at_module.get(module, ()) if not name.startswith("_")} | (listed or set())
            for kind, source in self.stars.get(module, ()):
                if kind == "module" and source not in stack and source != module:
                    found |= self.exports(source, stack | {module})
        return found

    def bound(self, scope: str, name: str) -> bool:
        return (f"{scope}.{name}" in self.defs or (scope, name) in self.imports
                or any(kind == "module" and name in self.exports(source) for kind, source in self.stars.get(scope, ())))

    def read(self, module: Optional[str], caller: Optional[str], name: str) -> Optional[str]:
        """The symbol a bare name read in `caller` is, as Python looks it up: the caller's scope, the enclosing functions
        (not a class body around them), the module. None when nothing in the repository binds it there (a builtin)."""
        if not module or not name.isidentifier():
            return None
        scope, first = caller or module, True
        while scope:
            if (first or scope not in self.classes) and self.bound(scope, name):
                return f"{scope}.{name}"
            if scope == module or not scope.startswith(module + "."):
                return None
            scope, first = _owner(scope), False
        return None

    def identities(self, scope: Optional[str], name: str, stack: frozenset = frozenset()) -> set:
        """What binds `name` in `scope`: one entry per distinct thing bound."""
        key = (scope, name)
        if scope is None or key in stack:
            return set()
        if stack:
            # Inside another name's answer, asked afresh: a cycle (two modules star-importing each other) cuts this answer
            # where the path meets itself, and `_bound_to` falls back to the import itself when an answer is empty, so
            # an answer kept from an earlier question would make this one depend on which name was asked first.
            return self._bound_to(scope, name, stack | {key})
        return self._memo("identities", key, lambda: self._bound_to(scope, name, stack | {key}))

    def _bound_to(self, scope: str, name: str, stack: frozenset) -> set:
        key = (scope, name)
        symbol = f"{scope}.{name}"
        found = {("def", symbol, i) for i in range(self.defs.get(symbol, 0))}
        for seed in self.imports.get(key, ()):
            found |= self._imported(seed, stack)
        if scope in self.modules:
            for kind, source in self.stars.get(scope, ()):
                if kind == "module" and name in self.exports(source):
                    found |= self.identities(source, name, stack) or {("import", f"{source}.{name}")}
        return found

    def _imported(self, seed: str, stack: frozenset) -> set:
        if seed.startswith("?") or seed in self.modules:
            return {("import" if seed.startswith("?") else "module", seed)}
        owner = home_module(self.modules, seed)
        rest = seed[len(owner) + 1:] if owner else ""
        if owner and rest and "." not in rest:
            found = self.identities(owner, rest, stack)
            if found:
                return found
        return {("import", seed)}

    def wrong_star(self, module: Optional[str], read: Optional[str], target: Optional[str], name: str) -> Optional[str]:
        """unbound: Jedi followed `name`, read at `module`'s level and bound there by star imports alone (or by nothing),
        into a star-imported module that does not export it (its `__all__` leaves it out). That module, else None."""
        if not module or not target or (read is not None and (
                read != f"{module}.{name}" or read in self.defs or (module, name) in self.imports)):
            return None
        home = home_module(self.modules, target)
        exporting, every, todo = set(), set(), [(module, True)]
        while todo:
            current, carried = todo.pop()
            for kind, source in self.stars.get(current, ()):
                if kind != "module":
                    continue
                passes = carried and name in self.exports(source)
                if source not in every or (passes and source not in exporting):
                    every.add(source)
                    if passes:
                        exporting.add(source)
                    todo.append((source, passes))
        return home if home in every and home not in exporting else None

    @staticmethod
    def describe(bindings: set) -> str:
        words = sorted({f"module {b[1]}" if b[0] == "module" else
                        f"an import at {b[1][1:]}" if b[1].startswith("?") else
                        b[1] for b in bindings})
        counted = {}
        for b in bindings:
            counted[b[1]] = counted.get(b[1], 0) + 1
        return ", ".join(w + (f" ({counted[w]} definitions)" if counted.get(w, 0) > 1 else "") for w in words[:4]) + (
            ", ..." if len(words) > 4 else "")


def home_module(modules, dotted: str, itself: bool = False) -> Optional[str]:
    """The longest of `modules` (a set) that `dotted` lies inside (`pkg.mod` for `pkg.mod.f`), or `dotted` itself when
    `itself` and it is one, else None. The candidates are `dotted` cut at each of its dots, looked up longest first, which
    gives the module that testing every module with `startswith(m + ".")` and keeping the longest gives, at the cost of
    the name's length rather than the repository's."""
    if itself and dotted in modules:
        return dotted
    end = dotted.rfind(".")
    while end >= 0:
        if dotted[:end] in modules:
            return dotted[:end]
        end = dotted.rfind(".", 0, end)
    return None


def _owner(symbol: Optional[str]) -> Optional[str]:
    """The object a dotted symbol is an attribute of: `pkg.mod` for `pkg.mod.f`."""
    return symbol.rsplit(".", 1)[0] if symbol and "." in symbol else None


def _vague(declared: str, function: str, protocols: set) -> Optional[str]:
    """Whether a declared return type leaves the class of the value open: `Any`, a Union (`Optional[X]`, `X | None`), or
    a Protocol. None when it names one class."""
    if re.search(r"\bAny\b", declared):
        return "any"
    if re.search(r"\b(Union|Optional)\[", declared) or "|" in declared:
        return "union"
    head = declared.split("[", 1)[0].strip().strip("'\"")
    module = function.rsplit(".", 1)[0]
    candidates = {head, f"{module}.{head}", f"{module.rsplit('.', 1)[0]}.{head}"}
    if candidates & protocols or any(p.endswith("." + head) for p in protocols if "." not in head):
        return "protocol"
    return None


def _stale(db: sqlite3.Connection, tier: str, within: str = "") -> List[int]:
    """D3 O2: an edge read against a package version or source hash, a Python version or a set of declared plugins
    the environment no longer has is unknown, with what changed, until the file is read again. Returns the edges made
    unknown (an edge may be counted under two causes, as the rows each statement matched were); `within` restricts it to
    some edges."""
    from contextcloud.external import canonical
    now = {row[0]: row[1:] for row in db.execute("SELECT dist, name, version, hash FROM environment")}
    meta = dict(db.execute("SELECT key, value FROM meta"))
    if not now and "python_version" not in meta:
        return []
    count: List[int] = []     # the edges made unknown, by each cause in turn

    def stale(note: str, condition: str, params: tuple) -> List[int]:
        found = [row[0] for row in db.execute(f"SELECT rowid FROM edges WHERE tier = ? AND {condition}{within}",
                                              (tier, *params)).fetchall()]
        db.executemany("UPDATE edges SET target = NULL, target_module = NULL, resolution = 'unknown', note = ?"
                       " WHERE rowid = ?", [(note, rowid) for rowid in found])
        return found
    for dist, version, digest in db.execute(
            "SELECT DISTINCT dist, dist_version, dist_hash FROM edges WHERE tier = ? AND outside = 'package'" + within,
            (tier,)).fetchall():
        current = now.get(canonical(dist))
        if current is not None and current[1] == version and (not current[2] or not digest or current[2] == digest):
            continue
        if current is None:
            then = f"the environment no longer has {dist}"
        elif current[1] != version:
            then = f"the environment now has {current[0]} {current[1]}"
        else:
            then = f"the environment now has {current[0]} {current[1]} (sources {current[2]})"
        read = f"{dist} {version}" + (f" (sources {digest})" if current is not None and current[1] == version else "")
        note = f"stale: read against {read}; {then}, so this is not known until the files that use it are read again"
        count += stale(note, "outside = 'package' AND dist = ? AND dist_version IS ? AND dist_hash IS ?",
                       (dist, version, digest))
    python = meta.get("python_version")
    if python:
        for (version,) in db.execute("SELECT DISTINCT dist_version FROM edges WHERE tier = ? AND outside = 'stdlib' "
                                     "AND dist_version IS NOT ?" + within, (tier, python)).fetchall():
            note = (f"stale: read against Python {version}; the environment now has Python {python}, so this is not known "
                    "until the files that use it are read again")
            count += stale(note, "outside = 'stdlib' AND dist_version IS ?", (version,))
    plugins = meta.get("plugins")
    if plugins:
        note = ("stale: the installed plugins changed since this was read, so which ones load here is not known until the "
                "file is read again")
        count += stale(note, "via = 'entry_point' AND dist_hash IS NOT ?", (plugins,))
    return count


def _overrides(db: sqlite3.Connection, view: str, edge_view: str, classes: set, methods: set, own_methods: dict,
               patched_any: dict, names: "_Names", module_of: dict, modules: set, first_parameter: dict):
    """The inputs of `overridable`'s walk over the method resolution order (overrides.py), read from the index: each
    class's bases in the order written, the classes whose bases are not all known, the methods read through a class by
    name (`class_read` flows), each method's decorators, the class-level names a method is bound to besides its own, and
    the assignments to `__class__`.

    The bases are read from the `class_base` flows (each base as written), the names in them as the repository binds them
    (`_Names`), so a base Jedi did not follow is followed here, and one Jedi followed through a name bound more than once
    (two star imports, a definition after a star import) is read as Python binds it. A class is `hidden` (it may be below
    any class) when a base is an expression (`make_base()`) or a name bound to something that is not a class; it is
    `opaque` (its order is not known) when a base is bound to several classes, or is outside the repository and Jedi did
    not follow it. An
    assignment to `__class__` is kept with the class whose instances it changes, when that is known: written through a
    method's first parameter, or through an object Jedi knows the class of; one through any other object (a local, a
    function's parameter) is not followed."""
    from contextcloud.overrides import Overrides
    flow_view = "working_flows" if view == "working" else "(SELECT * FROM flows WHERE tier = 'saved')"
    jedi = {(file, line, col): (parent if resolution == "semantic" else None) for child, parent, resolution, file, line, col
            in db.execute(f"SELECT subject, target, resolution, file, line, col FROM {edge_view} WHERE kind = 'inherits'")}
    # A method's decorators, each as harmless (it hands the method back, or a wrapper calling it with the same
    # arguments) or not: a decorator outside the repository is taken as harmless, as the rules take code outside to be;
    # one of the repository's is when its syntax shows it (`decorator_shape` flows), a factory (`@skipIf(...)`) when
    # everything it returns is.
    passes = {row[0] for row in db.execute(f"SELECT source_kind FROM {flow_view} WHERE holder_kind = 'decorator_shape'")}
    returned: dict = {}
    for file, function, text in db.execute(
            f"SELECT file, source_kind, source FROM {flow_view} WHERE holder_kind = 'decorator_returns'"):
        returned.setdefault(function, []).append((file, text))
    reader = _ClassFacts(names, modules, classes, module_of, passes, returned)
    bases, hidden, opaque = [], set(), set()
    for file, line, col, child, text in db.execute(
            f"SELECT file, line, col, source_kind, source FROM {flow_view} WHERE holder_kind = 'class_base'"):
        reader.base(file, line, col, child, text, jedi.get((file, line, col)), bases, hidden, opaque)
    call_sites = {row for row in db.execute(f"SELECT file, line, col FROM {edge_view} WHERE kind = 'calls'")}
    decorators: dict = {}
    for subject, deco, resolution, file, line, col in db.execute(
            f"SELECT subject, raw_target, raw_resolution, file, line, col FROM {edge_view} WHERE kind = 'decorated_by'"):
        if subject in methods:
            deco = deco if resolution == "semantic" else None
            decorators.setdefault(subject, []).append(
                (deco, deco is not None and reader.harmless(deco, (file, line, col) in call_sites)))
    aliases: dict = {}
    for holder, source in db.execute(f"SELECT holder, source FROM {flow_view} WHERE holder_kind = 'value'"
                                     " AND source_kind = 'value' AND holder IS NOT NULL"):
        if source in methods and _owner(holder) in classes:
            aliases.setdefault(source, set()).add(holder.rsplit(".", 1)[-1])
    reads = db.execute(f"SELECT source_kind, source, file, line FROM {flow_view} WHERE holder_kind = 'class_read'").fetchall()
    # `self.__class__ = Other` in a method of Q, or `obj.__class__ = Other` where Jedi knows obj is a Q: an instance of Q
    # or a class below it changes class, perhaps while one of its methods runs
    class_writes = []
    for file, line, function, binding, held, resolution in db.execute(
            f"SELECT file, line, subject, binding, raw_target, raw_resolution FROM {edge_view}"
            " WHERE kind = 'writes_attribute' AND name = '__class__'"):
        _class_write(f"{file}:{line}", function, binding, held, resolution, methods, first_parameter, classes,
                     class_writes)
    return Overrides(classes, bases, opaque, hidden, own_methods, set(patched_any) & classes, reads, decorators,
                     aliases, class_writes)


def _class_write(site: str, function, binding, held, resolution, methods, first_parameter, classes, out: list) -> None:
    """An assignment to `__class__`, kept with the class whose instances it changes when that is known (`_overrides`)."""
    if binding and function in methods and first_parameter.get(function) == binding and _owner(function) in classes:
        out.append((site, _owner(function)))
    elif resolution == "semantic" and held in classes:
        out.append((site, held))


class _ClassFacts:
    """How `overridable` reads a class's bases and a method's decorators from the index, as the repository binds their
    names (`_overrides`): shared by the full certification and the incremental one."""

    def __init__(self, names: "_Names", modules: set, classes: set, module_of: dict, passes: set, returned: dict):
        self.names, self.modules, self.classes, self.module_of = names, modules, classes, module_of
        self.passes, self.returned = passes, returned

    def outside(self, what: str) -> bool:
        return not what.startswith("?") and what.split(".", 1)[0] not in self.modules

    def resolve(self, module: Optional[str], scope: str, dotted: str):
        """A base as the repository binds its names: ("class", symbol), ("outside", None), ("many", [classes]) when it
        is bound to several classes (and perhaps classes outside), or ("unknown", None)."""
        names, modules, classes = self.names, self.modules, self.classes
        parts = dotted.split(".")
        read = names.read(module, scope, parts[0])
        if read is None:
            return "outside", None              # a builtin, or a name only a package's star import binds
        found = {(b[0], b[1]) for b in names.identities(_owner(read), parts[0])}
        for part in parts[1:]:
            if len(found) != 1:
                return "ambiguous", None
            kind, what = next(iter(found))
            if kind == "module":
                found = {(b[0], b[1]) for b in names.identities(what, part)} or (
                    {("module", f"{what}.{part}")} if f"{what}.{part}" in modules else set())
            elif kind == "def" and what in classes and f"{what}.{part}" in classes:
                found = {("def", f"{what}.{part}")}
            elif kind == "import" and self.outside(what):
                return "outside", None
            else:
                return "unknown", None          # a path this does not follow (`import a.b` read as `a.b.C`)
        if not found:
            return "unknown", None
        if all(kind == "def" and what in classes or kind == "import" and self.outside(what) for kind, what in found):
            mine = sorted(what for kind, what in found if kind == "def")
            if len(found) == 1:
                return ("class", mine[0]) if mine else ("outside", None)
            return "many", mine
        if len(found) == 1 and next(iter(found))[0] == "module":
            return "unknown", None
        return "ambiguous", None                # a variable, a function's result, an import this cannot place

    def base(self, file: str, line, col, child: str, text: str, by_jedi: Optional[str], bases: list, hidden: set,
             opaque: set) -> None:
        """One base of `child` as written (a `class_base` flow), into `bases` (child, base, line, col), `hidden` (it may
        be below any class) or `opaque` (its order is not known)."""
        if child not in self.classes:
            return
        if text == "?":
            hidden.add(child)
            return
        generic = text.endswith("[]")
        kind, found = self.resolve(self.module_of.get(file), _owner(child), text[:-2] if generic else text)
        by_jedi = None if generic else by_jedi
        if kind == "class":
            bases.append((child, found, line, col))
        elif kind == "many":
            # bound to one of several classes (an import in a `try` and a definition): below each of them, and its order
            # is not known
            bases.extend((child, parent, line, col) for parent in found)
            opaque.add(child)
        elif kind == "outside":
            if by_jedi:
                bases.append((child, by_jedi, line, col))
            else:
                opaque.add(child)
        elif kind == "unknown" and by_jedi:
            bases.append((child, by_jedi, line, col))
        else:
            hidden.add(child)

    def named(self, file: str, scope: str, dotted: str) -> Optional[str]:
        names = self.names
        parts = dotted.split(".")
        read = names.read(self.module_of.get(file), scope, parts[0])
        found = {(b[0], b[1]) for b in names.identities(_owner(read), parts[0])} if read else set()
        for part in parts[1:]:
            if len(found) != 1 or next(iter(found))[0] != "module":
                return None
            found = {(b[0], b[1]) for b in names.identities(next(iter(found))[1], part)}
        return next(iter(found))[1] if len(found) == 1 and next(iter(found))[0] == "def" else None

    def harmless(self, deco: Optional[str], factory: bool, depth: int = 0) -> bool:
        if deco is None or depth > 6:
            return False
        if deco.split(".", 1)[0] not in self.modules:
            return True
        if not factory:
            return deco in self.passes
        found = self.returned.get(deco)
        if not found:
            return False
        for file, text in found:
            kind, _, what = text.partition(":")
            if kind == "def":
                ok = self.harmless(what, False, depth + 1)
            elif kind == "name":
                ok = self.harmless(self.named(file, deco, what), False, depth + 1)
            elif kind == "call":
                # `return skip(reason)` (a factory's result) or `return decorator(test_item)` (a decorator's): either way
                # a harmless decorator, or what one hands back
                called = self.named(file, deco, what)
                ok = self.harmless(called, True, depth + 1) or self.harmless(called, False, depth + 1)
            else:
                ok = False
            if not ok:
                return False
        return True
