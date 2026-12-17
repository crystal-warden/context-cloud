"""Shapes a first reading of partial unions let through, found by a review. Each function without `control` in its
name makes a call that was certain on one class while a run reaches another class's method of the same name."""
import contextlib
import io
import os

import animals


def load_class():
    """The class an environment variable names, `Beta` unless it says otherwise, which no reader of the text can follow."""
    return getattr(animals, os.environ.get("CASE_CLASS", "Beta"))


def build(_kind):
    return load_class()()


def build_class(_kind):
    return load_class()


class Sink:
    """A class of the case that some outside class (`io.StringIO`) shares a method name with, and no other class of the
    case binds `write`."""

    def write(self, text):
        return "Sink"


def same_call_rebound_between(flag):
    maker = animals.Alpha
    pet = maker()
    if flag:
        maker = build_class("Beta")
        pet = maker()
    return pet.speak()


def control_same_call_name_bound_once(flag):
    pet = animals.Alpha()
    if flag:
        pet = animals.Alpha()
    return pet.speak()


def whole_value_beside_a_tuple_position(flag):
    first, _second = pair(flag)
    return first.speak()


def unknown_pair():
    return build("Beta"), 1


def pair(flag):
    if not flag:
        return animals.Alpha(), 1
    return unknown_pair()


def control_tuple_positions_of_one_class(flag):
    first, _second = same_pair(flag)
    return first.speak()


def same_pair(flag):
    if flag:
        return animals.Alpha(), 1
    return animals.Alpha(), 2


def outside_class_beside_a_repository_class(out=None):
    if out is None:
        out = Sink()
    return out.write("x")


def outside_class_through_a_return(flag):
    return outside_or_sink(flag).write("x")


def load_stream():
    return getattr(io, os.environ.get("CASE_STREAM", "StringIO"))()


def outside_or_sink(flag):
    if flag:
        return Sink()
    return load_stream()


class Factory:
    @classmethod
    def klass(cls, flag):
        if flag:
            return animals.Alpha()
        return build("Beta")

    @classmethod
    def through_cls(cls, flag):
        return cls.klass(flag).speak()

    def through_self(self, flag):
        return self.klass(flag).speak()


def classmethod_through_the_class(flag):
    pet = Factory.klass(flag)
    return pet.speak()


pick_by_lambda = lambda flag: animals.Alpha() if flag else build("Beta")


def lambda_return(flag):
    return pick_by_lambda(flag).speak()


other_pet = animals.Beta()


def nonlocal_through_an_import():
    pet = animals.Alpha()

    def swap():
        nonlocal pet
        from holes import other_pet as pet

    swap()
    return pet.speak()


def nonlocal_through_a_class_body():
    pet = animals.Alpha()

    class Swap:
        nonlocal pet
        pet = build("Beta")

    return pet.speak()


def nonlocal_through_a_def():
    pet = animals.Alpha()

    def swap():
        nonlocal pet

        class pet:
            speak = staticmethod(lambda: "class")

    swap()
    return pet.speak()


def generated(flag):
    yield animals.Alpha()
    yield build("Beta")


def from_a_generator():
    last = None
    for pet in generated(True):
        last = pet.speak()
    return last


@contextlib.contextmanager
def holding(flag):
    if flag:
        yield animals.Alpha()
    else:
        yield build("Beta")


def from_a_context_manager(flag):
    with holding(flag) as pet:
        return pet.speak()


class Chooser:
    def speak(self, flag):
        if flag:
            return str("Chooser")
        return repr("Chooser")


def control_method_that_itself_returns_several_values(flag, chooser: Chooser):
    """The method called returns more than one value, but the receiver is a declared object of its class."""
    return chooser.speak(flag)
