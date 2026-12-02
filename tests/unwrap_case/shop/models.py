from django.db import models
from django.db.models import Manager


class Plain(models.Model):
    name = models.CharField(max_length=10, default="")
    size = 3


class Base(models.Model):
    class Meta:
        abstract = True


class Child(Base):
    label = models.CharField(max_length=10, default="")


class Sub(Plain):
    extra = models.CharField(max_length=10, default="")


class ActiveManager(models.Manager):
    def active(self):
        return self.filter(name="a")


class Scoped(models.Manager):
    def get_queryset(self):
        return super().get_queryset().filter(name="a")


class Hidden(models.Model):
    name = models.CharField(max_length=10, default="")
    objects = Scoped()


class Custom(models.Model):
    name = models.CharField(max_length=10, default="")
    objects = ActiveManager()


class Inherits(Custom):
    pass


class Declared(models.Model):
    name = models.CharField(max_length=10, default="")
    objects = Manager()


class Tagged(models.Model):
    name = models.CharField(max_length=10, default="")
    plain = models.ForeignKey(Plain, on_delete=models.CASCADE, related_name="tagged_set", null=True)
    tags = models.ManyToManyField(Plain, related_name="tags_of")


class Counts(models.QuerySet):
    def named(self, name):
        return self.filter(name=name)


class FromQS(models.Model):
    name = models.CharField(max_length=10, default="")
    objects = Counts.as_manager()


class Patched(models.Model):
    name = models.CharField(max_length=10, default="")


Patched.objects = ActiveManager()
