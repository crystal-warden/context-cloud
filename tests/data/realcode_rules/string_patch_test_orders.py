from unittest import mock
from unittest.mock import patch

from shop import payments
from shop.payments import Ledger


def fake(amount):
    return 0


def test_charge(monkeypatch):
    monkeypatch.setattr(payments, "charge", fake)


def test_refund(monkeypatch):
    monkeypatch.setattr("shop.payments.refund", fake)


@mock.patch("shop.payments.settle")
def test_settle(settle):
    return settle


def test_void():
    with patch("shop.payments.void"):
        pass


def test_post():
    with mock.patch.object(Ledger, "post"):
        pass


def test_audit():
    with patch.object(payments, "audit", fake):
        pass


def test_tax():
    setattr(payments, "tax", fake)


def test_total(name):
    setattr(payments, name, fake)
