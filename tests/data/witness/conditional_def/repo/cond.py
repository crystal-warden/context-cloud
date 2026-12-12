import os

if os.environ.get("FAST"):
    def f():
        return 1
else:
    def f():
        return 2


def use():
    return f()
