def dumps(obj):
    return "mine"

try:
    from json import *
except ImportError:
    pass

def run(cb):
    return cb(1)  # CALL

run(dumps)
