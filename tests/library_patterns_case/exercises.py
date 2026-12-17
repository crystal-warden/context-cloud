"""Every pattern run once, so a trace shows which method each call reaches."""
from core.models import (Aliased, Both, DeepDiamond, Delegating, Diamond, Dynamic, Event, Holder, Joined, Maker, Plain,
                         Redirect, Replaced, Room, SubMaker, Talk)
from core import dynamic, flows, rosters
from core.views import EventView, SubView


def descriptors():
    holder = Holder.objects.create()
    holder.through_handle()
    holder.through_untyped()
    holder.through_mixed()
    holder.handle.describe()
    holder.describe()
    delegating = Delegating.objects.create(holder=holder)
    delegating.own()
    delegating.summary()
    delegating.describe()


def aliases():
    aliased = Aliased.objects.create()
    aliased.uses_helper()
    aliased.uses_alias()
    aliased.uses_other()
    aliased.uses_brief()
    aliased.describe()
    aliased.summary()
    aliased.helper.describe()
    Plain.objects.create().describe()


def class_methods():
    Maker.build().describe()
    SubMaker.build().describe()
    Maker.build_self().describe()
    SubMaker.build_self().describe()
    Redirect.make().describe()
    Redirect.make_static().describe()
    Maker.objects.first().describe()


def mro():
    Diamond.objects.create().use()
    DeepDiamond.objects.create().use_deep()
    Diamond.objects.first().render()
    Diamond.objects.first().describe()
    Both.objects.create().use()
    Joined().use()
    Joined().run()


def replaced():
    Replaced.objects.create().use()
    Replaced.objects.first().describe()


def by_name():
    holder = Holder.objects.first()
    Dynamic.objects.create(holder=holder).by_name()
    Dynamic.objects.first().by_default()


def urls():
    event = Event.objects.get(pk=Event.objects.create().pk)
    event.link()
    event.full_link()
    event.named_link()
    event.localized()
    event.urls.base
    event.urls.base.full()
    event.urls.edit.full()
    event.urls.get_url("base")
    event.full()
    event.localize("en")
    talk = Talk.objects.get(pk=Talk.objects.create(event=event).pk)
    talk.event_describe()
    talk.event_localize()
    talk.event_full()
    talk.title_localize()
    talk.title_map()
    talk.link()
    talk.hostname()
    talk.urls.base.full()
    room = Room.objects.create()
    room.full_link()
    room.own_full()
    room.urls.edit.full()
    room.full()


def views():
    Plain.objects.create()
    view = EventView()
    view.kwargs = {}
    view.use()
    view.use_context()
    sub = SubView()
    sub.kwargs = {}
    sub.use_sub()
    sub.use()


def run():
    descriptors()
    aliases()
    class_methods()
    mro()
    replaced()
    by_name()
    urls()
    views()
    flows.run()
    dynamic.run()
    rosters.run()
