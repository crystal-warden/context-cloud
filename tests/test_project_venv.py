"""A virtual environment inside the project (`.venv`, the default of uv and `python -m venv`) is the environment's
installed packages, not workspace code (external.Environment, external.in_package_folder, Indexer._in_workspace).
Its package folder stays a site dir, so a rule that needs the installed Django (unwrap `_runtime_known`) still holds,
while an editable install's `src/` under the root remains workspace code."""
import sqlite3
import sys
from pathlib import Path

import pytest

from contextcloud.external import Environment
from contextcloud.indexer import Indexer
from contextcloud.store import Store

from fakeenv import install
from test_unwrap import DJANGO

MODELS = "from django.db import models\n\n\nclass Topic(models.Model):\n    pass\n\n\ndef run():\n    return Topic.objects.get(pk=1)\n"
VERSION = f"{sys.version_info.major}.{sys.version_info.minor}"


@pytest.fixture(autouse=True)
def temp_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))


def _project(tmp_path: Path) -> Path:
    root = tmp_path / "learning_log"
    (root / "app").mkdir(parents=True)
    (root / "app" / "__init__.py").write_text("")
    (root / "app" / "models.py").write_text(MODELS)
    return root


def _get_call(tmp_path: Path, root: Path, site: Path):
    store = Store(tmp_path / "index.sqlite")
    Indexer(root, store, sys_path=(str(site),)).index_all()
    store.db.commit()
    described = store.db.execute("SELECT value FROM meta WHERE key = 'environment'").fetchone()
    store.close()
    db = sqlite3.connect(str(tmp_path / "index.sqlite"))
    row = db.execute("SELECT resolution, target, outside FROM edges WHERE kind = 'calls' AND file = 'app/models.py'"
                     " AND name LIKE 'Topic.objects.get'").fetchone()
    return row, described


def test_the_environment_keeps_a_venv_package_folder_under_the_root_and_drops_workspace_folders(tmp_path):
    root = _project(tmp_path)
    venv_site = root / ".venv" / "lib" / f"python{VERSION}" / "site-packages"
    venv_site.mkdir(parents=True)
    source = root / "src"
    source.mkdir()
    elsewhere = tmp_path / "other-site-packages"
    elsewhere.mkdir()
    env = Environment([str(venv_site), str(source), str(root), str(tmp_path), str(elsewhere)], [], VERSION, root)
    assert env.site_dirs == [str(venv_site.resolve()), str(elsewhere.resolve())]


def test_a_module_in_the_project_venv_is_an_installed_package_not_workspace_code(tmp_path):
    root = _project(tmp_path)
    venv_site = root / ".venv" / "lib" / f"python{VERSION}" / "site-packages"
    install(venv_site, "Django", "6.1.3", DJANGO)
    env = Environment([str(venv_site)], [], VERSION, root)
    path = venv_site / "django" / "db" / "models" / "query.py"
    assert env.place(str(path), "django.db.models.query.QuerySet.get")[:3] == ("package", "Django", "6.1.3")
    assert env.place(str(root / "app" / "models.py"), "app.models.Topic") is None


def test_the_workspace_index_skips_the_project_venv(tmp_path):
    root = _project(tmp_path)
    venv_site = root / ".venv" / "lib" / f"python{VERSION}" / "site-packages"
    install(venv_site, "Django", "6.1.3", DJANGO)
    store = Store(tmp_path / "index.sqlite")
    Indexer(root, store, sys_path=(str(venv_site),)).index_all()
    store.db.commit()
    files = {row[0] for row in store.db.execute("SELECT DISTINCT file FROM files")}
    assert files == {"app/__init__.py", "app/models.py"}, files


def test_a_manager_call_resolves_the_same_with_the_venv_inside_the_project_as_outside(tmp_path):
    outside_root = _project(tmp_path / "outside")
    outside_site = tmp_path / "outside" / "venv-site" / "site-packages"
    install(outside_site, "Django", "6.1.3", DJANGO)
    outside, _ = _get_call(tmp_path / "outside", outside_root, outside_site)

    inside_root = _project(tmp_path / "inside")
    inside_site = inside_root / ".venv" / "lib" / f"python{VERSION}" / "site-packages"
    install(inside_site, "Django", "6.1.3", DJANGO)
    inside, described = _get_call(tmp_path / "inside", inside_root, inside_site)

    assert outside == ("semantic", "django.db.models.query.QuerySet.get", "package"), outside
    assert inside == outside, inside
    assert str(inside_site.resolve()) in described[0]
