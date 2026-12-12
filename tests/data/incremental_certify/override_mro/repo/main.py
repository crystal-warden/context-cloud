from parts import Bolt, GaugedPin, HeavyBolt, Nut, Pin, WeighedWasher, Washer


def run():
    bolt = Bolt()
    heavy_bolt = HeavyBolt()
    nut = Nut()
    washer = Washer()
    weighed = WeighedWasher()
    pin = Pin()
    gauged = GaugedPin()
    bolt.check()
    heavy_bolt.check()
    nut.check()
    washer.check()
    weighed.check()
    pin.check()
    gauged.check()


run()
