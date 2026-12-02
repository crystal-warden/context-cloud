"""A small JSON-RPC client over stdio with LSP framing (`Content-Length` headers), for a language server Context Cloud
runs as a child process and keeps.

One reader thread parses frames and hands each response to the request waiting for it; a second thread drains stderr
so a chatty server can never block on a full pipe. Every request has a timeout, and a server that exits, or writes
something that is not a frame, fails every waiting request at once instead of leaving it to hang. Requests the server
sends to the client (`workspace/configuration`, `client/registerCapability`, progress tokens) get an empty answer;
notifications are kept by method for the caller to read.
"""
from __future__ import annotations

import json
import subprocess
import threading
import time
from collections import defaultdict, deque
from typing import Any, Callable, Deque, Dict, IO, List, Optional


class LspError(Exception):
    """The server answered a request with a JSON-RPC error."""

    def __init__(self, method: str, error: Dict) -> None:
        self.method, self.code, self.data = method, error.get("code"), error.get("data")
        super().__init__(f"{method}: {error.get('code')} {error.get('message')}")


class LspTimeout(Exception):
    """No answer within the request's timeout."""


class LspClosed(Exception):
    """The server exited, or its output stopped being LSP frames."""


def frame(message: Dict) -> bytes:
    body = json.dumps(message, separators=(",", ":")).encode("utf-8")
    return b"Content-Length: %d\r\n\r\n" % len(body) + body


def read_frame(stream: IO[bytes]) -> Optional[Dict]:
    """The next message from `stream`, or None at end of stream. Raises ValueError on a malformed frame."""
    length = None
    while True:
        line = stream.readline()
        if not line:
            return None
        line = line.strip()
        if not line:
            if length is None:
                continue                                    # stray blank line before a header
            break
        name, _, value = line.decode("ascii", errors="replace").partition(":")
        if name.strip().lower() == "content-length":
            length = int(value.strip())
    body = b""
    while len(body) < length:
        chunk = stream.read(length - len(body))
        if not chunk:
            return None
        body += chunk
    return json.loads(body.decode("utf-8"))


class LspConnection:
    """A JSON-RPC connection to a child process speaking LSP framing on stdin and stdout."""

    def __init__(self, process: subprocess.Popen, server_requests: Optional[Callable[[str, Any], Any]] = None) -> None:
        self.process = process
        self._server_requests = server_requests or (lambda method, params: None)
        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._next_id = 0
        self._pending: Dict[int, Dict] = {}
        self.notifications: Dict[str, Deque[Any]] = defaultdict(lambda: deque(maxlen=200))
        self._notified = threading.Condition()
        self.stderr_tail: Deque[str] = deque(maxlen=50)
        self.closed: Optional[str] = None
        self._reader = threading.Thread(target=self._read, name="lsp-reader", daemon=True)
        self._reader.start()
        if process.stderr is not None:
            threading.Thread(target=self._drain_stderr, name="lsp-stderr", daemon=True).start()

    # --------------------------------------------------------------------------------------------- writing

    def _send(self, message: Dict) -> None:
        if self.closed:
            raise LspClosed(self.closed)
        try:
            with self._write_lock:
                self.process.stdin.write(frame(message))
                self.process.stdin.flush()
        except (BrokenPipeError, OSError, ValueError) as error:
            self._close(f"write failed: {error}")
            raise LspClosed(self.closed) from error

    def notify(self, method: str, params: Any = None) -> None:
        message = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        self._send(message)

    def request(self, method: str, params: Any = None, timeout: float = 10.0) -> Any:
        with self._lock:
            self._next_id += 1
            request_id = self._next_id
            slot = {"event": threading.Event(), "method": method}
            self._pending[request_id] = slot
        message = {"jsonrpc": "2.0", "id": request_id, "method": method}
        if params is not None:
            message["params"] = params
        try:
            self._send(message)
            if not slot["event"].wait(timeout):
                self._cancel(request_id)
                raise LspTimeout(f"{method}: no answer in {timeout:.1f}s")
        finally:
            with self._lock:
                self._pending.pop(request_id, None)
        if "closed" in slot:
            raise LspClosed(slot["closed"])
        if "error" in slot:
            raise LspError(method, slot["error"])
        return slot.get("result")

    def _cancel(self, request_id: int) -> None:
        try:
            self.notify("$/cancelRequest", {"id": request_id})
        except LspClosed:
            pass

    def wait_for(self, method: str, predicate: Callable[[Any], bool] = lambda _: True, timeout: float = 5.0) -> Any:
        """The first notification `method` (already received or arriving within `timeout`) that `predicate` accepts."""
        end = time.monotonic() + timeout
        with self._notified:
            while True:
                for params in list(self.notifications[method]):
                    if predicate(params):
                        return params
                left = end - time.monotonic()
                if left <= 0 or self.closed:
                    return None
                self._notified.wait(left)

    # --------------------------------------------------------------------------------------------- reading

    def _read(self) -> None:
        stream = self.process.stdout
        while True:
            try:
                message = read_frame(stream)
            except (ValueError, OSError) as error:
                self._close(f"unreadable output: {error}")
                return
            if message is None:
                code = self.process.poll()
                self._close(f"the server exited (code {code})" if code is not None else "the server closed its output")
                return
            self._dispatch(message)

    def _dispatch(self, message: Dict) -> None:
        if "method" in message and "id" in message:                      # a request from the server
            try:
                result = self._server_requests(message["method"], message.get("params"))
                reply = {"jsonrpc": "2.0", "id": message["id"], "result": result}
            except Exception as error:                                     # never let a handler kill the reader
                reply = {"jsonrpc": "2.0", "id": message["id"], "error": {"code": -32603, "message": str(error)}}
            try:
                self._send(reply)
            except LspClosed:
                pass
            return
        if "method" in message:                                            # a notification
            with self._notified:
                self.notifications[message["method"]].append(message.get("params"))
                self._notified.notify_all()
            return
        with self._lock:
            slot = self._pending.get(message.get("id"))
        if slot is None:
            return                                                         # an answer to a request that timed out
        if "error" in message:
            slot["error"] = message["error"]
        else:
            slot["result"] = message.get("result")
        slot["event"].set()

    def _drain_stderr(self) -> None:
        for raw in iter(self.process.stderr.readline, b""):
            self.stderr_tail.append(raw.decode("utf-8", errors="replace").rstrip())

    def _close(self, why: str) -> None:
        with self._lock:
            if self.closed is None:
                self.closed = why
            pending = list(self._pending.values())
        for slot in pending:
            slot.setdefault("closed", why)
            slot["event"].set()
        with self._notified:
            self._notified.notify_all()

    # --------------------------------------------------------------------------------------------- ending

    def shutdown(self, timeout: float = 3.0) -> None:
        """LSP `shutdown` then `exit`; the process is killed if it has not gone within `timeout`."""
        try:
            if not self.closed:
                self.request("shutdown", None, timeout=timeout)
                self.notify("exit")
        except (LspError, LspTimeout, LspClosed):
            pass
        try:
            self.process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.process.kill()
            try:
                self.process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                pass
        for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
            try:
                if stream is not None:
                    stream.close()
            except OSError:
                pass
        self._close("shut down")


def spawn(argv: List[str], cwd: str, server_requests: Optional[Callable[[str, Any], Any]] = None,
          env: Optional[Dict[str, str]] = None) -> LspConnection:
    process = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               env=env, start_new_session=True)
    return LspConnection(process, server_requests)
