"""A stand-in for `pyrefly`, so the adapter's tests need no Pyrefly: `--version` prints a version, `tsp` speaks LSP
framing on stdio and answers the handshake and `typeServer/getComputedType` from replies recorded from Pyrefly 1.4.0
(`tests/pyrefly_replies.json`, keyed by file and range, with `{root}` for the workspace URI).

The environment chooses a misbehaviour: STANDIN_VERSION (the `--version` text), STANDIN_PROTOCOL (the TSP version it
claims), STANDIN_MODE = `crash_on_query` (exit at the first type query), `hang_on_query` (never answer one),
`crash_on_start` (exit before answering `initialize`). Every message it receives is appended, one JSON per line, to
STANDIN_LOG when that is set. A change (`didOpen`, `didChange`, `didClose`, `didChangeWatchedFiles`) advances the
snapshot after STANDIN_RECHECK seconds and sends `typeServer/snapshotChanged`; until then queries answer `any`, as
Pyrefly answers from its old state before a recheck commits.
"""
import json
import os
import sys
import threading
import time
from pathlib import Path

REPLIES = json.loads((Path(__file__).parent / "pyrefly_replies.json").read_text())


def read(stream):
    length = None
    while True:
        line = stream.readline()
        if not line:
            return None
        line = line.strip()
        if not line:
            break
        name, _, value = line.decode().partition(":")
        if name.lower() == "content-length":
            length = int(value)
    return json.loads(stream.read(length))


lock = threading.Lock()


def write(message):
    body = json.dumps(message).encode()
    with lock:
        sys.stdout.buffer.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
        sys.stdout.buffer.flush()


def main():
    if "--version" in sys.argv:
        print(os.environ.get("STANDIN_VERSION", "pyrefly 1.4.0"))
        return 0
    mode = os.environ.get("STANDIN_MODE", "")
    log = os.environ.get("STANDIN_LOG")
    recheck = float(os.environ.get("STANDIN_RECHECK", "0.2"))
    state = {"snapshot": 0, "root": "", "settled": True}
    stdin = sys.stdin.buffer

    def advance():
        time.sleep(recheck)
        old = state["snapshot"]
        state["snapshot"] += 1
        state["settled"] = True
        write({"jsonrpc": "2.0", "method": "typeServer/snapshotChanged", "params": {"old": old, "new": old + 1}})

    while True:
        message = read(stdin)
        if message is None:
            return 0
        if log:
            with open(log, "a") as out:
                out.write(json.dumps(message) + "\n")
        method, ident = message.get("method"), message.get("id")
        if method == "initialize":
            if mode == "crash_on_start":
                return 3
            state["root"] = message["params"]["rootUri"]
            write({"jsonrpc": "2.0", "id": ident, "result": {
                "capabilities": {"positionEncoding": "utf-16", "definitionProvider": True,
                                 "experimental": {"typeServerMultiConnection": {"supportedTransports": ["ipc"]}}},
                "serverInfo": {"name": "pyrefly-tsp", "version": "1.4.0"}}})
        elif method == "typeServer/getSupportedProtocolVersion":
            write({"jsonrpc": "2.0", "id": ident, "result": os.environ.get("STANDIN_PROTOCOL", "0.4.1")})
        elif method == "typeServer/getSnapshot":
            write({"jsonrpc": "2.0", "id": ident, "result": state["snapshot"]})
        elif method == "typeServer/getPythonSearchPaths":
            write({"jsonrpc": "2.0", "id": ident, "result": []})
        elif method == "typeServer/getComputedType":
            if mode == "crash_on_query":
                return 4
            if mode == "hang_on_query":
                continue
            arg = message["params"]["arg"]
            r = arg["range"]
            file = arg["uri"][len(state["root"]) + 1:]
            key = f"{file}:{r['start']['line']}:{r['start']['character']}-{r['end']['line']}:{r['end']['character']}"
            reply = REPLIES.get(key) if state["settled"] else None
            if reply is not None:
                reply = json.loads(json.dumps(reply).replace("{root}", state["root"]))
            else:
                reply = {"declaration": None, "flags": 0, "id": 1, "kind": 0, "name": "any"}
            write({"jsonrpc": "2.0", "id": ident, "result": reply})
        elif method in ("textDocument/didOpen", "textDocument/didChange", "textDocument/didClose",
                        "workspace/didChangeWatchedFiles"):
            state["settled"] = False
            threading.Thread(target=advance, daemon=True).start()
        elif method == "shutdown":
            write({"jsonrpc": "2.0", "id": ident, "result": None})
        elif method == "exit":
            return 0
        elif ident is not None and method is not None:
            write({"jsonrpc": "2.0", "id": ident,
                   "error": {"code": -32601, "message": f"TSP server does not support LSP method: {method}"}})


if __name__ == "__main__":
    sys.exit(main())
