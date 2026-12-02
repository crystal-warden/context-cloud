"""parso's parser cache must not lose a file while Jedi is resolving it.

parso keeps every parsed module in `parso.cache.parser_cache`, and once that holds `_CACHED_SIZE_TRIGGER` modules (600)
the next parse throws away every module not used in the last ten minutes. It dates a module by its file's modification
time, not by when it was parsed, so a file whose time is old (any file `git archive` writes, the standard library, an
installed package) counts as unused the moment it is parsed. Jedi still holds the modules it is resolving, and the
next name it looks up in one that was thrown away fails inside Jedi with `KeyError` from `get_parso_cache_node`. On
PrismPath the count crosses 600 while one file is being resolved, and every site of that file after that point turned
`unknown`, a different file in each order the files were read.

The case here is three modules and an importer, every file dated a year back, with parso's trigger set to one module so
that the first import `app.py` follows crosses it, as the six hundredth module does on PrismPath.
"""
import os
import shutil
import sqlite3
import time
from pathlib import Path

import parso.cache

from contextcloud.indexer import Indexer, _forget_cached_parses
from contextcloud.store import Store

CASE = Path(__file__).parent / "parse_cache_case" / "repo"
A_YEAR_AGO = time.time() - 365 * 24 * 3600


def old_copy(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    shutil.copytree(CASE, root)
    for file in root.glob("*.py"):
        os.utime(file, (A_YEAR_AGO, A_YEAR_AGO))
    return root


def test_crossing_parsos_cache_trigger_mid_file_loses_no_call(tmp_path, monkeypatch):
    root = old_copy(tmp_path)
    _forget_cached_parses()
    monkeypatch.setattr(parso.cache, "_CACHED_SIZE_TRIGGER", 1)
    store = Store(tmp_path / "index.sqlite")
    try:
        Indexer(root, store).index_all()
    finally:
        store.close()
    db = sqlite3.connect(tmp_path / "index.sqlite")
    calls = db.execute("SELECT line, name, raw_resolution, raw_target FROM edges WHERE tier = 'saved' AND file = 'app.py'"
                       " AND kind = 'calls' ORDER BY line, col").fetchall()
    assert calls == [(7, "alpha.one", "semantic", "alpha.one"), (8, "beta.two", "semantic", "beta.two"),
                     (9, "gamma.three", "semantic", "gamma.three"), (10, "alpha.one", "semantic", "alpha.one")]


def test_a_file_the_resolver_fails_on_is_recorded_as_not_read_in_full(tmp_path, monkeypatch):
    """Whatever the cause, a site Jedi raises on is `unknown` and counted: the file is recorded as not read in full, in the
    index, in the sync's answer and in every `where` that touches it, and does not pass for a file of unknown calls."""
    import jedi

    from contextcloud.journeyman import index, where
    root = old_copy(tmp_path)
    real = jedi.Script.infer

    def fails_in_app(self, *args, **kwargs):
        if self.path is not None and self.path.name == "app.py":
            raise KeyError("a parse Jedi lost")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(jedi.Script, "infer", fails_in_app)
    store = Store(tmp_path / "index.sqlite")
    try:
        result = Indexer(root, store).index_all()
    finally:
        store.close()
    assert list(result["resolver_errors"]) == ["app.py"] and result["resolver_errors"]["app.py"] >= 4
    db = sqlite3.connect(tmp_path / "index.sqlite")
    assert dict(db.execute("SELECT file, resolver_errors FROM files WHERE tier = 'saved'")) == {
        "app.py": result["resolver_errors"]["app.py"], "alpha.py": 0, "beta.py": 0, "gamma.py": 0}

    assert index(root)["unreadable"] == ["app.py"]
    answer = where(root, "alpha.one")
    assert [entry["file"] for entry in answer["unreadable"]] == ["app.py"]
    assert answer["unreadable"][0]["resolver_errors"] == result["resolver_errors"]["app.py"]
    assert answer["calledFrom"] and all("the resolver failed on" in site["note"] for site in answer["calledFrom"])
