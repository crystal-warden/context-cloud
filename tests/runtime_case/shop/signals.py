from django.core.signals import request_finished
from django.db.models.signals import post_save
from django.dispatch import Signal, receiver

from shop.models import Order

order_paid = Signal()


@receiver(post_save, sender=Order)
def stamp_order(sender, instance, **kwargs):
    return None


@receiver(order_paid)
def email_receipt(sender, order, **kwargs):
    return None


@receiver([request_finished, order_paid])
def log_both(sender, **kwargs):
    return None


def audit_order(sender, instance, **kwargs):
    return None


def never_connected(sender, **kwargs):
    return None
