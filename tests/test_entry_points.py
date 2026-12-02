"""D3 O6, entry points from metadata: a plugin loaded through `importlib.metadata.entry_points(group="<literal>")` and
`ep.load()` is called through an object no code names. The declared targets in the installed distributions'
`entry_points.txt` are offered as heuristic candidates with their reason, never as semantic, even when only one plugin
declares the group: a `pip install` can add another.

Expected facts, written before the code: in `host.py` below, `handler()` (line 7) is heuristic with candidates
`plugin_a.hello.main` and `plugin_b.tools.run`; `plugin.ready()` (line 12) is heuristic with the one candidate
`plugin_a.hello.main.ready`; `only()` (line 18, group `demo.single`) is heuristic with its one candidate; `nothing()`
(line 24, a group nobody declares) and `dynamic()` (line 30, a group that is not a literal) are unknown, each with its
reason. `ep.load()` itself stays semantic: it is `importlib.metadata.EntryPoint.load`.
"""
import json
import sqlite3

from contextcloud.indexer import Indexer
from contextcloud.journeyman import as_text, index, where
from contextcloud.store import Store

from fakeenv import install

HOST = '''from importlib.metadata import entry_points


def run_all():
    for ep in entry_points(group="demo.plugins"):
        handler = ep.load()
        handler()


def first():
    plugin = entry_points(group="demo.plugins", name="hello")["hello"].load()
    plugin.ready()


def single():
    for ep in entry_points(group="demo.single"):
        only = ep.load()
        only()


def none_declared():
    for ep in entry_points(group="demo.absent"):
        nothing = ep.load()
        nothing()


def by_variable(group):
    for ep in entry_points(group=group):
        dynamic = ep.load()
        dynamic()
'''


def plugins(site):
    install(site, "plugin-a", "1.0", {"plugin_a/__init__.py": "", "plugin_a/hello.py": "def main():\n    return 1\n"},
            entry_points={"demo.plugins": {"hello": "plugin_a.hello:main"}, "demo.single": {"one": "plugin_a.hello:main"}})
    install(site, "plugin-b", "2.1", {"plugin_b/__init__.py": "", "plugin_b/tools.py": "def run():\n    return 2\n"},
            entry_points={"demo.plugins": {"tools": "plugin_b.tools:run"}})


def setup(tmp_path):
    site = tmp_path / "site-packages"
    plugins(site)
    root = tmp_path / "ws"
    root.mkdir()
    (root / "host.py").write_text(HOST)
    store = Store(tmp_path / "index.sqlite")
    indexer = Indexer(root, store, sys_path=(str(site),))
    indexer.index_all()
    return root, site, store, indexer


def call(store, line, name=None):
    rows = store.db.execute("SELECT name, target, resolution, candidates, note FROM edges WHERE tier = 'saved' AND kind = 'calls'"
                            " AND file = 'host.py' AND line = ?", (line,)).fetchall()
    rows = [r for r in rows if name is None or r[0] == name]
    assert len(rows) == 1, rows
    name, target, resolution, candidates, note = rows[0]
    return target, resolution, json.loads(candidates), note


def test_declared_plugins_are_candidates_never_certain(tmp_path):
    _root, _site, store, _indexer = setup(tmp_path)
    target, resolution, candidates, note = call(store, 7)
    assert (target, resolution, candidates) == (None, "heuristic", ["plugin_a.hello.main", "plugin_b.tools.run"])
    assert note == ("plugin_a.hello.main declared by plugin plugin-a 1.0 in its package metadata (entry point 'hello' in "
                    "group 'demo.plugins'); plugin_b.tools.run declared by plugin plugin-b 2.1 in its package metadata "
                    "(entry point 'tools' in group 'demo.plugins'); a package installed later can add more, so this is "
                    "likely, not certain")
    assert call(store, 6)[:2] == ("importlib.metadata.EntryPoint.load", "semantic")


def test_a_named_entry_point_and_a_call_through_the_loaded_object(tmp_path):
    _root, _site, store, _indexer = setup(tmp_path)
    target, resolution, candidates, note = call(store, 12)
    assert (target, resolution, candidates) == (None, "heuristic", ["plugin_a.hello.main.ready"])
    assert "declared by plugin plugin-a 1.0" in note


def test_one_declared_plugin_is_still_only_likely(tmp_path):
    _root, _site, store, _indexer = setup(tmp_path)
    assert call(store, 18)[:3] == (None, "heuristic", ["plugin_a.hello.main"])


def test_no_declarer_and_a_group_that_is_not_a_literal_stay_unknown(tmp_path):
    _root, _site, store, _indexer = setup(tmp_path)
    _t, resolution, candidates, note = call(store, 24)
    assert (resolution, candidates) == ("unknown", [])
    assert note == ("no installed package declares an entry point in group 'demo.absent'; what runs here depends on what "
                    "is installed when it runs")
    _t, resolution, _c, note = call(store, 30)
    assert resolution == "unknown"
    assert note == "the entry point group is not written as a literal, so which plugins it loads cannot be read from package metadata"


def test_a_plugin_installed_later_is_read_on_the_next_sync(tmp_path):
    _root, site, store, indexer = setup(tmp_path)
    install(site, "plugin-c", "0.3", {"plugin_c/__init__.py": "", "plugin_c/x.py": "def go():\n    return 3\n"},
            entry_points={"demo.single": {"go": "plugin_c.x:go"}})
    assert indexer.check_environment()["plugins_changed"] is True
    _t, resolution, _c, note = call(store, 18)
    assert resolution == "unknown" and note.startswith("stale: the installed plugins changed")
    result = indexer.sync_saved([])
    assert result["reindexed_dependents"] == ["host.py"]
    assert call(store, 18)[:3] == (None, "heuristic", ["plugin_a.hello.main", "plugin_c.x.go"])


def test_journeyman_shows_the_candidates_and_their_reason(tmp_path):
    site = tmp_path / "site-packages"
    plugins(site)
    root = tmp_path / "ws"
    root.mkdir()
    (root / "host.py").write_text(HOST)
    index(root, sys_path=(str(site),))
    answer = where(root, "host.run_all")
    site_ = next(c for c in answer["calls"] if c["name"] == "handler")
    assert site_["certainty"] == "heuristic" and "declared by plugin plugin-b 2.1 in its package metadata" in site_["note"]
    assert "(likely)" in as_text("where", answer)
