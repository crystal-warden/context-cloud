def traced(function):
    def inner(request):
        return function(request.copy())
    return inner


def timed(function):
    def inner(self, request):
        return function(self, request.copy())
    return inner
