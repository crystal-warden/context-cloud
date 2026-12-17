from django.contrib.admin.sites import AdminSite

from inventory.models import Pallet
from inventory.sites import BaseStockAdmin

legacy_site = AdminSite(name="legacy")


class LegacyAdmin(BaseStockAdmin):
    pass


legacy_site.register(Pallet, LegacyAdmin)
