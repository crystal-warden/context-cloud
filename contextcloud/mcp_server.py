"""Context Cloud as MCP tools over stdio, so a local AI client asks for context instead of reading files.

    python -m contextcloud.mcp_server --repo <repo> --index <index.sqlite> [--build]

Tools: `context` (the pack for a symbol or `file:line`), `where`, `search`, `contested` (every certain call another
engine resolves to a different target, edge_evidence.py), `model_audit` (a model's traced verdict at each contested call,
model_audit.py, off unless configured), `on_path` and `reaches` (call paths, below), `between` and `outline` (module questions, modulequery.py), and two that keep the index
current: `save` (files changed on disk) and `buffer` (an unsaved editor buffer, the working tier).

**The resident path service.** `on_path` and `reaches` are answered from the derived
relations (the call graph's certified `edges`, value flow's `value_calls` and `vf_call_targets`) through one read-only
connection this process holds, with the call graph built from them once and kept, so a query is a search over a graph
already in memory, not a rebuild. The graph is valueflow.ValueFlow's (a certified call at its certainty, a candidate at
most likely, a call through a value at the weaker of its own and its target's certainty), and the answers are its
`path` and `on_path`. Before every query the store's version (SQLite's `data_version` on the held connection, which moves
whenever any connection commits, the indexer's included) is compared with the one the graph was built at; when it moved,
the graph is built again before answering, and the answer says so (`reloaded`).
"""
from __future__ import annotations

import argparse
import functools
import sqlite3
import json
import tempfile
import threading
from pathlib import Path
from typing import List

from mcp.server.mcpserver import MCPServer

from contextcloud import valueflow
from contextcloud.context import ContextBuilder
from contextcloud.indexer import Indexer
from contextcloud.store import Store
from contextcloud.syntax import Parser
from contextcloud.workspace import Refused


class PathService:
    """Call paths from the derived relations, through one held read-only connection, with the graph kept per tier until
    the store's version moves."""

    def __init__(self, index: Path):
        self.db = sqlite3.connect(f"file:{Path(index)}?mode=ro", uri=True, check_same_thread=False)
        self.flows: dict = {}          # tier -> (data_version, ValueFlow with its graph)
        self.builds = 0

    def version(self) -> int:
        return self.db.execute("PRAGMA data_version").fetchone()[0]

    def graph_rows(self, flow: valueflow.ValueFlow) -> dict:
        """ValueFlow.graph, read from the relations: the calls through a value the call graph did not certify, one row
        per target (vf_call_targets), then the call graph's calls at the other sites, in ValueFlow.graph's order."""
        from collections import defaultdict
        db, tier = self.db, flow.tier
        graph: dict = defaultdict(list)
        classes = {s for (s,) in db.execute("SELECT symbol FROM " + flow._symbols + " WHERE symbol_kind = 'class'")}
        valued = {(f, l, c) for f, l, c in db.execute(
            "SELECT file, name_line, name_col FROM value_calls WHERE tier = ? AND (cc_resolution IS NULL OR"
            " cc_resolution <> 'semantic') AND caller IS NOT NULL AND caller <> ''", (tier,))}
        for file, line, col, caller, call_certainty, target, certainty in db.execute(
                "SELECT t.file, t.line, t.col, t.caller, t.call_certainty, t.target, t.certainty FROM vf_call_targets t"
                " JOIN value_calls v ON v.tier = t.tier AND v.file = t.file AND v.line = t.line AND v.col = t.col"
                " AND v.end_line = t.end_line AND v.end_col = t.end_col WHERE t.tier = ? AND (v.cc_resolution IS NULL"
                " OR v.cc_resolution <> 'semantic') AND v.caller IS NOT NULL AND v.caller <> ''"
                " ORDER BY v.rowid, t.rowid", (tier,)):
            rank = min(valueflow._certainty_rank(call_certainty), valueflow._certainty_rank(certainty))
            graph[caller].append((target, rank, {"at": f"{file}:{line}:{col}", "by": "value flow",
                                                 "certainty": valueflow.NAMES[rank]}))
        for file, line, col, subject, target, resolution, candidates in db.execute(
                "SELECT file, line, col, subject, target, resolution, candidates FROM " + flow._edges +
                " WHERE kind = 'calls'"):
            if not subject or (file, line, col) in valued:
                continue
            evidence = {"at": f"{file}:{line}:{col}", "by": "call graph"}
            if resolution == "semantic" and target:
                for callee in ([target, f"{target}.__init__"] if target in classes else [target]):
                    graph[subject].append((callee, valueflow.CERTAIN, dict(evidence, certainty="certain")))
            else:
                for callee in json.loads(candidates or "[]"):
                    if isinstance(callee, str):
                        graph[subject].append((callee, min(valueflow.LIKELY, valueflow._certainty_rank(resolution)),
                                               dict(evidence, certainty=resolution)))
        return graph

    def flow(self, tier: str = "saved") -> tuple:
        """The tier's ValueFlow with its graph, built again when the store moved; and whether it was."""
        version = self.version()
        held = self.flows.get(tier)
        if held is not None and held[0] == version:
            return held[1], False
        flow = valueflow.ValueFlow(self.db, tier)
        flow._graph = self.graph_rows(flow)
        self.flows[tier] = (version, flow)
        self.builds += 1
        return flow, held is not None

    def on_path(self, sources: List[str], targets: List[str], tier: str = "saved") -> dict:
        """The strongest call path between any source and any target, in either direction (ValueFlow.on_path for each
        pair; the first pair at the strongest certainty, in the order given)."""
        import time
        started = time.perf_counter()
        flow, reloaded = self.flow(tier)
        order = {"certain": 3, "likely": 2, "unknown": 1, "none": 0}
        best, pair = {"certainty": "none", "path": [], "edges": [], "direction": None}, None
        for source in sources:
            for target in targets:
                found = flow.on_path(source, target)
                if order[found["certainty"]] > order[best["certainty"]]:
                    best, pair = found, [source, target]
        return dict(best, pair=pair, tier=flow.tier, reloaded=reloaded,
                    ms=round((time.perf_counter() - started) * 1000, 3))

    def reaches(self, source: str, goal: str, tier: str = "saved") -> dict:
        import time
        started = time.perf_counter()
        flow, reloaded = self.flow(tier)
        return dict(flow.path(source, goal), tier=flow.tier, reloaded=reloaded,
                    ms=round((time.perf_counter() - started) * 1000, 3))


class ServedIndex:
    """The index the tools answer from. Until a tool has to change it (`save`, `buffer`, a build, or a model audit that
    records verdicts) the index file is only read: the tools answer from a private copy in a temporary directory, made
    current there and certified there, and the index is not written, so it may be read only, shared with another reader
    that keys on its file identity, or made by an older version. The copy is made again when the index is changed by
    another process (its size or modified time moved). The first tool that must write opens the index itself, and from then
    on the server reads and writes it as one process always did."""

    def __init__(self, repo: Path, index: Path, parser: Parser, build: bool) -> None:
        self.repo, self.index, self.parser = repo, index, parser
        self.writer: Store | None = None
        self.indexer: Indexer | None = None
        self.copy_directory: tempfile.TemporaryDirectory | None = None
        self.copy: Store | None = None
        self.seen: tuple = ()
        self.builder: ContextBuilder | None = None
        self.paths: PathService | None = None
        if build or not index.is_file() or not self._copy_made().files("saved"):
            self.become_writer()
            self.indexer.index_all()
            self.refresh_readers()

    def _copy_made(self) -> Store:
        """The private copy, made again when the index file moved since it was copied. It is copied whole or not at all (a
        writer committing while it is read makes the copy start again, and IndexChanging is raised when it never holds still)."""
        if self.copy is None or Store.signature(self.index) != self.seen:
            self._drop_copy()
            self.copy_directory = tempfile.TemporaryDirectory(prefix="contextcloud-serve-")
            self.copy, self.seen = Store.private_copy(self.index, Path(self.copy_directory.name))
            self._close_readers()
        return self.copy

    def _drop_copy(self) -> None:
        if self.copy is not None:
            self.copy.close()
            self.copy = None
        if self.copy_directory is not None:
            self.copy_directory.cleanup()
            self.copy_directory = None

    def _close_readers(self) -> None:
        if self.builder is not None:
            self.builder.close()
            self.builder = None
        if self.paths is not None:
            self.paths.db.close()
            self.paths = None

    def become_writer(self) -> Indexer:
        """Open the index itself, which brings it up to the schema the code expects. Called by the first tool that writes."""
        if self.writer is None:
            self.index.parent.mkdir(parents=True, exist_ok=True)
            self.writer = Store(self.index)
            self.indexer = Indexer(self.repo, self.writer, self.parser)
            self._drop_copy()
            self._close_readers()
        return self.indexer

    @property
    def store(self) -> Store:
        return self.writer if self.writer is not None else self._copy_made()

    @property
    def file(self) -> Path:
        self.store
        return self.index if self.writer is not None else Path(self.copy_directory.name) / "index.sqlite"

    def get_builder(self) -> ContextBuilder:
        store = self.store                      # makes the copy again first when the index moved
        if self.builder is None:
            self.builder = ContextBuilder(self.file, self.repo, self.parser, witness_db=store.db)
        return self.builder

    def get_paths(self) -> PathService:
        self.store
        if self.paths is None:
            self.paths = PathService(self.file)
        return self.paths

    def refresh_readers(self) -> None:
        """A builder reads spans and text through caches; after a change it starts over."""
        self._close_readers()


def build_server(repo: Path, index: Path, build: bool = False) -> MCPServer:
    parser = Parser()
    served = ServedIndex(repo, index, parser, build)
    lock = threading.Lock()

    def serialized(tool):
        """Tools run on worker threads; one lock keeps the index, the builder and the parser single file."""
        @functools.wraps(tool)
        def run(*args, **kwargs):
            with lock:
                return tool(*args, **kwargs)
        return run

    def fresh() -> None:
        served.refresh_readers()

    server = MCPServer(
        name="context-cloud",
        instructions=("A live, certified index of the code base. Ask `context` for a symbol before reading files: "
                      "it returns the symbol's source, its callers, what it calls, and every call that cannot be "
                      "resolved statically with the reason. `semantic` means established with certainty. A call "
                      "marked `contested` is one Context Cloud resolved with certainty while another engine (Pyrefly, "
                      "scip-python) names a different target: both answers, why Context Cloud believed its own, and the "
                      "file and line are given; Context Cloud's answer is still its verdict, and you may trace the call "
                      "yourself to settle it. Where a model has traced a contested call, its verdict is shown beside "
                      "the contest as a model's reading, not proof."))

    @server.tool(description="Context pack for a symbol (dotted name, bare name, or file:line): source, callers, "
                             "callees, unresolved calls with reasons, writes, imports; cut to a token budget. `witness` adds a one-line "
                             "'rests on' beside each certain call.")
    @serialized
    def context(focus: str, budget: int = 4000, tier: str = "saved", witness: bool = False) -> str:
        try:
            return served.get_builder().pack(focus, budget, tier, witness).render()
        except LookupError as error:
            return f"No pack: {error}"

    @server.tool(description="Why a call is certain: the assumptions it rests on (one definition, no patch, no override ...), "
                             "each with its evidence (counts and file:line places) and what would break it; for a call "
                             "that is not certain, the rule that downgraded it and its note.")
    @serialized
    def witness(file: str, line: int, col: int = -1, tier: str = "saved", text: bool = False) -> str:
        from contextcloud import witness as W
        try:
            found = W.witness(served.store.db, tier, file, line, None if col < 0 else col)
        except sqlite3.DatabaseError as error:
            return json.dumps({"error": str(error)})
        if found is None:
            return json.dumps({"error": f"no call at {file}:{line}"})
        return W.as_text(found) if text else json.dumps(found, default=str)

    @server.tool(description="The counter-witness of a certain call: the smallest change to the known semantic world that "
                             "invalidates its certainty, whether re-indexing would see that change (`indexed` or `outside`), "
                             "what the index holds today, the violation edit, and the ordered alternatives.")
    @serialized
    def counter_witness(file: str, line: int, col: int = -1, tier: str = "saved", text: bool = False) -> str:
        from contextcloud import witness as W
        try:
            found = W.counter_witness(served.store.db, tier, file, line, None if col < 0 else col)
        except sqlite3.DatabaseError as error:
            return json.dumps({"error": str(error)})
        if found is None:
            return json.dumps({"error": f"no counter-witness at {file}:{line}"})
        return W.as_text(found) if text else json.dumps(found, default=str)

    @server.tool(description="Where a symbol is defined, called, imported and read.")
    @serialized
    def where(symbol: str, tier: str = "saved") -> str:
        return json.dumps(served.get_builder().analytics.where(symbol, tier), default=str)

    @server.tool(description="Every contested call: certain to Context Cloud, a different definite target to another "
                             "engine. Each with both answers, why Context Cloud believed its own, and the file and line to "
                             "trace. Optionally one file's.")
    @serialized
    def contested(file: str = "", tier: str = "saved") -> str:
        from contextcloud.edge_evidence import contests
        return json.dumps(contests(served.store.db, tier, file=file or None), default=str)

    @server.tool(description="A language model's traced verdict at each contested call (saved tier): it agrees with "
                             "Context Cloud, agrees with the other engine, names neither, or cannot tell, with its trace "
                             "and the lines it quoted. A model's reading, never proof: Context Cloud's answer stays its "
                             "verdict. Off unless CONTEXTCLOUD_MODEL_AUDIT and CONTEXTCLOUD_MODEL_AUDIT_MODEL name an "
                             "endpoint and a model; `ask` false only reads the verdicts recorded.")
    @serialized
    def model_audit(file: str = "", ask: bool = True) -> str:
        from contextcloud.edge_evidence import contests
        from contextcloud.model_audit import audit_contests
        from contextcloud.model_client import configured
        client = configured() if ask else None
        if client is not None:
            served.become_writer()          # the verdicts are recorded in the index
        found = contests(served.store.db, "saved", file=file or None)
        report = {"status": "off" if ask else "read", "contested": len(found)}
        if client is not None:
            report = audit_contests(served.store.db, repo.resolve(), found, client, served.store.events)
            served.store.db.commit()
            fresh()
        report["contests"] = contests(served.store.db, "saved", file=file or None)
        return json.dumps(report, default=str)

    @server.tool(description="Find symbols whose dotted name contains the text.")
    @serialized
    def search(name: str, tier: str = "saved") -> str:
        return json.dumps([{"symbol": s, "kind": k, "file": f, "line": l}
                           for s, k, f, l in served.get_builder().search(name, tier)])

    @server.tool(description="Is any of `sources` on a call path with any of `targets` (functions, or prefixes: a class "
                             "or a module), in either direction: the strongest path's certainty (certain, likely, unknown, "
                             "or none), the path and every edge's evidence, read from the index's derived relations by "
                             "a graph this server keeps until the index changes.")
    @serialized
    def on_path(sources: List[str], targets: List[str], tier: str = "saved") -> str:
        return json.dumps(served.get_paths().on_path(sources, targets, tier), default=str)

    @server.tool(description="The strongest call path from `source` to `goal` (a function, or a prefix: a class or a "
                             "module), its certainty the weakest edge on it, with every edge's evidence.")
    @serialized
    def reaches(source: str, goal: str, tier: str = "saved") -> str:
        return json.dumps(served.get_paths().reaches(source, goal, tier), default=str)

    @server.tool(description="Every call and import between two modules, packages or name prefixes (or repository file paths), "
                             "in both directions, each call certain, likely or unknown with its file and line. Counts "
                             "are whole; edges are capped at 50 per list unless `all` is true. Calls inside either side "
                             "are not counted, and two names that overlap are refused.")
    @serialized
    def between(a: str, b: str, all: bool = False) -> str:
        from contextcloud import modulequery
        paths = served.get_paths()
        flow, _ = paths.flow("saved")
        return json.dumps(modulequery.between(paths.db, flow.graph(), a, b, str(repo.resolve()),
                                              None if all else modulequery.CAP), default=str)

    @server.tool(description="The symbols a module, package or file defines (name, kind, file and line, in file then line "
                             "order), with the count per submodule for a package. Capped at 50 unless `all` is true; "
                             "the count is always whole.")
    @serialized
    def outline(x: str, all: bool = False) -> str:
        from contextcloud import modulequery
        return json.dumps(modulequery.outline(served.get_paths().db, x, str(repo.resolve()), None if all else modulequery.CAP),
                          default=str)

    @server.tool(description="Re-index files changed or deleted on disk (paths relative to the repository).")
    @serialized
    def save(changed: List[str], deleted: List[str] = []) -> str:
        result = served.become_writer().sync_saved(changed, deleted, note="mcp save")
        fresh()
        return json.dumps(result)

    @server.tool(description="Index an unsaved editor buffer for a file (the working tier).")
    @serialized
    def buffer(file: str, text: str) -> str:
        try:
            revision = served.become_writer().set_working(file, text)
        except Refused as error:
            return json.dumps({"refused": file, "reason": str(error)})
        fresh()
        return json.dumps({"revision": revision, "file": file})

    return server


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True)
    parser.add_argument("--index", required=True)
    parser.add_argument("--build", action="store_true", help="re-index the whole repository at start")
    args = parser.parse_args(argv)
    build_server(Path(args.repo), Path(args.index), args.build).run("stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
