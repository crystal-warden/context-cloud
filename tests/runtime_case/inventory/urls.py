from django.urls import path

from inventory.sites import staff_site

urlpatterns = [path("staff/", staff_site.urls)]
