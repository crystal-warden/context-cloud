from unittest import mock


def charge():
    return 1


def refund():
    return 2


class Service:
    def __init__(self):
        self.cb = charge

    def ping(self):
        return 0


def main():
    svc = Service()
    with mock.patch.object(svc, "ping", return_value=5):
        svc.ping()
    return svc.cb()  # CALL


main()
