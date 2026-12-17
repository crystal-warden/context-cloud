"""What Django calls because a template library or a settings list names it (contextcloud/djangoregistered.py).

The case under `tests/registered_case/` is a small shop project: a settings module with MIDDLEWARE and TEMPLATES, middleware of
three shapes, context processors, and template libraries in two apps, only one of them installed. The Django here is the
stand-in of `django_request_fake.py` with the template library and `MiddlewareMixin` added.
"""
import json
import shutil
import sqlite3
from pathlib import Path

import pytest

from contextcloud import cli, djangoregistered, urlconf
from contextcloud.indexer import Indexer
from contextcloud.store import Store
from django_request_fake import FAKE_DJANGO
from fakeenv import install

CASE = Path(__file__).resolve().parent / "registered_case"

DJANGO = {
    **FAKE_DJANGO,
    "django/template/__init__.py": "from django.template.library import Library\n",
    "django/template/library.py": (
        "class Library:\n    def filter(self, name=None, filter_func=None, **flags):\n        return filter_func\n\n"
        "    def tag(self, name=None, compile_function=None):\n        return compile_function\n\n"
        "    def simple_tag(self, func=None, takes_context=None, name=None):\n        return func\n\n"
        "    def inclusion_tag(self, filename, func=None, takes_context=None, name=None):\n        return func\n"),
    "django/utils/deprecation.py": (
        "class MiddlewareMixin:\n    def __init__(self, get_response):\n        self.get_response = get_response\n\n"
        "    def __call__(self, request):\n        response = self.process_request(request)\n"
        "        return self.process_response(request, response)\n"),
}


def build(tmp_path, edit=None):
    site = tmp_path / "site-packages"
    install(site, "Django", "6.1.3", DJANGO)
    root = tmp_path / "ws"
    shutil.copytree(CASE, root)
    if edit:
        edit(root)
    store = Store(tmp_path / "index.sqlite")
    Indexer(root, store, sys_path=(str(site),)).index_all()
    store.db.commit()
    return store, root


def rows(store, kind=None):
    where = f"AND kind = '{kind}'" if kind else ""
    return {(r[0], r[1]): r[2:] for r in store.db.execute(
        "SELECT kind, target, declared_by, pattern, reached FROM framework_entries WHERE tier = 'saved' "
        f"AND kind IN ({','.join('?' * len(djangoregistered.KINDS))}) {where}", djangoregistered.KINDS)}


@pytest.fixture(scope="module")
def shop(tmp_path_factory):
    store, root = build(tmp_path_factory.mktemp("registered"))
    yield store, root
    store.close()


@pytest.fixture(autouse=True)
def wide_terminal(monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")


TAGS = "bazaar.templatetags.shop_tags"


@pytest.mark.parametrize("function, kind, declared_by, name", [
    ("money", "template_filter", "filter", "money"),
    ("loud", "template_filter", "filter", "shout"),
    ("trim", "template_filter", "filter", "clip"),
    ("today", "template_tag", "simple_tag", "today"),
    ("greet", "template_tag", "simple_tag", "greeting"),
    ("basket", "template_tag", "inclusion_tag", "basket"),
    ("stamp", "template_tag", "tag", "stamp"),
    ("do_banner", "template_tag", "tag", "banner"),
    ("plain_filter", "template_filter", "filter", "plain"),
    ("compiled", "template_tag", "tag", "compiled"),
    ("in_header", "template_filter", "filter", "in_header"),
])
def test_a_registered_tag_or_filter_is_likely_under_the_name_a_template_writes(shop, function, kind, declared_by, name):
    store, _ = shop
    assert rows(store)[(kind, f"{TAGS}.{function}")] == (declared_by, name, "likely")


def test_a_function_nobody_registers_and_an_app_nobody_installs_stay_unrecorded(shop):
    store, _ = shop
    targets = {target for _kind, target in rows(store)}
    assert f"{TAGS}.not_registered" not in targets
    assert not any(target.startswith("outsider.") for target in targets)


def test_a_context_processor_is_certain_when_the_one_settings_module_names_it(shop):
    store, _ = shop
    found = rows(store, "context_processor")
    assert found == {("context_processor", "bazaar.context.cart"): ("context_processors", None, "certain")}


def test_middleware_and_the_hooks_django_calls_on_it(shop):
    store, _ = shop
    found = rows(store, "middleware")
    assert found == {("middleware", "bazaar.middleware.Timing"): ("MIDDLEWARE", None, "certain"),
                     ("middleware", "bazaar.middleware.Legacy"): ("MIDDLEWARE", None, "certain"),
                     ("middleware", "bazaar.middleware.Bare"): ("MIDDLEWARE", None, "certain"),
                     ("middleware", "bazaar.middleware.counting_factory"): ("MIDDLEWARE", None, "certain")}
    methods = {target.rsplit(".", 1)[1]: (declared, pattern, reached)
               for (_kind, target), (declared, pattern, reached) in rows(store, "middleware_method").items()
               if target.startswith("bazaar.middleware.Timing.")}
    assert methods == {"__init__": ("__init__", "bazaar.middleware.Timing", "certain"),
                       "__call__": ("__call__", "bazaar.middleware.Timing", "certain"),
                       "process_view": ("process_view", "bazaar.middleware.Timing", "certain"),
                       "process_exception": ("process_exception", "bazaar.middleware.Timing", "likely"),
                       "process_template_response": ("process_template_response", "bazaar.middleware.Timing", "likely")}


def test_a_function_factory_gets_a_row_for_the_function_it_returns(shop):
    store, _ = shop
    methods = rows(store, "middleware_method")
    assert methods[("middleware_method", "bazaar.middleware.counting_factory.middleware")] == (
        "returned_function", "bazaar.middleware.counting_factory", "certain")


def test_a_factory_with_another_return_hands_back_likely_rows(tmp_path):
    def guarded(root):
        path = root / "bazaar" / "middleware.py"
        path.write_text(path.read_text() + (
            "\n\ndef guarded_factory(get_response):\n    def middleware(request):\n        return get_response(request)\n"
            "    if get_response is None:\n        return get_response\n    return middleware\n"))
        settings = root / "bazaar" / "settings.py"
        settings.write_text(settings.read_text().replace('"bazaar.middleware.Bare",', '"bazaar.middleware.Bare",\n    "bazaar.middleware.guarded_factory",'))
    store, _ = build(tmp_path, guarded)
    methods = rows(store, "middleware_method")
    assert methods[("middleware_method", "bazaar.middleware.guarded_factory.middleware")][2] == "likely"
    assert rows(store, "middleware")[("middleware", "bazaar.middleware.guarded_factory")][2] == "certain"
    store.close()


def test_legacy_hooks_run_only_through_middleware_mixin(shop):
    store, _ = shop
    methods = rows(store, "middleware_method")
    assert methods[("middleware_method", "bazaar.middleware.Legacy.process_request")][2] == "certain"
    assert methods[("middleware_method", "bazaar.middleware.Legacy.process_response")][2] == "certain"
    assert ("middleware_method", "bazaar.middleware.Bare.process_request") not in methods
    assert not [t for _k, t in methods if t.startswith("bazaar.middleware.Unlisted")]


def test_calls_prints_each_registration_as_a_caller_of_its_own_kind(shop, capsys):
    store, _ = shop
    index = store.path
    code = cli.main(["calls", "bazaar.middleware.Timing.process_exception", "--index", str(index)])
    out = capsys.readouterr().out
    assert code == 0
    assert "registered  likely  bazaar/settings.py:8  MIDDLEWARE process_exception of bazaar.middleware.Timing  [when the view raises]" in out
    assert out.count("registered  Django calls it because a template library or a setting names it") == 1
    cli.main(["calls", f"{TAGS}.loud", "--index", str(index)])
    out = capsys.readouterr().out
    assert 'registered  likely  bazaar/templatetags/shop_tags.py:' in out and 'filter "shout"  [when a template that loads the library uses it]' in out
    assert "callers (1):" in out


def test_json_gives_the_registrations_apart_from_calls_and_routes(shop, capsys):
    store, _ = shop
    cli.main(["calls", "bazaar.context.cart", "--index", str(store.path), "--json"])
    answer = json.loads(capsys.readouterr().out)
    assert answer["callers"] == [] and answer["routes"] == []
    (registration,) = answer["registrations"]
    assert registration == {
        "file": "bazaar/settings.py", "line": 21, "module": "bazaar.settings", "declared_by": "context_processors",
        "via": "context_processor", "name": None, "class": None, "used_in": [], "certainty": "certain",
        "when": "on each render with a request",
        "why": "TEMPLATES names it in every settings module that sets context_processors, and Django calls it on each render "
               "with a request"}


def test_reaches_answers_the_same_with_the_registration_rows_removed(shop, tmp_path, capsys):
    store, _ = shop
    asked = ("reaches", "bazaar.middleware.Timing.__call__", "--protected", "bazaar.context.cart", "--json")
    cli.main([*asked, "--index", str(store.path)])
    with_rows = json.loads(capsys.readouterr().out)
    copy = tmp_path / "stripped.sqlite"
    copy.write_bytes(Path(store.path).read_bytes())
    stripped = Store(copy)
    with stripped.db:
        stripped.db.execute("DELETE FROM framework_entries")
    stripped.close()
    cli.main([*asked, "--index", str(copy)])
    assert with_rows == json.loads(capsys.readouterr().out)


def test_a_second_settings_module_that_disagrees_makes_the_entries_likely(tmp_path):
    def second(root):
        (root / "bazaar" / "settings_staging.py").write_text(
            "MIDDLEWARE = [\n    'bazaar.middleware.Timing',\n]\n"
            "TEMPLATES = [{'BACKEND': 'django.template.backends.django.DjangoTemplates', "
            "'OPTIONS': {'context_processors': ['bazaar.context.forgotten']}}]\n")
    store, _ = build(tmp_path, second)
    middleware = rows(store, "middleware")
    certainty = {target: row[2] for (kind, target), row in middleware.items()}
    assert certainty["bazaar.middleware.Legacy"] == "likely"
    # Timing is named by every settings module that sets MIDDLEWARE, so the agreement holds for it
    assert {r[2] for (k, t), r in middleware.items() if t == "bazaar.middleware.Timing"} == {"certain"}
    processors = {(row_target, reached) for (_k, row_target), (_d, _p, reached) in rows(store, "context_processor").items()}
    assert processors == {("bazaar.context.cart", "likely"), ("bazaar.context.forgotten", "likely")}
    store.close()


def test_a_statement_the_reader_cannot_follow_makes_every_entry_likely(tmp_path):
    def computed(root):
        path = root / "bazaar" / "settings.py"
        path.write_text(path.read_text() + "\nMIDDLEWARE += extra_middleware()\n")
    store, _ = build(tmp_path, computed)
    assert {row[2] for row in rows(store, "middleware").values()} == {"likely"}
    store.close()


def test_a_second_pass_rewrites_only_its_own_rows_and_leaves_the_urlconf_rows(shop):
    store, _ = shop
    before = rows(store)
    urlconf_before = store.db.execute(
        "SELECT count(*) FROM framework_entries WHERE kind IN (%s)" % ",".join("?" * len(urlconf.KINDS)), urlconf.KINDS).fetchone()
    counts = djangoregistered.apply(store.db, "saved")
    assert sum(counts.values()) == len(before) and rows(store) == before
    assert store.db.execute(
        "SELECT count(*) FROM framework_entries WHERE kind IN (%s)" % ",".join("?" * len(urlconf.KINDS)), urlconf.KINDS).fetchone() \
        == urlconf_before


def test_an_index_whose_table_limits_the_kind_gets_the_table_again_and_keeps_its_rows():
    db = sqlite3.connect(":memory:")
    db.executescript(urlconf.SCHEMA.replace("kind        TEXT NOT NULL,", "kind TEXT NOT NULL CHECK (kind IN ('include')),", 1)
                     .split("CREATE INDEX")[0])
    db.execute("INSERT INTO framework_entries (file, tier, line, kind, module, target) VALUES ('u.py', 'saved', 1, 'include', 'u', 'a')")
    urlconf.allow_kinds(db)
    db.execute("INSERT INTO framework_entries (file, tier, line, kind, module, target) VALUES ('m.py', 'saved', 2, 'middleware', 'm', 'b')")
    assert db.execute("SELECT kind FROM framework_entries ORDER BY line").fetchall() == [("include",), ("middleware",)]


def test_a_conditional_append_adds_a_likely_entry_and_leaves_the_rest_certain(tmp_path):
    def debug_toolbar(root):
        path = root / "bazaar" / "settings.py"
        path.write_text(path.read_text() + "\nif DEBUG:\n    MIDDLEWARE.append('bazaar.middleware.Unlisted')\n")
    store, _ = build(tmp_path, debug_toolbar)
    certainty = {target: row[2] for (_kind, target), row in rows(store, "middleware").items()}
    assert certainty["bazaar.middleware.Unlisted"] == "likely"
    assert {certainty[name] for name in ("bazaar.middleware.Timing", "bazaar.middleware.Legacy")} == {"certain"}
    store.close()
