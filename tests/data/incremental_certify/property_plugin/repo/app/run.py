from app.config import Settings, pick_check


def run(name, item):
    settings = Settings(name)
    first = settings.validate_fn(item)
    chosen = pick_check(name)
    second = chosen.validate(item)
    third = settings.fixed_fn(item)
    fourth = settings.steady_fn(item)
    return first, second, third, fourth, settings.run_raw(item)
