"""Calls that were certain and ran something else, and the rules that keep them from being certain.

Each case is a small workspace written here, never taken from an application. The causes are a patch written through a
module's import of another module, a method called on what a patched call returns, a patch through a module the program
does not identify, a method called on a value a function returns in several classes, a registering class decorator
declared to return the base class, a manager method that a related accessor's generated subclass defines itself, and a
mixin whose `super()` reaches `object` while a class below it adds bases after it.
"""
import sqlite3

import pytest

from contextcloud.indexer import Indexer
from contextcloud.store import Store

from fakeenv import install
from test_unwrap import DJANGO

WEBCLIENT = {
    "webclient/__init__.py": "from webclient.api import get\n",
    "webclient/api.py": ("class Response:\n    def json(self):\n        return {}\n\n\n"
                         "def get(url):\n    return Response()\n"),
}
SHOP = {
    "shop/__init__.py": "",
    "shop/gateway.py": "def charge(amount):\n    return amount\n\n\ndef refund(amount):\n    return amount\n",
    "shop/checkout.py": ("import webclient\nfrom shop import gateway\n\n\ndef pay(amount):\n"
                         "    gateway.charge(amount)\n    gateway.refund(amount)\n    return webclient.get('u').json()\n"),
    "shop/billing.py": "from shop import gateway\n\n\ndef settle():\n    return gateway.charge(2)\n",
}


def index(tmp_path, files, patch_text=None):
    site = tmp_path / "site-packages"
    install(site, "webclient", "1.0", WEBCLIENT, typed=True)
    install(site, "Django", "6.1.3", DJANGO)
    root = tmp_path / "ws"
    for name, text in {**files, **({"shop/test_it.py": patch_text} if patch_text else {})}.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    store = Store(tmp_path / "index.sqlite")
    Indexer(root, store, sys_path=(str(site),)).index_all()
    store.db.row_factory = sqlite3.Row
    return store


def answer(store, file, name):
    rows = [dict(r) for r in store.db.execute(
        "SELECT * FROM edges WHERE tier = 'saved' AND kind = 'calls' AND file = ? AND name = ?", (file, name))]
    assert len(rows) == 1, rows
    return rows[0]


def certain(row):
    return row["resolution"] == "semantic"


def test_with_no_patch_the_calls_are_certain(tmp_path):
    store = index(tmp_path, SHOP)
    assert certain(answer(store, "shop/billing.py", "gateway.charge"))
    assert certain(answer(store, "shop/checkout.py", "gateway.charge"))
    assert certain(answer(store, "shop/checkout.py", "webclient.get('u').json"))


@pytest.mark.parametrize("target", ["shop.checkout.gateway.charge", "shop.gateway.charge"])
def test_a_patch_through_a_modules_import_reaches_every_importer(tmp_path, target):
    patch = f"from unittest.mock import patch\n\n\n@patch('{target}')\ndef test_pay(mock):\n    pass\n"
    store = index(tmp_path, SHOP, patch)
    for file in ("shop/billing.py", "shop/checkout.py"):
        row = answer(store, file, "gateway.charge")
        assert row["resolution"] == "unknown" and row["note"].startswith("patched: raw shop.gateway.charge"), row["note"]
    assert certain(answer(store, "shop/checkout.py", "gateway.refund"))


def test_a_patch_of_the_name_an_import_bound_changes_only_that_module(tmp_path):
    patch = "from unittest.mock import patch\n\n\n@patch('shop.checkout.gateway')\ndef test_pay(mock):\n    pass\n"
    store = index(tmp_path, SHOP, patch)
    assert answer(store, "shop/checkout.py", "gateway.refund")["resolution"] == "unknown"
    assert certain(answer(store, "shop/billing.py", "gateway.charge"))


def test_a_patch_of_an_installed_packages_function_reaches_the_method_called_on_its_result(tmp_path):
    patch = "from unittest.mock import patch\n\n\n@patch('shop.checkout.webclient.get')\ndef test_pay(mock):\n    pass\n"
    store = index(tmp_path, SHOP, patch)
    assert answer(store, "shop/checkout.py", "webclient.get('u').json")["resolution"] == "unknown"
    assert answer(store, "shop/checkout.py", "webclient.get")["resolution"] == "unknown"


def test_a_patch_through_a_module_the_program_does_not_identify_names_the_attribute(tmp_path):
    patch = ("import importlib\nfrom unittest.mock import patch\n\n\ndef test_pay(name):\n"
             "    mod = importlib.import_module(name)\n    with patch.object(mod, 'refund'):\n        pass\n")
    store = index(tmp_path, SHOP, patch)
    assert answer(store, "shop/checkout.py", "gateway.refund")["resolution"] == "unknown"
    assert certain(answer(store, "shop/checkout.py", "gateway.charge"))


RETURNS = {
    "shop/__init__.py": "",
    "shop/loading.py": ("def get_classes(module, names):\n"
                        "    return [type(name, (), {'cost': lambda self: 0}) for name in names]\n"),
    "shop/methods.py": ("class Plain:\n    def cost(self):\n        return 1\n\n\n"
                        "class Wrapped:\n    def __init__(self, inner):\n        self.inner = inner\n\n"
                        "    def cost(self):\n        return self.inner.cost() * 2\n"),
    "shop/repo.py": ("from shop.loading import get_classes\nfrom shop.methods import Plain\n\n"
                     "(Wrapped, Spare) = get_classes('shop.methods', ['Wrapped', 'Spare'])\n\n\nclass Repository:\n"
                     "    def wrap(self, basket, method):\n"
                     "        charge = method.cost()\n        if charge:\n            return method\n"
                     "        return Wrapped(method)\n\n"
                     "    def keep(self, basket, method):\n        return method\n\n\n"
                     "def run(basket):\n    repo = Repository()\n    raw = Plain()\n    chosen = repo.wrap(basket, raw)\n"
                     "    chosen.cost()\n    same = repo.keep(basket, raw)\n    same.cost()\n"),
}


def test_a_method_called_on_what_a_function_returns_in_several_classes_is_not_certain(tmp_path):
    store = index(tmp_path, RETURNS)
    row = answer(store, "shop/repo.py", "chosen.cost")
    assert row["resolution"] == "unknown" and "Wrapped" in row["note"], (row["resolution"], row["note"])
    # a returned parameter is not shown to be a call of a class, though Jedi fills it from the argument: not certain
    same = answer(store, "shop/repo.py", "same.cost")
    assert same["resolution"] == "unknown" and "parameter" in same["note"] or not certain(same), same


DECORATED = {
    "shop/__init__.py": "",
    "shop/registry.py": ("REGISTRY = {}\n\n\nclass Handler:\n    def run(self):\n        return 1\n\n\n"
                         "def register(cls: type[Handler]) -> type[Handler]:\n    REGISTRY[cls.__name__] = cls()\n"
                         "    return cls\n"),
    "shop/handlers.py": ("from shop.registry import Handler, register\n\n\n@register\nclass Special(Handler):\n"
                         "    def run(self):\n        return 2\n\n\nclass Ordinary(Handler):\n    pass\n"),
    "shop/use.py": ("from shop.handlers import Ordinary, Special\n\n\ndef go():\n    Special()\n    Ordinary()\n"),
}


def test_a_class_a_decorator_is_declared_to_return_as_its_base_is_not_certain_as_the_base(tmp_path):
    store = index(tmp_path, DECORATED)
    assert answer(store, "shop/use.py", "Special")["resolution"] != "semantic" or (
        answer(store, "shop/use.py", "Special")["target"] == "shop.handlers.Special")
    assert answer(store, "shop/use.py", "Ordinary")["resolution"] == "semantic"


MANAGERS = {
    "shop/__init__.py": "",
    "shop/models.py": ("from django.db import models\n\n\nclass StockManager(models.Manager):\n"
                       "    def get_queryset(self):\n        return super().get_queryset()\n\n"
                       "    def cheap(self):\n        return self.get_queryset()\n\n"
                       "    def label(self):\n        return self.describe()\n\n"
                       "    def describe(self):\n        return 'stock'\n"),
}


def test_a_manager_method_a_related_accessors_subclass_defines_is_not_certain_through_self(tmp_path):
    store = index(tmp_path, MANAGERS)
    row = answer(store, "shop/models.py", "self.get_queryset")
    assert row["resolution"] == "unknown" and "related accessor" in row["note"], row["note"]
    assert certain(answer(store, "shop/models.py", "self.describe"))


MIXIN = {
    "shop/__init__.py": "",
    "shop/forms.py": ("class Base:\n    def __init__(self, *args):\n        self.args = args\n\n\n"
                      "class Mixin:\n    def __init__(self, *args):\n        super().__init__(*args)\n\n\n"
                      "class Combined(Mixin, Base):\n    pass\n"),
}


def test_a_mixins_super_call_that_reaches_object_is_not_certain_when_a_class_below_adds_a_base(tmp_path):
    store = index(tmp_path, MIXIN)
    row = answer(store, "shop/forms.py", "super().__init__")
    assert row["resolution"] == "unknown" and row["note"].startswith("overridable"), row


ALONE = {
    "shop/__init__.py": "",
    "shop/forms.py": ("class Mixin:\n    def __init__(self, *args):\n        super().__init__()\n\n\n"
                      "class Used(Mixin):\n    pass\n\n\n"
                      "class Single:\n    def __setattr__(self, name, value):\n        super().__setattr__(name, value)\n"),
}


def test_a_super_call_that_reaches_object_is_certain_when_every_class_below_runs_object_next(tmp_path):
    store = index(tmp_path, ALONE)
    assert certain(answer(store, "shop/forms.py", "super().__init__"))
    assert certain(answer(store, "shop/forms.py", "super().__setattr__"))


def test_a_mixin_used_by_a_class_with_a_base_the_text_does_not_show_stays_unknown(tmp_path):
    files = {**ALONE, "shop/more.py": ("from shop.forms import Mixin\nfrom shop.loading import make\n\n\n"
                                       "class Hidden(Mixin, make()):\n    pass\n"),
             "shop/loading.py": "def make():\n    return object\n"}
    row = answer(index(tmp_path, files), "shop/forms.py", "super().__init__")
    assert row["resolution"] == "unknown" and row["note"].startswith("overridable"), row
