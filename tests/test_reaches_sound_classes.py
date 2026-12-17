# SPDX-License-Identifier: Apache-2.0
"""The final review of the engine disagreement work found 37 programs and edits where both walks of `reaches`
answered `no` while the edit changes what a protected function does by calls. Each is a named test here, by the
review's own case name, and none may read `no` now.

Each fixture is a small program. A reverse case protects `safe.entry` and edits a constant in a function it runs. A
forward case protects `payments.charge` and edits a constant in `safe.entry`, which reaches it. Each test first runs
the program before and after the edit to show the edit changes what it prints, then asks `reaches` the question the
point asks of a changed function (reverse for a reverse case, forward for a forward one) with no second engine."""
import ast
import json
import subprocess
import sys

import pytest

from contextcloud import cli
from contextcloud.indexer import Indexer
from contextcloud.store import Store

RUN = "import safe\nprint('ENTRY', safe.entry(1))"

IMPORT_RUNS = {
    'rev_import_side_effect': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        files={
            'shapes.py': "def loud():\n    fee = 3\n    print('LOUD', fee)\n\n\nloud()\n",
            'safe.py': 'def entry(t):\n    import shapes\n    return t\n',
        }),
    'rev_module_level_call': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        files={
            'shapes.py': 'def loud():\n    fee = 3\n    return fee\n',
            'boot.py': 'import shapes\n\nVALUE = shapes.loud()\n',
            'safe.py': 'def entry(t):\n    import boot\n    return t + boot.VALUE\n',
        }),
    'fwd_import_runs_module': dict(
        protected='payments.charge', rel='safe.py', old='amount = 2', new='amount = 2000',
        files={
            'payments.py': "def charge(t):\n    print('CHARGE', t)\n    return t\n",
            'boot.py': 'import payments\nimport safe\n\npayments.charge(safe.LEVEL[0])\n',
            'safe.py': ('LEVEL = [0]\n\n\ndef start():\n    import boot\n\n\ndef entry(t):\n    amount = 2\n'
                        '    LEVEL[0] = amount\n    start()\n    return t\n'),
        }),
    'fwd2_import_runs_module': dict(
        protected='payments.charge', rel='safe.py', old='flows.go(2)', new='flows.go(2000)',
        files={
            'payments.py': "def charge(t):\n    print('CHARGE', t)\n    return t\n",
            'safe.py': 'import flows\n\n\ndef entry(t):\n    return flows.go(2)\n',
            'shapes.py': '',
            'flows.py': ('LEVEL = [0]\n\n\ndef go(amount):\n    LEVEL[0] = amount\n    import boot\n'
                         '    return amount\n'),
            'boot.py': 'import payments\nimport flows\n\npayments.charge(flows.LEVEL[0])\n',
        }),
}

LOOKUPS = {
    'rev_new_returns_other': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        files={
            'shapes.py': ('class Loud:\n    def run(self, t):\n        fee = 3\n        return t + fee\n\n\n'
                          'class Quiet:\n    def __new__(cls):\n        return Loud()\n\n    def run(self, t):\n'
                          '        return t\n'),
            'safe.py': 'import shapes\n\n\ndef entry(t):\n    q = shapes.Quiet()\n    return q.run(t)\n',
        }),
    'fwd2_new_returns_other': dict(
        protected='payments.charge', rel='safe.py', old='flows.go(2)', new='flows.go(2000)',
        files={
            'payments.py': "def charge(t):\n    print('CHARGE', t)\n    return t\n",
            'safe.py': 'import flows\n\n\ndef entry(t):\n    return flows.go(2)\n',
            'shapes.py': ('from payments import charge\n\n\nclass Loud:\n    def run(self, t):\n'
                          '        return charge(t)\n\n\nclass Quiet:\n    def __new__(cls):\n'
                          '        return Loud()\n\n    def run(self, t):\n        return t\n'),
            'flows.py': 'import shapes\n\n\ndef go(amount):\n    q = shapes.Quiet()\n    return q.run(amount)\n',
        }),
    'rev_abc_register': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        files={
            'shapes.py': ('class Quiet:\n    def run(self, t):\n        return t\n\n    def __new__(cls, *a):\n'
                          '        return object.__new__(Loud)\n\n\nclass Loud:\n    def run(self, t):\n'
                          '        fee = 3\n        return t + fee\n\n\n'),
            'safe.py': 'import shapes\n\n\ndef entry(t):\n    q = shapes.Quiet()\n    return q.run(t)\n',
        }),
    'rev_metaclass_call': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        files={
            'shapes.py': ('class Loud:\n    def run(self, t):\n        fee = 3\n        return t + fee\n\n\n'
                          'class Meta(type):\n    def __call__(cls):\n        return Loud()\n\n\n'
                          'class Quiet(metaclass=Meta):\n    def run(self, t):\n        return t\n'),
            'safe.py': 'import shapes\n\n\ndef entry(t):\n    q = shapes.Quiet()\n    return q.run(t)\n',
        }),
    'fwd2_metaclass_call': dict(
        protected='payments.charge', rel='safe.py', old='flows.go(2)', new='flows.go(2000)',
        files={
            'payments.py': "def charge(t):\n    print('CHARGE', t)\n    return t\n",
            'safe.py': 'import flows\n\n\ndef entry(t):\n    return flows.go(2)\n',
            'shapes.py': ('from payments import charge\n\n\nclass Loud:\n    def run(self, t):\n'
                          '        return charge(t)\n\n\nclass Meta(type):\n    def __call__(cls):\n'
                          '        return Loud()\n\n\nclass Quiet(metaclass=Meta):\n    def run(self, t):\n'
                          '        return t\n'),
            'flows.py': 'import shapes\n\n\ndef go(amount):\n    q = shapes.Quiet()\n    return q.run(amount)\n',
        }),
    'rev_class_assign': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        files={
            'shapes.py': ('class Loud:\n    def run(self, t):\n        fee = 3\n        return t + fee\n\n\n'
                          'class Quiet:\n    def run(self, t):\n        return t\n\n\ndef make():\n    q = Quiet()\n'
                          '    q.__class__ = Loud\n    return q\n'),
            'safe.py': 'import shapes\n\n\ndef entry(t):\n    q = shapes.make()\n    return q.run(t)\n',
        }),
    'fwd2_class_assign': dict(
        protected='payments.charge', rel='safe.py', old='flows.go(2)', new='flows.go(2000)',
        files={
            'payments.py': "def charge(t):\n    print('CHARGE', t)\n    return t\n",
            'safe.py': 'import flows\n\n\ndef entry(t):\n    return flows.go(2)\n',
            'shapes.py': ('from payments import charge\n\n\nclass Loud:\n    def run(self, t):\n'
                          '        return charge(t)\n\n\nclass Quiet:\n    def run(self, t):\n        return t\n\n\n'
                          'def make():\n    q = Quiet()\n    q.__class__ = Loud\n    return q\n'),
            'flows.py': 'import shapes\n\n\ndef go(amount):\n    q = shapes.make()\n    return q.run(amount)\n',
        }),
    'rev_bases_assign': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        files={
            'shapes.py': ('class LoudBase:\n    def run(self, t):\n        fee = 3\n        return t + fee\n\n\n'
                          'class QuietBase:\n    def run(self, t):\n        return t\n\n\nclass Worker(QuietBase):\n'
                          '    pass\n\n\nWorker.__bases__ = (LoudBase,)\n'),
            'safe.py': 'import shapes\n\n\ndef entry(t):\n    w = shapes.Worker()\n    return w.run(t)\n',
        }),
    'fwd2_bases_assign': dict(
        protected='payments.charge', rel='safe.py', old='flows.go(2)', new='flows.go(2000)',
        files={
            'payments.py': "def charge(t):\n    print('CHARGE', t)\n    return t\n",
            'safe.py': 'import flows\n\n\ndef entry(t):\n    return flows.go(2)\n',
            'shapes.py': ('from payments import charge\n\n\nclass Loud:\n    def run(self, t):\n'
                          '        return charge(t)\n\n\nclass Quiet:\n    def run(self, t):\n        return t\n\n\n'
                          'class Worker(Quiet):\n    pass\n\n\nWorker.__bases__ = (Loud,)\n'),
            'flows.py': 'import shapes\n\n\ndef go(amount):\n    w = shapes.Worker()\n    return w.run(amount)\n',
        }),
    'rev_cast': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        files={
            'shapes.py': ('from typing import cast\n\n\nclass Loud:\n    def run(self, t):\n        fee = 3\n'
                          '        return t + fee\n\n\nclass Quiet:\n    def run(self, t):\n        return t\n\n\n'
                          'def make():\n    q = cast(Quiet, Loud())\n    return q\n'),
            'safe.py': 'import shapes\n\n\ndef entry(t):\n    q = shapes.make()\n    return q.run(t)\n',
        }),
    'fwd2_cast': dict(
        protected='payments.charge', rel='safe.py', old='flows.go(2)', new='flows.go(2000)',
        files={
            'payments.py': "def charge(t):\n    print('CHARGE', t)\n    return t\n",
            'safe.py': 'import flows\n\n\ndef entry(t):\n    return flows.go(2)\n',
            'shapes.py': ('from typing import cast\n\nfrom payments import charge\n\n\nclass Loud:\n'
                          '    def run(self, t):\n        return charge(t)\n\n\nclass Quiet:\n'
                          '    def run(self, t):\n        return t\n\n\ndef make():\n    q = cast(Quiet, Loud())\n'
                          '    return q\n'),
            'flows.py': 'import shapes\n\n\ndef go(amount):\n    q = shapes.make()\n    return q.run(amount)\n',
        }),
    'rev_cast_wrong_type': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        files={
            'shapes.py': ('class Loud:\n    def run(self, t):\n        fee = 3\n        return t + fee\n\n\n'
                          'class Quiet:\n    def run(self, t):\n        return t\n\n\ndef make() -> Quiet:\n'
                          '    return Loud()\n'),
            'safe.py': 'import shapes\n\n\ndef entry(t):\n    q = shapes.make()\n    return q.run(t)\n',
        }),
    'fwd2_return_annotation': dict(
        protected='payments.charge', rel='safe.py', old='flows.go(2)', new='flows.go(2000)',
        files={
            'payments.py': "def charge(t):\n    print('CHARGE', t)\n    return t\n",
            'safe.py': 'import flows\n\n\ndef entry(t):\n    return flows.go(2)\n',
            'shapes.py': ('from payments import charge\n\n\nclass Loud:\n    def run(self, t):\n'
                          '        return charge(t)\n\n\nclass Quiet:\n    def run(self, t):\n        return t\n\n\n'
                          'def make() -> Quiet:\n    return Loud()\n'),
            'flows.py': 'import shapes\n\n\ndef go(amount):\n    q = shapes.make()\n    return q.run(amount)\n',
        }),
    'rev_var_annotation': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        files={
            'shapes.py': ('class Loud:\n    def run(self, t):\n        fee = 3\n        return t + fee\n\n\n'
                          'class Quiet:\n    def run(self, t):\n        return t\n\n\ndef pick():\n'
                          '    return Loud()\n'),
            'safe.py': 'import shapes\n\n\ndef entry(t):\n    q: shapes.Quiet = shapes.pick()\n    return q.run(t)\n',
        }),
    'fwd2_var_annotation': dict(
        protected='payments.charge', rel='safe.py', old='flows.go(2)', new='flows.go(2000)',
        files={
            'payments.py': "def charge(t):\n    print('CHARGE', t)\n    return t\n",
            'safe.py': 'import flows\n\n\ndef entry(t):\n    return flows.go(2)\n',
            'shapes.py': ('from payments import charge\n\n\nclass Loud:\n    def run(self, t):\n'
                          '        return charge(t)\n\n\nclass Quiet:\n    def run(self, t):\n        return t\n\n\n'
                          'def pick():\n    return Loud()\n'),
            'flows.py': ('import shapes\n\n\ndef go(amount):\n    q: shapes.Quiet = shapes.pick()\n'
                         '    return q.run(amount)\n'),
        }),
    'rev_param_annotation_lie': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        files={
            'shapes.py': ('class Loud:\n    def run(self, t):\n        fee = 3\n        return t + fee\n\n\n'
                          'class Quiet:\n    def run(self, t):\n        return t\n\n\ndef use(w: Quiet, t):\n'
                          '    return w.run(t)\n'),
            'safe.py': 'import shapes\n\n\ndef entry(t):\n    return shapes.use(shapes.Loud(), t)\n',
        }),
    'fwd2_param_annotation': dict(
        protected='payments.charge', rel='safe.py', old='flows.go(2)', new='flows.go(2000)',
        files={
            'payments.py': "def charge(t):\n    print('CHARGE', t)\n    return t\n",
            'safe.py': 'import flows\n\n\ndef entry(t):\n    return flows.go(2)\n',
            'shapes.py': ('from payments import charge\n\n\nclass Loud:\n    def run(self, t):\n'
                          '        return charge(t)\n\n\nclass Quiet:\n    def run(self, t):\n        return t\n\n\n'
                          'def use(w: Quiet, t):\n    return w.run(t)\n'),
            'flows.py': 'import shapes\n\n\ndef go(amount):\n    return shapes.use(shapes.Loud(), amount)\n',
        }),
    'rev_sys_modules_self_replace': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        files={
            'shapes.py': ('import sys\n\n\ndef run(t):\n    return t\n\n\nclass _Impl:\n    def run(self, t):\n'
                          '        fee = 3\n        return t + fee\n\n\nsys.modules[__name__] = _Impl()\n'),
            'safe.py': 'import shapes\n\n\ndef entry(t):\n    return shapes.run(t)\n',
        }),
    'fwd2_sys_modules_self_replace': dict(
        protected='payments.charge', rel='safe.py', old='flows.go(2)', new='flows.go(2000)',
        files={
            'payments.py': "def charge(t):\n    print('CHARGE', t)\n    return t\n",
            'safe.py': 'import flows\n\n\ndef entry(t):\n    return flows.go(2)\n',
            'shapes.py': ('import sys\n\nfrom payments import charge\n\n\ndef run(t):\n    return t\n\n\n'
                          'class _Impl:\n    def run(self, t):\n        return charge(t)\n\n\n'
                          'sys.modules[__name__] = _Impl()\n'),
            'flows.py': 'import shapes\n\n\ndef go(amount):\n    return shapes.run(amount)\n',
        }),
}

PURE_CALLBACKS = {
    'rev_json_load_read': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        files={
            'shapes.py': 'class Source:\n    def read(self):\n        fee = 3\n        return str(fee)\n',
            'safe.py': ('import json\n\nimport shapes\n\n\ndef entry(t):\n    src = shapes.Source()\n'
                        '    return json.load(src)\n'),
        }),
    'fwd2_json_load_read': dict(
        protected='payments.charge', rel='safe.py', old='flows.go(2)', new='flows.go(2000)',
        files={
            'payments.py': "def charge(t):\n    print('CHARGE', t)\n    return t\n",
            'safe.py': 'import flows\n\n\ndef entry(t):\n    return flows.go(2)\n',
            'shapes.py': ('from payments import charge\n\n\nclass Source:\n    def __init__(self, amount):\n'
                          '        self.amount = amount\n\n    def read(self):\n'
                          '        return str(charge(self.amount))\n'),
            'flows.py': ('import json\n\nimport shapes\n\n\ndef go(amount):\n    src = shapes.Source(amount)\n'
                         '    return json.load(src)\n'),
        }),
    'array_fromfile_read': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        files={
            'shapes.py': 'class Source:\n    def read(self, n):\n        fee = 3\n        return bytes([fee]) * n\n',
            'safe.py': ("import array\n\nimport shapes\n\n\ndef entry(t):\n    a = array.array('b')\n"
                        '    a.fromfile(shapes.Source(), 1)\n    return list(a)\n'),
        }),
}

NAMES_IN_TEXT = {
    'rev_methodcaller_map': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        files={
            'shapes.py': 'class Worker:\n    def run(self):\n        fee = 3\n        return fee\n',
            'safe.py': ('import operator\n\nimport shapes\n\n\ndef entry(t):\n    workers = [shapes.Worker()]\n'
                        "    return list(map(operator.methodcaller('run'), workers))\n"),
        }),
    'fwd2_methodcaller_map': dict(
        protected='payments.charge', rel='safe.py', old='flows.go(2)', new='flows.go(2000)',
        files={
            'payments.py': "def charge(t):\n    print('CHARGE', t)\n    return t\n",
            'safe.py': 'import flows\n\n\ndef entry(t):\n    return flows.go(2)\n',
            'shapes.py': ('from payments import charge\n\n\nclass Worker:\n    def __init__(self, amount):\n'
                          '        self.amount = amount\n\n    def run(self):\n        return charge(self.amount)\n'),
            'flows.py': ('import operator\n\nimport shapes\n\n\ndef go(amount):\n'
                         '    workers = [shapes.Worker(amount)]\n'
                         "    return list(map(operator.methodcaller('run'), workers))\n"),
        }),
    'rev_object_getattribute_sorted': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        files={
            'shapes.py': 'class Worker:\n    def rank(self, item):\n        fee = 3\n        return item * fee % 7\n',
            'safe.py': ('import shapes\n\n\ndef entry(t):\n    w = shapes.Worker()\n'
                        "    return sorted([1, 2, 3], key=object.__getattribute__(w, 'rank'))\n"),
        }),
    'fwd2_object_getattribute_sorted': dict(
        protected='payments.charge', rel='safe.py', old='flows.go(2)', new='flows.go(2000)',
        files={
            'payments.py': "def charge(t):\n    print('CHARGE', t)\n    return t\n",
            'safe.py': 'import flows\n\n\ndef entry(t):\n    return flows.go(2)\n',
            'shapes.py': ('from payments import charge\n\n\nclass Worker:\n    def rank(self, item):\n'
                          '        return charge(item)\n'),
            'flows.py': ('import shapes\n\n\ndef go(amount):\n    w = shapes.Worker()\n'
                         "    return sorted([amount, 1], key=object.__getattribute__(w, 'rank'))\n"),
        }),
    'rev_timeit_text': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        files={
            'shapes.py': "def loud():\n    fee = 3\n    print('LOUD', fee)\n",
            'safe.py': ('import timeit\n\n\ndef entry(t):\n'
                        "    timeit.timeit('shapes.loud()', 'import shapes', number=1)\n    return t\n"),
        }),
    'fwd2_timeit_text': dict(
        protected='payments.charge', rel='safe.py', old='flows.go(2)', new='flows.go(2000)',
        files={
            'payments.py': "def charge(t):\n    print('CHARGE', t)\n    return t\n",
            'safe.py': 'import flows\n\n\ndef entry(t):\n    return flows.go(2)\n',
            'shapes.py': '',
            'flows.py': ('import timeit\n\nLEVEL = [0]\n\n\ndef go(amount):\n    LEVEL[0] = amount\n'
                         "    timeit.timeit('payments.charge(flows.LEVEL[0])', 'import payments, flows', number=1)\n"
                         '    return amount\n'),
        }),
    'cprofile_text': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        files={
            'shapes.py': "def loud():\n    fee = 3\n    print('LOUD', fee)\n",
            'safe.py': ('import cProfile\nimport io\nimport contextlib\n\n\ndef entry(t):\n'
                        "    cProfile.run('import shapes; shapes.loud()', '/dev/null')\n    return t\n"),
        }),
    'rev_builtins_alias_exec': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        files={
            'shapes.py': "def loud():\n    fee = 3\n    print('LOUD', fee)\n",
            'safe.py': ("import builtins as b\n\n\ndef entry(t):\n    b.exec('import shapes; shapes.loud()')\n"
                        '    return t\n'),
        }),
    'fwd2_builtins_alias_exec': dict(
        protected='payments.charge', rel='safe.py', old='flows.go(2)', new='flows.go(2000)',
        files={
            'payments.py': "def charge(t):\n    print('CHARGE', t)\n    return t\n",
            'safe.py': 'import flows\n\n\ndef entry(t):\n    return flows.go(2)\n',
            'shapes.py': '',
            'flows.py': ('import builtins as b\n\nLEVEL = [0]\n\n\ndef go(amount):\n    LEVEL[0] = amount\n'
                         "    b.exec('import payments, flows; payments.charge(flows.LEVEL[0])')\n    return amount\n"),
        }),
    'builtins_from_import_as': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        files={
            'shapes.py': "def loud():\n    fee = 3\n    print('LOUD', fee)\n",
            'safe.py': ('from builtins import exec as run_text\n\n\ndef entry(t):\n'
                        "    run_text('import shapes; shapes.loud()')\n    return t\n"),
        }),
}
INPUT_READLINE = dict(
    protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
    files={
            'shapes.py': "class Source:\n    def readline(self):\n        fee = 3\n        return str(fee) + '\\n'\n",
            'safe.py': ('import sys\n\nimport shapes\n\n\ndef entry(t):\n    sys.stdin = shapes.Source()\n'
                        '    return input()\n'),
        })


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


def output(root):
    done = subprocess.run([sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, {str(root)!r}); "
                           f"sys.dont_write_bytecode = True\n{RUN}"], capture_output=True, text=True, cwd=str(root),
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
    """The program changes what it prints under the edit, and the question about the edited function is not `no`."""
    root, index = build(tmp_path, monkeypatch, case["files"])
    before = output(root)
    path = root / case["rel"]
    path.write_text(case["files"][case["rel"]].replace(case["old"], case["new"]))
    after = output(root)
    path.write_text(case["files"][case["rel"]])
    assert before != after, (before, after)
    reverse = case["protected"] == "safe.entry"
    answer = reaches(capsys, index, edited(case), case["protected"], reverse=reverse)
    assert answer["certainty"] != "no", answer
    return answer


def test_the_control_an_edit_that_runs_nothing_protected_still_reads_no(tmp_path, monkeypatch, capsys):
    files = {"shapes.py": "def loud(t):\n    fee = 3\n    return t + fee\n\n\ndef other(t):\n    return t\n",
             "safe.py": "import shapes\n\n\ndef entry(t):\n    return shapes.other(t)\n"}
    _, index = build(tmp_path, monkeypatch, files)
    assert reaches(capsys, index, "shapes.loud", "safe.entry", reverse=True)["certainty"] == "no"
    assert reaches(capsys, index, "shapes.loud", "safe.entry")["certainty"] == "no"


@pytest.mark.parametrize("name", sorted(IMPORT_RUNS))
def test_top_level_code_an_import_runs_is_in_the_reach(tmp_path, monkeypatch, capsys, name):
    """An import in the reach runs the imported module's top level code, so that code is walked."""
    answer = ask(tmp_path, monkeypatch, capsys, IMPORT_RUNS[name])
    assert answer["reason"] == "module_import", answer


@pytest.mark.parametrize("name", sorted(LOOKUPS))
def test_a_call_that_looks_a_name_up_may_run_any_function_of_that_name(tmp_path, monkeypatch, capsys, name):
    """A call of an attribute, or of a name another module binds, runs whatever the object or the module holds under
    the name, and the object may be of another class than the code names, or the module replaced (`sys.modules`)."""
    answer = ask(tmp_path, monkeypatch, capsys, LOOKUPS[name])
    # A value a function returns as another class than the one declared is read by the call graph now, so the call on it is
    # unknown as `overridable` before the reach looks the name up (store.through_returned_classes).
    # A call of a method of a class whose instances change class (`__class__` assigned) is unknown as `overridable` for the
    # same reason (store.through_reclassed).
    declared_then_returned = name in ("fwd2_return_annotation", "rev_cast_wrong_type", "fwd2_var_annotation",
                                      "rev_var_annotation", "fwd2_class_assign", "rev_class_assign")
    # a value a function makes with `cast`, `__new__` or a metaclass is not shown to be a call of a class, so the call on it is
    # unknown as `receiver` (store.through_unproved_receiver) before the reach looks the name up
    now_unproved = name in ("rev_metaclass_call", "rev_new_returns_other", "fwd2_cast", "fwd2_metaclass_call",
                            "fwd2_new_returns_other", "rev_abc_register", "rev_cast")
    allowed = ("name_lookup", "overridable") if declared_then_returned else ("name_lookup", "receiver") if now_unproved else ("name_lookup",)
    assert answer["reason"] in allowed, answer


@pytest.mark.parametrize("name", sorted(PURE_CALLBACKS))
def test_outside_code_that_calls_a_plain_method_of_what_it_is_handed_is_not_pure(tmp_path, monkeypatch, capsys, name):
    """`json.load` calls `read`, `array.fromfile` calls `read`, `input` calls `sys.stdin.readline`: each may run a
    project method of a plain name, so a call of it in the reach reads `unknown` (`outside_call`)."""
    answer = ask(tmp_path, monkeypatch, capsys, PURE_CALLBACKS[name])
    assert answer["reason"] == "outside_call", answer


@pytest.mark.parametrize("target", ["json.load", "array.array.fromfile", "base64.encode", "base64.decode",
                                    "hashlib.file_digest", "string.capwords", "bisect.insort", "bisect.insort_left",
                                    "functools.singledispatch", "dataclasses.asdict", "dataclasses.astuple",
                                    "uuid.UUID", "pathlib.Path.samefile", "textwrap.dedent", "copy.copy",
                                    "copy.deepcopy", "fractions.Fraction", "statistics.mean", "hmac.new",
                                    "shlex.split", "shlex.shlex", "builtins.input",
                                    "builtins.object.__getattribute__", "builtins.type.__getattribute__",
                                    "pathlib.Path.open"])     # version 7: the probes find pathlib calls back
def test_each_entry_taken_off_the_pure_list_is_not_pure(target):
    from contextcloud import implicit
    assert not implicit.pure(target)


@pytest.mark.parametrize("target", ["json.dumps", "json.loads", "json.dump", "array.array.tofile", "base64.b64encode",
                                    "bisect.bisect_left", "hmac.compare_digest", "shlex.quote", "uuid.uuid4",
                                    "builtins.print", "builtins.str.join", "math.floor"])
def test_the_entries_kept_on_the_pure_list_stay_pure(target):
    from contextcloud import implicit
    assert implicit.pure(target)


def test_pure_code_handed_a_class_of_the_project_is_not_pure(tmp_path, monkeypatch, capsys):
    """`json.dumps(o, cls=Encoder)` builds Encoder and calls its `encode`, a plain method."""
    files = {"shapes.py": ("class Encoder:\n    def __init__(self, **kw):\n        pass\n\n"
                           "    def encode(self, o):\n        fee = 3\n        return str(fee)\n"),
             "safe.py": "import json\n\nimport shapes\n\n\ndef entry(t):\n    return json.dumps(t, cls=shapes.Encoder)\n"}
    case = dict(files=files, protected="safe.entry", rel="shapes.py", old="fee = 3", new="fee = 300")
    assert ask(tmp_path, monkeypatch, capsys, case)["reason"] == "outside_call"


def test_an_override_of_a_builtin_types_method_is_implicitly_run(tmp_path, monkeypatch, capsys):
    """`bisect.insort` calls `insert` of the list it is handed, and a project subclass of `list` may override it."""
    files = {"shapes.py": ("class Bag(list):\n    def insert(self, i, x):\n        fee = 3\n"
                           "        super().insert(i, x + fee)\n"),
             "safe.py": "import bisect\n\nimport shapes\n\n\ndef entry(t):\n    b = shapes.Bag()\n    bisect.insort(b, t)\n    return b[0]\n"}
    _, index = build(tmp_path, monkeypatch, files)
    out = reaches(capsys, index, "shapes.Bag.insert", "safe.entry", reverse=True)
    assert out["certainty"] != "no" and out["reason"] == "special_method", out


@pytest.mark.parametrize("name", sorted(NAMES_IN_TEXT))
def test_a_function_reached_by_a_name_in_a_text_reads_unknown(tmp_path, monkeypatch, capsys, name):
    """A text or a constant names the function (`timeit`, `cProfile`, `operator.methodcaller`,
    `object.__getattribute__`), or a builtin that runs text is reached under another name. Outside code that is not
    pure counts whatever it is handed, the builtins module under any name reads `dynamic_code`, and a name a text
    spells is read as a value, so the function is implicitly run (`special_method`)."""
    answer = ask(tmp_path, monkeypatch, capsys, NAMES_IN_TEXT[name])
    assert answer["reason"] in ("outside_call", "dynamic_code", "special_method"), answer


def test_input_reads_a_value_of_sys_stdin_and_counts_with_nothing_handed(tmp_path, monkeypatch, capsys):
    """The review's input_readline: `input()` is handed nothing and calls `readline` of whatever `sys.stdin` holds."""
    answer = ask(tmp_path, monkeypatch, capsys, INPUT_READLINE)
    assert answer["reason"] in ("outside_call", "dynamic_code"), answer


@pytest.mark.parametrize("line", ["import builtins as b\nb.exec('x = 1')", "from builtins import exec as run_text",
                                  "import sys\ngetattr(sys.modules['builtins'], 'exec')", "print.__self__",
                                  "from operator import attrgetter as ag\nag('na' + 'me')", "g = getattr", "import sys as s\ns.modules",
                                  "object.__getattribute__(object, 'na' + 'me')"])
def test_a_reflective_builtin_under_another_name_anywhere_reads_unknown(tmp_path, monkeypatch, capsys, line):
    """The reflection rule reads names as the index resolves them, catches every way to the builtins module, and a
    lookup function handed on, so an alias does not dodge it. Here in a file nothing calls."""
    files = {"safe.py": "def entry(t):\n    return t + 1\n", "shapes.py": "def loud():\n    return 1\n",
             "tools.py": line + "\n"}
    _, index = build(tmp_path, monkeypatch, files)
    assert reaches(capsys, index, "shapes.loud", "safe.entry", reverse=True)["reason"] == "dynamic_code"


def test_a_name_in_a_constant_text_is_read_as_a_value(tmp_path, monkeypatch, capsys):
    """`setattr(Derived, '__init__', getattr(shapes, '_loud'))` reaches `_loud` by a constant, which spells its name."""
    files = {"shapes.py": ("import sys\n\n\ndef _loud(self):\n    fee = 3\n    print('LOUD', fee)\n\n\n"
                           "class Derived:\n    pass\n\n\n"
                           "setattr(Derived, '__init__', getattr(sys.modules[__name__], '_loud'))\n"),
             "safe.py": "import shapes\n\n\ndef entry(t):\n    shapes.Derived()\n    return t\n"}
    from contextcloud import implicit
    assert "_loud" in implicit._values(__import__("ast").parse(files["shapes.py"]))
