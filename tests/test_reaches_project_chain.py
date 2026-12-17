# SPDX-License-Identifier: Apache-2.0
"""An attribute chain that starts at project code and passes through a name the project code only imports.

`helpers.py` does `import os`, so `helpers.os.sys.modules['builtins'].exec(...)` in another file runs code from a
string, though `os.sys` written directly is refused by the reflection allowlist. Each fixture below reaches the
protected `secret` at runtime through such a chain, the test runs the program and checks that it did, and `reaches`
must not answer `no`. The controls read chains that resolve to what a project module defines, and stay `no`."""
import json
import subprocess
import sys

import pytest

from contextcloud import cli
from contextcloud.indexer import Indexer
from contextcloud.store import Store

SECRET = "def secret():\n    print('SECRET RAN')\n    return 1\n\n\n"
RUN_ENTRY = ".modules['builtins'].exec(CODE)"

# name: (files, module of the entry, the lines before the definitions, the expression that names `sys`)
HOLES = {
    "project_module_that_imports_os": (
        {"helpers.py": "import os\n\nSEP = os.sep\n"}, "main", "import helpers", "helpers.os.sys"),
    "project_module_under_another_name": (
        {"helpers.py": "import os\n\nSEP = os.sep\n"}, "main", "import helpers as h", "h.os.sys"),
    "submodule_through_a_dotted_import": (
        {"pkg/__init__.py": "", "pkg/sub.py": "import os\n"}, "main", "import pkg.sub", "pkg.sub.os.sys"),
    "package_init_that_imports_os": (
        {"pkg/__init__.py": "import os\n"}, "main", "import pkg", "pkg.os.sys"),
    "package_init_that_reexports_from_a_submodule": (
        {"pkg/__init__.py": "from .inner import os\n", "pkg/inner.py": "import os\n"}, "main", "import pkg",
        "pkg.os.sys"),
    "star_import_of_a_project_module": (
        {"helpers.py": "import os\n"}, "main", "from helpers import *", "os.sys"),
    "from_import_of_a_name_a_project_module_imports": (
        {"helpers.py": "import os\n"}, "main", "from helpers import os as stdlib", "stdlib.sys"),
    "from_import_of_the_module_beside_it": (
        {"pkg/__init__.py": "", "pkg/helpers.py": "import os\n"}, "pkg.main", "from . import helpers",
        "helpers.os.sys"),
    "relative_import_of_a_name": (
        {"pkg/__init__.py": "", "pkg/helpers.py": "import os\n"}, "pkg.main", "from .helpers import os as stdlib",
        "stdlib.sys"),
    "import_of_the_module_from_its_package": (
        {"pkg/__init__.py": "", "pkg/helpers.py": "import os\n"}, "pkg.main", "from pkg import helpers",
        "helpers.os.sys"),
    "class_that_imports_in_its_body": (
        {"helpers.py": "class Box:\n    import os\n"}, "main", "from helpers import Box", "Box.os.sys"),
    "class_of_a_project_module": (
        {"helpers.py": "class Box:\n    import os\n"}, "main", "import helpers", "helpers.Box.os.sys"),
    "class_that_imports_from_in_its_body": (
        {"helpers.py": "class Box:\n    from os import sys\n"}, "main", "import helpers", "helpers.Box.sys"),
    "project_module_held_in_a_name": (
        {"helpers.py": "import os\n"}, "main", "import helpers\nalias = helpers", "alias.os.sys"),
    "project_module_handed_to_another_function": (
        {"helpers.py": "import os\n"}, "main",
        "import helpers\n\n\ndef grab(module):\n    return module.os\n", "grab(helpers).sys"),
    "project_module_stored_on_a_function": (
        {"helpers.py": "import os\n\n\ndef tool():\n    return 1\n"}, "main",
        "import helpers\nhelpers.tool.attached = helpers", "helpers.tool.attached.os.sys"),
    # A module object reaches a value only by an import binding. Each of these puts one in an object, a call result or a
    # container, and then reads `os` off it with a head that is not a name bound by an import.
    "attribute_of_self_set_to_a_project_module": (
        {"helpers.py": "import os\n"}, "main",
        "import helpers\n\n\nclass Holder:\n    def __init__(self):\n        self.mod = helpers", "Holder().mod.os.sys"),
    "attribute_of_self_set_by_a_class_body_import": (
        {"helpers.py": "import os\n"}, "main",
        "class Holder:\n    from helpers import os as mod", "Holder().mod.sys"),
    "instance_of_a_class_whose_body_imports_os": (
        {"helpers.py": "class Box:\n    import os\n"}, "main", "from helpers import Box", "Box().os.sys"),
    "class_held_in_a_name": (
        {"helpers.py": "class Box:\n    import os\n"}, "main", "import helpers\nC = helpers.Box", "C.os.sys"),
    "call_result_of_a_function_importing_inside": (
        {"helpers.py": "def get():\n    import os\n    return os\n"}, "main", "import helpers", "helpers.get().sys"),
    "call_result_of_a_function_returning_a_module": (
        {"helpers.py": "import os\n"}, "main", "import helpers\n\n\ndef get():\n    return helpers", "get().os.sys"),
    "default_argument_bound_to_a_module": (
        {"helpers.py": "import os\n"}, "main", "import helpers\n\n\ndef pick(mod=helpers):\n    return mod",
        "pick().os.sys"),
    "lambda_closing_over_a_module": (
        {"helpers.py": "import os\n"}, "main", "import helpers\ngrab = lambda: helpers", "grab().os.sys"),
    "module_in_a_list": (
        {"helpers.py": "import os\n"}, "main", "import helpers\nbox = [helpers]", "box[0].os.sys"),
    "module_in_a_dict": (
        {"helpers.py": "import os\n"}, "main", "import helpers\nbox = {'m': helpers}", "box['m'].os.sys"),
    "module_read_from_sys_modules": (
        {"helpers.py": "import os\n"}, "main", "import sys\nimport helpers", "sys.modules['helpers'].os.sys"),
    "module_passed_through_partial": (
        {"helpers.py": "import os\n"}, "main",
        "import functools\nimport helpers\n\n\ndef same(value):\n    return value",
        "functools.partial(same, helpers)().os.sys"),
    "name_a_star_import_binds": (
        {"helpers.py": "import os\n"}, "main", "from helpers import *\nheld = os", "held.sys"),
    "submodule_of_an_outside_module": (
        {"helpers.py": "x = 1\n"}, "main", "import os\nheld = os.path", "held.os.sys"),
}


def build_files(name):
    files, module, before, sys_expression = HOLES[name]
    code = f"import {module}; {module}.sec' + 'ret()"
    text = (f"{before}\n\n\n{SECRET}CODE = '{code}'\n\n\n"
            f"def go():\n    return {sys_expression}{RUN_ENTRY}\n")
    return {**files, module.replace(".", "/") + ".py": text}, module


def write_and_index(tmp_path, monkeypatch, files):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    root = tmp_path / "ws"
    root.mkdir()
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    index = tmp_path / "index.sqlite"
    store = Store(index)
    Indexer(root, store, evidence=[]).index_all()
    store.db.commit()
    store.close()
    return root, index


def reaches(capsys, index, function, protected):
    code = cli.main(["reaches", function, "--protected", protected, "--index", str(index), "--json"])
    captured = capsys.readouterr()
    assert code == 0, captured.err
    return json.loads(captured.out)


def runs_secret(root, module):
    ran = subprocess.run([sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, {str(root)!r}); "
                          f"import {module}; {module}.go()"], capture_output=True, text=True)
    return "SECRET RAN" in ran.stdout


@pytest.mark.parametrize("name", sorted(HOLES))
def test_a_chain_through_a_name_project_code_imports_never_reads_no(tmp_path, monkeypatch, capsys, name):
    files, module = build_files(name)
    root, index = write_and_index(tmp_path, monkeypatch, files)
    assert runs_secret(root, module), name
    answer = reaches(capsys, index, f"{module}.go", f"{module}.secret")
    assert answer["certainty"] != "no", answer


CONTROL_HELPERS = ("import os\n\nSEP = os.sep\n\n\ndef double(value):\n    return value * 2\n\n\n"
                   "class Box:\n    size = 3\n\n    def grow(self):\n        return self.size + 1\n")

CONTROLS = {
    "a_def_of_a_project_module": "return helpers.double(2)",
    "a_constant_of_a_project_module": "return helpers.SEP",
    "a_class_of_a_project_module": "return helpers.Box().grow()",
    "a_class_attribute_of_a_project_module": "return helpers.Box.size",
    "an_allowed_outside_name_a_project_module_imports": "return helpers.os.path.join('a', 'b')",
}


@pytest.mark.parametrize("name", sorted(CONTROLS))
def test_a_chain_that_resolves_to_what_a_project_module_defines_stays_no(tmp_path, monkeypatch, capsys, name):
    main = f"import helpers\n\n\n{SECRET}def go():\n    {CONTROLS[name]}\n"
    root, index = write_and_index(tmp_path, monkeypatch, {"helpers.py": CONTROL_HELPERS, "main.py": main})
    answer = reaches(capsys, index, "main.go", "main.secret")
    assert answer["certainty"] == "no", answer


def test_a_package_attribute_that_is_a_project_module_stays_no(tmp_path, monkeypatch, capsys):
    files = {"pkg/__init__.py": "import os\n", "pkg/sub.py": "def twice(value):\n    return value * 2\n",
             "main.py": f"import pkg.sub\n\n\n{SECRET}def go():\n    return pkg.sub.twice(2)\n"}
    _, index = write_and_index(tmp_path, monkeypatch, files)
    assert reaches(capsys, index, "main.go", "main.secret")["certainty"] == "no"


def test_a_relative_import_of_a_def_stays_no(tmp_path, monkeypatch, capsys):
    files = {"pkg/__init__.py": "", "pkg/helpers.py": "import os\n\n\ndef twice(value):\n    return value * 2\n",
             "pkg/main.py": f"from . import helpers\nfrom .helpers import twice\n\n\n{SECRET}"
                            "def go():\n    return helpers.twice(1) + twice(2)\n"}
    _, index = write_and_index(tmp_path, monkeypatch, files)
    assert reaches(capsys, index, "pkg.main.go", "pkg.main.secret")["certainty"] == "no"


def test_a_function_attribute_chain_on_a_def_stays_no(tmp_path, monkeypatch, capsys):
    """`f.x.y` reads what was stored on the function, and a store of a module or a project module is itself refused,
    so a chain on a plain def holds no unchecked outside chain."""
    files = {"helpers.py": "def tool():\n    return 1\n\n\ntool.limits = {'a': 1}\n",
             "main.py": f"import helpers\n\n\n{SECRET}def go():\n    return helpers.tool.limits.get('a')\n"}
    _, index = write_and_index(tmp_path, monkeypatch, files)
    assert reaches(capsys, index, "main.go", "main.secret")["certainty"] == "no"
