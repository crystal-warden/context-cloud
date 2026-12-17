"""Tests that reach model methods through pytest-mock, `mock.patch` and `monkeypatch`."""
from unittest import mock

from core.models import Decoy, Patched


def test_mocker_patch_object_on_a_model_method(mocker):
    mocker.patch.object(Patched, "by_object", return_value="patched")
    assert Patched().by_object() == "patched"
    assert Decoy().by_object() == "decoy by_object"


def test_mocker_patch_by_path_on_a_model_method(mocker):
    mocker.patch("core.models.Patched.by_path", return_value="patched")
    assert Patched().by_path() == "patched"
    assert Decoy().by_path() == "decoy by_path"


def test_mocker_patch_object_with_autospec(mocker):
    spy = mocker.patch.object(Patched, "autospecced", autospec=True, side_effect=lambda self: "spied")
    assert Patched().autospecced() == "spied"
    assert Decoy().autospecced() == "decoy autospecced"
    assert spy.called


def test_mocker_spy_runs_the_real_method(mocker):
    mocker.spy(Patched, "spied")
    assert Patched().spied() == "patched spied"
    assert Decoy().spied() == "decoy spied"


def test_mock_patch_object_as_a_context():
    with mock.patch.object(Patched, "contexted", return_value="patched"):
        assert Patched().contexted() == "patched"
    assert Decoy().contexted() == "decoy contexted"


def test_mocker_patch_multiple(mocker):
    mocker.patch.multiple(Patched, multi_a=lambda self: "multi", multi_b=lambda self: "multi")
    assert Patched().multi_a() == "multi"
    assert Decoy().multi_b() == "decoy multi_b"


def test_monkeypatch_setattr_on_a_class(monkeypatch):
    monkeypatch.setattr(Patched, "monkeyed", lambda self: "set")
    assert Patched().monkeyed() == "set"
    assert Decoy().monkeyed() == "decoy monkeyed"


def test_mocker_patch_context_manager(mocker):
    mocker.patch.context_manager(Patched, "context_managed", return_value="patched")
    assert Patched().context_managed() == "patched"
    assert Decoy().context_managed() == "decoy context_managed"
