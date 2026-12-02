def chargeback_rate(category):
    return 0.05


def chargeback(category, units):
    return units * charge_rate(category)
