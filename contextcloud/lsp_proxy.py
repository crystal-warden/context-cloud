"""The live path: a proxy between an editor and its language server that keeps the index's working tier
current from the editor's own messages.

    python -m contextcloud.lsp_proxy --root <workspace> --index <index.sqlite> -- <language server command...>

The proxy starts the server as its child and copies JSON-RPC messages between the editor (the proxy's stdin and
stdout) and the server, one thread per direction, each message written on exactly as it was read, header and body.
Nothing in the pumps parses JSON or touches the index: a client message whose body names `textDocument/did` is copied
to a queue after it is written, and a feeder thread hands the copies to the index worker, a separate process
(`--worker`), so neither the parsing nor Jedi ever holds the pumps' interpreter lock. The one copy made before a write
is the server's initialize result (a server message naming `positionEncoding`, until its first response has passed):
the editor answers that result with its first didOpen, and the worker must know the encoding before it applies a
change. Each copy is marked with the side it came from, so an editor's answer to a server's request is never read as
the server's. A worker that dies or falls behind costs the index its updates, never the editor a message.

The worker keeps each open document's text, applying full and incremental changes in order (positions in UTF-16 code
units unless the server chose `utf-8` or `utf-32`), and works in three stages:

1. *syntax*: a change that completes a line (its text holds a newline, its range spans lines, or it replaces the whole
   text) is read by parso at once: the file's definitions and its relationships as written, each `unknown` and
   `pending` (`Indexer.set_working_syntax`);
2. *resolution*: once the file has had no change for the debounce (250 ms), Jedi resolves the text (`set_working`); a
   result whose document changed meanwhile is thrown away, never written over newer text; the other engines configured
   (`CONTEXTCLOUD_EVIDENCE=pyrefly`, edge_evidence.py) are asked here, after Jedi and outside the syntax stage's lock;
3. *save and close*: `didSave` re-reads the file and what reaches it (`sync_saved`, which also re-resolves the buffers
   that reach it): the saved file first, logged `saved_file` once it is queryable, then the buffers, then the
   dependents in a pool of worker processes sized to the machine, logged `saved` when all are done; `didClose`
   removes the buffer.

Every URI is confined to the workspace: outside the root, through a link, in an ignored or hidden folder, or not a
`.py` file, it is passed through and never indexed. Each stage is a row of the edit event log (`events.py`): file,
document version, the worker's serial, kind, wall and monotonic time, written once the stage is queryable, which is how a
harness knows it and measures it: `opened`, `syntax`, `resolved` (with the diff against the file's last resolved
state), `dropped` (a resolution thrown away for newer text), `closed`, `refused` (without the path), and the timing
marks `ready`, `saved_file`, `sync_done` (the whole save) and `failed`. The syntax stage writes its row in its own
small transaction and nothing else: the diffs, the log's pruning and the collector run on the resolution thread.
"""
from __future__ import annotations

import argparse
import collections
import gc
import json
import os
import queue
import re
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import unquote, urlparse

DEBOUNCE = 0.25
IDLE_COLLECT = 2.0      # seconds with nothing to do before the worker collects its garbage
FLOW_IDLE = IDLE_COLLECT   # seconds since the editor's last message before the working tier's value flow is derived
INTERESTING_CLIENT = b'"textDocument/did'
INTERESTING_SERVER = b'"positionEncoding"'



# -- framing
class ProtocolError(ValueError):
    pass


def read_message(stream) -> Optional[Tuple[bytes, bytes]]:
    """One message from a binary stream: its header bytes as they were sent, and its body. None at end of stream."""
    header = b""
    length = None
    while True:
        line = stream.readline()
        if not line:
            return None
        header += line
        if line in (b"\r\n", b"\n"):
            break
        name, _, value = line.partition(b":")
        if name.strip().lower() == b"content-length":
            length = int(value.strip())
    if length is None:
        raise ProtocolError("a message without Content-Length")
    body = stream.read(length)
    if len(body) < length:
        return None
    return header, body


def frame(body: bytes, extra: bytes = b"") -> bytes:
    return b"Content-Length: %d\r\n" % len(body) + extra + b"\r\n" + body


# the header line the feeder adds to each copy it hands the worker: which side wrote the message
FROM_SERVER = b"X-From: server\r\n"
FROM_EDITOR = b"X-From: editor\r\n"


# -- the proxy process
def pump(source, sink, before=None, after=None, on_end=None) -> None:
    """Copy messages from source to sink: `before` sees a message's body before it is written, `after` once it has
    been written and flushed."""
    try:
        while True:
            message = read_message(source)
            if message is None:
                break
            if before is not None:
                before(message[1])
            sink.write(message[0] + message[1])
            sink.flush()
            if after is not None:
                after(message[1])
    except (BrokenPipeError, ValueError, OSError):
        pass
    finally:
        if on_end is not None:
            on_end()


class Taps:
    """What the pumps copy for the worker, by bytes alone: `client` after an editor's message is written, `server`
    before a server's message is written, and only until the initialize result has passed."""

    def __init__(self, put) -> None:
        self.put = put                  # put(body, from_server)
        self.result_seen = False

    def client(self, body: bytes) -> None:
        if INTERESTING_CLIENT in body:
            self.put(body, False)

    def server(self, body: bytes) -> None:
        if self.result_seen:
            return
        if INTERESTING_SERVER in body:
            self.put(body, True)
        # A notification or a request names a method; the initialize result is a response, and has none. It is the
        # server's first response (the editor sends nothing else before it has it), so the tap stops there, whether
        # or not the server named an encoding: none named means UTF-16.
        if b'"method"' not in body:
            self.result_seen = True


class Feeder:
    """The queue between the pumps and the worker: `put` never blocks, and a dead worker only drops copies."""

    def __init__(self, worker: Optional[subprocess.Popen]) -> None:
        self.worker = worker
        self.queue: "queue.SimpleQueue[Optional[Tuple[bytes, bool]]]" = queue.SimpleQueue()
        self.dropped = 0
        self.thread = threading.Thread(target=self._run, name="feeder", daemon=True)
        self.thread.start()

    def put(self, body: bytes, from_server: bool = False) -> None:
        self.queue.put((body, from_server))

    def close(self) -> None:
        self.queue.put(None)

    def _run(self) -> None:
        alive = self.worker is not None and self.worker.stdin is not None
        while True:
            item = self.queue.get()
            if item is None:
                break
            if not alive:
                self.dropped += 1
                continue
            body, from_server = item
            try:
                self.worker.stdin.write(frame(body, FROM_SERVER if from_server else FROM_EDITOR))
                self.worker.stdin.flush()
            except (BrokenPipeError, OSError, ValueError):
                alive = False
                self.dropped += 1
        if alive:
            try:
                self.worker.stdin.close()
            except OSError:
                pass


def run_proxy(server_cmd: List[str], root: Optional[Path], index: Optional[Path], debounce: float = DEBOUNCE,
              stdin=None, stdout=None) -> int:
    stdin = stdin or sys.stdin.buffer
    stdout = stdout or sys.stdout.buffer
    server = subprocess.Popen(server_cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    worker = None
    if root is not None and index is not None:
        worker = subprocess.Popen([sys.executable, "-m", "contextcloud.lsp_proxy", "--worker", "--root", str(root),
                                   "--index", str(index), "--debounce", str(debounce)],
                                  stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
    feeder = Feeder(worker)
    taps = Taps(feeder.put)

    def close_server_stdin() -> None:
        try:
            server.stdin.close()
        except OSError:
            pass

    up = threading.Thread(target=pump, args=(stdin, server.stdin, None, taps.client, close_server_stdin),
                          name="to-server", daemon=True)
    up.start()
    pump(server.stdout, stdout, before=taps.server)       # the server's output, on this thread, until the server ends
    try:
        stdout.close()
    except OSError:
        pass
    code = server.wait()
    feeder.close()
    feeder.thread.join(timeout=2)
    if worker is not None:
        try:
            worker.wait(timeout=5)
        except subprocess.TimeoutExpired:
            worker.terminate()
            worker.wait(timeout=5)
    return code


# -- documents
_NEWLINE = re.compile(r"\r\n|\r|\n")


def _line_starts(text: str) -> List[int]:
    return [0] + [m.end() for m in _NEWLINE.finditer(text)]


def _units(ch: str, encoding: str) -> int:
    if encoding == "utf-8":
        return len(ch.encode("utf-8"))
    if encoding == "utf-32":
        return 1
    return 2 if ord(ch) > 0xFFFF else 1


def offset(text: str, starts: List[int], line: int, character: int, encoding: str = "utf-16") -> int:
    """The string index of an LSP position. A line past the end is the end of the text; a character past the end of
    its line is the end of the line, as the protocol says."""
    if line >= len(starts):
        return len(text)
    begin = starts[line]
    end = starts[line + 1] if line + 1 < len(starts) else len(text)
    # the line's own text, without its line ending
    stop = end
    while stop > begin and text[stop - 1] in "\r\n":
        stop -= 1
    units, index = 0, begin
    while index < stop and units < character:
        units += _units(text[index], encoding)
        index += 1
    return index


def apply_changes(text: str, changes: List[dict], encoding: str = "utf-16") -> Tuple[str, bool]:
    """The text after a didChange's content changes, applied in order, and whether they complete a line."""
    completes = False
    for change in changes:
        if "range" not in change or change.get("range") is None:
            text = change.get("text", "")
            completes = True
            continue
        start, end = change["range"]["start"], change["range"]["end"]
        starts = _line_starts(text)
        a = offset(text, starts, start["line"], start["character"], encoding)
        b = offset(text, starts, end["line"], end["character"], encoding)
        new = change.get("text", "")
        if "\n" in new or "\r" in new or start["line"] != end["line"]:
            completes = True
        text = text[:a] + new + text[b:]
    return text, completes


class _NoCollector:
    """What parso's cache module calls `gc` inside the worker: switching the collector off and on is left to the worker."""

    @staticmethod
    def disable() -> None:
        pass

    @staticmethod
    def enable() -> None:
        pass

    @staticmethod
    def isenabled() -> bool:
        return gc.isenabled()


class Document:
    def __init__(self, file: str, text: str, version: Optional[int]) -> None:
        self.file, self.text, self.version = file, text, version
        self.serial = 0          # bumped on every change, whatever the client's version says


# -- the worker process
class Worker:
    def __init__(self, root: Path, index: Path, debounce: float = DEBOUNCE) -> None:
        from contextcloud import workspace
        from contextcloud.indexer import Indexer
        from contextcloud.store import Store
        from contextcloud.syntax import Parser

        self.workspace = workspace
        self.root = root.resolve()
        self.debounce = debounce
        self.encoding = "utf-16"
        self.encoding_known = False           # the server's initialize result has been read
        # Two connections: the syntax stage writes from the reading thread, resolution from its own. WAL lets the
        # MCP server and a harness read while either writes.
        self.fast_store = Store(index)
        self.fast_store.db.execute("PRAGMA journal_mode=WAL")
        # the index can always be rebuilt from the files: a commit need not wait for the disk, only stay consistent
        self.fast_store.db.execute("PRAGMA synchronous=NORMAL")
        # a checkpoint (the log copied into the database, and synced) runs in whichever commit crosses the threshold:
        # never in the syntax stage's; the resolution thread's commits do it
        self.fast_store.db.execute("PRAGMA wal_autocheckpoint=0")
        # the syntax stage never asks another engine (edge_evidence.py): only resolution and saves do
        self.fast = Indexer(self.root, self.fast_store, Parser(), evidence=())
        self.slow_store = Store(index)
        self.slow_store.db.execute("PRAGMA synchronous=NORMAL")
        # A save's dependents are resolved in worker processes, sized to the machine; none on a small one.
        from contextcloud.indexer import default_workers
        from contextcloud.resolvepool import auto_workers
        workers = default_workers() if "CONTEXTCLOUD_WORKERS" in os.environ else auto_workers()
        self.slow = Indexer(self.root, self.slow_store, Parser(), workers=workers)
        # the working tier's value flow is derived as a job of its own when nothing waits (`_flow`), not inside a
        # resolution or a close, so neither takes longer than before
        self.slow.defer_working_flow = True
        self.flow_due = False
        self.last_activity = 0.0              # when the editor last gave the worker something to do
        self.known = set(workspace.python_files(self.root)[0])
        self.docs: Dict[str, Document] = {}
        self.lock = threading.Lock()          # a document's text and version, and the check before a write
        self.cv = threading.Condition()
        self.due: Dict[str, float] = {}
        self.jobs: "collections.deque[Tuple[str, str]]" = collections.deque()
        self.stopping = False
        self.evidence_pending: List[dict] = []    # saves whose other engines' answers are still to be asked
        self.evidence_steps: List[tuple] = []     # what is left of them, one file a step, done when nothing else waits
        self.evidence_done: List[tuple] = []
        self.evidence_started = 0.0
        if not self.slow_store.files("saved"):
            self.slow.index_all()
            self.slow_store.db.commit()
        self._warm_start()
        # The index, Jedi's caches and the parsed workspace are a large, long-lived heap: left to the collector, a full
        # collection triggered by parso's short-lived nodes walks all of it, and one syntax stage took 950 ms instead of 20.
        # So the collector never runs on its own: the resolution thread collects when the editor has been idle.
        # parso turns the collector back on after reading a cached tree (parso/cache.py, gc.enable() around
        # pickle.load), so its module sees a collector it can neither stop nor start.
        import parso.cache
        parso.cache.gc = _NoCollector()
        gc.collect()
        gc.freeze()
        gc.disable()
        self.dirty = False
        self.warmed = False                   # incremental certification's tables are made (`_warm`)
        self.log(self.fast_store, "", None, "ready")
        self.thread = threading.Thread(target=self._resolve_loop, name="resolve", daemon=True)
        self.thread.start()

    def _warm_start(self) -> None:
        """Jedi's first resolution in a process loads its own machinery (about a second); do it before the editor waits,
        here and in the pool's workers, which start now rather than at the first save."""
        files = sorted(self.known)
        if files:
            text = self.slow._read(files[0])
            if text is not None:
                self.slow.facts(files[0], text, "working")
        from contextcloud import resolvepool
        pool = resolvepool.shared(self.slow.workers)
        if pool is not None:
            pool.start()

    def log(self, store, file: str, version: Optional[int], stage: str, detail: Optional[str] = None) -> None:
        store.events.record(stage, file, version=version, detail=detail)

    # -- paths
    def file_of(self, uri: str) -> Tuple[Optional[str], str]:
        """The workspace file a URI names, or None and why not."""
        parsed = urlparse(uri)
        if parsed.scheme != "file":
            return None, "not a file URI"
        path = Path(unquote(parsed.path))
        if not path.is_absolute():
            return None, "not an absolute path"
        try:
            rel = path.relative_to(self.root).as_posix()
        except ValueError:
            return None, "outside the workspace"
        try:
            self.workspace.confined(self.root, rel)
        except self.workspace.Refused as refused:
            return None, str(refused)
        if not rel.endswith(".py"):
            return None, "not a Python file"
        if rel not in self.known:
            parts = rel.split("/")
            if any(p.startswith(".") or p in self.workspace.IGNORED_DIRS for p in parts):
                return None, "in a folder the map does not read"
        return rel, ""

    def template_file_of(self, uri: str) -> Optional[str]:
        """The workspace path of a saved template file under a folder the template pass searched, or None."""
        parsed = urlparse(uri)
        if parsed.scheme != "file":
            return None
        try:
            rel = Path(unquote(parsed.path)).relative_to(self.root).as_posix()
        except ValueError:
            return None
        from contextcloud import djangoregistered
        return rel if djangoregistered.is_template_file(self.fast_store.db, rel) else None

    # -- messages, on the reading thread
    def handle(self, body: bytes, from_server: bool = False) -> None:
        try:
            message = json.loads(body)
        except ValueError:
            return
        if not isinstance(message, dict):
            return
        if from_server:
            # only the initialize result: the first response whose result holds the server's capabilities
            result = message.get("result")
            if "method" in message or self.encoding_known or not isinstance(result, dict):
                return
            capabilities = result.get("capabilities")
            if not isinstance(capabilities, dict):
                return
            self.encoding_known = True
            encoding = capabilities.get("positionEncoding")
            if encoding in ("utf-8", "utf-16", "utf-32"):
                self.encoding = encoding
            return
        if "method" not in message:
            return              # the editor's answer to a server's request
        method, params = message["method"], message.get("params") or {}
        if not isinstance(params, dict):
            return
        document = params.get("textDocument") or {}
        uri = document.get("uri")
        if not uri or not method.startswith("textDocument/did"):
            return
        file, why = self.file_of(uri)
        if file is None and method == "textDocument/didSave":
            template = self.template_file_of(uri)
            if template is not None:
                # not code to index: the save makes the saved tier certify again, and the template pass reads the new text
                self.enqueue("save", template)
                return
        if file is None:
            # The URI itself is not written: a path outside the workspace has no place in its index.
            self.log(self.fast_store, "", document.get("version"), "refused", why)
            return
        if method == "textDocument/didOpen":
            self.opened(file, document.get("text", ""), document.get("version"))
        elif method == "textDocument/didChange":
            self.changed(file, params.get("contentChanges") or [], document.get("version"))
        elif method == "textDocument/didSave":
            self.enqueue("save", file)
        elif method == "textDocument/didClose":
            with self.lock:
                self.docs.pop(file, None)
            with self.cv:
                self.due.pop(file, None)
            self.enqueue("close", file)

    def opened(self, file: str, text: str, version: Optional[int]) -> None:
        with self.lock:
            self.docs[file] = Document(file, text, version)
        self.fast.opened(file, text, version)
        if self.slow.evidence.active:
            # another engine checks a file on its first question: done now, while the editor reads, not at the first pause
            self.enqueue("warm", file)
        if text != self.fast._read(file):
            self.syntax(file)
            self.schedule(file)

    def changed(self, file: str, changes: List[dict], version: Optional[int]) -> None:
        with self.lock:
            doc = self.docs.get(file)
            if doc is None:            # a change before an open: nothing to apply it to
                self.log(self.fast_store, file, version, "refused", "changed before it was opened")
                return
            doc.text, completes = apply_changes(doc.text, changes, self.encoding)
            doc.version = version
            doc.serial += 1
        if completes:
            self.syntax(file)
        self.schedule(file)

    def syntax(self, file: str) -> None:
        asked = time.monotonic()
        with self.lock:
            doc = self.docs.get(file)
            if doc is None:
                return
            began = time.monotonic()
            # the event is the stage's last write, its detail read then: the facts are committed before it
            self.fast.set_working_syntax(file, doc.text, doc.version, doc.serial, detail=lambda: json.dumps(
                {"collector_on": gc.isenabled(), "lock_wait_ms": round((began - asked) * 1000, 2),
                 "write_ms": round((time.monotonic() - began) * 1000, 2)}))

    def schedule(self, file: str) -> None:
        with self.cv:
            self.due[file] = self.last_activity = time.monotonic() + self.debounce
            self.cv.notify()

    def enqueue(self, job: str, file: str) -> None:
        with self.cv:
            self.last_activity = time.monotonic()
            self.jobs.append((job, file))
            self.cv.notify()

    def stop(self) -> None:
        """At the end of the editor's stream: what is queued, and any pending resolution, is done first."""
        with self.cv:
            for file in list(self.due):
                self.due[file] = 0.0
            self.stopping = True
            self.cv.notify()
        self.thread.join()

    # -- the resolution thread
    def _next(self) -> Optional[Tuple[str, str]]:
        with self.cv:
            while True:
                if self.jobs:
                    return self.jobs.popleft()
                now = time.monotonic()
                ready = [f for f, d in self.due.items() if d <= now]
                if ready:
                    file = min(ready, key=self.due.get)
                    del self.due[file]
                    return ("resolve", file)
                if self.evidence_pending or self.evidence_steps or self.evidence_done:
                    return ("evidence", "")
                if self.flow_due and not self.due:
                    # only once the editor has been quiet a while: a derivation is not interrupted, and a resolution,
                    # a save or a close that arrived while it ran would wait for it
                    quiet = self.last_activity + FLOW_IDLE - now
                    if quiet <= 0 or self.stopping:
                        self.flow_due = False
                        return ("flow", "")
                    self.cv.wait(quiet)
                    continue
                if self.stopping and not self.due:
                    return None
                if not self.warmed and not self.due:
                    # idle: what incremental certification keeps is made now, not at the first save or resolution
                    self.warmed = True
                    return ("warm", "")
                if not self.due and self.dirty:
                    # idle: nothing typed is waiting, so a full collection costs the editor nothing it would notice
                    if not self.cv.wait(IDLE_COLLECT):
                        return ("collect", "")
                    continue
                self.cv.wait(min(self.due.values()) - now if self.due else None)

    def _resolve_loop(self) -> None:
        while True:
            job = self._next()
            if job is None:
                return
            kind, file = job
            self.dirty = True
            if kind == "collect":
                gc.collect()
                self.slow_store.events.prune()      # the log's bound, kept while the editor is idle
                self.dirty = False
                continue
            try:
                getattr(self, "_" + kind)(file)
            except Exception as error:      # one file's failure must not stop the live path
                self.log(self.slow_store, file, None, "failed", f"{kind}: {type(error).__name__}: {error}")

    def _warm(self, _file: str) -> None:
        """Both tiers' incremental certification made while nothing waits (Indexer.warm_certification); a save or a
        resolution that comes first makes it itself."""
        self.slow.warm_certification()

    def _resolve(self, file: str) -> None:
        with self.lock:
            doc = self.docs.get(file)
            if doc is None:
                return
            text, serial, version = doc.text, doc.serial, doc.version
        from contextcloud.indexer import _forget_cached_parses
        # only between resolutions: it waits for a resolver alive on another thread, as parso's bound does (risk 4)
        _forget_cached_parses()
        facts = self.slow.facts_and_reaches(file, text, "working")
        # other engines (CONTEXTCLOUD_EVIDENCE), asked here, outside the lock the syntax stage takes
        evidence = self.slow.ask_evidence(file, text, "working", facts)
        with self.lock:
            doc = self.docs.get(file)
            if doc is None or doc.serial != serial:
                # a newer text is on its way and its own debounce resolves it; the one set aside is an event
                self.slow_store.events.record("dropped", file, "working", None, version, serial, text=text,
                                              detail="a newer text arrived before the resolution was written")
                return
            self.slow.write_working(file, text, facts, version, serial, evidence=evidence)
            self.slow_store.db.commit()
            self.flow_due = True

    def _save(self, file: str) -> None:
        with self.lock:
            version = self.docs[file].version if file in self.docs else None

        def file_done(info: dict) -> None:
            # the saved file is written and certified: queryable before what reaches it is read again
            self.slow_store.db.commit()
            self.log(self.slow_store, file, version, "saved_file", json.dumps(info["timings_ms"]))

        result = self.slow.sync_saved([file], note=f"didSave {file}", on_saved=file_done, evidence_later=True)
        self.slow_store.db.commit()
        if (result.get("value_flow") or {}).get("working") == "deferred":
            self.flow_due = True
        if result.get("evidence_pending"):
            # the other engines are asked once the save is done, a file at a time and only when nothing the editor
            # waits for is queued (edge_evidence.py), so neither the next resolution nor a close waits on them
            with self.cv:
                self.evidence_pending.append(result["evidence_pending"])
                self.cv.notify()
        from contextcloud import resolvepool
        pool = resolvepool._pool
        self.log(self.slow_store, file, version, "sync_done",
                 json.dumps({"dependents": result["reindexed_dependents"], "buffers": result["reresolved_buffers"],
                             "buffers_as_saved": result["buffers_as_saved"], "timings_ms": result["timings_ms"],
                             "workers": len(pool.pids) if pool is not None and pool.executor is not None else 0}))
        # A buffer re-resolved inside the save read the buffers table, which can lag the editor's newest text.
        stale = []
        with self.lock:
            stored = self.slow_store.buffers()
            stale = [f for f, d in self.docs.items() if f in stored and stored[f] != d.text]
        for f in stale:
            self.schedule(f)

    def _evidence(self, file: str) -> None:
        if self.evidence_pending:
            pending, self.evidence_pending = self.evidence_pending, []
            if not self.evidence_steps:
                self.evidence_started = time.monotonic()
            self.evidence_steps += self.slow.evidence_begin(pending)
        if self.evidence_steps:
            step = self.evidence_steps.pop(0)
            self.slow.evidence_step(step)
            self.evidence_done.append(step)
            self.slow_store.db.commit()
        if not self.evidence_steps and not self.evidence_pending and self.evidence_done:
            done, self.evidence_done = self.evidence_done, []
            moved = self.slow.evidence_finish(done)
            self.slow_store.db.commit()
            self.log(self.slow_store, "", None, "evidence_done", json.dumps({
                "files": len(done), "certainty_changes": len(moved), "engines_ms": self.slow.evidence.take_timings(),
                "ms": round((time.monotonic() - self.evidence_started) * 1000, 1)}))

    def _warm(self, file: str = "") -> None:
        if not file:
            return self._warm_start()
        self.slow.evidence.warm(file, [(l, c) for l, c in self.slow_store.db.execute(
            "SELECT line, col FROM edges WHERE file = ? AND tier = 'saved' AND kind = 'calls' AND col IS NOT NULL LIMIT 1",
            (file,))])

    def _close(self, file: str) -> None:
        with self.lock:
            if file in self.docs:          # reopened since: the newer document stands
                return
            self.slow.closed(file)
        self.flow_due = True

    def _flow(self, _file: str) -> None:
        """The working tier's value flow, derived again after a resolution, a save or a close (Indexer.derive_value_flow),
        with the moves of calls through a value in the edit log."""
        report = self.slow.derive_value_flow("working")
        self.slow_store.db.commit()
        if report is not None:
            self.log(self.slow_store, "", None, "flow_done", json.dumps({
                "calls": report.get("calls"), "certainty_changes": report.get("certainty_changes"),
                "seconds": report.get("seconds")}))


def run_worker(root: Path, index: Path, debounce: float) -> int:
    worker = Worker(root, index, debounce)
    source = sys.stdin.buffer
    while True:
        try:
            message = read_message(source)
        except ProtocolError:
            break
        if message is None:
            break
        try:
            worker.handle(message[1], from_server=FROM_SERVER in message[0])
        except Exception as error:
            worker.log(worker.fast_store, "", None, "failed", f"{type(error).__name__}: {error}")
    worker.stop()
    return 0


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    server_cmd: List[str] = []
    if "--" in argv:
        cut = argv.index("--")
        argv, server_cmd = argv[:cut], argv[cut + 1:]
    parser = argparse.ArgumentParser(prog="contextcloud.lsp_proxy")
    parser.add_argument("--root")
    parser.add_argument("--index")
    parser.add_argument("--debounce", type=float, default=DEBOUNCE)
    parser.add_argument("--worker", action="store_true")
    args = parser.parse_args(argv)
    if args.worker:
        return run_worker(Path(args.root), Path(args.index), args.debounce)
    if not server_cmd:
        parser.error("give the language server's command after --")
    root = Path(args.root) if args.root else None
    index = Path(args.index) if args.index else None
    return run_proxy(server_cmd, root, index, args.debounce)


if __name__ == "__main__":
    sys.exit(main())
