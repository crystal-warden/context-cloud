from django.contrib import admin
from django.db import models


class Order(models.Model):
    number = models.CharField()

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)

    def clean(self):
        return None

    def __str__(self):
        return self.number

    def get_absolute_url(self):
        return "/orders/" + self.number

    def order_total(self):
        return 0

    def helper(self):
        return None


class Ledger:
    def save(self):
        return None


class Invoice(models.Model):
    reference = models.CharField()
    number = models.CharField()

    def delete(self, *args, **kwargs):
        return super().delete(*args, **kwargs)

    def full_clean(self, exclude=None, validate_unique=True):
        return super().full_clean(exclude, validate_unique)

    def clean_fields(self, exclude=None):
        return None

    def validate_unique(self, exclude=None):
        return None

    @admin.display(description="Reference")
    def ref_code(self):
        return self.reference.upper()

    def net(self):
        return 0


class Credit(models.Model):
    amount = models.CharField()

    def shown(self):
        return self.amount
