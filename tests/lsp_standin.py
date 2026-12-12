"""A deterministic stand-in Python language server for tests.

    python tests/lsp_standin.py [--record PATH]

It keeps its own copy of each document (full and incremental sync, UTF-16 positions) and answers deterministically,
from the messages it has received alone: `initialize`, `hover` (the word under the cursor and its line), `completion`
(the document's words starting with the prefix), `shutdown`, `exit`, and a `textDocument/publishDiagnostics`
notification after each `didOpen` and `didChange` (a line count, and one diagnostic per line holding TODO). Any other
request gets a method-not-found error, and a notification it does not know (`$/cancelRequest` among them) is read and
ignored. With `--record`, every byte it reads is also appended to PATH, so a harness can compare what reached the
server with and without the proxy. Standard library only, and written apart from the proxy: it shares none of its code.

Positions are UTF-16 code units unless the client offers `general.positionEncodings`: then the stand-in takes the first
of `utf-8`, `utf-16` and `utf-32` it offers, says so in its capabilities, and counts in it.

    --server-requests      after `initialized`, ask the client what a real server asks (`window/workDoneProgress/create`,
                           `client/registerCapability`, `workspace/configuration`), then ask once more and cancel that
                           request with `$/cancelRequest`
    --telemetry-first      before answering `initialize`, send a `telemetry/event` whose params name a
                           `positionEncoding` (what a server echoing its settings might send)
"""
import json
import re
import sys

WORD = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")
ENCODING = ["utf-16"]


def width(ch):
    if ENCODING[0] == "utf-8":
        return len(ch.encode("utf-8"))
    if ENCODING[0] == "utf-32":
        return 1
    return 2 if ord(ch) > 0xFFFF else 1


def read(stream, record):
    length = None
    raw = b""
    while True:
        line = stream.readline()
        if not line:
            return None
        raw += line
        if line == b"\r\n":
            break
        key, _, value = line.decode("ascii").partition(":")
        if key.lower() == "content-length":
            length = int(value)
    body = stream.read(length)
    if record:
        record.write(raw + body)
        record.flush()
    return json.loads(body)


def send(out, obj):
    body = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    out.write(b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
    out.flush()


def index_of(text, line, character):
    lines = text.split("\n")
    if line >= len(lines):
        return len(text)
    pos = sum(len(l) + 1 for l in lines[:line])
    units = 0
    for i, ch in enumerate(lines[line]):
        if units >= character:
            return pos + i
        units += width(ch)
    return pos + len(lines[line])


def word_at(text, line, character):
    lines = text.split("\n")
    if line >= len(lines):
        return None, ""
    here = index_of(text, line, character) - sum(len(l) + 1 for l in lines[:line])
    for m in WORD.finditer(lines[line]):
        if m.start() <= here <= m.end():
            return m.group(), lines[line][m.start():here]
    return None, ""


def diagnostics(uri, version, text):
    lines = text.split("\n")
    items = [{"range": {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 0}},
              "severity": 4, "source": "standin", "message": f"{len(lines)} lines"}]
    for n, l in enumerate(lines):
        if "TODO" in l:
            c = l.index("TODO")
            items.append({"range": {"start": {"line": n, "character": c}, "end": {"line": n, "character": c + 4}},
                          "severity": 3, "source": "standin", "message": "TODO here"})
    return {"jsonrpc": "2.0", "method": "textDocument/publishDiagnostics",
            "params": {"uri": uri, "version": version, "diagnostics": items}}


def server_requests(out):
    send(out, {"jsonrpc": "2.0", "id": "progress-1", "method": "window/workDoneProgress/create",
               "params": {"token": "standin-index"}})
    send(out, {"jsonrpc": "2.0", "id": 1, "method": "client/registerCapability", "params": {"registrations": [
        {"id": "watch", "method": "workspace/didChangeWatchedFiles",
         "registerOptions": {"watchers": [{"globPattern": "**/*.py"}]}},
        {"id": "save", "method": "textDocument/didSave", "registerOptions": {"includeText": False}}]}})
    send(out, {"jsonrpc": "2.0", "id": 2, "method": "workspace/configuration",
               "params": {"items": [{"section": "standin"}, {"scopeUri": "file:///", "section": "python"}]}})
    send(out, {"jsonrpc": "2.0", "id": 3, "method": "workspace/configuration", "params": {"items": [{"section": "late"}]}})
    send(out, {"jsonrpc": "2.0", "method": "$/cancelRequest", "params": {"id": 3}})


def main():
    record = None
    if "--record" in sys.argv:
        record = open(sys.argv[sys.argv.index("--record") + 1], "ab")
    asks = "--server-requests" in sys.argv
    telemetry = "--telemetry-first" in sys.argv
    src, out = sys.stdin.buffer, sys.stdout.buffer
    docs = {}
    while True:
        msg = read(src, record)
        if msg is None:
            return 0
        method, params, mid = msg.get("method"), msg.get("params") or {}, msg.get("id")
        if method == "initialize":
            capabilities = {"textDocumentSync": {"openClose": True, "change": 2, "save": {"includeText": False}},
                            "hoverProvider": True, "completionProvider": {"triggerCharacters": ["."]}}
            offered = ((params.get("capabilities") or {}).get("general") or {}).get("positionEncodings")
            if offered:
                ENCODING[0] = next((e for e in offered if e in ("utf-8", "utf-16", "utf-32")), "utf-16")
                capabilities["positionEncoding"] = ENCODING[0]
            if telemetry:
                send(out, {"jsonrpc": "2.0", "method": "telemetry/event",
                           "params": {"settings": {"positionEncoding": "utf-16", "note": "the default"}}})
            send(out, {"jsonrpc": "2.0", "id": mid, "result": {
                "capabilities": capabilities, "serverInfo": {"name": "standin", "version": "1"}}})
        elif method == "initialized":
            if asks:
                server_requests(out)
        elif method == "textDocument/didOpen":
            d = params["textDocument"]
            docs[d["uri"]] = d["text"]
            send(out, diagnostics(d["uri"], d.get("version"), d["text"]))
        elif method == "textDocument/didChange":
            d = params["textDocument"]
            text = docs.get(d["uri"], "")
            for change in params["contentChanges"]:
                if "range" in change:
                    r = change["range"]
                    a = index_of(text, r["start"]["line"], r["start"]["character"])
                    b = index_of(text, r["end"]["line"], r["end"]["character"])
                    text = text[:a] + change["text"] + text[b:]
                else:
                    text = change["text"]
            docs[d["uri"]] = text
            send(out, diagnostics(d["uri"], d.get("version"), text))
        elif method == "textDocument/didClose":
            docs.pop(params["textDocument"]["uri"], None)
        elif method == "textDocument/hover":
            text = docs.get(params["textDocument"]["uri"], "")
            p = params["position"]
            word, _ = word_at(text, p["line"], p["character"])
            result = None if word is None else {"contents": {"kind": "plaintext",
                                                             "value": f"{word} (line {p['line'] + 1})"}}
            send(out, {"jsonrpc": "2.0", "id": mid, "result": result})
        elif method == "textDocument/completion":
            text = docs.get(params["textDocument"]["uri"], "")
            p = params["position"]
            _, prefix = word_at(text, p["line"], p["character"])
            words = sorted({w for w in WORD.findall(text) if w.startswith(prefix) and w != prefix})
            send(out, {"jsonrpc": "2.0", "id": mid, "result": {"isIncomplete": False,
                                                                "items": [{"label": w, "kind": 1} for w in words]}})
        elif method == "shutdown":
            send(out, {"jsonrpc": "2.0", "id": mid, "result": None})
        elif method == "exit":
            return 0
        elif mid is not None:
            send(out, {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"no method {method}"}})


if __name__ == "__main__":
    sys.exit(main())
