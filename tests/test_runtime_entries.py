"""The functions Django's runtime calls that no call statement names (contextcloud/runtimeentries.py): signal receivers, management
commands, admin hooks, model and form methods and `AppConfig.ready`, as `calls` and `reaches` show them.

The workspace is tests/runtime_case, a small shop, indexed against the hand written Django stand-in of django_request_fake.py with
the signal, command, form and admin classes added. The rules read that source and never run it.
"""
import json
import shutil
import sqlite3
from pathlib import Path

import pytest

from contextcloud import cli, runtimeentries, signalsenders
from contextcloud.indexer import Indexer
from contextcloud.store import Store

from django_request_fake import FAKE_DJANGO
from fakeenv import install

CASE = Path(__file__).resolve().parent / "runtime_case"

DJANGO_MORE = {
    **FAKE_DJANGO,
    "django/dispatch/__init__.py": "from django.dispatch.dispatcher import Signal, receiver\n",
    "django/dispatch/dispatcher.py": (
        "class Signal:\n    def connect(self, receiver, sender=None, weak=True, dispatch_uid=None):\n        pass\n\n"
        "    def send(self, sender, **named):\n        return []\n\n    def send_robust(self, sender, **named):\n        return []\n\n\n"
        "def receiver(signal, **kwargs):\n    def decorator(func):\n        return func\n    return decorator\n"),
    "django/db/models/signals.py": (
        "from django.dispatch import Signal\n\n\nclass ModelSignal(Signal):\n    pass\n\n\npre_save = ModelSignal()\npost_save = ModelSignal()\n"
        "pre_delete = ModelSignal()\npost_delete = ModelSignal()\nm2m_changed = Signal()\n"),
    "django/db/models/__init__.py": FAKE_DJANGO["django/db/models/__init__.py"] + "from django.db.models.deletion import CASCADE, PROTECT, SET_NULL\n",
    "django/shortcuts.py": (
        "def get_object_or_404(klass, *args, **kwargs):\n    return None\n\n\n"
        "async def aget_object_or_404(klass, *args, **kwargs):\n    return None\n"),
    "django/contrib/sites/__init__.py": "",
    "django/contrib/sites/models.py": "from django.db.models import Model\n\n\nclass Site(Model):\n    pass\n",
    "django/db/models/deletion.py": "CASCADE = 1\nPROTECT = 2\nSET_NULL = 3\n",
    "django/core/signals.py": "from django.dispatch import Signal\n\nrequest_finished = Signal()\n",
    "django/core/management/__init__.py": "",
    "django/core/management/base.py": (
        "class BaseCommand:\n    def add_arguments(self, parser):\n        pass\n\n    def handle(self, *args, **options):\n"
        "        raise NotImplementedError\n"),
    "django/forms/__init__.py": (
        "from django.forms.fields import CharField\nfrom django.forms.forms import BaseForm, Form\n"
        "from django.forms.models import BaseModelForm, ModelForm\n"),
    "django/forms/fields.py": "class CharField:\n    def __init__(self, *a, **k):\n        pass\n",
    "django/forms/forms.py": (
        "class BaseForm:\n    def clean(self):\n        return {}\n\n\nclass Form(BaseForm):\n    pass\n"),
    "django/forms/models.py": (
        "from django.forms.forms import BaseForm\n\n\nclass BaseModelForm(BaseForm):\n    def save(self, commit=True):\n"
        "        return None\n\n\nclass ModelForm(BaseModelForm):\n    pass\n"),
    "django/contrib/admin/__init__.py": (
        "from django.contrib.admin.decorators import action, display, register\n"
        "from django.contrib.admin.filters import SimpleListFilter\nfrom django.contrib.admin.options import ModelAdmin\n"
        "from django.contrib.admin.sites import AdminSite, site\n"),
    "django/contrib/admin/decorators.py": (
        "def register(*models, site=None):\n    def decorator(admin_class):\n        return admin_class\n    return decorator\n\n\n"
        "def action(function=None, *, description=None):\n    def decorator(func):\n        return func\n"
        "    return decorator if function is None else decorator(function)\n\n\n"
        "def display(function=None, *, description=None):\n    def decorator(func):\n        return func\n"
        "    return decorator if function is None else decorator(function)\n"),
    "django/contrib/admin/filters.py": (
        "class ListFilter:\n    def __init__(self, request, params, model, model_admin):\n        pass\n\n"
        "    def has_output(self):\n        return True\n\n\n"
        "class SimpleListFilter(ListFilter):\n    def lookups(self, request, model_admin):\n        raise NotImplementedError\n\n"
        "    def queryset(self, request, queryset):\n        raise NotImplementedError\n"),
    "django/contrib/admin/options.py": (
        "class BaseModelAdmin:\n    def has_delete_permission(self, request, obj=None):\n        return True\n\n\n"
        "class ModelAdmin(BaseModelAdmin):\n    def __init__(self, model, admin_site):\n        self.model = model\n\n"
        "    def get_queryset(self, request):\n        return None\n\n"
        "    def get_changelist(self, request, **kwargs):\n        return None\n\n"
        "    def save_model(self, request, obj, form, change):\n        pass\n\n"
        "    def __repr__(self):\n        return 'admin'\n"),
}


# An installed package of the workspace's own invention, with models that point at the workspace and models the workspace points at.
STOCK_PACKAGE = {
    "stockpkg/__init__.py": "",
    # a manager whose queryset class replaces `iterator`, and one that narrows Django's queryset
    "stockpkg/managers.py": (
        "from django.db.models import Manager, QuerySet\n\n\nclass SubclassQuerySet(QuerySet):\n    def iterator(self, chunk_size=None):\n        return iter([])\n\n\n"
        "class SubclassManager(Manager):\n    def get_queryset(self):\n        return SubclassQuerySet(self.model, using=self._db)\n\n\n"
        "class ActiveManager(Manager):\n    def get_queryset(self):\n        return super().get_queryset().filter(active='yes')\n"),
    "stockpkg/models.py": (
        "from django.conf import settings\nfrom django.db import models\n\nfrom stockpkg.managers import ActiveManager\n\n\n"
        "class Ledger(models.Model):\n    warehouse = models.ForeignKey('inventory.Warehouse', on_delete=models.CASCADE)\n\n\n"
        "class Receipt(models.Model):\n    ledger = models.ForeignKey(Ledger, on_delete=models.CASCADE)\n\n\n"
        "class Operator(models.Model):\n    name = models.CharField()\n\n\n"
        "class Permit(models.Model):\n    active = models.CharField()\n    objects = ActiveManager()\n\n\n"
        "class Badge(models.Model):\n    operator = models.ForeignKey(Operator, on_delete=models.CASCADE)\n\n\n"
        # a model that turns itself into a proxy of Operator when its own app is installed, as a token model of a package does
        "class Desk(Operator):\n    class Meta:\n        proxy = 'stockpkg' in settings.INSTALLED_APPS\n"
        "        abstract = 'stockpkg' not in settings.INSTALLED_APPS\n"),
}


def build(tmp_path, edit=None):
    site = tmp_path / "site-packages"
    install(site, "Django", "6.1.3", DJANGO_MORE)
    install(site, "stockpkg", "1.0", STOCK_PACKAGE)
    root = tmp_path / "ws"
    shutil.copytree(CASE, root)
    if edit:
        edit(root)
    store = Store(tmp_path / "index.sqlite")
    Indexer(root, store, sys_path=(str(site),)).index_all()
    store.db.commit()
    return store, root


@pytest.fixture(scope="module")
def index(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("runtime")
    store, _root = build(tmp)
    store.close()
    return tmp / "index.sqlite"


@pytest.fixture(autouse=True)
def wide_terminal(monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")


def run(capsys, *argv):
    code = cli.main(list(argv))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def rows(index, kind):
    db = sqlite3.connect(index)
    try:
        return {(f, l, d, p, r, t) for f, l, d, p, r, t in db.execute(
            "SELECT file, line, declared_by, pattern, route_name, target FROM framework_entries WHERE kind = ?", (kind,))}
    finally:
        db.close()


def test_receivers_are_found_by_decorator_and_by_connect(index):
    found = rows(index, "signal_receiver")
    post_save = "django.db.models.signals.post_save"
    assert ("shop/signals.py", 10, "receiver", post_save, "shop.models.Order", "shop.signals.stamp_order") in found
    assert ("shop/signals.py", 15, "receiver", "shop.signals.order_paid", None, "shop.signals.email_receipt") in found
    assert ("shop/signals.py", 20, "receiver", "django.core.signals.request_finished", None, "shop.signals.log_both") in found
    assert ("shop/signals.py", 20, "receiver", "shop.signals.order_paid", None, "shop.signals.log_both") in found
    assert ("shop/apps.py", 12, "connect", post_save, "shop.models.Order", "shop.signals.audit_order") in found
    assert not any(target.endswith("never_connected") for *_rest, target in found)
    assert len([row for row in found if row[0] in ("shop/signals.py", "shop/apps.py") and row[1] != 16 and row[1] != 19]) == 5


def test_a_workspace_send_is_recorded_with_the_function_that_sends(index):
    sends = rows(index, "signal_send")
    assert ("shop/billing.py", 6, "send", "shop.signals.order_paid", None, "shop.billing.settle") in sends
    assert ("shop/billing.py", 14, "send", "shop.signals.order_paid", "shop.models.Invoice", "shop.billing.settle_invoice") in sends
    assert ("shop/billing.py", 18, "send_robust", "shop.signals.order_paid", '"shop.Order"', "shop.billing.settle_by_text") in sends


def test_calls_shows_a_receiver_as_run_by_django_and_a_sender_as_calling_it(index, capsys):
    code, out, _ = run(capsys, "calls", "shop.signals.email_receipt", "--index", str(index))
    assert code == 0
    assert "django  likely  shop/signals.py:15  [when shop.signals.order_paid is sent, connected by receiver, sent in " \
           "shop.billing.settle, shop.billing.settle_by_text, shop.billing.settle_invoice]" in out
    assert out.count("django  Django calls it when the action in brackets happens") == 1
    code, out, _ = run(capsys, "calls", "shop.billing.settle", "--index", str(index))
    assert "signal  likely  shop.signals.email_receipt  [shop.signals.order_paid, sent at shop/billing.py:6, connected at " \
           "shop/signals.py:15]" in out
    assert "signal  likely  shop.signals.log_both" in out
    assert "callees (6):" in out


def test_the_json_names_entries_and_signal_receivers(index, capsys):
    code, out, _ = run(capsys, "calls", "shop.signals.stamp_order", "--index", str(index), "--json")
    (entry,) = json.loads(out)["entries"]
    assert entry["kind"] == "signal_receiver" and entry["certainty"] == "likely" and entry["sender"] == "shop.models.Order"
    assert entry["about"] == "django.db.models.signals.post_save"
    # inventory/instances.py sends through managers it cannot read, so those sends keep every receiver
    assert [name for name in entry["sent_by"] if not name.startswith("inventory.instances.")] == [
        "inventory.relations.shelve", "shop.billing.place", "shop.models.Order.save"]
    code, out, _ = run(capsys, "calls", "shop.billing.settle", "--index", str(index), "--json")
    receivers = json.loads(out)["signal_receivers"]
    assert sorted(r["receiver"] for r in receivers) == [
        "shop.receipts.paid_for_computed_type", "shop.receipts.paid_for_invoice", "shop.receipts.paid_for_order",
        "shop.signals.email_receipt", "shop.signals.log_both"]
    assert all(r["certainty"] == "likely" and r["signal"] == "shop.signals.order_paid" for r in receivers)


def test_a_command_of_an_installed_app_is_called_by_manage_py(index, capsys):
    assert {(f, d, p, t) for f, _l, d, p, _r, t in rows(index, "management_command")} == {
        ("shop/management/commands/close_books.py", "add_arguments", "close_books",
         "shop.management.commands.close_books.Command.add_arguments"),
        ("shop/management/commands/close_books.py", "handle", "close_books",
         "shop.management.commands.close_books.Command.handle"),
        ("inventory/management/commands/restock.py", "handle", "restock",
         "inventory.management.commands.restock.Command.handle")}
    code, out, _ = run(capsys, "calls", "shop.management.commands.close_books.Command.handle", "--index", str(index))
    assert "[when manage.py runs close_books, as handle]" in out


def test_the_ready_of_an_installed_apps_config_is_called_when_apps_load(index, capsys):
    assert {(p, t) for _f, _l, _d, p, _r, t in rows(index, "app_ready")} == {("shop.apps.ShopConfig", "shop.apps.ShopConfig.ready")}
    code, out, _ = run(capsys, "calls", "shop.apps.ShopConfig.ready", "--index", str(index))
    assert "[when Django loads the app shop.apps.ShopConfig]" in out


def admin_rows(index, admin):
    return {(d, t) for _f, _l, d, p, _r, t in rows(index, "admin_hook") if p == f"shop.admin.{admin}"}


def test_admin_hooks_of_a_registered_admin_only(index, capsys):
    assert admin_rows(index, "OrderAdmin") == {
        ("hook", "shop.admin.OrderAdmin.get_queryset"), ("hook", "shop.admin.OrderAdmin.save_model"),
        ("action", "shop.admin.OrderAdmin.mark_paid"), ("action", "shop.admin.export_orders"),
        ("list_display", "shop.admin.OrderAdmin.status_label"), ("list_display", "shop.models.Order.order_total")}
    code, out, _ = run(capsys, "calls", "shop.admin.OrderAdmin.mark_paid", "--index", str(index))
    assert "[when the admin uses shop.admin.OrderAdmin for shop.models.Order, as action]" in out
    code, out, _ = run(capsys, "calls", "shop.admin.Unregistered.get_queryset", "--index", str(index))
    assert "none the index knows of" in out


def test_an_admin_takes_its_hooks_lists_and_methods_from_workspace_bases(index):
    """InvoiceAdmin is registered by `site.register(Model, Admin)` and inherits from StampedAdmin: the hooks and the list
    methods that class defines are its own rows, in the file of the class that defines them, and a base list is read through
    `Base.list_display + (...)`, `(...) + (...)` and `Base.actions + [...]`."""
    assert admin_rows(index, "InvoiceAdmin") == {
        ("hook", "shop.admin.InvoiceAdmin.__init__"), ("hook", "shop.admin.InvoiceAdmin.save_model"),
        ("hook", "shop.admin.InvoiceAdmin.has_delete_permission"),
        ("hook", "shop.adminbase.StampedAdmin.get_queryset"), ("hook", "shop.adminbase.StampedAdmin.get_changelist"),
        ("action", "shop.adminbase.StampedAdmin.archive"), ("action", "shop.admin.export_orders"),
        ("list_display", "shop.adminbase.StampedAdmin.stamp"), ("list_display", "shop.models.Invoice.ref_code"),
        ("list_display", "shop.models.Invoice.net"),
        ("readonly_fields", "shop.adminbase.StampedAdmin.stamp"), ("readonly_fields", "shop.models.Invoice.net"),
        ("list_filter", "shop.admin.StatusFilter.lookups"), ("list_filter", "shop.admin.StatusFilter.queryset"),
        ("list_filter", "shop.admin.AmountFilter.lookups")}
    inherited = {(f, l) for f, l, _d, p, _r, t in rows(index, "admin_hook")
                 if p == "shop.admin.InvoiceAdmin" and t == "shop.adminbase.StampedAdmin.archive"}
    assert inherited == {("shop/adminbase.py", 26)}


def test_the_nearest_definition_of_a_hook_is_the_row_and_python_names_and_helpers_are_not(index):
    targets = {t for _d, t in admin_rows(index, "InvoiceAdmin")}
    assert "shop.adminbase.StampedAdmin.has_delete_permission" not in targets
    for name in ("__repr__", "housekeeping", "describe"):
        assert not any(t.endswith("." + name) for _f, _l, _d, _p, _r, t in rows(index, "admin_hook"))


def test_a_list_that_is_built_by_a_call_a_conditional_or_a_starred_item_is_not_read_and_is_said_to_be_unread(index):
    assert admin_rows(index, "CreditAdmin") == {
        ("hook", "shop.adminbase.StampedAdmin.get_queryset"), ("hook", "shop.adminbase.StampedAdmin.get_changelist"),
        ("hook", "shop.adminbase.StampedAdmin.has_delete_permission")}
    db = sqlite3.connect(index)
    unread = json.loads(db.execute("SELECT value FROM meta WHERE key = ?", (runtimeentries.UNREAD_META,)).fetchone()[0])
    db.close()
    assert {(u["symbol"], u["what"]) for u in unread if u["symbol"].startswith("shop.")} == {
        ("shop.admin.CreditAdmin", "actions"), ("shop.admin.CreditAdmin", "list_display"),
        ("shop.admin.CreditAdmin", "readonly_fields")}
    assert all(u["pass"] == "admin" and u["why"] for u in unread)


def test_a_list_filter_class_is_listed_by_the_methods_django_calls_on_it(index, capsys):
    code, out, _ = run(capsys, "calls", "shop.admin.StatusFilter.queryset", "--index", str(index))
    assert "[when the admin uses shop.admin.InvoiceAdmin for shop.models.Invoice, as list filter]" in out


def test_model_and_form_methods_django_calls(index):
    assert {t for *_rest, t in rows(index, "model_hook")} == {
        "shop.models.Order.save", "shop.models.Order.clean", "shop.models.Order.__str__", "shop.models.Order.get_absolute_url",
        "shop.models.Invoice.delete", "shop.models.Invoice.full_clean", "shop.models.Invoice.clean_fields",
        "shop.models.Invoice.validate_unique", "inventory.models.Warehouse.save"}
    assert {t for *_rest, t in rows(index, "form_hook")} == {
        "shop.forms.CheckoutForm.clean", "shop.forms.CheckoutForm.clean_email", "shop.forms.OrderForm.clean_total",
        "shop.forms.OrderForm.save"}


def test_every_row_is_likely(index):
    db = sqlite3.connect(index)
    kinds = ",".join("?" * len(runtimeentries.KINDS))
    assert db.execute(f"SELECT DISTINCT reached FROM framework_entries WHERE kind IN ({kinds})", runtimeentries.KINDS).fetchall() \
        == [("likely",)]
    db.close()


def test_reaches_follows_a_signal_send_to_its_receiver_at_likely(index, capsys):
    code, out, _ = run(capsys, "reaches", "shop.billing.settle", "--protected", "shop.signals.email_receipt", "--index",
                       str(index), "--json")
    answer = json.loads(out)
    assert answer["certainty"] == "likely" and answer["path"] == ["shop.billing.settle", "shop.signals.email_receipt"]
    assert answer["witness"][0]["by"] == "signal send"
    code, out, _ = run(capsys, "reaches", "shop.billing.quiet", "--protected", "shop.signals.email_receipt", "--index",
                       str(index), "--json")
    assert json.loads(out)["certainty"] != "certain"


def test_an_index_made_with_the_old_kind_check_is_opened_and_keeps_its_rows(tmp_path):
    db = sqlite3.connect(tmp_path / "old.sqlite")
    from contextcloud import urlconf
    db.executescript(urlconf.SCHEMA.replace("kind        TEXT NOT NULL,", "kind        TEXT NOT NULL CHECK (kind IN ('route_function')),", 1))
    db.execute("INSERT INTO framework_entries (file, tier, line, kind, module, target) VALUES ('a.py', 'saved', 1, 'route_function', 'a', 'a.f')")
    urlconf.allow_kinds(db)
    db.execute("INSERT INTO framework_entries (file, tier, line, kind, module, target) VALUES ('a.py', 'saved', 2, 'app_ready', 'a', 'a.g')")
    assert db.execute("SELECT count(*) FROM framework_entries").fetchone() == (2,)
    db.close()


def callees(index, capsys, function):
    code, out, _ = run(capsys, "calls", function, "--index", str(index), "--json")
    assert code == 0
    return {(r["receiver"], r["signal"].rsplit(".", 1)[-1]) for r in json.loads(out)["signal_receivers"]}


def test_a_send_with_a_literal_sender_drops_the_receivers_of_another_literal_sender(index, capsys):
    found = {receiver for receiver, _signal in callees(index, capsys, "shop.billing.settle_invoice")}
    assert found == {"shop.signals.email_receipt", "shop.signals.log_both", "shop.receipts.paid_for_invoice",
                     "shop.receipts.paid_for_computed_type"}


def test_a_send_whose_sender_is_not_literal_keeps_every_receiver(index, capsys):
    found = {receiver for receiver, _signal in callees(index, capsys, "shop.billing.settle")}
    assert found == {"shop.signals.email_receipt", "shop.signals.log_both", "shop.receipts.paid_for_invoice",
                     "shop.receipts.paid_for_order", "shop.receipts.paid_for_computed_type"}


def test_a_string_sender_matches_a_class_by_its_model_name(index, capsys):
    found = {receiver for receiver, _signal in callees(index, capsys, "shop.billing.settle_by_text")}
    assert "shop.receipts.paid_for_order" in found and "shop.receipts.paid_for_invoice" not in found


def test_a_model_save_sends_the_model_signals_for_that_model_only(index, capsys):
    found = {receiver for receiver, _signal in callees(index, capsys, "shop.billing.place")}
    assert found == {"shop.signals.stamp_order", "shop.signals.audit_order", "shop.receipts.label_order",
                     "shop.receipts.stamp_anything", "shop.receipts.late_order"}
    found = callees(index, capsys, "shop.billing.bill")
    assert ("shop.receipts.stamp_invoice", "post_save") in found and ("shop.receipts.note_invoice", "pre_save") in found
    assert not any(receiver in ("shop.signals.stamp_order", "shop.receipts.label_order") for receiver, _s in found)


def test_a_delete_sends_for_the_model_when_no_model_cascades_from_it(index, capsys):
    found = {receiver for receiver, _signal in callees(index, capsys, "shop.billing.drop")}
    assert {"shop.receipts.forget_order", "shop.receipts.note_gone"} <= found
    assert "shop.receipts.forget_invoice" not in found and "inventory.handlers.bin_gone" not in found


def test_a_save_of_a_value_whose_model_is_not_known_sends_nothing(index):
    assert not [row for row in rows(index, "signal_send") if row[5] == "shop.billing.save_unknown"]


def test_a_reaches_walk_follows_a_save_to_the_receivers_of_its_model(index, capsys):
    code, out, _ = run(capsys, "reaches", "shop.billing.place", "--protected", "shop.receipts.label_order", "--index", str(index),
                       "--json")
    answer = json.loads(out)
    assert answer["certainty"] == "likely" and answer["path"] == ["shop.billing.place", "shop.receipts.label_order"]
    code, out, _ = run(capsys, "reaches", "shop.billing.place", "--protected", "shop.receipts.stamp_invoice", "--index",
                       str(index), "--json")
    assert json.loads(out)["certainty"] not in ("certain", "likely")


def test_a_connect_inside_a_function_resolves_the_names_that_function_binds(index):
    found = rows(index, "signal_receiver")
    post_save, post_delete = "django.db.models.signals.post_save", "django.db.models.signals.post_delete"
    assert ("shop/apps.py", 16, "connect", "django.db.models.signals.pre_save", "shop.models.Invoice",
            "shop.receipts.note_invoice") in found
    assert ("shop/apps.py", 19, "connect", post_delete, "shop.models.Order", "shop.receipts.note_gone") in found
    assert ("shop/receipts.py", 67, "connect", post_save, "shop.models.Order", "shop.receipts.late_order") in found
    # a model the registry does not hold leaves the sender unnamed, and the receiver stays registered for every sender
    assert ("shop/receipts.py", 84, "connect", post_save, None, "shop.receipts.late_order") in found
    # a name bound twice in the function, and a receiver that is a parameter, are not guessed
    assert not any(line in (73, 78, 82) for _f, line, *_rest in found if _f == "shop/receipts.py" and _rest[0] == "connect")


def test_calls_shows_the_sender_of_a_receiver_and_how_a_model_send_is_made(index, capsys):
    code, out, _ = run(capsys, "calls", "shop.billing.settle_invoice", "--index", str(index))
    assert "shop.receipts.paid_for_invoice  [shop.signals.order_paid from shop.models.Invoice, sent at" in out
    code, out, _ = run(capsys, "calls", "shop.billing.place", "--index", str(index))
    assert "[django.db.models.signals.post_save from shop.models.Order, sent by save at shop/billing.py:23" in out


@pytest.mark.parametrize("receiver, send, expected", [
    (None, "shop.models.Order", True), ("shop.models.Order", None, True), (None, None, True),
    ("shop.models.Order", "shop.models.Order", True), ("shop.models.Order", "shop.models.Invoice", False),
    ("shop.models.Order", "shop.models.OrderChild", False),
    ('"shop.Order"', "shop.models.Order", True), ('"shop.Invoice"', "shop.models.Order", False),
    ("shop.models.Order", '"shop.order"', True), ('"shop.Order"', '"shop.order"', True), ('"a"', '"b"', False)])
def test_two_senders_that_cannot_be_the_same_drop_the_link(receiver, send, expected):
    assert signalsenders.compatible(receiver, send) is expected


def receivers_of(index, capsys, function):
    return {receiver for receiver, _signal in callees(index, capsys, function)}


def test_a_save_in_a_models_own_method_sends_for_the_class_and_its_workspace_subclasses(index, capsys):
    found = receivers_of(index, capsys, "inventory.models.Stamped.refresh")
    assert {"inventory.handlers.pallet_saved", "inventory.handlers.crate_saved", "shop.receipts.stamp_anything"} <= found
    assert not {"inventory.handlers.warehouse_saved", "inventory.handlers.truck_saved", "shop.signals.stamp_order"} & found
    found = receivers_of(index, capsys, "inventory.models.Vehicle.service")
    assert {"inventory.handlers.vehicle_saved", "inventory.handlers.truck_saved"} <= found
    assert not {"inventory.handlers.warehouse_saved", "inventory.handlers.pallet_saved"} & found
    found = receivers_of(index, capsys, "inventory.models.Warehouse.touch")
    assert "inventory.handlers.warehouse_saved" in found and "inventory.handlers.vehicle_saved" not in found


def test_super_save_inside_a_models_save_is_a_send_of_the_class_and_its_subclasses(index, capsys):
    found = receivers_of(index, capsys, "inventory.models.Warehouse.save")
    assert "inventory.handlers.warehouse_saved" in found and "inventory.handlers.pallet_saved" not in found
    code, out, _ = run(capsys, "calls", "inventory.models.Vehicle.service", "--index", str(index), "--json")
    sent = {r["send_sender"] for r in json.loads(out)["signal_receivers"]}
    assert sent == {"inventory.models.Vehicle or a subclass"}


def test_a_delete_sends_for_each_model_that_cascades_and_drops_the_receivers_of_the_others(index, capsys):
    for function in ("inventory.operations.close_warehouse", "inventory.models.Warehouse.retire"):
        found = receivers_of(index, capsys, function)
        assert {"inventory.handlers.warehouse_gone", "inventory.handlers.bin_gone", "inventory.handlers.label_gone"} <= found
        # SET_NULL and PROTECT delete nothing, and the other models are unrelated
        assert not {"inventory.handlers.memo_gone", "inventory.handlers.vessel_gone", "inventory.handlers.vehicle_gone",
                    "shop.receipts.forget_order"} & found
    found = receivers_of(index, capsys, "inventory.operations.remove_bin")
    assert "inventory.handlers.bin_gone" in found and "inventory.handlers.label_gone" in found
    assert "inventory.handlers.warehouse_gone" not in found


def test_a_delete_whose_cascade_is_not_known_keeps_every_receiver(index, capsys):
    every = {"inventory.handlers.warehouse_gone", "inventory.handlers.bin_gone", "inventory.handlers.vessel_gone",
             "inventory.handlers.vehicle_gone", "shop.receipts.forget_order", "shop.receipts.forget_invoice"}
    # a handler that is code, an inherited model, and a model of a package that other packages' models point at
    for function in ("inventory.operations.scuttle", "inventory.models.Vehicle.scrap", "inventory.operations.drop_site"):
        assert every <= receivers_of(index, capsys, function)


def test_a_many_to_many_change_sends_m2m_changed_with_the_through_model(index, capsys):
    found = receivers_of(index, capsys, "inventory.models.Item.retag")
    assert {"inventory.handlers.tags_changed", "inventory.handlers.any_changed"} <= found
    assert not {"inventory.handlers.parts_changed", "inventory.handlers.fitting_changed"} & found
    found = receivers_of(index, capsys, "inventory.operations.retag")
    assert {"inventory.handlers.tags_changed", "inventory.handlers.parts_changed", "inventory.handlers.fitting_changed",
            "inventory.handlers.item_saved"} <= found
    code, out, _ = run(capsys, "calls", "inventory.models.Item.retag", "--index", str(index), "--json")
    assert {r["send_sender"] for r in json.loads(out)["signal_receivers"]} == {"inventory.models.Item.tags.through"}


def test_bulk_calls_and_queryset_update_send_no_save_signal(index):
    assert not [row for row in rows(index, "signal_send") if row[5] == "inventory.operations.bulk_work"]


def test_a_receiver_and_a_connect_in_a_nested_function_are_recorded_and_so_are_sends_in_nested_bodies(index, capsys):
    found = rows(index, "signal_receiver")
    post_save = "django.db.models.signals.post_save"
    assert ("inventory/handlers.py", 93, "receiver", post_save, "inventory.models.Bin",
            "inventory.handlers.install_listeners.bin_saved") in found
    assert ("inventory/handlers.py", 100, "connect", post_save, "inventory.models.Memo",
            "inventory.handlers.install_listeners.memo_saved") in found
    sent = {(row[1], row[3]) for row in rows(index, "signal_send") if row[5] == "inventory.operations.make_tagger"}
    assert (34, "django.db.models.signals.post_save") in sent and (37, "django.db.models.signals.pre_save") in sent
    assert "inventory.handlers.tag_saved" in receivers_of(index, capsys, "inventory.operations.make_tagger")


def site_rows(index, admin):
    module = "inventory.legacy" if admin == "LegacyAdmin" else "inventory.sites"
    db = sqlite3.connect(index)
    try:
        return [(d, t, json.loads(m) or {}) for d, t, m in db.execute(
            "SELECT declared_by, target, may_run FROM framework_entries WHERE kind = 'admin_hook' AND pattern = ?",
            (f"{module}.{admin}",))]
    finally:
        db.close()


def test_a_site_the_workspace_builds_registers_its_admins_like_the_default_site(index):
    found = {(d, t) for d, t, _m in site_rows(index, "WarehouseAdmin")}
    assert ("hook", "inventory.sites.WarehouseAdmin.get_queryset") in found
    assert ("hook", "inventory.sites.WarehouseAdmin.has_delete_permission") in found
    assert ("hook", "inventory.sites.BaseStockAdmin.save_model") in found
    assert site_rows(index, "PalletAdmin"), "a decorator with site= registers the class"


def test_a_method_reached_only_through_super_gets_a_row_that_names_the_caller(index):
    found = {(d, t): m for d, t, m in site_rows(index, "WarehouseAdmin")}
    assert found[("super", "inventory.sites.StockAdmin.get_queryset")]["super_from"] == "inventory.sites.WarehouseAdmin.get_queryset"
    assert found[("super", "inventory.sites.BaseStockAdmin.get_queryset")]["super_from"] == "inventory.sites.StockAdmin.get_queryset"
    # a method that the class's own rows already name is not a second row, and one no override reaches has none
    assert not any(d == "super" and t.endswith("save_model") for (d, t) in found)
    assert not any(d == "super" and t.endswith("has_delete_permission") for (d, t) in found)


def test_calls_says_how_a_super_row_is_reached(index, capsys):
    code, out, _ = run(capsys, "calls", "inventory.sites.StockAdmin.get_queryset", "--index", str(index))
    assert "through super() from inventory.sites.WarehouseAdmin.get_queryset" in out
    code, out, _ = run(capsys, "calls", "inventory.sites.StockAdmin.get_queryset", "--index", str(index), "--json")
    (entry,) = [e for e in json.loads(out)["entries"] if e["about"] == "inventory.sites.WarehouseAdmin"]
    assert entry["why"] == "called through super() from inventory.sites.WarehouseAdmin.get_queryset"
    assert entry["called_from"] == "inventory.sites.WarehouseAdmin.get_queryset" and entry["certainty"] == "likely"


def test_an_admin_on_a_site_no_urlconf_serves_says_so(index, capsys):
    assert {m.get("unserved_site") for _d, _t, m in site_rows(index, "WarehouseAdmin")} == {None}
    assert {m["unserved_site"] for _d, _t, m in site_rows(index, "PalletAdmin")} == {"inventory.sites.hidden_site"}
    # CrateAdmin is registered on the default site too, so its page is served there
    assert all("unserved_site" not in m for _d, _t, m in site_rows(index, "CrateAdmin"))
    code, out, _ = run(capsys, "calls", "inventory.sites.BaseStockAdmin.save_model", "--index", str(index), "--json")
    entries = {e["about"]: e for e in json.loads(out)["entries"]}
    assert entries["inventory.sites.PalletAdmin"]["unserved_site"] == "inventory.sites.hidden_site"
    assert "no URLconf serves the admin site inventory.sites.hidden_site" in entries["inventory.sites.PalletAdmin"]["why"]
    assert entries["inventory.sites.WarehouseAdmin"]["unserved_site"] is None
    code, out, _ = run(capsys, "calls", "inventory.sites.BaseStockAdmin.save_model", "--index", str(index))
    assert "but no URLconf serves the admin site inventory.sites.hidden_site" in out


def test_calls_says_when_an_admin_list_could_not_be_read(index, capsys):
    code, out, _ = run(capsys, "calls", "inventory.sites.PalletAdmin", "--index", str(index))
    assert "admin list not read" in out and "list_display of inventory.sites.PalletAdmin" in out
    code, out, _ = run(capsys, "calls", "inventory.sites.PalletAdmin", "--index", str(index), "--json")
    assert [(u["admin"], u["attribute"]) for u in json.loads(out)["unread_admin_lists"]] == [
        ("inventory.sites.PalletAdmin", "list_display")]
    code, out, _ = run(capsys, "calls", "shop.admin.OrderAdmin.mark_paid", "--index", str(index))
    assert "admin list not read" not in out


MODELS = ["shop.models.Order", "shop.models.Invoice", "inventory.models.Item"]


@pytest.mark.parametrize("receiver, senders, expected", [
    (None, ["shop.models.Order", "shop.models.Invoice"], True),
    ("shop.models.Order", ["shop.models.Order", "shop.models.Invoice"], True),
    ("inventory.models.Item", ["shop.models.Order", "shop.models.Invoice"], False),
    ("billing.models.Refund", ["shop.models.Order", "shop.models.Invoice"], True),        # a class outside the workspace
    ('"shop.Invoice"', ["shop.models.Order", "shop.models.Invoice"], True),
    ('"inventory.Item"', ["shop.models.Order", "shop.models.Invoice"], False),
    ('"auth.User"', ["shop.models.Order", "shop.models.Invoice"], True),                   # names no model of the workspace
    ("shop.models.Item.tags.through", ["shop.models.Item.tags.through", "shop.models.Item.groups.through"], True),
    ("shop.models.Item.parts.through", ["shop.models.Item.tags.through"], False),
    ('"shop.Item_tags"', ["shop.models.Item.tags.through"], True)])
def test_a_receiver_is_dropped_only_when_its_sender_is_a_workspace_model_outside_the_set(receiver, senders, expected):
    assert signalsenders.compatible(receiver, "described", senders, MODELS) is expected


def test_a_send_with_a_set_keeps_every_receiver_for_an_index_that_holds_no_model_list():
    assert signalsenders.compatible("inventory.models.Item", "described", ["shop.models.Order", "shop.models.Invoice"], None)


# -- a site is served only when ROOT_URLCONF reaches a URLconf that writes its urls --------------------------------------------------

def basis_of(index, admin):
    return {m.get("unserved_basis") for _d, _t, m in site_rows(index, admin)}


def test_a_site_written_only_in_a_urlconf_root_urlconf_does_not_reach_is_unserved(index):
    assert {m["unserved_site"] for _d, _t, m in site_rows(index, "LegacyAdmin")} == {"inventory.legacy.legacy_site"}
    assert basis_of(index, "LegacyAdmin") == {None}
    assert basis_of(index, "WarehouseAdmin") == {None} and all("unserved_site" not in m for _d, _t, m in site_rows(index, "WarehouseAdmin"))


def test_a_site_a_literal_include_reaches_is_served(tmp_path):
    store, _root = build(tmp_path, lambda root: (root / "inventory/urls.py").write_text(
        "from django.urls import include, path\n\nfrom inventory.sites import staff_site\n\n"
        'urlpatterns = [path("staff/", staff_site.urls), path("old/", include("inventory.legacy_urls"))]\n'))
    store.close()
    assert all("unserved_site" not in m for _d, _t, m in site_rows(tmp_path / "index.sqlite", "LegacyAdmin"))


def served_without_root(tmp_path, edit, why):
    store, _root = build(tmp_path, edit)
    store.close()
    index = tmp_path / "index.sqlite"
    # any module that binds urlpatterns counts, so the legacy site is served again, and the hidden one, which no module writes, is not
    assert all("unserved_site" not in m for _d, _t, m in site_rows(index, "LegacyAdmin"))
    assert basis_of(index, "PalletAdmin") == {why}
    return index


def test_a_root_urlconf_that_is_not_given_keeps_the_rule_of_any_urlconf_and_says_so(tmp_path, capsys):
    def edit(root):
        text = (root / "shop/settings.py").read_text()
        (root / "shop/settings.py").write_text(text.replace('\nROOT_URLCONF = "inventory.urls"\n', "\n"))
    index = served_without_root(tmp_path, edit, "no settings module gives a ROOT_URLCONF")
    code, out, _ = run(capsys, "calls", "inventory.sites.BaseStockAdmin.save_model", "--index", str(index), "--json")
    entries = {e["about"]: e for e in json.loads(out)["entries"]}
    assert "(no settings module gives a ROOT_URLCONF, so any URLconf that binds urlpatterns was counted)" in entries["inventory.sites.PalletAdmin"]["why"]
    code, out, _ = run(capsys, "calls", "inventory.sites.BaseStockAdmin.save_model", "--index", str(index))
    assert "so any URLconf that binds urlpatterns was counted" in out


def test_a_root_urlconf_that_is_not_a_plain_string_keeps_the_rule_of_any_urlconf(tmp_path):
    served_without_root(tmp_path, lambda root: (root / "shop/settings.py").write_text(
        (root / "shop/settings.py").read_text().replace('"inventory.urls"', 'APP + ".urls"')),
        "a settings module's ROOT_URLCONF is not a plain string")


def test_a_reached_urlconf_with_an_include_the_text_does_not_settle_keeps_the_rule_of_any_urlconf(tmp_path):
    served_without_root(tmp_path, lambda root: (root / "inventory/urls.py").write_text(
        "from django.urls import include, path\n\nfrom inventory.sites import staff_site\n\n"
        'urlpatterns = [path("staff/", staff_site.urls), path("more/", include(more_routes()))]\n'),
        "a URLconf that ROOT_URLCONF reaches has a route list or an include the text does not settle")
