"""The live LSP proxy: framing and text sync, confinement of editor URIs, tap ordering, encoding negotiation, and
pass-through that does not depend on the index worker being alive."""
import io
import json
import os

from contextcloud.lsp_proxy import Taps, Worker, apply_changes, frame, pump, read_message
from lsp_helper import Client, proxy_cmd, standin_cmd


def rng(l1, c1, l2, c2):
    return {"range": {"start": {"line": l1, "character": c1}, "end": {"line": l2, "character": c2}}}


def test_framing_round_trip_keeps_the_header_as_sent():
    body = json.dumps({"jsonrpc": "2.0", "method": "x", "params": {"t": "é💳"}}, ensure_ascii=False).encode()
    raw = b"Content-Length: %d\r\nContent-Type: application/vscode-jsonrpc; charset=utf-8\r\n\r\n" % len(body) + body
    stream = io.BytesIO(raw + frame(b"{}"))
    header, got = read_message(stream)
    assert header + got == raw
    assert read_message(stream) == (b"Content-Length: 2\r\n\r\n", b"{}")
    assert read_message(stream) is None


def test_incremental_changes_count_utf16_units_and_apply_in_order():
    text = 'x = "💳"; y = refund\n'
    new, completes = apply_changes(text, [{**rng(0, 14, 0, 20), "text": "charge"}])
    assert new == 'x = "💳"; y = charge\n' and not completes
    # the same range read as UTF-8 bytes is another place: the server chose utf-8
    assert apply_changes('a = "é"; b\n', [{**rng(0, 10, 0, 11), "text": "c"}], "utf-8")[0] == 'a = "é"; c\n'
    # two changes in one message: the second is placed in the text the first left
    new, completes = apply_changes("ab\ncd\n", [{**rng(0, 2, 0, 2), "text": "\nX"}, {**rng(2, 0, 2, 1), "text": "Z"}])
    assert new == "ab\nX\nZd\n" and completes
    # a range spanning lines completes a line; a full replacement does too
    assert apply_changes("a\nb\n", [{**rng(0, 1, 1, 0), "text": ""}])[1]
    assert apply_changes("a\n", [{"text": "b\n"}]) == ("b\n", True)
    # CRLF line endings, and a character past the end of its line
    assert apply_changes("a\r\nb\r\n", [{**rng(1, 9, 1, 9), "text": "!"}])[0] == "a\r\nb!\r\n"


def test_editor_uris_are_confined_to_the_workspace(tmp_path):
    root = tmp_path / "ws"
    (root / ".venv" / "lib").mkdir(parents=True)
    (root / "pkg").mkdir()
    (root / "pkg" / "a.py").write_text("def a():\n    return 1\n")
    (root / ".venv" / "lib" / "site.py").write_text("def leak():\n    pass\n")
    (tmp_path / "outside.py").write_text("def out():\n    pass\n")
    os.symlink(tmp_path / "outside.py", root / "link.py")
    worker = Worker(root, tmp_path / "index.sqlite")
    try:
        assert worker.file_of(f"file://{root}/pkg/a.py") == ("pkg/a.py", "")
        assert worker.file_of(f"file://{root}/pkg/new.py")[0] == "pkg/new.py"     # a file not yet saved
        for uri in (f"file://{tmp_path}/outside.py", f"file://{root}/../outside.py", f"file://{root}/link.py",
                    f"file://{root}/.venv/lib/site.py", f"file://{root}/notes.txt", "untitled:Untitled-1"):
            file, why = worker.file_of(uri)
            assert file is None and why, uri
    finally:
        worker.stop()


def test_pass_through_does_not_need_the_worker(tmp_path):
    """An index the worker cannot open kills the worker at start; the editor and the server still talk, unchanged."""
    root = tmp_path / "repo"
    root.mkdir()
    cmd = proxy_cmd(root, tmp_path / "no" / "such" / "dir" / "index.sqlite")
    replies = {}
    for name, command in (("straight", standin_cmd()), ("proxy", cmd)):
        client = Client(command)
        client.request("initialize", {"processId": None, "capabilities": {}})
        client.send({"jsonrpc": "2.0", "method": "textDocument/didOpen", "params": {"textDocument": {
            "uri": f"file://{root}/a.py", "languageId": "python", "version": 1, "text": "def a():\n    pass\n"}}})
        client.request("textDocument/hover", {"textDocument": {"uri": f"file://{root}/a.py"},
                                              "position": {"line": 0, "character": 4}})
        client.request("shutdown", None)
        client.send({"jsonrpc": "2.0", "method": "exit", "params": None})
        assert client.close() == 0
        replies[name] = bytes(client.received)
    assert replies["straight"] == replies["proxy"]


def test_the_server_tap_queues_the_initialize_result_before_the_editor_can_answer_it():
    """The editor reads the initialize result and sends its didOpen; the worker must have the result first, or it
    places the first changes in UTF-16 whatever the server chose. So the server's tap runs before the write, and only
    until the result has passed; a message that names a positionEncoding but has a method is queued and not taken
    for the result."""
    order = []
    taps = Taps(lambda body, from_server: order.append((from_server, body)))
    did_open = b'{"jsonrpc":"2.0","method":"textDocument/didOpen","params":{}}'

    class QuickEditor:          # it sends its didOpen while the result is still being written to it
        def write(self, data):
            taps.client(did_open)

        def flush(self):
            pass

    telemetry = b'{"jsonrpc":"2.0","method":"telemetry/event","params":{"positionEncoding":"utf-16"}}'
    result = b'{"id":1,"jsonrpc":"2.0","result":{"capabilities":{"positionEncoding":"utf-8"}}}'
    later = b'{"jsonrpc":"2.0","method":"window/logMessage","params":{"positionEncoding":"utf-32"}}'
    pump(io.BytesIO(frame(telemetry) + frame(result) + frame(later)), QuickEditor(), before=taps.server)
    assert order[:4] == [(True, telemetry), (False, did_open), (True, result), (False, did_open)]
    assert (True, later) not in order
    # a server that names no encoding: its first response ends the tap all the same, and nothing is copied
    quiet = Taps(lambda body, from_server: order.append(("quiet", body)))
    plain = b'{"id":1,"jsonrpc":"2.0","result":{"capabilities":{}}}'
    pump(io.BytesIO(frame(plain) + frame(later)), io.BytesIO(), before=quiet.server)
    assert quiet.result_seen and ("quiet", later) not in order


def test_the_worker_reads_the_encoding_only_from_the_servers_result(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    (root / "a.py").write_text("x = 1\n")
    worker = Worker(root, tmp_path / "index.sqlite")
    try:
        # an editor's answer to a server request: never the server's initialize result, whatever it holds
        worker.handle(b'{"jsonrpc":"2.0","id":2,"result":{"capabilities":{"positionEncoding":"utf-8"}}}')
        worker.handle(b'{"jsonrpc":"2.0","id":3,"result":[{"on":"textDocument/didSave"}]}')
        assert worker.encoding == "utf-16"
        worker.handle(b'{"jsonrpc":"2.0","method":"telemetry/event","params":{"positionEncoding":"utf-8"}}',
                      from_server=True)
        assert worker.encoding == "utf-16"
        worker.handle(b'{"jsonrpc":"2.0","id":1,"result":{"capabilities":{"positionEncoding":"utf-32"}}}',
                      from_server=True)
        assert worker.encoding == "utf-32"
        worker.handle(b'{"jsonrpc":"2.0","id":9,"result":{"capabilities":{"positionEncoding":"utf-8"}}}',
                      from_server=True)
        assert worker.encoding == "utf-32"          # the first result decides; nothing later changes it
    finally:
        worker.stop()


def test_a_saved_template_file_is_known_only_under_a_folder_the_template_pass_searched(tmp_path):
    root = tmp_path / "ws"
    (root / "templates").mkdir(parents=True)
    (root / "docs").mkdir()
    worker = Worker(root, tmp_path / "index.sqlite")
    try:
        uri = f"file://{root}/templates/page.html"
        assert worker.template_file_of(uri) is None                    # nothing searched yet
        worker.fast_store.db.execute("INSERT OR REPLACE INTO meta VALUES ('template_folders', '[\"templates\"]')")
        assert worker.template_file_of(uri) == "templates/page.html"
        assert worker.template_file_of(f"file://{root}/docs/page.html") is None
        assert worker.template_file_of(f"file://{tmp_path}/templates/page.html") is None
        assert worker.template_file_of("untitled:Untitled-1") is None
    finally:
        worker.stop()
