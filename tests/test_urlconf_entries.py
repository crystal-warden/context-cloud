"""Django's own entries into application code (contextcloud/urlconf.py): what `calls` says about a routed view and what
`between` says about an include or INSTALLED_APPS string.

The workspace is written here, a small project package (settings, a root URLconf) and an app (views, URLconfs), over the
hand-written Django stand-in of test_unwrap.py with a `TemplateView` and `View.options` added, installed beside the
workspace and never inside it.
"""
import json

import pytest

from contextcloud import cli
from contextcloud.indexer import Indexer
from contextcloud.store import Store

from fakeenv import install
from test_unwrap import DJANGO

DJ = dict(DJANGO)
DJ["django/views/generic/base.py"] = (
    "from django.utils.decorators import classonlymethod\n\n\nclass View:\n    @classonlymethod\n"
    "    def as_view(cls, **initkwargs):\n        return cls\n\n    def options(self, request):\n        return None\n\n\n"
    "class TemplateView(View):\n    def get(self, request):\n        return None\n")
DJ["django/views/generic/__init__.py"] = "from django.views.generic.base import TemplateView, View\n"

FILES = {
    "ll_project/__init__.py": "",
    "ll_project/settings.py": (
        "BASE_APPS = [\n    'django.contrib.auth',\n]\n"
        "INSTALLED_APPS = BASE_APPS + [\n    'learning_logs',\n]\n"
        "ROOT_URLCONF = 'll_project.urls'\n"),
    "ll_project/urls.py": (
        "from django.urls import include, path\n\n"
        "urlpatterns = [\n"
        "    path('', include('learning_logs.urls')),\n"
        "    path('more/', include(('learning_logs.more_urls', 'more'), namespace='more')),\n"
        "]\n"),
    "learning_logs/__init__.py": "",
    "learning_logs/views.py": (
        "from django.views.generic import TemplateView, View\n\n\n"
        "def topic(request, topic_id):\n    return None\n\n\n"
        "def archived(request):\n    return None\n\n\n"
        "class Notes:\n    def put(self, request):\n        return None\n\n\n"
        "class TopicList(Notes, View):\n    def get(self, request):\n        return None\n\n"
        "    def post(self, request):\n        return None\n\n\n"
        "class About(TemplateView):\n    pass\n"),
    "learning_logs/urls.py": (
        "from django.urls import path\n\nfrom . import views\n\n"
        "def pick():\n    return views.topic\n\n\n"
        "urlpatterns = [\n"
        "    path('topics/<int:topic_id>/', views.topic, name='topic'),\n"
        "    path('topics/', views.TopicList.as_view(), name='topics'),\n"
        "    path('about/', views.About.as_view()),\n"
        "    path('computed/', pick(), name='computed'),\n"
        "]\n"
        "urlpatterns += [path('late/', views.topic, name='late')]\n"),
    "learning_logs/more_urls.py": (
        "from django.urls import re_path\n\nfrom learning_logs.views import topic\n\n"
        "urlpatterns = [re_path(r'^m/$', topic, name='m')]\n"),
    "learning_logs/orphan_urls.py": (
        "from django.urls import path\n\nfrom . import views\n\n"
        "urlpatterns = [path('old/', views.archived, name='old')]\n"),
}


@pytest.fixture(scope="module")
def index(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("urlconf")
    site = tmp / "site-packages"
    install(site, "Django", "6.1.3", DJ)
    root = tmp / "ws"
    for path, text in FILES.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    store = Store(tmp / "index.sqlite")
    Indexer(root, store, sys_path=(str(site),)).index_all()
    store.db.commit()
    store.close()
    return tmp / "index.sqlite"


@pytest.fixture(autouse=True)
def wide_terminal(monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")


def run(capsys, *argv):
    code = cli.main(list(argv))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_a_routed_function_lists_its_routes_as_callers_of_their_own_kind(index, capsys):
    code, out, _ = run(capsys, "calls", "learning_logs.views.topic", "--index", str(index))
    assert code == 0
    assert 'routed  certain  urls.py:10  path "topics/<int:topic_id>/" (name topic)' in out
    assert out.count("routed  Django calls it on each request to that URL pattern") == 1
    assert 'path "late/" (name late)' in out and 'urls.py:15' in out
    assert 're_path "^m/$" (name m)' in out and "more_urls.py:5" in out
    assert "callers (3):" in out and "none the index knows of" not in out


def test_a_urlconf_no_include_chain_reaches_is_only_likely(index, capsys):
    code, out, _ = run(capsys, "calls", "learning_logs.views.archived", "--index", str(index))
    assert 'routed  likely  orphan_urls.py:5  path "old/" (name old)' in out


def test_a_class_view_lists_the_verbs_its_class_and_bases_define(index, capsys):
    code, out, _ = run(capsys, "calls", "learning_logs.views.TopicList", "--index", str(index))
    assert 'routed  certain  urls.py:11  path "topics/" (name topics)  [may run get, post, put, options]' in out
    # the verb method is a route target by likelihood only, whatever the URLconf's own certainty
    code, out, _ = run(capsys, "calls", "learning_logs.views.TopicList.get", "--index", str(index))
    assert 'routed  likely  urls.py:11  path "topics/" (name topics)' in out and "when the verb matches" in out
    # a verb the class inherits from Notes is run through the same route
    code, out, _ = run(capsys, "calls", "learning_logs.views.Notes.put", "--index", str(index))
    assert 'routed  likely  urls.py:11' in out


def test_json_keeps_routes_apart_from_call_callers(index, capsys):
    code, out, _ = run(capsys, "calls", "learning_logs.views.TopicList.post", "--index", str(index), "--json")
    answer = json.loads(out)
    assert answer["callers"] == []
    (route,) = answer["routes"]
    assert route["via"] == "verb" and route["class"] == "learning_logs.views.TopicList" and route["certainty"] == "likely"
    assert (route["file"], route["line"], route["pattern"], route["route_name"], route["urlconf"], route["declared_by"]) == (
        "learning_logs/urls.py", 11, "topics/", "topics", "learning_logs.urls", "path")
    code, out, _ = run(capsys, "calls", "learning_logs.views.TopicList", "--index", str(index), "--json")
    (route,) = json.loads(out)["routes"]
    assert route["via"] == "class" and route["certainty"] == "certain"
    assert route["may_run"] == ["learning_logs.views.TopicList.get", "learning_logs.views.TopicList.post",
                                "learning_logs.views.Notes.put", "django.views.generic.base.View.options"]


def test_a_class_view_inherits_a_verb_from_the_framework_class(index, capsys):
    code, out, _ = run(capsys, "calls", "learning_logs.views.About", "--index", str(index), "--json")
    (route,) = json.loads(out)["routes"]
    assert route["may_run"] == ["django.views.generic.base.TemplateView.get", "django.views.generic.base.View.options"]


def test_a_computed_view_and_a_function_nobody_routes_stay_unrecorded(index, capsys):
    code, out, _ = run(capsys, "calls", "learning_logs.urls.pick", "--index", str(index), "--json")
    assert json.loads(out)["routes"] == []
    code, out, _ = run(capsys, "calls", "learning_logs.views.topic", "--index", str(index), "--json")
    answer = json.loads(out)
    assert sorted(r["route_name"] for r in answer["routes"]) == ["late", "m", "topic"]
    assert "computed" not in [r["route_name"] for r in answer["routes"]]


def test_between_names_the_include_and_the_installed_app_strings(index, capsys):
    code, out, _ = run(capsys, "between", "learning_logs", "ll_project", "--index", str(index))
    assert code == 0
    assert "learning_logs calls ll_project  none" in out
    assert ("ll_project names learning_logs in Django settings or URLconf text: ll_project/settings.py:5 INSTALLED_APPS, "
            "ll_project/urls.py:4 include, ll_project/urls.py:5 include") in out
    assert "learning_logs names ll_project" not in out
    code, out, _ = run(capsys, "between", "learning_logs", "ll_project", "--index", str(index), "--json")
    both = json.loads(out)["django_strings"]
    assert both["b_to_a"]["counts"]["total"] == 3 and both["a_to_b"]["edges"] == []
    assert [(e["kind"], e["names"], e["file"], e["line"]) for e in both["b_to_a"]["edges"]] == [
        ("INSTALLED_APPS", "learning_logs", "ll_project/settings.py", 5),
        ("include", "learning_logs.urls", "ll_project/urls.py", 4),
        ("include", "learning_logs.more_urls", "ll_project/urls.py", 5)]


def test_reaches_answers_the_same_with_the_route_rows_removed(index, tmp_path, capsys):
    """Route rows are not call edges: `reaches` never reads them."""
    asked = ("reaches", "learning_logs.views.archived", "--protected", "learning_logs.views.topic", "--json")
    _, with_routes, _ = run(capsys, *asked, "--index", str(index))
    stripped = tmp_path / "stripped.sqlite"
    stripped.write_bytes(index.read_bytes())
    store = Store(stripped)
    with store.db:
        store.db.execute("DELETE FROM framework_entries")
    store.close()
    _, without, _ = run(capsys, *asked, "--index", str(stripped))
    assert json.loads(with_routes) == json.loads(without)


def test_the_settings_must_give_a_literal_root_urlconf_for_a_certain_route(tmp_path):
    site = tmp_path / "site-packages"
    install(site, "Django", "6.1.3", DJ)
    root = tmp_path / "ws"
    for path, text in {**FILES, "ll_project/settings.py": FILES["ll_project/settings.py"].replace(
            "ROOT_URLCONF = 'll_project.urls'", "ROOT_URLCONF = NAME + '.urls'")}.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    store = Store(tmp_path / "index.sqlite")
    Indexer(root, store, sys_path=(str(site),)).index_all()
    store.db.commit()
    reached = {r[0] for r in store.db.execute("SELECT DISTINCT reached FROM framework_entries WHERE kind LIKE 'route%'")}
    store.close()
    assert reached == {"likely"}
