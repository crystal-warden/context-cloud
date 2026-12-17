"""What `reaches` says of `Model.objects.get(...)`: the model's constructor runs, and Django's code that runs it is
outside the project, so no call names it (contextcloud/model_builds.py).

One small shop with models of each kind and a view for each way of reaching them. The framework is the hand written
stand-in installed outside the project root. The checks are that the constructor is `certain` only where the manager and
the building are proved, that everything else stays `unknown` with a sentence that says what is true, that a class passed
as an argument keeps the sentence for a value handed on, and that a function that builds nothing reads as it did."""
import io
import json
from contextlib import redirect_stdout

import pytest

from contextcloud import cli
from contextcloud.indexer import Indexer
from contextcloud.store import Store

from fakeenv import install
from test_unwrap import DJANGO

SHORTCUTS = {**DJANGO, "django/shortcuts.py": "def render(request, template, context=None):\n    return template\n"}

SITE = {
    "shop/__init__.py": "",
    "shop/models.py": '''from django.db import models
from django.db.models import Manager


class Plain(models.Model):
    name = models.CharField()


class Sub(Plain):
    extra = models.CharField()


class Made(models.Model):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)


class Declared(models.Model):
    objects = Manager()


class Scoped(models.Manager):
    def get_queryset(self):
        return super().get_queryset()


class Hidden(models.Model):
    objects = Scoped()


class Loaded(models.Model):
    @classmethod
    def from_db(cls, db, field_names, values):
        return None


class Fresh(models.Model):
    def __new__(cls, *args, **kwargs):
        return super().__new__(cls)


class Tracker(type):
    pass


class Tracked(models.Model, metaclass=Tracker):
    pass


class Patched(models.Model):
    pass


class Quiet(models.Model):
    pass
''',
    "shop/patches.py": '''from shop.models import Patched


def swap(db, names, values):
    return None


Patched.from_db = swap
''',
    "shop/views.py": '''from django.shortcuts import render

from shop.models import Declared, Fresh, Hidden, Loaded, Made, Patched, Plain, Sub, Tracked


def plain(request):
    return Plain.objects.get(id=1)


def sub(request):
    return Sub.objects.get(id=1)


def made(request):
    return Made.objects.get(id=1)


def declared(request):
    return Declared.objects.get(id=1)


def hidden(request):
    return Hidden.objects.get(id=1)


def loaded(request):
    return Loaded.objects.get(id=1)


def fresh(request):
    return Fresh.objects.get(id=1)


def tracked(request):
    return Tracked.objects.get(id=1)


def patched(request):
    return Patched.objects.get(id=1)


def filtered(request):
    return Plain.objects.filter(id=1).get()


def values(request):
    return Plain.objects.values("name").get(id=1)


def passed(request):
    return render(request, "x.html", Hidden)


def stored(request):
    kinds = [Hidden]
    return render(request, "x.html", kinds)


def quiet(request):
    return 1
''',
}


@pytest.fixture(scope="module")
def index(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("builds")
    site = tmp / "site-packages"
    install(site, "Django", "6.1.3", SHORTCUTS)
    root = tmp / "ws"
    for relative, text in SITE.items():
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_text(text)
    store = Store(tmp / "index.sqlite")
    Indexer(root, store, sys_path=(str(site),)).index_all()
    store.db.commit()
    store.close()
    return tmp / "index.sqlite"


def run(index, function, protected, *flags):
    out = io.StringIO()
    with redirect_stdout(out):
        assert cli.main(["reaches", function, "--protected", protected, "--index", str(index), *flags]) == 0
    return out.getvalue()


def answer(index, view, model, *flags):
    return json.loads(run(index, f"shop.views.{view}", f"shop.models.{model}", "--json", *flags))


@pytest.mark.parametrize("view, model", [
    ("plain", "Plain"), ("sub", "Sub"), ("made", "Made"), ("declared", "Declared"),
])
def test_a_get_on_a_proved_default_manager_certainly_builds_the_model(index, view, model):
    found = answer(index, view, model)
    assert found["certainty"] == "certain" and found["reason"] is None
    assert found["path"][0] == f"shop.views.{view}" and found["path"][-1] == f"shop.models.{model}"
    assert found["reason_witness"] is None


@pytest.mark.parametrize("view, model, reason", [
    ("hidden", "Hidden", "function_value"),     # a manager that overrides get_queryset: the queryset is not proved
    ("loaded", "Loaded", "function_value"),     # from_db is the model's own
    ("fresh", "Fresh", "function_value"),       # __new__ is the model's own and may return another object
    ("tracked", "Tracked", "function_value"),   # a metaclass may build otherwise
    ("patched", "Patched", "function_value"),   # from_db is written from outside
    ("filtered", "Plain", "function_value"),    # the receiver is not `Plain.objects` alone
    ("values", "Plain", "function_value"),      # values() yields dicts, not models
])
def test_a_get_that_is_not_proved_to_build_the_model_stays_unknown(index, view, model, reason):
    found = answer(index, view, model)
    assert (found["certainty"], found["reason"]) == ("unknown", reason), found["path"]


def test_a_get_does_not_reach_a_model_it_does_not_name(index):
    for model, reason in (("Hidden", "outside_call"), ("Quiet", "outside_call"), ("Made", "special_method")):
        found = answer(index, "plain", model)
        assert (found["certainty"], found["reason"]) == ("unknown", reason), model


def test_a_receiver_class_is_said_as_the_class_outside_code_builds(index):
    text = " ".join(run(index, "shop.views.hidden", "shop.models.Hidden").split())
    assert ("Hidden.objects.get, outside code, may build Hidden objects, so models.Hidden.__init__ may run "
            "(views.py:") in text
    assert "hands on" not in text
    long = run(index, "shop.views.hidden", "shop.models.Hidden", "--long")
    assert "class built by outside code: Hidden (shop.models.Hidden.__init__)" in long
    assert "value handed on" not in long
    assert "may be run by: Hidden.objects.get at shop/views.py:" in long
    witness = answer(index, "hidden", "Hidden")["reason_witness"]
    assert witness["role"] == "receiver" and witness["value"] == "Hidden"
    assert witness["run_by"]["call"] == "Hidden.objects.get"


@pytest.mark.parametrize("view", ["passed", "stored"])
def test_a_class_passed_or_stored_keeps_the_sentence_for_a_value_handed_on(index, view):
    text = " ".join(run(index, f"shop.views.{view}", "shop.models.Hidden").split())
    assert f"views.{view} hands on Hidden as a value at views.py:" in text
    assert "may build" not in text
    long = run(index, f"shop.views.{view}", "shop.models.Hidden", "--long")
    assert "value handed on: Hidden (shop.models.Hidden.__init__)" in long
    witness = answer(index, view, "Hidden")["reason_witness"]
    assert witness["role"] == "value" and witness["run_by"]["call"] == "render"


def test_a_function_that_builds_no_model_is_as_it_was(index):
    found = answer(index, "quiet", "Plain")
    assert (found["certainty"], found["reason"]) == ("unknown", "outside_call")
    assert found["path"] == []
