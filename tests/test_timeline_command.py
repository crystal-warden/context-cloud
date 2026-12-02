"""The `timeline` command (A8): the latest session's changes in plain words, and as JSON for the app."""
import json


def test_the_timeline_command_lists_the_session_in_plain_words(tmp_path, monkeypatch, capsys):
    from contextcloud import journeyman
    root = tmp_path / "ws"
    root.mkdir()
    (root / "orders.py").write_text("def total(lines):\n    return sum(lines)\n")
    monkeypatch.chdir(root)
    assert journeyman.main(["index"]) == 0
    (root / "orders.py").write_text("def total(lines):\n    return sum(lines)\n\n\ndef refund(order):\n    return -total(order)\n")
    capsys.readouterr()
    assert journeyman.main(["timeline", "--json"]) == 0
    answer = json.loads(capsys.readouterr().out)
    session = answer["sessions"][-1]
    assert session["changed"][0][0] == "orders.refund"
    assert journeyman.main(["timeline"]) == 0
    text = capsys.readouterr().out
    assert "orders.py on disk: added orders.refund" in text and "Most changed: orders.py (1 change)" in text


def test_the_timeline_says_when_a_save_elsewhere_changed_how_certain_a_call_is(tmp_path, monkeypatch, capsys):
    from contextcloud import journeyman
    root = tmp_path / "ws"
    root.mkdir()
    (root / "orders.py").write_text("def total(lines):\n    return sum(lines)\n")
    (root / "report.py").write_text("from orders import total\n\n\ndef daily(lines):\n    return total(lines)\n")
    monkeypatch.chdir(root)
    assert journeyman.main(["index"]) == 0
    (root / "patch.py").write_text("import orders\n\n\ndef zero(lines):\n    return 0\n\n\norders.total = zero\n")
    capsys.readouterr()
    assert journeyman.main(["timeline", "--json"]) == 0
    session = json.loads(capsys.readouterr().out)["sessions"][-1]
    # the fields the app already reads are kept; these are added
    assert {"changed", "renamed", "created_unsaved", "churn", "most_churn"} <= set(session)
    change = session["certainty_changed"][0]
    assert (change["file"], change["subject"], change["target"], change["from"], change["to"]) == (
        "report.py", "report.daily", "orders.total", "semantic", "unknown")
    assert session["certainty"] == {"less_certain": 1, "more_certain": 0, "reason_only": 0}
    event = next(e for e in session["events"] if e["kind"] == "recertified")
    assert event["cause"] == next(e["event"] for e in session["events"] if e["file"] == "patch.py")
    assert journeyman.main(["timeline"]) == 0
    text = capsys.readouterr().out
    assert ("report.py on disk, after a change in patch.py: report.daily's call to orders.total went from certain to "
            "can't tell: total is patched at patch.py:8") in text
    assert "Certainty changes: 1 call became less certain." in text


def test_the_pack_s_own_files_are_not_the_learner_s_changes(tmp_path, monkeypatch, capsys):
    # The floor walk (2026-10-31): after Act I, Session changes said "171 names changed", the gates first, and the
    # app's swap of a gate file for the next lesson's read as the learner deleting a class.
    from contextcloud import journeyman
    root = tmp_path / "ws"
    (root / "gates").mkdir(parents=True)
    (root / "orders.py").write_text("def total(lines):\n    return sum(lines)\n")
    (root / "standin.py").write_text("def serve():\n    return 1\n")
    (root / "gates" / "test_orders.py").write_text(
        "import unittest\nfrom orders import total\n\n\nclass Gate(unittest.TestCase):\n"
        "    def test_total(self):\n        self.assertEqual(total([1, 2]), 3)\n")
    monkeypatch.chdir(root)
    monkeypatch.setenv("CONTEXTCLOUD_PACK_FILES", "standin.py")
    assert journeyman.main(["index"]) == 0
    # The learner adds a function; the app replaces the lesson's gate and the stand-in.
    (root / "orders.py").write_text("def total(lines):\n    return sum(lines)\n\n\ndef refund(order):\n    return -total(order)\n")
    (root / "gates" / "test_orders.py").unlink()
    (root / "gates" / "test_refund.py").write_text(
        "import unittest\nfrom orders import refund\n\n\nclass Gate(unittest.TestCase):\n"
        "    def test_refund(self):\n        self.assertEqual(refund([1]), -1)\n")
    (root / "standin.py").write_text("def serve():\n    return 2\n\n\ndef stop():\n    return 0\n")
    capsys.readouterr()
    assert journeyman.main(["timeline", "--json"]) == 0
    answer = json.loads(capsys.readouterr().out)
    session = answer["sessions"][-1]
    assert [name for name, _ in session["changed"]] == ["orders.refund"]
    assert {e["file"] for e in session["events"]} == {"orders.py"}
    assert session["churn"] == {"orders.py": 1} and session["most_churn"] == "orders.py"
    assert answer["most_churn"] == "orders.py"
    # The gate is still in the index: it is what tests the learner's function.
    assert journeyman.main(["where", "--json", "orders.refund"]) == 0
    tested = json.loads(capsys.readouterr().out)["testedBy"]
    assert [s["file"] for s in tested] == ["gates/test_refund.py"]


def test_a_folder_the_pack_names_is_left_out_of_the_index(tmp_path, monkeypatch):
    from contextcloud import journeyman
    root = tmp_path / "ws"
    (root / "qdesk" / "static").mkdir(parents=True)
    (root / "logs").mkdir()
    (root / "qdesk" / "__init__.py").write_text("")
    (root / "qdesk" / "static" / "bundle.py").write_text("x = 1\n")
    (root / "logs" / "rotate.py").write_text("y = 2\n")
    (root / "night.py").write_text("z = 3\n")
    monkeypatch.setenv("CONTEXTCLOUD_SKIP", "logs, qdesk/static/,night.py")
    assert journeyman.learner_files(root) == ["qdesk/__init__.py"]
    monkeypatch.delenv("CONTEXTCLOUD_SKIP")
    assert sorted(journeyman.learner_files(root)) == ["logs/rotate.py", "night.py", "qdesk/__init__.py", "qdesk/static/bundle.py"]
