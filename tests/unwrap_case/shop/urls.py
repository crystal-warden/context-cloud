from django.urls import include, path, re_path

from shop import views

sub = [path("a/", views.index, name="a")]

urlpatterns = [
    path("", views.index, name="index"),
    path("v/", views.Page.as_view(), name="page"),
    re_path(r"^r/$", views.index),
    path("s/", include(sub)),
]
