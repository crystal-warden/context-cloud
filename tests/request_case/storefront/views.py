from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.views.decorators.http import require_POST
from rest_framework.decorators import api_view

from storefront.decorators import keeps_request, swaps_request


def home(request):
    request.GET.get("page")
    request.POST.get("name")
    request.GET.getlist("tag")
    request.session.get("cart")
    request.get_host()
    request.build_absolute_uri()
    request.session.flush()
    request.user.has_perm("shop.view")
    request.META.get("HTTP_HOST")
    request.GET.nonsense()
    request.nonsense()
    return HttpResponse("")


@login_required
def account(request):
    request.GET.get("a")
    return HttpResponse("")


@require_POST
def submit(request):
    request.POST.get("q")
    return HttpResponse("")


def shared(request):
    request.GET.get("shared")
    return HttpResponse("")


@keeps_request("x")
def kept(request):
    request.GET.get("kept")
    return HttpResponse("")


@swaps_request
def swapped(request):
    request.GET.get("swapped")
    return HttpResponse("")


@api_view(["GET"])
def api(request):
    request.GET.get("api")
    return HttpResponse("")


def moved(request):
    request = request.clone()
    request.GET.get("moved")
    return HttpResponse("")


def reused(request):
    def inner(request):
        return request
    request.GET.get("reused")
    return HttpResponse("")


def helper(request):
    request.GET.get("helper")
    return HttpResponse("")


@login_required
def account_helper(request, user_request):
    request.GET.get("account_helper")
    return HttpResponse("")
