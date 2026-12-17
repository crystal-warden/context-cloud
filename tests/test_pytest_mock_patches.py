"""The calls of pytest-mock that swap an attribute of an object are patches, as the calls of `unittest.mock` are.

`mocker.patch.object(Class, "m")`, `mocker.patch("pkg.mod.f")` and `mocker.patch.multiple(Class, m=...)` read the way
`mock.patch` does. `mocker.spy(Class, "m")` replaces `m` with a wrapper that calls the real method, and
`mocker.patch.context_manager(Class, "m")` is `patch.object` without the warning, so both write the attribute `m` of the
class, and a call of `m` that Jedi answered is not certain (the function that runs is the wrapper or a mock).
"""
import sqlite3

import pytest

from contextcloud import astsyntax
from contextcloud.indexer import Indexer
from contextcloud.store import Store
from contextcloud.syntax import Parser

MODEL = "class Patched:\n    def spied(self):\n        return 1\n\n    def managed(self):\n        return 2\n\n    def free(self):\n        return 3\n"
READERS = [lambda text: Parser().analyze(text, "m"), lambda text: astsyntax.analyze(text, "m")]


@pytest.mark.parametrize("analyze", READERS)
@pytest.mark.parametrize("call, attribute", [
    ('mocker.spy(Patched, "spied")', "spied"),
    ('mocker.patch.context_manager(Patched, "managed")', "managed"),
    ('mocker.patch.object(Patched, "free")', "free"),
])
def test_both_readers_record_the_attribute_a_mocker_call_replaces(analyze, call, attribute):
    text = f"def test_it(mocker):\n    {call}\n"
    writes = [w for w in analyze(text).writes if w.attribute == attribute]
    assert len(writes) == 1, [(w.attribute, w.binding_target) for w in analyze(text).writes]


@pytest.mark.parametrize("analyze", READERS)
def test_a_spy_with_one_argument_is_no_patch(analyze):
    assert not analyze("def test_it(spy):\n    spy.spy(1)\n").writes


def test_a_call_of_a_spied_or_managed_method_is_not_certain_and_the_others_are(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    (root / "models.py").write_text(MODEL)
    (root / "test_it.py").write_text(
        "from models import Patched\n\n\ndef test_it(mocker):\n    mocker.spy(Patched, 'spied')\n"
        "    mocker.patch.context_manager(Patched, 'managed')\n    Patched().spied()\n    Patched().managed()\n"
        "    Patched().free()\n")
    store = Store(tmp_path / "index.sqlite")
    Indexer(root, store).index_all()
    store.db.row_factory = sqlite3.Row
    answers = {r["name"]: dict(r) for r in store.db.execute(
        "SELECT * FROM edges WHERE tier = 'saved' AND kind = 'calls' AND file = 'test_it.py' AND name LIKE 'Patched().%'")}
    for name in ("Patched().spied", "Patched().managed"):
        assert answers[name]["resolution"] == "unknown" and answers[name]["note"].startswith("patched"), answers[name]
    assert answers["Patched().free"]["resolution"] == "semantic", answers["Patched().free"]
