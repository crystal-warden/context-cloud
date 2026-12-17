"""The farm app: a Keeper, and a concrete model whose bare string relation names it."""
from django.db import models


class Keeper(models.Model):
    def imported_name_label(self):
        return "farm.Keeper"

    def concrete_child_label(self):
        return "farm.Keeper"

    def proxy_child_label(self):
        return "farm.Keeper"

    def same_app_child_label(self):
        return "farm.Keeper"

    def same_module_label(self):
        return "farm.Keeper"


class Creature(models.Model):
    """The relation is the string "Keeper", which Django reads in the app of the model that holds the field, farm."""

    keeper = models.ForeignKey("Keeper", on_delete=models.CASCADE, null=True)


class Foal(Creature):
    """A child in the same app: the string reads the same Keeper there, so a call through it is certain and right."""
