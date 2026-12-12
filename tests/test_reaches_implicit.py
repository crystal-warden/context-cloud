# SPDX-License-Identifier: Apache-2.0
"""What code may run without a call that names it (contextcloud/implicit.py), in both directions of `reaches`. The
repositories are the zone reach table review's. Each reverse case is one whose edit of a helper changes what protected
code returns when run, and each forward case one whose function makes protected code run, so none may read `no`."""
import sqlite3

import pytest

from contextcloud import cli, implicit
from test_reaches_widened import _index, _reaches, home_module  # noqa: F401  (the fixture is used by name)

RAUTH = '''
def by_iter(stream):
    return [x for x in stream]


def by_star(cfg):
    return {**cfg}


def by_encode(enc):
    return enc.encode(object())


def by_bag(bag):
    return list(bag)


def by_field(hooks, token):
    return hooks.on_ok(token)


def by_print(sink):
    print("x", file=sink)
    return sink.got


def by_match(cfg):
    match cfg:
        case {"a": x}:
            return x
    return None


class Gate:
    def verify(self, token):
        return self.step(token)

    def step(self, token):
        return 1


def by_typed(gate: Gate, token):
    return gate.step(token)
'''
RMODELS = '''import json
from collections import namedtuple
from app.auth import Gate


def gen_help():
    return 1


def produce():
    yield gen_help()


def keys_help():
    return ["a"]


class Cfg:
    def keys(self):
        return keys_help()

    def get(self, key, default=None):
        return get_help()

    def __getitem__(self, key):
        return 1


def get_help():
    return 1


def enc_help(o):
    return "x"


class Enc(json.JSONEncoder):
    def default(self, o):
        return enc_help(o)


def each_help():
    return [1]


class Bag:
    def each(self):
        return iter(each_help())

    __iter__ = each


Hooks = namedtuple("Hooks", "on_ok")


def accept(token):
    return "accepted"


HOOKS = Hooks(accept)


def write_help(text):
    return text


class Sink:
    def __init__(self):
        self.got = []

    def write(self, text):
        self.got.append(write_help(text))


class Soft(Gate):
    def other(self):
        return 0
'''
REVERSE = {"app/__init__.py": "", "app/auth.py": RAUTH, "app/models.py": RMODELS}


@pytest.fixture(scope="module")
def reverse(tmp_path_factory, home_module):
    return _index(tmp_path_factory.mktemp("reverse"), REVERSE)


@pytest.mark.parametrize("protected,function,flags", [
    ("app.auth.by_iter", "app.models.gen_help", ()),       # the generator produce() runs on iteration
    ("app.auth.by_star", "app.models.keys_help", ()),      # {**cfg} runs Cfg.keys
    ("app.auth.by_match", "app.models.get_help", ()),      # a mapping pattern runs Cfg.get
    ("app.auth.by_encode", "app.models.enc_help", ()),     # JSONEncoder.encode runs the override Enc.default
    ("app.auth.by_bag", "app.models.each_help", ()),       # list(bag) runs Bag.each, bound as __iter__ = each
    ("app.auth.by_field", "app.models.accept", ()),        # a named tuple field no store names
    ("app.auth.by_print", "app.models.write_help", ()),    # print(file=sink) runs Sink.write
    ("app.auth.Gate.verify", "app.models.Soft.step", ("--added",)),
    ("app.auth.by_typed", "app.models.Soft.step", ("--added",)),
], ids=["generator", "keys", "get", "outside based", "bound special", "field", "print", "added override self",
        "added override typed"])
def test_a_helper_protected_code_runs_without_naming_it_never_reads_no(reverse, protected, function, flags):
    _, index = reverse
    out = _reaches(index, function, protected, "--reverse", *flags)
    assert out["certainty"] in ("certain", "unknown"), (out["reason"], out["path"])


FORWARD = {
    "app/__init__.py": "",
    "app/auth.py": 'def verify(token):\n    return token == "secret"\n',
    "app/models.py": "from app.auth import verify\n\n\nclass Job:\n    def __init__(self, n):\n        self.n = n\n\n"
                     "    def __lt__(self, other):\n        return verify(str(self.n)) and self.n < other.n\n",
    "app/work.py": "def order(a, b):\n    return a < b\n\n\ndef sorts(x):\n    return sorted(x)\n\n\n"
                   "def shows(x):\n    return f\"{x}\"\n",
    "app/boot.py": "import importlib\n\n\ndef load(name):\n    return importlib.import_module(name)\n\n\n"
                   "def fixed():\n    return importlib.import_module('json')\n",
}


@pytest.fixture(scope="module")
def forward(tmp_path_factory, home_module):
    return _index(tmp_path_factory.mktemp("forward"), FORWARD)


@pytest.mark.parametrize("function", ["app.work.order", "app.work.sorts", "app.work.shows"])
def test_a_forward_no_holds_every_implicitly_run_function(forward, function):
    """order(a, b) compares, which may run Job.__lt__, which calls protected verify (the negative certificate probe)."""
    _, index = forward
    out = _reaches(index, function, "app.auth.verify")
    assert out["certainty"] == "unknown" and out["reason"] == "special_method"


def test_outside_code_that_is_not_pure_counts_whatever_it_is_handed(forward):
    """`importlib.import_module('json')` is handed only a constant, and still counts: outside code that is not pure may
    look a function up by a name in the text it is handed (`timeit`, `operator.methodcaller`)."""
    _, index = forward
    out = _reaches(index, "app.boot.load", "app.models.Job.__init__")
    assert out["certainty"] == "unknown"
    db = sqlite3.connect(index)
    sources = implicit.Sources(cli._meta(db, "cli:repo") or cli._meta(db, "root"))
    found = implicit.outside_calls(db, ["app.boot.load", "app.boot.fixed"], sources)
    assert sorted(c["caller"] for c in found) == ["app.boot.fixed", "app.boot.load"]


def test_the_implicitly_run_set_holds_each_kind(reverse):
    _, index = reverse
    db = sqlite3.connect(index)
    run = cli._implicitly_run(db)
    for name in ("app.models.produce", "app.models.Cfg.keys", "app.models.Cfg.get", "app.models.Enc.default",
                 "app.models.Bag.each", "app.models.Sink.write", "app.models.Sink.__init__"):
        assert name in run, name
    assert "app.models.gen_help" not in run and "app.models.Soft.other" not in run


@pytest.mark.parametrize("target,pure", [
    ("builtins.len", True), ("builtins.str.join", True), ("os.path.join", True), ("json.dumps", True),
    ("builtins.getattr", False), ("importlib.import_module", False), ("timeit.timeit", False),
    ("pickle.loads", False), ("logging.info", False), (None, False),
])
def test_outside_code_is_pure_only_when_listed(target, pure):
    assert implicit.pure(target) is pure
