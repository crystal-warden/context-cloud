from django.shortcuts import aget_object_or_404, get_object_or_404

from inventory.models import (Bent, Binder, Board, Borrowed, Built, Cabinet, Drawer, Dual, Ember, Folder, Journal, Listed, Marker, Misfiled,
                              Named, Patch, Rewound, Shade, Slot, Spare, Ticket, Vehicle)
from stockpkg.models import Operator, Permit


def drop_first():
    Ticket.objects.filter(title="x").first().delete()


def drop_last():
    Ticket.objects.order_by("title").last().delete()


def drop_get():
    Ticket.objects.get(pk=1).delete()


def drop_earliest():
    Ticket.objects.earliest("title").delete()


def drop_latest():
    Ticket.objects.exclude(title="x").latest("title").delete()


def drop_or_404():
    get_object_or_404(Ticket, pk=1).delete()


def drop_or_404_from_a_queryset():
    get_object_or_404(Ticket.objects.filter(title="x"), pk=1).delete()


async def drop_awaited():
    (await Ticket.objects.afirst()).delete()
    (await Ticket.objects.alast()).delete()
    (await Ticket.objects.aget(pk=1)).delete()
    (await Ticket.objects.aearliest("title")).delete()
    (await Ticket.objects.alatest("title")).delete()
    (await aget_object_or_404(Ticket, pk=1)).delete()


async def drop_awaited_by_the_async_form():
    ticket = await Ticket.objects.afirst()
    await ticket.adelete()


def drop_a_bound_name():
    ticket = Ticket.objects.filter(title="x").first()
    ticket.delete()


def drop_from_a_bound_queryset():
    rows = Ticket.objects.filter(title="x")
    rows.delete()
    rows.first().delete()


def save_first():
    Ticket.objects.filter(title="x").first().save()


def save_get(request):
    ticket = Ticket.objects.get(pk=1)
    ticket.title = request.GET["title"]
    ticket.save()


async def save_later():
    ticket = await Ticket.objects.aget(pk=1)
    await ticket.asave()


def save_a_parent_of_a_table_per_class_model():
    Vehicle.objects.first().save()


def drop_a_parent_of_a_table_per_class_model():
    Vehicle.objects.first().delete()


def through_get_queryset():
    Ticket.objects.get_queryset().filter(title="x").delete()


def through_get_queryset_to_an_instance():
    Ticket.objects.get_queryset().last().delete()


def through_a_narrowing_manager():
    Slot.objects.get_queryset().filter(closed="yes").delete()
    Slot.objects.filter(closed="yes").first().delete()


def save_through_a_narrowing_manager():
    Slot.objects.first().save()


def through_a_manager_that_returns_another_queryset():
    Shade.objects.get_queryset().delete()


def through_a_manager_that_overrides_first():
    Ember.objects.first().delete()


def through_a_package_manager():
    Patch.objects.first().delete()
    Patch.objects.first().save()
    Patch.objects.filter(pk=1).delete()


def through_a_model_that_builds_its_instances():
    Bent.objects.first().delete()
    Bent.objects.first().save()


def a_name_bound_twice():
    ticket = Ticket.objects.first()
    ticket = Spare.objects.first()
    ticket.delete()


def not_an_instance(rows):
    Ticket.objects.values().first().delete()
    rows.first().delete()
    rows.get().save()
    {}.get("x").delete()


def drop_or_404_of_a_model_with_a_manager():
    get_object_or_404(Slot, pk=1).delete()


def drop_or_404_of_a_model_with_two_managers():
    get_object_or_404(Dual, pk=1).delete()


def drop_or_404_of_a_model_that_names_its_default_manager():
    get_object_or_404(Named, pk=1).delete()


# -- a manager that builds its queryset from a queryset class of the workspace -------------------------------------------

def drop_from_a_folder():
    Folder.objects.first().delete()


def drop_from_a_binder():
    Binder.objects.filter(closed="no").get().delete()


def drop_from_a_journal():
    Journal.objects.latest("closed").delete()


def drop_from_a_cabinet():
    Cabinet.objects.order_by("closed").last().delete()


def drop_from_a_drawer():
    Drawer.objects.earliest("closed").delete()


def save_from_a_folder():
    Folder.objects.get_queryset().get(pk=1).save()


def drop_from_a_marker():
    Marker.objects.first().delete()


def drop_from_a_rewound():
    Rewound.objects.first().delete()


def drop_from_a_built():
    Built.objects.first().delete()


def drop_from_a_listed():
    Listed.objects.first().delete()


def drop_from_a_borrowed():
    Borrowed.objects.first().delete()


def drop_from_a_misfiled():
    Misfiled.objects.first().delete()


# -- an instance a related manager returns ---------------------------------------------------------------------------------

def drop_from_a_related_manager(board):
    board.cards.first().delete()
    board.cards.filter(pk=1).last().delete()


def drop_from_a_known_board():
    Board.objects.get(pk=1).cards.get(pk=1).delete()


def save_from_a_related_manager(board):
    board.cards.first().save()


def drop_from_a_related_manager_with_a_narrowing_manager(board):
    board.slips.first().delete()


def drop_from_a_related_manager_with_a_loose_manager(board):
    board.perches.first().delete()


def drop_from_a_many_to_many_manager(pin):
    pin.boards.first().delete()


def drop_from_an_accessor_a_property_shares(gadget):
    gadget.tabs.first().delete()


async def drop_from_an_awaited_related_manager(board):
    (await board.cards.afirst()).delete()


# -- an instance a queryset index returns ----------------------------------------------------------------------------------

def drop_by_index():
    Ticket.objects.all()[0].delete()


def drop_by_index_of_a_name():
    rows = Ticket.objects.filter(title="x")
    rows[0].delete()


def drop_by_index_of_a_sliced_name():
    rows = Ticket.objects.all()[:5]
    rows[1].delete()


def save_by_index():
    Ticket.objects.order_by("title")[2].save()


def drop_by_a_computed_index(position):
    Ticket.objects.all()[position].delete()


def drop_by_a_negative_index():
    Ticket.objects.all()[-1].delete()


def drop_a_slice_and_the_index_of_something_else(rows):
    Ticket.objects.all()[1:3].delete()
    Ticket.objects[0].delete()
    rows[0].delete()
    {}[0].delete()


# -- a manager of an installed package -------------------------------------------------------------------------------------

def drop_an_instance_of_a_package_model():
    Operator.objects.first().delete()


def drop_through_a_package_manager_that_narrows():
    Permit.objects.filter(active="yes").first().delete()
    Permit.objects.filter(active="yes").delete()
