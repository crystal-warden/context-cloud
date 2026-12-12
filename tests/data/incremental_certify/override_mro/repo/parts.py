class Part:
    def weight(self):
        return 1


class Bolt(Part):
    def check(self):
        return self.weight()


class Heavy(Part):
    def weight(self):
        return 9


class HeavyBolt(Bolt, Heavy):
    pass


class Nut(Part):
    def check(self):
        return self.weight()


class Washer(Part):
    def check(self):
        return self.weight()


class Scale:
    def weight(self):
        return 50


class WeighedWasher(Scale, Washer):
    pass


class Pin(Part):
    def check(self):
        return self.weight()


class Gauge:
    def weight(self):
        return 70


class GaugedPin(Pin, Gauge):
    pass
