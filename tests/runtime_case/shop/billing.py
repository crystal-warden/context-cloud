from shop import signals
from shop.models import Invoice, Order


def settle(order):
    signals.order_paid.send(sender=order.__class__, order=order)


def quiet(order):
    return order


def settle_invoice(invoice):
    signals.order_paid.send(sender=Invoice, order=invoice)


def settle_by_text():
    signals.order_paid.send_robust(sender="shop.Order")


def place(number):
    order = Order(number=number)
    order.save()
    return order


def bill(number):
    return Invoice.objects.create(number=number)


def drop(number):
    Order.objects.filter(number=number).delete()


def save_unknown(thing):
    thing.save()
