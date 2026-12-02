"""The desk's disposition rule."""


def disposition(category, units, site, threshold=10):
    """What happens to a lot with this defect."""
    return "hold" if units >= threshold else "review"
