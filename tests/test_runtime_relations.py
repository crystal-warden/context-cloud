"""The signals a related manager, the class of a model's own method and the models of an installed package send
(contextcloud/signalrelations.py, installedmodels.py, modelgraph.py).

The workspace is tests/runtime_case: `inventory/relations.py` and the models added at the end of `inventory/models.py`, with the
installed package `stockpkg` that test_runtime_entries.py writes into the stand-in environment.
"""
import json

import pytest

from test_runtime_entries import build, run


@pytest.fixture(scope="module")
def index(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("relations")
    store, _root = build(tmp)
    store.close()
    return tmp / "index.sqlite"


@pytest.fixture(autouse=True)
def wide_terminal(monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")


def sends(index, capsys, function):
    """({receiver function names}, {(how, sender text)}) of the signals `function` sends."""
    code, out, _ = run(capsys, "calls", function, "--index", str(index), "--json")
    assert code == 0
    found = json.loads(out)["signal_receivers"]
    return {r["receiver"].rsplit(".", 1)[-1] for r in found}, {(r["via"], r["send_sender"]) for r in found}


def receivers(index, capsys, function):
    return sends(index, capsys, function)[0]


def test_create_through_a_reverse_manager_sends_for_the_related_model_and_for_each_relation_by_that_name_when_the_object_is_unknown(
        index, capsys):
    found, senders = sends(index, capsys, "inventory.relations.add_entry")
    assert {"entry_saved", "post_saved"} <= found and not {"note_saved", "shelf_saved", "stamp_order"} & found
    assert senders == {("create", "inventory.models.Entry or the models of the other relations of that name")}
    assert {"entry_saved", "post_saved"} <= receivers(index, capsys, "inventory.relations.add_post_or_entry")


def test_an_object_the_text_shows_to_be_a_model_has_only_its_own_relation_by_that_name(index, capsys):
    found, senders = sends(index, capsys, "inventory.relations.add_entry_to_known")
    assert "entry_saved" in found and "post_saved" not in found
    assert senders == {("create", "inventory.models.Entry"), ("get_or_create", "inventory.models.Entry")}
    found, senders = sends(index, capsys, "inventory.models.Topic.seed")
    assert {"entry_saved", "note_saved"} <= found and "post_saved" not in found
    assert senders == {("create", "inventory.models.Entry"), ("add", "inventory.models.Note")}


def test_add_remove_clear_and_set_on_a_foreign_key_manager_send_a_save_only_when_bulk_may_be_false(index, capsys):
    found, senders = sends(index, capsys, "inventory.relations.attach")
    assert {"note_saved"} <= found
    # add(note, bulk=False), remove(note, bulk=options) and clear(**options); add(note), add(note, bulk=True) and set([note]) send none
    assert sorted(how for how, _sender in senders) == ["add", "clear", "remove"]
    assert {sender for _how, sender in senders} == {"inventory.models.Note"}


def test_a_delete_through_a_related_manager_sends_for_the_listed_model_and_its_cascade(index, capsys):
    found = receivers(index, capsys, "inventory.relations.purge")
    assert {"entry_gone", "remark_gone", "note_gone"} <= found and not {"warehouse_gone", "shelf_saved"} & found
    found, senders = sends(index, capsys, "inventory.models.Topic.sweep")
    assert found == {"entry_gone", "remark_gone"} and senders == {("delete", "inventory.models.Entry and the models that cascade from it")}


def test_the_async_forms_send_what_the_sync_forms_send_and_are_recorded_as_them(index, capsys):
    found, senders = sends(index, capsys, "inventory.relations.add_entry_later")
    assert {"entry_saved", "post_saved"} <= found and not {"note_saved", "shelf_saved", "stamp_order"} & found
    assert senders == {("create", "inventory.models.Entry or the models of the other relations of that name"),
                       ("get_or_create", "inventory.models.Entry or the models of the other relations of that name"),
                       ("update_or_create", "inventory.models.Entry or the models of the other relations of that name")}
    found, senders = sends(index, capsys, "inventory.relations.add_entry_to_known_later")
    assert "entry_saved" in found and "post_saved" not in found and senders == {("create", "inventory.models.Entry")}
    found, senders = sends(index, capsys, "inventory.relations.attach_later")
    assert "note_saved" in found
    assert sorted(how for how, _sender in senders) == ["add", "clear", "remove"]
    found, senders = sends(index, capsys, "inventory.relations.retag_reverse_later")
    assert {"tags_changed", "any_changed", "parts_changed", "fitting_changed"} <= found
    assert {how for how, _sender in senders} == {"add", "remove", "clear", "set"}
    found, senders = sends(index, capsys, "inventory.relations.save_and_delete_later")
    assert {"entry_saved", "entry_gone", "remark_gone"} <= found and not {"note_saved", "post_saved"} & found
    assert {how for how, _sender in senders} == {"save", "delete", "create", "get_or_create"}


def test_a_delete_after_more_queryset_steps_sends_for_the_model_and_its_cascade(index, capsys):
    found, senders = sends(index, capsys, "inventory.relations.delete_after_more_steps")
    assert {"entry_gone", "remark_gone", "note_gone"} <= found and "warehouse_gone" not in found
    assert senders == {("delete", "inventory.models.Entry and the models that cascade from it"),
                       ("delete", "inventory.models.Note")}
    found, senders = sends(index, capsys, "inventory.relations.delete_after_model_steps")
    assert found == {"entry_gone", "remark_gone"}
    assert senders == {("delete", "inventory.models.Entry and the models that cascade from it")}


def test_a_delete_after_a_step_that_changes_the_rows_or_one_nobody_reads_settles_nothing(index, capsys):
    # Django raises on a delete after these, so no send is recorded, and `reaches` still keeps the implicitly run entries
    for function in ("delete_after_steps_that_change_the_rows", "delete_after_a_step_nobody_reads"):
        assert sends(index, capsys, f"inventory.relations.{function}") == (set(), set())


def test_an_accessor_name_that_a_property_of_the_workspace_also_has_is_not_settled_and_a_plain_function_of_that_name_does_not_matter(index, capsys):
    found, senders = sends(index, capsys, "inventory.relations.shelve")
    assert senders == {("create", None), ("delete", None)}
    assert {"stamp_order", "warehouse_gone", "shelf_saved", "ledger_gone"} <= found
    assert "stamp_order" not in receivers(index, capsys, "inventory.relations.add_entry")      # `entry_set` is also a plain function


def test_a_reverse_many_to_many_accessor_sends_m2m_changed_with_the_same_through_model(index, capsys):
    found, senders = sends(index, capsys, "inventory.relations.retag_reverse")
    assert {"tags_changed", "any_changed", "parts_changed", "fitting_changed", "item_saved"} <= found
    assert senders == {("add", "inventory.models.Item.tags.through"), ("remove", "inventory.models.Fitting"),
                       ("create", "inventory.models.Item"), ("create", "inventory.models.Item.tags.through")}


@pytest.mark.parametrize("function, how", [("duplicate", "save"), ("spawn", "create"), ("make", "get_or_create"), ("again", "create")])
def test_type_of_self_and_the_class_of_a_classmethod_send_for_the_class_and_its_subclasses(index, capsys, function, how):
    found, senders = sends(index, capsys, f"inventory.models.Copied.{function}")
    assert {"copied_saved", "sub_copied_saved"} <= found and not {"stamp_order", "entry_saved"} & found
    assert senders == {(how, "inventory.models.Copied or a subclass")}


def test_a_delete_through_the_class_of_a_method_sends_for_the_cascade_of_every_subclass_and_stays_open_when_one_is_unknown(index, capsys):
    found = receivers(index, capsys, "inventory.models.Stamped.discard")
    assert "pallet_gone" not in found      # no receiver of that name, and no model outside the two subclasses is named
    every = {"warehouse_gone", "bin_gone", "vessel_gone", "ledger_gone", "copied_gone"}
    assert not every & found
    # Copied has a subclass with a parent table, so its cascade is not known and every receiver stays
    assert every <= receivers(index, capsys, "inventory.models.Copied.prune")


def test_the_cascade_of_a_workspace_model_includes_the_models_of_an_installed_package_that_point_at_it(index, capsys):
    found = receivers(index, capsys, "inventory.operations.close_warehouse")
    # Ledger points at Warehouse, Receipt at Ledger, and the workspace's Shipment at Ledger: a cascade through the package
    assert {"warehouse_gone", "ledger_gone", "receipt_gone", "shipment_gone", "bin_gone", "label_gone"} <= found
    assert not {"operator_gone", "shift_gone", "memo_gone", "vessel_gone"} & found


def test_a_package_model_has_a_known_cascade_when_every_installed_app_is_read(index, capsys):
    found, senders = sends(index, capsys, "inventory.relations.retire_operator")
    assert found == {"operator_gone", "shift_gone"}
    assert senders == {("delete", "stockpkg.models.Operator and the models that cascade from it")}
    # a delete that does not reach the package leaves its receivers out
    found = receivers(index, capsys, "inventory.operations.remove_bin")
    assert "bin_gone" in found and not {"ledger_gone", "operator_gone", "shipment_gone"} & found


def test_an_installed_app_that_cannot_be_read_takes_the_packages_out_of_the_graph(tmp_path, capsys):
    def add_missing_app(root):
        settings = root / "shop" / "settings.py"
        settings.write_text(settings.read_text().replace('"stockpkg",', '"stockpkg",\n    "ghostpkg",'))

    store, _root = build(tmp_path, add_missing_app)
    store.close()
    index = tmp_path / "index.sqlite"
    found = receivers(index, capsys, "inventory.operations.close_warehouse")
    # today's rule: the cascade is the workspace's own relations, and a receiver of a package's model is never dropped
    assert {"warehouse_gone", "ledger_gone", "receipt_gone", "operator_gone"} <= found and "shipment_gone" not in found
    # and a model of a package has no known cascade, so every receiver stays
    assert {"warehouse_gone", "bin_gone", "vessel_gone", "operator_gone"} <= receivers(index, capsys, "inventory.relations.retire_operator")


def test_a_method_of_a_class_that_is_not_a_model_has_no_related_manager(index):
    import sqlite3
    db = sqlite3.connect(index)
    try:
        found = db.execute("SELECT 1 FROM framework_entries WHERE kind = 'signal_send' AND target = ?",
                           ("inventory.relations.Basket.fill",)).fetchall()
    finally:
        db.close()
    assert found == []
