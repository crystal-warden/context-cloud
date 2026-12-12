"""Calls Jedi names by a wrapper or a stub, mapped to what runs (contextcloud/unwrap.py).

The case under `tests/unwrap_case/` checks wrapper and stub unwrapping: a model with no manager declared by it or a base is certain, a declared manager in it, a base or an
assignment from outside is likely, a queryset held in a name or a related manager stays unknown, `Cls.method()` of a
classmethod is the function, and `path(...)` is `_path`. The Django here is a hand-written stand-in with Django's module
and class names (what Jedi's plugin keys on), installed under a site-packages folder.
"""
import json
import shutil
import sqlite3
from pathlib import Path

import pytest

from contextcloud.indexer import Indexer
from contextcloud.store import Store

from fakeenv import install

CASE = Path(__file__).resolve().parent / "unwrap_case"

DJANGO = {
    "django/__init__.py": "",
    "django/db/__init__.py": "",
    "django/db/models/__init__.py": (
        "from django.db.models.base import Model\nfrom django.db.models.manager import BaseManager, Manager\n"
        "from django.db.models.query import QuerySet\nfrom django.db.models.fields import CharField\n"
        "from django.db.models.fields.related import ForeignKey, ManyToManyField\n"
        "from django.db.models.expressions import Value\n"),
    "django/db/models/base.py": "class Model:\n    pass\n",
    "django/db/models/expressions.py": "class Value:\n    def __init__(self, value):\n        self.value = value\n",
    "django/db/models/fields/__init__.py": "class Field:\n    def __init__(self, *a, **k):\n        pass\n\n\n"
                                           "class CharField(Field):\n    pass\n",
    "django/db/models/fields/related.py": "from django.db.models.fields import Field\n\n\nclass ForeignKey(Field):\n    pass\n\n\n"
                                          "class ManyToManyField(Field):\n    pass\n",
    "django/db/models/query.py": (
        "class QuerySet:\n    def filter(self, *a, **k):\n        return self\n    def exclude(self, *a, **k):\n        return self\n"
        "    def annotate(self, *a, **k):\n        return self\n    def all(self):\n        return self\n"
        "    def count(self):\n        return 0\n    def first(self):\n        return None\n"
        "    def get(self, *a, **k):\n        return None\n    def create(self, **k):\n        return None\n"
        "    @classmethod\n    def as_manager(cls):\n        return None\n"),
    "django/db/models/manager.py": (
        "class BaseManager:\n    def all(self):\n        return self\n    def get_queryset(self):\n        return None\n"
        "    @classmethod\n    def from_queryset(cls, queryset_class):\n        return cls\n\n\nclass Manager(BaseManager):\n    pass\n"),
    "django/urls/__init__.py": "from django.urls.conf import include, path, re_path\n",
    "django/urls/conf.py": (
        "from functools import partial\n\n\ndef include(arg, namespace=None):\n    return arg\n\n\n"
        "def _path(route, view, kwargs=None, name=None, Pattern=None):\n    return route\n\n\n"
        "path = partial(_path, Pattern=object)\nre_path = partial(_path, Pattern=str)\n"),
    "django/http/__init__.py": "class HttpResponse:\n    def __init__(self, content=''):\n        self.content = content\n",
    "django/utils/__init__.py": "",
    "django/utils/decorators.py": "class classonlymethod(classmethod):\n    pass\n",
    "django/views/__init__.py": "",
    "django/views/generic/__init__.py": "from django.views.generic.base import View\n",
    "django/views/generic/base.py": (
        "from django.utils.decorators import classonlymethod\n\n\nclass View:\n    @classonlymethod\n"
        "    def as_view(cls, **initkwargs):\n        return cls\n"),
}


@pytest.fixture(scope="module")
def rows(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("unwrap")
    site = tmp / "site-packages"
    install(site, "Django", "6.1.3", DJANGO)
    root = tmp / "ws"
    shutil.copytree(CASE, root)
    store = Store(tmp / "index.sqlite")
    Indexer(root, store, sys_path=(str(site),)).index_all()
    store.db.commit()
    found = {}
    for file, line, name, resolution, target, note, candidates, dist in store.db.execute(
            "SELECT file, line, name, resolution, target, note, candidates, dist FROM edges WHERE tier = 'saved' AND kind = 'calls'"):
        found.setdefault((file, line, name.replace("\n", "").replace(" ", "")), []).append(
            (resolution, target, note, json.loads(candidates), dist))
    yield store, found
    store.close()


def one(found, file, line, name):
    entries = found[(file, line, name.replace(" ", ""))]
    assert len(entries) == 1, entries
    return entries[0]


QS, MGR = "django.db.models.query.QuerySet", "django.db.models.manager.BaseManager"


def line_of(text):
    for number, line in enumerate((CASE / "shop" / "views.py").read_text().splitlines(), 1):
        if text in line:
            return number
    raise AssertionError(text)


@pytest.mark.parametrize("text, name, target", [
    ('Plain.objects.create(name="a")', "Plain.objects.create", f"{QS}.create"),
    ('Plain.objects.filter(name="a").annotate', 'Plain.objects.filter(name="a").annotate', f"{QS}.annotate"),
    ('Plain.objects.filter(name="a").annotate', "Plain.objects.filter", f"{QS}.filter"),
    ("Plain.objects.all()", "Plain.objects.all", f"{MGR}.all"),
    ('Plain.objects.filter(name="a").all().first()', 'Plain.objects.filter(name="a").all', f"{QS}.all"),
    ("Child.objects.create", "Child.objects.create", f"{QS}.create"),
    ("Sub.objects.create", "Sub.objects.create", f"{QS}.create"),
    ("Tagged.objects.create", "Tagged.objects.create", f"{QS}.create"),
])
def test_a_model_with_no_manager_makes_the_querysets_method_certain(rows, text, name, target):
    _store, found = rows
    resolution, got, note, candidates, dist = one(found, "shop/views.py", line_of(text), name)
    assert (resolution, got, dist) == ("semantic", target, "Django"), note
    assert note.startswith("unwrapped:") and "default Manager" in note


@pytest.mark.parametrize("text, name, target", [
    ('Custom.objects.filter(name="a").count()', "Custom.objects.filter", f"{QS}.filter"),
    ("Inherits.objects.create", "Inherits.objects.create", f"{QS}.create"),
    ("Declared.objects.create", "Declared.objects.create", f"{QS}.create"),
])
def test_a_declared_manager_that_overrides_nothing_called_makes_the_querysets_method_certain(rows, text, name, target):
    _store, found = rows
    resolution, got, note, candidates, dist = one(found, "shop/views.py", line_of(text), name)
    assert (resolution, got, dist) == ("semantic", target, "Django"), note
    assert note.startswith("unwrapped:") and "overrides neither get_queryset" in note


@pytest.mark.parametrize("text, name", [
    ("FromQS.objects.create", "FromQS.objects.create"),
    ("Hidden.objects.create", "Hidden.objects.create"),
    ("Patched.objects.filter", "Patched.objects.filter"),
])
def test_an_as_manager_a_get_queryset_override_or_a_write_from_outside_keeps_it_likely(rows, text, name):
    _store, found = rows
    resolution, got, note, candidates, _dist = one(found, "shop/views.py", line_of(text), name)
    method = name.rsplit(".", 1)[1]
    assert (resolution, got) == ("heuristic", None), (note, candidates)
    assert candidates == [f"{QS}.{method}"]
    assert note.startswith("unwrapped:") and "not proved" in note


def test_a_queryset_in_a_name_and_a_related_manager_stay_unknown_with_the_candidate_offered(rows):
    _store, found = rows
    for text, name, offered in (('qs.exclude(name="b")', "qs.exclude", f"{QS}.exclude"),
                                ("t.tags.count", "t.tags.count", f"{QS}.count")):
        resolution, target, note, candidates, _dist = one(found, "shop/views.py", line_of(text), name)
        assert (resolution, target, candidates) == ("unknown", None, [offered]), (name, note)
        assert note.startswith("synthetic: raw django.db.models.query._BaseQuerySet.")
    # Jedi gives no answer for a reverse accessor: nothing to map, and nothing is certified
    assert one(found, "shop/views.py", line_of("plain.tagged_set.filter"), "plain.tagged_set.filter")[:2] == ("unknown", None)


def test_the_include_stub_is_the_functions_own_name(rows):
    _store, found = rows
    include = next(v for k, v in found.items() if k[0] == "shop/urls.py" and k[2] == "include")
    assert [e[:2] + e[4:] for e in include] == [("semantic", "django.urls.conf.include", "Django")]


def test_a_call_through_a_partial_of_the_package_targets_the_function(rows):
    _store, found = rows
    paths = [v[0] for k, v in found.items() if k[0] == "shop/urls.py" and k[2] in ("path", "re_path")]
    assert len(paths) == 5
    assert {(r, t, d) for r, t, _n, _c, d in paths} == {("semantic", "django.urls.conf._path", "Django")}


def test_a_workspace_partial_bound_once_targets_its_function_and_one_bound_twice_does_not(rows):
    _store, found = rows
    for name, target in (("double", "shop.partials.scale"), ("triple", "shop.partials.scale")):
        entries = [v[0] for k, v in found.items() if k[0] == "shop/partials.py" and k[2] == name]
        assert entries and entries[0][:2] == ("semantic", target), (name, entries)
    twice = [v[0] for k, v in found.items() if k[0] == "shop/partials.py" and k[2] == "twice"]
    assert twice and twice[0][0] != "semantic"


def test_a_classmethod_through_its_class_is_the_function_and_a_package_one_is_read_from_source(rows):
    _store, found = rows
    assert one(found, "shop/views.py", line_of("Cfg.make(1)"), "Cfg.make")[:2] == ("semantic", "shop.views.Cfg.make")
    assert one(found, "shop/views.py", line_of("CfgChild.make(1)"), "CfgChild.make")[:2] == ("semantic",
                                                                                              "shop.views.CfgChild.make")
    resolution, target, note, _c, dist = one(found, "shop/views.py", line_of("Page.as_view()"), "Page.as_view")
    assert (resolution, target, dist) == ("semantic", "django.views.generic.base.View.as_view", "Django")
    urls = [v[0] for k, v in found.items() if k[0] == "shop/urls.py" and k[2] == "views.Page.as_view"]
    assert urls[0][:2] == ("semantic", "django.views.generic.base.View.as_view")


def test_a_classmethod_a_test_patches_by_the_modules_path_or_the_class_stays_unknown(rows):
    _store, found = rows
    for name in ("Cfg.shifted", "Cfg.moved"):
        resolution, target, note, _c, _d = one(found, "shop/views.py", line_of(f"{name}("), name)
        assert (resolution, target) == ("unknown", None), (name, note)
        assert note.startswith("descriptor:")


def test_a_class_a_test_replaces_by_name_in_the_calling_module_is_not_followed(rows):
    """`mock.patch("shop.replaced.Page")` and `mock.patch("shop.replaced.Plain")` replace the names `patched_names` reads."""
    _store, found = rows
    resolution, target, note, _c, _d = one(found, "shop/replaced.py", 6, "Page.as_view")
    assert (resolution, target) == ("unknown", None) and note.startswith("descriptor:")
    resolution, target, note, candidates, _d = one(found, "shop/replaced.py", 6, "Plain.objects.create")
    assert (resolution, target) == ("heuristic", None) and candidates == [f"{QS}.create"]


def test_certifying_again_changes_nothing(rows):
    store, found = rows
    before = store.db.execute("SELECT rowid, target, resolution, note, candidates, outside, dist FROM edges"
                              " ORDER BY rowid").fetchall()
    from contextcloud.store import certify_full
    certify_full(store.db, "saved")
    assert store.db.execute("SELECT rowid, target, resolution, note, candidates, outside, dist FROM edges"
                            " ORDER BY rowid").fetchall() == before


PARTIAL_FLOW = '''from functools import partial


def inc(n):
    return n + 1


def other(n):
    return n


def apply(fn, value):
    return fn(value)


bound = partial(apply, inc)


def run():
    return bound(other)
'''


def test_value_flow_does_not_bind_the_arguments_of_a_call_through_a_partial_to_the_functions_first_parameters(tmp_path):
    """`bound(other)` is `apply(inc, other)`: the partial binds `fn`. The call graph now targets `apply` for `bound(...)`;
    value flow must not read `other` as `apply`'s first parameter, which would make `fn(value)` certainly `other`."""
    from contextcloud import valueflow
    root = tmp_path / "repo"
    root.mkdir()
    (root / "app.py").write_text(PARTIAL_FLOW)
    store = Store(tmp_path / "index.sqlite")
    Indexer(root, store).index_all()
    store.db.commit()
    call = store.db.execute("SELECT target, resolution FROM edges WHERE tier = 'saved' AND kind = 'calls' AND file = 'app.py'"
                            " AND name = 'bound'").fetchone()
    assert call == ("app.apply", "semantic")
    site = valueflow.ValueFlow(store.db).site("app.py", 13, None)
    assert site is not None and site["certainty"] != "certain", site
    assert "app.other" not in {t["target"] for t in site["targets"] if t.get("certainty") == "certain"}


def test_a_save_that_adds_or_removes_a_manager_moves_the_calls_of_other_files(tmp_path):
    """The proof reads the model's file, the call is in another: a save of models.py alone must move views.py's rows,
    and the rows after the saves are the ones a fresh index of the final text gives (incremental equals full)."""
    site = tmp_path / "site-packages"
    install(site, "Django", "6.1.3", DJANGO)
    root = tmp_path / "ws"
    shutil.copytree(CASE, root)
    store = Store(tmp_path / "index.sqlite")
    indexer = Indexer(root, store, sys_path=(str(site),))
    indexer.index_all()
    store.db.commit()

    def plain_create():
        return store.db.execute("SELECT resolution, target FROM edges WHERE tier = 'saved' AND kind = 'calls' AND file = "
                                "'shop/views.py' AND name = 'Plain.objects.create'").fetchone()

    assert plain_create() == ("semantic", f"{QS}.create")
    models = root / "shop" / "models.py"
    original = models.read_text()
    models.write_text(original.replace("class Plain(models.Model):\n", "class Plain(models.Model):\n    objects = models.Manager()\n"))
    indexer.sync_saved(["shop/models.py"])
    assert plain_create() == ("heuristic", None)
    models.write_text(original)
    indexer.sync_saved(["shop/models.py"])
    assert plain_create() == ("semantic", f"{QS}.create")
    fresh = Store(tmp_path / "fresh.sqlite")
    Indexer(root, fresh, sys_path=(str(site),)).index_all()
    fresh.db.commit()
    columns = "file, line, col, name, target, resolution, candidates, note, outside, dist, dist_version, target_module"
    query = f"SELECT {columns} FROM edges WHERE tier = 'saved' AND kind = 'calls' ORDER BY file, line, col, name"
    assert store.db.execute(query).fetchall() == fresh.db.execute(query).fetchall()
