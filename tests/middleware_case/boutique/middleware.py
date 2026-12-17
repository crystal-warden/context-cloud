from django.utils.deprecation import MiddlewareMixin

from boutique.decorators import timed


class Timing:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.GET.get("t")
        request.user.email_user("hello")
        request.session.get("k")
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        request.get_host()
        return None

    def process_exception(self, request, exception):
        request.build_absolute_uri()
        return None

    def process_template_response(self, request, response):
        request.POST.get("p")
        return response

    def helper(self, request):
        request.GET.get("helper")


class Legacy(MiddlewareMixin):
    def process_request(self, request):
        request.GET.get("legacy")
        request.session.get("legacy")

    def process_response(self, request, response):
        request.build_absolute_uri("legacy")
        return response


def counting_factory(get_response):
    def middleware(request):
        request.GET.get("counted")
        request.session.get("counted")
        return get_response(request)

    def other(request):
        request.GET.get("other")
    return middleware


class Wrapped:
    def __init__(self, get_response):
        self.get_response = get_response

    @timed
    def __call__(self, request):
        request.GET.get("wrapped")
        return self.get_response(request)
