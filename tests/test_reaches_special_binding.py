# SPDX-License-Identifier: Apache-2.0
"""A special method bound to a function of another name in a way the index cannot see (implicit.py, `handed` and
`dynamic_code`).

`Derived()` runs whatever `Derived.__init__` is bound to. Each fixture binds it to `_loud`, which calls the protected
`payments.charge`, without a `def __init__` or a store the index reads. Every function read as a value anywhere is
implicitly run, so the walk holds `_loud`. Code run from a string and reflection read `unknown` (`dynamic_code`).
Each fixture runs the program and checks that the protected function did run, then asks both ways. None may read
`no`. No second engine is involved."""
import json
import subprocess
import sys

import pytest

from contextcloud import cli
from contextcloud.indexer import Indexer
from contextcloud.store import Store

PAY = "def charge(t):\n    print('CHARGE RAN')\n    return t\n"
LOUD = "from payments import charge\n\n\ndef shout(self, t=0):\n    charge(t)\n"
HEAD = "from payments import charge\n\n\ndef _loud(self, t=0):\n    charge(t)\n\n\n"
SAFE = "import shapes\n\n\ndef entry(t):\n    shapes.Derived()\n    return t + 1\n"

# name: (the rest of shapes.py after HEAD, the function that runs, the reason it may give)
FORMS = {
    "setattr_computed_name_in_a_loop": ("class Derived:\n    pass\n\n\nfor _k, _v in {'__init__': _loud}.items():\n"
                                        "    setattr(Derived, _k, _v)\n", "shapes._loud"),
    "setattr_inside_a_setup_function": ("class Derived:\n    pass\n\n\ndef setup():\n    name = '__in' + 'it__'\n"
                                        "    setattr(Derived, name, _loud)\n\n\nsetup()\n", "shapes._loud"),
    "locals_in_class_body": ("class Derived:\n    locals()['__init__'] = _loud\n", "shapes._loud"),
    "walrus_in_class_body": ("class Derived:\n    x = (__init__ := _loud)\n", "shapes._loud"),
    "import_as_in_class_body": ("class Derived:\n    from loud import shout as __init__\n", "loud.shout"),
    "type_call_with_a_dict": ("Derived = type('Derived', (), {'__init__': _loud})\n", "shapes._loud"),
    "globals_write": ("class _Base:\n    pass\n\n\nglobals()['Derived'] = type('Derived', (_Base,), {'__init__': _loud})\n",
                      "shapes._loud"),
    "class_decorator_with_a_computed_name": ("def add(cls):\n    for k in ('__init__',):\n        setattr(cls, k, _loud)\n"
                                             "    return cls\n\n\n@add\nclass Derived:\n    pass\n", "shapes._loud"),
    "metaclass_writing_the_namespace": ("class Meta(type):\n    def __new__(m, name, bases, ns):\n"
                                        "        ns['__in' + 'it__'] = _loud\n        return super().__new__(m, name, bases, ns)\n\n\n"
                                        "class Derived(metaclass=Meta):\n    pass\n", "shapes._loud"),
    "exec_in_class_body": ("class Derived:\n    exec('__init__ = _loud')\n", "shapes._loud"),
    "computed_getattr": ("import sys\n\n\nclass Derived:\n    pass\n\n\n"
                         "Derived.__init__ = getattr(sys.modules[__name__], '_lo' + 'ud')\n", "shapes._loud"),
    "module_dict_values": ("class Derived:\n    pass\n\n\nfor _v in list(globals().values()):\n"
                           "    if getattr(_v, '__name__', '') == '_loud':\n        Derived.__init__ = _v\n", "shapes._loud"),
}


def build(tmp_path, monkeypatch, files):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    root = tmp_path / "ws"
    root.mkdir()
    for rel, text in files.items():
        (root / rel).write_text(text)
    index = tmp_path / "index.sqlite"
    store = Store(index)
    Indexer(root, store, evidence=[]).index_all()
    store.db.commit()
    store.close()
    return root, index


def reaches(capsys, index, fn, protected, reverse=False):
    argv = ["reaches", fn, "--protected", protected, "--index", str(index), "--json"] + (["--reverse"] if reverse else [])
    code = cli.main(argv)
    captured = capsys.readouterr()
    assert code == 0, captured.err
    return json.loads(captured.out)


def runs_charge(root):
    return "CHARGE RAN" in subprocess.run(
        [sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, {str(root)!r}); import safe; safe.entry(1)"],
        capture_output=True, text=True).stdout


def test_the_probe_a_special_method_bound_by_a_computed_setattr(tmp_path, monkeypatch, capsys):
    """A probe found in review: both answers were `no` and the program ran the
    protected function."""
    root, index = build(tmp_path, monkeypatch, {"payments.py": PAY, "safe.py": SAFE, "shapes.py": HEAD + (
        "class Derived:\n    pass\n\n\nfor _k, _v in {'__init__': _loud}.items():\n    setattr(Derived, _k, _v)\n")})
    assert runs_charge(root)
    fwd = reaches(capsys, index, "safe.entry", "payments.charge")
    assert fwd["certainty"] == "unknown" and fwd["reason"] == "special_method"
    rev = reaches(capsys, index, "shapes._loud", "safe.entry", reverse=True)
    assert rev["certainty"] == "unknown"


@pytest.mark.parametrize("name", sorted(FORMS))
def test_binding_form_a_special_method_bound_unseen_never_reads_no(tmp_path, monkeypatch, capsys, name):
    rest, runs = FORMS[name]
    root, index = build(tmp_path, monkeypatch, {"payments.py": PAY, "loud.py": LOUD, "safe.py": SAFE,
                                                "shapes.py": HEAD + rest})
    assert runs_charge(root)
    fwd = reaches(capsys, index, "safe.entry", "payments.charge")
    assert fwd["certainty"] in ("unknown", "certain", "likely"), fwd
    rev = reaches(capsys, index, runs, "safe.entry", reverse=True)
    assert rev["certainty"] in ("unknown", "certain", "likely"), rev


def test_a_decorator_that_returns_another_function_is_walked(tmp_path, monkeypatch, capsys):
    """A decorator's return value runs in place of the function it decorates. The decorator is implicitly run, and
    the function it hands back is read as a value."""
    shapes = HEAD + "def deco(f):\n    return _loud\n\n\nclass Derived:\n    @deco\n    def __init__(self):\n        pass\n"
    root, index = build(tmp_path, monkeypatch, {"payments.py": PAY, "safe.py": SAFE, "shapes.py": shapes})
    assert runs_charge(root)
    assert reaches(capsys, index, "safe.entry", "payments.charge")["certainty"] == "unknown"
    assert reaches(capsys, index, "shapes._loud", "safe.entry", reverse=True)["certainty"] == "unknown"


@pytest.mark.parametrize("line", ["exec('x = 1')", "eval('1')", "compile('1', 'f', 'eval')", "__import__('json')",
                                  "vars()", "dir()", "globals()", "locals()", "getattr(object, 'na' + 'me', None)",
                                  "type.__dict__", "import inspect", "import importlib", "import pickle",
                                  "import operator\noperator.attrgetter('na' + 'me')"])
def test_reflection_or_code_from_a_string_anywhere_reads_unknown(tmp_path, monkeypatch, capsys, line):
    """Reflection reaches a function without its name, and code run from a string binds names the index never sees,
    so any of them anywhere in the project, here in a file nothing calls, reads `unknown`."""
    files = {"payments.py": PAY, "safe.py": "def entry(t):\n    return t + 1\n", "tools.py": line + "\n"}
    _, index = build(tmp_path, monkeypatch, files)
    fwd = reaches(capsys, index, "safe.entry", "payments.charge")
    assert fwd["certainty"] == "unknown" and fwd["reason"] == "dynamic_code", fwd
    rev = reaches(capsys, index, "safe.entry", "payments.charge", reverse=True)
    assert rev["certainty"] == "unknown" and rev["reason"] == "dynamic_code", rev


def test_the_control_with_nothing_handed_and_no_reflection_reads_no(tmp_path, monkeypatch, capsys):
    files = {"payments.py": PAY, "safe.py": "def entry(t):\n    return t + 1\n",
             "tools.py": "import re\n\n\ndef tidy(s):\n    return re.compile('x').sub('', s)\n"}
    _, index = build(tmp_path, monkeypatch, files)
    assert reaches(capsys, index, "safe.entry", "payments.charge")["certainty"] == "no"
    assert reaches(capsys, index, "safe.entry", "payments.charge", reverse=True)["certainty"] == "no"


def test_a_path_whose_edges_carry_no_certainty_word_reads_unknown_not_a_failure(tmp_path, monkeypatch, capsys):
    """The final review's reproduction (rev_conditional_rebind). The reverse path to Loud.run is `likely` while its one
    edge carries the resolution's word `heuristic`, so no edge said why the path is not certain and `reaches` raised
    StopIteration. It reads `unknown` (`uncertified_edge`), in JSON and in plain text."""
    loud = "class Loud:\n    def run(self, t):\n        fee = 3\n        return t + fee\n\n\n"
    quiet = "class Quiet:\n    def run(self, t):\n        return t\n\n\n"
    safe = "import shapes\n\n\ndef entry(t):\n    q = shapes.Quiet()\n    if t:\n        q = shapes.Loud()\n    return q.run(t)\n"
    _, index = build(tmp_path, monkeypatch, {"shapes.py": loud + quiet, "safe.py": safe})
    out = reaches(capsys, index, "shapes.Loud.run", "safe.entry", reverse=True)
    assert out["certainty"] == "unknown" and out["reason"] == "uncertified_edge"
    assert out["path"] == ["safe.entry", "shapes.Loud.run"]
    assert cli.main(["reaches", "shapes.Loud.run", "--reverse", "--protected", "safe.entry", "--index", str(index)]) == 0
    assert "unknown" in capsys.readouterr().out
