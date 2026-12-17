"""A name or a return that holds several values, where Jedi types the ones it can and drops the rest.

Each function without `control` in its name makes a call that Jedi answers as `Alpha.speak` while a run reaches
`Beta.speak`. Each `control` function makes a call that is right, and stays certain.
"""
from functools import cached_property

import animals


def build(kind):
    """An object of the class named `kind`, which no reader of the text can follow."""
    return getattr(animals, kind)()


def union_with_a_value_nothing_follows(kind):
    if kind == "Alpha":
        pet = animals.Alpha()
    else:
        pet = build(kind)
    return pet.speak()


def parameter_beside_a_binding(pet=None):
    if pet is None:
        pet = animals.Alpha()
    return pet.speak()


def nonlocal_rebinding():
    pet = animals.Alpha()

    def swap():
        nonlocal pet
        pet = animals.Beta()

    swap()
    return pet.speak()


def suppressed_binding():
    pet = animals.Beta()
    with suppress_errors():
        refuse()
        pet = animals.Alpha()
    return pet.speak()


class suppress_errors:
    """A context manager that swallows the error, so the statements after it in its body may never run."""

    def __enter__(self):
        return self

    def __exit__(self, *exception):
        return True


def refuse():
    raise ValueError("stops the with body before its next binding")


def returns_two_ways(kind):
    if kind == "Alpha":
        return animals.Alpha()
    return getattr(animals, kind)()


def call_on_a_function_with_two_returns(kind):
    return returns_two_ways(kind).speak()


class Chooser:
    def __init__(self, kind):
        self.kind = kind

    @cached_property
    def pet(self):
        if self.kind == "Alpha":
            return animals.Alpha()
        return getattr(animals, self.kind)()

    def describe(self):
        return self.pet.speak()


def control_same_class_in_both_branches(flag):
    pet = animals.Alpha()
    if flag:
        pet = animals.Alpha()
    return pet.speak()


def control_later_binding_overwrites_the_earlier(flag):
    pet = animals.Beta()
    pet = animals.Alpha()
    return pet.speak()


def control_none_beside_a_class(flag):
    pet = None
    if flag:
        pet = animals.Alpha()
    return pet.speak()


def control_binding_in_a_with_body_with_one_class():
    pet = animals.Alpha()
    with suppress_errors():
        pet = animals.Alpha()
    return pet.speak()


def control_one_binding_in_a_with_body():
    with suppress_errors():
        pet = animals.Alpha()
    return pet.speak()


def control_nested_function_only_reads():
    pet = animals.Alpha()

    def look():
        return pet

    look()
    return pet.speak()


def make_alpha(flag):
    if flag:
        return animals.Alpha()
    return animals.Alpha()


def control_function_that_returns_one_class(flag):
    return make_alpha(flag).speak()


def control_name_bound_from_a_function_that_returns_one_class(flag):
    pet = animals.Alpha()
    if flag:
        pet = make_alpha(flag)
    return pet.speak()


def maybe_alpha(flag):
    if flag:
        return animals.Alpha()
    return None


def control_function_that_returns_a_class_or_none(flag):
    return maybe_alpha(flag).speak()


class AlphaHolder:
    @cached_property
    def pet(self):
        if id(self) % 2:
            return animals.Alpha()
        return animals.Alpha()

    def describe(self):
        return self.pet.speak()
