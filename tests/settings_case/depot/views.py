from django.shortcuts import render


def home(request):
    return render(request, "depot/home.html", {})
