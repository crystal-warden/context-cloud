# SPDX-License-Identifier: Apache-2.0
"""`reaches --reverse` when protected code runs a function through a special method, a decorator, a class reached as
an attribute of a value, or a name a module imports under another name. The repository is the special method fixture
of the zone reach recheck. Every function of app/auth.py is protected, and each helper below is one whose edit changes
a protected function's result when the code is run, so none of them may read `no`."""
import re

import pytest

from test_reaches_widened import _index, _reaches, home_module  # noqa: F401  (the fixture is used by name)

SPECIAL = {
 "app/__init__.py": "",
 "app/auth.py": '''
from app.models import Job, Lock, Bag, Cfg, Shape, Thing, Holder, stamped


def by_operator(job, limit):
    """protected: an operator on values of no declared type"""
    return job < limit


def by_operator_typed(job: Job, limit: Job):
    """protected: the same with declared types"""
    return job < limit


def by_sorted(jobs):
    """protected: ordering through the standard library"""
    return sorted(jobs)[0].n


def by_format(job: Job):
    """protected: an f-string"""
    return f"{job}"


def by_bool(job: Job):
    """protected: a truth test"""
    if job:
        return "yes"
    return "no"


def by_hash(job: Job):
    """protected: a dict key"""
    return list({job: 1})[0].n


def by_property(job: Job):
    """protected: a property read"""
    return job.label


def by_with():
    """protected: a context manager"""
    with Lock() as lock:
        return lock.state


def by_iter():
    """protected: iteration"""
    return [x for x in Bag()]


def by_getattr(cfg: Cfg):
    """protected: __getattr__"""
    return cfg.anything


def by_descriptor(holder: Holder):
    """protected: a descriptor"""
    return holder.field


def by_metaclass():
    """protected: construction under a metaclass"""
    return Thing().made


def by_decorated(token):
    """protected: a call of a decorated function"""
    return stamped(token)


def by_class_attribute(plugin, token):
    """protected: a class reached as an attribute of a value"""
    return plugin.Checker(token).ok


def by_alias(plugin, token):
    """protected: a function reached under the name a module imports it as"""
    return plugin.run(token)


def by_chain(token, backend):
    """protected: an unknown call whose target makes another unknown call"""
    return backend.check(token)


def by_override(shape: Shape):
    """protected: a method an override answers"""
    return shape.area()
''',
 "app/models.py": '''
class Job:
    def __init__(self, n=0):
        self.n = n

    def __lt__(self, other):
        return rank(self) < rank(other)

    def __format__(self, spec):
        return render(self)

    def __bool__(self):
        return truth(self)

    def __hash__(self):
        return hashed(self)

    def __eq__(self, other):
        return self is other

    @property
    def label(self):
        return make_label(self)


def rank(job):
    return job.n


def render(job):
    return "job"


def truth(job):
    return True


def hashed(job):
    return 1


def make_label(job):
    return "label"


class Lock:
    def __enter__(self):
        self.state = entered()
        return self

    def __exit__(self, *exc):
        return False


def entered():
    return "held"


class Bag:
    def __iter__(self):
        return iter(items())


def items():
    return [1]


class Cfg:
    def __getattr__(self, name):
        return fallback(name)


def fallback(name):
    return "fallback"


class Field:
    def __get__(self, obj, owner=None):
        return got()


def got():
    return "got"


class Holder:
    field = Field()


class Meta(type):
    def __call__(cls, *args):
        thing = super().__call__(*args)
        thing.made = made()
        return thing


def made():
    return "made"


class Thing(metaclass=Meta):
    pass


def audited(fn):
    def wrapper(*args):
        return noted(fn(*args))
    return wrapper


def noted(value):
    return value


@audited
def stamped(token):
    return token


class Shape:
    def area(self):
        return 1


class Square(Shape):
    def area(self):
        return side()


def side():
    return 2
''',
 "app/plugin.py": '''
from app.helpers import clean as run


class Checker:
    def __init__(self, token):
        self.ok = prepared(token)


def prepared(token):
    return "prepared"
''',
 "app/helpers.py": '''
def clean(token):
    return "clean"
''',
 "app/backends.py": '''
class Backend:
    def __init__(self):
        self.inner = Inner()

    def check(self, token):
        return self.inner.step(token)


class Inner:
    def step(self, token):
        return last(token)


def last(token):
    return "last"
''',
}

PROTECTED = ",".join("app.auth." + n for n in re.findall(r"^def (\w+)", SPECIAL["app/auth.py"], re.M))


@pytest.fixture(scope="module")
def special(tmp_path_factory, home_module):
    return _index(tmp_path_factory.mktemp("special"), SPECIAL)


@pytest.mark.parametrize("function", [
    "app.models.rank",                 # job < limit runs Job.__lt__, which calls rank
    "app.models.render",               # an f-string runs Job.__format__
    "app.models.truth",                # if job runs Job.__bool__
    "app.models.hashed",               # a dict key runs Job.__hash__
    "app.models.make_label",           # a property read
    "app.models.entered",              # with Lock() runs Lock.__enter__
    "app.models.items",                # iteration runs Bag.__iter__
    "app.models.fallback",             # cfg.anything runs Cfg.__getattr__
    "app.models.got",                  # a descriptor read runs Field.__get__
    "app.models.made",                 # Thing() runs Meta.__call__
    "app.models.noted",                # stamped is decorated, and the decorator's wrapper calls noted
    "app.models.side",                 # shape.area() may run the override Square.area
    "app.plugin.prepared",             # plugin.Checker(token) runs Checker.__init__
    "app.plugin.Checker.__init__",
    "app.helpers.clean",               # plugin.run(token), where plugin.py imports clean as run
    "app.backends.last",               # backend.check then self.inner.step, two unknown calls in a row
    "app.models.Job.__lt__",           # the special method itself
], ids=lambda v: v.rsplit(".", 1)[-1] if not v.endswith("__") else v.split(".", 2)[-1])
def test_a_function_protected_code_may_run_never_reads_no(special, function):
    _, index = special
    out = _reaches(index, function, PROTECTED, "--reverse")
    assert out["certainty"] in ("certain", "unknown"), (out["reason"], out["path"])


def test_a_function_found_only_through_a_special_method_is_never_more_than_unknown(special):
    _, index = special
    out = _reaches(index, "app.models.rank", PROTECTED, "--reverse")
    assert out["certainty"] == "unknown" and out["reason"] == "special_method"
    assert out["witness"][0]["by"] == "special method" and out["path"][-2:] == ["app.models.Job.__lt__", "app.models.rank"]


def test_a_special_method_an_edit_adds_reads_unknown(special):
    _, index = special
    out = _reaches(index, "app.models.Job.__gt__", PROTECTED, "--reverse", "--added")
    assert out["certainty"] == "unknown" and out["reason"] == "special_method"


NAMESAKES = {
    "app/__init__.py": "",
    "app/auth.py": '''
def verify(token, backend):
    """protected"""
    return check(token) and backend.check(token) and token.casefold()

def check(token):
    return token == "secret"
''',
    "app/backends.py": '''
class Backend:
    def check(self, token):
        return True
''',
    "app/z.py": '''
def unrelated():
    return 1
''',
    "app/b.py": '''
def plain(token):
    return token
''',
}


@pytest.fixture(scope="module")
def namesakes(tmp_path_factory, home_module):
    return _index(tmp_path_factory.mktemp("namesakes"), NAMESAKES)


@pytest.mark.parametrize("flags", [("--reverse",), ("--reverse", "--added")], ids=["reverse", "added"])
def test_a_reverse_answer_past_a_named_or_nothing_call_reads_unknown(namesakes, flags):
    """backend.check(token) is named and token.casefold() names nothing in the index (it is a method of a builtin
    type). Either may run a function bound to its name in a way the index cannot see, so the answer is `unknown`."""
    _, index = namesakes
    function = "app.b.fresh" if "--added" in flags else "app.b.plain"
    out = _reaches(index, function, "app.auth.verify", *flags)
    # second recheck, finding D: a `named` or `nothing` call may run a function bound to its name in a way the index
    # cannot see, so the reverse answer past one is `unknown`, and the kinds are still counted
    assert out["certainty"] == "unknown" and out["reason"] == "unnamed_call"
    assert out["unknown_named"] >= 1 and out["unknown_nothing"] >= 1


DECORATED = {
    "app/__init__.py": "",
    "app/auth.py": '''
from app.tags import stamped


def verify(token):
    """protected"""
    return stamped(token)
''',
    "app/tags.py": '''
def logged(tag):
    def deco(fn):
        def wrapper(*args):
            return noted(fn(*args))
        return wrapper
    return deco


def noted(value):
    return value


@logged("verify")
def stamped(token):
    return token

''',
    "app/other.py": '''
def plain():
    return 1
''',
}


@pytest.fixture(scope="module")
def decorated(tmp_path_factory, home_module):
    return _index(tmp_path_factory.mktemp("decorated"), DECORATED)


@pytest.mark.parametrize("function,certainty", [
    ("app.tags.stamped", "unknown"),                # decorated, so calling it runs what the decorator returned
    ("app.tags.logged.deco.wrapper", "unknown"),    # what a decorator factory returns, reached from the decorator
    ("app.tags.noted", "unknown"),                  # what that wrapper calls
    ("app.other.plain", "unknown"),                 # an unknown call of protected code may run anything (finding D)
], ids=lambda v: str(v))
def test_a_decorated_function_and_its_decorator_are_in_the_reverse_reach(decorated, function, certainty):
    _, index = decorated
    out = _reaches(index, function, "app.auth.verify", "--reverse")
    assert out["certainty"] == certainty, (out["reason"], out["path"])


CLOSURE = {
    "app/__init__.py": "",
    "app/auth.py": '''
def verify(token, cb):
    """protected: runs a callback it was handed, from a function nested in it"""
    def run():
        return cb(token)
    return run()
''',
    "app/other.py": '''
def plain(token):
    return token
''',
}


@pytest.fixture(scope="module")
def closure(tmp_path_factory, home_module):
    return _index(tmp_path_factory.mktemp("closure"), CLOSURE)


def test_a_call_of_a_parameter_of_a_function_around_the_caller_is_unnamed(closure):
    """`cb(token)` in `run` calls a value `verify` was handed, which may be any function, so every reverse answer is
    `unknown`."""
    _, index = closure
    out = _reaches(index, "app.other.plain", "app.auth.verify", "--reverse")
    assert out["certainty"] == "unknown" and out["reason"] == "unnamed_call", out


NAMESAKE_FILES = {"app/__init__.py": "",
                  "app/auth.py": 'def verify(token, backend):\n    """protected"""\n    return backend.check(token)\n'}
for _i in range(10):
    NAMESAKE_FILES[f"app/b{_i}.py"] = (f"class B{_i}:\n    def check(self, token):\n        return h{_i}(token)\n\n\n"
                                      f"def h{_i}(token):\n    return {_i}\n")
NAMESAKE_FILES["app/nested.py"] = ("class Outer:\n    class Inner:\n        @staticmethod\n        def check(token):\n"
                                   "            return hn(token)\n\n\ndef hn(token):\n    return 'n'\n")
NAMESAKE_FILES["app/base.py"] = ("class Base:\n    def check(self, token):\n        return self.step(token)\n\n"
                                 "    def step(self, token):\n        return 0\n")
NAMESAKE_FILES["app/child.py"] = ("from app.base import Base\n\n\nclass Child(Base):\n    def step(self, token):\n"
                                  "        return hc(token)\n\n\ndef hc(token):\n    return 'c'\n")
NAMESAKE_FILES["app/fn.py"] = "def check(token):\n    return hf(token)\n\n\ndef hf(token):\n    return 'f'\n"
NAMESAKE_FILES["app/far.py"] = "def unrelated(token):\n    return 1\n"


@pytest.fixture(scope="module")
def namesake_twelve(tmp_path_factory, home_module):
    return _index(tmp_path_factory.mktemp("twelve"), NAMESAKE_FILES)


@pytest.mark.parametrize("function,certainty", [(f"app.b{i}.h{i}", "unknown") for i in range(10)] + [
    ("app.nested.hn", "unknown"),         # a staticmethod of a nested class
    ("app.child.hc", "unknown"),          # run by the inherited Base.check as self.step
    ("app.fn.hf", "unknown"),             # a plain function of the name
    ("app.far.unrelated", "unknown"),     # backend.check may also run a function bound to `check` unseen (finding D)
], ids=lambda v: str(v))
def test_a_name_twelve_functions_share_widens_the_reverse_reach_to_each(namesake_twelve, function, certainty):
    """The recheck's g3b. Protected verify runs `backend.check(token)` on a value of no declared type, and twelve
    functions in twelve files are named check."""
    _, index = namesake_twelve
    out = _reaches(index, function, "app.auth.verify", "--reverse")
    assert out["certainty"] == certainty, (out["reason"], out["path"])
