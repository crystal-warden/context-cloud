"""Value flow solved a second time over an index already solved once gives exactly the first solve's rows.

The second solve reads each file's facts back from the spine's relations (spine.read_facts) instead of the file, so a
fact the relations do not keep is lost there. Every value flow probe and every fixture is indexed (which solves once),
solved again, and every derived row and every value_calls row compared. More repositories (Codex's two programs) are
checked the same way when CONTEXTCLOUD_RESOLVE_REPOS names them, separated by os.pathsep.
"""
from __future__ import annotations

import os
import shutil
import sqlite3
from pathlib import Path

import pytest

from contextcloud import spine, valueflow
from contextcloud.indexer import Indexer
from contextcloud.store import Store

DATA = Path(__file__).resolve().parent / "data"
CASES = sorted(p / "repo" for group in ("value_flow", "witness", "context") for p in (DATA / group).iterdir()
               if (p / "repo").is_dir())
EXTRA = [Path(p) for p in os.environ.get("CONTEXTCLOUD_RESOLVE_REPOS", "").split(os.pathsep) if p]


def _rows(db: sqlite3.Connection) -> dict:
    out = {}
    for table in (*spine.DERIVED_TABLES, "value_calls"):
        out[table] = sorted(map(repr, db.execute(f"SELECT * FROM {table} WHERE tier = 'saved'")))
    return out


def _check(repo: Path, tmp: Path) -> None:
    root = tmp / "repo"
    shutil.copytree(repo, root, ignore=shutil.ignore_patterns("__pycache__", ".git", ".venv*"))
    store = Store(tmp / "index.sqlite")
    try:
        Indexer(root, store).index_all()
        store.db.commit()
        first = _rows(store.db)
        valueflow.solve(store.db, root, "saved")
        store.db.commit()
        second = _rows(store.db)
    finally:
        store.close()
    for table in first:
        assert first[table] == second[table], f"{repo}: {table} differs on the second solve"


@pytest.mark.parametrize("repo", CASES + EXTRA, ids=lambda p: f"{p.parent.name}/{p.name}")
def test_a_second_solve_gives_the_first_solves_rows(repo, tmp_path):
    _check(repo, tmp_path)
