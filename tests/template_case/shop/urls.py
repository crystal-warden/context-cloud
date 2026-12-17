from django.urls import path

from shop import views

urlpatterns = [
    path("", views.home),
    path("about/", views.about),
    path("dynamic/", views.dynamic),
    path("nonliteral/", views.nonliteral),
    path("clash/", views.clash),
    path("from/", views.partial_from),
    path("as-string/", views.as_string),
    path("chained/", views.chained),
    path("bound/", views.bound),
    path("bound-twice/", views.bound_twice),
    path("never-rendered/", views.never_rendered),
    path("chosen/", views.chosen),
    path("chosen-by-name/", views.chosen_by_name),
    path("chosen-mixed/", views.chosen_mixed),
    path("chosen-absent/", views.chosen_absent),
    path("as-response/", views.as_response),
    path("as-simple-response/", views.as_simple_response),
    path("other-engine/", views.other_engine),
    path("cards/", views.cards),
    path("live/", views.live),
    path("newer/", views.newer),
    path("listing/", views.Listing.as_view()),
    path("renamed/", views.Renamed.as_view()),
    path("asview/", views.AsView.as_view(template_name="shop/other.html")),
    path("chooser/", views.Chooser.as_view()),
    path("hooked/", views.Hooked.as_view()),
    path("doubled/", views.Doubled.as_view()),
]
