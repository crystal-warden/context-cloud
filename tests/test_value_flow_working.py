"""Value flow's working tier and its moves in the edit log: a buffer's resolution derives
value flow for the editor's view, a call through a value whose certainty moves is a `certainty_changed`, and with no
buffer open the working tier reads the saved one."""
import json
from pathlib import Path

from contextcloud import valueflow
from contextcloud.indexer import Indexer
from contextcloud.store import Store

RULES = "def charge():\n    return 1\n\n\ndef refund():\n    return 2\n\n\nHANDLER = charge\n"
APP = "import rules\n\n\ndef run(cb):\n    return cb()\n\n\ndef main():\n    return run(rules.HANDLER)\n"
TOOLS = "import rules\n\n\ndef switch():\n    rules.HANDLER = rules.refund\n"


def _setup(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("CONTEXTCLOUD_VALUEFLOW", "1")
    root = tmp_path / "repo"
    root.mkdir()
    (root / "rules.py").write_text(RULES)
    (root / "app.py").write_text(APP)
    store = Store(tmp_path / "index.sqlite")
    indexer = Indexer(root, store)
    indexer.index_all()
    store.db.commit()
    return root, store, indexer


def _cb(store: Store, tier: str):
    return store.db.execute("SELECT certainty, reason FROM value_calls WHERE tier = ? AND callee = 'cb'",
                            (tier,)).fetchone()


def _moves(store: Store):
    found = []
    for kind, file, tier, changed in store.db.execute(
            "SELECT kind, file, tier, certainty_changed FROM events WHERE certainty_changed IS NOT NULL ORDER BY event"):
        found += [(kind, file, tier, c["kind"], c["subject"], c["from"], c["to"], c["reason"]) for c in json.loads(changed)]
    return found


def test_a_buffer_derives_the_working_tier_and_the_move_is_an_event(tmp_path, monkeypatch):
    root, store, indexer = _setup(tmp_path, monkeypatch)
    assert _cb(store, "saved") == ("certain", "none")
    assert _cb(store, "working") is None
    assert valueflow.ValueFlow(store.db, "working").tier == "saved"      # no buffer: the saved tier answers
    indexer.set_working("tools.py", TOOLS)
    store.db.commit()
    assert _cb(store, "working") == ("unknown", "rebound_global")
    assert _cb(store, "saved") == ("certain", "none")                      # the saved tier never sees a buffer
    flow = valueflow.ValueFlow(store.db, "working")
    assert flow.tier == "working"
    assert flow.site("app.py", 5, 11)["certainty"] == "unknown"
    assert valueflow.ValueFlow(store.db, "saved").site("app.py", 5, 11)["certainty"] == "certain"
    assert _moves(store) == [("recertified", "app.py", "working", "value_call", "app.run", "certain", "unknown",
                              "rebound_global")]
    indexer.closed("tools.py")
    store.db.commit()
    assert _cb(store, "working") is None
    assert store.db.execute("SELECT COUNT(*) FROM vf_values WHERE tier = 'working'").fetchone()[0] == 0
    assert _moves(store)[-1] == ("recertified", "app.py", "working", "value_call", "app.run", "unknown", "certain",
                                 "rebound_global")


def test_a_save_moves_the_saved_tier_on_a_recertified_event_with_its_cause(tmp_path, monkeypatch):
    root, store, indexer = _setup(tmp_path, monkeypatch)
    (root / "tools.py").write_text(TOOLS)
    result = indexer.sync_saved(["tools.py"])
    store.db.commit()
    assert result["value_flow"]["certainty_changes"] == 1
    assert _cb(store, "saved") == ("unknown", "rebound_global")
    row = store.db.execute("SELECT e.cause, c.kind, c.file FROM events e JOIN events c ON c.event = e.cause"
                           " WHERE e.kind = 'recertified' AND e.file = 'app.py'").fetchone()
    assert row[1:] == ("saved", "tools.py")


def test_the_worker_defers_the_working_derivation(tmp_path, monkeypatch):
    root, store, indexer = _setup(tmp_path, monkeypatch)
    indexer.defer_working_flow = True
    indexer.set_working("tools.py", TOOLS)
    store.db.commit()
    assert _cb(store, "working") is None              # the resolution did not wait for value flow
    report = indexer.derive_value_flow("working")
    assert report["certainty_changes"] == 1 and _cb(store, "working") == ("unknown", "rebound_global")


def test_call_states_survive_lines_moving(tmp_path, monkeypatch):
    root, store, indexer = _setup(tmp_path, monkeypatch)
    before = valueflow.call_states(store.db, "saved")
    (root / "app.py").write_text("\n\n" + APP)
    indexer.sync_saved(["app.py"])
    store.db.commit()
    assert valueflow.call_states(store.db, "saved") == before
    assert _moves(store) == []
