"""The request a view receives (contextcloud/viewrequest.py): `request.GET.get(...)`, `request.session.get(...)`, `request.get_host()`.

The case under `tests/request_case/` is a small storefront: views that are routed, decorated with Django's decorators, decorated
with the workspace's own (one hands the request on, one does not), called by another module, or not views at all. The Django
here is the stand-in in `django_request_fake.py`.
"""
import pytest

from contextcloud import viewrequest
from django_request_fake import build, line_of, one, read

VIEWS = "storefront/views.py"
QUERY_GET = "django.utils.datastructures.MultiValueDict.get"
QUERY_GETLIST = "django.utils.datastructures.MultiValueDict.getlist"
REQUEST = "django.http.request.HttpRequest"
SESSION = "django.contrib.sessions.backends"


@pytest.fixture(scope="module")
def rows(tmp_path_factory):
    store, root = build(tmp_path_factory.mktemp("request"))
    yield store, root, read(store)
    store.close()


def call(rows, text, name=None, file=VIEWS):
    _store, root, found = rows
    return one(found, root, file, text, name)


@pytest.mark.parametrize("text, name, target", [
    ('request.GET.get("page")', "request.GET.get", QUERY_GET),
    ('request.POST.get("name")', "request.POST.get", QUERY_GET),
    ('request.GET.getlist("tag")', "request.GET.getlist", QUERY_GETLIST),
    ('request.session.get("cart")', "request.session.get", f"{SESSION}.base.SessionBase.get"),
    ("request.get_host()", "request.get_host", f"{REQUEST}.get_host"),
    ("request.build_absolute_uri()", "request.build_absolute_uri", f"{REQUEST}.build_absolute_uri"),
    ("request.session.flush()", "request.session.flush", f"{SESSION}.base.SessionBase.flush"),
])
def test_a_routed_views_request_makes_its_calls_certain(rows, text, name, target):
    resolution, got, note, _candidates = call(rows, text, name)
    assert (resolution, got) == ("semantic", target), note
    assert note.startswith("unwrapped: view request") and "routed at storefront/urls.py" in note


def test_the_note_names_the_view_and_what_makes_the_receiver_a_query_dict(rows):
    _resolution, _target, note, _candidates = call(rows, 'request.GET.get("page")', "request.GET.get")
    assert "request is the request of storefront.views.home" in note
    assert "request.GET is a QueryDict in both request classes" in note


@pytest.mark.parametrize("text, name, target", [
    ('request.GET.get("a")', "request.GET.get", QUERY_GET),
    ('request.POST.get("q")', "request.POST.get", QUERY_GET),
    ('request.GET.get("kept")', "request.GET.get", QUERY_GET),
])
def test_a_function_decorated_with_djangos_view_decorators_or_a_workspace_decorator_that_hands_the_request_on_is_certain(
        rows, text, name, target):
    resolution, got, note, _candidates = call(rows, text, name)
    assert (resolution, got) == ("semantic", target), note


def test_a_view_decorated_as_a_view_but_not_routed_says_so(rows):
    _resolution, _target, note, _candidates = call(rows, 'request.GET.get("account_helper")', "request.GET.get")
    assert "decorated as a view" in note


def test_a_call_in_the_workspace_that_names_the_view_makes_it_likely(rows):
    resolution, target, note, candidates = call(rows, 'request.GET.get("shared")', "request.GET.get")
    assert (resolution, target, candidates) == ("heuristic", None, [QUERY_GET])
    assert "storefront/callers.py:5 calls shared, which may pass it anything" in note


def test_a_decorator_that_does_not_hand_the_request_on_makes_it_likely(rows):
    resolution, target, note, candidates = call(rows, 'request.GET.get("swapped")', "request.GET.get")
    assert (resolution, target, candidates) == ("heuristic", None, [QUERY_GET])
    assert "storefront.decorators.swaps_request wraps it and is not shown to pass the request first" in note


@pytest.mark.parametrize("text, name", [
    ('request.GET.get("api")', "request.GET.get"),          # a rest_framework view gets that package's Request
    ('request.GET.get("moved")', "request.GET.get"),        # the parameter is assigned
    ('request.GET.get("reused")', "request.GET.get"),        # an inner function takes a parameter of the same name
    ('request.GET.get("helper")', "request.GET.get"),       # neither routed nor decorated: not shown to be a view
    ("request.user.has_perm", "request.user.has_perm"),     # the user model is the settings' to say
    ('request.META.get("HTTP_HOST")', "request.META.get"),
    ("request.GET.nonsense()", "request.GET.nonsense"),     # not a method a QueryDict has
    ("request.nonsense()", "request.nonsense"),             # nor an HttpRequest
])
def test_a_call_the_rule_cannot_type_is_left_unknown_and_unnoted(rows, text, name):
    resolution, target, note, candidates = call(rows, text, name)
    assert (resolution, target, note, candidates) == ("unknown", None, None, [])


def test_the_decorated_view_with_a_second_parameter_keeps_the_first_as_the_request(rows):
    resolution, got, _note, _candidates = call(rows, 'request.GET.get("account_helper")', "request.GET.get")
    assert (resolution, got) == ("semantic", QUERY_GET)


# -- what changes the answer -----------------------------------------------------------------------------------------------

def settings_edit(text, file="storefront/settings.py"):
    def edit(root):
        with open(root / file, "a") as handle:
            handle.write(text)
    return edit


def built(tmp_path, edit):
    store, root = build(tmp_path, edit)
    return store, root, read(store)


def session_row(state, text="request.session.flush()"):
    _store, root, found = state
    return one(found, root, VIEWS, text, text.split("(")[0])


def test_a_literal_session_engine_names_the_class_that_runs_the_method(tmp_path):
    state = built(tmp_path, settings_edit('SESSION_ENGINE = "django.contrib.sessions.backends.cache"\n'))
    resolution, target, note, _candidates = session_row(state)
    assert (resolution, target) == ("semantic", f"{SESSION}.cache.SessionStore.flush"), note
    assert session_row(state, 'request.session.get("cart")')[:2] == ("semantic", f"{SESSION}.base.SessionBase.get")
    state[0].close()


def test_two_settings_modules_with_engines_that_run_different_methods_make_it_likely(tmp_path):
    def edit(root):
        (root / "storefront/settings_cached.py").write_text(
            'INSTALLED_APPS = ["django.contrib.sessions"]\nSESSION_ENGINE = "django.contrib.sessions.backends.cache"\n')
    state = built(tmp_path, edit)
    resolution, target, note, candidates = session_row(state)
    assert (resolution, target) == ("heuristic", None), note
    assert sorted(candidates) == [f"{SESSION}.base.SessionBase.flush", f"{SESSION}.cache.SessionStore.flush"]
    assert "the session engines run different methods" in note
    # both engines run the base class's get, so that call stays certain
    assert session_row(state, 'request.session.get("cart")')[:2] == ("semantic", f"{SESSION}.base.SessionBase.get")
    state[0].close()


@pytest.mark.parametrize("edit_text, why", [
    ('import os\nSESSION_ENGINE = os.environ["ENGINE"]\n', "not a string literal"),
])
def test_a_session_engine_that_is_computed_makes_it_likely(tmp_path, edit_text, why):
    state = built(tmp_path, settings_edit(edit_text))
    resolution, target, note, candidates = session_row(state)
    assert (resolution, target) == ("heuristic", None), note
    assert why in note and candidates == [f"{SESSION}.base.SessionBase.flush"]
    state[0].close()


def test_a_file_that_overrides_the_engine_outside_the_settings_makes_it_likely(tmp_path):
    def edit(root):
        (root / "storefront/check_sessions.py").write_text("OVERRIDE = {'SESSION_ENGINE': 'x'}\n")
    state = built(tmp_path, edit)
    resolution, _target, note, _candidates = session_row(state)
    assert resolution == "heuristic" and "set outside the settings modules" in note
    state[0].close()


def test_without_a_settings_module_the_request_is_typed_but_the_session_is_not_proved(tmp_path):
    def edit(root):
        (root / "storefront/settings.py").unlink()
    state = built(tmp_path, edit)
    assert session_row(state)[0] == "heuristic" and "no settings module of the workspace is read" in session_row(state)[2]
    assert session_row(state, 'request.GET.get("page")')[0] == "semantic"
    state[0].close()


def test_code_that_sets_the_attribute_makes_that_attribute_likely_and_not_the_others(tmp_path):
    def edit(root):
        (root / "storefront/fakes.py").write_text("def build(request):\n    request.GET = {}\n    return request\n")
    store, root, found = built(tmp_path, edit)
    resolution, _target, note, _candidates = one(found, root, VIEWS, 'request.GET.get("page")', "request.GET.get")
    assert resolution == "heuristic" and "the workspace sets GET on something" in note
    assert one(found, root, VIEWS, 'request.POST.get("name")', "request.POST.get")[0] == "semantic"
    store.close()


def test_a_workspace_request_class_that_binds_the_method_makes_that_method_likely(tmp_path):
    def edit(root):
        (root / "storefront/requests.py").write_text(
            "from django.http import HttpRequest\n\n\nclass StoreRequest(HttpRequest):\n    def get_host(self):\n        return 'x'\n")
    store, root, found = built(tmp_path, edit)
    resolution, _target, note, candidates = one(found, root, VIEWS, "request.get_host()", "request.get_host")
    assert resolution == "heuristic" and candidates == [f"{REQUEST}.get_host"]
    assert "storefront.requests.StoreRequest binds get_host" in note
    assert one(found, root, VIEWS, "request.build_absolute_uri()", "request.build_absolute_uri")[0] == "semantic"
    store.close()


def test_a_view_that_is_replaced_by_name_is_likely(tmp_path):
    def edit(root):
        (root / "storefront/replace.py").write_text(
            "from unittest import mock\n\n\ndef fake():\n    with mock.patch('storefront.views.home'):\n        pass\n")
    store, root, found = built(tmp_path, edit)
    resolution, _target, note, _candidates = one(found, root, VIEWS, 'request.GET.get("page")', "request.GET.get")
    assert resolution == "heuristic" and "home is replaced by name" in note
    store.close()


def test_a_row_whose_view_is_no_longer_routed_goes_back_to_what_certification_gave(tmp_path):
    store, root = build(tmp_path)
    where = line_of(root, VIEWS, 'request.GET.get("page")')
    def edge():
        return store.db.execute("SELECT resolution, target, note, candidates FROM edges WHERE tier = 'saved' AND kind = 'calls' "
                                "AND file = ? AND line = ? AND name = 'request.GET.get'", (VIEWS, where)).fetchone()
    assert edge()[0] == "semantic"
    with store.db:
        store.db.execute("DELETE FROM framework_entries WHERE target = 'storefront.views.home'")
    counts = viewrequest.apply(store.db, "saved")
    assert counts["restored"] == 7          # the seven typed calls of that view
    assert edge() == ("unknown", None, None, "[]")
    store.close()
