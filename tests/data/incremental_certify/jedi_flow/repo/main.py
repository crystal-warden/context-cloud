from parts import Cat, Chooser, Dog, build, either, only_cats


def unions(kind, pet=None):
    one = Cat()
    if kind:
        one = build(kind)
    one.speak()
    if pet is None:
        pet = Cat()
    pet.speak()


def with_body():
    pet = Dog()
    with open("x"):
        pet = Cat()
    pet.speak()


def nested():
    pet = Cat()

    def swap():
        nonlocal pet
        pet = Dog()

    swap()
    pet.speak()


def returns(kind):
    either(kind).speak()
    only_cats(kind).speak()
    Chooser(kind).pet.speak()
    one = either(kind)
    one.walk()


def straight():
    pet = Dog()
    pet = Cat()
    pet.speak()


def more(flag):
    from parts import Factory, many, pick
    Factory.made(flag).speak()
    pick(flag).speak()
    for pet in many(flag):
        pet.walk()
    box = Cat()
    if flag:
        box = build(flag)
    box.speak()
