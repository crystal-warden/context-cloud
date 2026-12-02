"""The analytical layer, in SQLite.

The live SQLite index is opened read-only through a `file:...?mode=ro` URI, and `function_profile`
joins the resolved relationships in the index with the parso syntax tree of the files on disk.
The scorer reads the index through here too, so the analytical path is the one the gate exercises.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from contextcloud.syntax import Parser, _walk

EDGE_COLUMNS = "file, kind, line, col, subject, name, binding, target, target_module, resolution"


class _Connection(sqlite3.Connection):
    def sql(self, query: str, params: tuple | list = ()) -> sqlite3.Cursor:
        return self.execute(query, params)


class Analytics:
    def __init__(self, index_path: Path, root: Optional[Path] = None) -> None:
        self.root = root.resolve() if root else None
        uri = f"file:{Path(index_path).resolve()}?mode=ro"
        self.con = sqlite3.connect(uri, uri=True, check_same_thread=False, factory=_Connection)
        self.con.execute("ATTACH DATABASE ? AS idx", (uri,))

    def close(self) -> None:
        self.con.close()

    def _view(self, table: str, tier: str) -> str:
        """The rows a tier sees. `working` is the editor's world: the unsaved buffer's facts for a file
        that has one, the saved facts for every other file."""
        if tier == "saved":
            return f"(SELECT * FROM {table} WHERE tier = 'saved')"
        return (f"(SELECT * FROM {table} WHERE tier = 'working' UNION ALL "
                f"SELECT * FROM {table} t WHERE tier = 'saved' AND NOT EXISTS "
                f"(SELECT 1 FROM files f WHERE f.file = t.file AND f.tier = 'working'))")

    def symbols(self, tier: str) -> List[Dict]:
        rows = self.con.execute(f"SELECT file, symbol, symbol_kind, line FROM {self._view('symbols', tier)}").fetchall()
        return [{"file": file, "symbol": symbol, "symbol_kind": kind, "line": line} for file, symbol, kind, line in rows]

    def edges(self, tier: str) -> List[Dict]:
        cursor = self.con.execute(f"SELECT {EDGE_COLUMNS} FROM {self._view('edges', tier)}")
        names = [column[0] for column in cursor.description]
        return [dict(zip(names, row)) for row in cursor.fetchall()]

    def where(self, symbol: str, tier: str = "saved") -> Dict[str, List]:
        """Where a symbol is defined, called, imported and read: the cross file question. `contested` lists the certain
        calls to it that another engine resolves elsewhere, and those another engine says reach it (edge_evidence.py),
        each with both answers, why Context Cloud believed its own, and where to trace it; its `called_from` rows stay
        `semantic`."""
        from contextcloud.edge_evidence import contests

        def rows(sql: str) -> List:
            return self.con.execute(sql, [symbol]).fetchall()
        return {
            "contested": contests(self.con, tier, symbol=symbol),
            "defined": rows(f"SELECT file, line, symbol_kind FROM {self._view('symbols', tier)} WHERE symbol = ? ORDER BY file, line"),
            "called_from": rows(f"SELECT file, line, subject, resolution FROM {self._view('edges', tier)} WHERE kind = 'calls' AND target = ? ORDER BY file, line"),
            "imported_by": rows(f"SELECT file, line, name FROM {self._view('edges', tier)} WHERE kind = 'imports' AND target = ? ORDER BY file, line"),
            "read_at": rows(f"SELECT file, line FROM {self._view('edges', tier)} WHERE kind = 'references' AND target = ? ORDER BY file, line"),
        }

    def function_profile(self, tier: str = "saved") -> List[tuple]:
        """Each function's size from the syntax tree joined with its resolved fan in and fan out: a
        query neither layer answers alone."""
        if self.root is None:
            raise ValueError("function_profile needs the repository root to read the files")
        sql = f"""
        WITH defs AS (
          SELECT file, symbol, line FROM {self._view('symbols', tier)} WHERE symbol_kind IN ('function', 'method')
        ), edges AS (SELECT * FROM {self._view('edges', tier)} WHERE kind = 'calls')
        SELECT d.symbol, d.file, d.line,
               (SELECT count(*) FROM edges e WHERE e.target = d.symbol AND e.resolution = 'semantic') AS fan_in,
               (SELECT count(*) FROM edges e WHERE e.subject = d.symbol) AS fan_out,
               (SELECT count(*) FROM edges e WHERE e.subject = d.symbol AND e.resolution <> 'semantic') AS unresolved_out
        FROM defs d
        ORDER BY d.file, d.line"""
        defs = self.con.execute(sql).fetchall()
        parser = Parser()
        ast: Dict[Tuple[str, int], Tuple[int, int]] = {}
        for path in sorted(self.root.rglob("*.py")):
            rel = str(path.relative_to(self.root))
            for node in _walk(parser.tree(path.read_text())):
                if node.type == "function_definition":
                    ast[(rel, node.line)] = (node.end_line - node.line + 1, sum(1 for _ in _walk(node)) - 1)
        return [(symbol, file, *ast[(file, line)], fan_in, fan_out, unresolved_out)
                for symbol, file, line, fan_in, fan_out, unresolved_out in defs if (file, line) in ast]
