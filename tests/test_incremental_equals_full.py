"""The index after any sequence of incremental updates holds exactly the facts a fresh full index of the final
state holds (symbols, edges and files compared as sets, revision numbers ignored).

The workspace is a small package with importers two hops away, so a change can matter to a file that never names the
changed module (`app.py` calls a method on what `pkg.util.use()` returns, and `use` returns what `pkg.core.helper`
does). Each version below is one edit a person makes; a walk visits versions in a random order, so every edit is
also tried from states other than the one it was written against, and after every step the incremental index is
compared with a full one made from nothing.
"""
import random
import shutil
import sqlite3

import pytest

from contextcloud import answers
from contextcloud.layout import Layout

CORE = "def helper(x):\n    return str(x)\n\n\nclass Box:\n    def get(self):\n        return helper(1)\n"
UTIL = "from pkg.core import helper, Box\n\n\ndef use():\n    return helper(2)\n\n\ndef boxed():\n    return Box().get()\n"
APP = "import pkg.util\n\n\ndef main():\n    text = pkg.util.use()\n    text.upper()\n    return pkg.util.boxed().strip()\n"

# A test reaches the code under test through a module name in a string, as a plugin or a fresh copy is loaded.
TEST = ("import importlib\n\n\ndef test_core():\n    core = importlib.import_module('pkg.core')\n    core.helper(1)\n"
        "    late = importlib.import_module('pkg.late')\n    late.soon()\n")

BASE = {"pkg/__init__.py": "", "pkg/core.py": CORE, "pkg/util.py": UTIL, "app.py": APP, "tests/__init__.py": "",
        "tests/test_core.py": TEST}
LAYOUT = Layout(link_resolvers=("contextcloud.string_links:string_imports",))
INDEX = LAYOUT.index_file


def index(root):
    return answers.index(root, layout=LAYOUT)


VERSIONS = {
    "base": BASE,
    # add a function, and a caller that names it
    "add function": {**BASE, "pkg/core.py": CORE + "\n\ndef extra():\n    return 1\n",
                     "app.py": "from pkg import core\n" + APP + "\n\ndef side():\n    return core.extra()\n"},
    # change what a function returns: app.py's text.upper() depends on it through pkg.util, two hops away
    "change body": {**BASE, "pkg/core.py": CORE.replace("return str(x)", "return [x]")},
    # rename a function its importers still name
    "rename function": {**BASE, "pkg/core.py": CORE.replace("helper", "assist")},
    # delete a function
    "delete function": {**BASE, "pkg/core.py": "class Box:\n    def get(self):\n        return 1\n"},
    # add an import, and remove one
    "add import": {**BASE, "pkg/util.py": "import json\n" + UTIL + "\n\ndef load(f):\n    return json.load(f)\n"},
    "remove import": {**BASE, "pkg/util.py": UTIL.replace("helper, Box", "helper")},
    # move a function between files
    "move function": {**BASE, "pkg/core.py": "class Box:\n    def get(self):\n        return 1\n",
                      "pkg/util.py": UTIL.replace("from pkg.core import helper, Box\n", "from pkg.core import Box\n\n\n"
                                                  "def helper(x):\n    return str(x)\n")},
    # a file that stops parsing (and recovers when the walk moves to any other version)
    "broken": {**BASE, "pkg/core.py": "def helper(x:\n    return str(x\n\n\nclass Box:\n    def get(self):\n        return 1\n"},
    # a file added, and one deleted
    "new file": {**BASE, "pkg/extra.py": "from pkg.util import use\n\n\ndef twice():\n    return use() + use()\n"},
    "deleted file": {k: v for k, v in BASE.items() if k != "pkg/util.py"},
    # a module an importer names before it exists, and after
    # (it is used only as a value, so no name it defines is one the importer spells)
    "imports a missing module": {**BASE, "app.py": "import pkg.late as later\n" + APP + "\n\ndef more():\n    return later\n"},
    "the missing module appears": {**BASE, "app.py": "import pkg.late as later\n" + APP + "\n\ndef more():\n    return later\n",
                                   "pkg/late.py": "def soon():\n    return 'x'\n"},
    # only comments and blank lines change: nothing an importer reads changes, but every line below moves
    "comments only": {**BASE, "pkg/core.py": "# the core\n\n" + CORE.replace("return str(x)", "return str(x)  # text")},
    # a type comment is code to Jedi, not a comment
    "type comment": {**BASE, "pkg/core.py": CORE.replace("def helper(x):\n    return str(x)",
                                                         "def helper(x):\n    y = g()  # type: list\n    return y")
                     + "\n\ndef g():\n    pass\n"},
}
VERSIONS["type comment says str"] = {**VERSIONS["type comment"],
                                     "pkg/core.py": VERSIONS["type comment"]["pkg/core.py"].replace("# type: list", "# type: str")}


def write(root, files):
    for path in list(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if rel not in files:
            path.unlink()
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists() or path.read_text() != text:
            path.write_text(text)


def facts(root):
    """Every saved fact, as sets of rows without the revision that wrote them."""
    db = sqlite3.connect(root / INDEX)
    try:
        symbols = set(db.execute("SELECT file, symbol, symbol_kind, line, col FROM symbols WHERE tier = 'saved'"))
        edges = set(db.execute(
            "SELECT file, kind, line, col, subject, name, binding, target, target_module, resolution, candidates, raw_target,"
            " raw_resolution, raw_module, note, via, via_binding FROM edges WHERE tier = 'saved'"))
        files = set(db.execute("SELECT file, module, sha256, error_nodes FROM files WHERE tier = 'saved'"))
    finally:
        db.close()
    return {"symbols": symbols, "edges": edges, "files": files}


def full(tmp_path, files, name="full"):
    root = tmp_path / name
    shutil.rmtree(root, ignore_errors=True)
    root.mkdir()
    write(root, files)
    index(root)
    return facts(root)


def differences(got, want):
    return {table: {"only incremental": sorted(got[table] - want[table], key=str),
                    "only full": sorted(want[table] - got[table], key=str)}
            for table in got if got[table] != want[table]}


def walk(tmp_path, order):
    live = tmp_path / "live"
    live.mkdir()
    write(live, VERSIONS[order[0]])
    index(live)
    for step, (before, after) in enumerate(zip(order, order[1:])):
        write(live, VERSIONS[after])
        index(live)
        diff = differences(facts(live), full(tmp_path, VERSIONS[after]))
        assert not diff, f"step {step}: {before} -> {after}: {diff}"


def test_every_edit_from_the_base_and_back(tmp_path):
    order = ["base"]
    for name in VERSIONS:
        if name != "base":
            order += [name, "base"]
    walk(tmp_path, order)


def test_edits_that_touch_only_comments(tmp_path):
    walk(tmp_path, ["base", "comments only", "base", "type comment", "type comment says str", "type comment", "base"])


def test_a_module_that_appears_after_its_importer(tmp_path):
    """Only the new file changes, yet the importer waiting for it (and the test naming it by string) change too."""
    walk(tmp_path, ["base", "imports a missing module", "the missing module appears", "imports a missing module"])


@pytest.mark.parametrize("seed", [1, 2])
def test_a_random_walk_over_the_edits(tmp_path, seed):
    rng = random.Random(seed)
    names = sorted(VERSIONS)
    order = ["base"]
    for _ in range(8):
        order.append(rng.choice([n for n in names if n != order[-1]]))
    walk(tmp_path, order)


def test_two_full_indexes_of_one_tree_are_identical(tmp_path):
    assert full(tmp_path, VERSIONS["add function"], "one") == full(tmp_path, VERSIONS["add function"], "two")


def test_the_check_catches_a_narrowed_dependents_rule(tmp_path, monkeypatch):
    """With one hop removed (no file re-read but the changed ones), the check must fail: else it proves nothing."""
    from contextcloud.store import Store
    monkeypatch.setattr(Store, "dependents", lambda self, *a, **k: [])
    with pytest.raises(AssertionError):
        walk(tmp_path, ["base", "rename function"])


def test_the_check_catches_importers_followed_one_hop_only(tmp_path, monkeypatch):
    """Until October 2026 the importers of a changed module were read again but not theirs: `app.py`, two hops from
    `pkg.core`, kept calls to `str.upper` after `helper` stopped returning a string. With what each file reaches
    forgotten, only the importers are read again, and the check must say so."""
    from contextcloud.store import Store
    first = Store.replace_file

    def without_reaches(self, *args, **kwargs):
        kwargs["reaches"] = ()
        return first(self, *args, **kwargs)

    monkeypatch.setattr(Store, "replace_file", without_reaches)
    with pytest.raises(AssertionError, match="text.upper"):
        walk(tmp_path, ["base", "change body"])
