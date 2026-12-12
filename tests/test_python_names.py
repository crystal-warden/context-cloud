"""A standard-library name is answered from the calls the map holds, not with 'nothing in this repository is named'."""
import json

from contextcloud.answers import as_text, index, where


def make(tmp_path):
    (tmp_path / "money.py").write_text(
        "import json\nimport tomllib\nfrom decimal import Decimal\n\n\ndef rate(text):\n    return Decimal(text)\n\n\n"
        "def read(f):\n    return json.load(f)\n\n\ndef read_toml(f):\n    return tomllib.load(f)\n\n\n"
        "def own_load():\n    return 1\n")
    (tmp_path / "other.py").write_text("from decimal import Decimal\n\n\ndef total():\n    return Decimal(1) + Decimal(2)\n")
    index(tmp_path)
    return tmp_path


def test_decimal_is_answered_from_its_callers(tmp_path):
    answer = where(make(tmp_path), "Decimal")
    assert answer["symbol"] == "decimal.Decimal" and answer["python"] is True and answer["defined"] == []
    assert [(s["file"], s["name"]) for s in answer["calledFrom"]] == [
        ("money.py", "money.rate"), ("other.py", "other.total"), ("other.py", "other.total")]
    assert {s["certainty"] for s in answer["calledFrom"]} == {"semantic"}
    assert [s["file"] for s in answer["importedBy"]] == ["money.py", "other.py"]
    assert "Python's own, not defined in this repository." in as_text("where", answer)


def test_a_dotted_python_name(tmp_path):
    answer = where(make(tmp_path), "json.load")
    assert answer["symbol"] == "json.load" and [s["name"] for s in answer["calledFrom"]] == ["money.read"]


def test_a_bare_name_several_libraries_share_is_a_list(tmp_path):
    answer = where(make(tmp_path), "load")
    assert answer["symbol"] is None
    assert [(m["symbol"], m["kind"]) for m in answer["matches"]] == [("json.load", "python"), ("tomllib._parser.load", "python")]   # Jedi follows tomllib.load to where it is written


def test_a_name_as_written_finds_where_python_defines_it(tmp_path):
    answer = where(make(tmp_path), "tomllib.load")
    assert answer["symbol"] == "tomllib._parser.load" and [s["name"] for s in answer["calledFrom"]] == ["money.read_toml"]


def test_a_name_nobody_uses_is_still_nothing(tmp_path):
    answer = where(make(tmp_path), "Fraction")
    assert answer["symbol"] is None and answer["matches"] == []
    json.dumps(answer)


def test_the_projects_own_name_wins_over_a_python_one(tmp_path):
    assert where(make(tmp_path), "own_load")["symbol"] == "money.own_load"
