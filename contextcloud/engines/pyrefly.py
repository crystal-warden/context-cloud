"""Pyrefly as a second, offline evidence source beside Jedi: what does a call resolve to, by Pyrefly's types?

**The engine.** `pyrefly tsp` (Pyrefly 1.4.0) is a Type Server Protocol 0.4.1 server over stdio with LSP framing. It
takes LSP's `initialize`, `initialized` and text document synchronisation (`didOpen`, `didChange`, `didClose`), and
answers the `typeServer/*` requests. Its `initialize` result advertises the usual LSP capabilities (definition,
references, call hierarchy, hover and more), but in `tsp` mode every one of those requests is refused with
`-32601 TSP server does not support LSP method`; they belong to `pyrefly lsp`, a different server. So the adapter uses
TSP only, and of TSP, `typeServer/getComputedType`.

**Why the computed type of the callee.** For a call `f(...)` or `x.m(...)`, the computed type of the callee expression
(`f`, or the whole `x.m`) is the type of the very value being called, from Pyrefly's code flow: a function type whose
`declaration` names the `def` (its file and the range of its name), a class object for a constructor call, a union
for a value that may be one of several functions, an overload set, or `any`/`unknown` when Pyrefly cannot tell. That
answers the question directly, follows aliases (`f = charge; f()`) the way a definition lookup does not, and turns
"several possible targets" into a union rather than into nothing. `getDeclaredType` answers only for the written
annotation, and `getExpectedType` for the type the context wants, so neither is the callee.

**Positions.** Context Cloud stores a call at the call's 1 based line and the 0 based column of the callee name in
characters (code points), as Jedi counts (`syntax.CallSite.col`, `edges.col`). A TSP node is a URI and an LSP range in
zero based lines and UTF-16 code units. The adapter finds, with `ast`, the call whose callee name starts there and
sends the range of the whole callee expression: Pyrefly answers `null` for the range of the attribute name `m` alone
in `x.m`, and the type of the bound method for the range of `x.m`.

**Normalising.** A declaration's file and the start of its name are turned into Context Cloud's symbol form, the dotted
name the store uses (`orders.checkout`, `cart.Cart.add`), by parsing the target file with Context Cloud's own syntax
layer and taking the definition that starts at that position. A target outside the workspace is named the same way
from the search path that contains it (`typeServer/getPythonSearchPaths`) and marked `outside`.

**Failure.** The client is one `pyrefly tsp` process per workspace root, started once and kept. Every request has a
timeout. A missing binary, a version older than `MIN_VERSION`, an incompatible protocol, a failed handshake or a
crashed process all make the engine `available == False` with a reason; `resolve_calls` then answers every site
`unavailable` and never raises, so Context Cloud carries on with Jedi alone.

    PYREFLY=/path/to/pyrefly python -m contextcloud.engines.pyrefly <root> <file> <line>:<col> ...
"""
from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import quote, unquote, urlparse

from contextcloud.engines.lsp import LspClosed, LspConnection, LspError, LspTimeout, spawn
from contextcloud import pyparse

ENV_BINARY = "CONTEXTCLOUD_PYREFLY"
MIN_VERSION = (1, 4, 0)
PROTOCOL = "0.4"                       # TSP is 0.x: a minor version change may break, a patch may not

# TSP enums (typeServerProtocol.ts, Pylance 2026.4.1)
KIND_BUILTIN, KIND_DECLARED, KIND_FUNCTION, KIND_CLASS, KIND_UNION, KIND_MODULE, KIND_TYPEVAR, KIND_OVERLOADED, \
    KIND_SYNTHESIZED, KIND_REFERENCE, KIND_OVERLOAD_RESULT = range(11)
FLAG_INSTANTIABLE, FLAG_INSTANCE = 1 << 0, 1 << 1
DECL_REGULAR = 0
STALE_SNAPSHOT = -32802


def find_binary(explicit: Optional[str] = None) -> Optional[Path]:
    """The Pyrefly binary: the argument, else `$CONTEXTCLOUD_PYREFLY`, else `pyrefly` on the PATH. No machine's own
    path is built in: this module ships inside Journeyman's packs, where the toolchain puts Pyrefly on the PATH."""
    for candidate in (explicit, os.environ.get(ENV_BINARY)):
        if candidate and Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return Path(candidate)
    found = shutil.which("pyrefly")
    return Path(found) if found else None


def parse_version(text: str) -> Optional[Tuple[int, ...]]:
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", text or "")
    return tuple(int(part) for part in match.groups()) if match else None


# ----------------------------------------------------------------------------------------------- positions

def utf16_col(line_text: str, col: int) -> int:
    """A column in code points (as Jedi counts) as UTF-16 code units (as LSP counts)."""
    return len(line_text[:col].encode("utf-16-le")) // 2


def from_utf16(line_text: str, units: int) -> int:
    """A column in UTF-16 code units as code points."""
    return len(line_text.encode("utf-16-le")[:2 * units].decode("utf-16-le", errors="ignore"))


def _byte_to_char(line_text: str, offset: int) -> int:
    return len(line_text.encode("utf-8")[:offset].decode("utf-8", errors="ignore"))


def call_spans(text: str, tree: Optional[ast.AST]) -> Dict[Tuple[int, int], List[Tuple[int, Tuple[int, int, int, int]]]]:
    """Every call in a parsed text whose callee is a name or an attribute, by the position of its callee name (1 based
    line, 0 based code point column): [(the line the call starts on, the callee expression's span)], in `ast.walk`
    order. Built once per file and text, so a file's sites are matched without walking its tree once each."""
    lines = text.splitlines()
    spans: Dict[Tuple[int, int], List[Tuple[int, Tuple[int, int, int, int]]]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name):
            name_line, name_byte = func.lineno, func.col_offset
        elif isinstance(func, ast.Attribute):
            name_line, name_byte = func.end_lineno, func.end_col_offset - len(func.attr.encode("utf-8"))
        else:
            continue
        if name_line > len(lines) or func.end_lineno > len(lines):
            continue
        span = (func.lineno, _byte_to_char(lines[func.lineno - 1], func.col_offset),
                func.end_lineno, _byte_to_char(lines[func.end_lineno - 1], func.end_col_offset))
        spans.setdefault((name_line, _byte_to_char(lines[name_line - 1], name_byte)), []).append((node.lineno, span))
    return spans


def callee_span(text: str, line: int, col: int, tree: Optional[ast.AST] = None,
                spans: Optional[Dict] = None) -> Optional[Tuple[int, int, int, int]]:
    """The callee expression of the call whose callee name starts at 1 based `line`, 0 based code point `col`: `f` for
    `f(...)`, the whole `x.m` for `x.m(...)`. (start_line, start_col, end_line, end_col), lines 1 based, columns in
    code points; None when no call there names its callee with a name.

    Context Cloud stores a call at the line the call starts on and the column of its callee name, which for a chained
    call split over lines (`hmac.new(` on one line, `).hexdigest()` on a later one) is on that later line, so the
    column is matched on the name's own line first, then on the line the call starts. In a file `ast` reads, only a
    call that matches is ever asked about. `spans` is `call_spans` of the same text, when the caller has it."""
    parsed = tree
    if parsed is None and spans is None:
        try:
            parsed = pyparse.parse(text)
        except (SyntaxError, ValueError):
            parsed = None
    lines = text.splitlines()
    if spans is None and parsed is not None:
        spans = call_spans(text, parsed)
    if spans is not None:
        here = spans.get((line, col), [])
        if here:
            return here[0][1]
        for name_line in sorted({l for (l, c) in spans if c == col and l > line}):
            for start, span in spans[(name_line, col)]:
                if start == line:
                    return span
        return None                                  # a readable file: only a call that matches is ever asked
    # A buffer `ast` cannot read (an unsaved, half typed edit): the identifier alone, which answers for a plain name.
    if 0 < line <= len(lines):
        match = re.match(r"[^\W\d]\w*", lines[line - 1][col:])
        if match and (col == 0 or not (lines[line - 1][col - 1].isalnum() or lines[line - 1][col - 1] == "_")):
            return (line, col, line, col + match.end())
    return None


def path_to_uri(path: Path) -> str:
    return "file://" + quote(str(path.resolve()))


def uri_to_path(uri: str) -> Optional[Path]:
    parsed = urlparse(uri)
    return Path(unquote(parsed.path)) if parsed.scheme == "file" else None


# ----------------------------------------------------------------------------------------------- answers

@dataclass
class Target:
    target: Optional[str]          # Context Cloud's dotted symbol, or None when the declaration could not be named
    file: Optional[str]            # relative to the workspace root, or an absolute path when `outside`
    line: Optional[int]            # 1 based line of the declaration's name
    kind: str                      # function, class (a constructor call)
    outside: bool = False
    located: str = "position"      # `position`: at the declaration's range; `by name`: see PyreflyEngine._add

    def as_dict(self) -> Dict:
        return {"target": self.target, "file": self.file, "line": self.line, "kind": self.kind, "outside": self.outside,
                "located": self.located}


@dataclass
class Answer:
    """Pyrefly's answer at one call site. `status` is `definite` (one target), `candidates` (several, from a union or
    an overload set naming more than one symbol), `none` (Pyrefly typed the callee as nothing we can name: `any`,
    `unknown`, a module, a callable instance, a synthesized function) or `unavailable` (no answer: the engine is down,
    the request timed out, the site has no callee name)."""
    file: str
    line: int
    col: Optional[int]
    status: str
    targets: List[Target] = field(default_factory=list)
    why: Optional[str] = None
    raw_kind: Optional[int] = None
    seconds: Optional[float] = None

    def as_dict(self) -> Dict:
        out = {"file": self.file, "line": self.line, "col": self.col, "status": self.status,
               "targets": [t.as_dict() for t in self.targets]}
        if self.status == "definite":
            out.update({"target": self.targets[0].target, "target_file": self.targets[0].file,
                        "target_line": self.targets[0].line})
        for key in ("why", "raw_kind", "seconds"):
            if getattr(self, key) is not None:
                out[key] = getattr(self, key)
        return out


class Namer:
    """A declaration's file and name position -> Context Cloud's dotted symbol, from Context Cloud's own syntax layer
    (the same definitions the indexer stores). Parsed files are cached by path and modification time; an open buffer
    is named from its text."""

    def __init__(self, root: Path) -> None:
        from contextcloud.syntax import Parser
        self.root = root.resolve()
        self.parser = Parser()
        self.search_paths: List[Path] = []
        self._cache: Dict[str, Tuple[Any, Dict[Tuple[int, int], Tuple[str, str]]]] = {}
        self._lines: Dict[str, Tuple[int, List[str]]] = {}

    def lines(self, path: Path) -> List[str]:
        """A target file's lines as on disk, cached by modification time: one read per file, not one per call site."""
        stat = path.stat()
        stamp = (stat.st_mtime_ns, stat.st_size)
        cached = self._lines.get(str(path))
        if cached is None or cached[0] != stamp:
            cached = (stamp, path.read_text(encoding="utf-8", errors="replace").splitlines())
            self._lines[str(path)] = cached
        return cached[1]

    def module_for(self, path: Path) -> Tuple[Optional[str], bool]:
        from contextcloud.indexer import module_name
        try:
            return module_name(str(path.relative_to(self.root))), False
        except ValueError:
            pass
        for base in sorted(self.search_paths, key=lambda p: len(str(p)), reverse=True):
            try:
                rel = path.relative_to(base)
            except ValueError:
                continue
            name = module_name(str(rel.with_suffix(".py")))
            return re.sub(r"-stubs(?=\.|$)", "", name), True
        return None, True

    def definitions(self, path: Path, text: Optional[str]) -> Dict[Tuple[int, int], Tuple[str, str]]:
        key = str(path)
        stamp: Any = ("text", hash(text)) if text is not None else None
        if stamp is None:
            try:
                stamp = path.stat().st_mtime_ns
            except OSError:
                return {}
        cached = self._cache.get(key)
        if cached and cached[0] == stamp:
            return cached[1]
        module, _ = self.module_for(path)
        at: Dict[Tuple[int, int], Tuple[str, str]] = {}
        if module is not None:
            try:
                source = text if text is not None else path.read_text(encoding="utf-8", errors="replace")
                for d in self.parser.analyze(source, module).definitions:
                    if d.symbol_kind in ("function", "method", "class"):
                        at.setdefault((d.line, d.col), (d.symbol, d.symbol_kind))
            except Exception:                              # an unreadable target names nothing, it does not fail
                at = {}
        self._cache[key] = (stamp, at)
        return at


class PyreflyEngine:
    """One long lived `pyrefly tsp` per workspace root. Construct, check `available`, call `resolve_calls`, `close`."""

    name = "pyrefly"

    def __init__(self, root: Path, binary: Optional[str] = None, start_timeout: float = 30.0,
                 request_timeout: float = 10.0, sync_timeout: float = 5.0,
                 connection: Optional[LspConnection] = None) -> None:
        self.root = Path(root).resolve()
        self.request_timeout = request_timeout
        self.sync_timeout = sync_timeout
        self.snapshot = 0
        self._changed_after: Optional[int] = None    # the snapshot before the last change sent, until it advances
        self.available = False
        self.reason: Optional[str] = None
        self.version: Optional[str] = None
        self.protocol: Optional[str] = None
        self.capabilities: Dict = {}
        self.timings: Dict[str, float] = {}
        self.namer = Namer(self.root)
        self.buffers: Dict[str, Tuple[int, str]] = {}          # relative file -> (version, text)
        self._lock = threading.RLock()
        self.conn: Optional[LspConnection] = connection
        self.binary = None if connection is not None else find_binary(binary)
        self._start(start_timeout)

    # ------------------------------------------------------------------------------------------ lifecycle

    def _fail(self, why: str) -> None:
        self.available = False
        self.reason = why
        if self.conn is not None:
            tail = [line for line in self.conn.stderr_tail if line.strip()][-3:]
            if tail and "stderr" not in why:
                self.reason = f"{why} (stderr: {' | '.join(tail)})"
            self.conn.shutdown(timeout=1.0)

    def _start(self, timeout: float) -> None:
        started = time.perf_counter()
        if self.conn is None:
            if self.binary is None:
                self.reason = f"pyrefly not found (set ${ENV_BINARY})"
                return
            try:
                out = subprocess.run([str(self.binary), "--version"], capture_output=True, text=True, timeout=10)
            except (OSError, subprocess.TimeoutExpired) as error:
                self.reason = f"pyrefly --version failed: {error}"
                return
            self.version = out.stdout.strip()
            version = parse_version(self.version)
            if version is None or version < MIN_VERSION:
                self.reason = f"pyrefly too old or unrecognised: {self.version!r}, need {'.'.join(map(str, MIN_VERSION))}+"
                return
            try:
                self.conn = spawn([str(self.binary), "tsp"], str(self.root), self._server_request)
            except OSError as error:
                self.reason = f"pyrefly tsp did not start: {error}"
                return
        uri = path_to_uri(self.root)
        try:
            result = self.conn.request("initialize", {
                "processId": os.getpid(), "rootUri": uri, "rootPath": str(self.root),
                "workspaceFolders": [{"uri": uri, "name": self.root.name}],
                "capabilities": {"general": {"positionEncodings": ["utf-16"]},
                                 "workspace": {"configuration": True, "workspaceFolders": True},
                                 "textDocument": {"synchronization": {"didSave": False}}},
                "clientInfo": {"name": "contextcloud"}}, timeout=timeout)
            self.capabilities = (result or {}).get("capabilities", {})
            self.version = self.version or ((result or {}).get("serverInfo") or {}).get("version")
            encoding = self.capabilities.get("positionEncoding", "utf-16")
            if encoding != "utf-16":
                return self._fail(f"pyrefly chose position encoding {encoding!r}; the adapter speaks utf-16")
            self.conn.notify("initialized", {})
            self.protocol = self.conn.request("typeServer/getSupportedProtocolVersion", None, timeout=timeout)
            if not isinstance(self.protocol, str) or not (self.protocol == PROTOCOL or self.protocol.startswith(PROTOCOL + ".")):
                return self._fail(f"unsupported Type Server Protocol {self.protocol!r}, need {PROTOCOL}.x")
            self._snapshot()
            try:
                paths = self.conn.request("typeServer/getPythonSearchPaths",
                                          {"fromUri": uri, "snapshot": self.snapshot}, timeout=timeout) or []
                self.namer.search_paths = [p for p in (uri_to_path(x) if "://" in x else Path(x) for x in paths) if p]
            except (LspError, LspTimeout):
                pass                                        # naming outside targets is a nicety, not a need
        except (LspError, LspTimeout, LspClosed) as error:
            return self._fail(f"handshake failed: {error}")
        self.timings["start"] = time.perf_counter() - started
        self.available = True

    def _server_request(self, method: str, params: Any) -> Any:
        if method == "workspace/configuration":
            return [{} for _ in (params or {}).get("items", [])]
        return None                                         # registerCapability, workDoneProgress/create, ...

    def close(self) -> None:
        with self._lock:
            if self.conn is not None:
                self.conn.shutdown()
            self.available = False
            self.reason = self.reason or "closed"

    def __enter__(self) -> "PyreflyEngine":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def rss_kb(self) -> Optional[int]:
        """The resident set size of the pyrefly process, from /proc (Linux), in KiB."""
        if self.conn is None:
            return None
        try:
            for line in Path(f"/proc/{self.conn.process.pid}/status").read_text().splitlines():
                if line.startswith("VmRSS:"):
                    return int(line.split()[1])
        except (OSError, ValueError):
            return None
        return None

    def _snapshot(self) -> int:
        self.snapshot = int(self.conn.request("typeServer/getSnapshot", None, timeout=self.request_timeout))
        return self.snapshot

    def _note_change(self) -> None:
        if self._changed_after is None:
            self._changed_after = self._snapshot()

    def _wait_for_recheck(self) -> None:
        """After a change is sent, Pyrefly answers from its old state until its recheck commits and the snapshot
        advances (`typeServer/snapshotChanged`); a query sent at once gets the old answer. Wait for the advance, at most
        `sync_timeout` (a change that alters nothing may never advance it); the name check in `_add` guards the rest."""
        if self._changed_after is None:
            return
        before = self._changed_after
        self.conn.wait_for("typeServer/snapshotChanged", lambda p: isinstance(p, dict) and (p.get("new") or 0) > before,
                           timeout=self.sync_timeout)
        self._changed_after = None

    def _check_alive(self) -> bool:
        if self.available and self.conn is not None and self.conn.closed:
            self._fail(f"pyrefly stopped: {self.conn.closed}")
        return self.available

    # ------------------------------------------------------------------------------------------ buffers

    def _uri(self, file: str) -> str:
        return path_to_uri(self.root / file)

    def set_buffer(self, file: str, text: str) -> bool:
        """Tell Pyrefly the unsaved text of `file` (relative to the root): `didOpen` the first time, a whole text
        `didChange` after. Answers about `file`, and about files that import it, then follow the buffer."""
        with self._lock:
            if not self._check_alive():
                return False
            try:
                self._note_change()
                if file in self.buffers:
                    version = self.buffers[file][0] + 1
                    self.conn.notify("textDocument/didChange", {"textDocument": {"uri": self._uri(file), "version": version},
                                                                "contentChanges": [{"text": text}]})
                else:
                    version = 1
                    self.conn.notify("textDocument/didOpen", {"textDocument": {
                        "uri": self._uri(file), "languageId": "python", "version": version, "text": text}})
            except (LspClosed, LspTimeout, LspError) as error:
                self._fail(f"pyrefly stopped: {error}")
                return False
            self.buffers[file] = (version, text)
            return True

    def drop_buffer(self, file: str) -> None:
        """`didClose`: Pyrefly reads `file` from disk again."""
        with self._lock:
            if file in self.buffers and self._check_alive():
                try:
                    # the disk's text replaces the buffer's: the next query waits for that recheck like any change
                    self._note_change()
                    self.conn.notify("textDocument/didClose", {"textDocument": {"uri": self._uri(file)}})
                except (LspClosed, LspTimeout, LspError) as error:
                    self._fail(f"pyrefly stopped: {error}")
            self.buffers.pop(file, None)

    def saved(self, changed: Iterable[str] = (), deleted: Iterable[str] = (), created: Iterable[str] = ()) -> bool:
        """Files written or removed on disk (relative to the root): `workspace/didChangeWatchedFiles`. Pyrefly 1.4.0
        does not watch the disk itself in `tsp` mode; without this a long lived server answers from the old text."""
        changes = ([{"uri": self._uri(f), "type": 1} for f in created] + [{"uri": self._uri(f), "type": 2} for f in changed]
                   + [{"uri": self._uri(f), "type": 3} for f in deleted])
        with self._lock:
            if not self._check_alive():
                return False
            if changes:
                try:
                    self._note_change()
                    self.conn.notify("workspace/didChangeWatchedFiles", {"changes": changes})
                except (LspClosed, LspTimeout, LspError) as error:
                    self._fail(f"pyrefly stopped: {error}")
                    return False
            return True

    def _text(self, file: str) -> Optional[str]:
        if file in self.buffers:
            return self.buffers[file][1]
        try:
            return (self.root / file).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None

    # ------------------------------------------------------------------------------------------ queries

    def computed_type(self, file: str, span: Tuple[int, int, int, int], text: str) -> Any:
        """`typeServer/getComputedType` of the node at `span` (1 based lines, code point columns), retried once on a
        stale snapshot."""
        lines = text.splitlines() or [""]
        start_line, start_col, end_line, end_col = span
        rng = {"start": {"line": start_line - 1, "character": utf16_col(lines[start_line - 1], start_col)},
               "end": {"line": end_line - 1, "character": utf16_col(lines[end_line - 1], end_col)}}
        for attempt in (0, 1):
            try:
                return self.conn.request("typeServer/getComputedType",
                                         {"arg": {"uri": self._uri(file), "range": rng}, "snapshot": self.snapshot},
                                         timeout=self.request_timeout)
            except LspError as error:
                if error.code == STALE_SNAPSHOT and attempt == 0:
                    self._snapshot()
                    continue
                raise

    def resolve_calls(self, file: str, sites: Iterable[Any]) -> List[Answer]:
        """Pyrefly's answer for each call site in `file` (relative to the root). A site is a (line, col) pair or a dict
        with `line` and `col`: the call's 1 based line and the 0 based code point column of the callee name, as Context
        Cloud's edges store them. Never raises; an engine that is down answers `unavailable`."""
        sites = [(s["line"], s.get("col")) if isinstance(s, dict) else (s[0], s[1]) for s in sites]
        with self._lock:
            if not self._check_alive():
                return [Answer(file, line, col, "unavailable", why=self.reason) for line, col in sites]
            text = self._text(file)
            if text is None:
                return [Answer(file, line, col, "unavailable", why="file not readable") for line, col in sites]
            try:
                tree = pyparse.parse(text)
            except (SyntaxError, ValueError):
                tree = None
            spans = call_spans(text, tree) if tree is not None else None
            try:
                self._wait_for_recheck()
                self._snapshot()
            except (LspError, LspTimeout, LspClosed) as error:
                self._check_alive()
                return [Answer(file, line, col, "unavailable", why=f"getSnapshot: {error}") for line, col in sites]
            out = []
            for line, col in sites:
                out.append(self._resolve_one(file, line, col, text, tree, spans))
                if not self.available:                       # it died mid-way: the rest are unavailable too
                    out += [Answer(file, l, c, "unavailable", why=self.reason) for l, c in sites[len(out):]]
                    break
            return out

    def _resolve_one(self, file: str, line: int, col: Optional[int], text: str, tree, spans=None) -> Answer:
        if col is None:
            return Answer(file, line, col, "unavailable", why="the callee is not a name")
        span = callee_span(text, line, col, tree, spans)
        if span is None:
            return Answer(file, line, col, "unavailable", why="no call names its callee at this position")
        started = time.perf_counter()
        try:
            result = self.computed_type(file, span, text)
        except LspTimeout as error:
            return Answer(file, line, col, "unavailable", why=str(error), seconds=time.perf_counter() - started)
        except LspError as error:
            return Answer(file, line, col, "unavailable", why=str(error), seconds=time.perf_counter() - started)
        except LspClosed as error:
            self._fail(f"pyrefly stopped: {error}")
            return Answer(file, line, col, "unavailable", why=self.reason)
        seconds = time.perf_counter() - started
        answer = self.interpret(result)
        answer.file, answer.line, answer.col, answer.seconds = file, line, col, round(seconds, 6)
        return answer

    # ------------------------------------------------------------------------------------------ interpretation

    def interpret(self, result: Any) -> Answer:
        """A computed type -> definite, candidates or none, with targets in Context Cloud's symbol form."""
        if not isinstance(result, dict):
            return Answer("", 0, None, "none", why="no type")
        ids: Dict[int, Dict] = {}

        def index(node: Any) -> None:
            if isinstance(node, dict):
                if "id" in node and "kind" in node and node.get("kind") != KIND_REFERENCE:
                    ids.setdefault(node["id"], node)
                for value in node.values():
                    index(value)
            elif isinstance(node, list):
                for value in node:
                    index(value)

        index(result)
        targets: List[Target] = []
        vague: List[str] = []

        def deref(t: Dict) -> Dict:
            seen = 0
            while isinstance(t, dict) and t.get("kind") == KIND_REFERENCE and seen < 20:
                t = ids.get(t.get("typeReferenceId"), {})
                seen += 1
            return t

        def walk(t: Dict, depth: int = 0) -> None:
            t = deref(t)
            kind = t.get("kind") if isinstance(t, dict) else None
            if depth > 8 or kind is None:
                vague.append("unreadable")
            elif kind == KIND_UNION:
                for sub in t.get("subTypes") or []:
                    walk(sub, depth + 1)
            elif kind == KIND_OVERLOADED:
                impl = t.get("implementation")
                for sub in ([impl] if impl else []) + list(t.get("overloads") or []):
                    walk(sub, depth + 1)
            elif kind == KIND_FUNCTION:
                self._add(targets, vague, t.get("declaration"), "function", self._class_symbol(deref(t.get("boundToType") or {})))
            elif kind == KIND_CLASS:
                flags = t.get("flags") or 0
                if flags & FLAG_INSTANCE:
                    vague.append(f"a callable instance of {(t.get('declaration') or {}).get('name')}")
                else:
                    self._add(targets, vague, t.get("declaration"), "class")
            elif kind == KIND_BUILTIN:
                vague.append(t.get("name") or "builtin")
            elif kind == KIND_MODULE:
                vague.append(f"module {t.get('moduleName')}")
            elif kind == KIND_SYNTHESIZED:
                vague.append("synthesized")
            elif kind == KIND_TYPEVAR:
                vague.append("type variable")
            else:
                vague.append(f"kind {kind}")

        walk(result)
        unique: List[Target] = []
        for t in targets:
            if not any((u.target, u.file, u.line) == (t.target, t.file, t.line) or (t.target and u.target == t.target)
                       for u in unique):
                unique.append(t)
        raw_kind = deref(result).get("kind")
        if vague and unique:
            return Answer("", 0, None, "candidates", unique, why="also " + ", ".join(sorted(set(vague))), raw_kind=raw_kind)
        if len(unique) == 1:
            return Answer("", 0, None, "definite", unique, raw_kind=raw_kind)
        if unique:
            return Answer("", 0, None, "candidates", unique, raw_kind=raw_kind)
        return Answer("", 0, None, "none", why=", ".join(sorted(set(vague))) or "no target", raw_kind=raw_kind)

    def _add(self, targets: List[Target], vague: List[str], declaration: Optional[Dict], kind: str,
             bound: Optional[str] = None) -> None:
        if not declaration or declaration.get("kind") != DECL_REGULAR or not declaration.get("node"):
            vague.append(f"synthesized {kind} {(declaration or {}).get('name')}")
            return
        node = declaration["node"]
        path = uri_to_path(node.get("uri", ""))
        start = node.get("range", {}).get("start", {})
        if path is None:
            vague.append(f"{kind} {declaration.get('name')} in {node.get('uri')}")
            return
        line = start.get("line", 0) + 1
        try:
            rel = str(path.resolve().relative_to(self.root))
        except ValueError:
            rel = None
        text = self.buffers[rel][1] if rel in self.buffers else None
        try:
            source_lines = text.splitlines() if text is not None else self.namer.lines(path)
            col = from_utf16(source_lines[line - 1], start.get("character", 0))
        except (OSError, IndexError):
            col = start.get("character", 0)
        definitions = self.namer.definitions(path, text)
        located = "position"
        rng = node.get("range", {})
        if rng.get("start") == rng.get("end") == {"line": 0, "character": 0}:
            # Pyrefly 1.4.0 sometimes gives a method's declaration an empty range at (0, 0) in a later query of a
            # session (the first answers carry the real range): the file and the name are still right, so the
            # definition is found by name in that file, preferring the bound class's own, and only when it is unique.
            named, line = self._by_name(definitions, declaration.get("name"), bound)
            located = "by name" if named else "not located"
            if named is None:
                vague.append(f"{kind} {declaration.get('name')} with no location")
                return
        else:
            named = definitions.get((line, col))
            if named and declaration.get("name") and named[0].rsplit(".", 1)[-1] != declaration["name"]:
                # The position names a different definition than Pyrefly's own name for it: Pyrefly answered from a
                # state of the file older than the text named here (a change it has not rechecked yet). Never guess.
                vague.append(f"{kind} {declaration['name']} at a stale position")
                return
        _, outside = self.namer.module_for(path)
        targets.append(Target(named[0] if named else None, rel if rel is not None else str(path), line, kind, outside,
                              located))

    def _class_symbol(self, cls: Dict) -> Optional[str]:
        """Our symbol for the class a method is bound to (the receiver's class), when its declaration is located."""
        declaration = cls.get("declaration") if isinstance(cls, dict) and cls.get("kind") == KIND_CLASS else None
        node = (declaration or {}).get("node") or {}
        path = uri_to_path(node.get("uri", ""))
        start = (node.get("range") or {}).get("start")
        if path is None or not start or (node.get("range") or {}).get("end") == start:
            return None
        hit = self.namer.definitions(path, None).get((start["line"] + 1, start["character"]))
        return hit[0] if hit and hit[1] == "class" else None

    def _by_name(self, definitions: Dict[Tuple[int, int], Tuple[str, str]], name: Optional[str],
                 bound: Optional[str]) -> Tuple[Optional[Tuple[str, str]], Optional[int]]:
        if not name:
            return None, None
        hits = [(pos, d) for pos, d in definitions.items() if d[0].rsplit(".", 1)[-1] == name]
        if bound:
            own = [(pos, d) for pos, d in hits if d[0] == f"{bound}.{name}"]
            if len(own) == 1:
                return own[0][1], own[0][0][0]
        if len({d[0] for _, d in hits}) == 1:
            return hits[0][1], hits[0][0][0]
        return None, None


def main(argv: Optional[List[str]] = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) < 3:
        print(__doc__.strip().splitlines()[-1].strip())
        return 2
    root, file, *positions = argv
    sites = [tuple(int(x) for x in p.split(":")) for p in positions]
    with PyreflyEngine(Path(root)) as engine:
        if not engine.available:
            print(json.dumps({"available": False, "reason": engine.reason}))
            return 1
        print(json.dumps([a.as_dict() for a in engine.resolve_calls(file, sites)], indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
