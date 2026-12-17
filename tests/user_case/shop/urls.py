from django.urls import path

from shop import views

urlpatterns = [
    path("", views.home),
    path("dashboard/", views.dashboard),
    path("articles/", views.ArticleView.as_view()),
    path("members/", views.MemberView.as_view()),
    path("api/", views.ReportView.as_view()),
    path("static/", views.LookupView.as_view()),
]
