import payments


def fake(amount):
    return 0


payments.charge = fake
