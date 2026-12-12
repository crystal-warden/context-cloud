"""Recording the format facts of a repository into its index: every site, field and read, then the links.

The saved tier only, by a batch command, as `audit` records scip-python's answers. The C files are the workspace's own
`.c` and `.h` files (`workspace.c_files`, a listing separate from the Python one); the Python files are the ones the
index holds when it holds any (saved tier), else the workspace's Python files. Each site row carries the hash of the
text it was read from and is read back only while that is the file's (store.read_sites).
"""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Dict, List, Optional

from contextcloud import workspace
from contextcloud.formats import c_emits, link, py_reads, store
from contextcloud.formats.clang_ast import clang_version, find_clang


def python_files(db: sqlite3.Connection, repo: Path) -> List[str]:
    try:
        held = [r[0] for r in db.execute("SELECT file FROM files WHERE tier = 'saved' ORDER BY file")]
    except sqlite3.Error:
        held = []
    return held or workspace.python_files(repo)[0]


def record(repo: Path, db: sqlite3.Connection, clang: Optional[str] = None, recorded: Optional[Path] = None,
           declared: Optional[Path] = None, workers: int = 4) -> dict:
    """Scan, store and link; returns what the check reads: {sites, depends, links, declarations, stale, meta}."""
    started = time.monotonic()
    repo = Path(repo).resolve()
    store.ensure(db)
    clang = find_clang(clang)
    c_list = workspace.c_files(repo)[0]
    py_list = python_files(db, repo)
    if clang is None and recorded is None:
        return {"engine": None, "sites": [], "depends": [], "links": [], "declarations": [], "stale": [],
                "meta": {"c_files": len(c_list), "python_files": len(py_list), "seconds": 0.0,
                         "why": "no clang: set CONTEXTCLOUD_CLANG or put clang on the path; nothing was recorded"}}
    c_started = time.monotonic()
    c_rows, metas = c_emits.scan(repo, c_list, clang, recorded, workers=workers)
    c_seconds = time.monotonic() - c_started
    py_started = time.monotonic()
    py = py_reads.scan(repo, py_list)
    digests = {f: store.sha256_text(repo / f) or "" for f in py["texts"]}     # the bytes on disk, as read_sites hashes
    for row in py["sites"]:
        row["sha256"] = digests.get(row["file"], "")
    for row in py["depends"]:
        row["sha256"] = digests.get(row["file"], "")
    py_seconds = time.monotonic() - py_started
    store.replace_sites(db, c_list + py_list, c_rows + py["sites"])
    store.replace_depends(db, py_list, py["depends"])
    sites, stale = store.read_sites(db, repo)
    producers = [s for s in sites if s["language"] == "c" and s["role"] == "emits" and s["fixed_arity"]]
    readers = [s for s in sites if s["language"] == "python" and s["role"] == "reads" and s.get("arity")]
    c_texts = {}
    for p in producers:
        if p["file"] not in c_texts:
            c_texts[p["file"]] = (repo / p["file"]).read_text(errors="replace")
    summaries: Dict[str, dict] = {}
    for rel, meta in metas.items():
        for fn in meta.get("functions") or []:
            entry = summaries.setdefault(fn["file"], {"functions": [], "file_scope": []})
            if not any(f["name"] == fn["name"] and f["begin"] == fn["begin"] for f in entry["functions"]):
                entry["functions"].append(fn)
        if meta.get("functions") is not None:
            summaries.setdefault(rel, {"functions": [], "file_scope": []})["file_scope"] += meta.get("file_scope_refs") or []
    links = link.infer(producers, readers, py["facts"], c_texts, summaries)
    decl_rows: List[dict] = []
    source = Path(declared) if declared else repo / "formats.toml"
    if source.is_file():
        decls, digest = link.load_declarations(source)
        name = source.name if source.parent.resolve() == repo else str(source)
        decl_rows, declared_links = link.declared(decls, sites, name, digest)
        links = declared_links + links
    store.replace_links(db, [{**l, "a": l["a"]["id"], "b": l["b"]["id"]} for l in links])
    store.replace_declarations(db, decl_rows)
    db.commit()
    sizes = {rel: {"bytes": m.get("bytes"), "seconds": m.get("seconds"), "errors": m.get("errors", 0),
                   "first_error": m.get("first_error", ""), "flags_source": m.get("flags_source"),
                   **({"stale_recording": m["stale"]} if m.get("stale") else {})} for rel, m in metas.items()}
    return {"engine": clang or "recorded", "version": clang_version(clang) if clang else
            next((m.get("version") for m in metas.values() if m.get("version")), ""),
            "sites": sites, "depends": store.read_depends(db, repo), "links": links, "declarations": decl_rows,
            "stale": stale, "facts": py["facts"], "unreadable_python": py["unreadable"],
            "meta": {"c_files": len(c_list), "python_files": len(py_list), "parsed": sizes,
                     "c_seconds": round(c_seconds, 2), "python_seconds": round(py_seconds, 2),
                     "seconds": round(time.monotonic() - started, 2)}}
