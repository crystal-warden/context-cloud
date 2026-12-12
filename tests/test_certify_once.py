"""A save certifies each tier once, and only the tiers that changed: the saved tier's
certification at `on_saved` stands when nothing it reads changes after it, and the working tier is certified only while a
buffer is open. The answers are the ones certifying both tiers again from scratch gives.

Expected, written before the change: in a workspace of `core.py` (`def rate()`), `use.py` (`from core import rate`,
calls it) and `alone.py` (no import of either):

- a save of `alone.py` (a new function, so its shape changes) with `on_saved` and no buffer certifies the saved tier
  once and the working tier never;
- a save of `core.py` that changes its shape writes `use.py` again after `on_saved`, so the saved tier is certified
  twice (once for the saved file to be queryable, once after the dependent), the working tier never;
- with a buffer open on `use.py`, the same save of `alone.py` certifies the working tier once;
- after each, certifying both tiers again changes no edge.
"""
from contextcloud import indexer as indexer_module
from contextcloud.indexer import Indexer
from contextcloud.store import Store, certify

FILES = {"core.py": "def rate():\n    return 2\n",
         "use.py": "from core import rate\n\n\ndef total():\n    return rate() + 1\n",
         "alone.py": "def solo():\n    return 1\n"}


def make(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    for name, text in FILES.items():
        (root / name).write_text(text)
    store = Store(tmp_path / "index.sqlite")
    indexer = Indexer(root, store)
    indexer.index_all()
    return root, store, indexer


def counted(monkeypatch):
    runs = []
    real = indexer_module.certify

    def spy(db, tier):
        runs.append(tier)
        return real(db, tier)
    monkeypatch.setattr(indexer_module, "certify", spy)
    return runs


def edges(store):
    return sorted(store.db.execute("SELECT * FROM edges ORDER BY file, tier, kind, line, col, name").fetchall(),
                  key=repr)


def recertified_unchanged(store):
    before = edges(store)
    certify(store.db, "saved")
    certify(store.db, "working")
    return edges(store) == before


def save(root, indexer, file, addition):
    path = root / file
    path.write_text(path.read_text() + addition)
    told = []
    result = indexer.sync_saved([file], note=f"didSave {file}", on_saved=told.append, evidence_later=True)
    assert told, "on_saved was called"
    return result


def test_a_save_with_no_dependent_and_no_buffer_certifies_once(tmp_path, monkeypatch):
    root, store, indexer = make(tmp_path)
    runs = counted(monkeypatch)
    result = save(root, indexer, "alone.py", "\n\ndef more():\n    return 3\n")
    assert result["reindexed_dependents"] == []
    assert runs == ["saved"]
    assert set(result["certified"]) == {"saved", "working"} and not any(result["certified"]["working"].values())
    assert recertified_unchanged(store)


def test_a_save_whose_dependent_is_read_again_certifies_the_saved_tier_after_it(tmp_path, monkeypatch):
    root, store, indexer = make(tmp_path)
    runs = counted(monkeypatch)
    result = save(root, indexer, "core.py", "\n\ndef other():\n    return 4\n")
    assert result["reindexed_dependents"] == ["use.py"]
    assert runs == ["saved", "saved"]
    assert recertified_unchanged(store)


def test_an_open_buffer_is_certified_once(tmp_path, monkeypatch):
    root, store, indexer = make(tmp_path)
    indexer.set_working("use.py", FILES["use.py"] + "\n\ndef extra():\n    return rate()\n")
    runs = counted(monkeypatch)
    save(root, indexer, "alone.py", "\n\ndef more():\n    return 3\n")
    assert sorted(runs) == ["saved", "working"]
    assert recertified_unchanged(store)


def test_a_full_index_certifies_the_saved_tier_once(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    root.mkdir()
    for name, text in FILES.items():
        (root / name).write_text(text)
    store = Store(tmp_path / "index.sqlite")
    runs = counted(monkeypatch)
    Indexer(root, store).index_all()
    assert runs == ["saved"]
    assert recertified_unchanged(store)
