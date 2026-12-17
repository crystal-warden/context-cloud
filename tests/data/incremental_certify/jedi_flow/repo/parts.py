class Cat:
    def speak(self):
        return "cat"

    def walk(self):
        return "cat walks"


class Dog:
    def speak(self):
        return "dog"

    def walk(self):
        return "dog walks"


class Bird:
    def fly(self):
        return "bird"


def build(kind):
    return {"cat": Cat, "dog": Dog}[kind]()


def either(kind):
    if kind == "cat":
        return Cat()
    return build(kind)


def only_cats(flag):
    if flag:
        return Cat()
    return Cat()


class Chooser:
    def __init__(self, kind):
        self.kind = kind

    @property
    def pet(self):
        if self.kind == "cat":
            return Cat()
        return build(self.kind)


class Factory:
    @classmethod
    def made(cls, flag):
        if flag:
            return Cat()
        return build(flag)


pick = lambda flag: Cat() if flag else build(flag)


def many(flag):
    yield Cat()
    yield build(flag)
