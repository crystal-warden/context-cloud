class A:
    def go(self):
        return self.step()

    def step(self):
        return 1


class B(A):
    pass


class C(B):
    def step(self):
        return 3
