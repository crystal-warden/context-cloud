from transform import normalize


def process(records):
    return [normalize(r) for r in records]
