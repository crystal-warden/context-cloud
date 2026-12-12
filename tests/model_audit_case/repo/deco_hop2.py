def stub():
    return 0


def keep(fn):
    return fn


def pick(fn):
    return keep(fn)


@pick
def charge():
    return 1


def drop(fn):
    return stub


keep = drop


def pay():
    return charge()
