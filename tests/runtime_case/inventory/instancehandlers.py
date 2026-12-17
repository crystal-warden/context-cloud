from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from inventory.models import (Binder, Board, Borrowed, Built, Cabinet, Card, Comment, Drawer, Dual, Folder, Journal, Listed, Marker, Misfiled,
                              Named, Perch, Pin, Reply, Rewound, Slip, Slot, Spare, Tab, Ticket, Vehicle)
from stockpkg.models import Permit


@receiver(post_save, sender=Ticket)
def ticket_saved(sender, instance, **kwargs):
    return None


@receiver(post_save, sender=Spare)
def spare_saved(sender, instance, **kwargs):
    return None


@receiver(post_save, sender=Slot)
def slot_saved(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Ticket)
def ticket_gone(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Comment)
def comment_gone(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Reply)
def reply_gone(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Spare)
def spare_gone(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Slot)
def slot_gone(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Folder)
def folder_gone(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Binder)
def binder_gone(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Journal)
def journal_gone(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Cabinet)
def cabinet_gone(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Drawer)
def drawer_gone(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Marker)
def marker_gone(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Rewound)
def rewound_gone(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Built)
def built_gone(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Listed)
def listed_gone(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Borrowed)
def borrowed_gone(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Misfiled)
def misfiled_gone(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Board)
def board_gone(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Card)
def card_gone(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Slip)
def slip_gone(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Perch)
def perch_gone(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Pin)
def pin_gone(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Tab)
def tab_gone(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Permit)
def permit_gone(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Dual)
def dual_gone(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Named)
def named_gone(sender, instance, **kwargs):
    return None
