"""Related managers (contextcloud/relatedmanagers.py): `topic.entry_set.order_by(...)` and a many-to-many `article.tags.add(...)`.

The case under `tests/related_case/` is a small library app: a topic and its entries (a foreign key), remarks with a
`related_name`, a hidden accessor (`related_name="+"`), tags on an article (many-to-many), a category that points to itself,
a model whose manager is its own, and two relations that share the accessor `items`. The Django here is the stand-in of
`test_unwrap.py` with the module that builds related manager classes added, written by hand with the same class and method
names (a reverse manager defines `remove` and `clear` only when the key can be null, as Django's does).
"""
import json
from pathlib import Path
import shutil

import pytest

from contextcloud.indexer import Indexer
from contextcloud.store import Store, certify_full

from fakeenv import install
from test_unwrap import DJANGO

CASE = Path(__file__).resolve().parent / "related_case"

RELATED_DESCRIPTORS = '''
def create_reverse_many_to_one_manager(superclass, rel):
    class RelatedManager(superclass):
        def get_queryset(self):
            return super().get_queryset()

        def add(self, *objs):
            pass

        def create(self, **kwargs):
            pass

        def get_or_create(self, **kwargs):
            pass

        def update_or_create(self, **kwargs):
            pass

        def set(self, objs):
            pass

        if rel.field.null:
            def remove(self, *objs):
                pass

            def clear(self):
                pass

    return RelatedManager


def create_forward_many_to_many_manager(superclass, rel, reverse):
    class ManyRelatedManager(superclass):
        def get_queryset(self):
            return super().get_queryset()

        def count(self):
            return 0

        def exists(self):
            return False

        def add(self, *objs):
            pass

        def remove(self, *objs):
            pass

        def clear(self):
            pass

        def set(self, objs):
            pass

        def create(self, **kwargs):
            pass

    return ManyRelatedManager
'''
FAKE_DJANGO = {**DJANGO, "django/db/models/fields/related_descriptors.py": RELATED_DESCRIPTORS}

QS, MGR = "django.db.models.query.QuerySet", "django.db.models.manager.BaseManager"
DESCRIPTORS = "django.db.models.fields.related_descriptors"
REVERSE = f"{DESCRIPTORS}.create_reverse_many_to_one_manager.RelatedManager"
MANY = f"{DESCRIPTORS}.create_forward_many_to_many_manager.ManyRelatedManager"
COLUMNS = "file, line, col, name, target, resolution, candidates, note, outside, dist, dist_version, target_module"


def build(tmp_path, edit=None):
    site = tmp_path / "site-packages"
    install(site, "Django", "6.1.3", FAKE_DJANGO)
    root = tmp_path / "ws"
    shutil.copytree(CASE, root)
    if edit:
        edit(root)
    store = Store(tmp_path / "index.sqlite")
    indexer = Indexer(root, store, sys_path=(str(site),))
    indexer.index_all()
    store.db.commit()
    return store, indexer, root


def read(store):
    found = {}
    for file, line, name, resolution, target, note, candidates in store.db.execute(
            "SELECT file, line, name, resolution, target, note, candidates FROM edges WHERE tier = 'saved' AND kind = 'calls'"):
        found.setdefault((file, line, name.replace("\n", "").replace(" ", "")), []).append(
            (resolution, target, note, json.loads(candidates)))
    return found


@pytest.fixture(scope="module")
def rows(tmp_path_factory):
    store, _indexer, _root = build(tmp_path_factory.mktemp("related"))
    yield store, read(store)
    store.close()


def line_of(text, file="views.py"):
    for number, line in enumerate((CASE / "library" / file).read_text().splitlines(), 1):
        if text in line:
            return number
    raise AssertionError(text)


def one(found, text, name, file="views.py"):
    entries = found[(f"library/{file}", line_of(text, file), name.replace(" ", ""))]
    assert len(entries) == 1, entries
    return entries[0]


@pytest.mark.parametrize("text, name, target", [
    ('topic.entry_set.order_by("-date_added")', "topic.entry_set.order_by", f"{QS}.order_by"),
    ("topic.entry_set.all()", "topic.entry_set.all", f"{MGR}.all"),
    ('topic.entry_set.filter(text="a").exclude', 'topic.entry_set.filter(text="a").exclude', f"{QS}.exclude"),
    ('topic.entry_set.filter(text="a").exclude', "topic.entry_set.filter", f"{QS}.filter"),
    ("tag.article_set.all()", "tag.article_set.all", f"{MGR}.all"),
    ("article.tags.filter", "article.tags.filter", f"{QS}.filter"),
    ("category.children.all()", "category.children.all", f"{MGR}.all"),
    ("topic.notes.all()", "topic.notes.all", f"{MGR}.all"),
    ("topic.bookmark_links.all()", "topic.bookmark_links.all", f"{MGR}.all"),
    ("topic.highlight_links.filter", "topic.highlight_links.filter", f"{QS}.filter"),
    ("tag.seal_set.all()", "tag.seal_set.all", f"{MGR}.all"),
])
def test_a_reverse_or_forward_accessor_on_a_typed_receiver_makes_the_querysets_method_certain(rows, text, name, target):
    _store, found = rows
    resolution, got, note, _candidates = one(found, text, name)
    assert (resolution, got) == ("semantic", target), note
    assert note.startswith("unwrapped:") and "default Manager" in note and "receiver is of class" in note


@pytest.mark.parametrize("text, name, target", [
    ("topic.entry_set.create", "topic.entry_set.create", f"{REVERSE}.create"),
    ("article.tags.add", "article.tags.add", f"{MANY}.add"),
    ("article.tags.count", "article.tags.count", f"{MANY}.count"),
    ("category.children.remove", "category.children.remove", f"{REVERSE}.remove"),
])
def test_a_method_the_related_manager_defines_itself_is_certain_under_the_closure_classs_name(rows, text, name, target):
    _store, found = rows
    resolution, got, note, _candidates = one(found, text, name)
    assert (resolution, got) == ("semantic", target), note
    assert "." + "<locals>" not in got


def test_a_receiver_of_a_method_of_the_model_is_known_from_self(rows):
    _store, found = rows
    for text, name, target in (('self.entry_set.order_by("-date_added")', "self.entry_set.order_by", f"{QS}.order_by"),
                               ("self.entry_set.filter(published=True).first", "self.entry_set.filter(published=True).first",
                                f"{QS}.first")):
        resolution, got, note, _candidates = one(found, text, name, "models.py")
        assert (resolution, got) == ("semantic", target), note
        assert "self is the first parameter" in note


def test_remove_on_a_key_not_marked_null_is_unknown_and_the_note_says_which_step_failed(rows):
    _store, found = rows
    resolution, target, note, _candidates = one(found, "topic.entry_set.remove(entry)", "topic.entry_set.remove")
    assert (resolution, target) == ("unknown", None)
    assert "entry_set is the reverse of Entry.topic (library/models.py:15)" in note
    assert "receiver is of class Topic" in note and "only when the key can be null" in note


def test_a_model_with_its_own_manager_makes_the_querysets_method_likely_with_the_candidate(rows):
    _store, found = rows
    resolution, target, note, candidates = one(found, "topic.shelves.filter", "topic.shelves.filter")
    assert (resolution, target, candidates) == ("heuristic", None, [f"{QS}.filter"])
    assert "shelves is the reverse of Shelf.topic" in note and "not proved to be the default Manager" in note


def test_an_accessor_nothing_creates_is_left_as_it_was(rows):
    _store, found = rows
    assert one(found, "topic.secret_set.all()", "topic.secret_set.all") == ("unknown", None, None, [])


def test_a_method_neither_the_queryset_nor_the_related_manager_has_is_unknown_with_the_relation_in_the_note(rows):
    _store, found = rows
    resolution, target, note, _candidates = one(found, "topic.entry_set.published()", "topic.entry_set.published")
    assert (resolution, target) == ("unknown", None)
    assert "entry_set is the reverse of Entry.topic" in note and "published is neither a QuerySet method" in note


def test_an_untyped_receiver_and_one_relation_with_that_accessor_make_the_call_likely_never_certain(rows):
    _store, found = rows
    resolution, target, note, candidates = one(found, "thing.remarks.filter", "thing.remarks.filter")
    assert (resolution, target, candidates) == ("heuristic", None, [f"{QS}.filter"])
    assert "remarks is the reverse of Remark.entry (library/models.py:20)" in note
    assert "receiver's type is not known" in note


def test_an_untyped_receiver_and_two_relations_that_run_the_same_method_are_likely_and_both_are_named(rows):
    _store, found = rows
    resolution, target, note, candidates = one(found, "thing.items.all()", "thing.items.all")
    assert (resolution, target, candidates) == ("heuristic", None, [f"{MGR}.all"])
    assert "Cart.owner" in note and "Order.buyer" in note


def test_a_receiver_of_a_class_with_no_such_relation_is_unknown_and_the_note_names_the_relation(rows):
    _store, found = rows
    resolution, target, note, _candidates = one(found, "number.entry_set.all()", "number.entry_set.all")
    assert (resolution, target) == ("unknown", None)
    assert "entry_set is the reverse of Entry.topic" in note and "receiver is of class int" in note and "not a model" in note


def test_the_fields_of_an_abstract_base_are_the_relations_of_each_concrete_model_that_inherits_them(rows):
    _store, found = rows
    _resolution, _target, note, _candidates = one(found, "topic.bookmark_links.all()", "topic.bookmark_links.all")
    assert "bookmark_links is the reverse of Bookmark.topic (library/models.py:" in note


def test_a_receiver_declared_as_a_model_that_has_no_such_relation_is_likely_because_a_subclass_may_have_it(rows):
    _store, found = rows
    resolution, target, note, candidates = one(found, "tag.entry_set.all()", "tag.entry_set.all")
    assert (resolution, target, candidates) == ("heuristic", None, [f"{MGR}.all"])
    assert "declared as Tag" in note and "none of the relations read are on" in note


def test_certifying_again_changes_nothing(rows):
    store, _found = rows
    query = f"SELECT rowid, {COLUMNS} FROM edges ORDER BY rowid"
    before = store.db.execute(query).fetchall()
    certify_full(store.db, "saved")
    assert store.db.execute(query).fetchall() == before


def test_a_save_of_the_models_moves_the_calls_of_other_files_and_equals_a_fresh_index(tmp_path):
    """The relation is read in models.py and the call is in views.py: renaming it in a save of models.py alone takes the call
    back to what it was, restoring it brings the answer back, and the rows after both saves are a fresh index's."""
    store, indexer, root = build(tmp_path)
    models = root / "library" / "models.py"
    original = models.read_text()

    def remarks_call():
        return store.db.execute("SELECT resolution, note FROM edges WHERE tier = 'saved' AND kind = 'calls' AND file = "
                                "'library/views.py' AND name = 'thing.remarks.filter'").fetchone()

    assert remarks_call()[0] == "heuristic"
    models.write_text(original.replace('related_name="remarks"', 'related_name="notes"'))
    indexer.sync_saved(["library/models.py"])
    assert remarks_call() == ("unknown", None)
    models.write_text(original)
    indexer.sync_saved(["library/models.py"])
    assert remarks_call()[0] == "heuristic"
    fresh = Store(tmp_path / "fresh.sqlite")
    Indexer(root, fresh, sys_path=(str(tmp_path / "site-packages"),)).index_all()
    fresh.db.commit()
    query = f"SELECT {COLUMNS} FROM edges WHERE tier = 'saved' AND kind = 'calls' ORDER BY file, line, col, name"
    assert store.db.execute(query).fetchall() == fresh.db.execute(query).fetchall()
    store.close()
    fresh.close()


def test_a_model_made_abstract_is_not_read_as_a_relation(tmp_path):
    def make_abstract(root):
        path = root / "library" / "models.py"
        path.write_text(path.read_text().replace(
            "class Entry(models.Model):\n", "class Entry(models.Model):\n    class Meta:\n        abstract = True\n\n"))

    store, _indexer, _root = build(tmp_path, make_abstract)
    found = read(store)
    assert one(found, "topic.entry_set.all()", "topic.entry_set.all") == ("unknown", None, None, [])
    store.close()
