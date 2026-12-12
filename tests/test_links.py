"""A link resolver finds a call Jedi cannot follow, and the index keeps it as a heuristic call with its reason."""

import pytest

from contextcloud import links
from contextcloud.indexer import Indexer
from contextcloud.store import Store

RESOLVER = "link_helper:follow_lib"
LIB = "def work():\n    return 1\n"
TEST = "import importlib\n\nm = importlib.import_module('lib')\n\n\ndef test_work():\n    m.work()\n"


def workspace(tmp_path, settings="first"):
    for relative, text in {"lib.py": LIB, "tests/__init__.py": "", "tests/test_lib.py": TEST,
                           "tests/settings.py": f"NAME = '{settings}'\n"}.items():
        (tmp_path / relative).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / relative).write_text(text)
    return tmp_path


def link_rows(db):
    return db.execute("SELECT file, line, subject, target, resolution, via, via_binding FROM edges "
                      "WHERE tier = 'saved' AND via = 'link'").fetchall()


@pytest.fixture(autouse=True)
def helper_on_the_path(monkeypatch):
    import sys
    from pathlib import Path
    monkeypatch.syspath_prepend(str(Path(__file__).parent))
    monkeypatch.delenv(links.ENVIRONMENT_NAME, raising=False)
    sys.modules.pop("link_helper", None)


def test_a_resolver_link_is_a_heuristic_call_with_via_link_and_its_reason(tmp_path):
    root = workspace(tmp_path)
    store = Store(root / "index.sqlite")
    Indexer(root, store, workers=0, link_resolvers=[RESOLVER]).index_all()
    rows = link_rows(store.db)
    assert len(rows) == 1
    file, line, subject, target, resolution, via, reason = rows[0]
    assert (file, line, target, resolution, via) == ("tests/test_lib.py", 7, "lib.work", "heuristic", "link")
    assert reason == "the test names lib by string (NAME = 'first')"


def test_no_resolver_is_on_unless_one_is_named(tmp_path):
    root = workspace(tmp_path)
    store = Store(root / "index.sqlite")
    Indexer(root, store, workers=0).index_all()
    assert link_rows(store.db) == []


def test_the_environment_names_the_resolvers(tmp_path, monkeypatch):
    root = workspace(tmp_path)
    monkeypatch.setenv(links.ENVIRONMENT_NAME, f" {RESOLVER} , ")
    assert links.configured_names() == (RESOLVER,)
    store = Store(root / "index.sqlite")
    Indexer(root, store, workers=0).index_all()
    assert len(link_rows(store.db)) == 1


def test_a_file_the_resolver_read_is_a_dependency_of_the_file_it_linked(tmp_path):
    root = workspace(tmp_path)
    store = Store(root / "index.sqlite")
    indexer = Indexer(root, store, workers=0, link_resolvers=[RESOLVER])
    indexer.index_all()
    (root / "tests" / "settings.py").write_text("NAME = 'second'\n")
    indexer.sync_saved(["tests/settings.py"])
    assert [row[-1] for row in link_rows(store.db)] == ["the test names lib by string (NAME = 'second')"]


def test_a_link_replaces_the_unresolved_call_written_the_same_way(tmp_path):
    root = workspace(tmp_path)
    store = Store(root / "index.sqlite")
    Indexer(root, store, workers=0, link_resolvers=[RESOLVER]).index_all()
    rows = store.db.execute("SELECT resolution, via FROM edges WHERE tier = 'saved' AND kind = 'calls' "
                            "AND file = 'tests/test_lib.py' AND line = 7").fetchall()
    assert rows == [("heuristic", "link")]


def test_the_parallel_workers_load_the_same_resolvers(tmp_path):
    root = workspace(tmp_path)
    store = Store(root / "index.sqlite")
    indexer = Indexer(root, store, workers=0, link_resolvers=[RESOLVER])
    assert indexer.link_resolver_names == (RESOLVER,)
    from contextcloud import resolvepool
    assert len(resolvepool.Config.__args__) == 5       # root, sys_path, environment_path, max_file_bytes, resolver names


@pytest.mark.parametrize("name", ["no_separator", ":function", "module:", ""])
def test_a_malformed_resolver_name_is_refused(name):
    with pytest.raises(ValueError):
        links.load(name)


def test_a_resolver_that_cannot_be_loaded_is_an_error_not_a_silent_skip(tmp_path):
    root = workspace(tmp_path)
    with pytest.raises(ModuleNotFoundError):
        Indexer(root, Store(root / "index.sqlite"), workers=0, link_resolvers=["no_such_module_anywhere:f"]).index_all()
