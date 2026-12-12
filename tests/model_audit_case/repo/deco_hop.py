def stub():
    return 0


def chooser(fn):
    return fn


def pick(fn):
    return chooser(fn)


@pick
def charge():
    return 1


def swap_in(fn):
    return stub


chooser = swap_in


def pay():
    return charge()
