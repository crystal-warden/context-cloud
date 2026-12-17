from parts import Bird, Cat, Dog


def carried():
    pet = Cat()
    for _ in range(2):
        pet.speak()
        pet = Dog()


def steady():
    pet = Cat()
    pet.speak()
    pet = Dog()
    pet.walk()
    Bird().fly()


def positions():
    pets = [Cat()]
    pets.insert(0, Dog())
    pets[0].speak()
    pets[-1].walk()
    pets[1:][0].speak()


def positions_kept():
    pets = [Cat(), Dog()]
    pets[0].speak()
    pets[1].walk()


def picked():
    pet = max([Cat(), Dog()], key=id)
    pet.speak()
    other = Cat() or Dog()
    other.walk()


def closure():
    pet = Cat()

    def read():
        return pet.speak()

    pet = Dog()
    return read()


class Keeper:
    def __init__(self):
        self.pets = [Cat()]

    def first(self):
        return self.pets[0].speak()

    def declared(self):
        pet: Cat = Dog()
        return pet.walk()


def held(pets):
    return pets[0].speak()


carried()
steady()
positions()
positions_kept()
picked()
closure()
Keeper().first()
Keeper().declared()
held([Cat()])
