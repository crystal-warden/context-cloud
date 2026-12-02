from unittest import mock
from unittest.mock import DEFAULT, patch

from shop import payments
from shop.payments import Ledger


def fake(amount):
    return 0


def test_charge(monkeypatch):
    monkeypatch.delattr(payments, "charge")


def test_refund(monkeypatch):
    monkeypatch.delattr("shop.payments.refund")


@mock.patch.multiple("shop.payments", settle=DEFAULT, void=fake)
def test_settle(settle):
    return settle


def test_audit():
    with patch.multiple(payments, audit=fake, hold=DEFAULT):
        pass


def test_post():
    with mock.patch.multiple(Ledger, post=fake):
        pass


def test_tax():
    delattr(payments, "tax")


def test_total(name):
    delattr(payments, name)
