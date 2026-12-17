"""Incremental certification gives the full certification's answers (contextcloud/incremental.py)."""
from pathlib import Path

import pytest

import differential_helper as differential
from contextcloud import incremental, store
from contextcloud.indexer import Indexer
from contextcloud.store import Store

DATA = Path(__file__).resolve().parent / "data" / "incremental_certify"


def _modes(events):
    seen = {}
    for entry in events:
        for tier, last in (entry.get("modes") or {}).items():
            if last:
                seen.setdefault(last["mode"], 0)
                seen[last["mode"]] += 1
    return seen


def test_each_kind_of_edit_saved_and_typed_matches_a_full_certification(tmp_path):
    report = differential.scripted(tmp_path)
    assert report["mismatches"] == [], report["mismatches"][:2]
    modes = _modes(report["events"])
    # the incremental path is what was checked, not only the fallback
    assert modes.get("incremental", 0) > 3 * modes.get("full", 0), modes


@pytest.mark.parametrize("probe", ["override_mro", "star_import", "monkeypatch", "property_plugin", "deep_override", "receiver_flow", "jedi_flow", "receiver_writes", "class_making"])
def test_edits_to_a_probe_match_a_full_certification(tmp_path, probe):
    report = differential.edit_series(DATA / probe / "repo", tmp_path, steps=11, seed=3)
    assert report["mismatches"] == [], report["mismatches"][:2]


def test_edits_that_change_how_a_class_is_made_match_a_full_certification(tmp_path):
    kinds = differential.Edits.CLASS_KINDS + ("override", "base", "remove")
    report = differential.edit_series(DATA / "class_making" / "repo", tmp_path, steps=14, seed=3, kinds=kinds)
    assert report["mismatches"] == [], report["mismatches"][:2]


def test_the_check_fails_when_a_changed_key_is_withheld(tmp_path, monkeypatch):
    # the harness is only evidence if it can see a miss: with no key passed on, a rebinding in core.py leaves use.py's
    # call to core.rate as certain where the full certification makes it `rebound`
    monkeypatch.setattr(incremental.State, "_keys", lambda self, changed: set())
    report = differential.scripted(tmp_path)
    assert report["mismatches"], "the differential check found nothing with dependencies withheld"


def test_the_first_certification_of_a_connection_is_the_full_one(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    for rel, text in differential.SCRIPT_FILES.items():
        (root / rel).write_text(text)
    st = Store(tmp_path / "index.sqlite")
    Indexer(root, st).index_all()
    st.db.commit()
    state = incremental.state_of(st.db, "saved")
    assert state is not None and state.last["mode"] == "full"
    assert differential.compare(st.db) == {"edges": [], "counts": {}}
    # nothing changed: the next certification reads no file and judges no call
    store.certify(st.db, "saved")
    assert state.last["mode"] == "incremental" and state.last["judged"] == 0 and state.last["files"] == 0
    st.close()
    assert incremental.state_of(st.db, "saved") is None
