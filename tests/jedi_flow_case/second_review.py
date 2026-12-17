"""Shapes a second review found, where a value was treated as followed because the text did not say otherwise. Each
function without `control` in its name makes a call that was certain on one class while a run reaches another class's
method of the same name. Values are followed only as far as they are shown to be a call of a class or of a function whose
values are shown the same way."""
import asyncio
import contextlib
import copy
import functools
import os

import animals
import libk


def load_class():
    """The class an environment variable names, `Beta` unless it says otherwise, which no reader of the text can follow."""
    return getattr(animals, os.environ.get("CASE_CLASS", "Beta"))


def build():
    return load_class()()


class Node:
    def step(self, flag, other=None):
        if flag:
            return Node()
        return other

    def again(self):
        return Node()

    @staticmethod
    def stat(flag, other=None):
        if flag:
            return Node()
        return other


class Rival:
    def again(self):
        return "Rival"

    def make(self, flag, other=None):
        return "Rival"

    def step(self, flag, other=None):
        return "Rival"

    def stat(self, flag, other=None):
        return "Rival"


class Zoo:
    @classmethod
    def make(cls, flag, other=None):
        if flag:
            return Zoo()
        return other


def load_rival():
    return globals()[os.environ.get("CASE_RIVAL", "Rival")]()


def chained_same_method(flag):
    return Node().step(flag, load_rival()).step(flag, None)


def chained_three_times(flag):
    return Node().step(True).step(flag, load_rival()).step(flag)


def chained_static(flag):
    return Node.stat(flag, load_rival()).stat(flag)


def chained_through_walrus(flag):
    return (made := Node().step(flag, load_rival())).step(flag)


def chained_in_parentheses(flag):
    return (Node().step(flag, load_rival())).step(flag)


def chained_classmethod(flag):
    return Zoo.make(flag, load_rival()).make(flag)


def control_chain_of_one_class():
    return Node().again().again().again()


def module_attribute_rebound_between(flag):
    pet = libk.K()
    if flag:
        libk.K = load_class()
        pet = libk.K()
    return pet.speak()


def control_module_attribute_read_twice(flag):
    pet = animals.Alpha()
    if flag:
        pet = animals.Alpha()
    return pet.speak()


def generated(other):
    yield animals.Alpha()
    yield other


def hands_on_a_generator(other):
    return generated(other)


def yields_from_another(other):
    yield from generated(other)


def pick(flag, other=None):
    if flag:
        return animals.Alpha()
    return other


def identity(value):
    return value


def each(items):
    for item in items:
        yield item


def through_a_generator_that_is_returned():
    last = None
    for pet in hands_on_a_generator(build()):
        last = pet.speak()
    return last


def through_yield_from():
    last = None
    for pet in yields_from_another(build()):
        last = pet.speak()
    return last


def through_identity(flag):
    return identity(pick(flag, build())).speak()


def through_identity_and_a_name(flag):
    pet = identity(pick(flag, build()))
    return pet.speak()


def through_each_of_a_list():
    last = None
    for pet in each([animals.Alpha(), build()]):
        last = pet.speak()
    return last


class Holder:
    def __init__(self, other):
        self.other = other

    @property
    def pets(self):
        return generated(self.other)


def through_a_property_that_returns_a_generator():
    last = None
    for pet in Holder(build()).pets:
        last = pet.speak()
    return last


def through_partial(flag):
    bound = functools.partial(pick, flag)
    return bound(build()).speak()


def through_partial_called_at_once(flag):
    return functools.partial(pick, flag, build())().speak()


def through_copy(flag):
    return copy.copy(pick(flag, build())).speak()


def through_max(flag):
    return max([pick(flag, build())], key=id).speak()


async def coroutine(flag, other):
    if flag:
        return animals.Alpha()
    return other


async def through_ensure_future_inner(flag):
    task = asyncio.ensure_future(coroutine(flag, build()))
    return (await task).speak()


def through_ensure_future(flag):
    return asyncio.run(through_ensure_future_inner(flag))


class Maker:
    def __call__(self, flag, other=None):
        if flag:
            return animals.Alpha()
        return other


def through_an_instance_call(flag):
    maker = Maker()
    return maker(flag, build()).speak()


def through_an_instance_call_at_once(flag):
    return Maker()(flag, build()).speak()


def through_an_instance_call_and_a_name(flag):
    pet = Maker()(flag, build())
    return pet.speak()


class Faker:
    def __new__(cls):
        return animals.Beta()

    def speak(self):
        return "Faker"


def through_a_name_of_a_class_with_new():
    pet = Faker()
    return pet.speak()


def control_function_that_returns_one_class(flag):
    return pick_alpha(flag).speak()


def pick_alpha(flag):
    if flag:
        return animals.Alpha()
    return animals.Alpha()


def control_single_return_of_a_class():
    return only_alpha().speak()


def only_alpha():
    return animals.Alpha()


class Parent:
    def ping(self):
        return Parent()


class Child(Parent):
    def ping(self):
        return super().ping()
