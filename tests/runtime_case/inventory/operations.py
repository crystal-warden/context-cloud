from django.contrib.sites.models import Site

from inventory.models import Bin, Pallet, Tag, Vessel, Warehouse, Item


def close_warehouse():
    Warehouse.objects.filter(name="old").delete()


def scuttle():
    Vessel.objects.all().delete()


def remove_bin():
    found = Bin(pk=1)
    found.delete()


def retag(tag):
    item = Item.objects.create()
    item.tags.add(tag)
    item.parts.remove(tag)


def bulk_work(rows):
    Pallet.objects.bulk_create(rows)
    Pallet.objects.bulk_update(rows, ["label"])
    Pallet.objects.filter(label="x").update(label="y")
    Item.tags.through.objects.bulk_create(rows)


def make_tagger():
    def inner():
        Tag.objects.create(name="x")

        def innermost():
            Tag(name="y").save()
        return innermost
    return inner


def drop_site():
    Site.objects.filter(pk=1).delete()
