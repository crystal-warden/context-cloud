"""The context pack: what a model needs to know about one symbol, from the index, bounded.

A pack is built around a focus (a symbol, or the function enclosing a file and line). It carries the
focus's source, the sites that call it, what it calls, the calls from it that cannot be resolved and
why, the attributes it writes, and its file's imports. Every item names its file, its lines and its
resolution, so the model can tell a fact the index established from one it could not. Items are ranked
and cut to a token budget; whatever is cut is still listed by name.

A call Context Cloud resolved with certainty that another engine names a different target for is `contested`
(edge_evidence.py): its item stays `semantic`, carries `contest` (every engine's answer, why Context Cloud believed its own,
and the file and line to trace), and is said so in the rendered pack. A contested call another engine says reaches the
focus is listed too (`contested_caller`). Nothing about a contest is cut for the budget.

The index is read through SQLite (the analytical layer); source text comes from the file on disk, or,
in the working tier, from the unsaved buffer.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from contextcloud.analytics import Analytics
from contextcloud.edge_evidence import contest_lines, contested_at
from contextcloud.syntax import Parser, _walk


def tokens(text: str) -> int:
    """A token estimate good enough for budgeting: four characters a token."""
    return max(1, len(text) // 4)


@dataclass
class Item:
    role: str                 # focus, caller, possible_caller, callee, external_callee, unresolved_call, writes, imports
    symbol: Optional[str]
    file: str
    line: int
    end_line: int
    resolution: str
    text: str
    note: Optional[str] = None
    rank: int = 0
    contest: Optional[Dict] = None      # when the call is contested (edge_evidence.contests)
    witness: Optional[str] = None       # a certified call's assumptions in one line (witness.one_line), when asked for

    @property
    def cost(self) -> int:
        return tokens(self.text) + 12 + (tokens(self.witness) if self.witness else 0)


@dataclass
class Pack:
    focus: str
    tier: str
    budget: int
    items: List[Item] = field(default_factory=list)
    omitted: List[str] = field(default_factory=list)

    @property
    def used(self) -> int:
        return sum(item.cost for item in self.items)

    def to_dict(self) -> Dict:
        return {"focus": self.focus, "tier": self.tier, "budget": self.budget, "used": self.used,
                "items": [asdict(item) for item in self.items], "omitted": self.omitted}

    def render(self) -> str:
        """Markdown for a model: sections by role, every item with its place and its certainty."""
        titles = [("focus", "Focus"), ("caller", "Called from (resolved)"),
                  ("possible_caller", "Possibly called from (not resolved; reason given)"),
                  ("contested_caller", "Contested calls another engine says reach this (Context Cloud resolves them "
                                       "elsewhere; trace them)"),
                  ("callee", "Calls (resolved)"),
                  ("external_callee", "Calls outside the workspace (the binding is certain; the code behind it was not read)"),
                  ("unresolved_call", "Calls that cannot be resolved statically"),
                  ("writes", "Attributes written"), ("imports", "Imports of the focus's module")]
        out = [f"# Context for `{self.focus}` ({self.tier} tier)",
               "Every item gives its file and lines and how it was established: `semantic` means the index "
               "resolved it with certainty; `unknown` or `heuristic` means it could not, with the reason; "
               "`contested` marks a certain call another engine resolves to a different target, with both answers."]
        for role, title in titles:
            members = [item for item in self.items if item.role == role]
            if not members:
                continue
            out.append(f"\n## {title}")
            for item in members:
                where = (f"{item.file}:{item.line}" if item.line else item.file) + (
                    f"-{item.end_line}" if item.end_line > item.line else "")
                certainty = f"{item.resolution}, contested" if item.contest else item.resolution
                label = f"[{certainty}] {where}" + (f" `{item.symbol}`" if item.symbol else "")
                if item.note:
                    label += f" ({item.note})"
                out.append(f"- {label}")
                if item.witness:
                    out.append(f"  rests on: {item.witness}")
                if item.contest:
                    out.extend("  " + line for line in contest_lines(item.contest))
                if item.text:
                    out.append("```python\n" + item.text.rstrip("\n") + "\n```")
        if self.omitted:
            out.append("\n## Left out for the budget (ask for any by name)")
            out.extend(f"- {name}" for name in self.omitted)
        return "\n".join(out) + "\n"


class ContextBuilder:
    def __init__(self, index_path: Path, root: Path, parser: Optional[Parser] = None, witness_db=None) -> None:
        self.index_path = index_path
        self.witness_db = witness_db        # a writable connection to the index, for `pack(..., witness=True)`
        self._own_witness_db = None
        self.root = root.resolve()
        self.analytics = Analytics(index_path, self.root)
        self.parser = parser or Parser()
        self._spans: Dict[Tuple[str, str], Dict[int, Tuple[int, int]]] = {}
        self._lines: Dict[Tuple[str, str], List[str]] = {}

    def close(self) -> None:
        self.analytics.close()
        if self._own_witness_db is not None:
            self._own_witness_db.close()

    def _witness_line(self, tier: str, file: str, line: int, col: Optional[int]) -> Optional[str]:
        """The one-line witness of the certified call at a place, or None (not certain, or no connection that can certify)."""
        import sqlite3
        from contextcloud import witness
        if self.witness_db is None:
            if self._own_witness_db is None:
                self._own_witness_db = sqlite3.connect(str(self.index_path), check_same_thread=False)
            self.witness_db = self._own_witness_db
        try:
            return witness.one_line(witness.witness(self.witness_db, tier, file, line, col)) or None
        except sqlite3.DatabaseError:
            return None

    # -- source text and spans, from the buffer in the working tier
    def _text(self, file: str, tier: str) -> str:
        if tier == "working":
            row = self.analytics.con.execute("SELECT text FROM buffers WHERE file = ?", [file]).fetchone()
            if row:
                return row[0]
        path = self.root / file
        return path.read_text() if path.exists() else ""

    def _source_lines(self, file: str, tier: str) -> List[str]:
        key = (file, tier)
        if key not in self._lines:
            self._lines[key] = self._text(file, tier).splitlines()
        return self._lines[key]

    def _def_spans(self, file: str, tier: str) -> Dict[int, Tuple[int, int]]:
        """Line of each function or class name -> (first line, last line) of its definition."""
        key = (file, tier)
        if key not in self._spans:
            spans: Dict[int, Tuple[int, int]] = {}
            text = self._text(file, tier)
            if text:
                for node in _walk(self.parser.tree(text)):
                    if node.type in ("function_definition", "class_definition"):
                        spans[node.line] = (node.line, node.end_line)
            self._spans[key] = spans
        return self._spans[key]

    def _span(self, file: str, line: int, tier: str) -> Tuple[int, int]:
        return self._def_spans(file, tier).get(line, (line, line))

    def _lines_text(self, file: str, start: int, end: int, tier: str) -> str:
        lines = self._source_lines(file, tier)
        return "\n".join(lines[start - 1:end])

    def _signature(self, file: str, line: int, tier: str) -> str:
        """The def line or lines up to the colon, and the first docstring line if there is one."""
        lines = self._source_lines(file, tier)
        out, index = [], line - 1
        while index < len(lines):
            out.append(lines[index])
            if lines[index].rstrip().endswith(":"):
                break
            index += 1
        for following in lines[index + 1:index + 3]:
            stripped = following.strip()
            if stripped.startswith(('"""', "'''")):
                out.append(following.split(stripped[:3])[0] + stripped[:3] + stripped[3:].split(stripped[:3])[0].strip()
                           + ("" if stripped.count(stripped[:3]) > 1 else " ..."))
                break
            if stripped:
                break
        return "\n".join(out)

    def _external(self, target: str, file: str, line: int, outside: str, dist: str, version: str) -> Item:
        """A callee in an installed package or the standard library (D3 O1, O3): its declared signature and docstring's
        first line when the interface holds them, and where it is, with the boundary said in words."""
        from contextcloud.external import boundary_note
        from contextcloud.interface import declared_by, lookup
        try:
            declared = lookup(self.analytics.con, target)
        except Exception:
            declared = None
        note = f"called at {file}:{line}; {boundary_note(outside, dist, version)}"
        if declared:
            text = declared["signature"]
            if declared["doc"]:
                text += f'\n    """{declared["doc"]}"""'
            note += f"; signature {declared_by(declared['source'], declared['dist'], declared['source_dist'])}"
            return Item("external_callee", target, declared["file"] or dist, declared["line"] or 0, declared["line"] or 0,
                        "semantic", text, note=note, rank=3)
        return Item("external_callee", target, dist, 0, 0, "semantic", "", note=note + "; no declared signature was read",
                    rank=3)

    # -- the focus
    def resolve_focus(self, focus: str, tier: str) -> List[Tuple[str, str, int]]:
        """(symbol, file, line) for a symbol, a `file:line`, or a bare name (all matches)."""
        view = self.analytics._view("symbols", tier)
        if ":" in focus and not focus.endswith(":"):
            file, line = focus.rsplit(":", 1)
            rows = self.analytics.con.execute(
                f"SELECT symbol, file, line FROM {view} WHERE file = ? AND symbol_kind IN ('function', 'method', 'class')",
                [file]).fetchall()
            best = None
            for symbol, sfile, sline in rows:
                start, end = self._span(sfile, sline, tier)
                if start <= int(line) <= end and (best is None or start >= best[2]):
                    best = (symbol, sfile, start)
            return [(best[0], best[1], best[2])] if best else []
        exact = self.analytics.con.execute(
            f"SELECT symbol, file, line FROM {view} WHERE symbol = ? ORDER BY file, line", [focus]).fetchall()
        if exact:
            return [tuple(row) for row in exact]
        return [tuple(row) for row in self.analytics.con.execute(
            f"SELECT symbol, file, line FROM {view} WHERE symbol LIKE ? AND symbol_kind IN ('function', 'method', 'class')"
            f" ORDER BY symbol", ["%." + focus]).fetchall()]

    def search(self, name: str, tier: str = "saved", limit: int = 25) -> List[Tuple]:
        view = self.analytics._view("symbols", tier)
        return self.analytics.con.execute(
            f"SELECT symbol, symbol_kind, file, line FROM {view} WHERE symbol LIKE ? AND symbol_kind <> 'parameter'"
            f" ORDER BY length(symbol), symbol LIMIT ?", [f"%{name}%", limit]).fetchall()

    # -- the pack
    def pack(self, focus: str, budget: int = 4000, tier: str = "saved", witness: bool = False) -> Pack:
        matches = self.resolve_focus(focus, tier)
        if not matches:
            raise LookupError(f"no symbol matches {focus!r}")
        if len(matches) > 1 and len({m[0] for m in matches}) > 1:
            raise LookupError(f"{focus!r} is ambiguous: " + ", ".join(sorted({m[0] for m in matches})))
        symbol, file, line = matches[0]
        edges = self.analytics._view("edges", tier)
        con = self.analytics.con
        candidates: List[Item] = []

        start, end = self._span(file, line, tier)
        candidates.append(Item("focus", symbol, file, start, end, "semantic", self._lines_text(file, start, end, tier), rank=0))

        short = symbol.rsplit(".", 1)[-1]
        # Contested calls (edge_evidence.py): those to the focus, and those another engine says reach it.
        contested = contested_at(con, tier, symbol=symbol)
        for cfile, cline, ccol, caller in con.execute(
                f"SELECT file, line, col, subject FROM {edges} WHERE kind = 'calls' AND target = ? AND resolution = 'semantic'"
                f" ORDER BY file, line", [symbol]).fetchall():
            candidates.append(Item("caller", caller, cfile, cline, cline, "semantic",
                                   self._lines_text(cfile, cline, cline, tier).strip(), rank=1,
                                   contest=contested.get((cfile, cline, ccol)),
                                   witness=self._witness_line(tier, cfile, cline, ccol) if witness else None))
        for (cfile, cline, _), contest in sorted(contested.items()):
            if contest["context_cloud"]["target"] != symbol:
                candidates.append(Item("contested_caller", contest["caller"], cfile, cline, cline, "semantic",
                                       self._lines_text(cfile, cline, cline, tier).strip(),
                                       note=f"Context Cloud resolves it to {contest['context_cloud']['target']}", rank=1,
                                       contest=contest))
        # Calls the index could not resolve but that may reach the focus: a certification rule fired on
        # an answer naming it, the focus is one of several candidates (a loop over functions, a variable
        # bound to one of two), or the unresolved callee's name is the focus's name.
        for cfile, cline, caller, resolution, note, raw, cands in con.execute(
                f"SELECT file, line, subject, resolution, note, raw_target, candidates FROM {edges} WHERE kind = 'calls'"
                f" AND resolution <> 'semantic' AND (raw_target = ? OR name = ? OR name LIKE ? OR candidates LIKE ?)"
                f" ORDER BY file, line", [symbol, short, "%." + short, f'%"{symbol}"%']).fetchall():
            listed = json.loads(cands) if cands else []
            if note:
                reason = note
            elif symbol in listed:
                reason = "one of several candidates: " + ", ".join(listed)
            else:
                reason = "unresolved call by the same name" if raw != symbol else None
            candidates.append(Item("possible_caller", caller, cfile, cline, cline, resolution,
                                   self._lines_text(cfile, cline, cline, tier).strip(), note=reason, rank=2))

        callee_rows = con.execute(
            f"SELECT line, col, name, target, resolution, note, raw_target, candidates, outside, dist, dist_version FROM {edges}"
            f" WHERE kind = 'calls' AND subject = ? AND file = ? ORDER BY line", [symbol, file]).fetchall()
        sym_view = self.analytics._view("symbols", tier)
        contested_here = contested_at(con, tier, file=file)
        for cline, ccol, name, target, resolution, note, raw, cands, outside, dist, version in callee_rows:
            if resolution == "semantic" and target:
                contest = contested_here.get((file, cline, ccol))
                place = con.execute(f"SELECT file, line FROM {sym_view} WHERE symbol = ? LIMIT 1", [target]).fetchone()
                if place:
                    candidates.append(Item("callee", target, place[0], place[1], place[1], "semantic",
                                           self._signature(place[0], place[1], tier), note=f"called at {file}:{cline}", rank=1,
                                           contest=contest,
                                           witness=self._witness_line(tier, file, cline, ccol) if witness else None))
                elif outside and not target.startswith("builtins."):
                    candidates.append(self._external(target, file, cline, outside, dist, version))
                    candidates[-1].contest = contest
                continue
            reason = note or ("candidates: " + ", ".join(json.loads(cands)) if cands and json.loads(cands)
                              else "no definition found statically")
            candidates.append(Item("unresolved_call", None, file, cline, cline, resolution,
                                   self._lines_text(file, cline, cline, tier).strip(), note=f"`{name}`: {reason}", rank=1))

        for wline, attribute, binding, target, resolution in con.execute(
                f"SELECT line, name, binding, target, resolution FROM {edges} WHERE kind = 'writes_attribute'"
                f" AND subject = ? AND file = ? ORDER BY line", [symbol, file]).fetchall():
            candidates.append(Item("writes", binding, file, wline, wline, resolution,
                                   self._lines_text(file, wline, wline, tier).strip(),
                                   note=f"writes `{attribute}`" + (f" on a {target}" if target else ""), rank=2))

        import_rows = con.execute(
            f"SELECT line, name, target, resolution FROM {edges} WHERE kind = 'imports' AND file = ? ORDER BY line",
            [file]).fetchall()
        if import_rows:
            text = "\n".join(f"{name} -> {target or 'unresolved'}" for _, name, target, _ in import_rows)
            candidates.append(Item("imports", None, file, import_rows[0][0], import_rows[-1][0], "semantic", text, rank=3))

        # Second hop: the signature of each resolved caller's function, so the model sees what kind of
        # code calls the focus without its whole body.
        for item in [c for c in candidates if c.role == "caller"]:
            place = con.execute(f"SELECT file, line FROM {sym_view} WHERE symbol = ? LIMIT 1", [item.symbol]).fetchone()
            if place:
                candidates.append(Item("caller", item.symbol, place[0], place[1], place[1], "semantic",
                                       self._signature(place[0], place[1], tier), note="the calling function", rank=4))

        pack = Pack(symbol, tier, budget)
        for item in sorted(candidates, key=lambda c: (c.rank, c.role, c.file, c.line)):
            if item.rank == 0 or item.contest or pack.used + item.cost <= budget:
                pack.items.append(item)
            else:
                pack.omitted.append(f"{item.role} {item.symbol or ''} {item.file}:{item.line}".replace("  ", " "))
        return pack
