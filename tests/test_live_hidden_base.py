"""A live certification equals a full one when a class's bases are not all known (found by the incremental fuzzer).

Expected, written before the fix: a class with a base the index cannot read (`hidden`) keeps the part of its method
resolution order the walk can read (`Overrides._hidden_binder` relies on it), and only an `opaque` class (a base bound
to one of several classes) has none. `store._overrides` handed `Overrides` `opaque | hidden`, so since mro() began to
answer None for an opaque class a full certification gave a hidden class no order while the live tables, which hand
`opaque` alone, did: a call through `self` in such a class was certified `semantic` live and `unknown` ("overridable")
by a full certification of the same index. The comparison is `differential.Driver`'s: the edges and counts of a copy certified in full, after every event."""
from differential_helper import Driver

BASE = "class A:\n    pass\nclass B(A):\n    pass\n"
CLASS_K = """from main import B as _B
class K(_B):
    def probe(self):
        return self.more()
    def more(self):
        return 1
"""


def _driver(tmp_path, text):
    root = tmp_path / "ws"
    root.mkdir()
    (root / "main.py").write_text(text)
    driver = Driver(root, tmp_path / "index.sqlite")
    driver.index()
    return driver


def test_a_class_made_hidden_by_a_star_import_is_certified_as_a_full_run_does(tmp_path):
    driver = _driver(tmp_path, BASE)
    try:
        driver.save({"main.py": BASE + CLASS_K + "from main import *\n"})
        assert driver.mismatches == []
    finally:
        driver.close_all()


def test_a_class_made_hidden_and_then_readable_again_follows_a_full_run_at_each_save(tmp_path):
    driver = _driver(tmp_path, BASE)
    try:
        hidden = BASE + CLASS_K.replace("class K(_B)", "class K(_B().make())")
        driver.save({"main.py": hidden})
        driver.save({"main.py": BASE + CLASS_K})
        driver.save({"main.py": hidden})
        assert driver.mismatches == []
    finally:
        driver.close_all()
