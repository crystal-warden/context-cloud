from django.contrib import admin

from shop.adminbase import StampedAdmin
from shop.models import Credit, Invoice, Order


@admin.action(description="Export orders")
def export_orders(modeladmin, request, queryset):
    return None


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    actions = ["mark_paid", export_orders]
    list_display = ("number", "status_label", "order_total")

    def get_queryset(self, request):
        return super().get_queryset(request)

    def save_model(self, request, obj, form, change):
        return None

    def mark_paid(self, request, queryset):
        return None

    def status_label(self, obj):
        return "ok"

    def unused_helper(self):
        return None


class Unregistered(admin.ModelAdmin):
    def get_queryset(self, request):
        return None


class StatusFilter(admin.SimpleListFilter):
    title = "status"
    parameter_name = "status"

    def lookups(self, request, model_admin):
        return []

    def queryset(self, request, queryset):
        return queryset

    def describe(self):
        return None


class AmountFilter(admin.SimpleListFilter):
    def lookups(self, request, model_admin):
        return []


class InvoiceAdmin(StampedAdmin):
    list_display = StampedAdmin.list_display + ("ref_code", "net")
    readonly_fields = ("stamp",) + ("net",)
    actions = StampedAdmin.actions + [export_orders]
    list_filter = ("created", ("amount", AmountFilter), StatusFilter)

    def __init__(self, model, admin_site):
        super().__init__(model, admin_site)

    def save_model(self, request, obj, form, change):
        return None

    def has_delete_permission(self, request, obj=None):
        return True


admin.site.register(Invoice, InvoiceAdmin)


def computed():
    return ("shown",)


class CreditAdmin(StampedAdmin):
    list_display = tuple(computed())
    readonly_fields = (*computed(), "shown")
    actions = ["archive"] if True else []
    list_filter = ("amount",)


admin.site.register(Credit, admin_class=CreditAdmin)
