from orders import *

def blk1():
    charge1()
def deco_2(label):
    def inner(fn):
        return fn
    return inner
@deco_2("x")
def charge():
    return 1
