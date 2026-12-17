from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from shop.models import Invoice, Order
from shop.signals import order_paid

ORDER_TYPE = type(Order())


@receiver(post_save, sender="shop.Order")
def label_order(sender, instance, **kwargs):
    return None


@receiver(post_save, sender=Invoice)
def stamp_invoice(sender, instance, **kwargs):
    return None


@receiver(post_save)
def stamp_anything(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Order)
def forget_order(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Invoice)
def forget_invoice(sender, instance, **kwargs):
    return None


@receiver(order_paid, sender=Order)
def paid_for_order(sender, order, **kwargs):
    return None


@receiver(order_paid, sender=Invoice)
def paid_for_invoice(sender, order, **kwargs):
    return None


@receiver(order_paid, sender=ORDER_TYPE)
def paid_for_computed_type(sender, order, **kwargs):
    return None


def note_invoice(sender, instance, **kwargs):
    return None


def note_gone(sender, instance, **kwargs):
    return None


def late_order(sender, instance, **kwargs):
    return None


def connect_late():
    from django.apps import apps
    from django.db.models.signals import post_save as saved

    sent = apps.get_model("shop.Order")
    saved.connect(late_order, sender=sent)


def connect_shadowed(flag):
    from shop.signals import audit_order

    audit_order = flag
    post_save.connect(audit_order)


def connect_given(handler):
    post_save.connect(handler)


def connect_unknown_model():
    from django.apps import apps

    post_save.connect(late_order, sender=apps.get_model("shop.Missing"))
