class Stamp:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)


class Audit(Stamp):
    pass


class Trace(Stamp):
    pass
