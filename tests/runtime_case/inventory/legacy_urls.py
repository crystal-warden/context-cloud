from django.urls import path

from inventory.legacy import legacy_site

urlpatterns = [path("legacy/", legacy_site.urls)]
