from payments import charge
import payments
from cart import Cart


def checkout(total):
    charge(total)
    payments.charge(total)
    c = Cart()
    c.add(total)
