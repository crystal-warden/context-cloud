def post():
    return 7
def deco_0(fn):
    return post
@deco_0
def charge():
    return 1
def blk0():
    charge()
def post():
    return 1
def refund():
    return 2
post = refund
def blk1():
    post()
def run():
    try:
        blk0()
    except Exception:
        pass
    try:
        blk1()
    except Exception:
        pass
run()
