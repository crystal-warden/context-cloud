"""The scip-python audit: a batch check, run on commit or in review, that records
scip-python's answers as evidence beside Context Cloud's own and reports any contested call.

    contextcloud audit <repo> [index.sqlite] [--scip-python PATH] [--json]

**What it does, in order.**

1. Brings the index up to date with a saved sync: the files whose text differs from what the index holds, the ones
   new on disk and the ones gone (by content hash), and an installed package that changed, as `journeyman.index` does;
   a new index is a full one.
2. Writes a snapshot of the saved tier to a temporary folder: every file the index holds, as it holds it (a file whose
   text changed again since the sync is left out), with the root's `pyproject.toml`, `pyrightconfig.json` and
   `setup.cfg`, which tell Pyright how imports resolve. scip-python indexes the snapshot with `--project-version`, so
   it needs no git repository, and the learner's files and repository are never touched.
3. Records scip-python's answers (`scip.scip_edges`, named with the index's own symbols, then
   `edge_evidence.record_scip`) in place of every scip-python answer recorded before, logs any call that became or
   ceased to be contested (`EventLog.recertified`), and reads the contests (`edge_evidence.contests`).

**What it says.** How many call sites scip-python answered and how, how many agreed with Context Cloud's certain
answer, every contested call with the file and line to trace, both answers and Context Cloud's reasons, and how long it
took. Context Cloud's verdict is unchanged by any of it: a contested call stays `semantic`, and a site where Context
Cloud is not certain stays as it is whatever scip-python names (`docs/evidence.md`).

**The model audit** (`--model-audit`, model_audit.py): after the contests are read, a configured model is asked to
trace each contested call, and its verdict is kept beside the contest as a model's reading. It changes no certainty,
no contest and no exit status.

**Exit status.** 0 when nothing is contested, 3 when something is, 2 when scip-python is missing or fails (nothing is
recorded then, and a failure is never read as agreement). A contest is advisory: it asks for a trace, and says nothing
about the code being wrong.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional

from contextcloud import workspace
from contextcloud.scip import Mapper

CLEAN, CONTESTED, UNAVAILABLE = 0, 3, 2
ENGINE = "scip-python"
CONFIG_FILES = ("pyproject.toml", "pyrightconfig.json", "setup.cfg")
DETAIL = "scip-python audit"

# A runner indexes the snapshot folder into the given output file and raises on failure (RuntimeError, OSError,
# subprocess.TimeoutExpired). Tests pass one that copies a recorded index.scip.
Runner = Callable[[Path, Path], None]


class Unavailable(Exception):
    """scip-python is missing, will not start, or failed: nothing is recorded."""


def scip_binary(path: Optional[str] = None) -> Path:
    from contextcloud.scip import SCIP_PYTHON
    return Path(path) if path else SCIP_PYTHON


def scip_version(binary: Path) -> str:
    """`scip-python --version`, or Unavailable."""
    if not binary.is_file() or not os.access(binary, os.X_OK):
        raise Unavailable(f"scip-python was not found at {binary}")
    try:
        done = subprocess.run([str(binary), "--version"], capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise Unavailable(f"scip-python at {binary} did not start: {error}")
    version = done.stdout.strip()
    if done.returncode != 0 or not version:
        raise Unavailable(f"scip-python at {binary} did not give its version: "
                          f"{(done.stderr or done.stdout).strip()[-400:] or 'no output'}")
    return version


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def bring_up_to_date(indexer, store) -> Dict:
    """The saved sync before the audit: what changed on disk since the index was written, by content hash, or an
    installed package that changed; a new index is a full one."""
    from contextcloud import external
    started = time.perf_counter()
    on_disk = indexer._disk_files()
    known = dict(store.db.execute("SELECT file, sha256 FROM files WHERE tier = 'saved'").fetchall())
    if not known:
        indexer.index_all()
        return {"full": True, "files": len(on_disk), "read_again": len(on_disk),
                "seconds": round(time.perf_counter() - started, 2)}
    changed = []
    for file in on_disk:
        try:
            now = _hash(workspace.read(indexer.root, file, indexer.max_file_bytes))
        except (workspace.Refused, OSError):
            now = None                                    # a file the map does not read stays unread
        if known.get(file) != now:
            changed.append(file)
    deleted = sorted(set(known) - set(on_disk))
    environment = False
    described = store.meta().get("environment")
    if described and not (changed or deleted):
        import json
        found = external.changes(store.db, external.Environment.from_description(json.loads(described), indexer.root))
        environment = external.any_change(found)
    if changed or deleted or environment:
        indexer.sync_saved(changed, deleted, note=DETAIL)
    return {"full": False, "files": len(on_disk), "changed": len(changed), "deleted": len(deleted),
            "environment_changed": environment, "seconds": round(time.perf_counter() - started, 2)}


def snapshot(root: Path, db: sqlite3.Connection, into: Path, max_bytes: Optional[int]) -> Dict:
    """The saved tier as the index holds it, written under `into`: each file whose text on disk is still the text the
    index read (the others are left out and listed), and the root's import configuration. Returns the files written,
    the ones left out, and a hash of the tree."""
    written, left_out = [], []
    tree = hashlib.sha256()
    for file, sha256 in db.execute("SELECT file, sha256 FROM files WHERE tier = 'saved' ORDER BY file").fetchall():
        try:
            text = workspace.read(root, file, max_bytes)
        except (workspace.Refused, OSError):
            left_out.append(file)
            continue
        if _hash(text) != sha256:
            left_out.append(file)
            continue
        target = into / file
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(text.encode())                 # the text as read, so columns match the index's
        written.append(file)
        tree.update(f"{file}\0{sha256}\n".encode())
    for name in CONFIG_FILES:
        source = root / name
        if source.is_file() and not source.is_symlink():
            shutil.copyfile(source, into / name)
    return {"files": written, "left_out": left_out, "tree": tree.hexdigest()}


def _git_head(root: Path) -> Optional[str]:
    try:
        done = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.strip() or None if done.returncode == 0 else None


class OurSymbols(Mapper):
    """File and definition line -> the store's own symbol for it: it only
    names scip-python's targets, never resolves them."""

    def __init__(self, db: sqlite3.Connection) -> None:
        self.at: Dict = {}
        for file, symbol, kind, line in db.execute(
                "SELECT file, symbol, symbol_kind, line FROM symbols WHERE tier = 'saved' ORDER BY file, line, col"):
            if kind in ("function", "method", "class", "variable"):
                self.at.setdefault((file, line), symbol)


def default_runner(binary: Path) -> Runner:
    def run(tree: Path, out: Path) -> None:
        from contextcloud.scip import ScipPython
        ScipPython(binary).index(tree, out, git=False)
    return run


SITES = """
SELECT ev.status, ev.target, e.resolution, e.target
FROM edge_evidence ev JOIN files f ON f.file = ev.file AND f.tier = ev.tier AND f.sha256 = ev.sha256
LEFT JOIN edges e ON e.file = ev.file AND e.tier = ev.tier AND e.line = ev.line AND e.col = ev.col AND e.kind = 'calls'
WHERE ev.tier = 'saved' AND ev.engine = ?
"""


def tally(db: sqlite3.Connection) -> Dict:
    """scip-python's answers that count now (their text is the saved tier's), set beside Context Cloud's."""
    out = {"answered": 0, "definite": 0, "candidates": 0, "none": 0, "agreed": 0, "certain_scip_other": 0,
           "certain_scip_no_single_target": 0, "not_certain_scip_definite": 0}
    for status, target, resolution, ours in db.execute(SITES, (ENGINE,)):
        out["answered"] += 1
        out[status] += 1
        if resolution == "semantic":
            if status == "definite":
                out["agreed" if target == ours else "certain_scip_other"] += 1
            else:
                out["certain_scip_no_single_target"] += 1
        elif status == "definite":
            out["not_certain_scip_definite"] += 1
    return out


def audit(repo: Path, index: Path, scip_python: Optional[str] = None, runner: Optional[Runner] = None,
          version: Optional[str] = None, model=None, model_again: bool = False) -> Dict:
    """The audit; see the module's docstring. `runner` and `version` replace the scip-python binary (tests). `model`, a
    `model_client.ModelClient` (or one with its interface), asks a model about each contested call after the contests are
    read (`model_audit.audit_contests`); its verdicts are kept beside the contests and change neither them nor the exit
    status. Returns the report, whose `exit` is the command's exit status."""
    from contextcloud.scip import scip_edges
    from contextcloud.edge_evidence import contests, record_scip
    from contextcloud.indexer import Indexer
    from contextcloud.scip_read import read_index
    from contextcloud.store import Store
    started = time.perf_counter()
    repo, index = Path(repo).resolve(), Path(index)
    binary = scip_binary(scip_python)
    report: Dict = {"repo": str(repo), "index": str(index), "engine": ENGINE, "binary": None if runner else str(binary)}
    seconds: Dict = {}

    def finish(status: str, code: int, **extra) -> Dict:
        seconds["total"] = round(time.perf_counter() - started, 2)
        report.update(status=status, exit=code, seconds=seconds, **extra)
        return report

    try:
        if runner is None:
            version = scip_version(binary)
            runner = default_runner(binary)
    except Unavailable as error:
        return finish("unavailable", UNAVAILABLE, reason=str(error))
    report["version"] = f"{ENGINE} {version}" if version and not str(version).startswith(ENGINE) else version

    index.parent.mkdir(parents=True, exist_ok=True)
    store = Store(index)
    try:
        indexer = Indexer(repo, store)
        report["sync"] = bring_up_to_date(indexer, store)
        seconds["sync"] = report["sync"]["seconds"]
        with tempfile.TemporaryDirectory(prefix="cc-audit-") as tmp:
            tree, out = Path(tmp) / "tree", Path(tmp) / "index.scip"
            tree.mkdir()
            snap = snapshot(repo, store.db, tree, indexer.max_file_bytes)
            head = _git_head(repo)
            label = f"tree {snap['tree'][:16]}" + (f" (git HEAD {head[:12]})" if head else "")
            report["snapshot"] = label
            report["files"] = len(snap["files"])
            if snap["left_out"]:
                report["left_out"] = snap["left_out"]
            clock = time.perf_counter()
            try:
                runner(tree, out)
                if not out.is_file():
                    raise RuntimeError("scip-python wrote no index")
                scip = read_index(out)
                if snap["files"] and not scip.documents:
                    raise RuntimeError("scip-python wrote an index with no documents")
            except (RuntimeError, OSError, ValueError, subprocess.TimeoutExpired) as error:
                seconds["scip_python"] = round(time.perf_counter() - clock, 2)
                return finish("failed", UNAVAILABLE, reason=f"scip-python failed: {error}")
            seconds["scip_python"] = round(time.perf_counter() - clock, 2)
            clock = time.perf_counter()
            edges, _ = scip_edges(scip, tree, OurSymbols(store.db))
            with store.db:
                store.db.execute("DELETE FROM edge_evidence WHERE engine = ? AND tier = 'saved'", (ENGINE,))
            counts = record_scip(store.db, tree, edges, report["version"], snapshot=label)
        changes = store.events.recertified(("saved",), detail=DETAIL)
        store.db.commit()
        found = contests(store.db, "saved")
        seconds["record"] = round(time.perf_counter() - clock, 2)
        if model is not None:
            from contextcloud.model_audit import audit_contests
            clock = time.perf_counter()
            report["model_audit"] = audit_contests(store.db, repo, found, model, store.events, again=model_again)
            store.db.commit()
            found = contests(store.db, "saved")              # the same contests, now with the verdicts beside them
            seconds["model"] = round(time.perf_counter() - clock, 2)
        report["sites"] = {**tally(store.db), "unmatched_edges": counts["unmatched"]}
        from contextcloud.events import certainty_words
        report["edit_log"] = [{"file": c["file"], "direction": c["direction"], "event": c["event"],
                               "words": certainty_words(c)} for c in changes]
        return finish("contested" if found else "clean", CONTESTED if found else CLEAN, contested=found)
    finally:
        store.close()


# ----------------------------------------------------------------------------------------------- words

def _n(n: int, word: str, plural: Optional[str] = None) -> str:
    return f"{n:,} {word if n == 1 else plural or word + 's'}"


def as_text(report: Dict) -> str:
    from contextcloud.edge_evidence import contest_lines
    lines = [f"scip-python audit of {report['repo']}"]
    seconds = report.get("seconds", {})
    if report["status"] in ("unavailable", "failed"):
        lines.append(f"  {report['reason']}")
        lines.append("  Nothing was recorded, and no call is taken as agreed. Exit status 2.")
        lines.append(f"  Took {seconds.get('total', 0)} s.")
        return "\n".join(lines)
    sync = report["sync"]
    if sync["full"]:
        lines.append(f"  The index was new: {_n(sync['files'], 'file')} read in full.")
    else:
        moved = sync["changed"] + sync["deleted"]
        lines.append(f"  The index was brought up to date: {_n(moved, 'file')} changed or gone since it was written"
                     + (", and an installed package changed" if sync.get("environment_changed") else "") + ".")
    lines.append(f"  scip-python ({report['version']}) indexed {_n(report['files'], 'saved file')}, snapshot "
                 f"{report['snapshot']}.")
    if report.get("left_out"):
        lines.append(f"  Left out, since they changed again during the audit: {', '.join(report['left_out'])}.")
    s = report["sites"]
    lines.append(f"  It answered {_n(s['answered'], 'call site')}: {s['definite']:,} with one target, "
                 f"{s['candidates']:,} with several, {s['none']:,} naming no function.")
    lines.append(f"  Agreed with Context Cloud's certain answer: {_n(s['agreed'], 'site')}.")
    if s["certain_scip_no_single_target"]:
        lines.append(f"  Context Cloud certain, scip-python with no single target: {_n(s['certain_scip_no_single_target'], 'site')}"
                     " (that contests nothing).")
    if s["not_certain_scip_definite"]:
        lines.append(f"  Context Cloud not certain, scip-python naming one target: {_n(s['not_certain_scip_definite'], 'site')}"
                     " (they stay as Context Cloud decided).")
    found = report["contested"]
    lines.append(f"  Contested: {len(found):,}.")
    for contest in found:
        lines.append("")
        lines.append(f"  {contest['trace']}  {contest['caller']} calls {contest['call']}")
        lines += ["    " + line for line in contest_lines(contest)]
    for change in report.get("edit_log", []):
        if change.get("words"):
            lines.append(f"  Edit log: {change['words']}")
    if report.get("model_audit"):
        from contextcloud.model_audit import report_lines
        lines.append("")
        lines += report_lines(report["model_audit"])
    lines.append("")
    lines.append(f"  Took {seconds['total']} s (the sync {seconds.get('sync', 0)} s, scip-python "
                 f"{seconds.get('scip_python', 0)} s, recording {seconds.get('record', 0)} s"
                 + (f", the model audit {seconds['model']} s" if "model" in seconds else "") + ").")
    lines.append(f"  Exit status {report['exit']}: " + ("something is contested; trace each call above. Advisory: it is "
                                                         "not a failure of the code." if found else "nothing is contested."))
    return "\n".join(lines)

