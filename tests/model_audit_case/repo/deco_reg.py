HANDLERS = {}


def register(fn):
    HANDLERS[fn.__name__] = fn
    return fn


def fallback():
    return "fallback"


def swap(fn):
    return fallback


@register
def ship():
    return "ship"


@swap
@register
def hold():
    return "hold"


def route():
    ship()
    return hold()
