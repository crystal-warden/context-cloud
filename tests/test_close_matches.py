"""Close matches are candidates to compare, never corrections; Python's own hint is one of them, marked as Python's."""
import sqlite3

from contextcloud.diagnose import close_matches, diagnose, from_python_output
from case_helpers import DIAGNOSTICS_CASES as CASES
from contextcloud.journeyman import INDEX, index

import shutil


def run(case, tmp_path):
    ws = tmp_path / "ws"
    shutil.copytree(CASES / case / "workspace", ws)
    index(ws)
    text = (CASES / case / "run.txt").read_text().replace("{ws}", str(ws.resolve()))
    return diagnose(from_python_output(text, ws), ws, sqlite3.connect(ws / INDEX))


def test_close_matches_go_beyond_two_edits_by_ratio():
    assert close_matches("charge_rate", ["chargeback_rate", "main", "x"]) == ["chargeback_rate"]
    assert close_matches("untis", ["units", "total"]) == ["units"]
    assert close_matches("zzz", ["units", "total"]) == []


def test_pythons_hint_is_a_candidate_marked_as_python_s(tmp_path):
    found = run("hint_only", tmp_path)
    hint = [f for f in found if f["claim"] == "similar_name"]
    assert len(hint) == 1 and hint[0]["outcome"] == "candidate" and hint[0]["name"] == "print"
    assert "Python's own suggestion" in hint[0]["note"] and "site" not in hint[0]
    assert not [f for f in found if f["outcome"] == "confirmed" and f.get("subject") == "print"]


def test_pythons_hint_that_the_map_found_too_is_one_candidate(tmp_path):
    found = run("close_import", tmp_path)
    hints = [f for f in found if f["claim"] == "similar_name"]
    assert len(hints) == 1 and hints[0]["note"] == "Python suggests it too" and hints[0]["site"] == "rules.py:1"


def test_a_method_keeps_its_class(tmp_path):
    found = run("qualified_method", tmp_path)
    assert [(f["claim"], f["subject"]) for f in found if f["claim"] == "signature"] == [("signature", "Lot.held")]
