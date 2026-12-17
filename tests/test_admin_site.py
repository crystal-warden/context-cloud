"""The default admin site (contextcloud/adminsite.py): `admin.site.register(Topic)` runs `AdminSite.register`.

`django.contrib.admin.site` is a `LazyObject` over the class the admin app config's `default_site` names. The case is the
storefront of `tests/request_case/` (`admin.py`), against the stand-in Django of `django_request_fake.py`, whose `sites.py`
has Django's `DefaultAdminSite._setup`.
"""
import shutil

import pytest

from contextcloud import adminsite
from contextcloud.indexer import Indexer
from contextcloud.store import Store
from django_request_fake import CASE, FAKE_DJANGO, build, install, line_of, one, read

ADMIN = "storefront/admin.py"
SITE = "django.contrib.admin.sites.AdminSite"


def built(tmp_path, edit=None):
    store, root = build(tmp_path, edit)
    return store, root, read(store)


def row(state, text, name):
    _store, root, found = state
    return one(found, root, ADMIN, text, name)


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    state = built(tmp_path_factory.mktemp("admin"))
    yield state
    state[0].close()


@pytest.mark.parametrize("text, name, method", [
    ("admin.site.register(Topic)", "admin.site.register", "register"),
    ("site.unregister(Topic)", "site.unregister", "unregister"),
    ("admin.site.has_permission(None)", "admin.site.has_permission", "has_permission"),
])
def test_a_call_on_the_default_site_runs_the_default_site_class_when_the_settings_prove_it(base, text, name, method):
    resolution, target, note, _candidates = row(base, text, name)
    assert (resolution, target) == ("semantic", f"{SITE}.{method}"), note
    assert note.startswith("unwrapped: admin site") and "django.contrib.admin.sites.AdminSite()" in note


def test_a_method_the_site_class_does_not_define_stays_unknown_and_unnoted(base):
    assert row(base, "admin.site.nonsense(Topic)", "admin.site.nonsense") == ("unknown", None, None, [])


def replace_in_settings(old, new):
    def edit(root):
        path = root / "storefront/settings.py"
        path.write_text(path.read_text().replace(old, new))
    return edit


def test_a_project_admin_config_with_its_own_default_site_names_that_class_certain(tmp_path):
    def edit(root):
        replace_in_settings('"django.contrib.admin"', '"storefront.adminconf.StoreAdminConfig"')(root)
        (root / "storefront/adminconf.py").write_text(
            "from django.contrib.admin.apps import AdminConfig\n\n\nclass StoreAdminConfig(AdminConfig):\n"
            "    default_site = 'storefront.sites.StoreAdminSite'\n")
        (root / "storefront/sites.py").write_text(
            "from django.contrib.admin import AdminSite\n\n\nclass StoreAdminSite(AdminSite):\n"
            "    def register(self, model_or_iterable, admin_class=None, **options):\n        pass\n")
    state = built(tmp_path, edit)
    resolution, target, note, _candidates = row(state, "admin.site.register(Topic)", "admin.site.register")
    assert (resolution, target) == ("semantic", "storefront.sites.StoreAdminSite.register"), note
    # a method that class does not override runs the base class's
    assert row(state, "site.unregister(Topic)", "site.unregister")[:2] == ("semantic", f"{SITE}.unregister")
    state[0].close()


def test_a_default_site_that_is_not_a_literal_makes_the_call_likely_with_djangos_own_default(tmp_path):
    def edit(root):
        replace_in_settings('"django.contrib.admin"', '"storefront.adminconf.StoreAdminConfig"')(root)
        (root / "storefront/adminconf.py").write_text(
            "from django.contrib.admin.apps import AdminConfig\n\n\nclass StoreAdminConfig(AdminConfig):\n"
            "    default_site = 'storefront.sites.' + 'StoreAdminSite'\n")
    state = built(tmp_path, edit)
    resolution, target, note, candidates = row(state, "admin.site.register(Topic)", "admin.site.register")
    assert (resolution, target, candidates) == ("heuristic", None, [f"{SITE}.register"])
    assert "gives no literal default_site" in note
    state[0].close()


def test_installed_apps_that_is_not_read_makes_the_call_likely(tmp_path):
    state = built(tmp_path, replace_in_settings('INSTALLED_APPS = [', 'INSTALLED_APPS = list(x for x in ['))
    resolution, _target, note, candidates = row(state, "admin.site.register(Topic)", "admin.site.register")
    assert (resolution, candidates) == ("heuristic", [f"{SITE}.register"]) and "INSTALLED_APPS is not read" in note
    state[0].close()


def test_an_admin_app_that_is_not_installed_makes_the_call_likely(tmp_path):
    state = built(tmp_path, replace_in_settings('    "django.contrib.admin",\n', ""))
    resolution, _target, note, _candidates = row(state, "admin.site.register(Topic)", "admin.site.register")
    assert resolution == "heuristic" and "do not read one app with the label admin" in note
    state[0].close()


def test_code_that_writes_site_or_the_method_makes_the_call_likely(tmp_path):
    def edit(root):
        (root / "storefront/swap.py").write_text("from django.contrib import admin\n\n\ndef swap(other):\n    admin.site = other\n")
    state = built(tmp_path, edit)
    resolution, target, note, candidates = row(state, "admin.site.register(Topic)", "admin.site.register")
    assert (resolution, target, candidates) == ("heuristic", None, [f"{SITE}.register"])
    assert "the workspace writes site or the method" in note
    state[0].close()


def test_a_django_whose_site_is_not_built_by_setup_is_not_proved(tmp_path):
    changed = dict(FAKE_DJANGO)
    sites = changed["django/contrib/admin/sites.py"]
    assert "import_string(apps.get_app_config('admin').default_site)" in sites
    changed["django/contrib/admin/sites.py"] = sites.replace(
        "import_string(apps.get_app_config('admin').default_site)", "import_string('x.y')")
    site = tmp_path / "site-packages"
    install(site, "Django", "6.1.3", changed)
    root = tmp_path / "ws"
    shutil.copytree(CASE, root)
    store = Store(tmp_path / "index.sqlite")
    Indexer(root, store, sys_path=(str(site),)).index_all()
    store.db.commit()
    resolution, _target, note, _candidates = one(read(store), root, ADMIN, "admin.site.register(Topic)", "admin.site.register")
    assert resolution == "heuristic" and "DefaultAdminSite._setup is not import_string" in note
    store.close()


def test_a_row_that_stops_qualifying_goes_back_to_what_certification_gave(tmp_path):
    store, root = build(tmp_path)
    where = line_of(root, ADMIN, "admin.site.register(Topic)")

    def edge():
        return store.db.execute("SELECT resolution, target, note FROM edges WHERE tier = 'saved' AND kind = 'calls' AND file = ? "
                                "AND line = ? AND name = 'admin.site.register'", (ADMIN, where)).fetchone()
    assert edge()[0] == "semantic"
    with store.db:       # the file no longer imports the admin module, so nothing says what `admin` is
        store.db.execute("UPDATE edges SET name = 'other.site.register' WHERE tier = 'saved' AND kind = 'calls' AND file = ? "
                         "AND line = ? AND name = 'admin.site.register'", (ADMIN, where))
    counts = adminsite.apply(store.db, "saved")
    assert counts["restored"] == 1
    assert store.db.execute("SELECT resolution, target, note FROM edges WHERE tier = 'saved' AND kind = 'calls' AND file = ? "
                            "AND line = ? AND name = 'other.site.register'", (ADMIN, where)).fetchone() == ("unknown", None, None)
    store.close()
