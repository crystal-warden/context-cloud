"""Running scip-python and turning its SCIP occurrences into call edges."""
from __future__ import annotations

import os
import re
import subprocess
import time
from collections import Counter
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from contextcloud.indexer import module_name
from contextcloud.scip_read import Index

SCIP_PYTHON = Path(os.environ.get(
    "SCIP_PYTHON", Path.home() / ".local/share/contextcloud-tools/scip-python/node_modules/.bin/scip-python"))
PROJECT = "bench"


class Mapper:
    """File and definition line -> our symbol, from a step's expected `defines` facts."""

    def __init__(self, step: Dict) -> None:
        self.at: Dict[Tuple[str, int], str] = {}
        for fact in step["facts"]:
            if fact["kind"] == "defines" and fact["symbol_kind"] in ("function", "method", "class", "variable"):
                self.at.setdefault((fact["file"], fact["line"]), fact["symbol"])

    def symbol(self, file: str, line: int, window: int = 3) -> Optional[str]:
        for offset in range(window + 1):            # a decorator line may come first
            hit = self.at.get((file, line + offset))
            if hit:
                return hit
        return None


def descriptor_kind(symbol: str) -> str:
    """The kind of a SCIP symbol from its last descriptor (scip-python leaves SymbolInformation.kind 0)."""
    if not symbol or symbol.startswith("local "):
        return "local"
    if symbol.endswith(")."):
        return "method"
    if symbol.endswith(")"):
        return "parameter"
    if symbol.endswith("#"):
        return "class"
    if symbol.endswith(":"):
        return "module"
    if symbol.endswith("."):
        return "term"
    if symbol.endswith("/"):
        return "namespace"
    return "other"


def _contains(outer: Tuple[int, int, int, int], line: int, col: int) -> bool:
    start = (outer[0], outer[1])
    end = (outer[2], outer[3])
    return start <= (line, col) < end


def _followed_by_paren(lines: List[str], line: int, end_col: int) -> bool:
    """Is the occurrence ending at (line, end_col) followed by `(` on the same line? Columns are UTF-16
    code units, as Pyright counts them. A name and its `(` on different lines is read as not a call."""
    if line >= len(lines):
        return False
    rest = lines[line].encode("utf-16-le")[2 * end_col:].decode("utf-16-le", errors="replace")
    return rest.lstrip(" \t").startswith("(")


def _after_def_keyword(lines: List[str], line: int, col: int) -> bool:
    """Is the name at (line, col) the name of a `def` or `class` statement? scip-python writes the second
    of two definitions of one name (a function defined in both branches of a condition) as a reference."""
    if line >= len(lines):
        return False
    before = lines[line].encode("utf-16-le")[:2 * col].decode("utf-16-le", errors="replace").rstrip()
    return re.search(r"(^|[^\w])(def|class)$", before) is not None


class ScipPython:
    name = "scip-python"

    def __init__(self, binary: Path = SCIP_PYTHON) -> None:
        self.bin = Path(binary)

    def version(self) -> str:
        return subprocess.run([str(self.bin), "--version"], capture_output=True, text=True).stdout.strip()

    def index(self, root: Path, out: Path, git: bool = True) -> float:
        """A fresh index of `root` into `out`; returns seconds. With `git`, `root` is first made a git repository if it
        is not one and its tree committed; without it, `--project-version` alone lets scip-python index a plain folder
        (the audit's snapshot, contextcloud/audit.py)."""
        env = {**os.environ, "GIT_AUTHOR_NAME": "bench", "GIT_AUTHOR_EMAIL": "bench@localhost",
               "GIT_COMMITTER_NAME": "bench", "GIT_COMMITTER_EMAIL": "bench@localhost"}
        if git:
            if not (root / ".git").exists():
                subprocess.run(["git", "init", "-q"], cwd=root, check=True, env=env)
            subprocess.run(["git", "add", "-A"], cwd=root, check=True, env=env)
            subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", "step"], cwd=root, check=True, env=env)
        started = time.perf_counter()
        done = subprocess.run([str(self.bin), "index", ".", "--project-name", PROJECT, "--project-version", "0",
                               "--output", str(out)], cwd=root, capture_output=True, text=True, timeout=3600)
        seconds = time.perf_counter() - started
        if done.returncode != 0 or not out.exists():
            raise RuntimeError(f"scip-python failed in {root}: {done.stderr[-800:] or done.stdout[-800:]}")
        return seconds


def scip_edges(index: Index, root: Path, mapper: Mapper) -> Tuple[List[Dict], Counter]:
    """The index's call and reference edges, and a count of what was skipped."""
    skipped: Counter = Counter()
    defined: Dict[str, Tuple[str, int]] = {}
    for doc in index.documents:
        for occ in doc.occurrences:
            if occ.is_definition and occ.symbol and not occ.symbol.startswith("local "):
                defined.setdefault(occ.symbol, (doc.relative_path, occ.range[0] + 1))
    out = []
    for doc in index.documents:
        file = doc.relative_path
        try:
            lines = (root / file).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            lines = []
        scopes = [(occ.enclosing_range, occ.range[0] + 1) for occ in doc.occurrences
                  if occ.is_definition and occ.enclosing_range is not None
                  and descriptor_kind(occ.symbol) in ("method", "class")]
        for occ in doc.occurrences:
            if occ.is_definition:
                continue
            kind = descriptor_kind(occ.symbol)
            if kind == "local" or not occ.symbol:
                skipped["occurrences with no symbol or a local symbol (every kind, not only calls): silent"] += 1
                continue
            line0, col0, _, end_col = occ.range
            if _after_def_keyword(lines, line0, col0):
                skipped["a def or class name written as a reference (a redefinition): not an edge"] += 1
                continue
            called = _followed_by_paren(lines, occ.range[2], end_col)
            if kind == "method" or (kind == "class" and called):
                definite = True
            elif kind in ("term", "module") and called:
                definite = False
            else:
                continue                                   # not a call or reference of a function
            enclosing = [(rng, def_line) for rng, def_line in scopes if _contains(rng, line0, col0)]
            if enclosing:
                rng, def_line = max(enclosing, key=lambda item: (item[0][0], item[0][1]))   # innermost
                caller = mapper.symbol(file, def_line)
            else:
                caller = module_name(file)
            callee = None
            if definite:
                where = defined.get(occ.symbol)
                if where is None:
                    skipped["target defined outside the repository: dropped"] += 1
                    continue
                callee = mapper.symbol(*where)
                if callee is None:
                    skipped["target in the repository but not in the step's defines: not definite"] += 1
            out.append({"file": file, "line": line0 + 1, "col": col0, "caller": caller, "callee": callee,
                        "definite": definite and callee is not None, "called": called, "confidence": None,
                        "raw": f"{kind} {occ.symbol} roles={occ.symbol_roles}"})
    return out, skipped
