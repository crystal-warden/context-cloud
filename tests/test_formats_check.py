"""The producers_disagree check and the `formats` command (format contracts S4): the incident undeclared, declared and
fixed, the counters line, a boundable difference, a declared divergence, and the exit statuses."""
import json
import shutil
from pathlib import Path

import pytest

from contextcloud.cli import main
from contextcloud.formats import clang_ast
from contextcloud.formats.contracts import run

ROOT = Path(__file__).resolve().parent.parent
CASES = ROOT / "fixtures" / "formats"
CLANG = clang_ast.find_clang()


def report_of(tmp_path, case="E1a", declared=False):
    repo = tmp_path / "repo"
    shutil.copytree(CASES / case / "repo", repo)
    if declared:
        shutil.copy(CASES / "E1c" / "formats.toml", repo / "formats.toml")
    return run(repo, tmp_path / "index.sqlite", None, None, CASES / case / "ast")


def test_before_the_fix_one_candidate_disagreement_on_column_three(tmp_path):
    report = report_of(tmp_path)
    assert report["exit"] == 3 and len(report["findings"]) == 1
    f = report["findings"][0]
    assert (f["column"], f["condition_column"], f["when"], f["certainty"], f["outcome"]) == \
        (3, 5, "zero", "candidate", "differ_unboundable")
    text = f["text"]
    assert text.startswith("a line format (inferred from 16 columns read by decision_reader._parse; frame_batch.c:2 "
                           "names the 16 fields in order;")
    assert "candidate disagreement on column 3 (edge) when column 5 (emitted) is 0." in text
    assert "frame_loader.c:24 prints -1 when have_event is 0, else ev.edge" in text
    assert "frame_batch.c:39 prints out->edge, a field of struct frame_event, under no condition; whether it is -1 when " \
           "ring_used is 0 depends on code this check did not follow" in text
    assert "audit_compare.py:16 reads edge only under `ok and py.outcome in (fr.ALLOW, fr.DROP)`" in text
    assert "reached from audit_gate.py:19 only under the caller's `row.outcome != fr.OTHER` (audit_gate.py:18)" in text
    assert "No reader found that reads column 3 outside a guard on another column" in text


def test_after_the_fix_every_column_agrees(tmp_path):
    report = report_of(tmp_path, "E1b")
    assert report["exit"] == 0 and report["findings"] == []
    group = [g for g in report["groups"] if len(g["producers"]) == 2][0]
    assert all(c["outcome"] == "equal" for c in group["columns"]) and len(group["columns"]) == 16
    assert "agree on every column (candidate: the link is inferred)" in group["text"]


def test_declared_the_disagreement_of_shape_is_confirmed(tmp_path):
    report = report_of(tmp_path, declared=True)
    assert report["exit"] == 3 and len(report["findings"]) == 1
    f = report["findings"][0]
    assert f["certainty"] == "confirmed" and f["column"] == 3 and f["group"] == "frame-decision-line/1"
    assert f["text"].startswith("frame-decision-line/1 (declared in formats.toml): confirmed disagreement of shape on "
                                "column 3 (edge) when column 5 (emitted) is 0.")
    assert "depends on code this check did not follow" in f["text"]
    assert "edge is sentinel -1 when column 5 (emitted) is 0; frame_batch.c:39 does not print it" in f["text"]


def test_the_counters_line_has_one_producer(tmp_path):
    group = [g for g in report_of(tmp_path)["groups"] if g["producers"] == ["device/frame_batch.c:44"]][0]
    assert group["text"].endswith("one producer, nothing to compare.") and "led by 'counters'" in group["text"]


def test_the_command_prints_the_words_or_the_json(tmp_path, capsys):
    repo = tmp_path / "repo"
    shutil.copytree(CASES / "E1a" / "repo", repo)
    recorded = str(CASES / "E1a" / "ast")
    assert main(["formats", str(repo), str(tmp_path / "i.sqlite"), "--recorded", recorded]) == 3
    out = capsys.readouterr().out
    assert "1 differences" in out and "candidate disagreement on column 3 (edge)" in out
    assert main(["formats", str(repo), str(tmp_path / "i.sqlite"), "--recorded", recorded, "--json"]) == 3
    data = json.loads(capsys.readouterr().out)
    assert data["findings"][0]["file"] and data["findings"][0]["line"] and data["findings"][0]["col"]
    assert all({"file", "line", "col"} <= set(s) for s in data["sites"])
    assert data["counts"]["links_on_arity_and_conversions_only"] == 1


def test_without_a_c_engine_nothing_is_recorded(tmp_path, capsys):
    repo = tmp_path / "repo"
    shutil.copytree(CASES / "E1a" / "repo", repo)
    assert main(["formats", str(repo), str(tmp_path / "i.sqlite"), "--clang", str(tmp_path / "no-clang")]) == 2
    assert "no clang" in capsys.readouterr().out
    import sqlite3
    assert sqlite3.connect(tmp_path / "i.sqlite").execute("SELECT count(*) FROM format_sites").fetchone()[0] == 0


@pytest.mark.skipif(CLANG is None, reason="clang is not on this machine")
def test_a_boundable_difference_and_a_declared_divergence(tmp_path):
    for name, conv in (("left", "%u"), ("right", "%d")):
        (tmp_path / f"{name}.c").write_text(
            "#include <stdio.h>\n"
            f"/* {name}: prints the same line as {'right' if name == 'left' else 'left'} */\n"
            "int main(void) { unsigned a = 1, b = 2, c = 3, d = 4;\n"
            f"    printf(\"{conv} %u %u %u\\n\", a, b, c, d); return 0; }}\n")
    (tmp_path / "read.py").write_text("def read(line):\n    a, b, c, d = line.split()\n    return a\n")
    # different literals and a reader with no further sign: nothing links them, so nothing is compared
    report = run(tmp_path, tmp_path / "i.sqlite", CLANG)
    assert report["exit"] == 0 and report["groups"] == []
    declaration = ('[[format]]\nid = "four/1"\nstatement = "a b c d"\nproducers = ["left.c::main", "right.c::main"]\n'
                   'consumers = ["read.py::read"]\n')
    (tmp_path / "formats.toml").write_text(declaration)
    report = run(tmp_path, tmp_path / "i.sqlite", CLANG)
    assert report["exit"] == 3 and len(report["findings"]) == 1
    f = report["findings"][0]
    assert f["outcome"] == "differ_boundable" and f["why"] == "type" and f["certainty"] == "confirmed"
    assert "left.c:4 prints %u; right.c:4 prints %d" in f["text"]
    (tmp_path / "formats.toml").write_text(declaration + '[format.fields.a]\nposition = 1\ndivergent = true\n'
                                           'reason = "a is never negative"\n')
    report = run(tmp_path, tmp_path / "i.sqlite", CLANG)
    assert report["exit"] == 0 and report["findings"][0]["accepted"] == "a is never negative"
