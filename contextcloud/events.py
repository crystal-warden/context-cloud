"""The edit event log (A8): the saved record of each coding event, beside `revisions` in the live index.

One row per stage of a file's text, written where the stage happens: the indexer's full index (`indexed`, one per
file), a save (`saved` for the file, `dependent` for a file read again because of it, `deleted`), a buffer's two
stages (`syntax`, at once, and `resolved`, after a pause), and the proxy's own (`opened`, `closed`, `dropped` for a
resolution thrown away because a newer text arrived, `refused` for a URI the index does not hold, written without its
path). The worker's timing marks (`ready`, `saved_file`, `sync_done`, `failed`) are rows too, outside any session.

A change is two events: its syntax, where every relationship is still `pending`, and its resolution, which alone
carries certain facts. So the diff summary (symbols added, removed and renamed, and the relationships that changed) is
computed only at a resolved stage (`resolved`, `saved`, `dependent`, `deleted`, `indexed`), against the last resolved
state of that file in that tier (`event_state`). A buffer with no resolved state yet is compared with its saved file.
The first reading of a file the index already had (a first full index, an index made before this log) is no change:
its diff is empty (NULL) and only its state is kept.

Certainty changes. An edge's certainty (`semantic`, `heuristic`, `unknown`, with a reason) is decided by certification
over the whole repository after resolution, so it can move while the edge, matched as the diff matches it, stays: a patch
added in one file makes a call in another unknown, and removing it makes the call certain again. The state keeps, per
file and tier, the certified answer of each edge whose certification differs from Jedi's own; after every certification
that follows a resolved stage, a save or a close (`recertified`), each file's is compared with it and every move is
recorded with its edge, before and after, and the reason (the note of the less certain side). A move in a file the stage
resolved is on that file's own event; a move in another file is a `recertified` event for that file, whose `cause` is the
stage's first change by the person, in its session and at its revision. The syntax stage does none of this.

Contested calls (edge_evidence.py) are certainty changes too: a certain call another engine contests is held in the state
as `semantic` with the note `contested: Pyrefly names X`, so a call that becomes contested, or stops being contested, is
recorded as a move of its own direction (`contested`, `uncontested`), in the same rows and words, though its certainty,
Context Cloud's verdict, stays `semantic`.

A model's traced verdict at a contested call (model_audit.py) is an event of its own kind, `model_verdict`, on the call's
file in the saved tier, in plain words: never a change by the person, never a certainty change.

Sessions group the events from an open to the close of the last open document, or until an idle gap (`gap`, seconds)
longer than the configured one; a session cut by the gap keeps its open documents in the next.

Retention: the log keeps at most `max_events` rows and nothing older than `max_age_days` (`prune`, run by a save and by
the worker when the editor is idle, never by the syntax stage). The states the diffs are computed against are one row
per file and tier, not history, so they are kept. What a pruned log can no longer answer is said: `changed_since` an
older revision is marked incomplete.
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple, Union

EVENTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
  event         INTEGER PRIMARY KEY,
  session       INTEGER,            -- NULL for the worker's timing marks
  kind          TEXT NOT NULL,
  file          TEXT NOT NULL DEFAULT '',   -- '' when there is none, or for a refusal, whose path is not kept
  tier          TEXT,
  revision      INTEGER,            -- the index revision the stage wrote
  version       INTEGER,            -- the editor's document version
  serial        INTEGER,            -- the worker's own count of the document's changes
  at            REAL NOT NULL,      -- wall clock, epoch seconds
  clock         REAL NOT NULL,      -- the writing process's monotonic clock, for timing stages
  sha256        TEXT,
  size          INTEGER,            -- bytes of the text
  error_nodes   INTEGER,
  -- the diff summary against the file's last resolved state in this tier, NULL when there is none to make (JSON lists)
  added         TEXT,
  removed       TEXT,
  renamed       TEXT,               -- [[old, new], ...]
  touched       TEXT,               -- symbols whose own relationships changed (the subject of an edge added or removed)
  edges_added   INTEGER,
  edges_removed INTEGER,
  edges         TEXT,               -- {"added": [...], "removed": [...]}, at most EDGE_SAMPLE of each
  detail        TEXT,
  -- the edges whose certainty or reason certification moved while the edge stayed (JSON list, at most EDGE_SAMPLE), and
  -- their count by direction ({"less_certain", "more_certain", "reason_only"}); NULL when none moved
  certainty_changed TEXT,
  certainty_counts  TEXT,
  cause         INTEGER             -- for a `recertified` row: the event whose change moved another file's certainty
);
CREATE INDEX IF NOT EXISTS events_revision ON events (revision);
CREATE INDEX IF NOT EXISTS events_session ON events (session);
CREATE INDEX IF NOT EXISTS events_file ON events (file, kind);
CREATE INDEX IF NOT EXISTS events_at ON events (at);
CREATE TABLE IF NOT EXISTS sessions (
  session   INTEGER PRIMARY KEY,
  started   REAL NOT NULL,
  last_at   REAL NOT NULL,
  ended_by  TEXT,                   -- close, idle, or NULL while it lasts
  open      TEXT NOT NULL DEFAULT '[]'
);
-- The last resolved state of each file in each tier: what the next diff is computed against.
CREATE TABLE IF NOT EXISTS event_state (
  file    TEXT NOT NULL,
  tier    TEXT NOT NULL,
  event   INTEGER,
  symbols TEXT NOT NULL,            -- [[symbol, kind, line], ...]
  edges   TEXT NOT NULL,            -- [signature, ...]
  -- the certified certainty of each edge whose certification differs from Jedi's own answer, {signature: [resolution,
  -- note]}, with null for an edge added since the last certification; NULL until the file is first certified
  certainty TEXT,
  PRIMARY KEY (file, tier)
);
"""

# Columns added after the first version of the log, for an index made before them: (table, column, type).
COLUMNS_ADDED = (("events", "certainty_changed", "TEXT"), ("events", "certainty_counts", "TEXT"),
                 ("events", "cause", "INTEGER"), ("event_state", "certainty", "TEXT"))
MARKS = ("ready", "saved_file", "sync_done", "failed", "evidence_done", "flow_done", "value_flow_parity")      # timing marks: no session, no facts
RESOLVED = ("resolved", "saved", "dependent", "deleted", "indexed")
# A file's certainty moved by certification over the repository after another file's change (or the environment's):
# the edges stayed, so it is not a resolved stage of this file, and not the person's change.
RECERTIFIED = "recertified"
PERSON = ("resolved", "saved", "deleted", "indexed")       # a change the person made (a dependent is not)
EDGE_SAMPLE = 50


def _env_number(name: str, default: float) -> float:
    """The environment variable read as a float, or the default when it is unset or not a number."""
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def edge_signature(edge: Dict) -> str:
    """An edge without its position: moving a call down a line is not a change to what it calls. The answer before
    certification is used, so a certification rule lifted elsewhere does not read as this file's change."""
    return "\x1f".join([edge["kind"], edge.get("subject") or "", edge.get("name") or "", edge.get("target") or "",
                        edge.get("resolution") or ""])


def describe_edge(signature: str) -> str:
    kind, subject, name, target, resolution = signature.split("\x1f")
    where = subject or "module level"
    return f"{kind} {name or '?'} in {where} -> {target or 'unresolved'} ({resolution})"


def _parent(symbol: str) -> str:
    return symbol.rsplit(".", 1)[0]


def _under(symbol: str, names: Iterable[str]) -> bool:
    return any(symbol == n or symbol.startswith(n + ".") for n in names)


def _outermost(names: Iterable[str]) -> List[str]:
    names = set(names)
    return sorted(n for n in names if not any(n.startswith(m + ".") for m in names if m != n))


def _rename(name: str, renames: Dict[str, str]) -> str:
    for old, new in renames.items():
        if name == old or name.startswith(old + "."):
            return new + name[len(old):]
    return name


def _through(signature: str, renames: Dict[str, str]) -> str:
    """An edge signature with its subject and target under their new names."""
    kind, subject, name, target, resolution = signature.split("\x1f")
    return "\x1f".join([kind, _rename(subject, renames) if subject else "", name,
                        _rename(target, renames) if target else "", resolution])


def diff(before: Tuple[list, list], after: Tuple[list, list]) -> Dict:
    """Symbols added, removed and renamed, and edges changed, from one state of a file to the next. A rename is a
    symbol gone and one new of the same kind in the same scope, on the same line, or the only such pair in that scope;
    what was inside it moves with it, and the edges through it are compared under the new name. A symbol added or
    removed is listed without what it holds (its parameters, its methods)."""
    old_symbols = {s[0]: (s[1], s[2]) for s in before[0]}
    new_symbols = {s[0]: (s[1], s[2]) for s in after[0]}
    gone = set(old_symbols) - set(new_symbols)
    new = set(new_symbols) - set(old_symbols)
    renames: Dict[str, str] = {}
    # outermost first: a function's rename carries its parameters, which are not paired on their own
    for old in sorted(gone, key=lambda s: (s.count("."), old_symbols[s][1], s)):
        if _under(old, renames):
            continue
        kind, line = old_symbols[old]
        same_scope = [n for n in new if new_symbols[n][0] == kind and _parent(n) == _parent(old)
                      and not _under(n, renames.values())]
        rivals = [g for g in gone if old_symbols[g][0] == kind and _parent(g) == _parent(old) and not _under(g, renames)]
        match = [n for n in same_scope if new_symbols[n][1] == line]
        pick = match[0] if len(match) == 1 else (same_scope[0] if len(same_scope) == 1 and len(rivals) == 1 else None)
        if pick is not None:
            renames[old] = pick
    # what a renamed symbol held moves with it
    for old, newname in renames.items():
        for symbol in list(gone):
            if symbol == old or symbol.startswith(old + "."):
                moved = newname + symbol[len(old):]
                if moved in new:
                    gone.discard(symbol)
                    new.discard(moved)
        gone.discard(old)
        new.discard(newname)
    added, removed = _outermost(new), _outermost(gone)

    old_edges = {_through(e, renames) for e in before[1]}
    new_edges = set(after[1])
    edges_added, edges_removed = sorted(new_edges - old_edges), sorted(old_edges - new_edges)
    # the symbols whose own relationships changed, but not those already listed as added, removed or renamed
    listed = set(added) | set(removed) | set(renames.values())
    subjects = {e.split("\x1f")[1] for e in edges_added + edges_removed}
    touched = sorted(s for s in subjects if s and not _under(s, listed))
    return {"added": added, "removed": removed, "renamed": sorted([o, n] for o, n in renames.items()),
            "touched": touched, "edges_added": edges_added, "edges_removed": edges_removed}


# -- certainty
CERTAINTY_ORDER = {"unknown": 0, "heuristic": 1, "semantic": 2}
# The app's words for each certainty (CERTAINTY_LABEL in Journeyman).
CERTAINTY_WORDS = {"semantic": "certain", "heuristic": "likely", "unknown": "can't tell"}
# A certified edge whose answer is not Jedi's own: what `store.certify` reset it from. A syntax stage's `pending` note is
# not certification, and an entry point's binding is the note certification starts from.
EXCEPTIONS = """
SELECT file, kind, subject, name, raw_target, raw_resolution, resolution, note FROM edges
WHERE tier = ? AND (resolution IS NOT raw_resolution OR note IS NOT (CASE WHEN via = 'entry_point' THEN via_binding END))
  AND (note IS NULL OR note NOT LIKE 'pending:%')
"""


def _weaker(a: Tuple, b: Tuple) -> bool:
    """Whether certainty `a` (resolution, note) is less certain than `b`, or as certain with a reason that sorts first:
    of the sites one edge signature stands for, the least certain speaks for it."""
    return (CERTAINTY_ORDER.get(a[0], 0), a[1] or "") < (CERTAINTY_ORDER.get(b[0], 0), b[1] or "")


def _carry(before: Optional[Tuple], after_edges: List[str], renamed: List[list]) -> Optional[Dict]:
    """A file's certainty as last certified, carried to its new edges until certification runs again: an edge that was
    there (under a rename, as the diff compares them) keeps what it had, and one that is new is null, taken as it comes
    at the next certification and not called a change. None when the file was never certified."""
    if before is None or len(before) < 3 or before[2] is None:
        return None
    renames = {old: new for old, new in renamed}
    old = {_through(s, renames): v for s, v in before[2].items()}
    had = {_through(s, renames) for s in before[1]}
    return {s: old[s] for s in after_edges if s in old} | {s: None for s in after_edges if s not in had}


def certainty_change(signature: str, was: Tuple, now: Tuple) -> Dict:
    """One edge's certainty moved: the edge (Jedi's own target), before and after, each side's note, and the reason,
    which is the note of the less certain side (the rule that now applies, or the one lifted)."""
    kind, subject, name, target, _ = signature.split("\x1f")
    lower = CERTAINTY_ORDER.get(now[0], 0) - CERTAINTY_ORDER.get(was[0], 0)
    direction = "less_certain" if lower < 0 else "more_certain" if lower > 0 else "reason_only"
    if direction == "reason_only" and _contested(now) != _contested(was):
        direction = "contested" if _contested(now) else "uncontested"
    reason = (now[1] if direction not in ("more_certain", "uncontested") else was[1]) or was[1] or now[1]
    return {"kind": kind, "subject": subject or None, "name": name or None, "target": target or None,
            "from": was[0], "to": now[0], "from_note": was[1], "to_note": now[1], "reason": reason,
            "direction": direction}


def value_call_change(signature: str, was: Tuple[str, str], now: Tuple[str, str]) -> Dict:
    """One call through a value's certainty moved (valueflow.call_states): in the shape certainty_change gives an edge,
    with value flow's words (certain, likely, unknown) and its reason, which is the less certain side's."""
    from contextcloud.certainty import rank
    _kind, caller, callee, _form, _n = signature.split("\x1f")
    lower = rank(now[0]) - rank(was[0])
    direction = "less_certain" if lower < 0 else "more_certain" if lower > 0 else "reason_only"
    reason = (was[1] if direction == "more_certain" else now[1]) or None
    if reason == "none":
        reason = was[1] if was[1] != "none" else None
    return {"kind": "value_call", "subject": caller or None, "name": callee, "target": None, "from": was[0],
            "to": now[0], "from_note": was[1], "to_note": now[1], "reason": reason, "direction": direction}


def _contested(pair: Tuple) -> bool:
    return pair[0] == "semantic" and bool(pair[1]) and pair[1].startswith("contested:")


CONTEST_KEYS = ("contested", "uncontested")


def _trim(counts: Dict[str, int]) -> Dict[str, int]:
    """Certainty counts with the contest directions only when there are any: the three directions are always there, so
    an answer without another engine reads as it did before contested existed."""
    return {k: v for k, v in counts.items() if k not in CONTEST_KEYS or v}


def _counts(changes: List[Dict]) -> Dict[str, int]:
    counts = {"less_certain": 0, "more_certain": 0, "reason_only": 0, "contested": 0, "uncontested": 0}
    for change in changes:
        counts[change["direction"]] += 1
    return _trim(counts)


def _empty(d: Optional[Dict]) -> bool:
    return d is None or not (d["added"] or d["removed"] or d["renamed"] or d["edges_added"] or d["edges_removed"])


Facts = Tuple[list, list]     # (symbols as (symbol, kind, line, ...), edges as dicts)


class EventLog:
    """Writes the log through one connection. `clock` gives the wall time of an event (a scripted session sets it)."""

    def __init__(self, db: sqlite3.Connection, gap: Optional[float] = None, max_events: Optional[int] = None,
                 max_age_days: Optional[float] = None) -> None:
        self.db = db
        self.gap = _env_number("CONTEXTCLOUD_SESSION_GAP", 1800) if gap is None else gap
        self.max_events = int(_env_number("CONTEXTCLOUD_EVENTS_MAX", 50000)) if max_events is None else max_events
        self.max_age_days = _env_number("CONTEXTCLOUD_EVENTS_DAYS", 30) if max_age_days is None else max_age_days
        self.clock: Callable[[], float] = time.time
        # The resolved stages written since certification last ran, by (file, tier): the events a certainty change in
        # their own file belongs to, and the first person's change of them, the cause of the changes in other files.
        self._stage: Dict[Tuple[str, str], Optional[int]] = {}
        self._cause: Optional[int] = None
        # (file, tier) resolved since its certainty was last compared (`recertified`), whichever tiers that pass took
        self._unsettled: Set[Tuple[str, str]] = set()
        # (file, tier) whose other engines' answers are still to come after a save (edge_evidence.py): their contest
        # status is not compared until they arrive, so a call is never logged as uncontested only because they are late
        self.evidence_pending: set = set()
        for table, column, kind in COLUMNS_ADDED:
            if column not in {row[1] for row in db.execute(f"PRAGMA table_info({table})")}:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")

    # -- sessions
    def _session(self, kind: str, file: str, at: float) -> int:
        row = self.db.execute("SELECT session, last_at, ended_by, open FROM sessions ORDER BY session DESC LIMIT 1"
                              ).fetchone()
        if row is None or row[2] is not None or at - row[1] > self.gap:
            opened = json.loads(row[3]) if row is not None and row[2] is None else []
            if row is not None and row[2] is None:
                self.db.execute("UPDATE sessions SET ended_by = 'idle' WHERE session = ?", (row[0],))
            session = (row[0] if row else 0) + 1
            self.db.execute("INSERT INTO sessions (session, started, last_at, open) VALUES (?, ?, ?, ?)",
                            (session, at, at, json.dumps(opened)))
        else:
            session, opened = row[0], json.loads(row[3])
        before = list(opened)
        if kind == "opened" and file not in opened:
            opened.append(file)
        elif kind == "closed" and file in opened:
            opened.remove(file)
        ended = "close" if kind == "closed" and before and not opened else None
        if opened != before or ended:
            self.db.execute("UPDATE sessions SET last_at = ?, open = ?, ended_by = ? WHERE session = ?",
                            (at, json.dumps(sorted(opened)), ended, session))
        else:
            self.db.execute("UPDATE sessions SET last_at = ? WHERE session = ?", (at, session))
        return session

    # -- states
    def _state(self, file: str, tier: str) -> Optional[tuple]:
        """(symbols, edges, certainty) as last resolved, or None."""
        row = self.db.execute("SELECT symbols, edges, certainty FROM event_state WHERE file = ? AND tier = ?",
                              (file, tier)).fetchone()
        return (json.loads(row[0]), json.loads(row[1]), json.loads(row[2]) if row[2] else None) if row else None

    def forget(self, file: str, tier: str) -> None:
        self.db.execute("DELETE FROM event_state WHERE file = ? AND tier = ?", (file, tier))

    def stored_facts(self, file: str, tier: str) -> Facts:
        """A file's facts as the index holds them, before certification: for a stage that copied facts rather than
        resolving them."""
        symbols = self.db.execute("SELECT symbol, symbol_kind, line FROM symbols WHERE file = ? AND tier = ?",
                                  (file, tier)).fetchall()
        edges = [{"kind": k, "subject": s, "name": n, "target": t, "resolution": r} for k, s, n, t, r in self.db.execute(
            "SELECT kind, subject, name, raw_target, raw_resolution FROM edges WHERE file = ? AND tier = ?", (file, tier))]
        return symbols, edges

    # -- writing
    def record(self, kind: str, file: str = "", tier: Optional[str] = None, revision: Optional[int] = None,
               version: Optional[int] = None, serial: Optional[int] = None, text: Optional[str] = None,
               sha256: Optional[str] = None, size: Optional[int] = None, error_nodes: Optional[int] = None,
               facts: Optional[Facts] = None, new_file: bool = False, only_if_changed: bool = False,
               detail: Union[None, str, Callable[[], str]] = None) -> Optional[int]:
        """One event, in its own transaction. With `facts` at a resolved stage, the diff against the file's last
        resolved state in `tier` is computed and that state replaced. `new_file`: the file was not in the saved tier
        before, so having no state means everything in it is new, not a first reading. `only_if_changed`: no row when
        the diff is empty (a dependent read again to the same facts), though the state is still kept."""
        import hashlib
        at = self.clock()
        if text is not None:
            data = text.encode()
            sha256 = sha256 or hashlib.sha256(data).hexdigest()
            size = len(data) if size is None else size
        with self.db:
            # One writer at a time from here: the session row is read and then written, and two connections (the
            # worker's syntax and resolution threads) may log at once.
            if not self.db.in_transaction:
                self.db.execute("BEGIN IMMEDIATE")
            change, state = None, None
            if kind in RESOLVED and tier is not None:
                before = self._state(file, tier)
                if before is None and tier == "working":
                    before = self._state(file, "saved")
                if kind == "deleted":
                    after: Facts = ([], [])
                    change = diff(before, after) if before is not None else None
                    self.forget(file, tier)
                else:
                    # the `flows` records say where values come from, not what a site names: no edge of the diff
                    after = ([list(s[:3]) for s in facts[0]],
                             sorted({edge_signature(e) for e in facts[1] if e["kind"] != "flows"})) \
                        if facts is not None else ([], [])
                    if before is None and (new_file or (tier == "working" and kind != "indexed" and not self.db.execute(
                            "SELECT 1 FROM files WHERE file = ? AND tier = 'saved'", (file,)).fetchone())):
                        before = ([], [])
                    change = diff(before, after) if before is not None else None
                    state = after + (_carry(before, after[1], change["renamed"] if change else []),)
                self._stage.setdefault((file, tier), None)
                self._unsettled.add((file, tier))
            if only_if_changed and _empty(change):
                if state is not None:
                    self._keep(file, tier, None, state)
                return None
            session = None if kind in MARKS else self._session(kind, file, at)
            if kind == "closed":
                self.forget(file, "working")
            values = (session, kind, file, tier, revision, version, serial, at, time.monotonic(), sha256, size,
                      error_nodes)
            if change is not None:
                values += (json.dumps(change["added"]), json.dumps(change["removed"]), json.dumps(change["renamed"]),
                           json.dumps(change["touched"]), len(change["edges_added"]), len(change["edges_removed"]),
                           json.dumps({"added": [describe_edge(e) for e in change["edges_added"][:EDGE_SAMPLE]],
                                       "removed": [describe_edge(e) for e in change["edges_removed"][:EDGE_SAMPLE]]}))
            else:
                values += (None,) * 7
            values += (detail() if callable(detail) else detail,)
            event = self.db.execute("INSERT INTO events (session, kind, file, tier, revision, version, serial, at, clock,"
                                    " sha256, size, error_nodes, added, removed, renamed, touched, edges_added,"
                                    " edges_removed, edges, detail) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
                                    " ?, ?, ?, ?, ?)", values).lastrowid
            if state is not None:
                self._keep(file, tier, event, state)
            if kind in RESOLVED and tier is not None:
                self._stage[(file, tier)] = int(event)
                if self._cause is None and kind in PERSON:
                    self._cause = int(event)
            elif kind == "closed" and self._cause is None:
                self._cause = int(event)
            return int(event)

    def _keep(self, file: str, tier: str, event: Optional[int], state: tuple) -> None:
        certainty = state[2] if len(state) > 2 else None
        self.db.execute("INSERT OR REPLACE INTO event_state VALUES (?, ?, ?, ?, ?, ?)",
                        (file, tier, event, json.dumps(state[0]), json.dumps(state[1]),
                         None if certainty is None else json.dumps(certainty, sort_keys=True)))

    def _rows(self, sql: str, tier: str, only: Optional[Set[str]]) -> list:
        """A query over one tier (`WHERE tier = ?` its last clause), restricted to the files `only` when given."""
        if only is None:
            return self.db.execute(sql, (tier,)).fetchall()
        rows, files = [], sorted(only)
        for at in range(0, len(files), 800):
            part = files[at:at + 800]
            rows += self.db.execute(f"{sql} AND file IN ({','.join('?' * len(part))})", (tier, *part)).fetchall()
        return rows

    def recertified(self, tiers: Iterable[str], detail: Optional[str] = None,
                    changed: Optional[Dict[str, Optional[Iterable[str]]]] = None) -> List[Dict]:
        """After certification: each file's certified edges against its certainty as last certified, matched on the
        signature the diff uses. Certification runs over the whole repository, so a change in one file moves the
        certainty of edges in others whose lines did not change (a patch, an override, a rebinding, a package gone).
        A move in a file resolved in this stage is put on that file's own event; one in any other file is a
        `recertified` event for that file, whose `cause` is the stage's first change by the person (or the close that
        lifted a buffer's patch). An edge added since the last certification, and a file never certified before (a
        first reading, an index made before this), take their certainty as it comes: not a change. A buffer whose
        resolution is still pending (its syntax stage) is compared at its resolution. Returns the changes, each with
        its file, tier and the event it is on.

        A file's certainty can only have moved if its edges were written since it was last compared: by a resolved
        stage of its own (kept in `_unsettled` until compared), by certification (`changed`: per tier, the files whose
        edges certification wrote since the last pass, `store.changed_by_certification`; None for a tier when a full
        certification wrote every file's), or by another engine's answers arriving (the caller adds those files to
        `changed`). Only those files are read; with no `changed`, or CONTEXTCLOUD_RECERTIFY=all, every file of the tier
        is, as before, with the same events either way (tests/test_edit_log_restricted.py)."""
        stage, cause = self._stage, self._cause
        self._stage, self._cause = {}, None
        # the stage stays known to value flow's pass, which runs after this one (value_calls_moved)
        self._last_stage = {key: event for key, event in stage.items() if event is not None}
        self._last_cause = cause
        if os.environ.get("CONTEXTCLOUD_RECERTIFY") == "all":
            changed = None
        found: List[Dict] = []
        with self.db:
            if not self.db.in_transaction:
                self.db.execute("BEGIN IMMEDIATE")
            for tier in tiers:
                only: Optional[Set[str]] = None
                if changed is not None and changed.get(tier) is not None:
                    only = set(changed[tier]) | {file for file, t in self._unsettled if t == tier}
                self._unsettled = {(file, t) for file, t in self._unsettled if t != tier}
                current: Dict[str, Dict[str, Tuple]] = {}
                found_pairs = [("\x1f".join([kind, subject or "", name or "", target or "", raw or ""]), file,
                                (resolution, note))
                               for file, kind, subject, name, target, raw, resolution, note in self._rows(
                                   EXCEPTIONS, tier, only)]
                # a certain call another engine contests, as `semantic` with its `contested:` note (edge_evidence.py)
                from contextcloud.edge_evidence import contested_pairs
                found_pairs += [(signature, file, pair) for file, signature, pair in contested_pairs(self.db, tier, only)]
                for signature, file, pair in found_pairs:
                    held = current.setdefault(file, {})
                    if signature not in held or _weaker(pair, held[signature]):
                        held[signature] = pair
                pending = {row[0] for row in self._rows(
                    "SELECT DISTINCT file FROM edges WHERE tier = ? AND note LIKE 'pending:%'", tier, only)} \
                    if tier == "working" else set()
                for file, stored in self._rows("SELECT file, certainty FROM event_state WHERE tier = ?", tier, only):
                    if file in pending:
                        continue
                    now = current.get(file, {})
                    old = json.loads(stored) if stored is not None else None
                    if (file, tier) in self.evidence_pending and old:
                        # its other engines' answers are still to come: a contest it had stands until they arrive
                        now = dict(now)
                        for signature, was in old.items():
                            if was and _contested(tuple(was)) and signature not in now:
                                now[signature] = tuple(was)
                    keep = {s: list(v) for s, v in sorted(now.items())}
                    if old == keep:
                        continue
                    changes = []
                    for signature in sorted(set(old or {}) | set(now)) if old is not None else ():
                        if signature in old and old[signature] is None:
                            continue
                        raw = (signature.rsplit("\x1f", 1)[1], None)
                        was = tuple(old[signature]) if signature in old else raw
                        is_ = now.get(signature, raw)
                        if was != is_:
                            changes.append(certainty_change(signature, was, is_))
                    self.db.execute("UPDATE event_state SET certainty = ? WHERE file = ? AND tier = ?",
                                    (json.dumps(keep, sort_keys=True), file, tier))
                    if not changes:
                        continue
                    own = stage.get((file, tier))
                    listed = json.dumps(changes[:EDGE_SAMPLE])
                    counts = json.dumps(_counts(changes))
                    if own is not None:
                        self.db.execute("UPDATE events SET certainty_changed = ?, certainty_counts = ? WHERE event = ?",
                                        (listed, counts, own))
                        event = own
                    else:
                        at = self.clock()
                        # in the session of the change that caused it, which a close may just have ended
                        # and at its revision, so "what changed since N" finds it though this file was not written
                        row = self.db.execute("SELECT session, revision FROM events WHERE event = ?", (cause,)
                                              ).fetchone() if cause is not None else None
                        session = row[0] if row and row[0] is not None else self._session(RECERTIFIED, file, at)
                        revision = (row[1],) if row and row[1] is not None else self.db.execute(
                            "SELECT max(revision) FROM revisions").fetchone()
                        event = int(self.db.execute(
                            "INSERT INTO events (session, kind, file, tier, revision, at, clock, certainty_changed,"
                            " certainty_counts, cause, detail) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (session, RECERTIFIED, file, tier, revision[0] if revision else None, at, time.monotonic(),
                             listed, counts, cause, detail)).lastrowid)
                    found += [dict(c, file=file, tier=tier, event=event, cause=own or cause) for c in changes]
        return found

    def value_calls_moved(self, tier: str, before: Dict[str, Dict[str, Tuple[str, str]]],
                          after: Dict[str, Dict[str, Tuple[str, str]]], detail: Optional[str] = None) -> List[Dict]:
        """After value flow derived a tier again (WP9): each call through a value whose certainty or reason moved while
        the call stayed (matched by valueflow.call_states' signature), recorded as certification's moves are: on the
        file's own event when the stage that preceded it resolved that file, else on a `recertified` event for the file
        whose cause is the stage's first change by the person. A call that is new or gone is the diff's, not a move;
        a buffer whose resolution is pending is compared at its resolution. Each change has kind `value_call`, the
        caller as its subject, the callee as written as its name, and from and to in value flow's words."""
        stage, cause = getattr(self, "_last_stage", {}), getattr(self, "_last_cause", None)
        pending = {row[0] for row in self.db.execute(
            "SELECT DISTINCT file FROM edges WHERE tier = 'working' AND note LIKE 'pending:%'")} if tier == "working" else set()
        found: List[Dict] = []
        with self.db:
            if not self.db.in_transaction:
                self.db.execute("BEGIN IMMEDIATE")
            for file in sorted(set(before) | set(after)):
                if file in pending:
                    continue
                old, now = before.get(file, {}), after.get(file, {})
                changes = []
                for signature in sorted(set(old) & set(now)):
                    if old[signature] != now[signature]:
                        changes.append(value_call_change(signature, old[signature], now[signature]))
                if not changes:
                    continue
                own = stage.get((file, tier))
                listed, counts = changes[:EDGE_SAMPLE], _counts(changes)
                if own is not None:
                    row = self.db.execute("SELECT certainty_changed, certainty_counts FROM events WHERE event = ?",
                                          (own,)).fetchone()
                    had = _loads(row[0]) if row else []
                    had_counts = json.loads(row[1]) if row and row[1] else {}
                    merged = {k: had_counts.get(k, 0) + counts.get(k, 0) for k in set(had_counts) | set(counts)}
                    self.db.execute("UPDATE events SET certainty_changed = ?, certainty_counts = ? WHERE event = ?",
                                    (json.dumps((had + listed)[:EDGE_SAMPLE]), json.dumps(_trim(dict(
                                        {"less_certain": 0, "more_certain": 0, "reason_only": 0}, **merged))), own))
                    event = own
                else:
                    at = self.clock()
                    row = self.db.execute("SELECT session, revision FROM events WHERE event = ?", (cause,)
                                          ).fetchone() if cause is not None else None
                    session = row[0] if row and row[0] is not None else self._session(RECERTIFIED, file, at)
                    revision = (row[1],) if row and row[1] is not None else self.db.execute(
                        "SELECT max(revision) FROM revisions").fetchone()
                    event = int(self.db.execute(
                        "INSERT INTO events (session, kind, file, tier, revision, at, clock, certainty_changed,"
                        " certainty_counts, cause, detail) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (session, RECERTIFIED, file, tier, revision[0] if revision else None, at, time.monotonic(),
                         json.dumps(listed), json.dumps(counts), cause, detail or "value flow derived again")).lastrowid)
                found += [dict(c, file=file, tier=tier, event=event, cause=own or cause) for c in changes]
        return found

    # -- retention
    def prune(self, now: Optional[float] = None) -> int:
        """Keep at most `max_events` rows, none older than `max_age_days`, and the sessions that still have an event.
        The newest revision pruned is kept in `meta`, so an answer about older revisions says it is incomplete."""
        now = self.clock() if now is None else now
        with self.db:
            cut = 0
            if self.max_events and self.max_events > 0:
                row = self.db.execute("SELECT event FROM events ORDER BY event DESC LIMIT 1 OFFSET ?",
                                      (self.max_events,)).fetchone()
                cut = row[0] if row else 0
            if self.max_age_days and self.max_age_days > 0:
                row = self.db.execute("SELECT max(event) FROM events WHERE at < ?",
                                      (now - self.max_age_days * 86400,)).fetchone()
                cut = max(cut, row[0] or 0)
            if not cut:
                return 0
            revision = self.db.execute("SELECT max(revision) FROM events WHERE event <= ?", (cut,)).fetchone()[0]
            removed = self.db.execute("DELETE FROM events WHERE event <= ?", (cut,)).rowcount
            self.db.execute("DELETE FROM sessions WHERE session < (SELECT min(session) FROM events)")
            if revision is not None:
                self.db.execute("INSERT OR REPLACE INTO meta VALUES ('events_pruned_revision', "
                                "CAST(max(?, COALESCE((SELECT value FROM meta WHERE key = 'events_pruned_revision'), 0))"
                                " AS TEXT))", (revision,))
            return removed


# -- reading
CHANGED_SINCE = """
WITH ev AS (
  SELECT event, file, tier, added, removed, renamed, touched, edges_added, edges_removed, certainty_counts FROM events
  WHERE revision > :revision AND kind IN ('resolved', 'saved', 'deleted', 'indexed', 'dependent', 'recertified')
    AND (added IS NOT NULL OR certainty_counts IS NOT NULL) AND (:tier IS NULL OR tier = :tier)
), touched AS (
  SELECT event, file, tier, 'added' AS action, j.value AS symbol, NULL AS old FROM ev, json_each(ev.added) j
  UNION ALL SELECT event, file, tier, 'removed', j.value, NULL FROM ev, json_each(ev.removed) j
  UNION ALL SELECT event, file, tier, 'renamed', json_extract(j.value, '$[1]'), json_extract(j.value, '$[0]')
            FROM ev, json_each(ev.renamed) j
  UNION ALL SELECT event, file, tier, 'renamed_away', json_extract(j.value, '$[0]'), NULL FROM ev, json_each(ev.renamed) j
  UNION ALL SELECT event, file, tier, 'changed', j.value, NULL FROM ev, json_each(ev.touched) j
), ranked AS (
  SELECT file, tier, symbol, action, old, event,
         FIRST_VALUE(action) OVER (PARTITION BY file, tier, symbol ORDER BY event) AS first_action,
         FIRST_VALUE(old) OVER (PARTITION BY file, tier, symbol ORDER BY event) AS first_old,
         ROW_NUMBER() OVER (PARTITION BY file, tier, symbol ORDER BY event DESC) AS last
  FROM touched
), edges AS (
  SELECT file, tier, COALESCE(sum(edges_added), 0) AS added, COALESCE(sum(edges_removed), 0) AS removed,
         count(*) AS events, max(event) AS event,
         COALESCE(sum(json_extract(certainty_counts, '$.less_certain')), 0) AS less_certain,
         COALESCE(sum(json_extract(certainty_counts, '$.more_certain')), 0) AS more_certain,
         COALESCE(sum(json_extract(certainty_counts, '$.reason_only')), 0) AS reason_only,
         COALESCE(sum(json_extract(certainty_counts, '$.contested')), 0) AS contested,
         COALESCE(sum(json_extract(certainty_counts, '$.uncontested')), 0) AS uncontested
  FROM ev GROUP BY file, tier
)
SELECT 'symbol' AS row, file, tier, symbol,
       CASE WHEN first_action = 'added' AND action <> 'removed' THEN 'added'
            -- renamed from a name that was itself new since N: new since N
            WHEN first_action = 'renamed' AND action <> 'removed' AND EXISTS (
                 SELECT 1 FROM ranked r WHERE r.file = ranked.file AND r.tier IS ranked.tier AND r.symbol = ranked.first_old
                 AND r.first_action = 'added') THEN 'added'
            WHEN first_action = 'renamed' AND action <> 'removed' THEN 'renamed'
            ELSE action END AS action,
       CASE WHEN first_action = 'renamed' AND NOT EXISTS (
                 SELECT 1 FROM ranked r WHERE r.file = ranked.file AND r.tier IS ranked.tier AND r.symbol = ranked.first_old
                 AND r.first_action = 'added') THEN first_old END AS old, event, NULL, NULL, NULL, NULL, NULL, NULL, NULL,
       (SELECT CAST(value AS INTEGER) FROM meta WHERE key = 'events_pruned_revision') AS pruned
FROM ranked WHERE last = 1 AND action <> 'renamed_away' AND NOT (first_action = 'added' AND action = 'removed')
UNION ALL
SELECT 'edges', file, tier, NULL, NULL, NULL, event, added, removed, less_certain, more_certain, reason_only,
       contested, uncontested, (SELECT CAST(value AS INTEGER) FROM meta WHERE key = 'events_pruned_revision')
FROM edges
ORDER BY 7
"""


def changed_since(db: sqlite3.Connection, revision: int, tier: Optional[str] = None) -> Dict:
    """What changed after revision N, in one query: per file and tier, each symbol's net change (added, removed,
    renamed from its first name, or `changed`: its relationships), the edges added and removed, and the certainty
    changes (`certainty`: how many edges certification made less certain, more certain, or as certain for another
    reason, in this file, whichever file's change caused them). A symbol added and removed again after N is not listed.
    `complete` is false when the log was pruned past N."""
    files: Dict[Tuple[str, str], Dict] = {}
    rows = db.execute(CHANGED_SINCE, {"revision": revision, "tier": tier}).fetchall()
    pruned = rows[0][-1] if rows else None
    for row, file, tier_, symbol, action, old, event, added, removed, less, more, other, contested, uncontested, _ in rows:
        entry = files.setdefault((file, tier_), {"file": file, "tier": tier_, "symbols": [], "edges_added": 0,
                                                 "edges_removed": 0, "certainty": {"less_certain": 0, "more_certain": 0,
                                                                                   "reason_only": 0}})
        if row == "symbol":
            entry["symbols"].append({"symbol": symbol, "action": action, **({"from": old} if old else {})})
        else:
            entry["edges_added"], entry["edges_removed"] = added, removed
            entry["certainty"] = _trim({"less_certain": less, "more_certain": more, "reason_only": other,
                                        "contested": contested, "uncontested": uncontested})
    if not rows:
        row = db.execute("SELECT value FROM meta WHERE key = 'events_pruned_revision'").fetchone()
        pruned = int(row[0]) if row else None
    return {"since": revision, "complete": pruned is None or pruned <= revision,
            "files": sorted(files.values(), key=lambda f: (f["file"], f["tier"] or ""))}


def _loads(value: Optional[str]) -> list:
    return json.loads(value) if value else []


def timeline(db: sqlite3.Connection, sessions: Optional[List[int]] = None) -> Dict:
    """The sessions in the log (or those asked for), each with its events in order and the facts a person asks of it:
    the symbols changed with the event of each first change, the renames, what was created in a buffer and no save
    wrote, and the churn by file (the person's change events: a resolved buffer, a save, a deletion or a full index
    whose diff is not empty)."""
    db.row_factory = sqlite3.Row
    try:
        known = db.execute("SELECT session, started, last_at, ended_by FROM sessions ORDER BY session").fetchall()
        if sessions is not None:
            known = [s for s in known if s["session"] in sessions]
        out = []
        for s in known:
            rows = db.execute("SELECT * FROM events WHERE session = ? ORDER BY event", (s["session"],)).fetchall()
            out.append(_session_facts(s, [dict(r) for r in rows]))
    finally:
        db.row_factory = None
    churn: Dict[str, int] = {}
    for s in out:
        for file, count in s["churn"].items():
            churn[file] = churn.get(file, 0) + count
    return {"sessions": out, "churn": churn, "most_churn": _most(churn)}


def _most(churn: Dict[str, int]) -> Optional[str]:
    return min(churn, key=lambda f: (-churn[f], f)) if churn else None


def _session_facts(session, rows: List[Dict]) -> Dict:
    file_of = {row["event"]: row["file"] for row in rows}
    certainty: List[Dict] = []
    certainty_counts = {"less_certain": 0, "more_certain": 0, "reason_only": 0}
    changed: Dict[str, int] = {}
    renamed: List[list] = []
    churn: Dict[str, int] = {}
    in_buffer: Dict[str, int] = {}
    events = []
    for row in rows:
        added, removed, renames, touched = (_loads(row[k]) for k in ("added", "removed", "renamed", "touched"))
        has_diff = row["added"] is not None and bool(added or removed or renames or row["edges_added"]
                                                     or row["edges_removed"])
        person = row["kind"] in PERSON and has_diff
        if person:
            churn[row["file"]] = churn.get(row["file"], 0) + 1
            for symbol in added + [new for _, new in renames] + removed + touched:
                changed.setdefault(symbol, row["event"])
            for old, new in renames:
                if [old, new] not in [r[:2] for r in renamed]:
                    renamed.append([old, new, row["event"]])
            if row["tier"] == "working":
                for symbol in added + [new for _, new in renames]:
                    in_buffer.setdefault(symbol, row["event"])
                for symbol in removed + [old for old, _ in renames]:
                    in_buffer.pop(symbol, None)
            else:
                for symbol in added + [new for _, new in renames]:
                    in_buffer.pop(symbol, None)
        cause = row.get("cause") if row["kind"] == RECERTIFIED else row["event"]
        moved = [dict(c, file=row["file"], tier=row["tier"], event=row["event"], cause=cause,
                      words=certainty_words(c, file_of.get(cause) if cause != row["event"] else None))
                 for c in _loads(row.get("certainty_changed"))]
        counts = json.loads(row["certainty_counts"]) if row.get("certainty_counts") else None
        certainty += moved
        for key, count in (counts or {}).items():
            certainty_counts[key] = certainty_counts.get(key, 0) + count
        events.append({"event": row["event"], "kind": row["kind"], "file": row["file"], "tier": row["tier"],
                       "at": row["at"], "revision": row["revision"], "version": row["version"],
                       "added": added, "removed": removed, "renamed": renames, "touched": touched,
                       "edges_added": row["edges_added"], "edges_removed": row["edges_removed"],
                       "change": person, "words": words(row["kind"], row["file"], added, removed, renames, touched,
                                                         row["edges_added"], row["edges_removed"], row["detail"],
                                                         row["added"] is not None, moved, file_of.get(cause)),
                       "certainty_changed": moved, "certainty_counts": counts,
                       "cause": cause if row["kind"] == RECERTIFIED else None})
    return {"session": session["session"], "started": session["started"], "ended": session["last_at"],
            "split_by": session["ended_by"], "events": events,
            "changed": [[symbol, event] for symbol, event in sorted(changed.items(), key=lambda kv: (kv[1], kv[0]))],
            "renamed": renamed, "created_unsaved": sorted(in_buffer), "churn": churn, "most_churn": _most(churn),
            "certainty_changed": certainty, "certainty": certainty_counts,
            "certainty_words": certainty_summary(certainty_counts, certainty)}


def _list(names: List[str]) -> str:
    return ", ".join(names[:6]) + (f" and {len(names) - 6} more" if len(names) > 6 else "")


_EDGE_NOUN = {"calls": "call to", "imports": "import of", "references": "read of", "writes_attribute": "write to",
              "inherits": "base", "decorated_by": "decorator", "value_call": "call through the value"}


def _why(note: Optional[str], target: str) -> str:
    """A certification note (`rule: raw X; detail`) in plain words."""
    if not note:
        return ""
    rule, _, rest = note.partition(": ")
    detail = rest.split("; ", 1)[1] if "; " in rest else ("" if rest.startswith("raw ") else rest)
    short = target.rsplit(".", 1)[-1] if target else "it"
    if rule == "patched" and detail.startswith("assigned at "):
        return f"{short} is patched at {detail[len('assigned at '):]}"
    if rule == "overridable" and detail:
        return f"{short} is {detail}"
    if rule == "descriptor":
        return "it reaches the classmethod, staticmethod or property machinery, not the function it wraps"
    if rule == "stale":
        return rest
    return detail or rule


def certainty_words(change: Dict, cause_file: Optional[str] = None) -> str:
    """One certainty change in plain words: `report.summary's call to defects.rate_of went from certain to can't tell:
    rate_of is patched at patch.py:8`, with the file whose change caused it when that is another file."""
    target = change.get("target") or change.get("name") or "?"
    subject = change.get("subject") or "the module"
    edge = f"{subject}'s {_EDGE_NOUN.get(change['kind'], change['kind'])} {target}"
    was, now = CERTAINTY_WORDS.get(change["from"], change["from"]), CERTAINTY_WORDS.get(change["to"], change["to"])
    if change["direction"] in ("contested", "uncontested"):
        said = (change.get("reason") or "contested:").partition(":")[2].strip()
        if change["direction"] == "contested":
            text = f"{edge} is now contested" + (f": {said}" if said else "") + "; Context Cloud's answer stays certain"
        else:
            said = said.replace(" names ", " named ")
            text = f"{edge} is no longer contested" + (f" ({said})" if said else "")
        return text + (f" (after a change in {cause_file})" if cause_file else "")
    why = _why(change.get("reason"), target)
    if change["direction"] == "more_certain":
        lifted = why.replace(" is ", " was ", 1) if " is " in why else why
        text = f"{edge} went from {was} to {now}" + (f": {lifted}, and no longer is" if lifted else "")
    elif change["direction"] == "reason_only":
        text = f"{edge} is still {now}" + (f", now because {why}" if why else ", for another reason")
    else:
        text = f"{edge} went from {was} to {now}" + (f": {why}" if why else "")
    return text + (f" (after a change in {cause_file})" if cause_file else "")


def certainty_summary(counts: Dict[str, int], changes: List[Dict]) -> Optional[str]:
    """The session's certainty changes in one line, or None when there were none."""
    if not any(counts.values()):
        return None
    noun = "calls" if all(c["kind"] == "calls" for c in changes) else "links"
    one = noun[:-1]
    parts = []
    if counts.get("less_certain"):
        n = counts["less_certain"]
        parts.append(f"{n} {one if n == 1 else noun} became less certain")
    if counts.get("more_certain"):
        parts.append(f"{counts['more_certain']} more certain")
    if counts.get("reason_only"):
        n = counts["reason_only"]
        parts.append(f"{n} {'kept its' if n == 1 else 'kept their'} certainty for another reason")
    if counts.get("contested"):
        n = counts["contested"]
        parts.append(f"{n} {one if n == 1 else noun} became contested")
    if counts.get("uncontested"):
        parts.append(f"{counts['uncontested']} no longer contested")
    return "Certainty changes: " + ", ".join(parts) + "."


def words(kind: str, file: str, added: list, removed: list, renamed: list, touched: list, edges_added, edges_removed,
          detail: Optional[str], has_diff: bool, certainty: Optional[List[Dict]] = None,
          cause_file: Optional[str] = None) -> str:
    """One event in plain words."""
    where = {"resolved": "in the editor's buffer", "saved": "on disk", "dependent": "read again after a save",
             "indexed": "at a full index", "deleted": "on disk"}.get(kind, "")
    parts = []
    if added:
        parts.append(f"added {_list(added)}")
    if removed:
        parts.append(f"removed {_list(removed)}")
    if renamed:
        parts.append("renamed " + ", ".join(f"{old} to {new}" for old, new in renamed))
    if touched:
        parts.append(f"changed what {_list(touched)} {'calls or reads' if len(touched) == 1 else 'call or read'}")
    elif (edges_added or edges_removed) and not parts:
        # links inside a symbol listed as added, removed or renamed are that symbol's, and not counted again
        parts.append(f"{(edges_added or 0) + (edges_removed or 0)} links changed")
    moved = [certainty_words(c) for c in (certainty or [])]
    if kind == RECERTIFIED:
        why = f"after a change in {cause_file}" if cause_file else (detail or "after certification")
        where = "in the editor's buffer" if certainty and certainty[0].get("tier") == "working" else "on disk"
        return f"{file} {where}, {why}: " + "; ".join(moved)
    if moved:
        parts += moved
    if kind == "model_verdict":
        # a model's traced verdict at a contested call (model_audit.py): its own words, never a change of certainty
        return detail or f"{file}: a model's verdict at a contested call"
    if kind == "opened":
        return f"opened {file}"
    if kind == "closed":
        return f"closed {file}"
    if kind == "syntax":
        return f"{file}: a line written (syntax read, links pending)"
    if kind == "dropped":
        return f"{file}: a resolution set aside, newer text had arrived"
    if kind == "refused":
        return f"a file outside what the map reads was not indexed ({detail})" if detail else "a file was not indexed"
    if kind == "deleted":
        return f"{file} deleted" + (f": {'; '.join(parts)}" if parts else "")
    if kind == "indexed" and not has_diff:
        return f"{file} read for the first time"
    if not parts:
        return f"{file} {where}: no change to its names or links"
    return f"{file} {where}: " + "; ".join(parts)
