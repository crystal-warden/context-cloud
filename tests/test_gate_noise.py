"""Mutants, drafts and a gate's local variables do not crowd the learner's names out of an answer."""
from contextcloud.journeyman import index, learner_files, search, where


def make(tmp_path):
    files = {
        "lot.py": "class Lot:\n    pass\n\n\ndef disposition(c):\n    return c\n",
        "other.py": "class Lot:\n    pass\n",
        "gates/__init__.py": "",
        "gates/test_lot.py": "def the_rule(test):\n    disposition = 1\n    return disposition\n\n\nclass Gate:\n    def test_a(self):\n"
                             "        disposition = 2\n        lot = 3\n",
        "gates/mutants/Lot_1.py": "class Lot:\n    pass\n",
        "gates/proposals/Lot_2.py": "class Lot:\n    pass\n",
    }
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text)
    index(tmp_path)
    return tmp_path


def test_mutants_and_proposals_are_not_read(tmp_path):
    ws = make(tmp_path)
    files = learner_files(ws)
    assert "lot.py" in files and "gates/test_lot.py" in files
    assert not [f for f in files if "mutants" in f or "proposals" in f]
    answer = where(ws, "Lot")
    assert [m["file"] for m in answer["matches"]] == ["lot.py", "other.py"]
    assert not [m for m in search(ws, "Lot")["matches"] if "mutants" in m["file"] or "proposals" in m["file"]]


def test_a_gates_local_variables_are_not_definitions(tmp_path):
    ws = make(tmp_path)
    answer = where(ws, "disposition")
    assert answer["symbol"] == "lot.disposition"
    assert where(ws, "lot")["matches"] == []


def test_learner_files_come_first(tmp_path):
    ws = make(tmp_path)
    (ws / "gates" / "test_lot.py").write_text("class Lot:\n    pass\n")
    index(ws)
    assert [m["file"] for m in where(ws, "Lot")["matches"]] == ["lot.py", "other.py", "gates/test_lot.py"]
