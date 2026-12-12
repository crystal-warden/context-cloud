class Base:
    def step(self):
        return 1


class Sub(Base):
    def step(self):
        return 2


def run():
    b = Base()
    return b.step()
