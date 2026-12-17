"""A concrete model whose module binds the name Keeper to another app's model."""
from django.db import models

from farm.models import Keeper


class Animal(models.Model):
    """Django reads "Keeper" in the zoo app, which is zoo.keepers.Keeper. The module's own name Keeper is farm's."""

    custodian = models.ForeignKey("Keeper", on_delete=models.CASCADE, null=True)

    def other_keeper(self):
        return Keeper()
