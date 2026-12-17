"""Template files read as text, so a tag or filter a template uses gets real evidence (contextcloud/templateuses.py and the
modules it uses).

The case under `tests/template_case/` is a small shop project: one settings module with a TEMPLATES engine (a DIRS folder, APP_DIRS,
a named library and a builtin), views that render by a literal name, a class view, and templates that extend, include and use
tags and filters in places that always run and in places that may not. The Django here is the stand-in of
`test_django_registered.py` with `render`, the template view classes and one library of Django's own added.
"""
import json
import shutil
from pathlib import Path

import pytest

from contextcloud import cli, djangoregistered, templatetext
from contextcloud.indexer import Indexer
from contextcloud.store import Store
from fakeenv import install
from test_django_registered import DJANGO as REGISTERED_DJANGO

CASE = Path(__file__).resolve().parent / "template_case"

DJANGO = {
    **REGISTERED_DJANGO,
    "django/shortcuts.py": "def render(request, template_name, context=None, content_type=None, status=None, using=None):\n    return None\n",
    "django/template/loader.py": (
        "def get_template(template_name, using=None):\n    return None\n\n\n"
        "def select_template(template_name_list, using=None):\n    return None\n\n\n"
        "def render_to_string(template_name, context=None, request=None, using=None):\n    return ''\n"),
    "django/template/response.py": (
        "class SimpleTemplateResponse:\n    def __init__(self, template, context=None, content_type=None, status=None, charset=None,"
        " using=None, headers=None):\n        pass\n\n\n"
        "class TemplateResponse(SimpleTemplateResponse):\n    def __init__(self, request, template, context=None, content_type=None,"
        " status=None, charset=None, using=None, headers=None):\n        pass\n"),
    "django/templatetags/__init__.py": "",
    "django/templatetags/static.py": (
        "from django import template\n\nregister = template.Library()\n\n\n@register.simple_tag\ndef static(path):\n    return path\n"),
    "django/views/generic/base.py": (
        "class View:\n    @classmethod\n    def as_view(cls, **initkwargs):\n        return cls\n\n\n"
        "class TemplateResponseMixin:\n    template_name = None\n\n    def render_to_response(self, context):\n        return None\n\n"
        "    def get_template_names(self):\n        return [self.template_name]\n\n\n"
        "class TemplateView(TemplateResponseMixin, View):\n    def get(self, request):\n        return None\n"),
}


def build(tmp_path, edit=None, keep_indexer=False):
    site = tmp_path / "site-packages"
    install(site, "Django", "6.1.3", DJANGO)
    root = tmp_path / "ws"
    shutil.copytree(CASE, root)
    if edit:
        edit(root)
    store = Store(tmp_path / "index.sqlite")
    indexer = Indexer(root, store, sys_path=(str(site),))
    indexer.index_all()
    store.db.commit()
    return (store, root, indexer) if keep_indexer else (store, root)


def found(store):
    """{function name: (certainty, the templates that use it)} of the tag and filter rows."""
    result = {}
    for target, reached, used in store.db.execute(
            "SELECT target, reached, may_run FROM framework_entries WHERE tier = 'saved' AND kind IN ('template_tag', 'template_filter')"):
        read = json.loads(used)
        result.setdefault(target.rsplit(".", 1)[1], []).append((reached, read if read is None else read["used_in"]))
    return result


@pytest.fixture(scope="module")
def shop(tmp_path_factory):
    store, root = build(tmp_path_factory.mktemp("templates"))
    yield store, root
    store.close()


@pytest.fixture(autouse=True)
def wide_terminal(monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")


def edit_settings(old, new):
    def edit(root):
        path = root / "shop" / "settings.py"
        assert old in path.read_text()
        path.write_text(path.read_text().replace(old, new))
    return edit


@pytest.mark.parametrize("function", [
    "money",        # the block of a child that extends a parent
    "loud",         # the parent's block that no child replaces
    "today",
    "banner",       # the top level of a template a routed function view renders
    "inpart",       # a template included by a literal name
    "inwith",       # inside a `with`, which always runs its body
    "special_filter",   # a library the engine names, in a template a routed class view renders
    "always_on",    # a builtin, which needs no load
    "trim_from",    # `{% load name from library %}`
])
def test_a_use_that_runs_whenever_a_routed_view_renders_the_template_is_certain(shop, function):
    store, _ = shop
    (reached, used), = found(store)[function]
    assert reached == "certain" and used


@pytest.mark.parametrize("function, why", [
    ("clip", "inside an if"),
    ("argonly", "a filter written in a tag's arguments"),
    ("inloop", "inside a for"),
    ("condtag", "a template included only inside an if"),
    ("inblocktag", "inside a block tag the reader does not know"),
    ("sloppy", "the template includes by a name that is not a literal"),
    ("rare", "a view no route reaches"),
    ("dynfilter", "a template no view renders by a literal name"),
    ("renamedtag", "the view class overrides get_template_names"),
    ("asviewtag", "as_view hands the class another template_name"),
])
def test_a_use_that_may_not_run_stays_likely_with_the_templates_that_use_it(shop, function, why):
    store, _ = shop
    (reached, used), = found(store)[function]
    assert reached == "likely" and used, why


def test_a_name_two_loaded_libraries_register_is_likely_in_both(shop):
    store, _ = shop
    twins = found(store)["twin"]
    assert [reached for reached, _used in twins] == ["likely", "likely"]
    assert all(any("clash.html" in place for place in used) for _reached, used in twins)


@pytest.mark.parametrize("function", ["unused_filter", "never_used", "commented", "verbatim_only", "other_from"])
def test_a_function_no_template_uses_stays_likely_with_nothing_used_in(shop, function):
    store, _ = shop
    assert found(store)[function] == [("likely", [])]


def test_the_templates_are_recorded_as_file_and_line(shop):
    store, _ = shop
    (_, used), = found(store)["money"]
    assert used == ["shop/templates/shop/home.html:3"]
    (_, used), = found(store)["loud"]
    assert used == ["templates/base.html:1"]


def test_calls_names_the_templates_in_long_form_and_in_json(shop, capsys):
    store, _ = shop
    function = "extras.special.special_filter"
    cli.main(["calls", function, "--index", str(store.path), "--long"])
    out = capsys.readouterr().out
    assert 'registered  certain  extras/special.py:' in out and 'filter "special_filter"' in out
    assert "used in  shop/templates/shop/listing.html:1" in out
    assert "a certain route's view renders by a literal name" in out
    cli.main(["calls", function, "--index", str(store.path), "--json"])
    (registration,) = json.loads(capsys.readouterr().out)["registrations"]
    assert registration["used_in"] == [{"file": "shop/templates/shop/listing.html", "line": 1}]
    assert registration["certainty"] == "certain"
    cli.main(["calls", "shop.templatetags.shop_extras.never_used", "--index", str(store.path), "--json"])
    (registration,) = json.loads(capsys.readouterr().out)["registrations"]
    assert registration["used_in"] == [] and "no template was found using" in registration["why"]


def test_a_second_pass_gives_the_same_rows(shop):
    store, _ = shop
    before = found(store)
    djangoregistered.apply(store.db, "saved")
    assert found(store) == before


def test_directories_the_text_does_not_settle_leave_every_row_unread_and_likely(tmp_path, capsys):
    store, _ = build(tmp_path, edit_settings('"DIRS": [BASE_DIR / "templates"]', '"DIRS": [BASE_DIR / folder_name()]'))
    assert {reached for rows in found(store).values() for reached, _used in rows} == {"likely"}
    assert {used for rows in found(store).values() for _reached, used in rows} == {None}
    cli.main(["calls", "shop.templatetags.shop_extras.money", "--index", str(store.path), "--json"])
    (registration,) = json.loads(capsys.readouterr().out)["registrations"]
    assert registration["used_in"] == [] and "do not say where templates are" in registration["why"]
    store.close()


def test_a_template_name_two_folders_hold_is_not_proved_to_be_either(tmp_path):
    def twice(root):
        (root / "templates" / "shop").mkdir()
        (root / "templates" / "shop" / "about.html").write_text("{% load shop_extras %}{% banner %}")
    store, _ = build(tmp_path, twice)
    assert found(store)["banner"][0][0] == "likely"
    assert found(store)["money"][0][0] == "certain"
    store.close()


def test_a_library_name_two_installed_apps_provide_is_not_proved(tmp_path):
    def twice(root):
        (root / "extras" / "templatetags").mkdir()
        (root / "extras" / "templatetags" / "__init__.py").write_text("")
        (root / "extras" / "templatetags" / "shop_extras.py").write_text(
            "from django import template\n\nregister = template.Library()\n\n\n@register.simple_tag\ndef elsewhere():\n    return ''\n")
        edit_settings('    "shop",\n', '    "shop",\n    "extras",\n')(root)
    store, _ = build(tmp_path, twice)
    assert found(store)["money"][0][0] == "likely"
    assert found(store)["special_filter"][0][0] == "certain"
    store.close()


def test_an_installed_apps_list_the_text_cannot_read_leaves_the_rows_likely(tmp_path):
    store, _ = build(tmp_path, edit_settings("MIDDLEWARE = []", "MIDDLEWARE = []\nINSTALLED_APPS += more_apps()"))
    assert {reached for rows in found(store).values() for reached, _used in rows} == {"likely"}
    store.close()


def test_a_route_that_is_only_likely_leaves_the_rows_likely(tmp_path):
    def staging(root):
        (root / "shop" / "settings_staging.py").write_text('ROOT_URLCONF = "shop.urls_staging"\n')
        (root / "shop" / "urls_staging.py").write_text("urlpatterns = []\n")
    store, _ = build(tmp_path, staging)
    assert {reached for rows in found(store).values() for reached, _used in rows} == {"likely"}
    assert found(store)["money"][0][1]
    store.close()


# -- a template changed after it was read -----------------------------------------------------------------------------------------

def registration(store, function, capsys):
    cli.main(["calls", function, "--index", str(store.path), "--json"])
    (found_registration,) = json.loads(capsys.readouterr().out)["registrations"]
    return found_registration


MONEY = "shop.templatetags.shop_extras.money"


def test_an_unchanged_template_keeps_the_row_certain(tmp_path, capsys):
    store, _ = build(tmp_path)
    assert registration(store, MONEY, capsys)["certainty"] == "certain"
    store.close()


@pytest.mark.parametrize("change, how", [
    (lambda root: (root / "shop/templates/shop/home.html").write_text(
        '{% extends "base.html" %}{% block body %}nothing{% endblock %}'), "the use was dropped from the template"),
    (lambda root: (root / "shop/templates/shop/home.html").unlink(), "the template was deleted"),
    (lambda root: (root / "templates/base.html").write_text("{% block body %}{% endblock %}"), "the parent changed"),
    (lambda root: ((root / "templates/shop").mkdir(), (root / "templates/shop/home.html").write_text("other")),
     "a template of the same name appeared earlier in the search order"),
])
def test_a_template_that_changed_after_it_was_read_makes_the_row_likely(tmp_path, capsys, change, how):
    store, root = build(tmp_path)
    change(root)
    shown = registration(store, MONEY, capsys)
    assert shown["certainty"] == "likely", how
    assert "changed since it was read" in shown["why"]
    store.close()


def test_a_template_that_cannot_be_read_does_not_crash_the_read(tmp_path, capsys):
    store, root = build(tmp_path)
    (root / "shop/templates/shop/home.html").unlink()
    (root / "shop/templates/shop/home.html").mkdir()
    assert registration(store, MONEY, capsys)["certainty"] == "likely"
    store.close()


# -- the template text -----------------------------------------------------------------------------------------------------------

def uses(text):
    return [(use.kind, use.name, use.in_argument) for use in templatetext.parse(text).uses]


def test_a_filter_name_stops_at_its_argument_and_a_bar_in_a_quote_is_not_a_filter():
    assert uses('{{ a|f:"x|y"|g }}{{ "p|q"|h }}') == [("filter", "f", False), ("filter", "g", False), ("filter", "h", False)]


def test_comments_and_verbatim_hide_what_is_inside_and_a_tag_cannot_span_lines():
    text = "{% comment %}{{ a|f }}{% endcomment %}{% verbatim %}{{ a|g }}{% endverbatim %}{# {{ a|h }} #}{{ a|i }}{% x\n %}"
    assert uses(text) == [("filter", "i", False)]


def test_a_load_from_names_its_library_and_the_names_it_takes():
    parsed = templatetext.parse("{% load a b %}{% load x y from lib %}")
    assert parsed.loads == [(1, ["a", "b"], None), (1, ["lib"], ["x", "y"])]


def test_end_tags_that_do_not_pair_up_leave_the_template_broken():
    assert templatetext.parse("{% if a %}{% endfor %}").broken
    assert templatetext.parse("{% if a %}").broken
    assert not templatetext.parse("{% if a %}{% else %}{% endif %}").broken


def test_extends_and_include_must_name_a_literal():
    assert templatetext.parse('{% extends "base.html" %}').extends == "base.html"
    assert templatetext.parse("{% extends base %}").nonliteral
    assert templatetext.parse("{% include page %}").nonliteral
    assert not templatetext.parse('{% include "page.html" %}').nonliteral


# -- the settings text -----------------------------------------------------------------------------------------------------------

def engine(text, root="/work/ws", file="proj/settings.py"):
    import ast
    from contextcloud import templatesettings
    return templatesettings.read_engine(ast.parse(text), file, root, [root])


ENTRY = ('TEMPLATES = [{"BACKEND": "django.template.backends.django.DjangoTemplates", %s}]\n')


@pytest.mark.parametrize("header, directory", [
    ("from pathlib import Path\nBASE = Path(__file__).resolve().parent.parent\n", 'BASE / "templates"'),
    ("import os\nBASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))\n", 'os.path.join(BASE, "templates")'),
    ("from pathlib import Path\nBASE = Path(__file__).resolve().parents[1]\n", 'str(BASE.joinpath("templates"))'),
])
def test_a_directory_computed_from_the_settings_file_is_read(header, directory):
    found = engine(header + ENTRY % f'"DIRS": [{directory}]')
    assert found is not None and found.directories == ["/work/ws/templates"]


@pytest.mark.parametrize("text", [
    'import os\nTEMPLATES = [{"BACKEND": "django.template.backends.django.DjangoTemplates", "DIRS": [os.environ["X"]]}]\n',
    'TEMPLATES = [{"BACKEND": "django.template.backends.django.DjangoTemplates", "DIRS": ["/etc"]}]\n',
    'TEMPLATES = [{"BACKEND": "django.template.backends.jinja2.Jinja2", "DIRS": []}]\n',
    'TEMPLATES = [{"BACKEND": "django.template.backends.django.DjangoTemplates", "OPTIONS": {"loaders": ["my.Loader"]}}]\n',
    'TEMPLATES = [{"BACKEND": "django.template.backends.django.DjangoTemplates"}]\nTEMPLATES[0]["DIRS"] = []\n',
])
def test_settings_the_reader_cannot_settle_give_no_engine(text):
    assert engine(text) is None


def test_loaders_set_which_folders_are_searched_and_in_what_order():
    found = engine(ENTRY % ('"OPTIONS": {"loaders": [("django.template.loaders.cached.Loader", ['
                            '"django.template.loaders.app_directories.Loader", "django.template.loaders.filesystem.Loader"])]}'))
    assert found.order == ("app_directories", "directories") and found.app_directories


# -- the other ways a view renders a template, inclusion tags, a template saved, a computed list of apps ----------------------------

@pytest.mark.parametrize("function, how", [
    ("stringtag", "render_to_string"),
    ("chainedtag", "get_template(...).render(...)"),
    ("boundtag", "a name bound once to get_template, then rendered"),
    ("chosentag", "the first literal of a select_template list"),
    ("responsetag", "TemplateResponse"),
    ("simpletag", "SimpleTemplateResponse"),
])
def test_a_template_rendered_by_another_literal_form_is_proved_like_render(shop, function, how):
    store, _ = shop
    (reached, used), = found(store)[function]
    assert reached == "certain" and used, how


@pytest.mark.parametrize("function, why", [
    ("boundfirsttag", "a name bound twice may hold either template"),
    ("boundsecondtag", "a name bound twice may hold either template"),
    ("unrenderedtag", "get_template alone renders nothing"),
    ("fallbacktag", "only the first name of a select_template list is the one rendered"),
    ("bynametag", "a select_template list held in a variable is not read"),
    ("mixedtag", "a select_template list with a name that is not a literal"),
    ("secondtag", "the first name of the list does not resolve to a file"),
    ("enginetag", "using= names another engine"),
])
def test_a_template_another_form_may_not_render_stays_likely(shop, function, why):
    store, _ = shop
    (reached, used), = found(store)[function]
    assert reached == "likely", why


@pytest.mark.parametrize("function, how", [
    ("verbgettag", "render(request, ...) in get"),
    ("verbposttag", "render(self.request, ...) in post"),
    ("verbstringtag", "render_to_string in put"),
    ("verbresponsetag", "TemplateResponse(self.request, ...) in delete"),
    ("verbhooktag", "render in render_to_response, a hook Django calls on the view"),
])
def test_a_template_a_class_views_method_renders_is_proved_like_a_function_views(shop, function, how):
    store, _ = shop
    (reached, used), = found(store)[function]
    assert reached == "certain" and used, how


@pytest.mark.parametrize("function, why", [
    ("verbenginetag", "using= names another engine"),
    ("verbhelpertag", "a method the route does not list is not read"),
    ("verbfirsttag", "the class binds get twice, so no one function is the one that runs"),
    ("verbstarredtag", "a star argument"),
])
def test_a_template_a_class_views_method_may_not_render_stays_likely(shop, function, why):
    store, _ = shop
    (reached, used), = found(store)[function]
    assert reached == "likely", why


@pytest.mark.parametrize("function, why", [
    ("card_inner", "the template of an inclusion tag a routed template uses on every render"),
    ("card_filter", "a filter of that template, written outside any condition"),
    ("loop_a_inner", "two inclusion tags that use each other stop and are still read once"),
    ("loop_b_inner", "two inclusion tags that use each other stop and are still read once"),
    ("twice_inner", "the template of an inclusion tag a routed template uses on every render"),
    ("card", "the inclusion tag's own use"),
    ("dyn_card", "the tag is certain whatever its template is"),
])
def test_what_an_inclusion_tags_template_runs_is_certain_when_the_tags_use_is(shop, function, why):
    store, _ = shop
    (reached, used), = found(store)[function]
    assert reached == "certain" and used, why


@pytest.mark.parametrize("function, why", [
    ("card_if_filter", "inside an if of the inclusion tag's template"),
    ("dyn_inner", "the tag's template name is not a literal"),
    ("maybe_inner", "the inclusion tag is used inside an if"),
])
def test_what_an_inclusion_tags_template_may_not_run_stays_likely(shop, function, why):
    store, _ = shop
    (reached, used), = found(store)[function]
    assert reached == "likely" and used, why


def test_an_inclusion_tags_template_is_checked_again_when_it_changes(tmp_path, capsys):
    store, root = build(tmp_path)
    inner = "shop.templatetags.cards.card_inner"
    assert registration(store, inner, capsys)["certainty"] == "certain"
    (root / "shop/templates/shop/card.html").write_text("{% load cards %}")
    shown = registration(store, inner, capsys)
    assert shown["certainty"] == "likely" and "changed since it was read" in shown["why"]
    store.close()


def test_a_missing_inclusion_template_leaves_the_tag_certain_and_reads_nothing_from_it(shop):
    store, _ = shop
    (reached, _used), = found(store)["missing_card"]
    assert reached == "certain"


def test_a_template_saved_runs_the_template_pass_without_indexing_it(tmp_path, capsys):
    store, root, indexer = build(tmp_path, keep_indexer=True)
    assert found(store)["livetag"] == [("likely", [])]
    assert found(store)["newertag"] == [("likely", [])]
    (root / "shop/templates/shop/live.html").write_text("{% load shop_extras %}{% livetag %}\n")
    (root / "shop/templates/shop/newer.html").write_text("{% load shop_extras %}{% newertag %}\n")
    result = indexer.sync_saved(["shop/templates/shop/live.html", "shop/templates/shop/newer.html", "notes.html"])
    store.db.commit()
    assert result["templates"] == ["shop/templates/shop/live.html", "shop/templates/shop/newer.html"]
    assert result["changed"] == [] and result["refused"] == ["notes.html"]
    assert found(store)["livetag"] == [("certain", ["shop/templates/shop/live.html:1"])]
    assert found(store)["newertag"] == [("certain", ["shop/templates/shop/newer.html:1"])]
    assert not store.db.execute("SELECT 1 FROM files WHERE file LIKE '%.html'").fetchone()
    assert registration(store, "shop.templatetags.shop_extras.livetag", capsys)["certainty"] == "certain"
    (root / "shop/templates/shop/live.html").unlink()
    result = indexer.sync_saved([], ["shop/templates/shop/live.html"])
    store.db.commit()
    assert result["templates"] == ["shop/templates/shop/live.html"]
    assert found(store)["livetag"] == [("likely", [])]
    store.close()


def test_a_template_outside_the_searched_folders_is_not_a_template_save(tmp_path):
    store, root, indexer = build(tmp_path, keep_indexer=True)
    assert djangoregistered.is_template_file(store.db, "shop/templates/shop/anything.html")
    assert djangoregistered.is_template_file(store.db, "templates/base.txt")
    assert not djangoregistered.is_template_file(store.db, "docs/page.html")
    assert not djangoregistered.is_template_file(store.db, "templates/../docs/page.html")
    assert not djangoregistered.is_template_file(store.db, "templates/base.py")
    store.close()


def settings_apps(text):
    import ast
    return djangoregistered.read_setting_list(ast.parse(text), "INSTALLED_APPS")


@pytest.mark.parametrize("text", [
    'INSTALLED_APPS = ["a"] + ["x." + name for name in ["b", "c"]]',
    'KINDS = ["b", "c"]\nINSTALLED_APPS = ["a"]\nINSTALLED_APPS += [f"x.{kind}" for kind in KINDS]',
    'INSTALLED_APPS = ["a"]\nINSTALLED_APPS.extend([f"x.{kind}" for kind in ("b", "c")])',
])
def test_a_list_built_by_a_comprehension_over_literals_is_read(text):
    strings, clean, _maybe = settings_apps(text)
    assert clean and [name for _line, name in strings][1:] == ["x.b", "x.c"]


@pytest.mark.parametrize("text", [
    'import os\nINSTALLED_APPS = ["a"] + [f"x.{n}" for n in os.environ["K"].split()]',
    'INSTALLED_APPS = ["a"] + [f"x.{n}" for n in providers()]',
    'INSTALLED_APPS = ["a"] + [f"x.{n!r}" for n in ["b"]]',
    'INSTALLED_APPS = ["a"] + [n for n in ["b"] if cond]',
    'INSTALLED_APPS = ["a"] + [f"{n}.{m}" for n in ["b"] for m in ["c"]]',
    'KINDS = ["b"]\nif flag:\n    KINDS = ["c"]\nINSTALLED_APPS = ["a"] + [f"x.{k}" for k in KINDS]',
    'KINDS = ["b"]\nKINDS.append(extra())\nINSTALLED_APPS = ["a"] + [f"x.{k}" for k in KINDS]',
    'PROVIDERS = env.list("P")\nif PROVIDERS:\n    INSTALLED_APPS += [f"x.{p}" for p in PROVIDERS]',
])
def test_a_comprehension_that_depends_on_anything_but_literals_is_not_read(text):
    _strings_read, clean, _maybe = settings_apps(text)
    assert not clean


def test_a_computed_list_of_apps_that_is_fully_literal_lets_the_rows_be_certain(tmp_path):
    store, _ = build(tmp_path, edit_settings(
        '"django.contrib.sessions",\n    "shop",\n]', '"django.contrib.sessions",\n]\nINSTALLED_APPS += [name for name in ["shop"]]'))
    assert found(store)["money"][0][0] == "certain"
    store.close()
