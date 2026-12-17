"""The zoo app's models. Alpha and Beta are unrelated and bind the same method names, so a wrong receiver runs the other's."""
from django.db import models

from farm.models import Creature
from zoo.animals import Animal
from zoo.keepers import Keeper


class Alpha(models.Model):
    def overridden_method_label(self):
        return "Alpha"

    def overridden_cached_label(self):
        return "Alpha"

    def overridden_property_label(self):
        return "Alpha"

    def same_class_override_label(self):
        return "Alpha"

    def sibling_override_label(self):
        return "Alpha"

    def super_override_label(self):
        return "Alpha"

    def swapped_attribute_label(self):
        return "Alpha"

    def form_instance_label(self):
        return "Alpha"

    def subclass_attribute_label(self):
        return "Alpha"

    def single_write_label(self):
        return "Alpha"

    def typed_writes_label(self):
        return "Alpha"

    def subclass_write_label(self):
        return "Alpha"

    def only_alpha_label(self):
        return "Alpha"


class Beta(models.Model):
    def overridden_method_label(self):
        return "Beta"

    def overridden_cached_label(self):
        return "Beta"

    def overridden_property_label(self):
        return "Beta"

    def same_class_override_label(self):
        return "Beta"

    def sibling_override_label(self):
        return "Beta"

    def super_override_label(self):
        return "Beta"

    def swapped_attribute_label(self):
        return "Beta"

    def form_instance_label(self):
        return "Beta"

    def subclass_attribute_label(self):
        return "Beta"

    def single_write_label(self):
        return "Beta"

    def typed_writes_label(self):
        return "Beta"

    def subclass_write_label(self):
        return "Beta"


class Tiger(Creature):
    """A concrete child of farm's Creature, in a module that binds Keeper to zoo's model. Django reads the string in farm."""


class ProxyCreature(Creature):
    class Meta:
        proxy = True


class Stable(models.Model):
    """A bare string that the module's own binding and the app agree on, so the call through it is certain and right."""

    resident = models.ForeignKey("Keeper", on_delete=models.CASCADE, null=True)


class Pointed(models.Model):
    """A field called target, as an unrelated model has one, which a getter of that name below must not depend on."""

    target = models.ForeignKey(Alpha, on_delete=models.CASCADE, null=True, related_name="+")
