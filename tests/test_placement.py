"""Where an edge into code outside the workspace is placed (`external.Environment.place`), in two cases:

- the folders a definition is placed by are the environment's own, never the caller's `PYTHONPATH`: `discover` asks the
  interpreter in isolation (`-I`), so a folder the indexing process happened to have on its path (such as a test
  harness's code tree) is not a site dir of the project's environment;
- a definition under several of those folders is placed by the most specific one: with an ancestor of the venv on the
  path (`/work` above `/work/.venv/lib/python3.12/site-packages`), a call into an installed package is still `package`,
  not `outside` named after the venv folder.
"""
import os
import sqlite3
import sys
from pathlib import Path

from contextcloud import external
from contextcloud.indexer import Indexer
from contextcloud.store import Store

from fakeenv import install

PACKAGE = {"fakepkg/__init__.py": "def get(url):\n    return url\n"}
APP = "from fakepkg import get\n\n\ndef main():\n    return get('x')\n"


def test_the_callers_pythonpath_is_not_a_site_dir_of_the_environment(tmp_path, monkeypatch):
    leaked = tmp_path / "leaked"
    leaked.mkdir()
    monkeypatch.setenv("PYTHONPATH", str(leaked))
    described = external.discover(tmp_path / "ws", sys.executable, ())
    resolved = {str(Path(d).resolve()) for d in described["site_dirs"]}
    assert str(leaked.resolve()) not in resolved
    assert str(Path.cwd().resolve()) not in resolved
    # the environment's own site-packages are still there
    assert any(d.endswith("site-packages") for d in described["site_dirs"])
    assert described["stdlib_dirs"]


def test_an_ancestor_of_the_venv_on_the_path_does_not_hide_the_package(tmp_path):
    work = tmp_path / "work"
    site = work / ".venv" / "lib" / "python3.12" / "site-packages"
    install(site, "fakepkg", "1.0", PACKAGE)
    env = external.Environment(site_dirs=[str(work), str(site)], stdlib_dirs=[], python_version="3.12.0")
    placed = env.place(str(site / "fakepkg" / "__init__.py"), "fakepkg.get")
    assert placed is not None
    assert placed[0] == "package" and placed[1] == "fakepkg" and placed[2] == "1.0"
    # the same with the folders the other way round
    env = external.Environment(site_dirs=[str(site), str(work)], stdlib_dirs=[], python_version="3.12.0")
    assert env.place(str(site / "fakepkg" / "__init__.py"), "fakepkg.get")[:2] == ("package", "fakepkg")


def test_an_indexed_call_into_the_package_is_placed_package_with_the_ancestor_on_the_path(tmp_path):
    work = tmp_path / "work"
    site = work / ".venv" / "lib" / "python3.12" / "site-packages"
    install(site, "fakepkg", "1.0", PACKAGE)
    root = tmp_path / "ws"
    root.mkdir()
    (root / "app.py").write_text(APP)
    store = Store(tmp_path / "index.sqlite")
    Indexer(root, store, sys_path=(str(work), str(site))).index_all()
    store.db.commit()
    store.close()
    db = sqlite3.connect(str(tmp_path / "index.sqlite"))
    row = db.execute("SELECT target, resolution, outside, dist FROM edges WHERE kind = 'calls' AND line = 5").fetchone()
    assert row == ("fakepkg.get", "semantic", "package", "fakepkg")
