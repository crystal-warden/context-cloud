class myint(int):
    pass


def check():
    tests = [10, 0, -10, 1, True, False, myint(42)]
    for value in tests:
        numerator, denominator = value.as_integer_ratio()
        print(numerator, denominator)
