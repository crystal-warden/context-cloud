from app.checks import load_check


class LocalCheck:
    def validate(self, item):
        return True


def pick_check(name):
    if name == "local":
        return LocalCheck()
    return load_check(name)


def pick_raw(name):
    if name == "local":
        return LocalCheck()
    return __import__(name)


def pick_steady(name):
    if name == "local":
        return LocalCheck()
    return LocalCheck()


class Settings:
    def __init__(self, name):
        self.name = name
        self.fixed = LocalCheck()
        self.raw = pick_raw(name)

    @property
    def check(self):
        return pick_check(self.name)

    @property
    def validate_fn(self):
        return self.check.validate

    @property
    def fixed_fn(self):
        return self.fixed.validate

    @property
    def steady_fn(self):
        return pick_steady(self.name).validate

    def run_raw(self, item):
        return self.raw.validate(item)
