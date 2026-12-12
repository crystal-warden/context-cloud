"""The edit log's `recertified` pass reads only the files whose edges were written since they were last compared, and
writes exactly the log the pass over every file wrote (events.py).

Expected, written before the change: over a scripted series of saves, buffers typed, saved, closed and discarded, files
deleted and made again, two files saved in one sync and a module renamed, with the clock fixed, the `events` table
(every column but the process's monotonic clock) and the `event_state` table are the same whether the pass is restricted
(the files certification wrote, `store.changed_by_certification`, and the files resolved since) or reads every file
(CONTEXTCLOUD_RECERTIFY=all, the pass as it was). The restriction must also be real: after a save whose certification is
incremental, the files it reports are the saved file and the ones whose calls were judged again, not every file; after a
full certification it reports None; with no certification since, nothing.
"""
import shutil
import sqlite3
from pathlib import Path

import pytest

from contextcloud import incremental, store
from contextcloud.indexer import Indexer, _forget_cached_parses
from contextcloud.store import Store
from differential_helper import SCRIPT_FILES

STEPS = [
    # a new file patching core.rate: use.py's call moves without use.py being read again (a `recertified` row)
    ("save", {"patcher.py": "import core\ncore.rate = len\n"}),
    ("save", {"patcher.py": None}),
    # a buffer patching core.fee while another buffer calls it: the other buffer's call moves, and back at the close
    ("type_open", {"other.py": "import core\n\n\ndef t():\n    return core.fee()\n"}),
    ("type_open", {"use.py": "\n\ncore.fee = len\n"}),
    ("close", {"use.py": ""}),
    ("close", {"other.py": ""}),
    ("save", {"core.py": "\n\nrate = len\n"}),
    ("type_save_close", {"use.py": "\n\ncore.fee = len\n"}),
    ("type_discard", {"use.py": "\n\nclass Grand(Child):\n    def inner(self):\n        return 9\n"}),
    ("save", {"reader.py": "\n\nfrom stars import *\n\n\ndef read_all():\n    return hidden()\n"}),
    ("type_open", {"stars.py": "\n\n__all__ = ['shown']\n"}),
    ("save", {"queue.py": "def drain():\n    return 1\n"}),
    ("save", {"queue.py": None}),
    ("save", {"deco.py": "\n\ntarget = len\n", "core.py": "\n\ndef late():\n    return rate()\n"}),
    ("close", {"stars.py": ""}),
    ("save", {"deco.py": None}),
    ("save", {"deco.py": SCRIPT_FILES["deco.py"]}),
    ("rename", {"reader.py": "reader_moved.py"}),
    ("type_save_close", {"use.py": "\n\ndef unbound(o):\n    return Child.run(o)\n"}),
]


def drive(work: Path, watch=None) -> Path:
    """The series through the indexer's entry points, the clock fixed; `watch(step, indexer)` after each step."""
    root = work / "ws"
    root.mkdir(parents=True)
    for rel, text in SCRIPT_FILES.items():
        (root / rel).write_text(text)
    st = Store(work / "index.sqlite")
    now = [1_700_000_000.0]
    st.events.clock = lambda: now[0]
    indexer = Indexer(root, st)
    indexer.index_all()
    version = 1

    def read(rel: str) -> str:
        path = root / rel
        return path.read_text() if path.exists() else ""

    def type_(rel: str, text: str) -> None:
        nonlocal version
        version += 1
        indexer.opened(rel, read(rel), version)
        indexer.set_working_syntax(rel, text, version)
        _forget_cached_parses()
        indexer.write_working(rel, text, indexer.facts_and_reaches(rel, text, "working"), version)

    def save(files: dict) -> None:
        changed, deleted = [], []
        for rel, text in files.items():
            if text is None:
                (root / rel).unlink(missing_ok=True)
                deleted.append(rel)
            else:
                (root / rel).write_text(text)
                changed.append(rel)
        indexer.sync_saved(changed, deleted, note="didSave", on_saved=lambda _info: None, evidence_later=True)

    for n, (how, files) in enumerate(STEPS):
        now[0] += 10
        if how == "rename":
            (old, new), = files.items()
            text = read(old)
            (root / old).unlink()
            (root / new).write_text(text)
            indexer.sync_saved([new], [old], note="didSave")
        elif how == "close":
            indexer.closed(next(iter(files)), version)
        elif how == "save":
            save({rel: (None if text is None else (read(rel) + text if rel in SCRIPT_FILES or (root / rel).exists()
                                                    else text)) for rel, text in files.items()})
        else:
            (rel, chunk), = files.items()
            text = read(rel) + chunk
            type_(rel, text)
            if how == "type_discard":
                indexer.closed(rel, version)
            elif how == "type_save_close":
                save({rel: text})
                indexer.closed(rel, version)
        st.db.commit()
        if watch is not None:
            watch(n, indexer)
    st.close()
    return work / "index.sqlite"


def rows(index: Path, table: str, columns: str):
    with sqlite3.connect(f"file:{index}?mode=ro", uri=True) as db:
        return db.execute(f"SELECT {columns} FROM {table} ORDER BY 1, 2, 3").fetchall()


EVENT_COLUMNS = ("event, kind, file, tier, revision, version, serial, at, sha256, size, error_nodes, added, removed,"
                 " renamed, touched, edges_added, edges_removed, edges, detail, certainty_changed, certainty_counts,"
                 " cause, session")


def test_the_restricted_pass_writes_the_same_log_as_the_pass_over_every_file(tmp_path, monkeypatch):
    monkeypatch.delenv("CONTEXTCLOUD_RECERTIFY", raising=False)
    restricted = drive(tmp_path / "restricted")
    monkeypatch.setenv("CONTEXTCLOUD_RECERTIFY", "all")
    whole = drive(tmp_path / "whole")
    a, b = rows(restricted, "events", EVENT_COLUMNS), rows(whole, "events", EVENT_COLUMNS)
    assert len(a) == len(b) > 30
    assert a == b
    assert rows(restricted, "event_state", "file, tier, event, symbols, edges, certainty") == \
        rows(whole, "event_state", "file, tier, event, symbols, edges, certainty")
    kinds = {row[1] for row in a}
    assert {"indexed", "saved", "dependent", "deleted", "resolved", "closed", "recertified"} <= kinds
    # the series moved certainty in files it did not touch (the pass had work to do)
    assert any(row[1] == "recertified" for row in a)


def test_the_pass_is_restricted_to_what_certification_wrote(tmp_path):
    seen = {}

    def watch(step, indexer):
        if step == 6:
            # core.py saved with `rate = len`: the saved tier's certification judged core.py's own calls and use.py's
            # call to rate again; the working tier had no buffer. Both were taken by the pass already: nothing is left.
            seen["after"] = store.changed_by_certification(indexer.store.db, ("saved", "working"))
            state = incremental.state_of(indexer.store.db, "saved")
            seen["mode"] = state.last["mode"]
            # and a certification now, with nothing changed, writes no file
            store.certify(indexer.store.db, "saved")
            seen["idle"] = store.changed_by_certification(indexer.store.db, ("saved",))
            # a full certification writes every file's edges: None
            incremental.certify(indexer.store.db, "saved", full=True)
            seen["full"] = store.changed_by_certification(indexer.store.db, ("saved",))

    drive(tmp_path, watch)
    assert seen["mode"] == "incremental"
    assert seen["after"] == {"saved": set(), "working": set()}
    assert seen["idle"] == {"saved": set()}
    assert seen["full"] == {"saved": None}


def test_an_incremental_save_names_the_saved_file_and_the_files_judged_again(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    for rel, text in SCRIPT_FILES.items():
        (root / rel).write_text(text)
    st = Store(tmp_path / "index.sqlite")
    indexer = Indexer(root, st)
    indexer.index_all()
    taken = {}
    original = st.events.recertified

    def spy(tiers, detail=None, changed=None):
        taken["changed"] = changed
        return original(tiers, detail, changed)

    st.events.recertified = spy
    (root / "core.py").write_text(SCRIPT_FILES["core.py"] + "\n\nrate = len\n")
    indexer.sync_saved(["core.py"], note="didSave")
    st.close()
    assert taken["changed"]["saved"] is not None
    assert "core.py" in taken["changed"]["saved"] and "use.py" in taken["changed"]["saved"]
    assert taken["changed"]["saved"] <= {"core.py", "use.py"}
    assert taken["changed"]["working"] == set()


def test_certify_full_by_environment_reports_every_file(tmp_path, monkeypatch):
    monkeypatch.setenv(store.FULL_ENV, "full")
    root = tmp_path / "ws"
    root.mkdir()
    for rel, text in SCRIPT_FILES.items():
        (root / rel).write_text(text)
    st = Store(tmp_path / "index.sqlite")
    taken = {}
    original = st.events.recertified

    def spy(tiers, detail=None, changed=None):
        taken["changed"] = changed
        return original(tiers, detail, changed)

    st.events.recertified = spy
    Indexer(root, st).index_all()
    st.close()
    assert taken["changed"] == {"saved": None, "working": set()}
