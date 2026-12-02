HOLD_THRESHOLD = 10


class Rule:
    def holds(self, units):
        return units > HOLD_TRESHOLD
