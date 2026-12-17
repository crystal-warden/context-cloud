from django.urls import path

from storefront import views

urlpatterns = [
    path("", views.home),
    path("account/", views.account),
    path("submit/", views.submit),
    path("shared/", views.shared),
    path("kept/", views.kept),
    path("swapped/", views.swapped),
    path("api/", views.api),
    path("moved/", views.moved),
    path("reused/", views.reused),
]
