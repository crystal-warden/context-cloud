"""Inheritance, proxies, generic relations and instances rebuilt as another class."""
from django.contrib.contenttypes.fields import GenericForeignKey, GenericRelation
from django.contrib.contenttypes.models import ContentType
from django.db import models


class Described(models.Model):
    """An abstract base whose own methods call methods that each concrete model overrides."""

    title = models.CharField(max_length=50)

    class Meta:
        abstract = True

    def summary(self):
        return self.label() + self.extra()

    def label(self):
        return "base " + self.title

    def extra(self):
        return ""


class Note(models.Model):
    content_type = models.ForeignKey(ContentType, on_delete=models.CASCADE)
    object_id = models.PositiveIntegerField()
    target = GenericForeignKey("content_type", "object_id")

    def target_label(self):
        return self.target.label()


class Book(Described):
    notes = GenericRelation(Note)

    def label(self):
        return "book " + self.title

    def first_note_label(self):
        return self.notes.first().target.label()


class Magazine(Described):
    notes = GenericRelation(Note)

    def label(self):
        return "magazine " + self.title

    def extra(self):
        return "!"


class Item(models.Model):
    title = models.CharField(max_length=50)

    def label(self):
        return "item " + self.title


class Gadget(Item):
    """Multi table inheritance: the child row is reached from the parent through `gadget`."""

    def label(self):
        return "gadget " + self.title

    def gadget_label(self):
        return self.item_ptr.label()


class Gizmo(Gadget):
    class Meta:
        proxy = True

    def label(self):
        return "gizmo " + self.title


class Shape(models.Model):
    kind = models.CharField(max_length=10, default="circle")

    @classmethod
    def from_db(cls, db, field_names, values):
        instance = super().from_db(db, field_names, values)
        instance.__class__ = {"circle": Circle, "square": Square}.get(instance.kind, cls)
        return instance

    def area(self):
        return 0


class Circle(Shape):
    class Meta:
        proxy = True

    def area(self):
        return 3


class Square(Shape):
    class Meta:
        proxy = True

    def area(self):
        return 4


from catalog.owned import Contract, Employer, Job, Lease  # noqa: E402,F401  the models module of an installed app holds every model
