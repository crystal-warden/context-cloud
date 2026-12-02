from pkg.shapes import Square, total
import ratio


def run():
    squares = [Square(n) for n in range(3)]
    ratio.check()
    return total(squares)
