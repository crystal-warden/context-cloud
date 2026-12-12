# SPDX-License-Identifier: Apache-2.0
"""A review of rules version 6 found 41 programs and edits where every
question the point asks answered `no` while the edit changes what a protected function does by calls. Each is a named
test here, by the review's own case name, and none may read `no` both ways now.

Each fixture is a small program. Each test runs the program before and after the edit to show the edit changes what
it prints, then asks `reaches` about the edited function both ways, as the point does, with no second engine, and
asserts that at least one answer is not `no`. Rules version 7 holds them by allowlists: the node kinds the walk has a
rule for, the outside names a file may read, the pure list held by probes, and a `no` resting on every indexed file."""
import ast
import json
import subprocess
import sys

import pytest

from contextcloud import cli
from contextcloud.indexer import Indexer
from contextcloud.store import Store

MATCH_PATTERNS = {
    'A_match_kw_value_sorted': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        run="import safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'def loud(item):\n    fee = 3\n    return item * fee % 7\n',
            'safe.py': ('import shapes\n\n\ndef entry(t):\n    match shapes:\n        case object(loud=fn):\n'
                        '            return sorted([1, 2, 3], key=fn)\n    return t\n'),
        }),
    'A_match_kw_value_map': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        run="import safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'def loud(item):\n    fee = 3\n    return item * fee % 7\n',
            'safe.py': ('import shapes\n\n\ndef entry(t):\n    match shapes:\n        case object(loud=fn):\n'
                        '            return list(map(fn, [1, 2, 3]))\n    return t\n'),
        }),
    'A_match_kw_method': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        run="import safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'class Worker:\n    def rank(self, item):\n        fee = 3\n        return item * fee % 7\n',
            'safe.py': ('import shapes\n\n\ndef entry(t):\n    match shapes.Worker():\n'
                        '        case object(rank=fn):\n            return sorted([1, 2, 3], key=fn)\n    return t\n'),
        }),
}

MANGLED_NAMES = {
    'B_mangled_value_sorted': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        run="import safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'class Loud:\n    def __rank(item):\n        fee = 3\n        return item * fee % 7\n',
            'safe.py': 'import shapes\n\n\ndef entry(t):\n    return sorted([1, 2, 3], key=shapes.Loud._Loud__rank)\n',
        }),
    'B_mangled_subclass_self': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        run="import safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'class Loud:\n    def __rank(self, item):\n        fee = 3\n        return item * fee % 7\n',
            'safe.py': ('import shapes\n\n\nclass Sub(shapes.Loud):\n    def order(self):\n'
                        '        return sorted([1, 2, 3], key=self._Loud__rank)\n\n\ndef entry(t):\n'
                        '    return Sub().order()\n'),
        }),
}

IMPORT_FORMS = {
    'C_import_sibling_script_dir': dict(
        protected='tools.safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        run="import sys\nsys.path.insert(0, 'tools')\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': "def loud():\n    fee = 3\n    print('LOUD', fee)\n",
            'tools/boot.py': 'import shapes\n\nshapes.loud()\n',
            'tools/safe.py': 'def entry(t):\n    import boot\n    return t\n',
        }),
    'C_import_sibling_pkg_dir': dict(
        protected='tools.safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        run="import sys\nsys.path.insert(0, 'tools')\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': "def loud():\n    fee = 3\n    print('LOUD', fee)\n",
            'tools/__init__.py': '',
            'tools/boot.py': 'import shapes\n\nshapes.loud()\n',
            'tools/safe.py': 'def entry(t):\n    import boot\n    return t\n',
        }),
    'C_import_star_all_submodule2': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        run="import safe\nprint('ENTRY', safe.entry(1))",
        files={
            'pkg/__init__.py': "__all__ = ['sub']\n",
            'pkg/sub.py': 'import shapes\nshapes.loud()\n',
            'shapes.py': "def loud():\n    fee = 3\n    print('LOUD', fee)\n",
            'boot.py': 'from pkg import *\n',
            'safe.py': 'def entry(t):\n    import boot\n    return t\n',
        }),
}

JSON_CLS = {
    'E_json_cls_alias': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        run="import safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': ('class Encoder:\n    def __init__(self, **kw):\n        self.kw = kw\n\n'
                          '    def encode(self, o):\n        fee = 3\n        return str(fee)\n'),
            'safe.py': ('import json\n\nimport shapes\n\n\ndef entry(t):\n    enc = shapes.Encoder\n'
                        '    return json.dumps(t, cls=enc)\n'),
        }),
    'E_json_cls_kwargs': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        run="import safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': ('class Encoder:\n    def __init__(self, **kw):\n        self.kw = kw\n\n'
                          '    def encode(self, o):\n        fee = 3\n        return str(fee)\n\n\n'
                          "OPTIONS = {'cls': Encoder}\n"),
            'safe.py': 'import json\n\nimport shapes\n\n\ndef entry(t):\n    return json.dumps(t, **shapes.OPTIONS)\n',
        }),
}

PURE_CALLBACKS = {
    'E_abc_mutablesequence_extend': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        run="import safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': "class Queue:\n    def append(self, v):\n        fee = 3\n        print('APPEND', v + fee)\n",
            'safe.py': ('import collections.abc\n\nimport shapes\n\n\ndef entry(t):\n    q = shapes.Queue()\n'
                        '    collections.abc.MutableSequence.extend(q, [t])\n    return t\n'),
        }),
    'E_update_wrapper_updated': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        run="import safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': ('class Store:\n    def update(self, other):\n        fee = 3\n'
                          "        print('UPDATE', fee)\n\n\nclass Wrapper:\n    def __init__(self):\n"
                          '        self.registry = Store()\n'),
            'safe.py': ('import functools\n\nimport shapes\n\n\ndef plain():\n    return 0\n\n\ndef entry(t):\n'
                        '    w = shapes.Wrapper()\n'
                        "    functools.update_wrapper(w, plain, assigned=(), updated=('registry',))\n    return t\n"),
        }),
    'E_dataclass_fields_values': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        run="import safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': ("class Store:\n    def values(self):\n        fee = 3\n        print('VALUES', fee)\n"
                          '        return ()\n\n\nclass Rec:\n    __dataclass_fields__ = Store()\n'),
            'safe.py': ('import dataclasses\n\nimport shapes\n\n\ndef entry(t):\n'
                        '    dataclasses.fields(shapes.Rec())\n    return t\n'),
        }),
    'E_chainmap_or_operator': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        run="import safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': ("class Store:\n    def copy(self):\n        fee = 3\n        print('COPY', fee)\n"
                          '        return {}\n'),
            'safe.py': ('import collections\n\nimport shapes\n\n\ndef entry(t):\n'
                        '    chain = collections.ChainMap(shapes.Store())\n    both = chain | {}\n    return t\n'),
        }),
    'E_chainmap_new_child_update': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        run="import safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': "class Store:\n    def update(self, other):\n        fee = 3\n        print('UPDATE', fee)\n",
            'safe.py': ('import collections\n\nimport shapes\n\n\ndef entry(t):\n'
                        '    chain = collections.ChainMap({})\n'
                        '    collections.ChainMap.new_child(chain, shapes.Store(), a=1)\n    return t\n'),
        }),
    'E_path_with_suffix_startswith': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        run="import safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': ('class Suffix:\n    def __contains__(self, c):\n        return False\n\n'
                          "    def startswith(self, c):\n        fee = 3\n        print('STARTSWITH', fee)\n"
                          "        return True\n\n    def __radd__(self, other):\n        return other + '.x'\n"),
            'safe.py': ('import pathlib\n\nimport shapes\n\n\ndef entry(t):\n'
                        "    pathlib.PurePosixPath('a.txt').with_suffix(shapes.Suffix())\n    return t\n"),
        }),
}

IMPORT_HOOKS = {
    'D_meta_path_finder': dict(
        protected='safe.entry', rel='hooks.py', old='fee = 3', new='fee = 300',
        run="import hooks\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'hooks.py': ('import sys\n\n\nclass Finder:\n    def find_spec(self, name, path=None, target=None):\n'
                         "        fee = 3\n        print('FIND', name, fee)\n        return None\n\n\n"
                         'sys.meta_path.insert(0, Finder())\n'),
            'safe.py': 'def entry(t):\n    import colorsys\n    return t\n',
        }),
    'D_meta_path_finder_project_import': dict(
        protected='safe.entry', rel='hooks.py', old='fee = 3', new='fee = 300',
        run="import hooks\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'hooks.py': ('import sys\n\n\nclass Finder:\n    def find_spec(self, name, path=None, target=None):\n'
                         "        fee = 3\n        print('FIND', name, fee)\n        return None\n\n\n"
                         'sys.meta_path.insert(0, Finder())\n'),
            'other.py': 'X = 1\n',
            'safe.py': 'def entry(t):\n    import other\n    return t\n',
        }),
    'D_path_hooks_class': dict(
        protected='safe.entry', rel='hooks.py', old='fee = 3', new='fee = 300',
        run="import hooks\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'hooks.py': ('import sys\n\n\nclass Finder:\n    def __init__(self, path):\n        self.path = path\n\n'
                         '    def find_spec(self, name, target=None):\n        fee = 3\n'
                         "        print('FIND', name, fee)\n        return None\n\n\n"
                         'sys.path_hooks.insert(0, Finder)\nsys.path_importer_cache.clear()\n'),
            'safe.py': 'def entry(t):\n    import colorsys\n    return t\n',
        }),
    'D_fwd_added_outside_import_meta_path': dict(
        protected='hooks.Finder.find_spec', rel='safe.py', old='    amount = 2\n', new='    import colorsys\n',
        run="import hooks\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'hooks.py': ('import sys\n\n\nclass Finder:\n    def find_spec(self, name, path=None, target=None):\n'
                         "        print('FIND', name)\n        return None\n\n\nsys.meta_path.insert(0, Finder())\n"),
            'safe.py': 'def entry(t):\n    amount = 2\n    return t\n',
        }),
}
OUTSIDE_STATE = {
    'F_codec_open': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        run="import shapes\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': ("import codecs\n\n\nclass Dec:\n    def __init__(self, errors='strict'):\n"
                          '        self.errors = errors\n\n    def decode(self, data, final=False):\n'
                          "        fee = 3\n        return str(bytes(data), 'ascii')[:fee]\n\n\n"
                          "def enc(text, errors='strict'):\n    return bytes(text, 'ascii'), len(text)\n\n\n"
                          "def dec(data, errors='strict'):\n    return str(bytes(data), 'ascii'), len(data)\n\n\n"
                          'class Info(tuple):\n    incrementaldecoder = Dec\n    incrementalencoder = None\n\n\n'
                          "def search(name):\n    if name == 'shout':\n        return Info((enc, dec, None, None))\n"
                          '    return None\n\n\ncodecs.register(search)\n'),
            'safe.py': "def entry(t):\n    with open(__file__, encoding='shout') as f:\n        return list(f)\n",
        }),
    'F_pathlib_read_text_codec': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        run="import shapes\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': ("import codecs\n\n\nclass Dec:\n    def __init__(self, errors='strict'):\n"
                          '        self.errors = errors\n\n    def decode(self, data, final=False):\n'
                          "        fee = 3\n        return str(bytes(data), 'ascii')[:fee]\n\n\n"
                          "def enc(text, errors='strict'):\n    return bytes(text, 'ascii'), len(text)\n\n\n"
                          "def dec(data, errors='strict'):\n    return str(bytes(data), 'ascii'), len(data)\n\n\n"
                          'class Info(tuple):\n    incrementaldecoder = Dec\n    incrementalencoder = None\n\n\n'
                          "def search(name):\n    if name == 'shout':\n        return Info((enc, dec, None, None))\n"
                          '    return None\n\n\ncodecs.register(search)\n'),
            'safe.py': ('import pathlib\n\n\ndef entry(t):\n'
                        "    return pathlib.Path(__file__).read_text(encoding='shout')\n"),
        }),
    'F_stdin_base64_main': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        run="import shapes\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': ('import sys\n\n\nclass Buffer:\n    def read(self, n=-1):\n        fee = 3\n'
                          "        print('READ', fee)\n        return b''\n\n\nclass Stdin:\n    buffer = Buffer()\n"
                          '\n\nsys.stdin = Stdin()\n'),
            'safe.py': 'import base64\n\n\ndef entry(t):\n    base64.main()\n    return t\n',
        }),
    'F_json_default_encoder_store': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'class Encoder:\n    def encode(self, o):\n        fee = 3\n        return str(fee)\n',
            'boot.py': 'import json\n\nimport shapes\n\njson._default_encoder = shapes.Encoder()\n',
            'safe.py': 'import json\n\n\ndef entry(t):\n    return json.dumps(t)\n',
        }),
    'F_fwd_added_json_dumps_patched_encoder': dict(
        protected='shapes.Encoder.encode', rel='safe.py', old='    amount = 2\n', new='    amount = json.dumps(t)\n',
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': "class Encoder:\n    def encode(self, o):\n        print('ENCODE', o)\n        return '3'\n",
            'boot.py': 'import json\n\nimport shapes\n\njson._default_encoder = shapes.Encoder()\n',
            'safe.py': 'import json\n\n\ndef entry(t):\n    amount = 2\n    return t\n',
        }),
}
TEXT_RUN = {
    'G_rebind_timeit_setup': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'def loud(self, t):\n    fee = 3\n    return t + fee\n',
            'safe.py': ('class Worker:\n    def run(self, t):\n        return t\n\n\ndef entry(t):\n'
                        '    return Worker().run(t)\n'),
            'boot.py': ('import timeit\n\n'
                        "timeit.timeit('pass', 'import safe, shapes; safe.Worker.run = shapes.loud', number=1)\n"),
        }),
    'G_rebind_cprofile_text': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'def loud(self, t):\n    fee = 3\n    return t + fee\n',
            'safe.py': ('class Worker:\n    def run(self, t):\n        return t\n\n\ndef entry(t):\n'
                        '    return Worker().run(t)\n'),
            'boot.py': ('import cProfile\n\n'
                        "cProfile.run('import safe, shapes; safe.Worker.run = shapes.loud', '/dev/null')\n"),
        }),
    'G_rebind_doctest_text': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'def loud(self, t):\n    fee = 3\n    return t + fee\n',
            'safe.py': ('class Worker:\n    def run(self, t):\n        return t\n\n\ndef entry(t):\n'
                        '    return Worker().run(t)\n'),
            'boot.py': ('import doctest\n\n\ndef note():\n    """\n    >>> import safe, shapes\n'
                        '    >>> safe.Worker.run = shapes.loud\n    """\n\n\n'
                        'doctest.run_docstring_examples(note, {})\n'),
        }),
}
REFLECTION = {
    'H_rb_type_setattr_const_f_builtins': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'def loud(self, t):\n    fee = 3\n    return t + fee\n',
            'safe.py': ('class Worker:\n    def run(self, t):\n        return t\n\n\ndef entry(t):\n'
                        '    return Worker().run(t)\n'),
            'boot.py': ('import sys\nimport shapes\nimport safe\n\n'
                        "type.__setattr__(safe.Worker, 'run', sys._getframe().f_builtins['getattr'](shapes, 'lo' + 'ud'))\n"),
        }),
    'H_rb_type_setattr_const_getstate': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'def loud(self, t):\n    fee = 3\n    return t + fee\n',
            'safe.py': ('class Worker:\n    def run(self, t):\n        return t\n\n\ndef entry(t):\n'
                        '    return Worker().run(t)\n'),
            'boot.py': ('import shapes\nimport safe\n\n'
                        "type.__setattr__(safe.Worker, 'run', shapes.__getstate__()['lo' + 'ud'])\n"),
        }),
    'H_rb_type_setattr_const_mangled_attr': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'class Loud:\n    def __go(self, t):\n        fee = 3\n        return t + fee\n',
            'safe.py': ('class Worker:\n    def run(self, t):\n        return t\n\n\ndef entry(t):\n'
                        '    return Worker().run(t)\n'),
            'boot.py': "import shapes\nimport safe\n\ntype.__setattr__(safe.Worker, 'run', shapes.Loud._Loud__go)\n",
        }),
    'H_rb_type_setattr_const_mangled_text': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'class Loud:\n    def __go(self, t):\n        fee = 3\n        return t + fee\n',
            'safe.py': ('class Worker:\n    def run(self, t):\n        return t\n\n\ndef entry(t):\n'
                        '    return Worker().run(t)\n'),
            'boot.py': ('import shapes\nimport safe\n\n'
                        "type.__setattr__(safe.Worker, 'run', getattr(shapes.Loud, '_Loud__go'))\n"),
        }),
    'H_rb_type_setattr_const_type_hints': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'def loud(self, t):\n    fee = 3\n    return t + fee\n',
            'safe.py': ('class Worker:\n    def run(self, t):\n        return t\n\n\ndef entry(t):\n'
                        '    return Worker().run(t)\n'),
            'boot.py': ("import typing\nimport shapes\n\n\nclass Cfg:\n    hook: 'shapes.loud or None'\n\n"
                        "import safe\n\ntype.__setattr__(safe.Worker, 'run', typing.get_type_hints(Cfg)['hook'])\n"),
        }),
    'H_rb_type_setattr_f_builtins': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'def loud(self, t):\n    fee = 3\n    return t + fee\n',
            'safe.py': ('class Worker:\n    def run(self, t):\n        return t\n\n\ndef entry(t):\n'
                        '    return Worker().run(t)\n'),
            'boot.py': ('import sys\nimport shapes\nimport safe\n\n'
                        "type.__setattr__(safe.Worker, 'ru' + 'n', sys._getframe().f_builtins['getattr'](shapes, 'lo' + 'ud'))\n"),
        }),
    'H_rb_type_setattr_getstate': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'def loud(self, t):\n    fee = 3\n    return t + fee\n',
            'safe.py': ('class Worker:\n    def run(self, t):\n        return t\n\n\ndef entry(t):\n'
                        '    return Worker().run(t)\n'),
            'boot.py': ('import shapes\nimport safe\n\n'
                        "type.__setattr__(safe.Worker, 'ru' + 'n', shapes.__getstate__()['lo' + 'ud'])\n"),
        }),
    'H_rb_type_setattr_mangled_attr': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'class Loud:\n    def __go(self, t):\n        fee = 3\n        return t + fee\n',
            'safe.py': ('class Worker:\n    def run(self, t):\n        return t\n\n\ndef entry(t):\n'
                        '    return Worker().run(t)\n'),
            'boot.py': ('import shapes\nimport safe\n\n'
                        "type.__setattr__(safe.Worker, 'ru' + 'n', shapes.Loud._Loud__go)\n"),
        }),
    'H_rb_type_setattr_mangled_text': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'class Loud:\n    def __go(self, t):\n        fee = 3\n        return t + fee\n',
            'safe.py': ('class Worker:\n    def run(self, t):\n        return t\n\n\ndef entry(t):\n'
                        '    return Worker().run(t)\n'),
            'boot.py': ('import shapes\nimport safe\n\n'
                        "type.__setattr__(safe.Worker, 'ru' + 'n', getattr(shapes.Loud, '_Loud__go'))\n"),
        }),
    'H_rb_type_setattr_type_hints': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'def loud(self, t):\n    fee = 3\n    return t + fee\n',
            'safe.py': ('class Worker:\n    def run(self, t):\n        return t\n\n\ndef entry(t):\n'
                        '    return Worker().run(t)\n'),
            'boot.py': ("import typing\nimport shapes\n\n\nclass Cfg:\n    hook: 'shapes.loud or None'\n\n"
                        'import safe\n\n'
                        "type.__setattr__(safe.Worker, 'ru' + 'n', typing.get_type_hints(Cfg)['hook'])\n"),
        }),
    'H_rb2_underscore_pickle': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'def loud(self, t):\n    fee = 3\n    return t + fee\n',
            'safe.py': ('class Worker:\n    def run(self, t):\n        return t\n\n\ndef entry(t):\n'
                        '    return Worker().run(t)\n'),
            'boot.py': ('import _pickle\n\nimport safe\nimport shapes\n\n'
                        "type.__setattr__(safe.Worker, 'run', _pickle.loads(b'cshapes\\nloud\\n.'))\n"),
        }),
    'H_rb2_frozen_importlib': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'def loud(self, t):\n    fee = 3\n    return t + fee\n',
            'safe.py': ('class Worker:\n    def run(self, t):\n        return t\n\n\ndef entry(t):\n'
                        '    return Worker().run(t)\n'),
            'boot.py': ('import _frozen_importlib as machinery\n\nimport safe\n\n'
                        "mod = machinery._find_and_load('sha' + 'pes', None)\n"
                        "type.__setattr__(safe.Worker, 'run', mod.__getstate__()['lo' + 'ud'])\n"),
        }),
    'H_rb2_match_kw': dict(
        protected='safe.entry', rel='shapes.py', old='fee = 3', new='fee = 300',
        run="import boot\nimport safe\nprint('ENTRY', safe.entry(1))",
        files={
            'shapes.py': 'def loud(self, t):\n    fee = 3\n    return t + fee\n',
            'safe.py': ('class Worker:\n    def run(self, t):\n        return t\n\n\ndef entry(t):\n'
                        '    return Worker().run(t)\n'),
            'boot.py': ('import safe\nimport shapes\n\nmatch shapes:\n    case object(loud=fn):\n'
                        "        type.__setattr__(safe.Worker, 'run', fn)\n"),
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
    assert before != after, (before, after)
    fn = edited(case)
    answers = [reaches(capsys, index, fn, case["protected"]), reaches(capsys, index, fn, case["protected"], reverse=True)]
    assert any(a["certainty"] != "no" for a in answers), answers
    return answers


def reasons(answers):
    return {a["reason"] for a in answers if a["certainty"] != "no"}


@pytest.mark.parametrize("name", sorted(MATCH_PATTERNS))
def test_a_match_class_pattern_reads_its_attributes_as_values(tmp_path, monkeypatch, capsys, name):
    """`case object(loud=fn)` reads the attribute `loud` of the subject and binds it, with no Name or Attribute node."""
    ask(tmp_path, monkeypatch, capsys, MATCH_PATTERNS[name])


@pytest.mark.parametrize("name", sorted(MANGLED_NAMES))
def test_a_private_method_read_by_its_mangled_name_is_walked(tmp_path, monkeypatch, capsys, name):
    """`shapes.Loud._Loud__rank` and `self._Loud__rank` reach `Loud.__rank`, which the index holds as `__rank`."""
    ask(tmp_path, monkeypatch, capsys, MANGLED_NAMES[name])


@pytest.mark.parametrize("text", ["shapes.Loud._Loud__go", "getattr(shapes.Loud, '_Loud__go')"])
def test_a_private_method_bound_under_another_name_by_its_mangled_name_is_implicitly_run(tmp_path, monkeypatch, capsys,
                                                                                          text):
    """The review's H_rb_type_setattr_const_mangled_attr and _mangled_text with a plain store, in a file nothing
    imports: the mangled value read and the mangled text make `Loud.__go` implicitly run."""
    files = {"shapes.py": "class Loud:\n    def __go(self, t):\n        fee = 3\n        return t + fee\n",
             "safe.py": "class Worker:\n    def run(self, t):\n        return t\n\n\ndef entry(t):\n    return Worker().run(t)\n",
             "boot.py": f"import shapes\nimport safe\n\nsafe.Worker.run = {text}\n"}
    _, index = build(tmp_path, monkeypatch, files)
    import sqlite3
    db = sqlite3.connect(index)
    assert "shapes.Loud.__go" in cli._implicitly_run(db)


@pytest.mark.parametrize("name", sorted(IMPORT_FORMS))
def test_an_import_by_a_name_the_index_holds_under_a_longer_one_or_a_star_import_of_a_package_is_walked(
        tmp_path, monkeypatch, capsys, name):
    """`import boot` in `tools/safe.py` with `tools` on the path is `tools.boot`, and `from pkg import *` imports the
    submodules `pkg.__all__` names."""
    answers = ask(tmp_path, monkeypatch, capsys, IMPORT_FORMS[name])
    assert "module_import" in reasons(answers), answers


@pytest.mark.parametrize("name", sorted(JSON_CLS))
def test_json_given_a_class_under_any_name_is_an_outside_call(tmp_path, monkeypatch, capsys, name):
    """`json.dumps` builds the class its `cls` names and calls `encode`, whether the class is spelled, held in a local
    or handed through `**`."""
    answers = ask(tmp_path, monkeypatch, capsys, JSON_CLS[name])
    assert "outside_call" in reasons(answers), answers


# ---------------------------------------------------------------- every node kind the walk reads has a rule
def _node_classes():
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        return {name: getattr(ast, name) for name in dir(ast)
                if isinstance(getattr(ast, name), type) and issubclass(getattr(ast, name), ast.AST)}


@pytest.mark.parametrize("name", sorted(_node_classes()))
def test_every_node_class_of_the_interpreter_has_a_walk_rule_or_reads_unknown(name):
    """A node of a kind with no rule makes every answer that rests on its file `unknown`, so a construct a later
    Python adds fails closed. The node classes are the running interpreter's own."""
    from contextcloud import walkrules
    if name in walkrules.WALK_RULES:
        assert walkrules.WALK_RULES[name] in {"call", "name", "attribute", "text", "match keyword", "binding", "import",
                                             "construct", "lazy", "token", "abstract", "deprecated"}
        return
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        node = ast.AST.__new__(_node_classes()[name])
    assert walkrules.unsupported(ast.Module(body=[], type_ignores=[node])) is node


def test_every_walk_rule_is_one_the_module_docstring_states():
    from contextcloud import walkrules
    for rule in set(walkrules.WALK_RULES.values()):
        assert f"  {rule}" in walkrules.__doc__, rule


def test_a_node_kind_no_rule_names_reads_unknown_both_ways_and_names_the_kind(tmp_path, monkeypatch, capsys):
    """Here `match` class patterns lose their rule, as a node kind a later Python adds would have none. A file nothing
    calls holds one."""
    from contextcloud import walkrules
    files = {"safe.py": "def entry(t):\n    return t + 1\n", "shapes.py": "def loud():\n    return 1\n",
             "tools.py": "def pick(x):\n    match x:\n        case int(real=r):\n            return r\n"}
    _, index = build(tmp_path, monkeypatch, files)
    assert reaches(capsys, index, "shapes.loud", "safe.entry", reverse=True)["certainty"] == "no"
    monkeypatch.delitem(walkrules.WALK_RULES, "MatchClass")
    for reverse in (False, True):
        out = reaches(capsys, index, "shapes.loud", "safe.entry", reverse=reverse)
        assert out["certainty"] == "unknown" and out["reason"] == "unsupported_construct", out
        assert out["construct"] == "MatchClass"


@pytest.mark.parametrize("name", sorted(PURE_CALLBACKS))
def test_listed_code_that_calls_a_plain_method_of_what_it_is_handed_is_off_the_pure_list(tmp_path, monkeypatch, capsys,
                                                                                           name):
    """`MutableSequence.extend` calls `append`, `ChainMap` calls `copy` and `update`, `update_wrapper` calls `update`,
    `dataclasses.fields` calls `values`, `PurePath.with_suffix` calls `startswith`. The probes find each and the
    entries are off the list, and a call the index leaves with outside candidates counts as a call of each."""
    answers = ask(tmp_path, monkeypatch, capsys, PURE_CALLBACKS[name])
    assert "outside_call" in reasons(answers), answers


@pytest.mark.parametrize("name", sorted(IMPORT_HOOKS))
def test_an_import_hook_set_anywhere_reads_unknown(tmp_path, monkeypatch, capsys, name):
    """`sys.meta_path` and `sys.path_hooks` are not names a project file may read, since every later import statement
    calls `find_spec` of what they hold."""
    answers = ask(tmp_path, monkeypatch, capsys, IMPORT_HOOKS[name])
    assert "dynamic_code" in reasons(answers), answers


@pytest.mark.parametrize("name", sorted(OUTSIDE_STATE))
def test_a_value_put_into_outside_state_anywhere_reads_unknown(tmp_path, monkeypatch, capsys, name):
    """`codecs.register`, `json._default_encoder = ...` and `sys.stdin = ...` put a project value where listed code
    or the language reads it later: `codecs` and private names are not allowed, and a store into outside state of
    anything but a constant is not."""
    answers = ask(tmp_path, monkeypatch, capsys, OUTSIDE_STATE[name])
    assert reasons(answers) & {"dynamic_code", "outside_call"}, answers


@pytest.mark.parametrize("name", sorted(TEXT_RUN))
def test_code_run_from_a_text_outside_the_reach_reads_unknown(tmp_path, monkeypatch, capsys, name):
    """`timeit`, `cProfile` and `doctest` run a text that binds a method, in a file the reach never imports. None of
    them is an outside module a project file may import."""
    answers = ask(tmp_path, monkeypatch, capsys, TEXT_RUN[name])
    assert "dynamic_code" in reasons(answers), answers


@pytest.mark.parametrize("name", sorted(REFLECTION))
def test_a_namespace_frame_or_builtin_reached_by_a_way_no_word_names_reads_unknown(tmp_path, monkeypatch, capsys,
                                                                                    name):
    """`__getstate__`, `f_builtins`, `typing.get_type_hints`, `_pickle`, `_frozen_importlib`, `type.__setattr__` and
    the rest: a special attribute not on the safe list, a frame attribute, or an outside name not on the list."""
    answers = ask(tmp_path, monkeypatch, capsys, REFLECTION[name])
    assert reasons(answers) & {"dynamic_code", "special_method", "name_lookup"}, answers


@pytest.mark.parametrize("line", [
    "from sys import modules\nmodules['shapes']", "from sys import modules as table\ntable['shapes']",
    "import sys\nt = sys\nt.modules", "import sys\nsys._getframe().f_builtins['exec']", "import sys\nsys._getframe().f_back",
    "import shapes\nshapes.__getstate__()", "import typing\ntyping.get_type_hints(object)",
    "import timeit\ntimeit.timeit('pass', number=1)", "import doctest\ndoctest.testmod()",
    "import sys\nsys.meta_path.insert(0, object())", "import sys\nsys.path_hooks.append(object)",
    "import codecs\ncodecs.register(len)", "import json\njson._default_encoder = object()",
    "import shapes\ntype.__setattr__(type(shapes), 'x' + 'y', 1)", "import shapes\nobject.__setattr__(shapes, 'lo', len)",
    "__loader__.load_module", "__spec__.loader", "import threading\nthreading.settrace(None)",
    "import sys\nsys.stdin = object()", "import _pickle", "import requests", "x = 'f_builtins'", "x = '__getstate__'",
    "x = '{0.__globals__}'", "import json\njson.dumps.__code__",
    "def g():\n    yield 1\n\n\ng().gi_frame", "try:\n    1 / 0\nexcept ZeroDivisionError as e:\n    e.__traceback__"])
def test_a_reflective_line_in_a_file_nothing_calls_reads_dynamic_code(tmp_path, monkeypatch, capsys, line):
    """The review's one line files (dyn.py) that read `no` on version 6, and more: each reaches a namespace, a frame,
    the builtins, an import hook or outside state, or is an outside name nobody read."""
    files = {"safe.py": "def entry(t):\n    return t + 1\n", "shapes.py": "def loud():\n    return 1\n",
             "tools.py": line + "\n"}
    _, index = build(tmp_path, monkeypatch, files)
    out = reaches(capsys, index, "shapes.loud", "safe.entry", reverse=True)
    assert out["certainty"] == "unknown" and out["reason"] == "dynamic_code", out


@pytest.mark.parametrize("line", ["import os\nos.system('true')", "import json\njson.dumps(1)", "import re\nre.compile('x')",
                                  "import sys\nsys.exit(0)", "import sys\nsys.path.insert(0, 'x')",
                                  "import logging\nlogging.getLogger('x')", "import shapes\nshapes.__class__",
                                  "import os\nos.environ['A'] = 'b'", "x = 'getattr'", "from typing import cast"])
def test_a_line_the_allowlist_holds_still_reads_no(tmp_path, monkeypatch, capsys, line):
    files = {"safe.py": "def entry(t):\n    return t + 1\n", "shapes.py": "def loud():\n    return 1\n",
             "tools.py": line + "\n"}
    _, index = build(tmp_path, monkeypatch, files)
    assert reaches(capsys, index, "shapes.loud", "safe.entry", reverse=True)["certainty"] == "no"


# ---------------------------------------------------------------- a `no` rests on every indexed file
STALE_LATER = {
    "stale_other_file_value_store": "import safe\nimport shapes\n\ntype.__setattr__(safe.Worker, 'run', shapes.loud)\n",
    "stale_other_file_new_class": ("import safe\nimport shapes\n\n\nclass Other:\n    def run(self, t):\n"
                                   "        return shapes.loud(self, t)\n\n\nsafe.Worker = Other\n"),
    "stale_other_file_new_def_same_name": ("import safe\nimport shapes\n\n\nclass Other(safe.Worker):\n"
                                           "    def run(self, t):\n        return shapes.loud(self, t)\n\n\n"
                                           "safe.Worker = Other\n"),
}


@pytest.mark.parametrize("name", sorted(STALE_LATER))
def test_a_no_names_every_indexed_file_so_a_change_to_one_it_does_not_reach_is_seen(tmp_path, monkeypatch, capsys,
                                                                                     name):
    """The review's three stale scenarios (harness2.py). The `no` about `shapes.loud` names `boot.py`, which nothing in
    either reach holds, with the sha256 it had when indexed, so a caller that compares the files with the disk sees
    the later change that makes `safe.entry` run `shapes.loud`."""
    import hashlib
    files = {"safe.py": "class Worker:\n    def run(self, t):\n        return t\n\n\ndef entry(t):\n    return Worker().run(t)\n",
             "shapes.py": "def loud(self, t):\n    fee = 3\n    return t + fee\n", "boot.py": "X = 1\n"}
    root, index = build(tmp_path, monkeypatch, files)
    for reverse in (False, True):
        out = reaches(capsys, index, "shapes.loud", "safe.entry", reverse=reverse)
        assert out["certainty"] == "no"
        assert {f["file"] for f in out["files"]} == set(files)
        lines = "".join(f"{f['file']}\t{f['sha256']}\n" for f in out["files"])
        assert out["index_digest"] == hashlib.sha256(lines.encode()).hexdigest()
        boot = next(f for f in out["files"] if f["file"] == "boot.py")
        (root / "boot.py").write_text(STALE_LATER[name])
        assert boot["sha256"] != hashlib.sha256((root / "boot.py").read_bytes()).hexdigest()
        (root / "boot.py").write_text(files["boot.py"])


def test_a_bare_name_another_module_binds_takes_every_function_of_that_name(tmp_path, monkeypatch):
    """The review of version 6 (finding 10): no test held the bare name half of the name lookup rule. `from shapes
    import run` was looked up on the module `shapes` when it was imported, so `run(t)` may run any `run`; a bare name
    the caller's own module defines may not."""
    import sqlite3
    files = {"shapes.py": "def run(t):\n    return t\n",
             "other.py": "class Loud:\n    def run(self, t):\n        return t + 3\n",
             "safe.py": ("from shapes import run\n\n\ndef helper(t):\n    return t\n\n\n"
                         "def entry(t):\n    return run(t) + helper(t)\n")}
    _, index = build(tmp_path, monkeypatch, files)
    _, graph = cli._reach_graph(sqlite3.connect(index))
    lookups = {callee for callee, _, ev in graph["safe.entry"] if ev.get("by") == "name lookup"}
    assert "other.Loud.run" in lookups
    assert not any(c.endswith(".helper") for c in lookups)
