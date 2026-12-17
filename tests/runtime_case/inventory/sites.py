from django.contrib import admin
from django.contrib.admin.sites import AdminSite

from inventory.models import Crate, Pallet, Warehouse


class StaffAdminSite(AdminSite):
    site_header = "Staff"


staff_site = StaffAdminSite(name="staff")
hidden_site = AdminSite(name="hidden")


def names():
    return ("label",)


class BaseStockAdmin(admin.ModelAdmin):
    def get_queryset(self, request):
        return super().get_queryset(request)

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)

    def has_delete_permission(self, request, obj=None):
        return False


class StockAdmin(BaseStockAdmin):
    def get_queryset(self, request):
        return super().get_queryset(request)


class WarehouseAdmin(StockAdmin):
    def get_queryset(self, request):
        return super().get_queryset(request)

    def has_delete_permission(self, request, obj=None):
        return True


staff_site.register(Warehouse, WarehouseAdmin)


@admin.register(Pallet, site=hidden_site)
class PalletAdmin(BaseStockAdmin):
    list_display = tuple(names())


@admin.register(Crate, site=hidden_site)
class CrateAdmin(BaseStockAdmin):
    pass


admin.site.register(Crate, CrateAdmin)
