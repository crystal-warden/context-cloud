# SPDX-License-Identifier: Apache-2.0
"""`reaches --reverse` widened at every unknown call, `reaches --reverse --added`, a function handed on as a value, and
the files a `no` rests on. The three small repositories are the fixtures of the zone reach review (f1, f2 and f6), in
which protected code runs a function it never names; each edit the review found read `none` now reads `certain` or
`unknown` here, by the rule named in each case."""
import io
import json
from contextlib import redirect_stdout
from pathlib import Path

import pytest

from contextcloud import cli

CALLBACKS = {
    "app/__init__.py": "",
    "app/auth.py": '''
HOOKS = {}
LISTENERS = []

def register(name, handler):
    HOOKS[name] = handler

def verify(token, check):
    """protected: calls a function passed as a value, one stored in a dict, and every listener"""
    ok = check(token)
    extra = HOOKS["post"](token)
    for listener in LISTENERS:
        listener(token)
    return ok and extra
''',
    "app/plug.py": '''
import functools
from app import auth
from app.auth import verify as v2
from .auth import register

def is_valid(token):
    return len(token) > 3

def post_hook(token):
    return True

def on_verify(token):
    return None

def base_fn(a, token):
    return a

def by_name(token):
    return True

class Shape:
    def area(self):
        return 1

class Square(Shape):
    def area(self):
        return 2

class Runner:
    def __call__(self, token):
        return True

def setup():
    auth.register("post", post_hook)
    auth.LISTENERS.append(on_verify)
    auth.LISTENERS.append(functools.partial(base_fn, 1))
    auth.LISTENERS.append(getattr(__import__("app.plug").plug, "by_" + "name"))
    auth.LISTENERS.append(Runner())
    return auth.verify("tok", is_valid)

def neutral():
    return 1
''',
    "app/shapes.py": '''
from app.plug import Shape
def total(shape: Shape):
    """protected: calls a method an override answers"""
    return shape.area()
''',
}

GATE = {
    "app/__init__.py": "",
    "app/auth.py": '''
import importlib
from app.table import HANDLERS

class Gate:
    def __init__(self, cb):
        self.cb = cb
        self.steps = []

    def add(self, step):
        self.steps.append(step)

    def verify(self, token, backend, kind, plugin_name):
        """protected"""
        a = backend.check(token)                 # a method on a value of no declared type
        b = self.cb(token)                       # a function kept on the instance
        c = HANDLERS[kind](token)                # a module table in another file
        d = sorted([token], key=self.rank)       # handed to the standard library
        mod = importlib.import_module("app.plugins." + plugin_name)
        e = mod.run(token)                       # a module loaded by a computed name
        for step in self.steps:
            step(token)
        return a and b and c and d and e

    def rank(self, token):
        return order(token)

def order(token):
    return len(token)
''',
    "app/table.py": '''
def handle_a(token):
    return tidy(token)

def tidy(token):
    return token.strip()

HANDLERS = {"a": handle_a}
''',
    "app/backends.py": '''
class Backend:
    def check(self, token):
        return normalize(token) == "ok"

def normalize(token):
    return token.lower()

def kept(token):
    return clean(token)

def clean(token):
    return bool(token)

def step_one(token):
    return deep(token)

def deep(token):
    return token
''',
    "app/plugins/__init__.py": "",
    "app/plugins/ldap.py": '''
def run(token):
    return lookup(token)

def lookup(token):
    return True
''',
    "app/main.py": '''
from app.auth import Gate
from app import backends

def main():
    gate = Gate(backends.kept)
    gate.add(backends.step_one)
    return gate.verify("tok", backends.Backend(), "a", "ldap")
''',
}

BACKENDS = {
    "app/__init__.py": "",
    "app/settings.py": '''
STRICT = True
''',
    "app/auth.py": '''
from app import settings

def verify(token, backend):
    """protected"""
    if not settings.STRICT:
        return True
    return check(token) and backend.check(token)

def check(token):
    return token == "secret"
''',
    "app/backends.py": '''
class Backend:
    def check(self, token):
        return clean(token) == "secret"

def clean(token):
    return token
''',
    "app/deco.py": '''
from app import auth

def audited(fn):
    def wrapper(*args):
        auth.verify(args[0], None)
        return fn(*args)
    return wrapper

@audited
def stamped(token):
    return token
''',
    "app/work.py": '''
import sys
from app import auth, settings
from app.deco import stamped

def plain(token):
    return token

def feeds(token):
    return token

def caller(token, backend):
    return auth.verify(feeds(token), backend)
''',
}


def _index(tmp_path, files):
    root = tmp_path / "repo"
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    index = tmp_path / "index" / "index.sqlite"
    with redirect_stdout(io.StringIO()):
        assert cli.main(["index", str(root), "--index", str(index)]) == 0
    return root, index


def _reaches(index, function, protected, *flags):
    out = io.StringIO()
    with redirect_stdout(out):
        assert cli.main(["reaches", function, "--json", "--protected", protected, "--index", str(index), *flags]) == 0
    return json.loads(out.getvalue())


@pytest.fixture(scope="module")
def callbacks(tmp_path_factory, home_module):
    return _index(tmp_path_factory.mktemp("callbacks"), CALLBACKS)


@pytest.fixture(scope="module")
def gate(tmp_path_factory, home_module):
    return _index(tmp_path_factory.mktemp("gate"), GATE)


@pytest.fixture(scope="module")
def backends(tmp_path_factory, home_module):
    return _index(tmp_path_factory.mktemp("backends"), BACKENDS)


@pytest.fixture(scope="module")
def home_module(tmp_path_factory):
    patch = pytest.MonkeyPatch()
    home = tmp_path_factory.mktemp("home")
    patch.setenv("HOME", str(home))
    yield patch
    patch.undo()


@pytest.mark.parametrize("function,certainty,reason", [
    ("app.plug.is_valid", "certain", None),            # passed as a value, called through a parameter
    ("app.plug.post_hook", "certain", None),           # stored in a dict, called later
    ("app.plug.on_verify", "unknown", None),           # stored in a list, called in a loop
    ("app.plug.base_fn", "unknown", None),             # through functools.partial
    ("app.plug.by_name", "unknown", "unnamed_call"),   # put in the list by getattr with a computed name
    ("app.plug.Square.area", "unknown", None),         # an override reached through the base
    ("app.plug.Runner.__call__", "unknown", "special_method"),   # the walk goes on from every special method
    ("app.plug.neutral", "unknown", "unnamed_call"),   # the loop's call has no name: every reverse answer is unknown
], ids=lambda v: str(v))
def test_reverse_reach_of_the_callback_fixture(callbacks, function, certainty, reason):
    _, index = callbacks
    out = _reaches(index, function, "app.auth.verify,app.shapes.total", "--reverse")
    assert out["certainty"] == certainty, (out["reason"], out["path"], out.get("unknown_unnamed"), out.get("unnamed_at"))
    if reason:
        assert out["reason"] == reason
    assert out["unknown_unnamed"] >= 1


@pytest.mark.parametrize("function,certainty", [
    ("app.backends.Backend.check", "unknown"),         # a method on an untyped value: the unknown call's own name
    ("app.backends.normalize", "unknown"),             # what that method calls: the walk goes on from it
    ("app.backends.kept", "certain"),                  # kept on the instance, called as self.cb
    ("app.backends.clean", "certain"),
    ("app.backends.step_one", "certain"),              # appended through Gate.add
    ("app.backends.deep", "certain"),
    ("app.table.handle_a", "certain"),                 # a module table in another file
    ("app.table.tidy", "certain"),
    ("app.plugins.ldap.run", "unknown"),               # a module loaded by a computed name
    ("app.plugins.ldap.lookup", "unknown"),            # what that module's run calls
    ("app.auth.order", "unknown"),                     # called by Gate.rank, which verify hands to sorted as key
], ids=lambda v: str(v))
def test_reverse_reach_of_the_gate_fixture(gate, function, certainty):
    _, index = gate
    out = _reaches(index, function, "app.auth.Gate.verify", "--reverse")
    assert out["certainty"] == certainty, (out["reason"], out["path"], out.get("unknown_unnamed"), out.get("unnamed_at"))
    if function == "app.auth.order":
        # Gate.rank is handed to sorted as a value, so it is implicitly run too, and that rule is reported first
        assert out["reason"] in ("function_value", "special_method")


def test_reverse_reach_goes_on_from_a_method_an_unknown_call_names(backends):
    """clean is called by Backend.check, which protected verify runs as backend.check(token) on an untyped value."""
    _, index = backends
    out = _reaches(index, "app.backends.clean", "app.auth.verify", "--reverse")
    assert out["certainty"] == "unknown"
    assert out["path"] == ["app.auth.verify", "app.backends.Backend.check", "app.backends.clean"]
    assert out["unknown_named"] >= 1 and out["unknown_unnamed"] == 0
    # an unrelated function: the unknown call `backend.check` may also run a function bound to `check` in a way the
    # index cannot see, so the reverse answer is `unknown` (second recheck, finding D)
    plain = _reaches(index, "app.work.plain", "app.auth.verify", "--reverse")
    assert plain["certainty"] == "unknown" and plain["reason"] == "unnamed_call"
    assert "check" in plain["unknown_call_names"]


def test_a_function_an_edit_adds_is_asked_by_its_name(backends):
    _, index = backends
    added = _reaches(index, "app.work.Other.check", "app.auth.verify", "--reverse", "--added")
    assert added["certainty"] == "unknown" and added["added"] is True       # backend.check(token) may run it
    other = _reaches(index, "app.work.fresh", "app.auth.verify", "--reverse", "--added")
    assert other["certainty"] == "unknown" and other["reason"] == "unnamed_call"     # backend.check may run anything
    out = io.StringIO()
    with redirect_stdout(out):
        assert cli.main(["reaches", "app.work.fresh", "--added", "--protected", "app.auth.verify", "--index",
                         str(index)]) == 2


def test_a_no_names_the_files_it_rests_on_with_their_indexed_sha(backends, tmp_path):
    import hashlib
    root, index = backends
    # Every forward answer of this fixture is now `unknown`: the decorated `stamped` is implicitly run and reaches
    # verify, whose `backend.check(token)` may run every `check` by name (the name lookup rule). A fixture of
    # its own holds a `no`, with a module its reach imports.
    small, small_index = _index(tmp_path, {"app/__init__.py": "", "app/lock.py": "def unlock(t):\n    return t\n",
                                           "app/boot.py": "VALUE = 1\n",
                                           "app/work.py": "def feeds(t):\n    from app import boot\n    return t\n"})
    out = _reaches(small_index, "app.work.feeds", "app.lock.unlock")
    assert out["certainty"] == "no"
    assert {"app/work.py", "app/boot.py"} <= {item["file"] for item in out["files"]}
    for item in out["files"]:
        assert item["sha256"] == hashlib.sha256((small / item["file"]).read_bytes()).hexdigest()
    reverse = _reaches(index, "app.work.feeds", "app.auth.verify", "--reverse")
    assert reverse["certainty"] == "unknown" and "files" not in reverse      # backend.check may run anything
    assert "files" not in _reaches(index, "app.work.caller", "app.auth.verify")      # only a `no` carries them


def test_a_reverse_reach_that_hands_a_value_to_outside_code_reads_unknown(gate):
    """Gate.verify hands a computed text to importlib.import_module, outside code that may run anything."""
    _, index = gate
    out = _reaches(index, "app.main.main", "app.auth.Gate.verify", "--reverse")
    assert out["certainty"] == "unknown" and out["reason"] == "outside_call" and out["outside_calls_in_reach"] >= 1
    assert out["value_calls_in_reach"] > 0


def test_a_no_rests_on_every_indexed_file(gate):
    """Since rules version 7 every `no` rests on every indexed file, as one whose reach holds a call resolved by value
    flow always did."""
    import sqlite3
    _, index = gate
    db = sqlite3.connect(index)
    every = {f for (f,) in db.execute("SELECT file FROM files WHERE tier = 'saved'")}
    assert {f["file"] for f in cli._rests_on(db)} == every


def test_a_function_handed_on_as_a_value_is_in_the_forward_reach(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    _, index = _index(tmp_path, {"app/__init__.py": "", "app/auth.py": "def verify(t):\n    return t\n",
                                 "app/use.py": "from app.auth import verify\n\n\ndef sort(xs):\n"
                                               "    return sorted(xs, key=verify)\n\n\ndef plain(xs):\n"
                                               "    return sorted(xs)\n"})
    handed = _reaches(index, "app.use.sort", "app.auth.verify")
    assert handed["certainty"] == "unknown" and handed["reason"] == "function_value"
    # verify is read as a value, so it is implicitly run and in every forward closure: a value may be bound under a
    # special name the index cannot see, and then the language runs it
    plain = _reaches(index, "app.use.plain", "app.auth.verify")
    assert plain["certainty"] == "unknown" and plain["reason"] == "special_method"
