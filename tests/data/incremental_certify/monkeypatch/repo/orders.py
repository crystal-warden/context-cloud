import payments


def checkout(total):
    return payments.charge(total)
