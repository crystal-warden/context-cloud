import lib
from lib import make


def joined(parts):
    return "\n".join(
        part for part in parts).encode()


def chain_after_paren():
    return make(
    ).start().build()


def chain_after_dot():
    return (make()
            .start()
            .add("x")
            .build())


def backslash():
    return make() \
        .start() \
        .build()


def module_call():
    return lib.make(
    ).build()


def name_after_backslash():
    return lib.\
        make()


def through_param(builder: lib.Builder):
    return (builder
            .build())
