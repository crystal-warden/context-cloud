import functools

def logged(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        return fn(*args, **kwargs)
    return wrapper

def plain(fn):
    return fn

@logged
def refund(n):
    return n

@plain
def credit(n):
    return n

def run(cb):
    return cb(1)  # CALL

run(refund)
run(credit)
