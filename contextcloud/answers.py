"""What a repository's index answers about one name, as plain data and plain text, for any host that embeds it.

    python -m contextcloud.answers index               # bring the index up to date
    python -m contextcloud.answers where NAME          # a dotted name, or a bare one that may match several
    python -m contextcloud.answers search TEXT         # names containing TEXT
    python -m contextcloud.answers timeline [all | SESSION]    # the latest session's changes, in plain words

It runs from the project root, with this package, Jedi and parso on the command's PYTHONPATH only. The files indexed are
the project's own Python, plus its tests, whose calls show what a test reaches; a test's sites are answered apart, as
what tests a name. Every answer keeps the index's discipline: a link is `semantic` (resolved), `heuristic` (inferred)
or `unknown`, with its reason. A certain call another engine resolves to a different target is also `contested`
(edge_evidence.py): its `certainty` stays `semantic`, `contested` carries both answers, why Context Cloud believed its
own and where to trace it, and the terminal shows it with its own word, contested.

Every folder name, test root and skipped path comes from a `Layout` (layout.py). The default `Layout()` keeps its state in
`.contextcloud` and treats `tests/` and files named `test_*.py` or `*_test.py` as tests. A host passes its own.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
import time
from pathlib import Path
from typing import Dict, List

from contextcloud import sourcetext
from contextcloud.edge_evidence import CONTESTED
from contextcloud.layout import Layout, under

DEFAULT_LAYOUT = Layout()
INDEX = DEFAULT_LAYOUT.index_file


# Bump when what the indexer records changes, so an index made by an older version is read again in full.
INDEX_VERSION = 11
# A link a resolver finds carries its reason in `via_binding`; every other note is the index's own.
NOTE = "COALESCE(note, CASE WHEN via = 'link' THEN via_binding END)"


def project_files(root: Path, layout: Layout = DEFAULT_LAYOUT) -> List[str]:
    """The project's Python files that are indexed, as paths from the root."""
    return project_files_and_skipped(root, layout)[0]


def project_files_and_skipped(root: Path, layout: Layout = DEFAULT_LAYOUT) -> tuple:
    """The indexed files and those passed over with a reason (workspace.python_files: a link, a file over the size cap).
    Beside what the workspace module leaves out (links, paths outside the root, `.venv`, caches, hidden folders, what a
    `.gitignore` ignores), the layout's skipped folders and paths are left out here."""
    from contextcloud.workspace import python_files
    return python_files(root, skip_dir=layout.skips_dir, skip_file=layout.skips_file)


def _caches(root: Path, layout: Layout) -> None:
    """Jedi and parso keep their caches in the layout's state folder, so they never write outside the project."""
    import jedi
    import parso.cache
    cache = root / layout.cache_dir
    cache.mkdir(parents=True, exist_ok=True)
    jedi.settings.cache_directory = str(cache / "jedi")
    parso.cache._default_cache_path = cache / "parso"


def index(root: Path, sys_path: tuple = (), layout: Layout = DEFAULT_LAYOUT) -> Dict:
    """Re-read only what changed since the last index: new, edited and deleted files, by content hash, and the files
    whose facts follow from them (the indexer's dependents). When nothing changed the answer comes from the index as it
    is and Jedi is not even loaded: all a `where` or a `search` pays first is reading and hashing the project's files, and
    reading the installed packages' metadata, since an upgraded package changes what the project's calls reach.
    `sys_path` adds folders of installed packages beside the interpreter's own (for tests)."""
    from contextcloud import external
    from contextcloud.store import Store
    t0 = time.time()
    (root / layout.index_file).parent.mkdir(parents=True, exist_ok=True)
    store = Store(root / layout.index_file)
    on_disk, skipped = project_files_and_skipped(root, layout)
    known = dict(store.db.execute("SELECT file, sha256 FROM files WHERE tier = 'saved'").fetchall())
    stored = set(known)
    current = store.db.execute("PRAGMA user_version").fetchone()[0] == INDEX_VERSION
    if not current:
        known = {}    # made by another version of the indexer: every file is read again
    changed = [f for f in on_disk if known.get(f) != _hash(root, f)]
    deleted = sorted(stored - set(on_disk))
    moved: List[str] = []
    described = store.meta().get("environment")
    environment_changed = False
    if current and described and not (changed or deleted):
        found = external.changes(store.db, external.Environment.from_description(json.loads(described), root))
        environment_changed = external.any_change(found)
    if changed or deleted or environment_changed or (current and not described and stored):
        from contextcloud.indexer import Indexer
        _caches(root, layout)
        indexer = Indexer(root, store, sys_path=tuple(sys_path), link_resolvers=layout.link_resolvers or None)
        indexer._disk_files = lambda: on_disk  # the indexer's module list is the indexed files, not every .py on disk
        moved = indexer.sync_saved(changed, deleted, note=layout.event_note)["environment"]["changed"]
    if not current:
        store.db.execute(f"PRAGMA user_version = {INDEX_VERSION}")
    unreadable = sorted(_unread(store.db))
    store.close()
    return {"files": len(on_disk), "changed": len(changed) + len(deleted), "seconds": round(time.time() - t0, 2),
            "unreadable": unreadable, "skipped": skipped, "environment": moved}


def _hash(root: Path, file: str) -> "str | None":
    from contextcloud.workspace import Refused, read
    try:
        return hashlib.sha256(read(root, file).encode()).hexdigest()
    except (Refused, OSError):
        return None


def open_index(root: Path, layout: Layout = DEFAULT_LAYOUT) -> sqlite3.Connection:
    """The layout's index, opened read only, with the `is_test` function the answers' queries sort by."""
    db = sqlite3.connect(f"file:{root / layout.index_file}?mode=ro", uri=True)
    db.create_function("is_test", 1, layout.is_test, deterministic=True)     # for the queries that sort tests last
    return db


def _sites(rows) -> List[Dict]:
    """Sites from rows of (file, line, name, resolution, note), optionally followed by (outside, dist, dist_version): a
    semantic site that leaves the workspace says where it landed and that nothing past it was read."""
    from contextcloud.external import boundary, boundary_note
    out = []
    for row in rows:
        file, line, name, resolution, note = row[:5]
        site = {"file": file, "line": line}
        if name:
            site["name"] = name
        if resolution:
            site["certainty"] = resolution
        if note:
            site["note"] = note
        if len(row) > 5 and row[5] and resolution == "semantic":
            site["outside"] = boundary(*row[5:8])
            site["note"] = boundary_note(*row[5:8])
        out.append(site)
    return out


BOUNDARY = ", outside, dist, dist_version"


def _line_of(root: Path, file: str, line: int) -> str:
    """One line of a workspace file as written, stripped (an import statement, for a note), or empty."""
    try:
        return sourcetext.text(root / file, "replace").splitlines()[line - 1].strip()
    except (OSError, IndexError):
        return ""


def _unread(db: sqlite3.Connection) -> Dict[str, tuple]:
    """Files the map could not read in full: file -> (syntax problems neither parso nor Python's own parser could read
    past, sites the resolver raised on). A site the resolver raised on is `unknown` like a site it cannot follow, and
    without this the file would pass for one whose calls are all unknown."""
    try:
        rows = db.execute("SELECT file, error_nodes, resolver_errors FROM files WHERE tier = 'saved'"
                          " AND (error_nodes > 0 OR resolver_errors > 0)").fetchall()
    except sqlite3.OperationalError:     # an index made before the column, opened read-only
        rows = [(f, n, 0) for f, n in db.execute("SELECT file, error_nodes FROM files WHERE tier = 'saved' AND error_nodes > 0")]
    return {file: (syntax, failed) for file, syntax, failed in rows}


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'s' if n != 1 else ''}"


def _unread_note(file: str, problems: tuple) -> str:
    syntax, failed = problems
    if syntax and failed:
        return (f"part of {file} could not be read ({_plural(syntax, 'syntax problem')}, and {_plural(failed, 'site')} the "
                "resolver failed on), so the map may be missing names or calls there")
    if syntax:
        return f"part of {file} could not be read ({_plural(syntax, 'syntax problem')}), so the map may be missing names or calls there"
    return (f"part of {file} could not be read (the resolver failed on {_plural(failed, 'site')}, each left unknown), so the "
            "map may be missing calls there")


def _mark_unread(answer: Dict, unread: Dict[str, tuple]) -> Dict:
    """Say, on every site in a file that could not be read in full, that the answer may be missing something there;
    and list those files once, apart (`unreadable`), when an answer touches one."""
    touched = {}
    for key in ("defined", "calledFrom", "testedBy", "calls", "callsInstalled", "importedBy", "readAt", "matches"):
        for site in answer.get(key, []):
            problems = unread.get(site.get("file"))
            if problems:
                touched[site["file"]] = problems
                if key != "matches":
                    note = _unread_note(site["file"], problems)
                    site["note"] = f"{site['note']}; {note}" if site.get("note") else note
    if touched:
        answer["unreadable"] = [{"file": f, "problems": n[0], "resolver_errors": n[1], "note": _unread_note(f, n)}
                                for f, n in sorted(touched.items())]
    return answer


def _python_name(db: sqlite3.Connection, query: str, answer: Dict, layout: Layout) -> Dict:
    """A name that is not the project's own but Python's (`Decimal`, `json.load`, `ValueError`): answered from the calls,
    imports and reads of it that the index already holds, as every other name is. Nothing is defined in the workspace for
    it, so `defined` stays empty and `python` says why. One target is answered in full; several (a bare `load`) are listed."""
    modules = {row[0] for row in db.execute("SELECT DISTINCT module FROM files WHERE tier = 'saved'")}
    own = lambda name: any(name == m or name.startswith(m + ".") for m in modules)
    rows = db.execute(
        "SELECT target, MIN(file || ':' || printf('%08d', line)) FROM edges WHERE tier = 'saved' AND kind IN ('calls', 'imports', 'references') "
        "AND resolution = 'semantic' AND target IS NOT NULL AND (target = ? OR target GLOB ? OR (kind = 'calls' AND name = ?)) "
        "GROUP BY target ORDER BY target", (query, f"*.{query}", query)).fetchall()
    rows = [(t, first) for t, first in rows if not own(t)]
    if len(rows) > 1:
        answer["matches"] = [{"symbol": t, "kind": "python", "file": f.rsplit(":", 1)[0], "line": int(f.rsplit(":", 1)[1])}
                             for t, f in rows]
        return answer
    if not rows:
        return answer
    target = rows[0][0]
    edge = "SELECT file, line, {name}, resolution, " + NOTE + BOUNDARY + " FROM edges WHERE tier = 'saved' AND kind = ? AND {col} = ? ORDER BY file, line"
    callers = _sites(db.execute(edge.format(name="subject", col="target"), ("calls", target)))
    answer["symbol"] = target
    place = db.execute("SELECT outside, dist, dist_version FROM edges WHERE tier = 'saved' AND target = ? AND outside IS NOT NULL "
                       "LIMIT 1", (target,)).fetchone()
    answer["python"] = place is None or place[0] == "stdlib"
    if place and place[0] != "stdlib":
        answer["installed"] = _installed(db, target, *place)
    elif place:
        declared = _declared(db, target)
        if declared:
            answer["declared"] = declared
    answer["calledFrom"] = [c for c in callers if not layout.is_test(c["file"])]
    answer["testedBy"] = [c for c in callers if layout.is_test(c["file"])]
    answer["importedBy"] = _sites(db.execute(edge.format(name="subject", col="target"), ("imports", target)))
    called = {(c["file"], c["line"]) for c in callers}
    answer["readAt"] = [r for r in _sites(db.execute(edge.format(name="subject", col="target"), ("references", target)))
                        if (r["file"], r["line"]) not in called]
    return answer


def _declared(db: sqlite3.Connection, target: str) -> Dict:
    """The signature a package or the standard library declares for a target, with where it was read from."""
    from contextcloud.interface import declared_by, lookup
    try:
        row = lookup(db, target)
    except sqlite3.OperationalError:
        return {}
    if not row:
        return {}
    out = {"signature": row["signature"], "declared": declared_by(row["source"], row["dist"], row["source_dist"])}
    if row["doc"]:
        out["doc"] = row["doc"]
    if row["overloads"] > 1:
        out["overloads"] = row["overloads"]
    return out


def _installed(db: sqlite3.Connection, target: str, kind: str, dist: str, version: str) -> Dict:
    from contextcloud.external import boundary, boundary_note
    return {**boundary(kind, dist, version), "note": boundary_note(kind, dist, version), **_declared(db, target)}


def where(root: Path, query: str, layout: Layout = DEFAULT_LAYOUT) -> Dict:
    """Everything the index knows about one name. A bare name matching several symbols returns the choices."""
    db = open_index(root, layout)
    exact = db.execute("SELECT DISTINCT symbol, symbol_kind, file, line FROM symbols WHERE tier = 'saved' AND symbol = ?",
                       (query,)).fetchall()
    # A bare name: the project's own files first, then its tests, whose local variables are not definitions anyone asks about.
    found = exact or [row for row in db.execute(
        "SELECT DISTINCT symbol, symbol_kind, file, line FROM symbols WHERE tier = 'saved' AND symbol GLOB ? "
        "AND symbol_kind IN ('function', 'method', 'class', 'variable') ORDER BY is_test(file), symbol",
        (f"*.{query}",)).fetchall() if not (layout.is_test(row[2]) and row[1] == "variable")]
    # GLOB, not LIKE: Python's names are case-sensitive, so `disposition` is not the class `Disposition`.
    answer = {"query": query, "symbol": None, "matches": [], "defined": [], "calledFrom": [], "testedBy": [], "calls": [],
              "importedBy": [], "readAt": []}
    symbols = sorted({row[0] for row in found})
    unread = _unread(db)
    if not symbols:
        return _mark_unread(_python_name(db, query, answer, layout), unread)
    if len(symbols) != 1:
        answer["matches"] = [{"symbol": s, "kind": k, "file": f, "line": l} for s, k, f, l in found]
        return _mark_unread(answer, unread)
    symbol = symbols[0]
    answer["symbol"] = symbol
    answer["defined"] = [{"file": f, "line": l, "name": k} for _s, k, f, l in found]
    edge = "SELECT file, line, {name}, resolution, " + NOTE + " FROM edges WHERE tier = 'saved' AND kind = ? AND {col} = ? ORDER BY file, line"
    callers = _sites(db.execute(edge.format(name="subject", col="target"), ("calls", symbol)))
    answer["testedBy"] = [c for c in callers if layout.is_test(c["file"])]
    answer["calledFrom"] = [c for c in callers if not layout.is_test(c["file"])]
    # A call the index could not resolve, written with this name, may be one: shown as such, never as resolved.
    short = symbol.rsplit(".", 1)[-1]
    rows = db.execute(
        "SELECT file, line, subject, resolution, note, name FROM edges WHERE tier = 'saved' AND kind = 'calls' "
        "AND resolution != 'semantic' AND (target IS NULL OR target != ?) AND (name = ? OR name GLOB ?) "
        "ORDER BY is_test(file), file, line", (symbol, short, f"*.{short}")).fetchall()
    unresolved = _sites([r[:5] for r in rows])
    # Where the file imports the name this call is written with, from this very function (or the module it lives in), the
    # call is followed by name through that import: Jedi could not follow it itself (a decorator such as lru_cache turns
    # the function into something else), but the name is the one the import bound.
    home = symbol.rsplit(".", 1)[0]
    bound = {(f, n): (t, l) for f, n, t, l in db.execute(
        "SELECT file, name, target, line FROM edges WHERE tier = 'saved' AND kind = 'imports' AND target IN (?, ?)", (symbol, home))}
    for site, row in zip(unresolved, rows):
        text, via = row[5] or "", None
        if text == short:
            via = bound.get((site["file"], short))
            via = via if via and via[0] == symbol else None
        elif text.endswith("." + short) and "." not in text[:-len(short) - 1]:
            via = bound.get((site["file"], text[:-len(short) - 1]))
            via = via if via and via[0] == home else None
        if via and not site.get("note"):
            written = _line_of(root, site["file"], via[1])
            site["note"] = f"followed by name through `{written}`" if written else "followed by name through the import that binds it"
    unresolved = [s for s in unresolved if s.get("certainty") != "semantic"]
    answer["calledFrom"] += [s for s in unresolved if not layout.is_test(s["file"])]
    answer["testedBy"] += [s for s in unresolved if layout.is_test(s["file"])]
    for site in answer["calledFrom"] + answer["testedBy"]:
        if site.get("certainty") != "semantic" and not site.get("note"):
            site["note"] = f"a call written as {short}(...) that the map could not resolve to one function"
    calls = _sites(db.execute(
        "SELECT file, line, COALESCE(target, name), resolution, " + NOTE + BOUNDARY + " FROM edges WHERE tier = 'saved' "
        "AND kind = 'calls' AND subject = ? ORDER BY line", (symbol,)))
    # Calls into the project's own code first; calls into Python itself (ValueError, str.join) are listed apart,
    # so the project's own code is not lost among the builtins; calls into installed packages are listed apart too,
    # each with its distribution, its version and the signature the package declares.
    modules = {row[0] for row in db.execute("SELECT DISTINCT module FROM files WHERE tier = 'saved'")}
    own = lambda name: any(name == m or name.startswith(m + ".") for m in modules)
    answer["calls"] = [c for c in calls if own(c.get("name", "")) or c.get("certainty") != "semantic"]
    installed = [c for c in calls if c not in answer["calls"] and (c.get("outside") or {}).get("kind") not in (None, "stdlib")]
    for c in installed:
        c.update(_declared(db, c["name"]))
    answer["callsInstalled"] = installed
    answer["callsPython"] = sorted({c["name"] for c in calls if c not in answer["calls"] and c not in installed})
    answer["importedBy"] = _sites(db.execute(edge.format(name="subject", col="target"), ("imports", symbol)))
    # A call is a read of the name too; the reads worth showing are the others (the function passed as a value).
    called = {(c["file"], c["line"]) for c in answer["calledFrom"]}
    answer["readAt"] = [r for r in _sites(db.execute(edge.format(name="subject", col="target"), ("references", symbol)))
                        if (r["file"], r["line"]) not in called]
    _mark_contested(db, answer, symbol, [f for _s, _k, f, _l in found])
    return _mark_unread(answer, unread)


def _contest_json(contest: Dict) -> Dict:
    """A contested call as the code map answers it: every engine's answer, why Context Cloud believed its own, where to
    trace it, and the note."""
    engines = []
    for a in contest["engines"]:
        e = {"engine": a["engine"], "label": a["label"], "version": a.get("version"), "status": a["status"],
             "agrees": a["agrees"]}
        if a["status"] == "definite":
            e.update(target=a["target"], file=a.get("target_file"), line=a.get("target_line"))
        elif a.get("targets"):
            e["targets"] = a["targets"]
        engines.append(e)
    return {"word": CONTESTED, "contextCloud": contest["context_cloud"]["target"], "why": contest["context_cloud"]["why"],
            "engines": engines, "trace": contest["trace"], "note": contest["note"],
            "modelReadings": [{"engine": v["engine"], "model": v["model"], "promptVersion": v["prompt_version"],
                               "verdict": v["verdict"], "relation": v["relation"], "target": v.get("target"),
                               "file": v.get("target_file"), "line": v.get("target_line"), "proof": False,
                               "note": v["note"]} for v in contest.get("model") or []]}


def _mark_contested(db: sqlite3.Connection, answer: Dict, symbol: str, files: List[str]) -> None:
    """Mark each certain call in the answer that another engine contests, and list apart (`contestedFrom`) the contested
    calls another engine says reach this symbol, which Context Cloud resolves to something else."""
    from contextcloud.edge_evidence import contests
    found = contests(db, "saved", symbol=symbol)
    for file in sorted(set(files)):
        found += contests(db, "saved", file=file)
    if not found:
        return
    by_site = {(c["file"], c["line"], c["context_cloud"]["target"]): c for c in found}
    for key in ("calledFrom", "testedBy"):
        for site in answer.get(key, []):
            contest = by_site.get((site["file"], site["line"], symbol))
            if contest and site.get("certainty") == "semantic":
                site["contested"] = _contest_json(contest)
    for site in answer.get("calls", []) + answer.get("callsInstalled", []):
        contest = by_site.get((site["file"], site["line"], site.get("name")))
        if contest and site.get("certainty") == "semantic":
            site["contested"] = _contest_json(contest)
    elsewhere = {(c["file"], c["line"], c["col"]): c for c in found if c["context_cloud"]["target"] != symbol
                 and any(a["status"] == "definite" and a.get("target") == symbol for a in c["engines"])}
    answer["contestedFrom"] = [{"file": c["file"], "line": c["line"], "name": c["caller"], "certainty": "semantic",
                                "contested": _contest_json(c)} for _, c in sorted(elsewhere.items())]


def search(root: Path, text: str, layout: Layout = DEFAULT_LAYOUT) -> Dict:
    db = open_index(root, layout)
    rows = db.execute(
        "SELECT DISTINCT symbol, symbol_kind, file, line FROM symbols WHERE tier = 'saved' AND symbol LIKE ? "
        "AND symbol_kind IN ('function', 'method', 'class') ORDER BY is_test(file), symbol LIMIT 50", (f"%{text}%",)).fetchall()
    return _mark_unread({"query": text, "matches": [{"symbol": s, "kind": k, "file": f, "line": l} for s, k, f, l in rows]},
                        _unread(db))


def timeline(root: Path, which: str = "", layout: Layout = DEFAULT_LAYOUT) -> Dict:
    """The session's changes from the edit event log: the latest session, every one (`all`), or one by number. Each
    event in order with what it changed in plain words, then the symbols changed in the order of their first change, the
    renames, what was written in a buffer and no save wrote, and the file changed most. The worker's timing marks are
    left out, and so is a syntax stage, whose links are still pending: the resolution after it says what changed."""
    from contextcloud.events import timeline as read
    with open_index(root, layout) as db:
        if which == "all":
            asked = None
        elif which:
            asked = [int(which)]
        else:
            last = db.execute("SELECT max(session) FROM sessions").fetchone()[0]
            asked = [last] if last is not None else []
        answer = read(db, asked)
    answer = _without_support_files(answer, layout.support_files())
    for session in answer["sessions"]:
        session["events"] = [e for e in session["events"] if e["kind"] not in ("syntax",)]
    return answer


def _without_support_files(answer: Dict, support: tuple) -> Dict:
    """The timeline without the files a host puts in place and replaces (a test kit, a stand-in service): none of it is
    the user's change, and it would bury the user's own in the counts. A change of the user's own file that a support
    file caused (a call made less certain by a patch there) stays, with its cause."""
    from contextcloud.events import _most, certainty_summary
    churn: Dict[str, int] = {}
    for session in answer["sessions"]:
        own = {e["event"] for e in session["events"] if not under(e["file"] or "", support)}
        session["events"] = [e for e in session["events"] if e["event"] in own]
        session["changed"] = [c for c in session["changed"] if c[1] in own]
        session["renamed"] = [r for r in session["renamed"] if r[2] in own]
        session["churn"] = {f: n for f, n in session["churn"].items() if not under(f, support)}
        session["most_churn"] = _most(session["churn"])
        moved = [c for c in session.get("certainty_changed", []) if not under(c["file"] or "", support)]
        counts = {"less_certain": 0, "more_certain": 0, "reason_only": 0}
        for e in session["events"]:
            for key, n in (e.get("certainty_counts") or {}).items():
                counts[key] = counts.get(key, 0) + n
        session["certainty_changed"], session["certainty"] = moved, counts
        session["certainty_words"] = certainty_summary(counts, moved)
        for f, n in session["churn"].items():
            churn[f] = churn.get(f, 0) + n
    answer["churn"], answer["most_churn"] = churn, _most(churn)
    return answer


def _clock(at: float) -> str:
    return time.strftime("%H:%M:%S", time.localtime(at))


def _timeline_text(answer: Dict) -> str:
    if not answer["sessions"]:
        return "No session is recorded yet."
    out = []
    for session in answer["sessions"]:
        minutes = round((session["ended"] - session["started"]) / 60)
        state = {"close": "ended when the last file was closed", "idle": "ended after a pause"}.get(session["split_by"],
                                                                                                "still going")
        out.append(f"Session {session['session']}, {time.strftime('%Y-%m-%d', time.localtime(session['started']))} "
                   f"{_clock(session['started'])} to {_clock(session['ended'])} ({minutes} min, {state})")
        for event in session["events"]:
            out.append(f"  {_clock(event['at'])}  {event['words']}")
        if session["changed"]:
            out.append("Changed, in order: " + ", ".join(symbol for symbol, _ in session["changed"]))
        if session["created_unsaved"]:
            out.append("Written in the editor and never saved: " + ", ".join(session["created_unsaved"]))
        if session.get("certainty_words"):
            out.append(session["certainty_words"])
        if session["most_churn"]:
            count = session["churn"][session["most_churn"]]
            out.append(f"Most changed: {session['most_churn']} ({count} change{'' if count == 1 else 's'})")
        out.append("")
    return "\n".join(out).rstrip()


def _text_site(site: Dict, layout: Layout) -> str:
    from contextcloud.external import short_label
    line = f"  {site['file']}:{site['line']}"
    if site.get("name"):
        line += f"  {site['name']}"
    outside = site.get("outside")
    if site.get("certainty"):
        label = layout.certainty_words[site["certainty"]]
        if outside and site["certainty"] == "semantic":
            label = short_label(outside["kind"], outside["distribution"], outside.get("version"))
        if site.get("contested"):
            label = CONTESTED
        line += f"  ({label})"
    if site.get("signature"):
        line += "\n      " + "\n      ".join(site["signature"].splitlines())
    if site.get("note") and (site.get("certainty") != "semantic" or outside):
        line += f"\n      {site['note']}"
    if site.get("contested"):
        line += f"\n      {site['contested']['note']}"
    return line


def as_text(command: str, answer: Dict, layout: Layout = DEFAULT_LAYOUT) -> str:
    """What a person reads in the terminal; a program asks for --json."""
    if command == "timeline":
        return _timeline_text(answer)
    if command == "index":
        return f"{answer['files']} files in the map, {answer['changed']} read again ({answer['seconds']} s)"
    if command == "search" or answer.get("symbol") is None:
        if not answer["matches"]:
            return f"Nothing in this repository is named {answer['query']}."
        head = f"{len(answer['matches'])} names match {answer['query']}:" if command == "where" else f"Names containing {answer['query']}:"
        return "\n".join([head] + [f"  {m['symbol']}  ({m['kind']}, {m['file']}:{m['line']})" for m in answer["matches"]])
    out = [answer["symbol"]]
    if answer.get("python"):
        out.append("Python's own, not defined in this repository.")
    installed = answer.get("installed")
    if installed:
        out.append(f"In {installed['distribution']} {installed.get('version', '')}, an installed package, not defined in this "
                   f"repository. Context Cloud does not read inside installed packages.".replace("  ", " "))
    declared = installed or answer.get("declared") or {}
    if declared.get("signature"):
        out.append("Declared " + declared["declared"] + ":")
        out += ["  " + line for line in declared["signature"].splitlines()]
        if declared.get("doc"):
            out.append("  " + declared["doc"])
    for title, key in (("Defined at", "defined"), ("Called from", "calledFrom"), ("Tested by", "testedBy"), ("Calls", "calls"),
                       ("Calls into installed packages", "callsInstalled"), ("Imported by", "importedBy"), ("Read at", "readAt"),
                       ("Contested: another engine says these reach it", "contestedFrom")):
        if answer.get(key):
            out.append(f"{title}:")
            out += [_text_site(s, layout) for s in answer[key]]
    if answer.get("callsPython"):
        out.append("Also calls Python's own: " + ", ".join(answer["callsPython"]))
    return "\n".join(out)


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in argv
    argv = [a for a in argv if a != "--json"]
    root = Path.cwd()
    if argv[:1] == ["index"]:
        answer = index(root)
    elif argv[:1] == ["where"] and len(argv) == 2:
        index(root)  # the answer is about the files as they are now
        answer = where(root, argv[1])
    elif argv[:1] == ["search"] and len(argv) == 2:
        index(root)
        answer = search(root, argv[1])
    elif argv[:1] == ["timeline"] and len(argv) <= 2:
        index(root)     # a change made since the last index is a saved event too
        answer = timeline(root, argv[1] if len(argv) == 2 else "")
    else:
        print("usage: answers where NAME | answers search TEXT | answers index | answers timeline [all | SESSION]",
              file=sys.stderr)
        return 2
    print(json.dumps(answer) if as_json else as_text(argv[0], answer))
    return 0


if __name__ == "__main__":
    sys.exit(main())
