"""Calls through `get_model("app", "Model")` bound to the class the registry holds (contextcloud/getmodel.py).

The workspace is written here, a small oscar-like layout (a library of apps, a project that forks one) over the same
hand-written Django stand-in as test_unwrap.py with `django.apps` added. Every answer is likely, never certain.
"""
import json
from pathlib import Path

import pytest

from contextcloud.indexer import Indexer
from contextcloud.store import Store

from fakeenv import install
from test_unwrap import DJANGO

DJ = dict(DJANGO)
DJ.update({
    "django/apps/__init__.py": "from django.apps.config import AppConfig\nfrom django.apps.registry import apps\n",
    "django/apps/config.py": "class AppConfig:\n    name = None\n",
    "django/apps/registry.py": "class Apps:\n    def get_model(self, app_label, model_name=None):\n        return None\n\n\napps = Apps()\n",
})

LOADING = "from django.apps import apps\n\n\ndef get_model(app_label, model_name):\n    return apps.get_model(app_label, model_name)\n"

LIB = {
    "oscar/__init__.py": "",
    "oscar/core/__init__.py": "",
    "oscar/core/loading.py": LOADING,
    "oscar/catalogue/__init__.py": "",
    "oscar/catalogue/apps.py": ("from django.apps import AppConfig\n\n\nclass CatalogueConfig(AppConfig):\n"
                              "    label = 'catalogue'\n    name = 'oscar.catalogue'\n"),
    "oscar/catalogue/managers.py": ("from django.db import models\n\n\nclass ProductQuerySet(models.QuerySet):\n"
                                  "    def browsable(self):\n        return self.filter()\n"),
    "oscar/catalogue/models.py": ("from django.db import models\nfrom oscar.catalogue.managers import ProductQuerySet\n\n\n"
                                "class Product(models.Model):\n    title = models.CharField()\n"
                                "    objects = ProductQuerySet.as_manager()\n\n    @classmethod\n    def make(cls):\n"
                                "        return cls()\n\n    def label(self):\n        return self.title\n"),
    "oscar/basket/__init__.py": "",
    "oscar/basket/models.py": "from django.db import models\n\n\nclass Basket(models.Model):\n    pass\n",
}

USE = """from oscar.core.loading import get_model
from django.apps import apps

Product = get_model("catalogue", "Product")
Basket = get_model("basket", "basket")
Missing = get_model("nowhere", "Thing")
name = "Product"
Dynamic = get_model("catalogue", name)


def go():
    Product.objects.filter(a=1)
    Product.objects.browsable()
    Product.make()
    Basket.objects.all()
    Missing.objects.all()
    Dynamic.objects.all()
    get_model("catalogue", "Product").objects.count()
    apps.get_model("catalogue", "Product").objects.exclude()

"""


MIGRATION = """from django.apps import apps

def migrate(apps, schema_editor):
    Local = apps.get_model("catalogue", "Product")
    Local.objects.all()
"""


def build(tmp_path, settings, extra=None):
    site = tmp_path / "site-packages"
    install(site, "Django", "6.1.3", DJ)
    root = tmp_path / "ws"
    files = {**LIB, "shop/__init__.py": "", "shop/settings.py": settings, "shop/use.py": USE, "shop/migr.py": MIGRATION, **(extra or {})}
    for path, text in files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    store = Store(tmp_path / "index.sqlite")
    Indexer(root, store, sys_path=(str(site),)).index_all()
    store.db.commit()
    found = {}
    for file, name, resolution, target, note, candidates in store.db.execute(
            "SELECT file, name, resolution, target, note, candidates FROM edges WHERE tier = 'saved' AND kind = 'calls'"):
        if file in ("shop/use.py", "shop/migr.py"):
            found.setdefault(" ".join(name.split()), []).append((resolution, target, note, json.loads(candidates)))
    store.close()
    return found


def only(found, name):
    (row,) = found[name]
    return row


APPS = '''BASE = ["django.contrib.auth", "oscar.basket"]
INSTALLED_APPS = BASE + ["oscar.catalogue.apps.CatalogueConfig"]
'''


def test_literal_list_and_concatenation(tmp_path):
    found = build(tmp_path, APPS)
    resolution, target, note, candidates = only(found, "Product.objects.filter")
    assert resolution == "heuristic" and target is None
    assert "django.db.models.query.QuerySet.filter" in candidates
    assert note.startswith("get_model:") and "oscar.catalogue.models.Product" in note and "shop.settings" in note
    # the app module (no AppConfig) gives the label by its last component, and the registry is case-insensitive
    assert only(found, "Basket.objects.all")[0] == "heuristic"
    # the custom queryset method, found among the workspace's QuerySet subclasses
    assert only(found, "Product.objects.browsable")[3] == ["oscar.catalogue.managers.ProductQuerySet.browsable"]
    # a classmethod of the model
    assert only(found, "Product.make")[3] == ["oscar.catalogue.models.Product.make"]
    # a call written inline
    assert only(found, 'get_model("catalogue", "Product").objects.count')[0] == "heuristic"
    assert only(found, 'apps.get_model("catalogue", "Product").objects.exclude')[0] == "heuristic"


def test_never_certain_and_the_rest_stay_unknown(tmp_path):
    found = build(tmp_path, APPS)
    for rows in found.values():
        for resolution, _t, note, _c in rows:
            if note and note.startswith("get_model:"):
                assert resolution == "heuristic"
    assert only(found, "Missing.objects.all")[0] == "unknown"       # no app with that label
    assert only(found, "Dynamic.objects.all")[0] == "unknown"       # the model name is not a literal
    assert only(found, "Local.objects.all")[0] == "unknown"         # `apps` is a parameter, a historical registry


def test_a_non_literal_installed_apps_leaves_everything_unknown(tmp_path):
    found = build(tmp_path, "import os\nINSTALLED_APPS = [os.environ['APP']]\n")
    assert only(found, "Product.objects.filter")[0] == "unknown"
    found = build(tmp_path / "b", "INSTALLED_APPS = ['oscar.basket']\nif DEBUG:\n    INSTALLED_APPS += ['oscar.catalogue']\n")
    assert only(found, "Product.objects.filter")[0] == "unknown"


FORK = {
    "shop/catalogue/__init__.py": "",
    "shop/catalogue/apps.py": ("from oscar.catalogue import apps\n\n\nclass CatalogueConfig(apps.CatalogueConfig):\n"
                               "    name = 'shop.catalogue'\n"),
    "shop/catalogue/models.py": ("from django.db import models\n\n\nclass Product(models.Model):\n"
                                 "    def label(self):\n        return 'mine'\n    @classmethod\n    def make(cls):\n"
                                 "        return cls()\n\n\nfrom oscar.catalogue.models import *\n"),
}

SWAP = '''INSTALLED_APPS = ["django.contrib.auth", "oscar.basket", "oscar.catalogue.apps.CatalogueConfig"]
at = INSTALLED_APPS.index("oscar.catalogue.apps.CatalogueConfig")
INSTALLED_APPS[at] = "shop.catalogue.apps.CatalogueConfig"
'''


def test_a_fork_swapped_in_wins(tmp_path):
    found = build(tmp_path, SWAP, FORK)
    resolution, _t, note, candidates = only(found, "Product.make")
    assert resolution == "heuristic"
    assert candidates == ["shop.catalogue.models.Product.make"]      # the fork's own Product, not the library's
    assert "shop.catalogue.models.Product" in note
    # the label and its config come from the base class's `label`, the fork only renames
    assert only(found, "Product.objects.filter")[0] == "heuristic"


def test_a_fork_listed_beside_the_original_wins(tmp_path):
    both = ('INSTALLED_APPS = ["oscar.catalogue.apps.CatalogueConfig", "shop.catalogue.apps.CatalogueConfig"]\n')
    found = build(tmp_path, both, FORK)
    assert only(found, "Product.make")[3] == ["shop.catalogue.models.Product.make"]


def test_two_unrelated_apps_with_one_label_stay_unknown(tmp_path):
    other = {"shop/other/__init__.py": "", "shop/other/apps.py": (
        "from django.apps import AppConfig\n\n\nclass Other(AppConfig):\n    name = 'shop.other'\n    label = 'catalogue'\n")}
    both = 'INSTALLED_APPS = ["shop.other.apps.Other", "shop.catalogue.apps.CatalogueConfig"]\n'
    found = build(tmp_path, both, {**FORK, **other})
    assert only(found, "Product.make")[0] == "unknown"


def test_settings_that_disagree_stay_unknown(tmp_path):
    found = build(tmp_path, APPS, {"shop/settings_test.py": SWAP.replace("oscar.basket", "oscar.basket"), **FORK})
    # the two settings modules put different apps under the label `catalogue`
    assert only(found, "Product.make")[0] == "unknown"
