"""Minimal JSON-RPC LSP client helper for lsp_proxy tests."""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional

from contextcloud.lsp_proxy import frame, read_message

STANDIN = Path(__file__).resolve().parent / "lsp_standin.py"


def answer_server(body: dict):
    method, params = body.get("method"), body.get("params") or {}
    if method == "workspace/configuration":
        return [{"lint": {"on": "textDocument/didSave"}, "capabilities": {"positionEncoding": "utf-8"}}
                for _ in params.get("items") or []]
    return None


class Client:
    def __init__(self, cmd: List[str], answer=answer_server) -> None:
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.received = bytearray()
        self.sent = bytearray()
        self.send_times: List[float] = []
        self.recv_times: List[float] = []
        self.responses: Dict[int, tuple] = {}
        self.server_requests: List[dict] = []
        self.answer = answer
        self.cv = threading.Condition()
        self.write_lock = threading.Lock()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        self.next_id = 1000

    def _read(self) -> None:
        while True:
            message = read_message(self.proc.stdout)
            if message is None:
                return
            now = time.monotonic()
            body = json.loads(message[1])
            with self.cv:
                self.received += message[0] + message[1]
                self.recv_times.append(now)
                if "id" in body and "method" not in body:
                    self.responses[body["id"]] = (now, body)
                elif "id" in body:
                    self.server_requests.append(body)
                self.cv.notify_all()
            if "id" in body and "method" in body and self.answer is not None:
                try:
                    self.send({"jsonrpc": "2.0", "id": body["id"], "result": self.answer(body)})
                except (BrokenPipeError, OSError, ValueError):
                    return

    def send(self, message: dict) -> float:
        data = frame(json.dumps(message, ensure_ascii=False).encode())
        with self.write_lock:
            sent = time.monotonic()
            self.proc.stdin.write(data)
            self.proc.stdin.flush()
            self.sent += data
            self.send_times.append(sent)
        return sent

    def wait_response(self, mid, timeout: float = 10.0) -> tuple:
        deadline = time.monotonic() + timeout
        with self.cv:
            while mid not in self.responses:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError(f"no response to {mid}")
                self.cv.wait(left)
            return self.responses[mid]

    def request(self, method: str, params) -> float:
        self.next_id += 1
        mid = self.next_id
        sent = self.send({"jsonrpc": "2.0", "id": mid, "method": method, "params": params})
        got, _ = self.wait_response(mid)
        return got - sent

    def close(self, timeout: float = 30.0) -> int:
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        code = self.proc.wait(timeout=timeout)
        self.reader.join(timeout=5)
        return code


def standin_cmd(record: Optional[Path] = None) -> List[str]:
    return [sys.executable, str(STANDIN)] + (["--record", str(record)] if record else [])


def proxy_cmd(root: Path, index: Path, record: Optional[Path] = None, server: Optional[List[str]] = None) -> List[str]:
    return [sys.executable, "-m", "contextcloud.lsp_proxy", "--root", str(root), "--index", str(index), "--"] + \
        (server if server is not None else standin_cmd(record))
