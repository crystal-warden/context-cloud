from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from inventory.models import (Copied, Entry, Note, Post, Remark, Shelf, Shift, Shipment, SubCopied)
from stockpkg.models import Ledger, Operator, Receipt


@receiver(post_save, sender=Entry)
def entry_saved(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Entry)
def entry_gone(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Remark)
def remark_gone(sender, instance, **kwargs):
    return None


@receiver(post_save, sender=Note)
def note_saved(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Note)
def note_gone(sender, instance, **kwargs):
    return None


@receiver(post_save, sender=Post)
def post_saved(sender, instance, **kwargs):
    return None


@receiver(post_save, sender=Shelf)
def shelf_saved(sender, instance, **kwargs):
    return None


@receiver(post_save, sender=Copied)
def copied_saved(sender, instance, **kwargs):
    return None


@receiver(post_save, sender=SubCopied)
def sub_copied_saved(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Copied)
def copied_gone(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=SubCopied)
def sub_copied_gone(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Ledger)
def ledger_gone(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Receipt)
def receipt_gone(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Shipment)
def shipment_gone(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Operator)
def operator_gone(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Shift)
def shift_gone(sender, instance, **kwargs):
    return None
