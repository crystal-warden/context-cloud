"""The interface rule (store.certify_full): a call Jedi resolves to a method of an abstract interface class of typing,
collections.abc or io is heuristic, with Jedi's answer as its candidate, because the concrete class's own method runs.
For example, `p.update(d)` on a dict is resolved as `typing.MutableMapping.update`,
`f.write(s)` on what `open()` returned as `typing.IO.write`, while `dict.update` and `TextIOWrapper.write` run."""
import sqlite3

from contextcloud.indexer import Indexer
from contextcloud.store import Store

STORE = '''import typing


def merge(counts: dict, extra: dict) -> dict:
    counts.update(extra)
    return counts


def save(path: str, text: str) -> int:
    with open(path, "w") as handle:
        return handle.write(text)


def pour(handle: typing.IO[str], text: str) -> int:
    return handle.write(text)


def own(items: list) -> None:
    items.append(1)
'''


def test_methods_of_interface_classes_are_heuristic_with_jedis_answer_as_candidate(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    (root / "store.py").write_text(STORE)
    store = Store(tmp_path / "index.sqlite")
    Indexer(root, store).index_all()
    store.db.commit()
    store.close()
    db = sqlite3.connect(str(tmp_path / "index.sqlite"))
    rows = {line: (raw, resolution, note, candidates) for line, raw, resolution, note, candidates in db.execute(
        "SELECT line, raw_target, resolution, note, candidates FROM edges WHERE kind = 'calls' AND file = 'store.py'")}
    for line in (5, 11, 15):
        raw, resolution, note, candidates = rows[line]
        assert raw in ("typing.MutableMapping.update", "typing.IO.write", "_collections_abc.MutableMapping.update"), (line, raw)
        assert resolution == "heuristic", (line, rows[line])
        assert note.startswith("interface: raw ") and "abstract interface class" in note
        assert candidates == f'["{raw}"]'
    # a builtin's own method is not an interface's
    assert rows[19][1] == "semantic" and rows[19][0] == "builtins.list.append"
