from functools import wraps


def keeps_request(label):
    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            return view(request, *args, **kwargs)
        return wrapper
    return decorator


def swaps_request(view):
    def wrapper(request, *args, **kwargs):
        return view(None, *args, **kwargs)
    return wrapper
