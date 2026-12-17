"""The zoo app's Keeper, in a module of its own that the models module imports."""
from django.db import models


class Keeper(models.Model):
    def imported_name_label(self):
        return "zoo.Keeper"

    def concrete_child_label(self):
        return "zoo.Keeper"

    def proxy_child_label(self):
        return "zoo.Keeper"

    def same_app_child_label(self):
        return "zoo.Keeper"

    def same_module_label(self):
        return "zoo.Keeper"
