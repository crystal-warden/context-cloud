import functools
from functools import partial


def scale(factor, value):
    return factor * value


double = partial(scale, 2)
triple = functools.partial(scale, 3)
twice = partial(scale, 2)
twice = partial(scale, 4)


def collide(a, b):
    return a + b


def run():
    return [double(1), triple(1), twice(1)]
