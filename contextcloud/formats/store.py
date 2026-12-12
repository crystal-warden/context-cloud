"""The format tables, in the index's own SQLite file beside `edges` and `edge_evidence`.

Created with `CREATE TABLE IF NOT EXISTS` by `Store`, with no `INDEX_VERSION` change, as `edge_evidence` was added: an
index made before them gets them when it is opened, and nothing else in the index reads them.

- `format_sites`: one producer or reader site (K1, K2), keyed by file, line, column and call. Columns are 1 based for
  both languages. `sha256` is the text the reading was made against; a site is read only while it is the file's.
- `format_fields`: per site, one row per printed token or read part (position, conversion, type and width class,
  clang's type, shape, literal, condition and the column it prints, field name).
- `format_depends`: a read of a field of a constructed record (K5), with its guard, hop and certainty.
- `format_links`: two sites of one format (K3), with the origin (declared, inferred, observed), the certainty and every
  sign with its file and line, or the declaration's id.
- `format_declarations`: the parsed `formats.toml`, one row per named site, with what it resolved to.

A file's sites, fields and depends rows are replaced together; links and declarations are recomputed whole on every
run, since they join files.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

FORMATS_SCHEMA = """
CREATE TABLE IF NOT EXISTS format_sites (
  id           INTEGER PRIMARY KEY,
  file         TEXT NOT NULL,
  language     TEXT NOT NULL CHECK (language IN ('c', 'python')),
  line         INTEGER NOT NULL,
  col          INTEGER NOT NULL,
  role         TEXT NOT NULL CHECK (role IN ('emits', 'reads')),
  call         TEXT NOT NULL,          -- printf, fprintf, sscanf, ..., or split
  function     TEXT,                   -- the enclosing function (C) or qualified name (Python)
  literal      TEXT,                   -- the format literal, decoded
  stream       TEXT,                   -- stdout, stderr, file, fd, buffer (C)
  kind         TEXT,                   -- fields, text, part, buffer, reads
  arity        INTEGER,
  arity_kind   TEXT,                   -- exact, at_least, at_most (Python)
  fixed_arity  INTEGER NOT NULL DEFAULT 0,
  leading      TEXT,                   -- a leading literal word (`counters`)
  certainty    TEXT NOT NULL CHECK (certainty IN ('confirmed', 'candidate', 'unknown')),
  reason       TEXT NOT NULL DEFAULT '',
  version      TEXT,                   -- the engine and its version: clang's first line, or `ast`
  flags_source TEXT,                   -- compile_commands, build line, default (C)
  sha256       TEXT NOT NULL,
  extra        TEXT NOT NULL DEFAULT '{}',   -- JSON: constructor, names, conversions, spelling, in_macro, subject, flags
  recorded_at  TEXT NOT NULL DEFAULT (datetime('now')),
  UNIQUE (file, line, col, call)
);
CREATE INDEX IF NOT EXISTS format_sites_file ON format_sites (file);
CREATE TABLE IF NOT EXISTS format_fields (
  site             INTEGER NOT NULL,
  position         INTEGER,
  conversion       TEXT,
  type_class       TEXT,
  width_class      TEXT,
  qual_type        TEXT,
  shape            TEXT,
  literal          TEXT,
  condition        TEXT,
  condition_column INTEGER,
  sentinel_when    TEXT,               -- zero or nonzero: when the literal branch is printed
  text             TEXT,
  name             TEXT,
  base_type        TEXT,               -- for a struct member, the struct (`struct gn_event`)
  condition_subject TEXT,              -- what the condition tests (`have_event` for `!have_event`)
  value_text       TEXT                -- the other branch of a conditional (`ev.edge`)
);
CREATE INDEX IF NOT EXISTS format_fields_site ON format_fields (site);
CREATE TABLE IF NOT EXISTS format_depends (
  file        TEXT NOT NULL,
  line        INTEGER NOT NULL,
  col         INTEGER NOT NULL,
  function    TEXT,
  record      TEXT NOT NULL,           -- the class whose field is read
  field       TEXT NOT NULL,
  position    INTEGER NOT NULL,
  value       TEXT,                    -- the expression read from
  condition   TEXT NOT NULL,           -- none, guarded, guarded through a variable, caller's guard
  guard_line  INTEGER,
  via         TEXT,                    -- file:line of the call that passed the value (one hop)
  literal     TEXT,                    -- JSON {op, value} when the field is compared with a literal
  guards      TEXT NOT NULL DEFAULT '[]',
  certainty   TEXT NOT NULL CHECK (certainty IN ('confirmed', 'candidate', 'unknown')),
  reason      TEXT NOT NULL DEFAULT '',
  sha256      TEXT NOT NULL,
  recorded_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS format_depends_file ON format_depends (file);
CREATE TABLE IF NOT EXISTS format_links (
  a           INTEGER NOT NULL,        -- a producer site
  b           INTEGER NOT NULL,        -- a consumer site, or a second producer
  kind        TEXT NOT NULL CHECK (kind IN ('producer-consumer', 'producer-producer')),
  origin      TEXT NOT NULL CHECK (origin IN ('declared', 'inferred', 'observed')),
  certainty   TEXT NOT NULL CHECK (certainty IN ('confirmed', 'candidate', 'unknown')),
  signs       TEXT NOT NULL DEFAULT '[]',   -- JSON: [{sign, file, line, end_line, text}]
  declared_id TEXT,
  reason      TEXT NOT NULL DEFAULT '',
  recorded_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS format_declarations (
  format_id  TEXT NOT NULL,
  role       TEXT NOT NULL CHECK (role IN ('producer', 'consumer')),
  ref        TEXT NOT NULL,            -- as written: path::function
  site       INTEGER,                  -- the site it resolved to
  status     TEXT NOT NULL CHECK (status IN ('resolved', 'not found', 'ambiguous')),
  reason     TEXT NOT NULL DEFAULT '',
  source     TEXT NOT NULL,            -- the declaration file
  sha256     TEXT NOT NULL,            -- of the declaration file
  statement  TEXT,
  fields     TEXT NOT NULL DEFAULT '{}'
);
"""

SITE_COLUMNS = ("file", "language", "line", "col", "role", "call", "function", "literal", "stream", "kind", "arity",
                "arity_kind", "fixed_arity", "leading", "certainty", "reason", "version", "flags_source", "sha256")
FIELD_COLUMNS = ("position", "conversion", "type_class", "width_class", "qual_type", "shape", "literal", "condition",
                 "condition_column", "sentinel_when", "text", "name", "base_type",
                 "condition_subject", "value_text")
EXTRA_KEYS = ("constructor", "names", "conversions", "conversion", "spelling", "in_macro", "subject", "flags",
              "excluded_leading")
DEPENDS_COLUMNS = ("file", "line", "col", "function", "record", "field", "position", "value", "condition",
                   "guard_line", "via", "literal", "guards", "certainty", "reason", "sha256")


def sha256_text(path: Path) -> Optional[str]:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


def ensure(db: sqlite3.Connection) -> None:
    db.executescript(FORMATS_SCHEMA)


def replace_sites(db: sqlite3.Connection, files: Iterable[str], rows: Iterable[dict]) -> Dict[Tuple, int]:
    """Replace every site of `files` with `rows`; returns the new id of each site by (file, line, col, call)."""
    files = set(files)
    for file in files:
        ids = [r[0] for r in db.execute("SELECT id FROM format_sites WHERE file = ?", (file,))]
        db.executemany("DELETE FROM format_fields WHERE site = ?", [(i,) for i in ids])
        db.execute("DELETE FROM format_sites WHERE file = ?", (file,))
    out = {}
    for row in rows:
        values = [row.get(c) for c in SITE_COLUMNS]
        values[SITE_COLUMNS.index("fixed_arity")] = int(bool(row.get("fixed_arity")))
        extra = json.dumps({k: row[k] for k in EXTRA_KEYS if k in row and row[k] not in (None, [], {})})
        cursor = db.execute(f"INSERT OR REPLACE INTO format_sites ({', '.join(SITE_COLUMNS)}, extra) "
                            f"VALUES ({', '.join('?' * len(SITE_COLUMNS))}, ?)", (*values, extra))
        site = int(cursor.lastrowid)
        out[(row["file"], row["line"], row["col"], row["call"])] = site
        fields = row.get("fields") or []
        if row.get("language") == "python" and row.get("arity") and row.get("arity_kind"):
            conversions = row.get("conversions") or {}
            names = row.get("names") or []
            fields = [{"position": p, "conversion": conversions.get(str(p)), "name": names[p - 1] if p <= len(names)
                       else None} for p in range(1, row["arity"] + 1)]
        db.executemany(f"INSERT INTO format_fields (site, {', '.join(FIELD_COLUMNS)}) "
                       f"VALUES (?, {', '.join('?' * len(FIELD_COLUMNS))})",
                       [(site, *[None if f.get(c) is None else f.get(c) for c in FIELD_COLUMNS]) for f in fields])
    return out


def replace_depends(db: sqlite3.Connection, files: Iterable[str], rows: Iterable[dict]) -> None:
    for file in set(files):
        db.execute("DELETE FROM format_depends WHERE file = ?", (file,))
    db.executemany(f"INSERT INTO format_depends ({', '.join(DEPENDS_COLUMNS)}) VALUES "
                   f"({', '.join('?' * len(DEPENDS_COLUMNS))})",
                   [tuple(json.dumps(r.get(c)) if c in ("literal", "guards") and r.get(c) is not None else r.get(c)
                          for c in DEPENDS_COLUMNS) for r in rows])


def replace_links(db: sqlite3.Connection, links: Iterable[dict]) -> None:
    db.execute("DELETE FROM format_links")
    db.executemany("INSERT INTO format_links (a, b, kind, origin, certainty, signs, declared_id, reason) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                   [(l["a"], l["b"], l["kind"], l["origin"], l["certainty"], json.dumps(l.get("signs", [])),
                     l.get("declared_id"), l.get("reason", "")) for l in links])


def replace_declarations(db: sqlite3.Connection, rows: Iterable[dict]) -> None:
    db.execute("DELETE FROM format_declarations")
    db.executemany("INSERT INTO format_declarations (format_id, role, ref, site, status, reason, source, sha256, "
                   "statement, fields) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                   [(r["format_id"], r["role"], r["ref"], r.get("site"), r["status"], r.get("reason", ""),
                     r["source"], r["sha256"], r.get("statement"), json.dumps(r.get("fields", {}))) for r in rows])


def read_sites(db: sqlite3.Connection, repo: Path) -> Tuple[List[dict], List[str]]:
    """Every site whose hash is still its file's, with its fields; and the files whose rows were left unread because
    the file changed (or went) since they were recorded."""
    repo = Path(repo)
    current: Dict[str, Optional[str]] = {}
    sites, stale = [], set()
    columns = ("id",) + SITE_COLUMNS + ("extra",)
    for values in db.execute(f"SELECT {', '.join(columns)} FROM format_sites ORDER BY file, line, col"):
        row = dict(zip(columns, values))
        file = row["file"]
        if file not in current:
            current[file] = sha256_text(repo / file)
        if current[file] != row["sha256"]:
            stale.add(file)
            continue
        row.update(json.loads(row.pop("extra") or "{}"))
        row["fixed_arity"] = bool(row["fixed_arity"])
        row["fields"] = [dict(zip(FIELD_COLUMNS, f)) for f in db.execute(
            f"SELECT {', '.join(FIELD_COLUMNS)} FROM format_fields WHERE site = ? ORDER BY rowid", (row["id"],))]
        sites.append(row)
    return sites, sorted(stale)


def read_depends(db: sqlite3.Connection, repo: Path) -> List[dict]:
    out, current = [], {}
    for values in db.execute(f"SELECT {', '.join(DEPENDS_COLUMNS)} FROM format_depends ORDER BY file, line, col"):
        row = dict(zip(DEPENDS_COLUMNS, values))
        if row["file"] not in current:
            current[row["file"]] = sha256_text(Path(repo) / row["file"])
        if current[row["file"]] != row["sha256"]:
            continue
        row["literal"] = json.loads(row["literal"]) if row["literal"] else None
        row["guards"] = json.loads(row["guards"] or "[]")
        out.append(row)
    return out


def read_links(db: sqlite3.Connection) -> List[dict]:
    cols = ("a", "b", "kind", "origin", "certainty", "signs", "declared_id", "reason")
    return [{**dict(zip(cols, r)), "signs": json.loads(r[5])} for r in db.execute(
        f"SELECT {', '.join(cols)} FROM format_links ORDER BY rowid")]


def read_declarations(db: sqlite3.Connection) -> List[dict]:
    cols = ("format_id", "role", "ref", "site", "status", "reason", "source", "sha256", "statement", "fields")
    return [{**dict(zip(cols, r)), "fields": json.loads(r[9])} for r in db.execute(
        f"SELECT {', '.join(cols)} FROM format_declarations ORDER BY rowid")]
