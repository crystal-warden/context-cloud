"""The synthetic rule (store._Rules.through_synthetic, external.Environment.place): a target defined inside Jedi's own
folder (its Django plugin's bundled stub, whose `_BaseQuerySet` no code defines) is placed `synthetic`, and the call is
unknown with a note that says so and the workspace's `QuerySet.<method>` as its candidate, where before the `shadowed`
rule blamed the workspace's `django` package. Since
contextcloud/unwrap.py a call on a model that declares no manager is certain in `QuerySet.<method>`; one the proof does
not cover (a manager declared) is likely, with the same candidate, and keeps the placement `synthetic`."""
import json
import shutil
import sqlite3
from pathlib import Path

from contextcloud.external import Environment, jedi_package
from contextcloud.indexer import Indexer
from contextcloud.store import Store

REPO = Path(__file__).resolve().parent / "data" / "synthetic_rule" / "django_manager" / "repo"


def test_a_manager_call_on_a_model_with_no_manager_is_certain_in_the_workspaces_queryset(tmp_path):
    root = tmp_path / "ws"
    shutil.copytree(REPO, root)
    store = Store(tmp_path / "index.sqlite")
    Indexer(root, store).index_all()
    store.db.commit()
    store.close()
    db = sqlite3.connect(str(tmp_path / "index.sqlite"))
    rows = {name: (resolution, target, outside, dist) for name, resolution, target, outside, dist in db.execute(
        "SELECT name, resolution, target, outside, dist FROM edges WHERE kind = 'calls' AND file = 'app/models.py'"
        " AND name LIKE 'Event.objects%'")}
    assert len(rows) == 3
    for name, row in rows.items():
        method = name.rsplit(".", 1)[-1]
        assert row == ("semantic", f"django.db.models.query.QuerySet.{method}", None, None), (name, row)


def test_a_model_with_a_manager_keeps_the_synthetic_unknown_and_the_candidate(tmp_path):
    root = tmp_path / "ws"
    shutil.copytree(REPO, root)
    (root / "app" / "models.py").write_text(
        (root / "app" / "models.py").read_text().replace("class Event(models.Model):\n    pass",
                                                         "class Event(models.Model):\n    objects = models.Manager()"))
    store = Store(tmp_path / "index.sqlite")
    Indexer(root, store).index_all()
    store.db.commit()
    store.close()
    db = sqlite3.connect(str(tmp_path / "index.sqlite"))
    rows = {name: (resolution, outside, dist, note, candidates) for name, resolution, outside, dist, note, candidates in db.execute(
        "SELECT name, resolution, outside, dist, note, candidates FROM edges WHERE kind = 'calls' AND file = 'app/models.py'"
        " AND name LIKE 'Event.objects%'")}
    assert len(rows) == 3
    for name, (resolution, outside, dist, note, candidates) in rows.items():
        method = name.rsplit(".", 1)[-1]
        assert resolution == "heuristic" and (outside, dist) == ("synthetic", "jedi"), (name, rows[name])
        assert f"raw django.db.models.query._BaseQuerySet.{method}" in note
        assert json.loads(candidates) == [f"django.db.models.query.QuerySet.{method}"]


def test_a_path_in_jedis_folder_is_synthetic_but_its_typeshed_is_not(tmp_path):
    own = jedi_package()
    assert own is not None
    env = Environment([], [], "3.12")
    stub = own / "third_party" / "django-stubs" / "django-stubs" / "db" / "models" / "query.pyi"
    assert env.place(str(stub), "django.db.models.query._BaseQuerySet.create")[:2] == ("synthetic", "jedi")
    typeshed = own / "third_party" / "typeshed" / "stdlib" / "3" / "queue.pyi"
    assert env.place(str(typeshed), "queue.Queue.get")[0] != "synthetic"
