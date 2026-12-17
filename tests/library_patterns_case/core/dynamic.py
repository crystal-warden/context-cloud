"""Objects whose class a type reader takes from a declaration, a cast or a call, and a different one runs."""
import copy
from typing import cast
import functools

from core.models import Alpha, Beta


class Trick(type):
    def __call__(cls, *args, **kwargs):
        return Beta.objects.create()


class Tricked(metaclass=Trick):
    def speak(self):
        return "tricked speaks"


class Swapper:
    def __new__(cls, *args, **kwargs):
        return Beta.objects.create()

    def speak(self):
        return "swapper speaks"


class Shifty:
    def speak(self):
        return "shifty speaks"


def lying_annotation():
    pet: Alpha = Beta()
    pet.speak()


def cast_value():
    pet = cast(Alpha, Beta())
    pet.speak()


def honest_declarations():
    pet: Alpha = Alpha()
    pet.speak()
    other = cast(Beta, Beta())
    other.walk()


def metaclass_call():
    Tricked().speak()


def new_returns_other():
    Swapper().speak()


def class_assigned():
    shifty = Shifty()
    shifty.__class__ = Alpha
    shifty.speak()


def copied():
    pet = copy.copy(Beta.objects.create())
    pet.speak()


def type_called():
    pet = Beta.objects.create()
    type(pet).objects.first().speak()
    pet.__class__.objects.first().speak()


def exception_handled():
    try:
        raise ValueError(Beta.objects.create())
    except ValueError as error:
        error.args[0].speak()


def reduced():
    pet = functools.reduce(lambda left, right: right, [Alpha.objects.create(), Beta.objects.create()])
    pet.speak()


def maximum():
    pet = max([Alpha.objects.create(), Beta.objects.create()], key=lambda item: item.pk)
    pet.speak()
    pet = next(iter([Beta.objects.create(), Alpha.objects.create()]))
    pet.walk()


def either():
    pet = Alpha.objects.filter(pk=0).first() or Beta.objects.create()
    pet.speak()


def generator():
    def pets():
        yield Alpha.objects.create()
        yield Beta.objects.create()

    source = pets()
    next(source)
    next(source).speak()
    for pet in pets():
        pet.walk()


def attribute_assigned():
    holder = Shifty()
    holder.pet = Alpha.objects.create()
    holder.pet = Beta.objects.create()
    holder.pet.speak()


def setattr_assigned():
    holder = Shifty()
    holder.pet = Alpha.objects.create()
    setattr(holder, "pet", Beta.objects.create())
    holder.pet.speak()


def reverse_pair():
    pair = (Alpha.objects.create(), Beta.objects.create())
    pair[0].speak()
    pair[1].walk()
    pair = pair[::-1]
    pair[0].speak()


def run():
    lying_annotation()
    honest_declarations()
    cast_value()
    metaclass_call()
    new_returns_other()
    class_assigned()
    copied()
    type_called()
    exception_handled()
    reduced()
    maximum()
    either()
    generator()
    attribute_assigned()
    setattr_assigned()
    reverse_pair()
