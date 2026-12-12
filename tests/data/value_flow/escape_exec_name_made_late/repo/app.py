def charge():
    return 1


def refund():
    return 2


def pick():
    return charge


f = pick()
exec("f = refund")
