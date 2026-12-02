def charge():
    return 1

def refund():
    return 2

class Session:
    def __init__(self, cb):
        self.cb = cb

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

def main():
    with Session(charge) as s:
        return s.cb()  # CALL

main()
