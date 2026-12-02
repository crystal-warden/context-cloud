"""The Pyrefly evidence adapter (`contextcloud.engines.pyrefly`): its client against a stand-in server replaying
recorded Pyrefly 1.4.0 replies, its reading of TSP types, its positions, and its failures, none of which needs
Pyrefly; and one test against the real binary when it is present."""
import io
import json
import os
import shutil
import stat
import sys
import time
from pathlib import Path

import pytest

from contextcloud.engines.lsp import frame, read_frame
from contextcloud.engines.pyrefly import (PyreflyEngine, callee_span, find_binary, from_utf16, path_to_uri,
                                          utf16_col)

ROOT = Path(__file__).resolve().parent.parent
STANDIN = Path(__file__).resolve().parent / "pyrefly_standin.py"
ORDERS_SITES = [(7, 4), (8, 13), (9, 8), (10, 6)]           # charge(), payments.charge(), Cart(), c.add()
ORDERS_TRUTH = ["payments.charge", "payments.charge", "cart.Cart", "cart.Cart.add"]


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    shutil.copytree(ROOT / "fixtures" / "cross_file_call" / "repo", root)
    return root


@pytest.fixture
def standin(tmp_path, monkeypatch):
    """A `pyrefly` executable that runs the stand-in; returns (path, log file)."""
    exe = tmp_path / "bin" / "pyrefly"
    exe.parent.mkdir()
    exe.write_text(f"#!/bin/sh\nexec '{sys.executable}' '{STANDIN}' \"$@\"\n")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "standin.log"
    monkeypatch.setenv("STANDIN_LOG", str(log))
    for name in ("STANDIN_MODE", "STANDIN_VERSION", "STANDIN_PROTOCOL"):
        monkeypatch.delenv(name, raising=False)
    return exe, log


def received(log):
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


# ------------------------------------------------------------------------------------------------- framing

def test_frames_round_trip():
    stream = io.BytesIO(frame({"jsonrpc": "2.0", "id": 1, "result": "é"}) + frame({"jsonrpc": "2.0", "method": "m"}))
    assert read_frame(stream) == {"jsonrpc": "2.0", "id": 1, "result": "é"}
    assert read_frame(stream) == {"jsonrpc": "2.0", "method": "m"}
    assert read_frame(stream) is None


# ------------------------------------------------------------------------------------------------- positions

def test_callee_span_is_the_whole_callee_expression():
    text = "import payments\n\ndef f(c):\n    payments.charge(1)\n    g(2)\n    c.a.b(3)\n"
    assert callee_span(text, 4, 13) == (4, 4, 4, 19)          # payments.charge, not charge alone
    assert callee_span(text, 5, 4) == (5, 4, 5, 5)
    assert callee_span(text, 6, 8) == (6, 4, 6, 9)            # c.a.b
    assert callee_span(text, 6, 4) is None                    # `c` names no call: never ask about something else


def test_a_chained_call_split_over_lines_is_found_from_the_line_it_starts_on():
    text = "import hmac\n\ndef f(k):\n    return hmac.new(\n        k,\n    ).hexdigest()\n"
    assert callee_span(text, 4, 6) == (4, 11, 6, 15)          # stored at line 4, `hexdigest` at column 6 of line 6
    assert callee_span(text, 4, 16) == (4, 11, 4, 19)         # hmac.new itself


def test_callee_span_on_a_buffer_ast_cannot_read_falls_back_to_the_name():
    assert callee_span("def f(:\n    charge(1\n", 2, 4) == (2, 4, 2, 10)


def test_columns_are_code_points_in_and_utf16_on_the_wire():
    line = "    s = '\U0001F600'; charge(1)"               # an emoji is one code point, two UTF-16 units
    col = line.index("charge")
    assert utf16_col(line, col) == col + 1
    assert from_utf16(line, utf16_col(line, col)) == col
    text = f"from payments import charge\n{line}\n"
    assert callee_span(text, 2, col) == (2, col, 2, col + len("charge"))


# ------------------------------------------------------------------------------------------------- reading types

def _fn(name, uri, line, char, bound=None):
    out = {"kind": 2, "id": 7, "flags": 4, "declaration": {"kind": 0, "category": 5, "name": name, "node": {
        "uri": uri, "range": {"start": {"line": line, "character": char}, "end": {"line": line, "character": char + len(name)}}}}}
    if bound:
        out["boundToType"] = bound
    return out


def _engine_without_server(root):
    engine = PyreflyEngine.__new__(PyreflyEngine)
    from contextcloud.engines.pyrefly import Namer
    engine.root, engine.namer, engine.buffers = Path(root).resolve(), Namer(Path(root)), {}
    return engine


def test_a_union_of_functions_is_candidates_and_any_is_none(repo):
    engine = _engine_without_server(repo)
    uri = path_to_uri(repo / "payments.py")
    union = {"kind": 4, "id": 1, "flags": 0, "subTypes": [_fn("charge", uri, 0, 4), {"kind": 9, "id": 2, "typeReferenceId": 7}]}
    answer = engine.interpret(union)
    assert answer.status == "definite" and answer.targets[0].target == "payments.charge"   # one function, twice
    (repo / "payments.py").write_text("def charge(amount):\n    return amount\n\n\ndef refund(amount):\n    return amount\n")
    engine.namer._cache.clear()
    both = {"kind": 4, "id": 1, "flags": 0, "subTypes": [_fn("charge", uri, 0, 4), _fn("refund", uri, 4, 4)]}
    answer = engine.interpret(both)
    assert answer.status == "candidates" and [t.target for t in answer.targets] == ["payments.charge", "payments.refund"]
    assert engine.interpret({"kind": 0, "id": 1, "flags": 0, "name": "any"}).status == "none"
    assert engine.interpret(None).status == "none"
    instance = {"kind": 3, "id": 1, "flags": 2, "declaration": {"kind": 0, "name": "Cart", "node": {"uri": path_to_uri(repo / "cart.py"),
                "range": {"start": {"line": 0, "character": 6}, "end": {"line": 0, "character": 10}}}}}
    assert engine.interpret(instance).status == "none"                                        # calling an instance
    instance["flags"] = 1
    assert engine.interpret(instance).targets[0].target == "cart.Cart"                         # calling the class


def test_an_empty_range_is_named_by_name_in_its_file_and_a_stale_position_never(repo):
    engine = _engine_without_server(repo)
    cart = path_to_uri(repo / "cart.py")
    empty = _fn("add", cart, 0, 0)
    empty["declaration"]["node"]["range"]["end"] = {"line": 0, "character": 0}
    answer = engine.interpret(empty)
    assert answer.status == "definite" and answer.targets[0].target == "cart.Cart.add"
    assert answer.targets[0].located == "by name"
    stale = _fn("bill", path_to_uri(repo / "payments.py"), 0, 4)                               # charge is there now
    answer = engine.interpret(stale)
    assert answer.status == "none" and "stale" in answer.why


# ------------------------------------------------------------------------------------------------- the client

def test_resolves_recorded_calls_through_the_handshake(repo, standin):
    exe, log = standin
    with PyreflyEngine(repo, binary=str(exe)) as engine:
        assert engine.available, engine.reason
        assert engine.protocol == "0.4.1"
        answers = engine.resolve_calls("orders.py", [{"line": l, "col": c} for l, c in ORDERS_SITES])
        assert [a.status for a in answers] == ["definite"] * 4
        assert [a.targets[0].target for a in answers] == ORDERS_TRUTH
        assert answers[3].as_dict()["target_line"] == 2
        process = engine.conn.process
    assert process.poll() is not None                                                          # shut down
    methods = [m.get("method") for m in received(log)]
    assert methods[:3] == ["initialize", "initialized", "typeServer/getSupportedProtocolVersion"]
    assert methods[-2:] == ["shutdown", "exit"]
    query = next(m for m in received(log) if m.get("method") == "typeServer/getComputedType")
    assert set(query["params"]) == {"arg", "snapshot"} and set(query["params"]["arg"]) == {"uri", "range"}


def test_a_site_with_no_callee_name_is_unavailable_not_an_error(repo, standin):
    with PyreflyEngine(repo, binary=str(standin[0])) as engine:
        answer, = engine.resolve_calls("orders.py", [(7, None)])
        assert answer.status == "unavailable" and engine.available


def test_buffers_open_change_and_close_and_answers_wait_for_the_recheck(repo, standin, monkeypatch):
    exe, log = standin
    monkeypatch.setenv("STANDIN_RECHECK", "0.4")
    with PyreflyEngine(repo, binary=str(exe)) as engine:
        text = (repo / "orders.py").read_text()
        assert engine.set_buffer("orders.py", text) and engine.set_buffer("orders.py", text + "\n")
        started = time.perf_counter()
        answer, = engine.resolve_calls("orders.py", [(7, 4)])
        assert time.perf_counter() - started >= 0.3                     # waited for snapshotChanged
        assert answer.status == "definite"                              # and so answered from the settled state
        engine.drop_buffer("orders.py")
        assert engine.saved(changed=["payments.py"])
        answer, = engine.resolve_calls("orders.py", [(7, 4)])
        assert answer.status == "definite"
    messages = [m for m in received(log) if m.get("method", "").startswith(("textDocument/did", "workspace/didChange"))]
    assert [m["method"] for m in messages] == ["textDocument/didOpen", "textDocument/didChange", "textDocument/didClose",
                                              "workspace/didChangeWatchedFiles"]
    assert messages[0]["params"]["textDocument"]["version"] == 1 and messages[1]["params"]["textDocument"]["version"] == 2
    assert messages[1]["params"]["contentChanges"] == [{"text": text + "\n"}]
    assert messages[3]["params"]["changes"][0]["type"] == 2


@pytest.mark.parametrize("env, expect", [
    ({"STANDIN_VERSION": "pyrefly 0.9.2"}, "too old"),
    ({"STANDIN_VERSION": "something else"}, "too old or unrecognised"),
    ({"STANDIN_PROTOCOL": "0.3.0"}, "unsupported Type Server Protocol"),
    ({"STANDIN_MODE": "crash_on_start"}, "handshake failed"),
])
def test_an_engine_that_cannot_start_is_unavailable(repo, standin, monkeypatch, env, expect):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    engine = PyreflyEngine(repo, binary=str(standin[0]), start_timeout=5)
    assert not engine.available and expect in engine.reason
    answer, = engine.resolve_calls("orders.py", [(7, 4)])
    assert answer.status == "unavailable"
    engine.close()


def test_a_missing_binary_is_unavailable(repo, monkeypatch):
    monkeypatch.setenv("CONTEXTCLOUD_PYREFLY", str(repo / "no-such-pyrefly"))
    monkeypatch.setenv("PATH", str(repo))
    engine = PyreflyEngine(repo)
    assert not engine.available and "not found" in engine.reason
    assert engine.resolve_calls("orders.py", [(7, 4)])[0].status == "unavailable"


def test_a_crash_mid_query_makes_every_answer_unavailable_and_never_raises(repo, standin, monkeypatch):
    monkeypatch.setenv("STANDIN_MODE", "crash_on_query")
    engine = PyreflyEngine(repo, binary=str(standin[0]))
    assert engine.available
    answers = engine.resolve_calls("orders.py", ORDERS_SITES)
    assert [a.status for a in answers] == ["unavailable"] * 4
    assert not engine.available and "stopped" in engine.reason
    assert engine.resolve_calls("orders.py", ORDERS_SITES[:1])[0].status == "unavailable"
    engine.close()


def test_a_server_that_never_answers_times_out(repo, standin, monkeypatch):
    monkeypatch.setenv("STANDIN_MODE", "hang_on_query")
    with PyreflyEngine(repo, binary=str(standin[0]), request_timeout=0.3) as engine:
        started = time.perf_counter()
        answers = engine.resolve_calls("orders.py", ORDERS_SITES[:2])
        assert time.perf_counter() - started < 3
        assert [a.status for a in answers] == ["unavailable"] * 2 and "no answer" in answers[0].why
        assert engine.available                                          # a slow answer is not a dead server


# ------------------------------------------------------------------------------------------------- the real thing

REAL = find_binary()


@pytest.mark.skipif(REAL is None, reason="pyrefly is not installed (set CONTEXTCLOUD_PYREFLY)")
def test_real_pyrefly_resolves_the_fixture_and_an_unsaved_buffer(repo):
    with PyreflyEngine(repo, binary=str(REAL)) as engine:
        assert engine.available, engine.reason
        answers = engine.resolve_calls("orders.py", ORDERS_SITES)
        assert [a.status for a in answers] == ["definite"] * 4
        assert [a.targets[0].target for a in answers] == ORDERS_TRUTH
        # an unsaved buffer: a call typed but not saved is answered from the buffer's text
        text = (repo / "orders.py").read_text() + "    c.add(total)\n    charge(1)\n"
        assert engine.set_buffer("orders.py", text)
        answers = engine.resolve_calls("orders.py", [(11, 6), (12, 4)])
        assert [a.targets[0].target if a.targets else a.status for a in answers] == ["cart.Cart.add", "payments.charge"]
        # a saved rename is seen once reported
        engine.drop_buffer("orders.py")
        (repo / "payments.py").write_text((repo / "payments.py").read_text().replace("def charge", "def bill"))
        engine.saved(changed=["payments.py"])
        assert engine.resolve_calls("orders.py", [(7, 4)])[0].status == "none"
        assert engine.rss_kb() and engine.rss_kb() > 0
