"""The requirements graph: what the code must do, checked over the index at a stated strength.

A project keeps its requirements in `requirements.toml` beside its code. Each names a check template and
a scope (which symbols it governs). Evaluation turns them into verdicts, one per requirement and symbol
in scope: `met`, `not_met` or `unknown`, each with its strength and its evidence. A symbol the check
does not apply to (a route that reaches no sink) gets no verdict. A verdict is never more certain than
the edges it rests on: where the answer depends on a call the index could not resolve, it is unknown.

A pull request is reviewed by evaluating base and head and comparing: verdicts that became not met or
unknown, verdicts that became met, judgment reminders for changed symbols, and what was already failing.
"""
from __future__ import annotations

import json
import re
import shutil
import tempfile
import tomllib
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple

from contextcloud.analytics import Analytics
from contextcloud.indexer import Indexer, module_name
from contextcloud.store import Store
from contextcloud.syntax import Parser, _walk

CHECKS = ("guarded_reach", "paired_call", "exposed", "ordered_call", "judgment")
STRENGTHS = ("structural", "heuristic", "judgment")


@dataclass
class Requirement:
    id: str
    statement: str
    strength: str
    check: str
    scope: Dict
    source: str = ""
    params: Dict = field(default_factory=dict)


@dataclass
class Verdict:
    requirement: str
    symbol: str
    status: str            # met, not_met, unknown
    strength: str
    evidence: str
    file: str = ""
    line: int = 0

    def key(self) -> Tuple[str, str]:
        return (self.requirement, self.symbol)


def load(path: Path) -> List[Requirement]:
    data = tomllib.loads(path.read_text())
    out = []
    for raw in data.get("requirement", []):
        raw = dict(raw)
        req = Requirement(id=raw.pop("id"), statement=raw.pop("statement"), strength=raw.pop("strength"),
                          check=raw.pop("check"), scope=raw.pop("scope", {}), source=raw.pop("source", ""), params=raw)
        if req.check not in CHECKS or req.strength not in STRENGTHS:
            raise ValueError(f"{req.id}: unknown check {req.check!r} or strength {req.strength!r}")
        if req.check == "judgment" and req.strength != "judgment":
            raise ValueError(f"{req.id}: a judgment check has judgment strength")
        out.append(req)
    return out


class Graph:
    """The index, read once into the sets the checks need (saved tier)."""

    def __init__(self, analytics: Analytics) -> None:
        con = analytics.con
        self.symbols: Dict[str, Tuple[str, str, int]] = {}      # symbol -> (kind, file, line)
        for symbol, kind, file, line in con.execute(
                "SELECT symbol, symbol_kind, file, line FROM symbols WHERE tier = 'saved'").fetchall():
            self.symbols.setdefault(symbol, (kind, file, line))
        self.calls: Dict[str, List[Tuple[str, int]]] = defaultdict(list)        # caller -> [(callee, line)]
        self.unresolved: Dict[str, List[Tuple[str, int]]] = defaultdict(list)  # caller -> [(written name, line)]
        classes = {s for s, (k, _, _) in self.symbols.items() if k == "class"}
        for subject, target, name, line, resolution, module in con.execute(
                "SELECT subject, target, name, line, resolution, target_module FROM edges"
                " WHERE tier = 'saved' AND kind = 'calls'").fetchall():
            if resolution == "semantic" and target:
                self.calls[subject].append((target, line))
                if target in classes:
                    self.calls[subject].append((target + ".__init__", line))   # calling a class runs __init__
            else:
                self.unresolved[subject].append((name or "?", line))
        self.decorators: Dict[str, Set[str]] = defaultdict(set)
        self.unresolved_decorators: Dict[str, int] = defaultdict(int)
        for subject, target, resolution in con.execute(
                "SELECT subject, target, resolution FROM edges WHERE tier = 'saved' AND kind = 'decorated_by'").fetchall():
            if resolution == "semantic" and target:
                self.decorators[subject].add(target)
            else:
                self.unresolved_decorators[subject] += 1

    def module(self, symbol: str) -> str:
        file = self.symbols[symbol][1]
        return module_name(file)

    def closure(self, start: str) -> Set[str]:
        """Every function `start` can reach through resolved calls, itself included."""
        seen, todo = {start}, [start]
        while todo:
            for callee, _ in self.calls.get(todo.pop(), []):
                if callee not in seen:
                    seen.add(callee)
                    todo.append(callee)
        return seen

    def select(self, scope: Dict) -> List[str]:
        """The symbols a scope names: every selector given must hold."""
        out = []
        kinds = set(scope.get("kinds", ["function", "method"]))
        for symbol, (kind, file, _) in sorted(self.symbols.items()):
            if kind not in kinds:
                continue
            if "decorated_by" in scope and not self.decorators.get(symbol, set()) & set(scope["decorated_by"]):
                continue
            if "in_module" in scope and module_name(file) not in scope["in_module"]:
                continue
            if "calls" in scope and not {c for c, _ in self.calls.get(symbol, [])} & set(scope["calls"]):
                continue
            if scope.get("public") and symbol.rsplit(".", 1)[-1].startswith("_"):
                continue
            if "name" in scope and not re.search(scope["name"], symbol):
                continue
            out.append(symbol)
        return out

    def matches(self, target: str, spec: Dict) -> bool:
        if target in spec.get("symbols", []):
            return True
        return target in self.symbols and module_name(self.symbols[target][1]) in spec.get("in_module", [])


def _verdict(req: Requirement, symbol: str, graph: Graph, status: str, evidence: str) -> Verdict:
    _, file, line = graph.symbols[symbol]
    return Verdict(req.id, symbol, status, req.strength, evidence, file, line)


def evaluate(requirements: List[Requirement], graph: Graph) -> List[Verdict]:
    verdicts: List[Verdict] = []
    for req in requirements:
        scope = graph.select(req.scope)
        p = req.params
        if req.check == "guarded_reach":
            guard_decorators = set(p.get("guard", {}).get("decorated_by", []))
            guard_calls = set(p.get("guard", {}).get("calls", []))
            for symbol in scope:
                reach = graph.closure(symbol)
                sinks = sorted({callee for fn in reach for callee, _ in graph.calls.get(fn, []) if graph.matches(callee, p["sinks"])})
                guarded = bool(graph.decorators.get(symbol, set()) & guard_decorators) or bool(
                    {c for c, _ in graph.calls.get(symbol, [])} & guard_calls)
                open_calls = [(fn, name, line) for fn in sorted(reach) for name, line in graph.unresolved.get(fn, [])]
                if sinks and not guarded and graph.unresolved_decorators.get(symbol):
                    verdicts.append(_verdict(req, symbol, graph, "unknown",
                                             f"reaches {', '.join(sinks)}; no resolved guard, but a decorator could not be"
                                             f" resolved and may be one"))
                elif sinks:
                    status = "met" if guarded else "not_met"
                    verdicts.append(_verdict(req, symbol, graph, status,
                                             f"reaches {', '.join(sinks)}; {'guarded' if guarded else 'no guard'}"))
                elif open_calls and not guarded:
                    first = open_calls[0]
                    verdicts.append(_verdict(req, symbol, graph, "unknown",
                                             f"no guard, and {len(open_calls)} unresolved call(s) on the way may reach a sink"
                                             f" (first: `{first[1]}` in {first[0]} line {first[2]})"))
        elif req.check == "paired_call":
            # By default the required call may happen anywhere the function reaches through resolved calls
            # (an audit helper records the event); `direct = true` demands it in the function itself.
            direct = bool(p.get("direct", False))
            for symbol in scope:
                callees = {c for c, _ in graph.calls.get(symbol, [])}
                if p["when_calls"] not in callees:
                    continue
                reach = {symbol} if direct else graph.closure(symbol)
                via = sorted(fn for fn in reach if p["must_call"] in {c for c, _ in graph.calls.get(fn, [])})
                open_calls = [fn for fn in sorted(reach) if graph.unresolved.get(fn)]
                if via:
                    path = "" if via == [symbol] else f" through {via[0]}"
                    verdicts.append(_verdict(req, symbol, graph, "met", f"calls {p['when_calls']}; calls {p['must_call']}{path}"))
                elif open_calls:
                    verdicts.append(_verdict(req, symbol, graph, "unknown",
                                             f"calls {p['when_calls']}; {p['must_call']} not reached through resolved calls,"
                                             f" but {open_calls[0]} has unresolved calls"))
                else:
                    verdicts.append(_verdict(req, symbol, graph, "not_met", f"calls {p['when_calls']} and never reaches {p['must_call']}"))
        elif req.check == "exposed":
            entries = [s for s in graph.symbols if graph.decorators.get(s, set()) & set(p["entries"]["decorated_by"])]
            reached: Dict[str, str] = {}
            for entry in sorted(entries):
                for fn in graph.closure(entry):
                    reached.setdefault(fn, entry)
            unresolved_names = {name.rsplit(".", 1)[-1] for calls in graph.unresolved.values() for name, _ in calls}
            for symbol in scope:
                if symbol in reached:
                    verdicts.append(_verdict(req, symbol, graph, "met", f"reachable from {reached[symbol]}"))
                elif symbol.rsplit(".", 1)[-1] in unresolved_names:
                    verdicts.append(_verdict(req, symbol, graph, "unknown",
                                             "no resolved path from an entry point, but an unresolved call uses its name"))
                else:
                    verdicts.append(_verdict(req, symbol, graph, "not_met", "no path from any route or command"))
        elif req.check == "ordered_call":
            for symbol in scope:
                calls = graph.calls.get(symbol, [])
                later = [line for callee, line in calls if graph.matches(callee, p["later"])]
                if not later:
                    continue
                earlier = [line for callee, line in calls if callee == p["earlier"]]
                if earlier and min(earlier) < min(later):
                    verdicts.append(_verdict(req, symbol, graph, "met",
                                             f"{p['earlier']} at line {min(earlier)} before the first services call at line {min(later)} (line order)"))
                else:
                    where = f"at line {min(earlier)}" if earlier else "nowhere"
                    verdicts.append(_verdict(req, symbol, graph, "not_met",
                                             f"{p['earlier']} {where}; first services call at line {min(later)} (line order)"))
    return verdicts


# -- the source of a symbol with its decorators, to tell what a pull request changed
def symbol_texts(root: Path, graph: Graph, parser: Parser) -> Dict[str, str]:
    by_file: Dict[str, List[Tuple[str, int]]] = defaultdict(list)
    for symbol, (kind, file, line) in graph.symbols.items():
        if kind in ("function", "method", "class"):
            by_file[file].append((symbol, line))
    texts = {}
    for file, members in by_file.items():
        text = (root / file).read_text()
        lines = text.splitlines()
        spans = {}
        for node in _walk(parser.tree(text)):
            if node.type in ("function_definition", "class_definition"):
                start = node.parent.line if node.parent is not None and node.parent.type == "decorated_definition" else node.line
                spans[node.line] = (start, node.end_line)
        for symbol, line in members:
            start, end = spans.get(line, (line, line))
            texts[symbol] = "\n".join(lines[start - 1:end])
    return texts


@dataclass
class Review:
    head_verdicts: List[Verdict]
    base_verdicts: List[Verdict]
    new_failures: List[Verdict] = field(default_factory=list)     # not met or unknown at head, not so at base
    fixed: List[Verdict] = field(default_factory=list)            # failing at base, met or gone at head
    new_met: List[Verdict] = field(default_factory=list)
    already_failing: List[Verdict] = field(default_factory=list)
    reminders: List[Tuple[Requirement, str]] = field(default_factory=list)

    def render(self) -> str:
        def line(v: Verdict) -> str:
            label = v.status.replace("_", " ") + ("" if v.strength == "structural" else f", {v.strength}")
            return f"- **{v.requirement}** `{v.symbol}` ({v.file}:{v.line}): {label}. {v.evidence}"
        out = ["# Requirements check for this pull request",
               "`not met` and `met` are decided from the code graph at the strength shown; `unknown` means the "
               "graph cannot decide (an unresolved call), so a reviewer must. Heuristic verdicts approximate."]
        sections = [("Newly failing", self.new_failures), ("Newly met", self.new_met), ("Fixed", self.fixed),
                    ("Already failing before this change", self.already_failing)]
        for title, items in sections:
            if items:
                out.append(f"\n## {title}")
                out.extend(line(v) for v in items)
        if self.reminders:
            out.append("\n## Check by judgment (no automatic check exists)")
            out.extend(f"- **{req.id}** on `{symbol}`: {req.statement}" for req, symbol in self.reminders)
        if len(out) == 2:
            out.append("\nNo requirement changed status, and no judgment requirement covers a changed symbol.")
        return "\n".join(out) + "\n"


def analyze(root: Path, requirements: List[Requirement], parser: Parser) -> Tuple[List[Verdict], Graph, Dict[str, str]]:
    with tempfile.TemporaryDirectory(prefix="cc-req-") as tmp:
        index_path = Path(tmp) / "index.sqlite"
        store = Store(index_path)
        Indexer(root, store, parser).index_all()
        store.close()
        analytics = Analytics(index_path, root)
        try:
            graph = Graph(analytics)
        finally:
            analytics.close()
    return evaluate(requirements, graph), graph, symbol_texts(root, graph, parser)


def review(base: Path, head: Path, requirements: List[Requirement], parser: Optional[Parser] = None) -> Review:
    parser = parser or Parser()
    base_verdicts, _, base_texts = analyze(base, requirements, parser)
    head_verdicts, head_graph, head_texts = analyze(head, requirements, parser)
    before = {v.key(): v for v in base_verdicts}
    result = Review(head_verdicts, base_verdicts)
    for v in head_verdicts:
        old = before.get(v.key())
        failing = v.status != "met"
        if failing and (old is None or old.status == "met"):
            result.new_failures.append(v)
        elif failing:
            result.already_failing.append(v)
        elif old is None:
            result.new_met.append(v)
        elif old.status != "met":
            result.fixed.append(v)
    after = {v.key() for v in head_verdicts}
    result.fixed.extend(v for v in base_verdicts if v.status != "met" and v.key() not in after)
    changed = {s for s, text in head_texts.items() if base_texts.get(s) != text}
    for req in requirements:
        if req.check == "judgment":
            result.reminders.extend((req, symbol) for symbol in head_graph.select(req.scope) if symbol in changed)
    return result


def apply_changes(base: Path, changes: Path, into: Path) -> None:
    shutil.copytree(base, into)
    for path in changes.rglob("*.py"):
        target = into / path.relative_to(changes)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(path.read_text())
