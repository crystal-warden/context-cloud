"""Calls to a model's own methods that were certain and ran another class's method, and the rules that keep them from being certain.

Each case is a small workspace written here, never taken from an application. The causes are a model that gives each
row it loads the class its kind column names (`__class__` assigned in `from_db`), so a receiver typed as one subclass is
an instance of its sibling, and a relation that an abstract model names by a bare string (`ForeignKey("Employer")`),
which each concrete model resolves in its own app while Jedi's plugin reads it in the base's module. The managers of
`django-scopes`, the permission base of `rules`, `hierarkey`'s class decorator, a property or a field a subclass binds
again and a generic relation gave no certain and wrong call in `tests/model_methods_case` and are not covered here.
"""
import sqlite3

import pytest

from contextcloud import relatedmanagers, unwrap
from contextcloud.indexer import Indexer
from contextcloud.store import Store

from fakeenv import install
from test_unwrap import DJANGO

# Django's model base class carries the metaclass Jedi's plugin recognises by its name and module, which is what makes it
# read a model's fields.
PLUGIN_DJANGO = {**DJANGO, "django/db/models/base.py": "class ModelBase(type):\n    pass\n\n\nclass Model(metaclass=ModelBase):\n    pass\n"}


def index(tmp_path, files, django=PLUGIN_DJANGO, packages=()):
    site = tmp_path / "site-packages"
    install(site, "Django", "6.1.3", django)
    for name, version, text in packages:
        install(site, name, version, text)
    root = tmp_path / "ws"
    for name, text in files.items():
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


def kept(row):
    """Not held by the rule under test: a workspace that imports Django has code the reflection allowlist does not read, so a
    call through an attribute is held by `attributewrites` whatever this rule says, and the note says which rule held it."""
    return certain(row) or (row["note"] or "").startswith("written:")


SHAPES = {
    "shapes/__init__.py": "",
    "shapes/models.py": (
        "class Shape:\n    def area(self):\n        return 0\n\n\nclass Circle(Shape):\n    def area(self):\n        return 3\n\n\n"
        "class Square(Shape):\n    def area(self):\n        return 4\n"),
    "shapes/use.py": "from shapes.models import Square\n\n\ndef measure():\n    return Square().area()\n",
}
REBUILDING = {
    "shapes/models.py": (
        "class Shape:\n    def area(self):\n        return 0\n\n    def from_row(self, row):\n        instance = row.load()\n"
        "        instance.__class__ = {'circle': Circle, 'square': Square}[row.kind]\n        return instance\n\n\n"
        "class Circle(Shape):\n    def area(self):\n        return 3\n\n\n"
        "class Square(Shape):\n    def area(self):\n        return 4\n"),
}


def test_a_class_with_no_rebuilt_instance_is_certain(tmp_path):
    store = index(tmp_path, SHAPES)
    assert certain(answer(store, "shapes/use.py", "Square().area"))


def test_a_method_of_a_class_whose_instances_change_class_is_not_certain_through_a_typed_receiver(tmp_path):
    store = index(tmp_path, {**SHAPES, **REBUILDING})
    row = answer(store, "shapes/use.py", "Square().area")
    assert row["resolution"] == "unknown" and row["note"].startswith("overridable"), row
    assert "shapes/models.py:7" in row["note"] and "shapes.models.Circle binds area" in row["note"], row["note"]


def test_a_rebuilt_class_that_no_other_class_binds_a_name_of_stays_certain(tmp_path):
    files = {**SHAPES, **REBUILDING,
             "shapes/models.py": REBUILDING["shapes/models.py"] + "\n\nclass Perimeter(Shape):\n    def edge(self):\n        return 1\n",
             "shapes/use.py": SHAPES["shapes/use.py"].replace("Square", "Perimeter").replace(".area", ".edge")}
    store = index(tmp_path, files)
    assert certain(answer(store, "shapes/use.py", "Perimeter().edge"))


BARE = {
    "shared/__init__.py": "",
    "shared/models.py": (
        "from django.db import models\n\n\nclass Employer(models.Model):\n    def describe(self):\n        return 'shared'\n\n\n"
        "class Reference(models.Model):\n    target = models.ForeignKey('Employer', on_delete=models.CASCADE)\n\n"
        "    class Meta:\n        abstract = True\n\n    def label(self):\n        return self.target.describe()\n\n\n"
        "class Pointer(models.Model):\n    employer = models.ForeignKey(Employer, on_delete=models.CASCADE)\n\n"
        "    class Meta:\n        abstract = True\n\n    def label(self):\n        return self.employer.describe()\n"),
}
OTHER_APP = {
    "catalog/__init__.py": "",
    "catalog/models.py": (
        "from django.db import models\nfrom shared.models import Pointer, Reference\n\n\nclass Employer(models.Model):\n"
        "    def describe(self):\n        return 'catalog'\n\n\nclass Contract(Reference):\n    pass\n\n\n"
        "class Lease(Pointer):\n    pass\n"),
}
SAME_APP = {
    "shared/more.py": ("from shared.models import Reference\n\n\nclass Deal(Reference):\n    pass\n"),
}


def test_a_relation_an_abstract_base_names_by_a_bare_string_is_certain_when_every_heir_is_in_its_app(tmp_path):
    store = index(tmp_path, {**BARE, **SAME_APP})
    assert kept(answer(store, "shared/models.py", "self.target.describe"))


def test_a_relation_an_abstract_base_names_by_a_bare_string_is_not_certain_when_a_model_of_another_app_inherits_it(tmp_path):
    store = index(tmp_path, {**BARE, **OTHER_APP})
    row = answer(store, "shared/models.py", "self.target.describe")
    assert row["resolution"] == "unknown" and row["note"].startswith("relation:"), row
    assert "catalog.models.Contract" in row["note"] and "shared.models.Reference" in row["note"], row["note"]


def test_a_relation_an_abstract_base_names_by_its_class_is_certain_in_every_app(tmp_path):
    store = index(tmp_path, {**BARE, **OTHER_APP})
    assert kept(answer(store, "shared/models.py", "self.employer.describe"))


def test_a_note_of_this_rule_goes_when_no_model_of_another_app_inherits_the_base(tmp_path):
    store = index(tmp_path, {**BARE, **OTHER_APP, **HELD})
    assert answer(store, "shared/models.py", "self.target.describe")["note"].startswith("relation:")
    assert answer(store, "shared/held.py", "mine.target.describe")["note"].startswith("relation:")
    (tmp_path / "ws" / "catalog" / "models.py").write_text(
        OTHER_APP["catalog/models.py"].replace("class Contract(Reference)", "class Contract(models.Model)"))
    from contextcloud.indexer import Indexer as Again
    site = tmp_path / "site-packages"
    Again(tmp_path / "ws", store, sys_path=(str(site),)).index_all()
    row = answer(store, "shared/models.py", "self.target.describe")
    assert not (row["note"] or "").startswith("relation:"), row
    row = answer(store, "shared/held.py", "mine.target.describe")
    assert kept(row), row


HELD = {
    "shared/held.py": (
        "from django.db import models\nfrom shared.models import Employer, Pointer, Reference\n\n\n"
        "def other_label(item: Reference):\n    return item.target.describe()\n\n\n"
        "def named_label(item: Reference):\n    target = item.target\n    return target.describe()\n\n\n"
        "def unpacked_label(item: Reference):\n    first, second = item.target, item.target\n    return first.describe()\n\n\n"
        "def queried_label(items: 'models.QuerySet[Reference]'):\n    return items.first().target.describe()\n\n\n"
        "def looped_label(items: 'list[Reference]'):\n    for item in items:\n        return item.target.describe()\n\n\n"
        "def made_label():\n    return Employer().describe()\n\n\n"
        "def class_label():\n    return Employer.describe(Employer())\n\n\n"
        "def class_relation_label(item: Pointer):\n    return item.employer.describe()\n\n\n"
        "class Held(Reference):\n    class Meta:\n        abstract = True\n\n"
        "    def compare(self, other: Reference):\n        return other.target.describe()\n\n"
        "    def local(self):\n        mine = self\n        return mine.target.describe()\n\n"
        "    def own_named(self):\n        target = self.target\n        return target.describe()\n"),
}
BARE_FLOWS = (("shared/held.py", "item.target.describe"), ("shared/held.py", "target.describe"),
              ("shared/held.py", "first.describe"), ("shared/held.py", "items.first().target.describe"),
              ("shared/held.py", "other.target.describe"), ("shared/held.py", "mine.target.describe"))
# the receiver of these is an element of a tuple unpacked from relation reads, and what `QuerySet.first` returns: not shown
# to be a call of a class (store.through_unproved_receiver), so they are unknown as `receiver` and not as `relation`
UNPROVED_FLOWS = (("shared/held.py", "first.describe"), ("shared/held.py", "items.first().target.describe"))
BARE_KEPT = (("shared/held.py", "Employer().describe"), ("shared/held.py", "Employer.describe"),
             ("shared/held.py", "item.employer.describe"))


@pytest.fixture(scope="module")
def held_in_another_app(tmp_path_factory):
    with pytest.MonkeyPatch.context() as patch:
        tmp_path = tmp_path_factory.mktemp("held")
        patch.setenv("HOME", str(tmp_path / "home"))
        patch.setenv("CONTEXTCLOUD_CACHE", str(tmp_path / "cache"))
        yield index(tmp_path, {**BARE, **OTHER_APP, **HELD})


def test_a_bare_relation_read_through_another_object_is_not_certain(held_in_another_app):
    for file, name in BARE_FLOWS:
        rows = [dict(r) for r in held_in_another_app.db.execute(
            "SELECT * FROM edges WHERE tier = 'saved' AND kind = 'calls' AND file = ? AND name = ?", (file, name))]
        assert rows, (file, name)
        for row in rows:
            if (file, name) in UNPROVED_FLOWS:
                assert row["resolution"] == "unknown" and row["note"].startswith("receiver:"), row
                continue
            assert row["resolution"] == "unknown" and row["note"].startswith("relation:"), row
            assert "catalog.models.Contract" in row["note"] and "shared.models.Reference" in row["note"], row["note"]


def test_a_call_that_does_not_read_the_bare_relation_stays_certain(held_in_another_app):
    for file, name in BARE_KEPT:
        assert kept(answer(held_in_another_app, file, name)), (file, name)


def test_a_bare_relation_read_through_another_object_is_certain_when_every_heir_is_in_its_app(tmp_path):
    store = index(tmp_path, {**BARE, **SAME_APP, **HELD})
    for file, name in BARE_FLOWS + BARE_KEPT:
        rows = [dict(r) for r in store.db.execute(
            "SELECT * FROM edges WHERE tier = 'saved' AND kind = 'calls' AND file = ? AND name = ?", (file, name))]
        if (file, name) in UNPROVED_FLOWS:
            assert rows and all(row["resolution"] == "unknown" for row in rows), (file, name, rows)
            continue
        assert rows and all(kept(row) for row in rows), (file, name, rows)


def test_the_reverse_accessor_of_a_bare_name_in_an_abstract_base_is_on_the_heir_apps_model(tmp_path):
    store = index(tmp_path, {**BARE, **OTHER_APP})
    context = unwrap._Context(store.db, "saved", str(tmp_path / "ws"))
    holders = {a.holder for a in relatedmanagers.table(context).by_name.get("contract_set", [])}
    assert holders == {"catalog.models.Employer"}, holders


FIELDS_WITH_CLEAN = {**PLUGIN_DJANGO, "django/db/models/fields/__init__.py": (
    "class Field:\n    def __init__(self, *a, **k):\n        pass\n\n    def clean(self, value, model_instance):\n"
    "        return value\n\n\nclass CharField(Field):\n    pass\n")}
RULED = {
    "ruled/__init__.py": "",
    "ruled/models.py": (
        "from django.db import models\nfrom django.db.models.base import ModelBase\n\n\nclass RuledBase(ModelBase):\n    pass\n\n\n"
        "class Ruled(models.Model, metaclass=RuledBase):\n    class Meta:\n        abstract = True\n\n\n"
        "class Organizer(Ruled):\n    def clean(self):\n        return 'organizer'\n\n\n"
        "class Talk(Ruled):\n    organizer = models.ForeignKey(Organizer, on_delete=models.CASCADE)\n\n"
        "    def check_organizer(self):\n        return self.organizer.clean()\n\n\n"
        "class Plain(models.Model):\n    organizer = models.ForeignKey(Organizer, on_delete=models.CASCADE)\n\n"
        "    def check_organizer(self):\n        return self.organizer.clean()\n"),
}


def test_a_method_called_on_a_field_of_a_model_with_a_metaclass_of_its_own_is_not_certain_as_the_fields(tmp_path):
    store = index(tmp_path, RULED, FIELDS_WITH_CLEAN)
    rows = [dict(r) for r in store.db.execute(
        "SELECT * FROM edges WHERE tier = 'saved' AND kind = 'calls' AND name = 'self.organizer.clean' ORDER BY line")]
    assert len(rows) == 2, rows
    ruled, plain = rows
    assert ruled["resolution"] == "unknown" and ruled["note"].startswith("descriptor"), ruled
    assert "field class django.db.models.fields.Field" in ruled["note"], ruled["note"]
    # a model whose metaclass is Django's own is typed by Jedi's plugin, so the call runs the related model's method
    assert kept(plain) and plain["raw_target"] == "ruled.models.Organizer.clean", plain


THIRD_PARTY = (("thirdfield", "1.0", {
    "thirdfield/__init__.py": (
        "from django.db.models import CharField, ForeignKey\n\n\nclass HostKey(ForeignKey):\n"
        "    def clean(self, value, model_instance):\n        return value\n\n\nclass Label(CharField):\n    pass\n")}),)
FLOWS = {
    "ruled/__init__.py": "",
    "ruled/models.py": (
        "from django.db import models\nfrom django.db.models.base import ModelBase\nfrom django.db.models.fields import Field\n"
        "from thirdfield import HostKey, Label\n\n\n"
        "class RuledBase(ModelBase):\n    pass\n\n\n"
        "class Ruled(models.Model, metaclass=RuledBase):\n    class Meta:\n        abstract = True\n\n\n"
        "class Organizer(Ruled):\n    def clean(self):\n        return 'organizer'\n\n\n"
        "class OwnKey(models.ForeignKey):\n    def clean(self, value, model_instance):\n        return value\n\n\n"
        "class PlainKey(models.ForeignKey):\n    pass\n\n\n"
        "class Talk(Ruled):\n"
        "    organizer = models.ForeignKey(Organizer, on_delete=models.CASCADE)\n"
        "    own = OwnKey(Organizer, on_delete=models.CASCADE)\n"
        "    plain = PlainKey(Organizer, on_delete=models.CASCADE)\n"
        "    host = HostKey(Organizer, on_delete=models.CASCADE)\n"
        "    label = Label(max_length=5)\n"
        "    hosts = models.ManyToManyField(Organizer)\n\n"
        "    def named(self):\n        organizer = self.organizer\n        return organizer.clean()\n\n"
        "    def unpacked(self):\n        first, second = self.organizer, self.organizer\n        return first.clean()\n\n"
        "    def walrus(self):\n        if (found := self.organizer) is not None:\n            return found.clean()\n\n"
        "    def looped(self):\n        for each in (self.organizer,):\n            return each.clean()\n\n"
        "    def over_hosts(self):\n        return [each.clean() for each in self.hosts.all()]\n\n"
        "    def passed(self):\n        return clean_it(self.organizer)\n\n"
        "    def workspace_key(self):\n        return self.own.clean()\n\n"
        "    def plain_key(self):\n        return self.plain.clean()\n\n"
        "    def package_key(self):\n        return self.host.clean()\n\n"
        "    def package_field(self):\n        label = self.label\n        return label.clean('a', None)\n\n\n"
        "def clean_it(thing):\n    return thing.clean()\n"),
}
FIELD_OBJECTS = {
    "fields/__init__.py": "",
    "fields/models.py": (
        "from django.db import models\nfrom django.db.models.fields import Field\n\n\n"
        "class Shouting(models.CharField):\n    def shout(self):\n        return self.clean('ab', None)\n\n"
        "    def again(self):\n        return super().clean('ab', None)\n\n\n"
        "def made():\n    return models.CharField(max_length=3).clean('a', None) + Shouting(max_length=3).shout()\n\n\n"
        "def named_class(field):\n    return Field.clean(field, 'a', None)\n"),
}
FIELD_FLOWS = ("named", "unpacked", "walrus", "looped", "workspace_key", "plain_key", "package_key", "package_field")


@pytest.fixture(scope="module")
def field_flows(tmp_path_factory):
    with pytest.MonkeyPatch.context() as patch:
        tmp_path = tmp_path_factory.mktemp("fields")
        patch.setenv("HOME", str(tmp_path / "home"))
        patch.setenv("CONTEXTCLOUD_CACHE", str(tmp_path / "cache"))
        yield index(tmp_path, FLOWS, FIELDS_WITH_CLEAN, THIRD_PARTY)


def calls_in(store, function, file="ruled/models.py"):
    """The calls of a file made inside a function or method, by callee."""
    return {r["name"]: dict(r) for r in store.db.execute(
        "SELECT * FROM edges WHERE tier = 'saved' AND kind = 'calls' AND file = ? AND subject LIKE ?",
        (file, f"%.{function}"))}


def test_a_field_read_into_a_name_a_tuple_a_walrus_or_a_loop_is_not_certain_as_the_field(field_flows):
    for function in FIELD_FLOWS:
        rows = [row for name, row in calls_in(field_flows, function).items() if name.endswith(".clean")]
        assert rows, function
        for row in rows:
            assert row["resolution"] == "unknown" and row["note"].startswith("descriptor"), (function, row)


def test_a_field_reached_through_a_related_manager_or_an_argument_is_never_certain_as_the_field(field_flows):
    for function in ("over_hosts", "passed"):
        for row in calls_in(field_flows, function).values():
            assert not (certain(row) and "fields" in row["target"] and row["target"].endswith("Field.clean")), row
    assert not certain(calls_in(field_flows, "clean_it")["thing.clean"])


def test_a_field_class_of_the_workspace_or_a_package_is_read_like_djangos(field_flows):
    notes = [calls_in(field_flows, function)[name]["note"] for function, name in (
        ("workspace_key", "self.own.clean"), ("package_key", "self.host.clean"))]
    assert "field class ruled.models.OwnKey" in notes[0], notes[0]
    assert "field class thirdfield.HostKey" in notes[1], notes[1]


def test_a_call_on_a_receiver_that_is_a_field_stays_certain(tmp_path):
    store = index(tmp_path, FIELD_OBJECTS, FIELDS_WITH_CLEAN)
    assert certain(calls_in(store, "shout", "fields/models.py")["self.clean"])
    assert certain(calls_in(store, "again", "fields/models.py")["super().clean"])
    made = calls_in(store, "made", "fields/models.py")
    assert certain(made["models.CharField(max_length=3).clean"]), made
    assert certain(made["Shouting(max_length=3).shout"]), made
    assert certain(calls_in(store, "named_class", "fields/models.py")["Field.clean"])
