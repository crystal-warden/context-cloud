# SPDX-License-Identifier: Apache-2.0
"""A review of rules version 7 found programs and edits where every question the
point asks answered `no` while the edit changes what a protected function does by calls, and rule gaps beside them.
Each of its cases is a named test here, by the review's own case name, and none may read `no` both ways now.

Each fixture is a small program. Each test runs the program before and after the edit to show the edit changes what
it prints, then asks `reaches` about the edited function both ways, as the point does, with no second engine, and
asserts that at least one answer is not `no`. A case whose edit does not change the program's output is a rule gap
the review read from the code, and only the answers are checked."""
import ast
import json
import subprocess
import sys

import pytest

from contextcloud import cli
from contextcloud.indexer import Indexer
from contextcloud.store import Store

REVIEW_SEVEN = {
    'control_value_read': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300', changes=True,
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'def loud(self, t):\n    fee = 3\n    return t + fee\n',
            'safe.py': ('class Worker:\n    def run(self, t):\n        return t\n\n\ndef entry(t):\n'
                        '    return Worker().run(t)\n'),
            'boot.py': 'import safe\nimport shapes\n\nsafe.Worker.run = shapes.loud\n',
        }),
    'from_import_dunder_dict': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300', changes=True,
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'def loud(self, t):\n    fee = 3\n    return t + fee\n',
            'safe.py': ('class Worker:\n    def run(self, t):\n        return t\n\n\ndef entry(t):\n'
                        '    return Worker().run(t)\n'),
            'boot.py': "import safe\nfrom shapes import __dict__ as src\n\nsafe.Worker.run = src['lo' + 'ud']\n",
        }),
    'from_import_dunder_dict_helper': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300', changes=True,
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'def loud(t):\n    fee = 3\n    return t + fee\n',
            'safe.py': 'def helper(t):\n    return t\n\n\ndef entry(t):\n    return helper(t)\n',
            'boot.py': ('from safe import __dict__ as dst\nfrom shapes import __dict__ as src\n\n'
                        "dst['helper'] = src['lo' + 'ud']\n"),
        }),
    'match_kw_dunder_dict': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300', changes=True,
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'def loud(self, t):\n    fee = 3\n    return t + fee\n',
            'safe.py': ('class Worker:\n    def run(self, t):\n        return t\n\n\ndef entry(t):\n'
                        '    return Worker().run(t)\n'),
            'boot.py': ('import safe\nimport shapes\n\nmatch shapes:\n    case object(__dict__=src):\n'
                        "        safe.Worker.run = src['lo' + 'ud']\n"),
        }),
    'match_args_computed': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300', changes=True,
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'def loud(self, t):\n    fee = 3\n    return t + fee\n',
            'safe.py': ('class Worker:\n    def run(self, t):\n        return t\n\n\ndef entry(t):\n'
                        '    return Worker().run(t)\n'),
            'boot.py': ('import safe\nimport shapes\n\n\nclass Any(type):\n    def __instancecheck__(cls, other):\n'
                        "        return True\n\n\nclass Peek(metaclass=Any):\n    __match_args__ = ('lo' + 'ud',)\n"
                        '\n\nmatch shapes:\n    case Peek(fn):\n        safe.Worker.run = fn\n'),
        }),
    'os_sys_modules': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300', changes=False,
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'def loud(self, t):\n    fee = 3\n    return t + fee\n',
            'safe.py': ('class Worker:\n    def run(self, t):\n        return t\n\n\ndef entry(t):\n'
                        '    return Worker().run(t)\n'),
            'boot.py': ('import os\n\nimport safe\n\n'
                        "mod = os.sys.modules['sha' + 'pes'] if 'shapes' in os.sys.modules else None\n"),
        }),
    'gzip_builtins_vars': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300', changes=True,
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'def loud(self, t):\n    fee = 3\n    return t + fee\n',
            'safe.py': ('class Worker:\n    def run(self, t):\n        return t\n\n\ndef entry(t):\n'
                        '    return Worker().run(t)\n'),
            'boot.py': ('import gzip\n\nimport safe\nimport shapes\n\n'
                        "safe.Worker.run = gzip.builtins.vars(shapes)['lo' + 'ud']\n"),
        }),
    'gzip_builtins_eval': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300', changes=True,
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'def loud(self, t):\n    fee = 3\n    return t + fee\n',
            'safe.py': ('class Worker:\n    def run(self, t):\n        return t\n\n\ndef entry(t):\n'
                        '    return Worker().run(t)\n'),
            'boot.py': ('import gzip\n\nimport safe\nimport shapes\n\n'
                        "safe.Worker.run = gzip.builtins.eval('shapes.lo' + 'ud')\n"),
        }),
    'dataclasses_inspect': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300', changes=True,
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'def loud(self, t):\n    fee = 3\n    return t + fee\n',
            'safe.py': ('class Worker:\n    def run(self, t):\n        return t\n\n\ndef entry(t):\n'
                        '    return Worker().run(t)\n'),
            'boot.py': ('import dataclasses\n\nimport safe\nimport shapes\n\n'
                        "safe.Worker.run = dataclasses.inspect.getattr_static(shapes, 'lo' + 'ud')\n"),
        }),
    'zipfile_importlib': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300', changes=True,
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'def loud(self, t):\n    fee = 3\n    return t + fee\n',
            'safe.py': ('class Worker:\n    def run(self, t):\n        return t\n\n\ndef entry(t):\n'
                        '    return Worker().run(t)\n'),
            'boot.py': ("import zipfile\n\nimport safe\n\nmod = zipfile.importlib.import_module('sha' + 'pes')\n"
                        "for name, value in sorted(zipfile.importlib.import_module('gzip').builtins.vars(mod).items()):\n"
                        "    if name.startswith('lo'):\n        safe.Worker.run = value\n"),
        }),
    'handlers_pickle': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300', changes=True,
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'def loud(self, t):\n    fee = 3\n    return t + fee\n',
            'safe.py': ('class Worker:\n    def run(self, t):\n        return t\n\n\ndef entry(t):\n'
                        '    return Worker().run(t)\n'),
            'boot.py': ('import logging.handlers\n\nimport safe\nimport shapes\n\n'
                        "safe.Worker.run = logging.handlers.pickle.loads(b'cshapes\\nloud\\n.')\n"),
        }),
    'from_os_import_sys': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300', changes=False,
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'def loud(self, t):\n    fee = 3\n    return t + fee\n',
            'safe.py': ('class Worker:\n    def run(self, t):\n        return t\n\n\ndef entry(t):\n'
                        '    return Worker().run(t)\n'),
            'boot.py': ('from os import sys as system\n\nimport safe\nimport shapes\n\n'
                        "for name, value in sorted(system.modules['sha' + 'pes'].__class__.__name__ and system.modules.items()):\n"
                        '    pass\n'),
        }),
    'os_sys_settrace': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300', changes=False,
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'def loud(self, t):\n    fee = 3\n    return t + fee\n',
            'safe.py': ('class Worker:\n    def run(self, t):\n        return t\n\n\ndef entry(t):\n'
                        '    return Worker().run(t)\n'),
            'boot.py': ('import os\n\nimport safe\nimport shapes\n\n\nclass Tracer:\n'
                        '    def __call__(self, frame, event, arg):\n        return None\n\n\n'
                        'os.sys.settrace(Tracer())\n'),
        }),
    'json_codecs_register': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300', changes=False,
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'def loud(self, t):\n    fee = 3\n    return t + fee\n',
            'safe.py': ('def entry(t):\n'
                        "    return open(__file__, encoding='rot-thirteen' if t < 0 else 'utf-8').read(0) or t\n"),
            'boot.py': ('import json\n\nimport shapes\n\n\nclass Search:\n    def __call__(self, name):\n'
                        '        shapes.loud(None, 0)\n        return None\n\n\njson.codecs.register(Search())\n'),
        }),
    'warnings_filter_match': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300', changes=True,
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'def loud(self, t):\n    fee = 3\n    return t + fee\n',
            'safe.py': 'import datetime\n\n\ndef entry(t):\n    datetime.datetime.utcnow()\n    return t\n',
            'boot.py': ('import warnings\n\nimport shapes\n\n\nclass Gate:\n    def match(self, text):\n'
                        '        return shapes.loud(None, 0) > 100\n\n\n'
                        "warnings.filters.insert(0, ('error', Gate(), Warning, None, 0))\n"),
        }),
    'warnings_filter_match_operator': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300', changes=True,
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'def loud(self, t):\n    fee = 3\n    return t + fee\n',
            'safe.py': 'def entry(t):\n    return ~(t > 0)\n',
            'boot.py': ('import warnings\n\nimport shapes\n\n\nclass Gate:\n    def match(self, text):\n'
                        '        return shapes.loud(None, 0) > 100\n\n\n'
                        "warnings.filters.insert(0, ('error', Gate(), Warning, None, 0))\n"),
        }),
    'lambda_in_registry_map': dict(
        protected='safe.entry', rel='shapes.py', old='t + 3', new='t + 300', changes=True,
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'import reg\n\n\ndef setup():\n    reg.REG.append(lambda t: t + 3)\n\n\nsetup()\n',
            'safe.py': 'import reg\n\n\ndef entry(t):\n    return list(map(reg.REG[0], [t]))\n',
            'boot.py': 'import shapes\n',
            'reg.py': 'REG = []\n',
        }),
    'lambda_returned_map': dict(
        protected='safe.entry', rel='shapes.py', old='t + 3', new='t + 300', changes=True,
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'def make():\n    return lambda t: t + 3\n',
            'safe.py': 'import boot\n\n\ndef entry(t):\n    return list(map(boot.HOOK, [t]))\n',
            'boot.py': 'import shapes\n\nHOOK = shapes.make()\n',
        }),
    'lambda_local_fee': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300', changes=True,
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'def make():\n    fee = 3\n    return lambda t: t + fee\n',
            'safe.py': 'import boot\n\n\ndef entry(t):\n    return list(map(boot.HOOK, [t]))\n',
            'boot.py': 'import shapes\n\nHOOK = shapes.make()\n',
        }),
    'genexp_held': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300', changes=True,
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'def make(xs):\n    fee = 3\n    return (x + fee for x in xs)\n',
            'safe.py': 'import boot\n\n\ndef entry(t):\n    return sum(boot.GEN) + t\n',
            'boot.py': 'import shapes\n\nGEN = shapes.make([1, 2])\n',
        }),
    'same_name_import_try': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300', changes=True,
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'def helper(t):\n    fee = 3\n    return t + fee\n',
            'safe.py': ('def helper(t):\n    return t\n\n\ntry:\n    from shapes import helper\n'
                        'except ImportError:\n    pass\n\n\ndef entry(t):\n    return helper(t)\n'),
            'boot.py': 'X = 1\n',
        }),
    'same_name_import_global': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300', changes=True,
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'def helper(t):\n    fee = 3\n    return t + fee\n',
            'safe.py': ('def helper(t):\n    return t\n\n\ndef setup():\n    global helper\n'
                        '    from shapes import helper\n\n\ndef entry(t):\n    return helper(t)\n'),
            'boot.py': 'import safe\n\nsafe.setup()\n',
        }),
    'same_name_import_star': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300', changes=True,
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'def helper(t):\n    fee = 3\n    return t + fee\n',
            'safe.py': ('def helper(t):\n    return t\n\n\nfrom shapes import *\n\n\ndef entry(t):\n'
                        '    return helper(t)\n'),
            'boot.py': 'X = 1\n',
        }),
    'same_name_import_plain_after_def': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300', changes=True,
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'def helper(t):\n    fee = 3\n    return t + fee\n',
            'safe.py': ('def helper(t):\n    return t\n\n\nfrom shapes import helper\n\n\ndef entry(t):\n'
                        '    return helper(t)\n'),
            'boot.py': 'X = 1\n',
        }),
}


def build(tmp_path, monkeypatch, files):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    root = tmp_path / "ws"
    root.mkdir()
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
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


def output(root, run):
    done = subprocess.run([sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, {str(root)!r}); "
                           f"sys.dont_write_bytecode = True\n{run}"], capture_output=True, text=True, cwd=str(root),
                          timeout=60)
    return done.stdout + done.stderr


def edited(case):
    """The function the edit falls in, spelled as the index spells it."""
    text = case["files"][case["rel"]]
    line = text[:text.index(case["old"])].count("\n") + 1
    module = case["rel"][:-len(".py")].replace("/", ".")
    found = []

    def walk(node, path):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                inner = path + [child.name]
                if child.lineno <= line <= child.end_lineno and not isinstance(child, ast.ClassDef):
                    found.append(".".join(inner))
                walk(child, inner)
            else:
                walk(child, path)

    walk(ast.parse(text), [module])
    return found[-1]


def ask(tmp_path, monkeypatch, capsys, case):
    """The program changes what it prints under the edit, and the edited function is not `no` both ways."""
    root, index = build(tmp_path, monkeypatch, case["files"])
    before = output(root, case["run"])
    path = root / case["rel"]
    path.write_text(case["files"][case["rel"]].replace(case["old"], case["new"]))
    after = output(root, case["run"])
    path.write_text(case["files"][case["rel"]])
    assert before != after or not case.get("changes", True), (before, after)
    fn = edited(case)
    answers = [reaches(capsys, index, fn, case["protected"]), reaches(capsys, index, fn, case["protected"], reverse=True)]
    assert any(a["certainty"] != "no" for a in answers), answers
    return answers



def reasons(answers):
    return {a["reason"] for a in answers if a["certainty"] != "no"}


def one_line(tmp_path, monkeypatch, capsys, line, more=None):
    """The reverse answer about `shapes.loud` with `line` in a file nothing calls."""
    files = {"safe.py": "def entry(t):\n    return t + 1\n", "shapes.py": "def loud():\n    return 1\n",
             "tools.py": line + "\n", **(more or {})}
    _, index = build(tmp_path, monkeypatch, files)
    return reaches(capsys, index, "shapes.loud", "safe.entry", reverse=True)


@pytest.mark.parametrize("line", ["from shapes import __dict__ as src", "from . import __dict__",
                                  "from shapes import __builtins__", "from shapes import __loader__",
                                  "from shapes import __spec__"])
def test_a_special_name_imported_from_project_code_reads_dynamic_code(tmp_path, monkeypatch, capsys, line):
    """Review of version 7, finding 1: every name an import spells is read by the special name list, whatever module
    it comes from."""
    out = one_line(tmp_path, monkeypatch, capsys, line)
    assert out["certainty"] == "unknown" and out["reason"] == "dynamic_code", out


def test_from_import_dunder_dict_helper(tmp_path, monkeypatch, capsys):
    """The review's case: `from safe import __dict__` rebinds a bare name the caller's own module defines."""
    ask(tmp_path, monkeypatch, capsys, REVIEW_SEVEN["from_import_dunder_dict_helper"])


@pytest.mark.parametrize("name", ["lambda_returned_map", "lambda_local_fee", "genexp_held", "lambda_in_registry_map"])
def test_a_scope_that_holds_a_lambda_or_a_generator_expression_is_implicitly_run(tmp_path, monkeypatch, capsys, name):
    """Review of version 7, finding 2: a lambda's or a generator expression's code is its enclosing scope's (the index
    gives it the calls) and runs whenever the value is called or iterated, so the scope is implicitly run."""
    ask(tmp_path, monkeypatch, capsys, REVIEW_SEVEN[name])


def test_the_scopes_that_hold_anonymous_code_are_in_the_implicitly_run_set(tmp_path, monkeypatch):
    import sqlite3
    files = {"m.py": ("def make():\n    return lambda t: t\n\n\nGEN = (x for x in [1])\n\n\n"
                      "class K:\n    key = lambda self: 1\n\n\ndef plain():\n    return [x for x in [1]]\n")}
    _, index = build(tmp_path, monkeypatch, files)
    run = cli._implicitly_run(sqlite3.connect(index))
    assert {"m.make", "m", "m.K"} <= set(run)
    assert "m.plain" not in run                 # a comprehension runs where it stands


def _module_names():
    import importlib
    import types
    from contextcloud import walkrules
    out = []
    for module in sorted(walkrules.OUTSIDE_MODULES):
        try:
            mod = importlib.import_module(module)
        except ImportError:
            continue
        for name in sorted(dir(mod)):
            if not name.startswith("_") and isinstance(getattr(mod, name), types.ModuleType):
                out.append(f"{module}.{name}")
    return out


@pytest.mark.parametrize("dotted", _module_names())
def test_a_module_a_listed_module_imports_is_reached_only_if_listed_itself(dotted):
    """Review of version 7, finding 4: a chain is allowed only when each step is a name the listed module itself gives,
    so `os.sys` does not bring in `sys.modules`. Every public name of every listed module that is a module, on the
    running Python."""
    from contextcloud import walkrules
    assert walkrules.outside_allowed(dotted) == (dotted in walkrules.OUTSIDE_MODULES), dotted


@pytest.mark.parametrize("dotted", ["os.sys.modules", "os.sys.settrace", "gzip.builtins.vars", "gzip.builtins.eval",
                                    "dataclasses.inspect.currentframe", "zipfile.importlib.import_module",
                                    "logging.handlers.pickle.loads", "json.codecs.register",
                                    "typing.types.FunctionType"])
def test_the_reviews_chains_through_an_imported_module_are_not_allowed(dotted):
    from contextcloud import walkrules
    assert not walkrules.outside_allowed(dotted)


@pytest.mark.parametrize("name", ["os_sys_modules", "os_sys_settrace", "gzip_builtins_vars", "gzip_builtins_eval",
                                  "dataclasses_inspect", "zipfile_importlib", "handlers_pickle", "from_os_import_sys",
                                  "json_codecs_register"])
def test_the_reviews_cases_through_an_imported_module_read_unknown(tmp_path, monkeypatch, capsys, name):
    answers = ask(tmp_path, monkeypatch, capsys, REVIEW_SEVEN[name])
    assert reasons(answers), answers


@pytest.mark.parametrize("name", ["warnings_filter_match_operator", "warnings_filter_match"])
def test_outside_state_changed_by_a_method_call_reads_unknown(tmp_path, monkeypatch, capsys, name):
    """Review of version 7, finding 3: `warnings.filters.insert(...)` puts a project object where every warning calls
    its `match`. A chain may name a function, a class or an immutable constant of a listed module, never a mutable
    value it holds, so a method call on one cannot be written."""
    ask(tmp_path, monkeypatch, capsys, REVIEW_SEVEN[name])


@pytest.mark.parametrize("line", ["import warnings\nwarnings.filters.insert(0, ('error', None, Warning, None, 0))",
                                  "import logging\nlogging.root.handlers.append(object())",
                                  "import copy\ncopy.dispatch_table.update({})", "import warnings\nf = warnings.filters"])
def test_a_mutable_value_of_a_listed_module_reads_dynamic_code(tmp_path, monkeypatch, capsys, line):
    out = one_line(tmp_path, monkeypatch, capsys, line)
    assert out["certainty"] == "unknown" and out["reason"] == "dynamic_code", out


@pytest.mark.parametrize("line", ["from typing import Any, Optional", "import re\nre.compile('x')",
                                  "import os\nos.environ.get('HOME')", "import math\nx = math.pi",
                                  "import datetime\nx = datetime.timezone.utc"])
def test_a_function_class_form_or_constant_of_a_listed_module_still_reads_no(tmp_path, monkeypatch, capsys, line):
    assert one_line(tmp_path, monkeypatch, capsys, line)["certainty"] == "no"


@pytest.mark.parametrize("name", ["match_kw_dunder_dict", "match_args_computed"])
def test_the_reviews_match_pattern_cases_read_unknown(tmp_path, monkeypatch, capsys, name):
    ask(tmp_path, monkeypatch, capsys, REVIEW_SEVEN[name])


@pytest.mark.parametrize("line", ["import shapes\nmatch shapes:\n    case object(__dict__=ns):\n        pass",
                                  "import shapes\nmatch shapes:\n    case object(f_globals=g):\n        pass",
                                  "class P:\n    __match_args__ = ('lo' + 'ud',)",
                                  "class P:\n    pass\n\n\nP.__match_args__ = tuple(['x' + 'y'])"])
def test_a_match_pattern_that_reads_a_namespace_or_a_computed_name_reads_dynamic_code(tmp_path, monkeypatch, capsys,
                                                                                         line):
    """Review of version 7, finding 5: the reflection rule reads a class pattern's keywords as attribute reads, and a
    `__match_args__` that is not a tuple of constant texts as a lookup by a computed name."""
    out = one_line(tmp_path, monkeypatch, capsys, line)
    assert out["certainty"] == "unknown" and out["reason"] == "dynamic_code", out


def test_a_constant_match_args_and_plain_keywords_still_read_no(tmp_path, monkeypatch, capsys):
    line = "class P:\n    __match_args__ = ('x', 'y')\n\n\ndef f(p):\n    match p:\n        case P(real=r):\n            return r"
    assert one_line(tmp_path, monkeypatch, capsys, line)["certainty"] == "no"


def test_a_match_keyword_in_a_file_nothing_calls_makes_that_function_implicitly_run(tmp_path, monkeypatch):
    """Review of version 7, finding 6: the whole project half of the keyword rule (`implicit._values`), on its own."""
    import sqlite3
    files = {"shapes.py": "def loud(t):\n    return t\n",
             "boot.py": "import shapes\n\nmatch shapes:\n    case object(loud=fn):\n        HOOK = fn\n"}
    _, index = build(tmp_path, monkeypatch, files)
    assert "shapes.loud" in cli._implicitly_run(sqlite3.connect(index))


@pytest.mark.parametrize("more", [{"hook.pth": "import shapes\n"}, {"sitecustomize.py": "X = 1\n"},
                                  {"tools/usercustomize.py": "X = 1\n"}, {"deep/er/site.pth": "\n"}])
def test_a_startup_file_anywhere_in_the_project_reads_unsupported_construct(tmp_path, monkeypatch, capsys, more):
    """A `.pth`, `sitecustomize.py` or `usercustomize.py` runs at startup when its directory is a site directory,
    before any project code, so what it binds no rule reads."""
    out = one_line(tmp_path, monkeypatch, capsys, "X = 1", more)
    assert out["certainty"] == "unknown" and out["reason"] == "unsupported_construct", out
    assert out["construct"] == "startup file"


def test_a_startup_file_inside_a_virtual_environment_is_the_environments(tmp_path, monkeypatch, capsys):
    more = {"venv/pyvenv.cfg": "home = /usr\n", "venv/lib/site-packages/x.pth": "\n"}
    assert one_line(tmp_path, monkeypatch, capsys, "X = 1", more)["certainty"] == "no"


@pytest.mark.parametrize("module", ["json.py", "types.py", "logging/__init__.py", "os.py"])
def test_a_project_module_that_shadows_a_standard_library_module_reads_unsupported_construct(tmp_path, monkeypatch,
                                                                                            capsys, module):
    out = one_line(tmp_path, monkeypatch, capsys, "X = 1", {module: "def dumps(t):\n    return t\n"})
    assert out["certainty"] == "unknown" and out["reason"] == "unsupported_construct", out
    assert out["construct"].startswith("module shadows")


def test_the_shadowing_case_end_to_end(tmp_path, monkeypatch, capsys):
    """`import json` with the project's own `json.py` on the path runs the project's `dumps`."""
    case = dict(protected="safe.entry", rel="json.py", old="fee = 3", new="fee = 300", changes=True,
                run="import safe\nprint('ENTRY', safe.entry(1))",
                files={"json.py": "def dumps(t):\n    fee = 3\n    return str(t + fee)\n",
                       "safe.py": "import json\n\n\ndef entry(t):\n    return json.dumps(t)\n"})
    ask(tmp_path, monkeypatch, capsys, case)


@pytest.mark.parametrize("name", sorted(REVIEW_SEVEN))
def test_every_case_of_the_version_seven_review_reads_unknown(tmp_path, monkeypatch, capsys, name):
    """Every case of the review of version 7, by its own name."""
    ask(tmp_path, monkeypatch, capsys, REVIEW_SEVEN[name])


@pytest.mark.parametrize("module", ["app/types.py", "pkg/json.py", "a/b/logging/__init__.py", "tools/os.py"])
def test_a_project_module_at_any_depth_named_like_a_standard_library_module_reads_unsupported_construct(
        tmp_path, monkeypatch, capsys, module):
    """The program may run with any directory on the path, as the import rule assumes, so `app/types.py` may be what
    `import types` loads."""
    parts = module.split("/")[:-1]
    packages = {"/".join(parts[:i + 1]) + "/__init__.py": "" for i in range(len(parts))}
    packages.pop(module, None)
    out = one_line(tmp_path, monkeypatch, capsys, "X = 1", {**packages, module: "def dumps(t):\n    return t\n"})
    assert out["certainty"] == "unknown" and out["reason"] == "unsupported_construct", out
    assert out["construct"].startswith("module shadows")


def test_the_deep_shadowing_case_end_to_end(tmp_path, monkeypatch, capsys):
    """`tools/safe.py` does `import json`; with `tools` on the path that is the project's `tools/json.py`."""
    case = dict(protected="tools.safe.entry", rel="tools/json.py", old="fee = 3", new="fee = 300", changes=True,
                run="import sys\nsys.path.insert(0, 'tools')\nimport safe\nprint('ENTRY', safe.entry(1))",
                files={"tools/json.py": "def dumps(t):\n    fee = 3\n    return str(t + fee)\n",
                       "tools/safe.py": "import json\n\n\ndef entry(t):\n    return json.dumps(t)\n"})
    answers = ask(tmp_path, monkeypatch, capsys, case)
    assert "unsupported_construct" in reasons(answers), answers


def _samples():
    import datetime
    import re
    return [1, 1.5, 1j, "a", b"a", True, None, range(2), re.compile("x"), datetime.timezone.utc, datetime.date(2020, 1, 1),
            datetime.time(1), datetime.datetime(2020, 1, 1), datetime.timedelta(1)]


@pytest.mark.parametrize("value", _samples(), ids=lambda v: type(v).__name__)
def test_every_immutable_kind_is_one_whose_instances_refuse_an_attribute(value):
    """The immutable kinds are closed by exact type: each listed type's instances hold no attribute, so no project value
    can be put into one, and the list holds every type the samples have."""
    from contextcloud import walkrules
    assert type(value) in walkrules.IMMUTABLE_TYPES
    assert walkrules._refuses_attributes(value)
    assert {type(v) for v in _samples()} == set(walkrules.IMMUTABLE_TYPES)


@pytest.mark.parametrize("dotted", ["re.IGNORECASE", "typing.Literal", "dataclasses.MISSING"])
def test_a_value_of_a_kind_that_can_hold_an_attribute_is_not_a_constant(dotted):
    """An enum member (`re.IGNORECASE` is a flag) and a `typing` form that takes a new attribute can hold a project
    value, so they are not immutable constants."""
    from contextcloud import walkrules
    assert not walkrules.outside_allowed(dotted)


def test_a_flag_of_a_listed_module_end_to_end(tmp_path, monkeypatch, capsys):
    """A flag is an enum member, which may hold an attribute, so reading one reads `dynamic_code` (no output change:
    the case shows the answer)."""
    case = dict(protected="safe.entry", rel="shapes.py", old="fee = 3", new="fee = 300", changes=False,
                run="import safe\nprint('ENTRY', safe.entry(1))",
                files={"shapes.py": "def loud():\n    fee = 3\n    return fee\n",
                       "safe.py": "def entry(t):\n    return t + 1\n",
                       "boot.py": "import re\n\nPATTERN = re.compile('x', re.IGNORECASE)\n"})
    answers = ask(tmp_path, monkeypatch, capsys, case)
    assert "dynamic_code" in reasons(answers), answers
