def audit_log():
    return "logged"


def replace_with_log(fn):
    return audit_log


@replace_with_log
def charge():
    return 1


def checkout():
    return charge()
