class Base:
    def area(self):
        return 0


class Square(Base):
    def area(self):
        return 4


def make():
    return Square()


def measure():
    shape = make()
    return shape.area()


class Handler:
    def __call__(self, x):
        return x


handler = Handler()


def dispatch(x):
    return handler(x)
