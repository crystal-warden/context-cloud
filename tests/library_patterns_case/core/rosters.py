"""Containers the reading scope does not own: an attribute another method changes, a parameter, a module level list."""
from core.models import Alpha, Beta

SHARED = []


class Roster:
    def __init__(self):
        self.pets = [Alpha.objects.create(), Beta.objects.create()]

    def front_first(self):
        self.pets.insert(0, Beta.objects.create())

    def first_speaks(self):
        return self.pets[0].speak()

    def last_walks(self):
        return self.pets[-1].walk()

    def popped(self):
        return self.pets.pop(0).speak()

    def iterated(self):
        return next(iter(self.pets)).walk()


class Kennel:
    def __init__(self):
        self.dogs = [Beta.objects.create()]

    def first_speaks(self):
        return self.dogs[0].speak()


def from_parameter(pets):
    return pets[0].speak()


def shared_first():
    return SHARED[0].speak()


def fill_shared():
    SHARED.append(Alpha.objects.create())
    SHARED.insert(0, Beta.objects.create())


def run():
    roster = Roster()
    roster.first_speaks()
    roster.front_first()
    roster.first_speaks()
    roster.last_walks()
    roster.popped()
    roster.iterated()
    Kennel().first_speaks()
    from_parameter([Alpha.objects.create(), Beta.objects.create()])
    from_parameter([Beta.objects.create()])
    fill_shared()
    shared_first()
