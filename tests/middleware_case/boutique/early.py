class Early:
    """Listed before the session and auth middleware, so its own code runs before they set request.session and request.user."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.GET.get("early")
        request.session.get("early")
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        request.session.get("view")
        return None
