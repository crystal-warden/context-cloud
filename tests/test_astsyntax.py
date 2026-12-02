"""Syntax parso cannot read (`match`, `except*`, `type X = ...`) is read with Python's own parser; a file neither reads is
marked, and no answer about it claims more than it knows."""
import sqlite3
import sys

import pytest

from contextcloud import astsyntax
from contextcloud.diagnose import diagnose, from_python_output
from contextcloud.journeyman import INDEX, index, where
from contextcloud.syntax import Parser

MODERN = '''\
import json
from decimal import Decimal as D


type Money = int


def disposition(category, units):
    match category:
        case "damaged carton" if units >= 10:
            return hold(units)
        case _:
            return "review"


def hold(units):
    return D(units)


def run():
    try:
        disposition("x", 1)
    except* ValueError as group:
        json.dumps(str(group))
'''


def test_parso_cannot_read_it_but_ast_can():
    assert Parser().analyze(MODERN, "m").error_nodes > 0
    syntax = astsyntax.analyze(MODERN, "m")
    assert syntax is not None and syntax.error_nodes == 0
    assert {(d.symbol, d.symbol_kind) for d in syntax.definitions} >= {
        ("m.Money", "variable"), ("m.disposition", "function"), ("m.disposition.category", "parameter"),
        ("m.hold", "function"), ("m.run", "function")}
    callees = {(c.caller, c.callee_text) for c in syntax.calls}
    assert ("m.disposition", "hold") in callees and ("m.run", "disposition") in callees and ("m.run", "json.dumps") in callees
    assert not [c for c in syntax.calls if c.callee_text in ("match", "case")]
    assert {i.local_name for i in syntax.imports} == {"json", "D"}


def test_positions_are_the_names_jedi_resolves_from():
    syntax = astsyntax.analyze("import os\n\n\nclass K(os.PathLike):\n    def go(self):\n        os.getcwd()\n        self.x, y = 1, 2\n", "m")
    assert [(c.line, c.col, c.callee_text) for c in syntax.calls] == [(6, 11, "os.getcwd")]
    assert [(b.cls, b.line, b.col) for b in syntax.bases] == [("m.K", 4, 11)]
    assert [(w.attribute, w.binding_name) for w in syntax.writes] == [("x", "self")]


def test_a_real_syntax_error_is_none():
    assert astsyntax.analyze("def f(:\n    pass\n", "m") is None


def workspace(tmp_path, **files):
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    index(tmp_path)
    return tmp_path


def test_where_on_a_match_file_has_no_match_call(tmp_path):
    ws = workspace(tmp_path, **{"rules.py": MODERN})
    answer = where(ws, "rules.disposition")
    assert answer["symbol"] == "rules.disposition" and "unreadable" not in answer
    calls = [c["name"] for c in answer["calls"]]
    assert "rules.hold" in calls and not [n for n in calls if n.endswith("match")]
    db = sqlite3.connect(ws / INDEX)
    assert db.execute("SELECT count(*) FROM edges WHERE name IN ('match', 'case')").fetchone() == (0,)


@pytest.mark.skipif(sys.version_info < (3, 12), reason="type statements need Python 3.12")
def test_type_statement_is_a_definition(tmp_path):
    ws = workspace(tmp_path, **{"rules.py": MODERN})
    assert where(ws, "rules.Money")["symbol"] == "rules.Money"


def test_a_file_neither_parser_reads_is_noted_in_every_answer(tmp_path):
    ws = workspace(tmp_path, **{"broken.py": "def f(:\n    pass\n\n\ndef g():\n    return 1\n",
                                "user.py": "from broken import g\n\n\ndef h():\n    return g()\n"})
    answer = where(ws, "broken.g")
    assert answer["unreadable"][0]["file"] == "broken.py"
    assert all("could not be read" in s["note"] for s in answer["defined"])
    other = where(ws, "user.h")
    assert "unreadable" not in other     # nothing in this answer comes from the broken file


def test_diagnose_does_not_claim_a_name_missing_from_an_unreadable_file(tmp_path):
    ws = workspace(tmp_path, **{"broken.py": "def f(:\n    pass\n\n\ndef g():\n    return missing\n"})
    text = (f"Traceback (most recent call last):\n  File \"{ws}/broken.py\", line 6, in g\n    return missing\n"
            "NameError: name 'missing' is not defined\n")
    found = diagnose(from_python_output(text, ws), ws, sqlite3.connect(ws / INDEX))
    assert [(f["outcome"], f["claim"]) for f in found] == [("confirmed", "raised_at"), ("unknown", "cause")]
