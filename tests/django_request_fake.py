"""A hand written stand-in for the parts of Django that the admin site and view request rules read, with Django's own module and
class names. It extends the stand-in of `test_unwrap.py` with the admin site (a `LazyObject` whose `_setup` builds the app
config's `default_site`), the request classes, `QueryDict`, the session engines, the view decorators and `SESSION_ENGINE`'s default.
The rules read this source and never run it, so each class is only as long as the rule needs."""
import json
import shutil
from pathlib import Path

from contextcloud.indexer import Indexer
from contextcloud.store import Store
from fakeenv import install
from test_unwrap import DJANGO

FAKE_DJANGO = {
    **DJANGO,
    "django/apps/__init__.py": (
        "class AppConfig:\n    name = ''\n\n\nclass Apps:\n    def get_app_config(self, label):\n        return None\n\n\n"
        "apps = Apps()\n"),
    "django/conf/__init__.py": "",
    "django/conf/global_settings.py": (
        'SESSION_ENGINE = "django.contrib.sessions.backends.db"\nDEBUG = False\nAUTH_USER_MODEL = "auth.User"\nMIDDLEWARE = []\n'),
    "django/utils/functional.py": (
        "def new_method_proxy(func):\n    def inner(self, *args):\n        return func(self._wrapped, *args)\n    return inner\n\n\n"
        "class LazyObject:\n    _wrapped = None\n\n    def __init__(self):\n        self._wrapped = None\n\n"
        "    def _setup(self):\n        raise NotImplementedError\n\n    __getattr__ = new_method_proxy(getattr)\n"),
    "django/utils/deprecation.py": (
        "class MiddlewareMixin:\n    def __init__(self, get_response):\n        self.get_response = get_response\n\n"
        "    def __call__(self, request):\n        response = self.process_request(request)\n"
        "        return self.process_response(request, response)\n"),
    "django/utils/module_loading.py": "def import_string(dotted_path):\n    return None\n",
    "django/utils/datastructures.py": (
        "class MultiValueDict(dict):\n    def get(self, key, default=None):\n        return default\n\n"
        "    def getlist(self, key, default=None):\n        return []\n"),
    "django/http/__init__.py": (
        "from django.http.request import HttpRequest, QueryDict\n\n\n"
        "class HttpResponse:\n    def __init__(self, content=''):\n        self.content = content\n"),
    "django/http/request.py": (
        "from django.utils.datastructures import MultiValueDict\n\n\n"
        "class HttpRequest:\n    def get_host(self):\n        return ''\n\n    def build_absolute_uri(self, location=None):\n"
        "        return ''\n\n    def is_secure(self):\n        return False\n\n\n"
        "class QueryDict(MultiValueDict):\n    def copy(self):\n        return self\n\n    def urlencode(self, safe=None):\n"
        "        return ''\n"),
    "django/core/__init__.py": "",
    "django/core/handlers/__init__.py": "",
    "django/core/handlers/wsgi.py": (
        "from django.http.request import HttpRequest\n\n\nclass WSGIRequest(HttpRequest):\n"
        "    GET = property(lambda self: None)\n    POST = property(lambda self: None)\n"),
    "django/core/handlers/asgi.py": (
        "from django.http.request import HttpRequest\n\n\nclass ASGIRequest(HttpRequest):\n"
        "    GET = property(lambda self: None)\n    POST = property(lambda self: None)\n"),
    "django/contrib/__init__.py": "",
    "django/contrib/admin/__init__.py": "from django.contrib.admin.sites import AdminSite, site\n",
    "django/contrib/admin/apps.py": (
        "from django.apps import AppConfig\n\n\nclass SimpleAdminConfig(AppConfig):\n"
        "    default_site = 'django.contrib.admin.sites.AdminSite'\n    name = 'django.contrib.admin'\n\n\n"
        "class AdminConfig(SimpleAdminConfig):\n    default = True\n"),
    "django/contrib/admin/sites.py": (
        "from django.apps import apps\nfrom django.utils.functional import LazyObject\n"
        "from django.utils.module_loading import import_string\n\n\n"
        "class AdminSite:\n    def register(self, model_or_iterable, admin_class=None, **options):\n        pass\n\n"
        "    def unregister(self, model_or_iterable):\n        pass\n\n    def has_permission(self, request):\n"
        "        return True\n\n\n"
        "class DefaultAdminSite(LazyObject):\n    def _setup(self):\n"
        "        AdminSiteClass = import_string(apps.get_app_config('admin').default_site)\n"
        "        self._wrapped = AdminSiteClass()\n\n    def __repr__(self):\n        return repr(self._wrapped)\n\n\n"
        "site = DefaultAdminSite()\n"),
    "django/contrib/auth/__init__.py": "",
    "django/contrib/auth/models.py": (
        "class AbstractBaseUser:\n    def set_password(self, raw_password):\n        pass\n\n    def check_password(self, raw_password):\n        return True\n\n    def save(self):\n        pass\n\n\n"
        "class PermissionsMixin:\n    def has_perm(self, perm, obj=None):\n        return True\n\n\n"
        "class AbstractUser(AbstractBaseUser, PermissionsMixin):\n    def email_user(self, subject, message):\n        pass\n\n\n"
        "class User(AbstractUser):\n    pass\n\n\n"
        "class AnonymousUser:\n    def has_perm(self, perm, obj=None):\n        return False\n\n"
        "    def set_password(self, raw_password):\n        raise NotImplementedError\n\n    def check_password(self, raw_password):\n        return False\n"),
    "django/contrib/auth/middleware.py": (
        "from django.utils.functional import LazyObject\n\n\n"
        "class AuthenticationMiddleware:\n    def process_request(self, request):\n"
        "        request.user = LazyObject()\n"),
    "django/contrib/auth/backends.py": "class ModelBackend:\n    def get_user(self, user_id):\n        return None\n",
    "django/contrib/auth/mixins.py": (
        "class AccessMixin:\n    def handle_no_permission(self):\n        return None\n\n\n"
        "class LoginRequiredMixin(AccessMixin):\n    def dispatch(self, request, *args, **kwargs):\n"
        "        if not request.user.is_authenticated:\n            return self.handle_no_permission()\n"
        "        return super().dispatch(request, *args, **kwargs)\n"),
    "django/contrib/sessions/middleware.py": "class SessionMiddleware:\n    def process_request(self, request):\n        pass\n",
    "django/utils/decorators.py": "def method_decorator(decorator, name=''):\n    return decorator\n",
    "django/views/__init__.py": "",
    "django/views/generic/__init__.py": "from django.views.generic.base import TemplateView, View\n",
    "django/views/generic/base.py": (
        "classonlymethod = classmethod\n\n\n"
        "class View:\n    http_method_names = ['get', 'post']\n\n    @classonlymethod\n    def as_view(cls, **initkwargs):\n"
        "        def view(request, *args, **kwargs):\n            self = cls(**initkwargs)\n"
        "            self.setup(request, *args, **kwargs)\n            return self.dispatch(request, *args, **kwargs)\n"
        "        return view\n\n    def setup(self, request, *args, **kwargs):\n        self.request = request\n"
        "        self.args = args\n        self.kwargs = kwargs\n\n"
        "    def dispatch(self, request, *args, **kwargs):\n"
        "        handler = getattr(self, request.method.lower(), None)\n        return handler(request, *args, **kwargs)\n\n\n"
        "class TemplateView(View):\n    def get(self, request, *args, **kwargs):\n        return None\n\n"
        "    def get_context_data(self, **kwargs):\n        return kwargs\n"),
    "django/contrib/auth/decorators.py": (
        "def login_required(function=None, redirect_field_name='next', login_url=None):\n"
        "    def decorator(view_func):\n        def _view_wrapper(request, *args, **kwargs):\n"
        "            return view_func(request, *args, **kwargs)\n        return _view_wrapper\n"
        "    if function:\n        return decorator(function)\n    return decorator\n"),
    "django/views/decorators/__init__.py": "",
    "django/views/decorators/http.py": (
        "def require_http_methods(request_method_list):\n    def decorator(func):\n"
        "        def inner(request, *args, **kwargs):\n            return func(request, *args, **kwargs)\n"
        "        return inner\n    return decorator\n\n\nrequire_POST = require_http_methods(['POST'])\n"),
    "django/views/decorators/csrf.py": (
        "def csrf_exempt(view_func):\n    def wrapper_view(*args, **kwargs):\n        return view_func(*args, **kwargs)\n"
        "    return wrapper_view\n"),
    "django/contrib/sessions/__init__.py": "",
    "django/contrib/sessions/backends/__init__.py": "",
    "django/contrib/sessions/backends/base.py": (
        "class SessionBase:\n    def get(self, key, default=None):\n        return default\n\n"
        "    def pop(self, key, default=None):\n        return default\n\n    def flush(self):\n        pass\n\n"
        "    def delete(self, session_key=None):\n        pass\n"),
    "django/contrib/sessions/backends/db.py": (
        "from django.contrib.sessions.backends.base import SessionBase\n\n\nclass SessionStore(SessionBase):\n"
        "    def delete(self, session_key=None):\n        pass\n"),
    "django/contrib/sessions/backends/cache.py": (
        "from django.contrib.sessions.backends.base import SessionBase\n\n\nclass SessionStore(SessionBase):\n"
        "    def delete(self, session_key=None):\n        pass\n\n    def flush(self):\n        pass\n"),
}

# A package that is not Django's, to show a view that gets another request type is left alone.
DRF = {
    "rest_framework/__init__.py": "",
    "rest_framework/views.py": (
        "from django.views.generic import View\n\n\nclass APIView(View):\n    def dispatch(self, request, *args, **kwargs):\n"
        "        request = self.initialize_request(request)\n        self.request = request\n"
        "        return super().dispatch(request, *args, **kwargs)\n"),
    "rest_framework/decorators.py": "def api_view(http_method_names=None):\n    def decorator(func):\n        return func\n    return decorator\n",
}


# -- an index of the case, and its calls -------------------------------------------------------------------------------------

CASE = Path(__file__).resolve().parent / "request_case"


def build(tmp_path, edit=None, case=CASE):
    """Index a copy of `request_case` (or another `case` directory) against the stand-in Django; `edit(root)` changes the copy
    first. The packages live under `tmp_path`, outside the workspace root."""
    site = tmp_path / "site-packages"
    install(site, "Django", "6.1.3", FAKE_DJANGO)
    install(site, "djangorestframework", "3.16.0", DRF)
    root = tmp_path / "ws"
    shutil.copytree(case, root)
    if edit:
        edit(root)
    store = Store(tmp_path / "index.sqlite")
    Indexer(root, store, sys_path=(str(site),)).index_all()
    store.db.commit()
    return store, root


def read(store):
    """{(file, line, name): (resolution, target, note, candidates)} of the calls, one entry for each site."""
    found = {}
    for file, line, name, resolution, target, note, candidates in store.db.execute(
            "SELECT file, line, name, resolution, target, note, candidates FROM edges WHERE tier = 'saved' AND kind = 'calls'"):
        found.setdefault((file, line, name.replace("\n", "").replace(" ", "")), []).append(
            (resolution, target, note, json.loads(candidates)))
    return found


def line_of(root, file, text):
    for number, line in enumerate((Path(root) / file).read_text().splitlines(), 1):
        if text in line:
            return number
    raise AssertionError(text)


def one(found, root, file, text, name=None):
    """The one entry of the call written as `text` in `file` (its callee is `name`, else the text up to its bracket)."""
    name = name or text.split("(")[0]
    entries = found[(file, line_of(root, file, text), name.replace(" ", ""))]
    assert len(entries) == 1, entries
    return entries[0]
