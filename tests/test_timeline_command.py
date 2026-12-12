"""The `timeline` command: the latest session's changes in plain words, and as JSON for a program."""
import json

from contextcloud import answers


def test_the_timeline_command_lists_the_session_in_plain_words(tmp_path, monkeypatch, capsys):
    root = tmp_path / "ws"
    root.mkdir()
    (root / "orders.py").write_text("def total(lines):\n    return sum(lines)\n")
    monkeypatch.chdir(root)
    assert answers.main(["index"]) == 0
    (root / "orders.py").write_text("def total(lines):\n    return sum(lines)\n\n\ndef refund(order):\n    return -total(order)\n")
    capsys.readouterr()
    assert answers.main(["timeline", "--json"]) == 0
    answer = json.loads(capsys.readouterr().out)
    session = answer["sessions"][-1]
    assert session["changed"][0][0] == "orders.refund"
    assert answers.main(["timeline"]) == 0
    text = capsys.readouterr().out
    assert "orders.py on disk: added orders.refund" in text and "Most changed: orders.py (1 change)" in text


def test_the_timeline_says_when_a_save_elsewhere_changed_how_certain_a_call_is(tmp_path, monkeypatch, capsys):
    root = tmp_path / "ws"
    root.mkdir()
    (root / "orders.py").write_text("def total(lines):\n    return sum(lines)\n")
    (root / "report.py").write_text("from orders import total\n\n\ndef daily(lines):\n    return total(lines)\n")
    monkeypatch.chdir(root)
    assert answers.main(["index"]) == 0
    (root / "patch.py").write_text("import orders\n\n\ndef zero(lines):\n    return 0\n\n\norders.total = zero\n")
    capsys.readouterr()
    assert answers.main(["timeline", "--json"]) == 0
    session = json.loads(capsys.readouterr().out)["sessions"][-1]
    # the fields the app already reads are kept; these are added
    assert {"changed", "renamed", "created_unsaved", "churn", "most_churn"} <= set(session)
    change = session["certainty_changed"][0]
    assert (change["file"], change["subject"], change["target"], change["from"], change["to"]) == (
        "report.py", "report.daily", "orders.total", "semantic", "unknown")
    assert session["certainty"] == {"less_certain": 1, "more_certain": 0, "reason_only": 0}
    event = next(e for e in session["events"] if e["kind"] == "recertified")
    assert event["cause"] == next(e["event"] for e in session["events"] if e["file"] == "patch.py")
    assert answers.main(["timeline"]) == 0
    text = capsys.readouterr().out
    assert ("report.py on disk, after a change in patch.py: report.daily's call to orders.total went from certain to "
            "can't tell: total is patched at patch.py:8") in text
    assert "Certainty changes: 1 call became less certain." in text


def test_support_files_are_not_the_users_changes(tmp_path, monkeypatch, capsys):
    # A host that replaces its own test kit and a stand-in service between runs would otherwise bury the user's one
    # change under counts of names it changed itself, and read a swapped kit file as the user deleting a class.
    from contextcloud.layout import Layout
    layout = Layout(test_roots=("support",), test_file_patterns=(), support_paths=("support",))
    root = tmp_path / "ws"
    (root / "support").mkdir(parents=True)
    (root / "orders.py").write_text("def total(lines):\n    return sum(lines)\n")
    (root / "standin.py").write_text("def serve():\n    return 1\n")
    (root / "support" / "check_orders.py").write_text(
        "import unittest\nfrom orders import total\n\n\nclass Check(unittest.TestCase):\n"
        "    def test_total(self):\n        self.assertEqual(total([1, 2]), 3)\n")
    monkeypatch.setenv("CONTEXTCLOUD_SUPPORT_FILES", "standin.py")
    answers.index(root, layout=layout)
    # The user adds a function; the host replaces its kit file and the stand-in.
    (root / "orders.py").write_text("def total(lines):\n    return sum(lines)\n\n\ndef refund(order):\n    return -total(order)\n")
    (root / "support" / "check_orders.py").unlink()
    (root / "support" / "check_refund.py").write_text(
        "import unittest\nfrom orders import refund\n\n\nclass Check(unittest.TestCase):\n"
        "    def test_refund(self):\n        self.assertEqual(refund([1]), -1)\n")
    (root / "standin.py").write_text("def serve():\n    return 2\n\n\ndef stop():\n    return 0\n")
    answers.index(root, layout=layout)
    answer = answers.timeline(root, layout=layout)
    session = answer["sessions"][-1]
    assert [name for name, _ in session["changed"]] == ["orders.refund"]
    assert {e["file"] for e in session["events"]} == {"orders.py"}
    assert session["churn"] == {"orders.py": 1} and session["most_churn"] == "orders.py"
    assert answer["most_churn"] == "orders.py"
    # The kit file is still in the index: it is what tests the user's function.
    tested = answers.where(root, "orders.refund", layout)["testedBy"]
    assert [site["file"] for site in tested] == ["support/check_refund.py"]


def test_a_folder_the_environment_names_is_left_out_of_the_index(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    (root / "pkg" / "static").mkdir(parents=True)
    (root / "logs").mkdir()
    (root / "pkg" / "__init__.py").write_text("")
    (root / "pkg" / "static" / "bundle.py").write_text("x = 1\n")
    (root / "logs" / "rotate.py").write_text("y = 2\n")
    (root / "night.py").write_text("z = 3\n")
    monkeypatch.setenv("CONTEXTCLOUD_SKIP", "logs, pkg/static/,night.py")
    assert answers.project_files(root) == ["pkg/__init__.py"]
    monkeypatch.delenv("CONTEXTCLOUD_SKIP")
    assert sorted(answers.project_files(root)) == ["logs/rotate.py", "night.py", "pkg/__init__.py", "pkg/static/bundle.py"]
