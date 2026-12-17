"""Jedi's isinstance narrowing, which is not sound outside the true branch of a test.

The functions that make a call on a parameter after an `isinstance` test are answered as `Alpha.speak` when narrowing is
on, and a run reaches `Beta.speak`. With it off the parameter has no type and the call is unknown. A parameter that is
annotated keeps its type, and stays certain.
"""
import animals


def else_branch(obj):
    if isinstance(obj, animals.Alpha):
        return "alpha"
    else:
        pet = obj
        return pet.speak()


def elif_then_else(obj):
    if isinstance(obj, animals.Gamma):
        return "gamma"
    elif isinstance(obj, animals.Alpha):
        return "alpha"
    else:
        pet = obj
        return pet.speak()


def loop_in_the_else_branch(obj, items):
    if isinstance(obj, animals.Alpha):
        return "alpha"
    else:
        for _ in items:
            pet = obj
            return pet.speak()


def display_in_the_else_branch(obj):
    if isinstance(obj, animals.Alpha):
        return "alpha"
    else:
        for item in [obj]:
            return item.speak()


def assert_in_another_branch(obj, strict):
    if strict:
        assert isinstance(obj, animals.Alpha)
        return "alpha"
    pet = obj
    return pet.speak()


def true_branch(obj):
    if isinstance(obj, animals.Alpha):
        pet = obj
        return pet.speak()
    return "other"


def control_annotated_parameter(obj: animals.Alpha):
    if isinstance(obj, animals.Alpha):
        return obj.speak()
    return "other"
