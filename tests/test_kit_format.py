"""The course's test kit rewraps every error a lesson's test meets: the event is the learner's error, not the harness."""
from pathlib import Path

from contextcloud.diagnose import diagnose, from_python_output, is_harness
from case_helpers import DIAGNOSTICS_CASES as CASES


def event_of(case, tmp_path):
    text = (CASES / case / "run.txt").read_text().replace("{ws}", str(tmp_path.resolve()))
    return from_python_output(text, tmp_path)


def test_in_your_code_frames_are_the_learners(tmp_path):
    event = event_of("kit_check_call", tmp_path)
    assert event["error"] == {"kind": "NameError", "message": "name 'holdd' is not defined"}
    assert event["wrapped"] == "AssertionError"
    own = [f for f in event["frames"] if f["file"]]
    assert [(f["file"], f["line"], f["function"]) for f in own] == [("qdesk/rules.py", 9, "disposition")]


def test_harness_frames_carry_no_file(tmp_path):
    event = event_of("kit_check_call", tmp_path)
    harness = [f for f in event["frames"] if f.get("harness")]
    assert harness and all(f["file"] is None for f in harness)
    assert {f["path"].rsplit("/", 1)[-1] for f in harness} == {"__init__.py"}


def test_parenthesised_location_names_the_enclosing_function(tmp_path):
    (tmp_path / "qdesk").mkdir()
    (tmp_path / "qdesk" / "rules.py").write_text("def a():\n    pass\n\n\ndef disposition():\n    return x\n")
    text = ("Traceback (most recent call last):\n  File \"gates/__init__.py\", line 54, in _call_in_kit_shape\n    x\n"
            "AssertionError: Ran python triage.py today.csv\nIt printed\n    (nothing)\n"
            "then raised NameError: name 'x' is not defined (qdesk/rules.py, line 6)\nExpected it to run to the end\n")
    event = from_python_output(text, tmp_path)
    assert event["error"]["kind"] == "NameError"
    assert [(f["file"], f["function"]) for f in event["frames"] if f["file"]] == [("qdesk/rules.py", "disposition")]


def test_no_location_is_unknown_never_a_harness_frame(tmp_path):
    event = event_of("kit_no_location", tmp_path)
    assert event["error"]["kind"] == "ValueError" and not [f for f in event["frames"] if f["file"]]
    from contextcloud.journeyman import INDEX, index
    import sqlite3
    index(tmp_path)
    found = diagnose(event, tmp_path, sqlite3.connect(tmp_path / INDEX))
    assert [f["outcome"] for f in found] == ["unknown"]


def test_is_harness_leaves_tests_and_learner_files():
    assert is_harness("gates/__init__.py") and is_harness("gates/expect.py") and is_harness("gates/harness.py")
    assert not is_harness("gates/test_pkg.py") and not is_harness("qdesk/rules.py") and not is_harness(None)
    assert not is_harness("gates/mutants/Lot_1.py")
