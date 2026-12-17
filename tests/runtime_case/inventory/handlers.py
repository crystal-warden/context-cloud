from django.db.models.signals import m2m_changed, post_delete, post_save
from django.dispatch import receiver

from inventory.models import Bin, Crate, Fitting, Item, Label, Memo, Pallet, Tag, Truck, Vehicle, Vessel, Warehouse


@receiver(post_save, sender=Pallet)
def pallet_saved(sender, instance, **kwargs):
    return None


@receiver(post_save, sender=Crate)
def crate_saved(sender, instance, **kwargs):
    return None


@receiver(post_save, sender=Warehouse)
def warehouse_saved(sender, instance, **kwargs):
    return None


@receiver(post_save, sender=Truck)
def truck_saved(sender, instance, **kwargs):
    return None


@receiver(post_save, sender=Vehicle)
def vehicle_saved(sender, instance, **kwargs):
    return None


@receiver(post_save, sender=Item)
def item_saved(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Warehouse)
def warehouse_gone(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Bin)
def bin_gone(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Label)
def label_gone(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Memo)
def memo_gone(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Vessel)
def vessel_gone(sender, instance, **kwargs):
    return None


@receiver(post_delete, sender=Vehicle)
def vehicle_gone(sender, instance, **kwargs):
    return None


@receiver(m2m_changed, sender=Item.tags.through)
def tags_changed(sender, instance, **kwargs):
    return None


@receiver(m2m_changed, sender=Item.parts.through)
def parts_changed(sender, instance, **kwargs):
    return None


@receiver(m2m_changed, sender=Fitting)
def fitting_changed(sender, instance, **kwargs):
    return None


@receiver(m2m_changed)
def any_changed(sender, instance, **kwargs):
    return None


@receiver(post_save, sender=Tag)
def tag_saved(sender, instance, **kwargs):
    return None


def install_listeners():
    @receiver(post_save, sender=Bin)
    def bin_saved(sender, instance, **kwargs):
        return None

    def memo_saved(sender, instance, **kwargs):
        return None

    post_save.connect(memo_saved, sender=Memo)
