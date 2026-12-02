"""D3 O2, version-pinned external facts: every edge into a package records the version and a hash of the package's sources
it was read against. When either changes in the environment, those edges are unknown (stale) until the files that reach
the package are read again, which the next sync does through the `reaches` table and the edges themselves.

Expected facts, written before the code: after fakepkg is upgraded from 1.0 to 2.0, `get(url)` in app.py and the call in
`deep.py` (which reaches fakepkg only through `app.make`) are unknown with a `stale:` note naming both versions, and no
file has been read again; after the next sync both are semantic again, in fakepkg 2.0, and the files read again are
exactly app.py and deep.py (alone.py does not reach the package). A change of the package's sources under the same
version flips the edges in the same way.
"""
import sqlite3

from contextcloud.indexer import Indexer
from contextcloud.journeyman import index, where
from contextcloud.store import Store

from fakeenv import install

V1 = {"fakepkg/__init__.py": "", "fakepkg/api.py": "class Thing:\n    def size(self) -> int:\n        return 1\n\n\n"
      "def get(url: str) -> Thing:\n    return Thing()\n"}
V2 = {"fakepkg/__init__.py": "", "fakepkg/api.py": "class Thing:\n    def size(self) -> int:\n        return 2\n\n\n"
      "def get(url: str, retries: int = 0) -> Thing:\n    return Thing()\n"}
APP = "from fakepkg.api import get\n\n\ndef make():\n    return get('x')\n"
DEEP = "import app\n\n\ndef use():\n    return app.make().size()\n"
ALONE = "def lonely():\n    return 1\n"


def setup(tmp_path):
    site = tmp_path / "site-packages"
    install(site, "fakepkg", "1.0", V1, typed=True)
    root = tmp_path / "ws"
    root.mkdir()
    for name, text in (("app.py", APP), ("deep.py", DEEP), ("alone.py", ALONE)):
        (root / name).write_text(text)
    store = Store(tmp_path / "index.sqlite")
    indexer = Indexer(root, store, sys_path=(str(site),))
    indexer.index_all()
    return root, site, store, indexer


def call(store, file, line):
    return store.db.execute("SELECT target, resolution, note, dist_version FROM edges WHERE tier = 'saved' "
                            "AND kind = 'calls' AND file = ? AND line = ?", (file, line)).fetchone()


def test_an_upgrade_makes_the_edges_stale_and_a_sync_reads_them_again(tmp_path):
    root, site, store, indexer = setup(tmp_path)
    assert call(store, "app.py", 5) == ("fakepkg.api.get", "semantic", None, "1.0")
    assert call(store, "deep.py", 5) == ("fakepkg.api.Thing.size", "semantic", None, "1.0")
    assert "fakepkg" in {r[0] for r in store.db.execute("SELECT module FROM reaches WHERE file = 'deep.py'")}

    install(site, "fakepkg", "2.0", V2, typed=True)
    checked = indexer.check_environment()
    assert checked["changed"] == ["fakepkg"]
    for file in ("app.py", "deep.py"):
        target, resolution, note, version = call(store, file, 5)
        assert (target, resolution, version) == (None, "unknown", "1.0")
        assert note == ("stale: read against fakepkg 1.0; the environment now has fakepkg 2.0, so this is not known "
                        "until the files that use it are read again")

    result = indexer.sync_saved([])
    assert result["environment"]["changed"] == ["fakepkg"]
    assert sorted(result["reindexed_dependents"]) == ["app.py", "deep.py"]
    assert call(store, "app.py", 5) == ("fakepkg.api.get", "semantic", None, "2.0")
    assert call(store, "deep.py", 5) == ("fakepkg.api.Thing.size", "semantic", None, "2.0")


def test_the_same_version_with_changed_sources_is_stale_too(tmp_path):
    root, site, store, indexer = setup(tmp_path)
    install(site, "fakepkg", "1.0", V2, typed=True)            # edited in place, the version unchanged
    assert indexer.check_environment()["changed"] == ["fakepkg"]
    _t, resolution, note, _v = call(store, "app.py", 5)
    assert resolution == "unknown" and note.startswith("stale: read against fakepkg 1.0 (sources ")
    indexer.sync_saved([])
    assert call(store, "app.py", 5)[:2] == ("fakepkg.api.get", "semantic")


def test_an_unchanged_environment_reads_nothing_again(tmp_path):
    root, site, store, indexer = setup(tmp_path)
    result = indexer.sync_saved([])
    assert result["environment"]["changed"] == [] and result["reindexed_dependents"] == []


def test_a_package_installed_after_the_index_resolves_on_the_next_sync(tmp_path):
    site = tmp_path / "site-packages"
    site.mkdir()
    root = tmp_path / "ws"
    root.mkdir()
    (root / "app.py").write_text(APP)
    (root / "alone.py").write_text(ALONE)
    store = Store(tmp_path / "index.sqlite")
    indexer = Indexer(root, store, sys_path=(str(site),))
    indexer.index_all()
    assert call(store, "app.py", 5)[1] == "unknown"
    install(site, "fakepkg", "1.0", V1, typed=True)
    result = indexer.sync_saved([])
    assert result["reindexed_dependents"] == ["app.py"]
    assert call(store, "app.py", 5) == ("fakepkg.api.get", "semantic", None, "1.0")


def test_journeyman_notices_an_upgrade_although_no_file_changed(tmp_path):
    site = tmp_path / "site-packages"
    install(site, "fakepkg", "1.0", V1, typed=True)
    root = tmp_path / "ws"
    root.mkdir()
    (root / "app.py").write_text(APP)
    assert index(root, sys_path=(str(site),))["changed"] == 1
    assert index(root, sys_path=(str(site),))["changed"] == 0
    install(site, "fakepkg", "2.0", V2, typed=True)
    answer = index(root, sys_path=(str(site),))
    assert answer["environment"] == ["fakepkg"]
    calls = where(root, "app.make")["callsInstalled"]
    assert [(c["name"], c["outside"]["version"]) for c in calls] == [("fakepkg.api.get", "2.0")]
    db = sqlite3.connect(root / ".journeyman" / "codemap.sqlite")
    assert db.execute("SELECT count(*) FROM edges WHERE note LIKE 'stale:%'").fetchone()[0] == 0
