"""Abstract bases whose methods call through attributes that the concrete models declare again."""
from django.db import models
from django.utils.functional import cached_property


class Owner(models.Model):
    """The employer a base class names, which the concrete models below do not use."""

    def describe(self):
        return "shared owner"


class Employer(models.Model):
    def describe(self):
        return "employer"


class Landlord(models.Model):
    def describe(self):
        return "landlord"


class Owned(models.Model):
    """The abstract base declares the foreign key and the method that reads it."""

    owner = models.ForeignKey(Employer, null=True, on_delete=models.CASCADE, related_name="+")

    class Meta:
        abstract = True

    def owner_label(self):
        return self.owner.describe()

    def parent_label(self):
        return self.parent.describe()

    @property
    def parent(self):
        return Employer()

    def helper_label(self):
        return self.helper().describe()

    helper = Employer

    def named_label(self):
        return self.named_owner.describe()

    @cached_property
    def named_owner(self):
        return Employer()


class Reference(models.Model):
    """An abstract base whose foreign key names a model without an app label, which each concrete app resolves itself."""

    target = models.ForeignKey("Employer", null=True, on_delete=models.CASCADE, related_name="+")

    class Meta:
        abstract = True

    def target_label(self):
        return self.target.describe()


    def compare_label(self, other: "Reference"):
        return other.target.describe()

    def local_label(self):
        mine = self
        return mine.target.describe()

    def named_target_label(self):
        target = self.target
        return target.describe()

    def unpacked_target_label(self):
        first, second = self.target, self.target
        return first.describe() + second.describe()

    def direct_label(self):
        return Employer().describe()


def target_label_of(item: Reference):
    return item.target.describe()


def queried_label(items: "models.QuerySet[Reference]"):
    return items.first().target.describe()
