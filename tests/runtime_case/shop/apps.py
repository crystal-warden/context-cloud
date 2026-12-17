from django.apps import AppConfig
from django.db.models.signals import post_save

from shop.models import Order
from shop.signals import audit_order


class ShopConfig(AppConfig):
    name = "shop"

    def ready(self):
        post_save.connect(audit_order, sender=Order, dispatch_uid="audit")
        from django.db.models import signals
        from shop.receipts import note_gone, note_invoice

        signals.pre_save.connect(note_invoice, sender=self.get_model("Invoice"))
        gone = signals.post_delete
        order = self.get_model("order")
        gone.connect(note_gone, sender=order)
