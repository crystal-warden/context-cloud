from django.contrib import admin
from django.contrib.admin import site

from storefront.models import Topic

admin.site.register(Topic)
site.unregister(Topic)
admin.site.has_permission(None)
admin.site.nonsense(Topic)
