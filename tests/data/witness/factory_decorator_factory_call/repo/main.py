from billing import *
import orders
import billing

def blk2():
    charge()
def run():
    try:
        orders.blk0()
    except Exception:
        pass
    try:
        billing.blk1()
    except Exception:
        pass
    try:
        blk2()
    except Exception:
        pass
run()
