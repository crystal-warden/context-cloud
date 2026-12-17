from inventory.models import Blog, Entry, Topic
from stockpkg.models import Operator


def add_entry(topic):
    topic.entry_set.create(text="x")


def add_entry_to_known():
    topic = Topic(title="known")
    topic.entry_set.create(text="x")
    topic.entry_set.get_or_create(text="y")


def add_post_or_entry(blog):
    blog.entry_set.update_or_create(title="z")


def attach(topic, note, options):
    topic.notes.add(note)
    topic.notes.add(note, bulk=True)
    topic.notes.add(note, bulk=False)
    topic.notes.remove(note, bulk=options)
    topic.notes.clear(**options)
    topic.notes.set([note])


def purge(topic):
    topic.entry_set.all().delete()
    topic.notes.filter(pk=1).delete()


class Store:
    @property
    def shelves(self):
        return None


def entry_set():
    return None


def shelve(topic):
    topic.shelves.create()
    topic.shelves.all().delete()


def retag_reverse(tag, item):
    tag.item_set.add(item)
    tag.fitted.remove(item)
    tag.item_set.create()


def retire_operator():
    Operator.objects.filter(pk=1).delete()


class Basket:
    def fill(self, item):
        self.tags.add(item)


async def add_entry_later(topic):
    await topic.entry_set.acreate(text="x")
    await topic.entry_set.aget_or_create(text="y")
    await topic.entry_set.aupdate_or_create(text="z")


async def add_entry_to_known_later():
    topic = Topic(title="known")
    await topic.entry_set.acreate(text="x")


async def attach_later(topic, note, options):
    await topic.notes.aadd(note)
    await topic.notes.aadd(note, bulk=True)
    await topic.notes.aadd(note, bulk=False)
    await topic.notes.aremove(note, bulk=options)
    await topic.notes.aclear(**options)
    await topic.notes.aset([note])


async def retag_reverse_later(tag, item):
    await tag.item_set.aadd(item)
    await tag.fitted.aremove(item)
    await tag.item_set.aclear()
    await tag.item_set.aset([item])


async def save_and_delete_later():
    entry = Entry(text="x")
    await entry.asave()
    await entry.adelete()
    await Entry.objects.acreate(text="y")
    await Entry.objects.aget_or_create(text="z")
    await Entry.objects.filter(pk=1).adelete()


def delete_after_more_steps(topic):
    topic.entry_set.order_by("text").delete()
    topic.entry_set.filter(pk=1).distinct().select_related("topic").prefetch_related("remark_set").delete()
    topic.notes.only("pk").defer("topic").using("default").reverse().none().delete()
    topic.notes.annotate(size=1).alias(other=2).exclude(pk=2).all().delete()


def delete_after_model_steps():
    Entry.objects.order_by("text").only("text").delete()
    Entry.objects.select_related("topic").distinct().reverse().delete()


def delete_after_steps_that_change_the_rows(topic):
    topic.entry_set.values().delete()
    topic.entry_set.filter(pk=1).values_list("pk").delete()
    topic.entry_set.dates("created", "day").delete()
    topic.entry_set.distinct("text").delete()
    topic.entry_set.union(topic.entry_set.all()).delete()
    Entry.objects.values("text").delete()
    Entry.objects.order_by("text").values_list("pk", flat=True).delete()
    Entry.objects.datetimes("created", "day").delete()
    Entry.objects.intersection(Entry.objects.all()).delete()


def delete_after_a_step_nobody_reads(topic, helper):
    topic.entry_set.filter(pk=1).narrowed_by(helper).delete()
    Entry.objects.filter(pk=1).narrowed_by(helper).delete()
