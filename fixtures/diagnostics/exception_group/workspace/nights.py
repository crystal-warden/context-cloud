LIMIT = 3


def check_night(night):
    return lmit - night


def check_lot(lot):
    raise ValueError(f"lot {lot} has no supplier")


def main():
    errors = []
    for fn, arg in ((check_night, 1), (check_lot, "L7")):
        try:
            fn(arg)
        except Exception as e:
            errors.append(e)
    raise ExceptionGroup("nights failed", errors)


main()
