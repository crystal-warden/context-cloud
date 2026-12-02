"""The desk's disposition rule."""

HOLD = "hold"


def disposition(category, units, threshold=10):
    """What happens to a lot with this defect."""
    if category == "damaged carton" and units >= threshold:
        return holdd
    return "review"
