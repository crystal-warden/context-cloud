from django.db import models

from stockpkg.managers import SubclassManager


class Stamped(models.Model):
    stamp = models.CharField()

    class Meta:
        abstract = True

    def refresh(self):
        self.save()

    def discard(self):
        type(self).objects.filter(stamp=self.stamp).delete()


class Pallet(Stamped):
    label = models.CharField()


class Crate(Stamped):
    label = models.CharField()


class Warehouse(models.Model):
    name = models.CharField()

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)

    def touch(self):
        self.save()

    def retire(self):
        self.delete()


class Bin(models.Model):
    warehouse = models.ForeignKey(Warehouse, on_delete=models.CASCADE)


class Label(models.Model):
    bin = models.ForeignKey("Bin", on_delete=models.CASCADE)
    parent = models.ForeignKey("self", on_delete=models.SET_NULL, null=True)


class Memo(models.Model):
    warehouse = models.ForeignKey(Warehouse, on_delete=models.SET_NULL, null=True)
    guard = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name="guarded")


class Tag(models.Model):
    name = models.CharField()


class Item(models.Model):
    tags = models.ManyToManyField(Tag)
    parts = models.ManyToManyField(Tag, through="Fitting", related_name="fitted")

    def retag(self, tag):
        self.tags.add(tag)


class Fitting(models.Model):
    item = models.ForeignKey(Item, on_delete=models.CASCADE)
    tag = models.ForeignKey(Tag, on_delete=models.CASCADE)


class Vehicle(models.Model):
    plate = models.CharField()

    def service(self):
        self.save()

    def scrap(self):
        self.delete()


class Truck(Vehicle):
    load = models.CharField()


def remove_cargo(collector, field, sub_objs, using):
    return None


class Vessel(models.Model):
    name = models.CharField()


class Cargo(models.Model):
    vessel = models.ForeignKey(Vessel, on_delete=remove_cargo)


class Topic(models.Model):
    title = models.CharField()

    def seed(self):
        self.entry_set.create(text="first")
        self.notes.add(Note(), bulk=False)
        self.notes.add(Note())

    def sweep(self):
        self.entry_set.all().delete()


class Entry(models.Model):
    topic = models.ForeignKey(Topic, on_delete=models.CASCADE)
    text = models.CharField()


class Remark(models.Model):
    entry = models.ForeignKey(Entry, on_delete=models.CASCADE)


class Note(models.Model):
    topic = models.ForeignKey(Topic, on_delete=models.SET_NULL, null=True, related_name="notes")


class Blog(models.Model):
    title = models.CharField()


class Post(models.Model):
    blog = models.ForeignKey(Blog, on_delete=models.CASCADE, related_name="entry_set")


class Shelf(models.Model):
    topic = models.ForeignKey(Topic, on_delete=models.CASCADE, related_name="shelves")


class Shipment(models.Model):
    ledger = models.ForeignKey("stockpkg.Ledger", on_delete=models.CASCADE)


class Shift(models.Model):
    operator = models.ForeignKey("stockpkg.Operator", on_delete=models.CASCADE)


class Copied(models.Model):
    plate = models.CharField()

    def duplicate(self):
        type(self)(plate=self.plate).save()

    def spawn(self):
        return self.__class__.objects.create(plate=self.plate)

    @classmethod
    def make(cls):
        return cls.objects.get_or_create(plate="made")

    def prune(self):
        type(self).objects.filter(plate=self.plate).delete()

    def again(self):
        return type(self)._default_manager.create(plate=self.plate)


class SubCopied(Copied):
    extra = models.CharField()


class Ticket(models.Model):
    title = models.CharField()


class Comment(models.Model):
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE)


class Reply(models.Model):
    comment = models.ForeignKey(Comment, on_delete=models.CASCADE)


class Spare(models.Model):
    title = models.CharField()


class OpenManager(models.Manager):
    """Narrows Django's queryset and keeps the model, so a chain through it is read."""

    def get_queryset(self):
        return super().get_queryset().filter(closed="no")


class Slot(models.Model):
    closed = models.CharField()
    objects = OpenManager()


class LooseManager(models.Manager):
    def get_queryset(self):
        return Spare.objects.filter(title="loose")


class Shade(models.Model):
    objects = LooseManager()


class FirstManager(models.Manager):
    def first(self):
        return None


class Ember(models.Model):
    objects = FirstManager()


class Patch(models.Model):
    objects = SubclassManager()


class Bent(models.Model):
    @classmethod
    def from_db(cls, db, field_names, values):
        return super().from_db(db, field_names, values)


class OpenQuerySet(models.QuerySet):
    """Adds steps and replaces `count`, which cannot change an instance, so the model is kept."""

    def open(self):
        return self.filter(closed="no")

    def count(self):
        return super().count()


class OpenFromQuerySetManager(models.Manager):
    def get_queryset(self):
        return OpenQuerySet(self.model, using=self._db).filter(closed="no")


class Folder(models.Model):
    closed = models.CharField()
    objects = OpenFromQuerySetManager()


class Binder(models.Model):
    closed = models.CharField()
    objects = models.Manager.from_queryset(OpenQuerySet)()


class Journal(models.Model):
    closed = models.CharField()
    objects = OpenQuerySet.as_manager()


LedgerManager = models.Manager.from_queryset(OpenQuerySet)


class Cabinet(models.Model):
    closed = models.CharField()
    objects = LedgerManager()


class DrawerManager(models.Manager.from_queryset(OpenQuerySet)):
    def get_queryset(self):
        return super().get_queryset().order_by("closed")


class Drawer(models.Model):
    closed = models.CharField()
    objects = DrawerManager()


class FirstQuerySet(models.QuerySet):
    def first(self):
        return None


class Marker(models.Model):
    objects = models.Manager.from_queryset(FirstQuerySet)()


class CloneQuerySet(models.QuerySet):
    def _clone(self):
        return super()._clone()


class Rewound(models.Model):
    objects = CloneQuerySet.as_manager()


class BuiltQuerySet(models.QuerySet):
    def __init__(self, model=None, query=None, using=None, hints=None):
        super().__init__(model, query, using, hints)


class BuiltManager(models.Manager):
    def get_queryset(self):
        return BuiltQuerySet(self.model, using=self._db)


class Built(models.Model):
    objects = BuiltManager()


class ValuesQuerySet(models.QuerySet):
    def values(self, *fields, **expressions):
        return super().values(*fields, **expressions)


class Listed(models.Model):
    objects = ValuesQuerySet.as_manager()


class OtherModelQuerySet(models.QuerySet):
    model = Spare


class Borrowed(models.Model):
    objects = OtherModelQuerySet.as_manager()


class WrongModelManager(models.Manager):
    def get_queryset(self):
        return OpenQuerySet(Spare, using=self._db)


class Misfiled(models.Model):
    objects = WrongModelManager()


class Board(models.Model):
    title = models.CharField()


class Card(models.Model):
    board = models.ForeignKey(Board, on_delete=models.CASCADE, related_name="cards")


class Slip(models.Model):
    closed = models.CharField()
    board = models.ForeignKey(Board, on_delete=models.CASCADE, related_name="slips")
    objects = OpenManager()


class Perch(models.Model):
    board = models.ForeignKey(Board, on_delete=models.CASCADE, related_name="perches")
    objects = LooseManager()


class Pin(models.Model):
    boards = models.ManyToManyField(Board, related_name="pins")


class Tab(models.Model):
    board = models.ForeignKey(Board, on_delete=models.CASCADE, related_name="tabs")


class Gadget:
    @property
    def tabs(self):
        return None


class Dual(models.Model):
    closed = models.CharField()
    objects = OpenManager()
    extras = models.Manager()


class Named(models.Model):
    closed = models.CharField()
    objects = OpenManager()

    class Meta:
        default_manager_name = "objects"
