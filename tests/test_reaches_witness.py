"""What `reaches` says when it reads `unknown` for a function handed on as a value or run without being named.

A small site with a model, a view that reads it and a view that does not. The framework is a hand written stand-in
installed outside the project root. The checks are that `--long` names the value, the call and the place, that the
sentence matches the direction asked, that a direct use is said before the unknown, and that no verdict moved."""
import io
import json
from contextlib import redirect_stdout
from pathlib import Path

import pytest

from contextcloud import cli
from contextcloud.indexer import Indexer
from contextcloud.store import Store

from fakeenv import install
from test_unwrap import DJANGO

SHORTCUTS = {**DJANGO, "django/shortcuts.py": "def render(request, template, context=None):\n    return template\n"}

SITE = {
    "notes/__init__.py": "",
    "notes/models.py": ("from django.db import models\n\n\nclass Scoped(models.Manager):\n"
                        "    def get_queryset(self):\n        return super().get_queryset()\n\n\n"
                        "class Entry(models.Model):\n    objects = Scoped()\n"
                        "    text = models.CharField()\n\n    def __str__(self):\n        return self.text\n"),
    "notes/views.py": ("from django.shortcuts import render\n\nfrom notes.models import Entry\n\n\n"
                       "def front(request):\n    return render(request, 'front.html')\n\n\n"
                       "def detail(request, entry_id):\n    found = Entry.objects.get(id=entry_id)\n"
                       "    return render(request, 'detail.html', {'entry': found})\n"),
    "notes/plain.py": ("class Report:\n    def __str__(self):\n        return 'report'\n\n\n"
                       "def make():\n    return 1\n"),
}

PROTECTED = "notes.models.Entry"


@pytest.fixture
def index(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    site = tmp_path / "site-packages"
    install(site, "Django", "6.1.3", SHORTCUTS)
    root = tmp_path / "ws"
    for relative, text in SITE.items():
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_text(text)
    store = Store(tmp_path / "index.sqlite")
    Indexer(root, store, sys_path=(str(site),)).index_all()
    store.db.commit()
    store.close()
    return tmp_path / "index.sqlite"


def run(index, function, *flags, protected=PROTECTED):
    out = io.StringIO()
    with redirect_stdout(out):
        assert cli.main(["reaches", function, "--protected", protected, "--index", str(index), *flags]) == 0
    return out.getvalue()


def run_json(index, function, *flags, protected=PROTECTED):
    return json.loads(run(index, function, "--json", *flags, protected=protected))


def test_long_names_the_class_the_call_and_the_place_for_a_class_read_as_a_receiver(index):
    text = run(index, "notes.views.detail", "--long")
    assert "because  function_value" in text
    assert "function: notes.views.detail" in text
    assert "class built by outside code: Entry (notes.models.Entry.__init__)" in text
    assert "handed at: notes/views.py:11:" in text
    assert "may be run by: Entry.objects.get at notes/views.py:11:" in text
    assert "(--long for the full witness)" not in text


def test_a_special_method_is_said_in_the_direction_asked(index):
    forward = " ".join(run(index, "notes.views.front").split())
    assert "because special_method" in forward
    assert "Protected code may run this function" not in forward
    assert "models.Entry.__str__ may run without being named, for example when render at views.py:7, " \
           "a call to outside code, formats an object." in forward
    reverse = run_json(index, "notes.plain.Report.__str__", "--reverse", protected="notes.plain.make")
    assert reverse["reason"] == "special_method"
    assert reverse["reason_text"].startswith("Protected code may run this function without naming it")
    assert reverse["reason_witness"] is None


def test_long_lists_the_witness_of_a_special_method(index):
    text = run(index, "notes.views.front", "--long")
    assert "function: notes.models.Entry.__str__" in text
    assert "may be run by: render at notes/views.py:7:" in text


def test_a_direct_use_is_said_before_the_unknown(index):
    text = run(index, "notes.views.detail")
    first = text.split("\n\n")[1]
    assert first.startswith("views.detail uses models.Entry directly: views.py:11")
    assert "Entry.objects.get(id=entry_id)" in first
    assert text.index("uses models.Entry directly") < text.index("because")


def test_no_direct_use_is_said_plainly(index):
    text = run(index, "notes.views.front")
    assert "views.front does not name or call models.Entry; the unknown comes from" in text.replace("\n    ", " ")


def test_json_carries_the_witness_and_the_direct_list(index):
    detail = run_json(index, "notes.views.detail")
    witness = detail["reason_witness"]
    assert witness["reason"] == "function_value" and witness["function"] == "notes.views.detail"
    assert witness["value"] == "Entry" and witness["handed"] == "notes.models.Entry.__init__"
    assert (witness["at"]["file"], witness["at"]["line"]) == ("notes/views.py", 11)
    assert witness["run_by"]["call"] == "Entry.objects.get" and witness["run_by"]["kind"] == "outside_call"
    assert [d["line"] for d in detail["direct"]] == [11]
    assert detail["direct"][0]["text"] == "found = Entry.objects.get(id=entry_id)"
    front = run_json(index, "notes.views.front")
    assert front["direct"] == []
    assert front["reason_witness"]["reason"] == "special_method"
    assert front["reason_witness"]["function"] == "notes.models.Entry.__str__"
    assert front["reason_witness"]["run_by"]["call"] == "render"
    assert not front["reason_text"].startswith("Protected code may run")


def test_the_verdicts_are_the_ones_the_walk_computed_before_the_witness_was_kept(index):
    """Read from the walk as it was before the witness and the direct list were added."""
    expected = [
        ("notes.views.front", (), "unknown", "special_method"),
        ("notes.views.detail", (), "unknown", "function_value"),
        ("notes.models.Entry.__str__", (), "unknown", "function_value"),
        ("notes.views.front", ("--reverse",), "unknown", "outside_call"),
        ("notes.views.detail", ("--reverse",), "unknown", "outside_call"),
        ("notes.models.Entry.__str__", ("--reverse",), "certain", None),
    ]
    for function, flags, certainty, reason in expected:
        out = run_json(index, function, *flags)
        assert (out["certainty"], out["reason"]) == (certainty, reason), (function, flags)
        assert out["path"] == ([function] if certainty == "certain" else [])
    reverse = run_json(index, "notes.views.front", "--reverse")
    assert reverse["direction"] == "reverse" and reverse["direct"] == [] and reverse["reason_witness"] is None
