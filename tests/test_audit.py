"""The scip-python audit (contextcloud/audit.py).

The suite needs no scip-python: `tests/audit_case` holds two indexes scip-python 0.6.8 wrote, replayed by a runner that
copies one into place. `clean.scip` is scip-python's index of `audit_case/repo` itself. `contested.scip` is its index of
the same tree with `orders.py`'s first line made `from payments import refund as charge`, so at `orders.py:6` it names
`payments.refund` where Context Cloud, reading the real tree, is certain of `payments.charge`: a recorded disagreement.
One test runs the real binary when it is installed.
"""
import json
import shutil
import sqlite3
from pathlib import Path

import pytest

from contextcloud import audit as audit_module
from contextcloud.audit import as_text, audit
from contextcloud.cli import main
from contextcloud.edge_evidence import contests
from contextcloud.scip import SCIP_PYTHON

CASE = Path(__file__).resolve().parent / "audit_case"


def recorded(name):
    def run(tree, out):
        assert (tree / "orders.py").is_file() and not (tree / ".git").exists()
        shutil.copyfile(CASE / name, out)
    return run


def failing(tree, out):
    raise RuntimeError("exit status 1: no index written")


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    shutil.copytree(CASE / "repo", root)
    return root


def evidence_rows(index):
    db = sqlite3.connect(index)
    try:
        return db.execute("SELECT file, line, col, status, target FROM edge_evidence WHERE engine = 'scip-python' "
                          "ORDER BY file, line, col").fetchall()
    finally:
        db.close()


def mcp_contested(index):
    """What the MCP `contested` tool answers (mcp_server.contested) for the saved tier."""
    db = sqlite3.connect(index)
    try:
        return json.loads(json.dumps(contests(db, "saved"), default=str))
    finally:
        db.close()


def test_a_contest_from_recorded_answers(repo, tmp_path):
    index = tmp_path / "cc.sqlite"
    before = {p.name: p.stat().st_mtime_ns for p in repo.iterdir()}
    report = audit(repo, index, runner=recorded("contested.scip"), version="0.6.8")
    assert report["exit"] == 3 and report["status"] == "contested"
    assert report["sync"]["full"] is True
    [c] = report["contested"]
    assert (c["file"], c["line"], c["caller"], c["call"]) == ("orders.py", 6, "orders.checkout", "charge")
    assert c["context_cloud"]["target"] == "payments.charge"
    assert any(reason.startswith("Jedi resolved") for reason in c["context_cloud"]["why"])
    [scip] = [a for a in c["engines"] if a["engine"] == "scip-python"]
    assert (scip["target"], scip["agrees"], scip["version"]) == ("payments.refund", False, "scip-python 0.6.8")
    assert scip["snapshot"] == report["snapshot"] and report["snapshot"].startswith("tree ")
    # agreed at payments.refund(total); the unknown call is answered but contests nothing
    assert report["sites"]["agreed"] == 1 and report["sites"]["certain_scip_other"] == 1
    assert report["sites"]["answered"] == 2
    # the edit log records the call becoming contested
    assert [e["direction"] for e in report["edit_log"]] == ["contested"]
    assert "now contested" in report["edit_log"][0]["words"]
    # --json's `contested` is the MCP tool's answer
    assert json.loads(json.dumps(report["contested"], default=str)) == mcp_contested(index)
    text = as_text(report)
    assert "Contested: 1." in text and "orders.py:6" in text and "payments.refund" in text
    assert "Jedi resolved `charge` to payments.charge" in text and "Exit status 3" in text
    # the learner's files are untouched: no git repository, no file written
    assert {p.name: p.stat().st_mtime_ns for p in repo.iterdir()} == before


def test_a_clean_run(repo, tmp_path):
    index = tmp_path / "cc.sqlite"
    report = audit(repo, index, runner=recorded("clean.scip"), version="0.6.8")
    assert report["exit"] == 0 and report["status"] == "clean" and report["contested"] == []
    assert report["sites"]["agreed"] == 2 and report["sites"]["certain_scip_other"] == 0
    assert "Contested: 0." in as_text(report) and "nothing is contested" in as_text(report)
    assert mcp_contested(index) == []


def test_a_contest_cleared_by_the_next_audit_is_logged_and_its_rows_replaced(repo, tmp_path):
    index = tmp_path / "cc.sqlite"
    assert audit(repo, index, runner=recorded("contested.scip"), version="0.6.8")["exit"] == 3
    report = audit(repo, index, runner=recorded("clean.scip"), version="0.6.8")
    assert report["exit"] == 0 and report["sync"]["changed"] == 0
    assert [e["direction"] for e in report["edit_log"]] == ["uncontested"]
    assert [r[4] for r in evidence_rows(index) if r[3] == "definite"] == ["payments.charge", "payments.refund"]


@pytest.mark.parametrize("how", ["missing", "no version", "index fails"])
def test_an_unavailable_or_failing_scip_python_records_nothing(repo, tmp_path, how, capsys):
    index = tmp_path / "cc.sqlite"
    if how == "missing":
        binary = tmp_path / "nowhere" / "scip-python"
    else:
        binary = tmp_path / "scip-python"
        version = "exit 1" if how == "no version" else 'case "$1" in --version) echo 0.6.8;; *) exit 1;; esac'
        binary.write_text(f"#!/bin/sh\n{version}\n")
        binary.chmod(0o755)
    code = main(["audit", str(repo), str(index), "--scip-python", str(binary)])
    out = capsys.readouterr().out
    assert code == 2
    assert "Nothing was recorded" in out
    assert ("not found" in out) if how == "missing" else ("failed" in out or "did not give" in out)
    if index.exists():
        assert evidence_rows(index) == []
    code = main(["audit", str(repo), str(index), "--scip-python", str(binary), "--json"])
    report = json.loads(capsys.readouterr().out)
    assert code == 2 and report["exit"] == 2 and report["status"] in ("unavailable", "failed") and "contested" not in report


def test_a_failure_after_a_contest_records_nothing_and_counts_no_agreement(repo, tmp_path):
    index = tmp_path / "cc.sqlite"
    audit(repo, index, runner=recorded("contested.scip"), version="0.6.8")
    rows = evidence_rows(index)
    report = audit(repo, index, runner=failing, version="0.6.8")
    assert report["exit"] == 2 and report["status"] == "failed" and "sites" not in report
    assert evidence_rows(index) == rows                    # nothing written, nothing taken away
    assert len(mcp_contested(index)) == 1                  # the earlier answer still stands for the same text


def test_stale_rows_are_ignored_after_a_file_changes(repo, tmp_path):
    index = tmp_path / "cc.sqlite"
    assert audit(repo, index, runner=recorded("contested.scip"), version="0.6.8")["exit"] == 3
    # the learner edits orders.py after the audit: the recorded answers were about the old text
    (repo / "orders.py").write_text((repo / "orders.py").read_text() + "\n\n# reviewed\n")
    # scip-python's answers are kept against the text it read; once the index holds the new text they do not count
    db = sqlite3.connect(index)
    old = db.execute("SELECT DISTINCT sha256 FROM edge_evidence WHERE file = 'orders.py'").fetchall()
    db.close()
    report = audit(repo, index, runner=failing, version="0.6.8")     # brings the index up to date, then fails
    assert report["exit"] == 2 and report["sync"]["changed"] == 1
    db = sqlite3.connect(index)
    try:
        now = db.execute("SELECT sha256 FROM files WHERE file = 'orders.py' AND tier = 'saved'").fetchone()
        assert now not in old
        assert contests(db, "saved") == []
    finally:
        db.close()
    assert audit_module.tally(sqlite3.connect(index))["answered"] == 0


def test_the_hash_guard_alone_keeps_a_row_about_other_text_from_counting(repo, tmp_path):
    index = tmp_path / "cc.sqlite"
    audit(repo, index, runner=recorded("contested.scip"), version="0.6.8")
    db = sqlite3.connect(index)
    with db:
        db.execute("UPDATE edge_evidence SET sha256 = 'other text' WHERE file = 'orders.py'")
    assert contests(db, "saved") == [] and audit_module.tally(db)["answered"] == 0
    db.close()


@pytest.mark.skipif(not SCIP_PYTHON.is_file(), reason="scip-python is not installed")
def test_the_real_scip_python_agrees_on_the_fixture(repo, tmp_path):
    index = tmp_path / "cc.sqlite"
    report = audit(repo, index)
    assert report["exit"] == 0, as_text(report)
    assert report["version"] == "scip-python 0.6.8"
    assert report["sites"]["agreed"] == 2 and report["contested"] == []
    assert not (repo / ".git").exists()
