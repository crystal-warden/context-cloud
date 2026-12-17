"""The request a context processor and a middleware get (contextcloud/registeredrequest.py, answered by viewrequest.py).

The case under `tests/middleware_case/` is a small boutique: settings with MIDDLEWARE and TEMPLATES, three context processors,
middleware of four shapes (a class with its own `__call__`, one with Django's `MiddlewareMixin`, a factory function, a class
whose `__call__` a workspace decorator wraps) and one listed ahead of the session and auth middleware. The Django here is the
stand-in in `django_request_fake.py`.
"""
import pytest

from contextcloud import viewrequest
from django_request_fake import CASE, build, line_of, one, read

MIDDLEWARE_CASE = CASE.parent / "middleware_case"
MIDDLEWARE = "boutique/middleware.py"
CONTEXT = "boutique/context.py"
EARLY = "boutique/early.py"
QUERY_GET = "django.utils.datastructures.MultiValueDict.get"
REQUEST = "django.http.request.HttpRequest"
SESSION_GET = "django.contrib.sessions.backends.base.SessionBase.get"
EMAIL_USER = "django.contrib.auth.models.AbstractUser.email_user"


def built(tmp_path, edit=None):
    store, root = build(tmp_path, edit, case=MIDDLEWARE_CASE)
    return store, root, read(store)


@pytest.fixture(scope="module")
def state(tmp_path_factory):
    found = built(tmp_path_factory.mktemp("boutique"))
    yield found
    found[0].close()


def call(found, file, text, name):
    _store, root, entries = found
    return one(entries, root, file, text, name)


def append(file, text):
    def edit(root):
        with open(root / file, "a") as handle:
            handle.write(text)
    return edit


@pytest.mark.parametrize("file, text, name, target, role", [
    (CONTEXT, 'request.GET.get("cart")', "request.GET.get", QUERY_GET, "a context processor named at boutique/settings.py"),
    (CONTEXT, 'request.user.email_user("hello")', "request.user.email_user", EMAIL_USER, "a context processor"),
    (CONTEXT, 'request.session.get("cart"', "request.session.get", SESSION_GET, "a context processor"),
    (MIDDLEWARE, 'request.GET.get("t")', "request.GET.get", QUERY_GET, "__call__ of the middleware boutique.middleware.Timing"),
    (MIDDLEWARE, 'request.user.email_user("hello")', "request.user.email_user", EMAIL_USER, "__call__ of the middleware"),
    (MIDDLEWARE, 'request.session.get("k")', "request.session.get", SESSION_GET, "__call__ of the middleware"),
    (MIDDLEWARE, "request.get_host()", "request.get_host", f"{REQUEST}.get_host",
     "process_view of the middleware boutique.middleware.Timing"),
    (MIDDLEWARE, "request.build_absolute_uri()", "request.build_absolute_uri", f"{REQUEST}.build_absolute_uri",
     "process_exception of the middleware"),
    (MIDDLEWARE, 'request.POST.get("p")', "request.POST.get", QUERY_GET, "process_template_response of the middleware"),
    (MIDDLEWARE, 'request.GET.get("legacy")', "request.GET.get", QUERY_GET, "process_request of the middleware boutique.middleware.Legacy"),
    (MIDDLEWARE, 'request.session.get("legacy")', "request.session.get", SESSION_GET, "process_request of the middleware"),
    (MIDDLEWARE, 'request.build_absolute_uri("legacy")', "request.build_absolute_uri", f"{REQUEST}.build_absolute_uri",
     "process_response of the middleware"),
    (MIDDLEWARE, 'request.GET.get("counted")', "request.GET.get", QUERY_GET,
     "the function the middleware factory boutique.middleware.counting_factory returns"),
    (MIDDLEWARE, 'request.session.get("counted")', "request.session.get", SESSION_GET, "the function the middleware factory"),
    (EARLY, 'request.GET.get("early")', "request.GET.get", QUERY_GET, "__call__ of the middleware boutique.early.Early"),
    (EARLY, 'request.session.get("view")', "request.session.get", SESSION_GET, "process_view of the middleware boutique.early.Early"),
])
def test_the_request_of_a_registered_processor_or_middleware_makes_its_calls_certain(state, file, text, name, target, role):
    resolution, got, note, _candidates = call(state, file, text, name)
    assert (resolution, got) == ("semantic", target), note
    assert role in note


def test_a_call_that_runs_before_the_session_middleware_is_likely_and_says_why(state):
    resolution, target, note, candidates = call(state, EARLY, 'request.session.get("early")', "request.session.get")
    assert (resolution, target, candidates) == ("heuristic", None, [SESSION_GET])
    assert "the middleware may run before django.contrib.sessions.middleware.SessionMiddleware sets request.session" in note
    assert call(state, EARLY, 'request.GET.get("early")', "request.GET.get")[0] == "semantic"


def test_listing_a_middleware_ahead_of_the_auth_middleware_makes_the_user_likely_in_its_call(tmp_path):
    def edit(root):
        text = (root / "boutique/settings.py").read_text()
        text = text.replace('    "boutique.middleware.Timing",\n', "").replace(
            '    "boutique.early.Early",\n', '    "boutique.early.Early",\n    "boutique.middleware.Timing",\n')
        (root / "boutique/settings.py").write_text(text)
    found = built(tmp_path, edit)
    resolution, _target, note, candidates = call(found, MIDDLEWARE, 'request.user.email_user("hello")', "request.user.email_user")
    assert resolution == "heuristic" and candidates == [EMAIL_USER]
    assert "may run before django.contrib.auth.middleware.AuthenticationMiddleware sets request.user" in note
    assert call(found, MIDDLEWARE, "request.get_host()", "request.get_host")[0] == "semantic"
    found[0].close()


def test_a_call_in_the_workspace_that_names_a_context_processor_makes_it_likely(state):
    resolution, target, note, candidates = call(state, CONTEXT, "request.get_host()", "request.get_host")
    assert (resolution, target, candidates) == ("heuristic", None, [f"{REQUEST}.get_host"])
    assert "boutique/callers.py:5 calls audited, which may pass it anything" in note


@pytest.mark.parametrize("file, text, name, word", [
    (CONTEXT, 'request.GET.get("swapped")', "request.GET.get", "boutique.decorators.traced wraps it"),
    (MIDDLEWARE, 'request.GET.get("wrapped")', "request.GET.get", "boutique.decorators.timed wraps it"),
])
def test_a_workspace_decorator_that_does_not_hand_the_request_on_makes_it_likely(state, file, text, name, word):
    resolution, target, note, candidates = call(state, file, text, name)
    assert (resolution, target, candidates) == ("heuristic", None, [QUERY_GET])
    assert word in note


@pytest.mark.parametrize("file, text, name", [
    (CONTEXT, 'request.GET.get("helper")', "request.GET.get"),                # not named by TEMPLATES
    (CONTEXT, 'request.GET.get("rebound")', "request.GET.get"),               # the parameter is assigned
    (MIDDLEWARE, 'request.GET.get("helper")', "request.GET.get"),             # a method no one calls by that name
    (MIDDLEWARE, 'request.GET.get("other")', "request.GET.get"),              # a function the factory does not return
])
def test_a_call_the_rule_cannot_type_is_left_unknown_and_unnoted(state, file, text, name):
    assert call(state, file, text, name) == ("unknown", None, None, [])


def test_code_that_sets_the_attribute_makes_it_likely_for_a_middleware_as_for_a_view(tmp_path):
    found = built(tmp_path, append("boutique/fakes.py", "def build(request):\n    request.GET = {}\n    return request\n"))
    resolution, _target, note, _candidates = call(found, MIDDLEWARE, 'request.GET.get("t")', "request.GET.get")
    assert resolution == "heuristic" and "the workspace sets GET on something" in note
    assert call(found, MIDDLEWARE, 'request.POST.get("p")', "request.POST.get")[0] == "semantic"
    found[0].close()


def test_a_row_whose_middleware_is_no_longer_named_goes_back_to_what_certification_gave(tmp_path):
    store, root = build(tmp_path, case=MIDDLEWARE_CASE)
    where = line_of(root, MIDDLEWARE, 'request.GET.get("t")')

    def edge():
        return store.db.execute("SELECT resolution, target, note, candidates FROM edges WHERE tier = 'saved' AND kind = 'calls' "
                                "AND file = ? AND line = ? AND name = 'request.GET.get'", (MIDDLEWARE, where)).fetchone()
    assert edge()[0] == "semantic"
    with store.db:
        store.db.execute("DELETE FROM framework_entries WHERE kind IN ('middleware', 'middleware_method')")
    assert viewrequest.apply(store.db, "saved")["restored"] > 0
    assert edge() == ("unknown", None, None, "[]")
    store.close()
