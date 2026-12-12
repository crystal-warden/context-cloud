from ratio import myint


class Shape:
    def area(self):
        return 0

    def scaled(self, factor):
        return myint(factor).as_integer_ratio()


class Square(Shape):
    def __init__(self, side):
        self.side = side

    def area(self):
        return self.side * self.side


def total(shapes):
    return sum(s.area() for s in shapes)
