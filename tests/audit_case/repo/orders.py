from payments import charge
import payments


def checkout(total):
    charge(total)
    payments.refund(total)
    unknown_thing(total)
