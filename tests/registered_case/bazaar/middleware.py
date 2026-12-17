from django.utils.deprecation import MiddlewareMixin


class Timing:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        return None

    def process_exception(self, request, exception):
        return None

    def process_template_response(self, request, response):
        return response

    def helper(self):
        return None


class Legacy(MiddlewareMixin):
    def process_request(self, request):
        return None

    def process_response(self, request, response):
        return response


class Bare:
    """Listed in MIDDLEWARE, but nothing calls process_request on a class that has no MiddlewareMixin."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_request(self, request):
        return None


class Unlisted:
    def __call__(self, request):
        return None


def counting_factory(get_response):
    def middleware(request):
        return get_response(request)
    return middleware
