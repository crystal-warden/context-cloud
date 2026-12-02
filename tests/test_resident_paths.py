"""The MCP server's resident path service: on_path and reaches answered from the derived
relations by a graph kept until the store moves, identical to valueflow.ValueFlow's answers."""
import sqlite3

from contextcloud import valueflow
from contextcloud.indexer import Indexer
from contextcloud.mcp_server import PathService
from contextcloud.store import Store

APP = '''
def charge(n):
    return n

def refund(n):
    return -n

def call_with_retry(fn, n=3):
    return fn(n)

TABLE = {"pay": charge}

def main(kind):
    call_with_retry(charge)
    return TABLE[kind](3)

def audit():
    return main("pay")
'''


def _index(tmp_path, monkeypatch):
    monkeypatch.setenv("CONTEXTCLOUD_VALUEFLOW", "1")
    root = tmp_path / "repo"
    root.mkdir()
    (root / "app.py").write_text(APP)
    store = Store(tmp_path / "index.sqlite")
    indexer = Indexer(root, store)
    indexer.index_all()
    store.db.commit()
    return root, store, indexer


def test_the_graph_from_the_relations_is_value_flows(tmp_path, monkeypatch):
    _root, store, _indexer = _index(tmp_path, monkeypatch)
    service = PathService(tmp_path / "index.sqlite")
    flow, reloaded = service.flow("saved")
    assert not reloaded
    reference = valueflow.ValueFlow(sqlite3.connect(tmp_path / "index.sqlite"), "saved").graph()
    assert {k: v for k, v in flow.graph().items()} == {k: v for k, v in reference.items()}
    found = service.on_path(["app.audit"], ["app.charge", "app.refund"])
    assert found["certainty"] != "none" and found["pair"][0] == "app.audit"
    assert found["path"][0] == "app.audit"
    direct = valueflow.ValueFlow(sqlite3.connect(tmp_path / "index.sqlite"), "saved")
    for target in ("app.charge", "app.refund"):
        assert service.reaches("app.audit", target)["certainty"] == direct.path("app.audit", target)["certainty"]
    assert service.on_path(["app.charge"], ["app.refund"])["certainty"] == "none"


def test_a_change_to_the_store_rebuilds_the_graph(tmp_path, monkeypatch):
    root, store, indexer = _index(tmp_path, monkeypatch)
    service = PathService(tmp_path / "index.sqlite")
    service.on_path(["app.audit"], ["app.refund"])
    assert service.on_path(["app.audit"], ["app.refund"])["reloaded"] is False
    builds = service.builds
    (root / "app.py").write_text(APP + "\n\ndef late():\n    return refund(1)\n")
    indexer.sync_saved(["app.py"])
    store.db.commit()
    found = service.reaches("app.late", "app.refund")
    assert found["reloaded"] is True and service.builds == builds + 1
    assert found["certainty"] == "certain"
