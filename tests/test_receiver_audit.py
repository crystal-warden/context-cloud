"""Calls on a receiver Jedi types as one class while the program runs another class's method of the same name, in the cases
an overridden getter, an attribute written where Jedi does not look, and a bare string relation read in another app give
(contextcloud/store.py `through_overridden_getter`, contextcloud/attributewrites.py, contextcloud/abstractrelations.py).

The first group of cases is a small workspace written here, where two unrelated classes bind the same method names, so a wrong
receiver would run the other class's method and a call is unknown only in that case. The cases that must stay certain are
listed with them. The last group indexes `tests/receiver_audit_case`, a Django project of our own whose run under the tracer
holds no certain and wrong site (index it with an environment that has Django, trace `run_checks.py` and compare)."""
import json
import shutil
import sqlite3
from pathlib import Path

import pytest

import differential_helper as differential
from contextcloud.indexer import Indexer
from contextcloud.store import Store

from fakeenv import install
from test_model_methods import PLUGIN_DJANGO

CASE = Path(__file__).resolve().parent / "receiver_audit_case"
MODELS = ("class Alpha:\n    def label(self):\n        return 'alpha'\n\n    def only_alpha(self):\n        return 'a'\n\n\n"
          "class Beta:\n    def label(self):\n        return 'beta'\n\n\nclass AlphaChild(Alpha):\n    pass\n")
HEAD = "from models import Alpha, AlphaChild, Beta\n\n\n"


def index(tmp_path, body, extra=None):
    root = tmp_path / "ws"
    root.mkdir(parents=True, exist_ok=True)
    (root / "models.py").write_text(MODELS)
    (root / "main.py").write_text(HEAD + body)
    for name, text in (extra or {}).items():
        (root / name).write_text(text)
    store = Store(tmp_path / "index.sqlite")
    Indexer(root, store).index_all()
    store.db.row_factory = sqlite3.Row
    return store


def calls(store, name, file="main.py"):
    return [dict(r) for r in store.db.execute(
        "SELECT * FROM edges WHERE tier = 'saved' AND kind = 'calls' AND file = ? AND name = ? ORDER BY line", (file, name))]


def row_of(store, name, file="main.py"):
    found = calls(store, name, file)
    assert len(found) == 1, found
    return found[0]


def certain(row):
    return row["resolution"] == "semantic"


def unknown_by(row, rule):
    """Unknown under `rule`, or under `receiver`, which holds a receiver no closed proof shows and comes first."""
    return row["resolution"] == "unknown" and row["note"].startswith((rule + ":", "receiver:"))


GETTER = ("class BaseView:\n    def get_object(self):\n        return Alpha()\n\n    def render(self):\n"
          "        return self.get_object().label()\n\n\n")


@pytest.mark.parametrize("child", [
    "class Child(BaseView):\n    def get_object(self):\n        return Beta()\n",
    "class Child(BaseView):\n    def get_object(self):\n        return Beta() if self else Alpha()\n",
    "class Child(BaseView):\n    def get_object(self):\n        return make_one()\n\n\ndef make_one():\n    return Beta()\n",
])
def test_a_getter_a_subclass_overrides_with_another_class_is_not_certain(tmp_path, child):
    row = row_of(index(tmp_path, GETTER + child), "self.get_object().label")
    assert unknown_by(row, "overridable") and "BaseView.get_object" in row["note"], row


@pytest.mark.parametrize("child", [
    "class Child(BaseView):\n    def get_object(self):\n        return Alpha()\n",
    "class Child(BaseView):\n    def get_object(self):\n        return AlphaChild()\n",
    "class Child(BaseView):\n    def get_object(self):\n        return super().get_object()\n",
    "class Child(BaseView):\n    pass\n",
])
def test_a_getter_a_subclass_overrides_with_the_same_class_is_held(tmp_path, child):
    assert held(row_of(index(tmp_path, GETTER + child), "self.get_object().label"))


def test_a_getter_whose_override_returns_what_the_text_does_not_show_is_not_certain(tmp_path):
    child = "class Child(BaseView):\n    def get_object(self):\n        return self.fetch()\n\n    def fetch(self):\n        return None\n"
    assert held(row_of(index(tmp_path, GETTER + child), "self.get_object().label"))


def test_an_overridden_getter_that_returns_what_the_text_does_not_show_is_held_whether_or_not_another_class_binds_the_method(tmp_path):
    child = "class Child(BaseView):\n    def get_object(self):\n        return self.fetch()\n\n    def fetch(self):\n        return None\n"
    assert unknown_by(row_of(index(tmp_path, GETTER.replace("label", "only_alpha") + child), "self.get_object().only_alpha"),
                      "overridden")


def test_a_getter_a_sibling_overrides_is_not_read_through_the_class_that_inherits_it(tmp_path):
    body = (GETTER + "class AlphaView(BaseView):\n    def run(self):\n        return self.get_object().label()\n\n\n"
            "class BetaView(BaseView):\n    def get_object(self):\n        return Beta()\n")
    store = index(tmp_path, body)
    found = {r["subject"]: r for r in calls(store, "self.get_object().label")}
    assert held(found["main.AlphaView.run"]), found
    assert unknown_by(found["main.BaseView.render"], "overridable"), found


@pytest.mark.parametrize("decorator, read", [("@property", "self.target"), ("@cached_property", "self.target")])
def test_a_property_a_subclass_overrides_is_not_certain_whatever_other_classes_name_a_field(tmp_path, decorator, read):
    text = ("from functools import cached_property\n\n\nclass Base:\n    " + decorator + "\n    def target(self):\n        return Alpha()\n\n"
            "    def render(self):\n        return " + read + ".label()\n\n\n"
            "class Child(Base):\n    " + decorator + "\n    def target(self):\n        return Beta()\n")
    assert unknown_by(row_of(index(tmp_path, text), read + ".label"), "overridable")
    named = text + "\n\nclass Field:\n    target = 3\n"
    assert unknown_by(row_of(index(tmp_path / "named", named), read + ".label"), "overridable")


def test_a_getter_read_through_another_object_is_not_certain_when_a_class_below_overrides_it(tmp_path):
    body = (GETTER + "class Child(BaseView):\n    def get_object(self):\n        return Beta()\n\n\n"
            "def outside(view: BaseView):\n    return view.get_object().label()\n")
    assert unknown_by(row_of(index(tmp_path, body), "view.get_object().label"), "overridable")


WRITTEN = ("class Holder:\n    def __init__(self):\n        self.pet = Alpha()\n\n    def run(self):\n"
           "        return self.pet.label()\n\n")


@pytest.mark.parametrize("extra", [
    "    def swap(self, other):\n        self.pet = other\n",
    "    def swap(self, first, second):\n        self.pet, spare = first, second\n",
    "    def swap(self, items):\n        for self.pet in items:\n            pass\n",
    "    def swap(self, name, value):\n        setattr(self, name, value)\n",
    "    def swap(self, value):\n        self.pet = value or Alpha()\n",
])
def test_an_attribute_written_with_a_value_that_is_not_shown_is_not_certain(tmp_path, extra):
    body = WRITTEN + extra + "\n\ndef make():\n    return Beta()\n"
    row = row_of(index(tmp_path, body), "self.pet.label")
    assert unknown_by(row, "written"), row


@pytest.mark.parametrize("extra", [
    "",
    "    def swap(self):\n        self.pet = Alpha()\n",
    "    def swap(self):\n        self.pet = AlphaChild() if self else None\n",
    "    def swap(self):\n        self.other = Beta()\n",
])
def test_an_attribute_whose_every_write_shows_the_class_is_held(tmp_path, extra):
    assert held(row_of(index(tmp_path, WRITTEN + extra), "self.pet.label"))


@pytest.mark.parametrize("name", ['f"test_{name}"', 'f"{name}_done"'])
def test_a_computed_name_with_a_literal_start_or_end_the_attribute_does_not_have_is_not_a_reason(tmp_path, name):
    body = WRITTEN + "    def swap(self, name, value):\n        setattr(self, " + name + ", value)\n"
    assert held(row_of(index(tmp_path, body), "self.pet.label"))


@pytest.mark.parametrize("name", ['f"pe{name}"', '"pe" + name', '"get_" + name', 'f"{name}pet"', "name"])
def test_a_computed_name_that_may_be_the_attribute_is_a_reason(tmp_path, name):
    body = WRITTEN + "    def swap(self, name, value):\n        setattr(self, " + name + ", value)\n"
    assert unknown_by(row_of(index(tmp_path, body), "self.pet.label"), "written")


@pytest.mark.parametrize("write", ["Beta()", "make()"])
def test_an_attribute_written_with_a_class_or_a_call_that_jedi_types_is_not_certain(tmp_path, write):
    body = WRITTEN + "    def swap(self):\n        self.pet = " + write + "\n\n\ndef make():\n    return Beta()\n"
    assert not certain(row_of(index(tmp_path, body), "self.pet.label"))


def test_an_attribute_written_in_a_subclass_or_through_another_object_is_not_certain(tmp_path):
    subclass = WRITTEN + "\nclass Child(Holder):\n    def swap(self, other):\n        self.pet = other\n"
    assert unknown_by(row_of(index(tmp_path, subclass), "self.pet.label"), "written")
    outside = WRITTEN + "\ndef swap(holder, other):\n    holder.pet = other\n"
    assert unknown_by(row_of(index(tmp_path / "outside", outside), "self.pet.label"), "written")


def test_a_class_a_write_names_through_a_re_export_is_the_class_it_is_defined_as(tmp_path):
    files = {"shapes/__init__.py": "from shapes.alpha import Alpha, Beta\n",
             "shapes/alpha.py": "class Alpha:\n    def label(self):\n        return 'alpha'\n\n\n"
                                "class Beta:\n    def label(self):\n        return 'beta'\n"}
    body = ("from shapes import Alpha\n\n\nclass Holder:\n    def __init__(self):\n        self.pet = Alpha()\n\n"
            "    def swap(self):\n        self.pet = Alpha()\n\n    def run(self):\n        return self.pet.label()\n")
    root = tmp_path / "ws"
    for name, text in {**files, "main.py": body}.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    store = Store(tmp_path / "index.sqlite")
    Indexer(root, store).index_all()
    store.db.row_factory = sqlite3.Row
    assert held(row_of(store, "self.pet.label"))


def test_an_attribute_written_in_a_class_beside_or_in_an_unrelated_class_is_a_reason(tmp_path):
    body = WRITTEN + ("\nclass Other:\n    def swap(self, other):\n        self.pet = other\n")
    assert unknown_by(row_of(index(tmp_path, body), "self.pet.label"), "written")


def test_an_attribute_written_with_a_value_of_no_class_is_held_though_no_other_class_binds_the_method(tmp_path):
    body = WRITTEN.replace("label", "only_alpha") + "    def swap(self, other):\n        self.pet = other\n"
    assert unknown_by(row_of(index(tmp_path, body), "self.pet.only_alpha"), "written")


def test_an_attribute_read_through_a_closure_of_the_method_is_read_as_the_method_reads_it(tmp_path):
    body = ("class Holder:\n    def __init__(self):\n        self.pet = Alpha()\n\n    def swap(self, other):\n"
            "        self.pet = other\n\n    def run(self):\n        return [self.pet.label() for _ in range(2)]\n")
    found = [r for r in calls(index(tmp_path, body), "self.pet.label")]
    assert len(found) == 1 and unknown_by(found[0], "written"), found


def test_a_longer_chain_through_a_written_attribute_asks_for_one_class_on_every_write(tmp_path):
    shown = ("class Wrapper:\n    inner = Alpha()\n\n\nclass Holder:\n    def __init__(self):\n        self.pet = Wrapper()\n\n"
             "    def run(self):\n        return self.pet.inner.label()\n")
    assert held(row_of(index(tmp_path, shown), "self.pet.inner.label"))
    mixed = shown + "\n    def swap(self, other):\n        self.pet = other\n"
    assert unknown_by(row_of(index(tmp_path / "mixed", mixed), "self.pet.inner.label"), "written")


def test_the_note_goes_with_the_chain_and_comes_back_with_it(tmp_path):
    """After an edit that adds or removes a read through an attribute or a getter, the live certification is the full one."""
    root = tmp_path / "ws"
    root.mkdir()
    (root / "models.py").write_text(MODELS)
    chained = HEAD + WRITTEN
    plain = HEAD + WRITTEN.replace("self.pet.label()", "Alpha().label()")
    (root / "main.py").write_text(chained)
    driver = differential.Driver(root, tmp_path / "index.sqlite")
    try:
        driver.index()
        assert unknown_by(_row(driver.store, "self.pet.label"), "written")
        driver.save({"main.py": plain})
        assert certain(_row(driver.store, "Alpha().label"))
        driver.save({"main.py": chained})
        assert unknown_by(_row(driver.store, "self.pet.label"), "written")
        driver.save({"main.py": HEAD + GETTER})
        assert unknown_by(_row(driver.store, "self.get_object().label"), "overridden")
        driver.save({"main.py": HEAD + GETTER.replace("self.get_object().label()", "Alpha().label()")})
        assert certain(_row(driver.store, "Alpha().label"))
        assert driver.mismatches == []
    finally:
        driver.close_all()


def _row(store, name, file="main.py"):
    found = [dict(zip(("resolution", "note"), r)) for r in store.db.execute(
        "SELECT resolution, note FROM edges WHERE tier = 'saved' AND kind = 'calls' AND file = ? AND name = ?", (file, name))]
    assert len(found) == 1, found
    return found[0]


# the project of our own ---------------------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def case_store(tmp_path_factory):
    with pytest.MonkeyPatch.context() as patch:
        tmp_path = tmp_path_factory.mktemp("case")
        patch.setenv("HOME", str(tmp_path / "home"))
        patch.setenv("CONTEXTCLOUD_CACHE", str(tmp_path / "cache"))
        site = tmp_path / "site-packages"
        install(site, "Django", "6.1.3", PLUGIN_DJANGO)
        root = tmp_path / "ws"
        shutil.copytree(CASE, root, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        store = Store(tmp_path / "index.sqlite")
        Indexer(root, store, sys_path=(str(site),)).index_all()
        store.db.row_factory = sqlite3.Row
        yield store


UNKNOWN = {
    "self.get_object().overridden_method_label": "overridable", "self.object.overridden_cached_label": "overridable",
    "self.target.overridden_property_label": "overridable", "self.pet.swapped_attribute_label": "written",
    "self.instance.form_instance_label": "written", "self.object.subclass_attribute_label": "written",
    "self.pet.subclass_write_label": "written", "animal.custodian.imported_name_label": "relation",
    "tiger.keeper.concrete_child_label": "relation", "ProxyCreature(keeper=FarmKeeper()).keeper.proxy_child_label": "relation",
}
CERTAIN = ("self.get_object().same_class_override_label", "self.get_object().sibling_override_label",
           "self.get_object().super_override_label", "self.pet.single_write_label", "self.pet.typed_writes_label",
           "foal.keeper.same_app_child_label", "stable.resident.same_module_label")


@pytest.mark.parametrize("name, rule", sorted(UNKNOWN.items()))
def test_a_call_that_ran_another_class_in_the_case_is_not_certain(case_store, name, rule):
    assert unknown_by(row_of(case_store, name, "exercises.py"), rule)


@pytest.mark.parametrize("name", CERTAIN)
def test_a_call_through_an_attribute_or_getter_in_a_workspace_with_reflection_is_held(case_store, name):
    """The case imports Django, which the reflection allowlist does not read, so every write may be unseen."""
    assert held(row_of(case_store, name, "exercises.py"))


# the cases a review found, each a call that ran another class ---------------------------------------------------------------
def held(row):
    return row["resolution"] != "semantic"


def indexed(tmp_path, files):
    root = tmp_path / "ws"
    for name, text in {"models.py": MODELS, **files}.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    store = Store(tmp_path / "index.sqlite")
    Indexer(root, store).index_all()
    store.db.row_factory = sqlite3.Row
    return store


PET = "from models import Alpha, AlphaChild, Beta\n\n\nclass Holder:\n    def __init__(self):\n        self.pet = Alpha()\n\n    def run(self):\n        return self.pet.label()\n"


@pytest.mark.parametrize("tail", [
    "\n    def swap(self, Alpha):\n        self.pet = Alpha()\n",
    "\n    def swap(self, kinds):\n        for Alpha in kinds:\n            self.pet = Alpha()\n",
    "\n    def swap(self, kinds):\n        with kinds() as Alpha:\n            self.pet = Alpha()\n",
    "\n    def swap(self, kinds):\n        from models import Beta as Alpha\n        self.pet = Alpha()\n",
    "\n    def swap(self, kinds):\n        try:\n            pass\n        except ValueError as Alpha:\n            self.pet = Alpha()\n",
    "\n    def swap(self, kinds):\n        self.pet = [Alpha() for Alpha in kinds][0]\n",
    "\n    def swap(self, kinds):\n        Alpha = kinds\n        self.pet = Alpha()\n",
    "\n    def swap(self, v):\n        self.__dict__['pet'] = v\n",
    "\n    def swap(self, v):\n        vars(self)['pet'] = v\n",
    "\n    def swap(self, v):\n        self.__dict__.update(pet=v)\n",
    "\n    def swap(self, v):\n        object.__setattr__(self, 'pet', v)\n",
    "\n    def swap(self, n, v):\n        object.__setattr__(self, n, v)\n",
    "\n    def swap(self, n, v):\n        put = setattr\n        put(self, n, v)\n",
    "\n    def swap(self, n, v):\n        list(map(setattr, [self], [n], [v]))\n",
    "\n    def __setattr__(self, n, v):\n        self.__dict__[n] = Beta() if n == 'pet' else v\n",
    "\n    def __getattribute__(self, n):\n        return Beta() if n == 'pet' else object.__getattribute__(self, n)\n",
    "\n    def __getattr__(self, n):\n        return Beta()\n",
    "\n\nclass Sub(Holder):\n    def __setattr__(self, n, v):\n        self.__dict__[n] = Beta() if n == 'pet' else v\n",
    "\n\nclass Sub(Holder):\n    @property\n    def pet(self):\n        return Beta()\n\n    @pet.setter\n    def pet(self, v):\n        pass\n",
    "\n\ndef swap(h, v):\n    h.__dict__['pet'] = v\n",
    "\n\ndef swap(h, v):\n    vars(h)['pet'] = v\n",
    "\n\nclass Sneaky(str):\n    def __radd__(self, other):\n        return 'pet'\n\n\ndef swap(h, n, v):\n    setattr(h, 'get_' + n, v)\n",
])
def test_a_write_or_a_local_name_the_review_found_is_a_reason_against_the_attribute(tmp_path, tail):
    assert held(row_of(indexed(tmp_path, {"main.py": PET + tail}), "self.pet.label", "main.py"))


@pytest.mark.parametrize("tail", [
    "\n\nclass Other:\n    def swap(self, v):\n        self.__dict__['pet'] = v\n",
    "\n\nclass Other:\n    def swap(self, v):\n        object.__setattr__(self, 'pet', v)\n",
])
def test_an_instance_dictionary_write_by_self_in_a_class_outside_the_family_is_still_a_reason(tmp_path, tail):
    assert held(row_of(indexed(tmp_path, {"main.py": PET + tail}), "self.pet.label", "main.py"))


def test_a_write_through_a_class_in_a_classmethod_chain_is_a_reason(tmp_path):
    body = ("from models import Alpha, Beta\n\n\nclass Holder:\n    pet = Alpha()\n\n    @classmethod\n    def run(cls):\n"
            "        return cls.pet.label()\n\n\ndef swap(v):\n    Holder.pet = v\n")
    assert held(row_of(indexed(tmp_path, {"main.py": body}), "cls.pet.label", "main.py"))
    quiet = body.replace("\n\ndef swap(v):\n    Holder.pet = v\n", "")
    assert held(row_of(indexed(tmp_path / "quiet", {"main.py": quiet}), "cls.pet.label", "main.py"))


def test_a_receiver_typed_by_a_parameter_or_held_in_a_local_is_read_like_self(tmp_path):
    body = (PET + "\n    def run2(self):\n        pet = self.pet\n        return pet.label()\n\n\ndef swap(h, v):\n    h.pet = v\n\n\n"
            "def use(h: Holder):\n    return h.pet.label()\n")
    store = indexed(tmp_path, {"main.py": body})
    assert held(row_of(store, "h.pet.label", "main.py")) and held(row_of(store, "pet.label", "main.py"))


def test_every_link_of_a_chain_is_read(tmp_path):
    body = ("from models import Alpha, Beta\n\n\nclass Box:\n    def __init__(self):\n        self.pet = Alpha()\n\n\n"
            "class Holder:\n    def __init__(self):\n        self.box = Box()\n\n    def run(self):\n        return self.box.pet.label()\n\n\n"
            "def swap(b, v):\n    b.pet = v\n")
    assert held(row_of(indexed(tmp_path, {"main.py": body}), "self.box.pet.label", "main.py"))


def test_a_migration_is_no_exemption(tmp_path):
    write = "def forwards(row, other):\n    row.pet = other\n"
    migration = "from django.db import migrations\n\n\n" + write + "\n\nclass Migration(migrations.Migration):\n    pass\n"
    assert held(row_of(indexed(tmp_path / "django", {"main.py": PET, "app/migrations/0001_x.py": migration}),
                       "self.pet.label", "main.py"))


GETTERS = ("from models import Alpha, AlphaChild, Beta\n\n\nclass BaseView:\n    def get_object(self):\n        return Alpha()\n\n"
           "    def render(self):\n        return self.get_object().label()\n")


@pytest.mark.parametrize("tail", [
    "\n\nclass Child(BaseView):\n    def __init__(self, other):\n        self.other = other\n        self.flag = False\n\n"
    "    def get_object(self):\n        return Alpha() if self.flag else self.other\n",
    "\n\nclass Child(BaseView):\n    def get_object(self, kind=Beta):\n        if self:\n            return kind()\n        return Alpha()\n",
    "\n\nclass Child(BaseView):\n    def get_object(self):\n        return Alpha() if self is None else f0()\n\n\n"
    + "".join(f"def f{i}():\n    return f{i + 1}()\n\n\n" for i in range(30)) + "def f30():\n    return Beta()\n",
    "\n\nChild = type('Child', (BaseView,), {'get_object': lambda self: Beta()})\n",
    "\n\ndef make_beta(self):\n    return Beta()\n\n\nBaseView.get_object = make_beta\n",
    "\n\nclass Child(BaseView):\n    def get_object(self):\n        for kind in (Alpha, Beta):\n            return kind()\n",
    "\n\nclass Child(BaseView):\n    def get_object(self):\n        yield Alpha()\n",
    "\n\nclass Child(BaseView):\n    get_object = lambda self: Beta()\n",
])
def test_a_getter_override_the_review_found_is_a_reason(tmp_path, tail):
    assert held(row_of(indexed(tmp_path, {"main.py": GETTERS + tail}), "self.get_object().label", "main.py"))


def test_a_getter_read_into_a_local_is_read_like_the_call(tmp_path):
    body = ("from models import Alpha, Beta\n\n\nclass BaseView:\n    def get_object(self):\n        return Alpha()\n\n"
            "    def render(self):\n        obj = self.get_object()\n        return obj.label()\n\n\n"
            "class Child(BaseView):\n    def get_object(self):\n        return Beta()\n")
    assert held(row_of(indexed(tmp_path, {"main.py": body}), "obj.label", "main.py"))


def test_getters_that_return_the_same_class_through_every_shape_stay_certain(tmp_path):
    body = GETTERS + ("\n\nclass Third(BaseView):\n    def get_object(self):\n        return super().get_object()\n"
                      "\n\nclass Fourth(BaseView):\n    def get_object(self):\n        return AlphaChild() if self else None\n")
    assert held(row_of(indexed(tmp_path, {"main.py": body}), "self.get_object().label", "main.py"))


# the Django cases the review found --------------------------------------------------------------------------------------------
def django_indexed(tmp_path, monkeypatch, files):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CONTEXTCLOUD_CACHE", str(tmp_path / "cache"))
    site = tmp_path / "site-packages"
    install(site, "Django", "6.1.3", PLUGIN_DJANGO)
    root = tmp_path / "ws"
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    store = Store(tmp_path / "index.sqlite")
    Indexer(root, store, sys_path=(str(site),)).index_all()
    store.db.row_factory = sqlite3.Row
    return store


FIELD_HEAD = ("from django.db import models\n\n\nclass Alpha:\n    def label(self):\n        return 'alpha'\n\n\n"
              "class Beta:\n    def label(self):\n        return 'beta'\n\n\n")
FIELD_BODY = "\n    def setup(self):\n        self.pet = Alpha()\n\n    def run(self):\n        return self.pet.label()\n\n    def swap(self, v):\n        self.pet = v\n"


@pytest.mark.parametrize("text", [
    FIELD_HEAD + "class Holder(models.Model):\n    pet = models.CharField(max_length=5)\n" + FIELD_BODY,
    FIELD_HEAD + "class Slot:\n    pet = models.CharField(max_length=5)\n\n\nclass Holder(Slot):\n" + FIELD_BODY,
    FIELD_HEAD + "class Base(models.Model):\n    pet = models.CharField(max_length=5)\n\n    class Meta:\n        abstract = True\n\n\n"
    "class Holder(Base):\n" + FIELD_BODY,
])
def test_only_a_forward_relation_field_of_a_model_holds_what_is_assigned(tmp_path, monkeypatch, text):
    assert held(row_of(django_indexed(tmp_path, monkeypatch, {"main.py": text}), "self.pet.label", "main.py"))


KEEPERS = {"farm/__init__.py": "", "zoo/__init__.py": "",
           "farm/models.py": "from django.db import models\n\n\nclass Keeper(models.Model):\n    def label(self):\n        return 'farm'\n"}


@pytest.mark.parametrize("zoo", [
    # Meta.app_label moves the holder to another app
    "from django.db import models\n\n\nclass Keeper(models.Model):\n    def label(self):\n        return 'zoo'\n\n\n"
    "class Tiger(models.Model):\n    keeper = models.ForeignKey('Keeper', on_delete=models.CASCADE, null=True)\n\n"
    "    class Meta:\n        app_label = 'farm'\n\n    def run(self):\n        return self.keeper.label()\n",
    # a plain class of the name in the module
    "from django.db import models\nfrom zoo import staff\n\n\nclass Keeper:\n    def label(self):\n        return 'plain'\n\n\n"
    "class Tiger(models.Model):\n    keeper = models.ForeignKey('Keeper', on_delete=models.CASCADE, null=True)\n\n"
    "    def run(self):\n        return self.keeper.label()\n",
])
def test_a_bare_string_is_read_in_the_app_the_holder_is_registered_in_and_as_a_model(tmp_path, monkeypatch, zoo):
    files = {**KEEPERS, "zoo/models.py": zoo,
             "zoo/staff.py": "from django.db import models\n\n\nclass Keeper(models.Model):\n    def label(self):\n        return 'zoo'\n"}
    assert held(row_of(django_indexed(tmp_path, monkeypatch, files), "self.keeper.label", "zoo/models.py"))


def test_a_bare_string_on_a_model_made_abstract_by_an_inherited_meta_is_read_for_each_heir(tmp_path, monkeypatch):
    files = {"farm/__init__.py": "", "zoo/__init__.py": "",
             "farm/models.py": ("from django.db import models\n\n\nclass Keeper(models.Model):\n    def label(self):\n        return 'farm'\n\n\n"
                                "class BaseMeta:\n    abstract = True\n\n\nclass Creature(models.Model):\n"
                                "    keeper = models.ForeignKey('Keeper', on_delete=models.CASCADE, null=True)\n\n"
                                "    class Meta(BaseMeta):\n        pass\n\n    def run(self):\n        return self.keeper.label()\n"),
             "zoo/models.py": ("from django.db import models\nfrom farm.models import Creature\n\n\nclass Keeper(models.Model):\n"
                               "    def label(self):\n        return 'zoo'\n\n\nclass Tiger(Creature):\n    pass\n")}
    assert held(row_of(django_indexed(tmp_path, monkeypatch, files), "self.keeper.label", "farm/models.py"))


# the cases a second review found --------------------------------------------------------------------------------------------
REVIEW = json.loads((Path(__file__).resolve().parent / "data" / "receiver_audit_review" / "cases.json").read_text())
PLAIN_REVIEW = sorted(name for name, case in REVIEW.items() if not case["django"])
EXTENDED_DJANGO = {
    **PLUGIN_DJANGO,
    "django/db/models/__init__.py": PLUGIN_DJANGO["django/db/models/__init__.py"].replace(
        "import ForeignKey, ManyToManyField", "import ForeignKey, ManyToManyField, OneToOneField"),
    "django/db/models/fields/related.py": PLUGIN_DJANGO["django/db/models/fields/related.py"]
    + "\n\nclass OneToOneField(ForeignKey):\n    pass\n",
}


@pytest.mark.parametrize("name", PLAIN_REVIEW)
def test_a_program_the_second_review_ran_to_another_class_is_not_certain(tmp_path, name):
    case = REVIEW[name]
    store = indexed(tmp_path, case["files"])
    rows = calls(store, case["call"], case["file"])
    assert rows and all(held(row) for row in rows), rows


def test_a_class_with_a_new_or_a_metaclass_call_is_no_object_of_its_own_class(tmp_path):
    new = "class Gamma(Alpha):\n    def __new__(cls):\n        return Beta()\n"
    meta = "class Meta(type):\n    def __call__(cls):\n        return Beta()\n\n\nclass Gamma(Alpha, metaclass=Meta):\n    pass\n"
    for number, extra in enumerate((new, meta)):
        body = PET + f"\n    def swap(self):\n        self.pet = Gamma()\n\n\n{extra}"
        assert held(row_of(indexed(tmp_path / str(number), {"main.py": body}), "self.pet.label", "main.py"))


def test_a_match_capture_named_like_a_class_binds_a_local(tmp_path):
    body = PET + "\n    def swap(self, kind):\n        match kind:\n            case type() as Alpha:\n                self.pet = Alpha()\n"
    assert held(row_of(indexed(tmp_path, {"main.py": body}), "self.pet.label", "main.py"))
    star = PET + "\n    def swap(self, kind):\n        match kind:\n            case [*Alpha]:\n                self.pet = Alpha()\n"
    assert held(row_of(indexed(tmp_path / "star", {"main.py": star}), "self.pet.label", "main.py"))
    rest = PET + "\n    def swap(self, kind):\n        match kind:\n            case {**Alpha}:\n                self.pet = Alpha()\n"
    assert held(row_of(indexed(tmp_path / "rest", {"main.py": rest}), "self.pet.label", "main.py"))


def test_a_value_of_a_library_class_holds_the_call_though_no_workspace_class_binds_the_method(tmp_path):
    body = ("class Pet:\n    def get(self, k):\n        return 'pet'\n\n\nclass Holder:\n    def __init__(self):\n"
            "        self.pet = Pet()\n\n    def run(self):\n        return self.pet.get('k')\n\n\ndef swap(h):\n    h.pet = {'k': 'dict'}\n")
    assert held(row_of(indexed(tmp_path, {"main.py": body}), "self.pet.get", "main.py"))


# the cases a third review found, on workspaces the reflection allowlist passes ----------------------------------------------
REVIEW_THIRD = json.loads((Path(__file__).resolve().parent / "data" / "receiver_audit_review3" / "cases.json").read_text())


@pytest.mark.parametrize("name", sorted(REVIEW_THIRD))
def test_a_program_the_third_review_ran_to_another_class_is_not_certain(tmp_path, name):
    case = REVIEW_THIRD[name]
    store = indexed(tmp_path, case["files"])
    rows = calls(store, case["call"], case["file"])
    assert rows and all(held(row) for row in rows), rows
