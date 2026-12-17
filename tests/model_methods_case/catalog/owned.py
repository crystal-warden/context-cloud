from django.db import models

from shared.models import Landlord, Owned, Reference


class Lease(Owned):
    """Declares the `owner` field again with another model, which a base class method reads."""

    owner = models.ForeignKey(Landlord, null=True, on_delete=models.CASCADE, related_name="+")

    @property
    def parent(self):
        return Landlord()

    helper = Landlord

    @property
    def named_owner(self):
        return Landlord()


class Job(Owned):
    pass


class Employer(models.Model):
    """The model the relative reference of the abstract base names in this app."""

    def describe(self):
        return "catalog employer"


class Contract(Reference):
    pass
