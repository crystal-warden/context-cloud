"""Calls that were certain and ran another class's method, in four ways the class statements do not show.

The project of our own, `tests/override_audit_case`, holds one site for each. A call through a parameter ignored a subclass
whose bases the index cannot read (`obj: Common` with `class ByCall(make_base())` beside it). A class made by `type(name,
bases, namespace)` was not followed. Django writes attributes onto a model as it builds the class (a field with choices
writes `get_state_display`, a date field `get_next_by_when`, a relation its reverse accessor, `ABSOLUTE_URL_OVERRIDES`
`get_absolute_url`), replacing a method of the same name. And a metaclass that rewrites the namespace and calls the methods
with another object (urlman's `UrlsMetaclass`, a metaclass of the program's own) leaves `self` no instance of the method's
class. Each is held now and its control, the same shape that cannot run another class, stays certain.

The first two groups need no Django and are always run. The model and metaclass groups index the case against a Django
whose files are written here (as `test_model_methods` does), and the last test runs the case under a real Django and
checks that the method each held site named is not the one that ran, which the oracle does not see for a replaced class
attribute or a removed target. It is skipped when no Django environment is given (`CONTEXTCLOUD_DJANGO_PYTHON`).
"""
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from contextcloud.indexer import Indexer
from contextcloud.store import Store

from fakeenv import install
from test_model_methods import PLUGIN_DJANGO, answer, certain, index

CASE = Path(__file__).resolve().parent / "override_audit_case"
URLMAN = {"urlman/__init__.py": (
    "class UrlsMetaclass(type):\n    def __new__(mcs, name, bases, attrs):\n        return super().__new__(mcs, name, bases, attrs)\n\n\n"
    "class Urls(metaclass=UrlsMetaclass):\n    pass\n")}
URLMAN_PACKAGE = ("urlman", "0.4", URLMAN)


def case_files(*apps):
    files = {}
    for app in apps:
        for path in sorted((CASE / app).glob("*.py")):
            files[f"{app}/{path.name}"] = path.read_text()
    return files


def held(row):
    return row["resolution"] != "semantic"


def overridable(row):
    return held(row) and (row["note"] or "").startswith("overridable:")


@pytest.fixture(scope="module")
def case_store(tmp_path_factory):
    with pytest.MonkeyPatch.context() as patch:
        tmp_path = tmp_path_factory.mktemp("case")
        patch.setenv("HOME", str(tmp_path / "home"))
        patch.setenv("CONTEXTCLOUD_CACHE", str(tmp_path / "cache"))
        files = case_files("typed", "installs", "reverse", "metas", "urlmetas")
        files["settings.py"] = (CASE / "settings.py").read_text()
        yield index(tmp_path, files, packages=(URLMAN_PACKAGE,))


# a call through a parameter, and a class made by type() ---------------------------------------------------------------------
@pytest.mark.parametrize("callee", ["obj.m_tc", "obj.m_call", "obj.m_tuple"])
def test_a_call_through_a_parameter_is_held_when_a_subclass_has_bases_that_are_not_all_known(case_store, callee):
    assert overridable(answer(case_store, "typed/models.py", callee))


def test_a_call_through_a_parameter_stays_certain_when_no_unread_subclass_binds_the_name(case_store):
    assert certain(answer(case_store, "typed/models.py", "obj.m_plain"))


@pytest.mark.parametrize("file, callee", [("typed/bases.py", "self.m_type"), ("typed/models.py", "obj.m_type")])
def test_a_call_that_a_class_made_by_type_may_override_is_held(case_store, file, callee):
    row = answer(case_store, file, callee)
    assert overridable(row) and "type()" in row["note"], row


def test_a_class_made_by_type_below_an_unrelated_class_holds_nothing_of_the_base(case_store):
    assert certain(answer(case_store, "typed/models.py", "self.tick"))
    assert certain(answer(case_store, "typed/bases.py", "self.m_plain"))


def test_a_type_call_with_a_base_shown_to_be_outside_the_repository_holds_no_repository_class(tmp_path):
    store = index(tmp_path, {
        "shapes.py": ("class Shape:\n    def area(self):\n        return 0\n\n    def report(self):\n        return self.area()\n\n\n"
                      "Odd = type('Odd', (Exception,), {})\n"),
    })
    assert certain(answer(store, "shapes.py", "self.area"))


def test_a_type_call_with_a_base_that_is_not_shown_holds_a_call_that_relies_on_no_override(tmp_path):
    store = index(tmp_path, {
        "shapes.py": ("class Shape:\n    def area(self):\n        return 0\n\n    def report(self):\n        return self.area()\n\n\n"
                      "def make(bases):\n    return type('Odd', bases, {'area': lambda self: 1})\n"),
    })
    assert overridable(answer(store, "shapes.py", "self.area"))


def test_new_class_with_a_body_makes_a_class_as_type_does(tmp_path):
    store = index(tmp_path, {
        "shapes.py": ("import types\n\n\nclass Shape:\n    def area(self):\n        return 0\n\n    def report(self):\n"
                      "        return self.area()\n\n\nOdd = types.new_class('Odd', (Shape,), {}, lambda space: space.update(area=len))\n"),
    })
    assert overridable(answer(store, "shapes.py", "self.area"))


# attributes Django writes onto a model -------------------------------------------------------------------------------------
@pytest.mark.parametrize("file, callee", [
    ("installs/models.py", "self.get_state_display"), ("installs/models.py", "child.get_state_display"),
    ("installs/models.py", "self.get_absolute_url"), ("installs/models.py", "talk.get_absolute_url"),
    ("reverse/models.py", "self.get_next_by_when"), ("reverse/models.py", "self.books"),
    ("installs/exercises.py", "ch.get_state_display"), ("reverse/exercises.py", "day.get_next_by_when")])
def test_a_call_of_a_method_django_writes_over_is_held(case_store, file, callee):
    row = answer(case_store, file, callee)
    assert overridable(row) and "Django installs" in row["note"], row


@pytest.mark.parametrize("file, callee", [
    ("installs/models.py", "self.own_label"), ("installs/models.py", "talk.own_label"),
    ("reverse/models.py", "self.shelf_label"), ("installs/models.py", "self.event.label")])
def test_a_call_of_a_method_no_field_names_is_not_held_by_a_model_rule(case_store, file, callee):
    row = answer(case_store, file, callee)
    assert not ("Django installs" in (row["note"] or "")), row


def test_get_absolute_url_is_certain_when_nothing_mentions_the_setting(tmp_path):
    store = index(tmp_path, {
        "talks/__init__.py": "",
        "talks/models.py": ("from django.db import models\n\n\nclass Talk(models.Model):\n    def get_absolute_url(self):\n"
                            "        return '/t'\n\n    def link(self):\n        return self.get_absolute_url()\n")})
    assert "Django installs" not in (answer(store, "talks/models.py", "self.get_absolute_url")["note"] or "")


def test_a_relation_with_a_related_name_that_is_not_a_literal_may_write_any_name(tmp_path):
    store = index(tmp_path, {
        "shelves/__init__.py": "",
        "shelves/models.py": (
            "from django.db import models\n\n\nclass Library(models.Model):\n    def tidy(self):\n        return 1\n\n"
            "    def run(self):\n        return self.tidy()\n\n\nclass Book(models.Model):\n"
            "    library = models.ForeignKey(Library, on_delete=models.CASCADE, related_name=NAME)\n")})
    assert "Django installs" in answer(store, "shelves/models.py", "self.tidy")["note"]


def test_a_relation_that_hides_its_accessor_writes_nothing(tmp_path):
    store = index(tmp_path, {
        "shelves/__init__.py": "",
        "shelves/models.py": (
            "from django.db import models\n\n\nclass Library(models.Model):\n    def book_set(self):\n        return 1\n\n"
            "    def run(self):\n        return self.book_set()\n\n\nclass Book(models.Model):\n"
            "    library = models.ForeignKey(Library, on_delete=models.CASCADE, related_name='+')\n")})
    assert "Django installs" not in (answer(store, "shelves/models.py", "self.book_set")["note"] or "")


# a metaclass that leaves self no instance --------------------------------------------------------------------------------
@pytest.mark.parametrize("file, callee", [("urlmetas/models.py", "self.slug_text"), ("metas/models.py", "self.target"),
                                          ("urlmetas/models.py", "self.code")])
def test_a_call_through_self_of_a_class_made_by_a_metaclass_that_rewrites_the_namespace_is_held(case_store, file, callee):
    rows = [dict(r) for r in case_store.db.execute(
        "SELECT * FROM edges WHERE tier = 'saved' AND kind = 'calls' AND file = ? AND name = ?", (file, callee))]
    assert rows and all(held(row) for row in rows), rows
    assert any("metaclass" in (row["note"] or "") or "is not shown to be an instance" in (row["note"] or "") for row in rows), rows


def test_a_class_made_by_type_alone_keeps_self_certain(case_store):
    assert certain(answer(case_store, "metas/models.py", "self.finish"))


def test_the_django_model_base_and_abc_leave_self_certain(tmp_path):
    store = index(tmp_path, {
        "meta/__init__.py": "",
        "meta/models.py": (
            "import abc\n\nfrom django.db import models\n\n\nclass Shape(abc.ABC):\n    def area(self):\n        return 0\n\n"
            "    def report(self):\n        return self.area()\n\n\nclass Pet(models.Model):\n    def noise(self):\n"
            "        return 1\n\n    def speak(self):\n        return self.noise()\n")})
    for callee in ("self.area", "self.noise"):
        assert certain(answer(store, "meta/models.py", callee)) or "written:" in (answer(store, "meta/models.py", callee)["note"] or "")


def test_a_class_of_a_packages_test_module_is_read_for_its_metaclass_and_keeps_self_certain(tmp_path):
    django = {**PLUGIN_DJANGO, "django/test/__init__.py": "from django.test.testcases import TestCase\n",
              "django/test/testcases.py": "import unittest\n\n\nclass TestCase(unittest.TestCase):\n    pass\n"}
    store = index(tmp_path, {
        "pets/__init__.py": "",
        "pets/tests.py": ("from django.test import TestCase\n\n\nclass PetTest(TestCase):\n    def helper(self):\n"
                          "        return 1\n\n    def test_it(self):\n        return self.helper()\n")}, django=django)
    assert certain(answer(store, "pets/tests.py", "self.helper"))


def test_a_class_below_a_package_class_that_names_a_test_module_class_keeps_self_certain(tmp_path):
    django = {**PLUGIN_DJANGO, "django/test/__init__.py": "from django.test.testcases import TestCase\n",
              "django/test/testcases.py": "import unittest\n\n\nclass TestCase(unittest.TestCase):\n    pass\n"}
    webby = {"webby/__init__.py": "from django.test import TestCase\n\n\nclass WebTest(TestCase):\n    pass\n"}
    store = index(tmp_path, {
        "pets/__init__.py": "",
        "pets/tests.py": ("from webby import WebTest\n\n\nclass PetTest(WebTest):\n    def helper(self):\n"
                          "        return 1\n\n    def test_it(self):\n        return self.helper()\n")},
                  django=django, packages=(("webby", "1.0", webby),))
    assert certain(answer(store, "pets/tests.py", "self.helper"))


def test_a_class_of_a_packages_test_module_with_a_metaclass_that_rewrites_the_namespace_holds_self(tmp_path):
    shiny = {"shiny/__init__.py": "", "shiny/test/__init__.py": (
        "class Meta(type):\n    def __new__(mcs, name, bases, attrs):\n        return super().__new__(mcs, name, bases, attrs)\n\n\n"
        "class Base(metaclass=Meta):\n    pass\n")}
    store = index(tmp_path, {
        "pets/__init__.py": "",
        "pets/models.py": ("from shiny.test import Base\n\n\nclass Pet(Base):\n    def helper(self):\n        return 1\n\n"
                           "    def run(self):\n        return self.helper()\n")}, packages=(("shiny", "1.0", shiny),))
    assert overridable(answer(store, "pets/models.py", "self.helper"))


# the case, run -------------------------------------------------------------------------------------------------------------
def django_python():
    found = os.environ.get("CONTEXTCLOUD_DJANGO_PYTHON")
    return found if found and Path(found).exists() else None


@pytest.mark.skipif(django_python() is None, reason="set CONTEXTCLOUD_DJANGO_PYTHON to a Python with Django and urlman")
def test_each_held_site_of_the_case_ran_another_method_than_the_one_certified_before(tmp_path):
    """Runs the case and reads what each exercise printed: the method that ran is the class that printed it. The sites the
    review found are the ones where that class is not the one Jedi named."""
    root = tmp_path / "ws"
    shutil.copytree(CASE, root, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    ran = subprocess.run([django_python(), "-B", str(root / "run_checks.py")], cwd=root, capture_output=True, text=True,
                         timeout=300, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    assert ran.returncode == 0, ran.stderr
    printed = dict(line.split(" ", 1) for line in ran.stdout.splitlines() if " " in line)
    # state: the choices display replaced Base.get_state_display; next: the date field's accessor replaced Dated's
    assert printed["state"] == "B" and printed["child_state"] == "B"
    assert printed["next"].startswith("Day object")
    assert printed["link"] == "/override/1" and printed["talk_link"] == "/override/1"
    assert printed["books"].startswith("TypeError")
    assert printed["router"] == "metas.Page.target"
    assert printed["public"].endswith("urlmetas.Event.slug_text")


def test_a_class_whose_namespace_binds_other_names_and_has_one_base_runs_the_base_definition(tmp_path):
    store = index(tmp_path, {
        "shapes.py": ("class Shape:\n    def area(self):\n        return 0\n\n    def report(self):\n        return self.area()\n\n\n"
                      "Odd = type('Odd', (Shape,), {'volume': 1})\n"),
    })
    assert certain(answer(store, "shapes.py", "self.area"))
