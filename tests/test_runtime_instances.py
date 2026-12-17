"""The signals an instance a queryset returns sends, and the queryset a manager's `get_queryset` hands out
(contextcloud/signalquerysets.py, signalmanagers.py).

The workspace is tests/runtime_case: `inventory/instances.py`, the models added at the end of `inventory/models.py` and the
receivers of `inventory/instancehandlers.py`, with the stand-in Django of test_runtime_entries.py.
"""
import json

import pytest

from test_runtime_entries import build, run


@pytest.fixture(scope="module")
def index(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("instances")
    store, _root = build(tmp)
    store.close()
    return tmp / "index.sqlite"


@pytest.fixture(autouse=True)
def wide_terminal(monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")


def sends(index, capsys, function):
    """({receiver function names}, {(how, sender text)}) of the signals `function` sends."""
    code, out, _ = run(capsys, "calls", f"inventory.instances.{function}", "--index", str(index), "--json")
    assert code == 0
    found = json.loads(out)["signal_receivers"]
    return {r["receiver"].rsplit(".", 1)[-1] for r in found}, {(r["via"], r["send_sender"]) for r in found}


TICKET_DELETE = ({"ticket_gone", "comment_gone", "reply_gone"}, {("delete", "inventory.models.Ticket and the models that cascade from it")})
EVERY_DELETE = {"ticket_gone", "comment_gone", "reply_gone", "spare_gone", "slot_gone", "warehouse_gone", "vehicle_gone"}


@pytest.mark.parametrize("function", [
    "drop_first", "drop_last", "drop_get", "drop_earliest", "drop_latest", "drop_or_404", "drop_or_404_from_a_queryset",
    "drop_awaited", "drop_awaited_by_the_async_form", "drop_a_bound_name", "drop_from_a_bound_queryset", "through_get_queryset",
    "through_get_queryset_to_an_instance"])
def test_a_delete_of_an_instance_a_queryset_returns_sends_for_the_model_and_its_cascade(index, capsys, function):
    found, senders = sends(index, capsys, function)
    assert TICKET_DELETE[0] <= found and senders == TICKET_DELETE[1]
    assert not {"spare_gone", "slot_gone", "warehouse_gone"} & found


@pytest.mark.parametrize("function", ["save_first", "save_get", "save_later"])
def test_a_save_of_an_instance_a_queryset_returns_sends_with_the_model(index, capsys, function):
    found, senders = sends(index, capsys, function)
    assert "ticket_saved" in found and not {"spare_saved", "slot_saved", "vehicle_saved"} & found
    assert senders == {("save", "inventory.models.Ticket")}


def test_the_instance_of_a_parent_model_is_of_the_parent_class_and_not_of_a_subclass(index, capsys):
    found, senders = sends(index, capsys, "save_a_parent_of_a_table_per_class_model")
    assert "vehicle_saved" in found and not {"truck_saved", "ticket_saved"} & found
    assert senders == {("save", "inventory.models.Vehicle")}
    # the cascade of a model with a table per class child is not known, so the delete keeps every receiver
    found, senders = sends(index, capsys, "drop_a_parent_of_a_table_per_class_model")
    assert EVERY_DELETE <= found and senders == {("delete", None)}


def test_a_custom_manager_that_narrows_djangos_queryset_is_read_and_one_that_returns_another_is_not(index, capsys):
    found, senders = sends(index, capsys, "through_a_narrowing_manager")
    assert "slot_gone" in found and not {"ticket_gone", "spare_gone"} & found and senders == {("delete", "inventory.models.Slot")}
    found, senders = sends(index, capsys, "save_through_a_narrowing_manager")
    assert "slot_saved" in found and not {"ticket_saved", "spare_saved"} & found and senders == {("save", "inventory.models.Slot")}
    found, senders = sends(index, capsys, "through_a_manager_that_returns_another_queryset")
    assert EVERY_DELETE <= found and senders == {("delete", None)}


@pytest.mark.parametrize("function", ["through_a_manager_that_overrides_first", "through_a_package_manager",
                                      "through_a_model_that_builds_its_instances", "drop_or_404_of_a_model_with_two_managers",
                                      "drop_or_404_of_a_model_that_names_its_default_manager"])
def test_a_manager_or_model_that_may_hand_back_another_class_leaves_the_sender_unsettled(index, capsys, function):
    found, senders = sends(index, capsys, function)
    assert EVERY_DELETE <= found and {None} == {sender for _how, sender in senders}
    assert {how for how, _sender in senders} <= {"delete", "save"}


def test_a_name_bound_twice_and_a_call_that_is_no_queryset_send_nothing(index, capsys):
    for function in ("a_name_bound_twice", "not_an_instance"):
        assert sends(index, capsys, function) == (set(), set())


# -- a queryset class of the workspace under a manager, a related manager, an index and a package manager --------------------

@pytest.mark.parametrize("function, model", [
    ("drop_from_a_folder", "Folder"), ("drop_from_a_binder", "Binder"), ("drop_from_a_journal", "Journal"),
    ("drop_from_a_cabinet", "Cabinet"), ("drop_from_a_drawer", "Drawer")])
def test_a_manager_built_on_a_queryset_class_that_keeps_the_model_is_read(index, capsys, function, model):
    # `get_queryset` returning `Q(self.model, using=self._db)`, `Manager.from_queryset(Q)()`, `Q.as_manager()`, a module level name
    # bound to `from_queryset`, and a manager class that subclasses `Manager.from_queryset(Q)`. Q replaces `count` and adds a step
    found, senders = sends(index, capsys, function)
    assert found == {f"{model.lower()}_gone"} and senders == {("delete", f"inventory.models.{model}")}


def test_a_save_through_a_queryset_class_that_keeps_the_model_sends_with_the_model(index, capsys):
    found, senders = sends(index, capsys, "save_from_a_folder")
    assert senders == {("save", "inventory.models.Folder")}


@pytest.mark.parametrize("function, model", [
    ("drop_from_a_marker", "marker"),            # `first` replaced
    ("drop_from_a_rewound", "rewound"),          # `_clone` replaced
    ("drop_from_a_built", "built"),              # `__init__` replaced
    ("drop_from_a_listed", "listed"),            # `values` replaced
    ("drop_from_a_borrowed", "borrowed"),        # `model` assigned in the class body
    ("drop_from_a_misfiled", "misfiled")])       # a queryset made for another model
def test_a_queryset_class_that_may_change_an_instance_or_the_model_leaves_the_sender_unsettled(index, capsys, function, model):
    found, senders = sends(index, capsys, function)
    assert {f"{model}_gone", "ticket_gone", "spare_gone"} <= found and senders == {("delete", None)}


def test_the_names_a_queryset_class_may_not_bind_are_read_from_the_source_of_queryset(index):
    import sqlite3
    from contextcloud import signalquerysetclasses, unwrap
    from contextcloud.entryreading import Reading
    db = sqlite3.connect(index)
    try:
        context = unwrap._Context(db, "saved", dict(db.execute("SELECT key, value FROM meta"))["root"])
        names = signalquerysetclasses._queryset_names(Reading(context, []))
    finally:
        db.close()
    # the stand-in Django of the case binds a few, and every one of them but the permitted is refused
    assert {"filter", "first", "get", "create"} <= names and not signalquerysetclasses.PERMITTED_NAMES & names
    assert signalquerysetclasses.PERMITTED_NAMES.isdisjoint(signalquerysetclasses.FLOOR)


@pytest.mark.parametrize("function, how", [
    ("drop_from_a_related_manager", "delete"), ("drop_from_a_known_board", "delete"),
    ("drop_from_an_awaited_related_manager", "delete"), ("save_from_a_related_manager", "save")])
def test_an_instance_a_related_manager_returns_is_of_the_model_it_lists(index, capsys, function, how):
    found, senders = sends(index, capsys, function)
    assert senders == {(how, "inventory.models.Card")} and not {"board_gone", "slip_gone", "ticket_gone"} & found


def test_a_related_manager_reads_the_default_manager_of_the_model_it_lists(index, capsys):
    # Slip's one manager narrows Django's queryset, so it is the default manager and is read. Perch's does not, so it is not
    found, senders = sends(index, capsys, "drop_from_a_related_manager_with_a_narrowing_manager")
    assert found == {"slip_gone"} and senders == {("delete", "inventory.models.Slip")}
    found, senders = sends(index, capsys, "drop_from_a_related_manager_with_a_loose_manager")
    assert EVERY_DELETE <= found and senders == {("delete", None)}


def test_a_many_to_many_manager_lists_the_model_on_the_other_side(index, capsys):
    found, senders = sends(index, capsys, "drop_from_a_many_to_many_manager")
    assert {"board_gone", "card_gone"} <= found and "pin_gone" not in found
    assert senders == {("delete", "inventory.models.Board and the models that cascade from it")}


def test_an_accessor_name_a_decorated_workspace_property_shares_leaves_the_sender_unsettled(index, capsys):
    found, senders = sends(index, capsys, "drop_from_an_accessor_a_property_shares")
    assert EVERY_DELETE <= found and senders == {("delete", None)}


@pytest.mark.parametrize("function, how", [("drop_by_index", "delete"), ("drop_by_index_of_a_name", "delete"),
                                           ("drop_by_index_of_a_sliced_name", "delete"), ("save_by_index", "save")])
def test_an_int_literal_index_of_a_queryset_is_an_instance_of_its_model(index, capsys, function, how):
    found, senders = sends(index, capsys, function)
    assert senders == {(how, "inventory.models.Ticket" + (" and the models that cascade from it" if how == "delete" else ""))}
    assert not {"spare_gone", "slot_gone", "warehouse_gone"} & found


@pytest.mark.parametrize("function", ["drop_by_a_computed_index", "drop_by_a_negative_index"])
def test_an_index_that_is_not_an_int_literal_may_be_a_slice_and_leaves_the_sender_unsettled(index, capsys, function):
    found, senders = sends(index, capsys, function)
    assert EVERY_DELETE <= found and senders == {("delete", None)}


def test_a_slice_a_manager_index_and_the_index_of_anything_else_send_nothing(index, capsys):
    assert sends(index, capsys, "drop_a_slice_and_the_index_of_something_else") == (set(), set())


def test_a_model_of_an_installed_package_is_read_from_its_source(index, capsys):
    # Operator has Django's own manager, and Permit's narrows Django's queryset, so each is proved and each instance is of its class
    found, senders = sends(index, capsys, "drop_an_instance_of_a_package_model")
    assert "operator_gone" in found and senders == {("delete", "stockpkg.models.Operator and the models that cascade from it")}
    found, senders = sends(index, capsys, "drop_through_a_package_manager_that_narrows")
    assert found == {"permit_gone"} and senders == {("delete", "stockpkg.models.Permit")}


def test_the_default_manager_is_the_one_manager_a_model_declares_when_it_is_read(index, capsys):
    found, senders = sends(index, capsys, "drop_or_404_of_a_model_with_a_manager")
    assert found == {"slot_gone"} and senders == {("delete", "inventory.models.Slot")}


def test_a_name_a_package_binds_by_a_star_import_or_one_from_import_is_followed_to_the_module_that_defines_it(tmp_path):
    from types import SimpleNamespace
    from contextcloud import signalmanagers, unwrap
    package = tmp_path / "fieldpkg"
    package.mkdir()
    (package / "__init__.py").write_text("from fieldpkg.fields import *\nfrom fieldpkg.related import ForeignKey\n"
                                         "from fieldpkg.fields import __all__ as fields_all\n__all__ = fields_all\n")
    (package / "fields.py").write_text("class CharField:\n    pass\n\n\nclass Twin:\n    pass\n")
    (package / "related.py").write_text("class ForeignKey:\n    pass\n\n\nclass Twin:\n    pass\n")
    reading = SimpleNamespace(outside=unwrap.Outside([str(tmp_path)]))
    assert signalmanagers._home_of(reading, "fieldpkg.CharField") == "fieldpkg.fields.CharField"
    assert signalmanagers._home_of(reading, "fieldpkg.ForeignKey") == "fieldpkg.related.ForeignKey"
    assert signalmanagers._home_of(reading, "fieldpkg.Missing") == "fieldpkg.Missing"
    # two star imported modules that both define a name leave it as spelled
    (package / "__init__.py").write_text("from fieldpkg.fields import *\nfrom fieldpkg.related import *\n")
    reading = SimpleNamespace(outside=unwrap.Outside([str(tmp_path)]))
    assert signalmanagers._home_of(reading, "fieldpkg.Twin") == "fieldpkg.Twin"
    assert signalmanagers._home_of(reading, "fieldpkg.CharField") == "fieldpkg.fields.CharField"
