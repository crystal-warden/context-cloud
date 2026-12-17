from django.shortcuts import render
from django.template.loader import get_template, render_to_string, select_template
from django.template.response import SimpleTemplateResponse, TemplateResponse
from django.views.generic import TemplateView, View


def home(request):
    return render(request, "shop/home.html", {})


def about(request):
    return render(request, template_name="shop/about.html")


def dynamic(request):
    name = request.GET.get("t")
    return render(request, name)


def nonliteral(request):
    return render(request, "shop/nonliteral.html")


def clash(request):
    return render(request, "shop/clash.html")


def partial_from(request):
    return render(request, "shop/from.html")


def unrouted(request):
    return render(request, "shop/unrouted.html")


class Listing(TemplateView):
    template_name = "shop/listing.html"


class Renamed(TemplateView):
    template_name = "shop/renamed.html"

    def get_template_names(self):
        return ["shop/elsewhere.html"]


class AsView(TemplateView):
    template_name = "shop/asview.html"


# -- the other ways a view renders a template by name ---------------------------------------------------------------------------

def as_string(request):
    return render_to_string("shop/string.html", {})


def chained(request):
    return get_template("shop/chained.html").render({}, request)


def bound(request):
    page = get_template("shop/bound.html")
    return page.render({})


def bound_twice(request):
    page = get_template("shop/bound_first.html")
    page = get_template("shop/bound_second.html")
    return page.render({})


def never_rendered(request):
    get_template("shop/unrendered.html")
    return None


def chosen(request):
    return select_template(["shop/chosen.html", "shop/fallback.html"]).render({})


def chosen_by_name(request):
    names = ["shop/by_name.html"]
    return select_template(names).render({})


def chosen_mixed(request):
    return select_template(["shop/mixed.html", request.GET.get("t")]).render({})


def chosen_absent(request):
    return select_template(["shop/absent.html", "shop/second.html"]).render({})


def as_response(request):
    return TemplateResponse(request, "shop/response.html")


def as_simple_response(request):
    return SimpleTemplateResponse("shop/simple.html")


def other_engine(request):
    return render_to_string("shop/engine.html", using="other")


def cards(request):
    return render(request, "shop/cardpage.html")


def live(request):
    return render(request, "shop/live.html")


def newer(request):
    return render(request, "shop/newer.html")


# -- a class view that renders inside its own methods ----------------------------------------------------------------------------

class Chooser(View):
    def get(self, request):
        return render(request, "shop/verb_get.html", {})

    def post(self, request):
        return render(self.request, "shop/verb_post.html", {})

    def put(self, request):
        return render_to_string("shop/verb_string.html", {})

    def delete(self, request):
        return TemplateResponse(self.request, "shop/verb_response.html")

    def patch(self, request):
        return render(request, "shop/verb_engine.html", using="other")

    def head(self, request):
        return render(request, request.GET.get("t"))

    def options(self, request):
        return render(request, "shop/verb_starred.html", *request.GET.get("a"))

    def helper(self, request):
        return render(request, "shop/verb_helper.html", {})


class Hooked(TemplateView):
    def render_to_response(self, context):
        return render(self.request, "shop/verb_hook.html", context)


class Doubled(View):
    def get(self, request):
        return render(request, "shop/verb_first.html", {})

    get = None
