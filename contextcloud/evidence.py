"""Run evidence: what each test run observed, kept apart from the static index.

An observation is about one execution, not a permanent truth about the program, so it lives in its own store,
scoped to its run: `.journeyman/diagnostics/evidence.sqlite`. `record` keeps a test run's per-test outcomes and a hash
of each function's source as it was then; `since_green` answers, for a failing test, what changed since it last
passed and which of those changes lie on its path. A changed function on the path is a candidate, never the cause.
"""
from __future__ import annotations

import hashlib
import re
import sqlite3
from pathlib import Path
from typing import Dict, List, Optional

from contextcloud.syntax import Parser, _walk

EVIDENCE = Path(".journeyman") / "diagnostics" / "evidence.sqlite"
# Run times are the learner's local time: "it last passed at 10:32" is read against the clock on their wall.
SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (run INTEGER PRIMARY KEY, time TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
                                 command TEXT NOT NULL, passed INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS results (run INTEGER NOT NULL, test TEXT NOT NULL, outcome TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS functions (run INTEGER NOT NULL, symbol TEXT NOT NULL, file TEXT NOT NULL, sha256 TEXT NOT NULL);
"""
TEST_LINE = re.compile(r"^(test\w*) \(([\w.]+)\)")
OUTCOME = re.compile(r"\.\.\. (ok|FAIL|ERROR|skipped|expected failure|unexpected success)")
RANK = {"certain": 3, "likely": 2, "unresolved": 1}


def is_gate(file: str) -> bool:
    """The pack's own tests: followed for their calls, never a candidate, never counted as the learner's change."""
    return file.startswith("gates/")


def results_of(output: str) -> Dict[str, str]:
    """Each test's outcome from `python -m unittest -v` output: `test_x (gates.test_y.Gate.test_x) ... ok`. A test
    with a docstring prints it on the next line before the outcome."""
    out, lines = {}, output.replace("\r\n", "\n").splitlines()
    for i, line in enumerate(lines):
        m = TEST_LINE.match(line)
        if not m:
            continue
        o = OUTCOME.search(line) or (OUTCOME.search(lines[i + 1]) if i + 1 < len(lines) else None)
        if o:
            out[m[2]] = o[1]
    return out


def function_hashes(root: Path, index: sqlite3.Connection) -> List[tuple]:
    """(symbol, file, sha256) of each function, method and class in the learner's indexed code, by its own source
    span: an edit inside one function changes that function's hash only."""
    parser, out = Parser(), []
    defs: Dict[tuple, str] = {(f, l): s for s, f, l in index.execute(
        "SELECT symbol, file, line FROM symbols WHERE tier = 'saved' AND symbol_kind IN ('function', 'method', 'class')")}
    for (file,) in index.execute("SELECT file FROM files WHERE tier = 'saved'"):
        if is_gate(file) or not (root / file).exists():
            continue
        text = (root / file).read_text(encoding="utf-8", errors="replace")
        lines = text.splitlines()
        for node in _walk(parser.tree(text)):
            if node.type in ("function_definition", "class_definition"):
                symbol = defs.get((file, node.line))
                if symbol:
                    span = "\n".join(lines[node.line - 1:node.end_line])
                    out.append((symbol, file, hashlib.sha256(span.encode()).hexdigest()))
    return out


def _db(root: Path) -> sqlite3.Connection:
    path = root / EVIDENCE
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    return db


def record(root: Path, output: str, command: str, index: sqlite3.Connection) -> Dict:
    """Keep one test run: its per-test outcomes and the learner's functions as they were."""
    results = results_of(output)
    db = _db(root)
    passed = bool(results) and all(o == "ok" or o.startswith("skipped") for o in results.values())
    run = db.execute("INSERT INTO runs (command, passed) VALUES (?, ?)", (command, int(passed))).lastrowid
    db.executemany("INSERT INTO results VALUES (?, ?, ?)", [(run, t, o) for t, o in results.items()])
    db.executemany("INSERT INTO functions VALUES (?, ?, ?, ?)", [(run, *row) for row in function_hashes(root, index)])
    db.commit()
    return {"run": run, "tests": len(results), "passed": passed}


def reach(test: str, index: sqlite3.Connection) -> Dict[str, str]:
    """What a test reaches through the index's calls, each with how surely: `certain` (every link resolved),
    `likely` (a heuristic link on the way), `unresolved` (only referenced as a value inside code that makes a call
    the map could not resolve, as a function stored in a dictionary and called through it)."""
    found: Dict[str, str] = {test: "certain"}
    frontier, unresolved_in = [test], set()
    while frontier:
        subject = frontier.pop()
        for target, resolution in index.execute(
                "SELECT target, resolution FROM edges WHERE tier = 'saved' AND kind = 'calls' AND subject = ?", (subject,)):
            if resolution == "unknown" or not target:
                unresolved_in.add(subject)
                continue
            how = found[subject] if resolution == "semantic" else min(found[subject], "likely", key=RANK.get)
            if RANK[how] > RANK.get(found.get(target, ""), 0):
                found[target] = how
                frontier.append(target)
    # A function referenced as a value in the file of code that makes an unresolved call (a function stored in a
    # dictionary, then called through it) may be what the call reaches: marked so, never certain. References carry
    # their file and line, not their enclosing function, so the file is the scope.
    for subject in unresolved_in:
        for (target,) in index.execute(
                "SELECT DISTINCT e.target FROM edges e JOIN symbols s ON s.file = e.file AND s.tier = 'saved' "
                "WHERE e.tier = 'saved' AND e.kind = 'references' AND e.target IS NOT NULL AND s.symbol = ?", (subject,)):
            if target not in found:
                found[target] = "unresolved"
    return found


def since_green(root: Path, test: str, index: sqlite3.Connection) -> List[Dict]:
    findings: List[Dict] = []
    add = lambda outcome, claim, **kw: findings.append({"outcome": outcome, "claim": claim, **kw})
    db = _db(root)
    history = db.execute("SELECT run, outcome FROM results WHERE test = ? ORDER BY run", (test,)).fetchall()
    if not history:
        add("unknown", "no_record", reason=f"no run of {test} is on record")
        return findings
    latest = history[-1][0]
    green = max((run for run, outcome in history if outcome == "ok" and run < latest), default=None)
    if green is None:
        add("unknown", "no_green", reason=f"{test} has not passed in any run on record")
        return findings
    when = db.execute("SELECT time FROM runs WHERE run = ?", (green,)).fetchone()[0]
    add("confirmed", "last_green", run=green, time=when)
    then = dict(db.execute("SELECT symbol, sha256 FROM functions WHERE run = ?", (green,)).fetchall())
    now = dict(db.execute("SELECT symbol, sha256 FROM functions WHERE run = ?", (latest,)).fetchall())
    changed = sorted(s for s in set(then) | set(now) if then.get(s) != now.get(s))
    paths = reach(test, index)
    for symbol in changed:
        how = "added" if symbol not in then else "removed" if symbol not in now else "edited"
        add("confirmed", "changed", subject=symbol, how=how)
        if symbol in paths and symbol != test:
            note = None if paths[symbol] == "certain" else (
                "reached through a call the map could not resolve" if paths[symbol] == "unresolved" else
                "reached through a link the map inferred")
            add("candidate", "on_path", subject=symbol, reach=paths[symbol], **({"note": note} if note else {}))
    return findings
