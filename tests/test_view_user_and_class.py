"""`request.user` in a view, and the request of a class based view (contextcloud/viewuser.py, classviews.py, viewrequest.py).

The case under `tests/user_case/` is a small shop with the auth middleware listed, function views, and class views routed through
`as_view`. Each edit changes one fact (a setting, a class, a file) and shows the answer moving between certain, likely and
unchanged. The Django here is the stand-in in `django_request_fake.py`.
"""
import pytest

from contextcloud import urlconf, viewrequest
from django_request_fake import CASE, build, line_of, one, read

USER_CASE = CASE.parent / "user_case"
VIEWS = "shop/views.py"
AUTH = "django.contrib.auth.models"
USER_HAS_PERM = f"{AUTH}.PermissionsMixin.has_perm"
ANONYMOUS_HAS_PERM = f"{AUTH}.AnonymousUser.has_perm"
QUERY_GET = "django.utils.datastructures.MultiValueDict.get"
SESSION_GET = "django.contrib.sessions.backends.base.SessionBase.get"


def built(tmp_path, edit=None):
    store, root = build(tmp_path, edit, case=USER_CASE)
    return store, root, read(store)


@pytest.fixture(scope="module")
def rows(tmp_path_factory):
    state = built(tmp_path_factory.mktemp("user"))
    yield state
    state[0].close()


def call(state, text, name, nth=0):
    """The entry of the `nth` line of VIEWS that holds `text`."""
    _store, root, found = state
    lines = [number for number, line in enumerate((root / VIEWS).read_text().splitlines(), 1) if text in line]
    entries = found[(VIEWS, lines[nth], name.replace(" ", ""))]
    assert len(entries) == 1, entries
    return entries[0]


def append(file, text):
    def edit(root):
        with open(root / file, "a") as handle:
            handle.write(text)
    return edit


def several(*edits):
    def edit(root):
        for each in edits:
            each(root)
    return edit


def likely_note(entry, *words):
    resolution, target, note, candidates = entry
    assert (resolution, target) == ("heuristic", None), note
    for word in words:
        assert word in note, note
    return candidates


# -- request.user in a function view -----------------------------------------------------------------------------------------

def test_a_method_only_the_user_model_defines_is_certain_because_the_anonymous_class_has_none(rows):
    resolution, target, note, _candidates = call(rows, 'request.user.email_user("hello"', "request.user.email_user")
    assert (resolution, target) == ("semantic", f"{AUTH}.AbstractUser.email_user"), note
    assert "request is the request of shop.views.home (routed at shop/urls.py" in note
    assert "an instance of the user model or an AnonymousUser" in note


@pytest.mark.parametrize("text, name, target", [
    ('request.user.has_perm("shop.change")', "request.user.has_perm", USER_HAS_PERM),
    ('request.user.set_password("secret")', "request.user.set_password", f"{AUTH}.AbstractBaseUser.set_password"),
])
def test_a_login_required_view_runs_the_user_models_method(rows, text, name, target):
    resolution, got, note, _candidates = call(rows, text, name)
    assert (resolution, got) == ("semantic", target), note
    assert "the user model's instance for a logged in user" in note


def test_a_method_both_classes_define_is_likely_with_both_candidates(rows):
    candidates = likely_note(call(rows, 'request.user.has_perm("shop.view")', "request.user.has_perm"),
                             "the visitor may be anonymous or logged in")
    assert candidates == [USER_HAS_PERM, ANONYMOUS_HAS_PERM]


def test_a_method_neither_class_defines_is_left_unknown_and_unnoted(rows):
    assert call(rows, "request.user.nonsense()", "request.user.nonsense") == ("unknown", None, None, [])


# -- what the settings change ------------------------------------------------------------------------------------------------

def home_has_perm(state):
    return call(state, 'request.user.has_perm("shop.view")', "request.user.has_perm")


def dashboard_has_perm(state):
    return call(state, 'request.user.has_perm("shop.change")', "request.user.has_perm")


def test_without_the_auth_middleware_request_user_is_left_unknown(tmp_path):
    def edit(root):
        text = (root / "shop/settings.py").read_text().replace('    "django.contrib.auth.middleware.AuthenticationMiddleware",\n', "")
        (root / "shop/settings.py").write_text(text)
    state = built(tmp_path, edit)
    assert dashboard_has_perm(state) == ("unknown", None, None, [])
    state[0].close()


def test_without_a_settings_module_request_user_is_left_unknown(tmp_path):
    state = built(tmp_path, lambda root: (root / "shop/settings.py").unlink())
    assert dashboard_has_perm(state) == ("unknown", None, None, [])
    state[0].close()


def test_a_settings_module_that_does_not_list_the_middleware_makes_it_likely(tmp_path):
    state = built(tmp_path, lambda root: (root / "shop/settings_plain.py").write_text(
        'INSTALLED_APPS = ["django.contrib.auth", "shop"]\nMIDDLEWARE = []\n'))
    assert likely_note(dashboard_has_perm(state), "settings_plain does not list the auth middleware") == [USER_HAS_PERM]
    state[0].close()


def test_a_custom_user_model_names_its_own_class(tmp_path):
    def edit(root):
        (root / "shop/models.py").write_text(
            "from django.contrib.auth.models import AbstractUser\n\n\nclass Member(AbstractUser):\n"
            "    def has_perm(self, perm, obj=None):\n        return False\n")
        with open(root / "shop/settings.py", "a") as handle:
            handle.write('AUTH_USER_MODEL = "shop.Member"\n')
    state = built(tmp_path, edit)
    resolution, target, note, _candidates = dashboard_has_perm(state)
    assert (resolution, target) == ("semantic", "shop.models.Member.has_perm"), note
    assert likely_note(home_has_perm(state)) == ["shop.models.Member.has_perm", ANONYMOUS_HAS_PERM]
    state[0].close()


def test_a_user_model_setting_that_is_computed_leaves_the_call_unchanged(tmp_path):
    state = built(tmp_path, append("shop/settings.py", 'import os\nAUTH_USER_MODEL = os.environ["USER_MODEL"]\n'))
    assert dashboard_has_perm(state) == ("unknown", None, None, [])
    assert home_has_perm(state) == ("unknown", None, None, [])
    state[0].close()


def test_one_settings_module_with_a_computed_user_model_makes_the_other_modules_class_likely(tmp_path):
    def edit(root):
        (root / "shop/settings_other.py").write_text(
            'import os\nINSTALLED_APPS = ["django.contrib.auth", "shop"]\nAUTH_USER_MODEL = os.environ["USER_MODEL"]\n'
            'MIDDLEWARE = ["django.contrib.auth.middleware.AuthenticationMiddleware"]\n')
    state = built(tmp_path, edit)
    likely_note(dashboard_has_perm(state), "AUTH_USER_MODEL of shop.settings_other is not a string literal")
    state[0].close()


def test_a_user_model_set_outside_the_settings_makes_it_likely(tmp_path):
    state = built(tmp_path, lambda root: (root / "shop/checks.py").write_text("OVERRIDE = {'AUTH_USER_MODEL': 'x.Y'}\n"))
    likely_note(dashboard_has_perm(state), "AUTH_USER_MODEL is set outside the settings modules")
    state[0].close()


def test_a_backend_that_is_not_djangos_makes_it_likely(tmp_path):
    state = built(tmp_path, append("shop/settings.py", 'AUTHENTICATION_BACKENDS = ["shop.backends.Header"]\n'))
    likely_note(dashboard_has_perm(state), "lists shop.backends.Header, whose get_user may return another class")
    state[0].close()


def test_djangos_own_backend_keeps_it_certain(tmp_path):
    state = built(tmp_path, append("shop/settings.py", 'AUTHENTICATION_BACKENDS = ["django.contrib.auth.backends.ModelBackend"]\n'))
    assert dashboard_has_perm(state)[:2] == ("semantic", USER_HAS_PERM)
    state[0].close()


def test_a_middleware_that_sets_user_makes_it_likely(tmp_path):
    edit = several(
        lambda root: (root / "shop/swap.py").write_text("class Swap:\n    def process_request(self, request):\n        request.user = None\n"),
        append("shop/settings.py", 'MIDDLEWARE.append("shop.swap.Swap")\n'))
    state = built(tmp_path, edit)
    likely_note(dashboard_has_perm(state), "the middleware module shop.swap sets user")
    state[0].close()


HELPER = "def impersonate(request, other):\n    request.user = other\n"


def test_code_that_sets_user_on_a_request_makes_it_likely(tmp_path):
    state = built(tmp_path, lambda root: (root / "shop/helpers.py").write_text(HELPER))
    likely_note(dashboard_has_perm(state), "shop/helpers.py:2 sets user on something")
    state[0].close()


def test_a_test_that_sets_user_on_its_own_request_does_not_change_the_answer(tmp_path):
    def edit(root):
        (root / "shop/tests").mkdir()
        (root / "shop/tests/test_helpers.py").write_text(HELPER)
    state = built(tmp_path, edit)
    assert dashboard_has_perm(state)[:2] == ("semantic", USER_HAS_PERM)
    state[0].close()


def test_a_form_that_stores_its_own_user_does_not_count_as_a_write_to_the_request(tmp_path):
    state = built(tmp_path, lambda root: (root / "shop/forms.py").write_text(
        "class Form:\n    def __init__(self, user):\n        self.user = user\n"))
    assert dashboard_has_perm(state)[:2] == ("semantic", USER_HAS_PERM)
    state[0].close()


def test_a_workspace_write_of_the_method_on_the_user_class_makes_it_likely(tmp_path):
    state = built(tmp_path, lambda root: (root / "shop/patch.py").write_text(
        "from django.contrib.auth.models import PermissionsMixin\n\n\ndef patch():\n    PermissionsMixin.has_perm = None\n"))
    likely_note(dashboard_has_perm(state), "the workspace writes has_perm of a user class")
    state[0].close()


def test_a_function_view_that_another_function_calls_is_likely_for_the_user_too(tmp_path):
    state = built(tmp_path, lambda root: (root / "shop/callers.py").write_text(
        "from shop import views\n\n\ndef forward(request):\n    return views.dashboard(request)\n"))
    likely_note(dashboard_has_perm(state), "shop/callers.py:5 calls dashboard")
    state[0].close()


# -- class based views -------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text, name, target", [
    ('request.GET.get("page")', "request.GET.get", QUERY_GET),
    ('request.session.get("cart")', "request.session.get", SESSION_GET),
    ('self.request.GET.get("tab")', "self.request.GET.get", QUERY_GET),
])
def test_the_request_of_a_routed_class_views_methods_is_certain(rows, text, name, target):
    resolution, got, note, _candidates = call(rows, text, name)
    assert (resolution, got) == ("semantic", target), note
    assert "routed at shop/urls.py:8 through as_view" in note


def test_the_note_of_a_class_view_names_the_method_and_the_request(rows):
    note = call(rows, 'self.request.GET.get("tab")', "self.request.GET.get")[2]
    assert "self.request is the request of shop.views.ArticleView.show (a method of shop.views.ArticleView" in note


def test_a_class_views_user_is_likely_both_and_certain_for_a_method_only_the_user_model_has(rows):
    likely_note(call(rows, 'request.user.has_perm("shop.read")', "request.user.has_perm"))
    assert call(rows, 'request.user.email_user("a", "b")', "request.user.email_user")[:2] == (
        "semantic", f"{AUTH}.AbstractUser.email_user")
    assert likely_note(call(rows, 'self.request.user.check_password("shop.show")', "self.request.user.check_password")) == [
        f"{AUTH}.AbstractBaseUser.check_password", f"{AUTH}.AnonymousUser.check_password"]


def test_login_required_mixin_makes_the_class_views_user_the_user_model(rows):
    assert call(rows, 'request.user.has_perm("shop.member")', "request.user.has_perm")[:2] == ("semantic", USER_HAS_PERM)
    assert call(rows, 'self.request.user.set_password("x")', "self.request.user.set_password")[:2] == (
        "semantic", f"{AUTH}.AbstractBaseUser.set_password")


@pytest.mark.parametrize("text, name", [
    ('request.GET.get("report")', "request.GET.get"),                # a rest_framework view wraps the request
    ('self.request.GET.get("report_again")', "self.request.GET.get"),
    ('request.GET.get("static")', "request.GET.get"),                # a static method is not called with the request first
    ('request.GET.get("moved")', "request.GET.get"),                 # the parameter is assigned
    ("self.request.nonsense()", "self.request.nonsense"),            # not a method an HttpRequest has
])
def test_a_class_view_call_the_rule_cannot_type_is_left_unknown_and_unnoted(rows, text, name):
    assert call(rows, text, name) == ("unknown", None, None, [])


def test_a_class_that_is_not_routed_is_left_alone(tmp_path):
    state = built(tmp_path, append(VIEWS, "\n\nclass Unrouted(View):\n    def get(self, request):\n        request.GET.get('free')\n"))
    assert call(state, "request.GET.get('free')", "request.GET.get") == ("unknown", None, None, [])
    state[0].close()


def test_a_setup_that_does_not_hand_the_request_on_makes_the_class_and_its_parents_likely(tmp_path):
    state = built(tmp_path, append(VIEWS, "\n\nclass Sneaky(ArticleView):\n    def setup(self, request, *args, **kwargs):\n"
                                           "        self.request = None\n"))
    candidates = likely_note(call(state, 'request.GET.get("page")', "request.GET.get"),
                             "shop.views.Sneaky defines setup and is not shown to hand the request on unchanged")
    assert candidates == [QUERY_GET]
    state[0].close()


def test_a_setup_that_hands_the_request_on_keeps_it_certain(tmp_path):
    state = built(tmp_path, append(VIEWS, "\n\nclass Polite(ArticleView):\n    def setup(self, request, *args, **kwargs):\n"
                                           "        super().setup(request, *args, **kwargs)\n"))
    assert call(state, 'request.GET.get("page")', "request.GET.get")[:2] == ("semantic", QUERY_GET)
    state[0].close()


def test_a_dispatch_that_replaces_the_request_makes_it_likely(tmp_path):
    state = built(tmp_path, append(VIEWS, "\n\nclass Swapping(ArticleView):\n    def dispatch(self, request, *args, **kwargs):\n"
                                           "        return super().dispatch(None, *args, **kwargs)\n"))
    likely_note(call(state, 'self.request.GET.get("tab")', "self.request.GET.get"), "defines dispatch and is not shown")
    state[0].close()


def test_a_test_that_builds_the_view_makes_the_class_likely(tmp_path):
    state = built(tmp_path, lambda root: (root / "shop/builds.py").write_text(
        "from shop.views import ArticleView\n\n\ndef make(request):\n    return ArticleView().get(request)\n"))
    candidates = likely_note(call(state, 'request.GET.get("page")', "request.GET.get"), "shop/builds.py:5 calls ArticleView")
    assert candidates == [QUERY_GET]
    state[0].close()


def test_a_class_view_that_calls_its_own_verb_is_likely_for_the_request_parameter_only(tmp_path):
    def edit(root):
        text = (root / VIEWS).read_text().replace(
            "        return self.show()\n", "        return self.show()\n\n    def post(self, request):\n        return self.get(request)\n")
        (root / VIEWS).write_text(text)
    state = built(tmp_path, edit)
    likely_note(call(state, 'request.GET.get("page")', "request.GET.get"), "calls get, which may pass it anything")
    assert call(state, 'self.request.GET.get("tab")', "self.request.GET.get")[:2] == ("semantic", QUERY_GET)
    state[0].close()


def test_code_that_sets_request_on_a_view_makes_self_request_likely_and_not_the_parameter(tmp_path):
    state = built(tmp_path, lambda root: (root / "shop/fixtures.py").write_text(
        "def prepare(view, request):\n    view.request = request\n"))
    likely_note(call(state, 'self.request.GET.get("tab")', "self.request.GET.get"), "the workspace sets request on something")
    assert call(state, 'request.GET.get("page")', "request.GET.get")[:2] == ("semantic", QUERY_GET)
    state[0].close()


def test_a_decorator_of_the_workspace_on_a_class_view_method_makes_it_likely(tmp_path):
    def edit(root):
        (root / "shop/wrappers.py").write_text("def wrap(function):\n    return function\n")
        text = (root / VIEWS).read_text().replace(
            "class ArticleView(View):\n    def get(", "from shop.wrappers import wrap\n\n\nclass ArticleView(View):\n    @wrap\n    def get(")
        (root / VIEWS).write_text(text)
    state = built(tmp_path, edit)
    likely_note(call(state, 'request.GET.get("page")', "request.GET.get"), "shop.wrappers.wrap wraps it")
    state[0].close()


# -- when the rule stops applying --------------------------------------------------------------------------------------------

def edge_of(store, text, root, name):
    where = line_of(root, VIEWS, text)
    return store.db.execute("SELECT resolution, target, note, candidates FROM edges WHERE tier = 'saved' AND kind = 'calls' "
                            "AND file = ? AND line = ? AND name = ?", (VIEWS, where, name)).fetchone()


def test_a_row_whose_class_is_no_longer_routed_goes_back_to_what_certification_gave(tmp_path):
    store, root, _found = built(tmp_path)
    assert edge_of(store, 'request.GET.get("page")', root, "request.GET.get")[0] == "semantic"
    with store.db:
        store.db.execute("DELETE FROM framework_entries WHERE target = 'shop.views.ArticleView'")
    counts = viewrequest.apply(store.db, "saved")
    assert counts["restored"] == 6             # the calls of ArticleView's methods the rule had typed
    assert edge_of(store, 'request.GET.get("page")', root, "request.GET.get") == ("unknown", None, None, "[]")
    # Jedi answered this one and certification downgraded it, so it returns unknown with Jedi's answer as the candidate
    resolution, target, note, candidates = edge_of(store, 'self.request.GET.get("tab")', root, "self.request.GET.get")
    assert (resolution, target) == ("unknown", None) and note.startswith("restored: a rule that typed this call") \
        and candidates == '["typing.Mapping.get"]'
    store.close()


def test_a_user_row_goes_back_when_its_view_is_no_longer_routed(tmp_path):
    store, root, _found = built(tmp_path)
    assert edge_of(store, 'request.user.email_user("hello"', root, "request.user.email_user")[0] == "semantic"
    with store.db:
        store.db.execute("DELETE FROM framework_entries WHERE target = 'shop.views.home'")
    counts = viewrequest.apply(store.db, "saved")
    assert counts["restored"] == 2             # has_perm (likely) and email_user (certain) of the view
    assert edge_of(store, 'request.user.email_user("hello"', root, "request.user.email_user") == ("unknown", None, None, "[]")
    assert edge_of(store, 'request.user.has_perm("shop.view")', root, "request.user.has_perm") == ("unknown", None, None, "[]")
    store.close()


# -- the hooks Django calls on a routed class view ---------------------------------------------------------------------------

HOOK_CLASS = ("\n\nclass Listing(TemplateView):\n    def get_context_data(self, **kwargs):\n        return kwargs\n\n"
              "    def helper(self):\n        return None\n\n    def dispatch(self, request, *args, **kwargs):\n"
              "        return super().dispatch(request, *args, **kwargs)\n")


def test_a_hook_django_calls_on_a_routed_class_view_shows_as_run_by_django(tmp_path):
    def edit(root):
        append(VIEWS, HOOK_CLASS)(root)
        urls = (root / "shop/urls.py").read_text()
        (root / "shop/urls.py").write_text(urls.replace("]\n", '    path("listing/", views.Listing.as_view()),\n]\n'))
        text = (root / VIEWS).read_text().replace("from django.views.generic import View",
                                                  "from django.views.generic import TemplateView, View")
        (root / VIEWS).write_text(text)
    store, _root, _found = built(tmp_path, edit)
    (route,) = urlconf.routes_to(store.db, "shop.views.Listing.get_context_data")
    assert (route["via"], route["certainty"], route["class"]) == ("hook", "likely", "shop.views.Listing")
    assert urlconf.routes_to(store.db, "shop.views.Listing.dispatch")[0]["via"] == "hook"
    assert urlconf.routes_to(store.db, "shop.views.Listing.helper") == []
    (entry,) = urlconf.routes_to(store.db, "shop.views.Listing")
    assert "shop.views.Listing.get_context_data" in entry["may_run"]
    store.close()
