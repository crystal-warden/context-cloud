"""Exception groups and SyntaxErrors that end a program are read like any other failure."""
import json

from contextcloud.diagnose import diagnose, from_python_output, has_failure
from case_helpers import DIAGNOSTICS_CASES as CASES
from contextcloud.journeyman import after_run


def event_of(case, tmp_path):
    return from_python_output((CASES / case / "run.txt").read_text().replace("{ws}", str(tmp_path.resolve())), tmp_path)


def test_a_group_is_read_as_its_sub_exceptions(tmp_path):
    event = event_of("exception_group", tmp_path)
    assert event["error"] == {"kind": "NameError", "message": "name 'lmit' is not defined"}
    assert [(f["file"], f["line"], f["function"]) for f in event["frames"]] == [
        ("nights.py", 16, "main"), ("nights.py", 5, "check_night")]
    assert event["group"]["message"] == "ExceptionGroup: nights failed (2 sub-exceptions)"
    assert [(e["kind"], e.get("site")) for e in event["group"]["errors"]] == [
        ("NameError", "nights.py:5"), ("ValueError", "nights.py:9")]


def test_a_group_never_passes_the_other_causes_off_as_explained(tmp_path):
    import sqlite3
    from contextcloud.journeyman import INDEX, index
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "nights.py").write_text((CASES / "exception_group" / "workspace" / "nights.py").read_text())
    index(ws)
    found = diagnose(event_of("exception_group", ws), ws, sqlite3.connect(ws / INDEX))
    last = found[-1]
    assert (last["outcome"], last["claim"]) == ("unknown", "cause")
    assert "ValueError: lot L7 has no supplier at nights.py:9" in last["reason"]


def test_a_syntax_error_without_a_traceback_header(tmp_path):
    event = event_of("syntax_error_run", tmp_path)
    assert event["error"]["kind"] == "SyntaxError" and event["error"]["message"] == "'(' was never closed"
    assert [(f["file"], f["line"]) for f in event["frames"]] == [("report.py", 2)]


def test_a_syntax_error_behind_an_import_names_the_broken_file(tmp_path):
    event = event_of("syntax_error_import", tmp_path)
    assert [(f["file"], f["line"]) for f in event["frames"]] == [("main.py", 1), ("report.py", 2)]


def test_has_failure():
    run = (CASES / "syntax_error_run" / "run.txt").read_text()
    assert has_failure(run) and has_failure((CASES / "exception_group" / "run.txt").read_text())
    assert not has_failure("test_x (gates.test_y.Gate.test_x) ... ok\n\nOK\n")
    assert not has_failure('  File "x.py", line 3\n')           # a frame alone is not a failure


def test_after_run_explains_a_syntax_error(tmp_path):
    (tmp_path / "report.py").write_text("def total(units):\n    return sum(units\n")
    out = tmp_path / "run.txt"
    out.write_text((CASES / "syntax_error_run" / "run.txt").read_text().replace("{ws}", str(tmp_path.resolve())))
    answer = after_run(tmp_path, out.relative_to(tmp_path))
    assert [(f["outcome"], f["claim"]) for f in answer["findings"]] == [("confirmed", "raised_at"), ("unknown", "cause")]
    assert "'(' was never closed" in answer["findings"][1]["reason"]
    json.dumps(answer)


def test_a_group_of_exceptions_made_in_place_points_where_the_group_was_raised(tmp_path):
    # `raise ExceptionGroup("...", [ValueError("L1001"), KeyError("L1002")])`: the sub-exceptions were never raised,
    # so they carry no traceback, and the group's own frames are the line in the learner's code.
    from contextcloud.diagnose import from_python_output
    ws = tmp_path / "ws"
    ws.mkdir()
    path = ws / "grp.py"
    run = ("  + Exception Group Traceback (most recent call last):\n"
           f'  |   File "{path}", line 4, in <module>\n  |     check([])\n'
           f'  |   File "{path}", line 2, in check\n'
           '  |     raise ExceptionGroup("two lots failed", [ValueError("L1001"), KeyError("L1002")])\n'
           "  | ExceptionGroup: two lots failed (2 sub-exceptions)\n"
           "  +-+---------------- 1 ----------------\n    | ValueError: L1001\n"
           "    +---------------- 2 ----------------\n    | KeyError: 'L1002'\n"
           "    +------------------------------------\n")
    event = from_python_output(run, ws)
    assert event["error"] == {"kind": "ValueError", "message": "L1001"}
    assert [(f["file"], f["line"], f["function"]) for f in event["frames"]] == [("grp.py", 4, "<module>"), ("grp.py", 2, "check")]
    assert [e["kind"] for e in event["group"]["errors"]] == ["ValueError", "KeyError"]
