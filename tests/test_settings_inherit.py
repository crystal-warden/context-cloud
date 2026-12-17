"""Settings a module inherits by a star import of another workspace settings module (contextcloud/settingsinherit.py).

The case under `tests/settings_case/` is a small depot project: `settings/base.py` binds INSTALLED_APPS, MIDDLEWARE, TEMPLATES and
ROOT_URLCONF, and `settings/live.py` star imports it and extends the lists with `+=`, `.insert` and `.extend`. The Django here is
the stand-in of `test_django_templates.py`. Each variant edits the case to break one thing the reading depends on.
"""
import ast
import json
import shutil
from pathlib import Path

import pytest

from contextcloud import djangoregistered, getmodel, settingsinherit, unwrap, urlconf
from contextcloud.indexer import Indexer
from contextcloud.store import Store
from fakeenv import install
from test_django_templates import DJANGO

CASE = Path(__file__).resolve().parent / "settings_case"


def build(tmp_path, edit=None):
    site = tmp_path / "site-packages"
    install(site, "Django", "6.1.3", DJANGO)
    root = tmp_path / "ws"
    shutil.copytree(CASE, root)
    if edit:
        edit(root)
    store = Store(tmp_path / "index.sqlite")
    Indexer(root, store, sys_path=(str(site),)).index_all()
    store.db.commit()
    return store, root


def entries(store, kind):
    """{(target, file, line): reached} of one kind of settings entry."""
    return {(target, file, line): reached for target, file, line, reached in store.db.execute(
        "SELECT target, file, line, reached FROM framework_entries WHERE tier = 'saved' AND kind = ?", (kind,))}


def filters(store):
    return {target.rsplit(".", 1)[1]: reached for target, reached in store.db.execute(
        "SELECT target, reached FROM framework_entries WHERE tier = 'saved' AND kind = 'template_filter'")}


def middleware(store):
    return {target.rsplit(".", 1)[1]: (file, line, reached) for (target, file, line), reached in entries(store, "middleware").items()}


@pytest.fixture(scope="module")
def depot(tmp_path_factory):
    store, root = build(tmp_path_factory.mktemp("depot"))
    yield store, root
    store.close()


def rewrite(path, old, new):
    def edit(root):
        target = root / path
        assert old in target.read_text()
        target.write_text(target.read_text().replace(old, new))
    return edit


def test_a_list_extended_after_a_star_import_is_read_with_what_the_base_binds(depot):
    store, _ = depot
    found = middleware(store)
    assert set(found) == {"Stamp", "Audit", "Trace"}
    # live.py inserts Audit at the front, so Django runs the three in this order, and base.py's own string stays where it is
    assert found["Stamp"][:2] == ("depot/settings/base.py", 11)
    assert found["Audit"][:2] == ("depot/settings/live.py", 4)
    assert found["Trace"][:2] == ("depot/settings/live.py", 5)


def test_what_every_settings_module_names_is_certain_and_what_one_adds_is_likely(depot):
    store, _ = depot
    found = middleware(store)
    assert found["Stamp"][2] == "certain"
    assert found["Audit"][2] == found["Trace"][2] == "likely"


def test_a_string_the_base_writes_is_one_row_however_many_modules_inherit_it(depot):
    store, _ = depot
    assert len([key for key in entries(store, "middleware") if key[0].endswith(".Stamp")]) == 1
    assert len(entries(store, "context_processor")) == 1


def test_an_app_the_importing_module_adds_makes_the_template_libraries_certain(depot):
    store, _ = depot
    assert filters(store) == {"shout": "certain", "whisper": "certain"}


def test_root_urlconf_set_in_the_base_is_the_one_the_importing_module_gives(depot):
    store, _ = depot
    roots, clean = urlconf._root_urlconfs(unwrap._Context(store.db, "saved", str(depot[1])).outside,
                                          ["depot.settings.base", "depot.settings.live"],
                                          {"depot.settings.base": "ROOT_URLCONF = 'depot.urls'", "depot.settings.live": "import *"})
    assert roots == {"depot.urls"} and clean


@pytest.mark.parametrize("path, old, new, unread, why", [
    ("depot/settings/live.py", 'INSTALLED_APPS += ["depot.extras"]',
     'PROVIDERS = env.list("PROVIDERS")\nINSTALLED_APPS += [f"depot.{name}" for name in PROVIDERS]', "libraries", "a list the environment decides"),
    ("depot/settings/live.py", 'MIDDLEWARE.extend(["depot.middleware.Trace"])', 'MIDDLEWARE.extend(os.environ["EXTRA"].split())',
     "middleware", "a call the reader does not evaluate"),
    ("depot/settings/live.py", "from .base import *", "from .base import *\nfrom thirdparty.settings import *", "both",
     "a star import of a module outside the workspace, which may replace the lists"),
    ("depot/settings/base.py", "from pathlib import Path", '__all__ = ["BASE_DIR"]\nfrom pathlib import Path', "both",
     "a base that binds __all__, whose names the import would filter"),
])
def test_a_list_the_text_does_not_settle_leaves_its_rows_likely(tmp_path, path, old, new, unread, why):
    store, _ = build(tmp_path, rewrite(path, old, new))
    if unread in ("libraries", "both"):
        assert set(filters(store).values()) == {"likely"}, why
    if unread in ("middleware", "both"):
        assert {reached for _file, _line, reached in middleware(store).values()} == {"likely"}, why
    store.close()


def test_an_unread_list_does_not_make_the_reader_guess_at_the_other_lists(tmp_path):
    store, _ = build(tmp_path, rewrite("depot/settings/live.py", 'MIDDLEWARE.extend(["depot.middleware.Trace"])',
                                       'MIDDLEWARE.extend(os.environ["EXTRA"].split())'))
    assert set(filters(store).values()) == {"certain"}
    store.close()


def test_a_star_import_cycle_stops_and_the_reading_still_finishes(tmp_path):
    store, _ = build(tmp_path, rewrite("depot/settings/base.py", "from pathlib import Path", "from .live import *\nfrom pathlib import Path"))
    assert {*entries(store, "middleware").values()} == {"likely"}
    assert {target.rsplit(".", 1)[1] for target, _file, _line in entries(store, "middleware")} == {"Stamp", "Audit", "Trace"}
    store.close()


def move_base_out_of_the_settings_names(root):
    """The base moves to `depot/common.py`, which no one calls a settings module, and finds its folder one level up."""
    text = (root / "depot/settings/base.py").read_text().replace("resolve().parent.parent", "resolve().parent")
    (root / "depot/common.py").write_text(text)
    (root / "depot/settings/base.py").unlink()
    live = root / "depot/settings/live.py"
    live.write_text(live.read_text().replace("from .base import *", "from depot.common import *"))


def test_a_base_that_is_not_a_settings_module_still_gives_the_engine_and_the_lines(tmp_path):
    store, _ = build(tmp_path, move_base_out_of_the_settings_names)
    assert filters(store) == {"shout": "certain", "whisper": "certain"}, "TEMPLATES DIRS come from the base's own __file__"
    found = middleware(store)
    assert found["Stamp"][:2] == ("depot/common.py", 11)
    assert found["Audit"][:2] == ("depot/settings/live.py", 4)
    store.close()


# -- the flattened tree, read directly ----------------------------------------------------------------------------------------------

def flattened(store, root, module):
    context = unwrap._Context(store.db, "saved", str(root))
    return settingsinherit.Flattener(context).flattened(module)


def test_the_flattened_module_puts_the_base_statements_where_the_star_import_was(depot):
    store, root = depot
    flat = flattened(store, root, "depot.settings.live")
    strings, clean, _maybe = djangoregistered.read_setting_list(flat.tree, "INSTALLED_APPS")
    assert clean and [text for _line, text in strings] == ["django.contrib.sessions", "depot", "depot.extras"]
    assert [flat.locate(line) for line, _text in strings] == [
        ("depot.settings.base", 6), ("depot.settings.base", 7), ("depot.settings.live", 3)]


def test_a_saved_tree_is_not_changed_by_flattening(depot):
    store, root = depot
    outside = unwrap._Context(store.db, "saved", str(root)).outside
    before = ast.dump(outside.tree("depot.settings.base")[0], include_attributes=True)
    flattener = settingsinherit.Flattener(unwrap._Context(store.db, "saved", str(root)))
    flattener.flattened("depot.settings.live")
    assert ast.dump(flattener.outside.tree("depot.settings.base")[0], include_attributes=True) == before


def test_a_module_with_no_star_import_is_its_own_tree(depot):
    store, root = depot
    flat = flattened(store, root, "depot.settings.base")
    assert flat.modules == [] and flat.locate(7) == ("depot.settings.base", 7)
    assert json.dumps(sorted(flat.writers("TEMPLATES"))) == '["depot.settings.base"]'


# -- a star import that is not followed may rebind what is bound before it ------------------------------------------------------------

def add_local_overrides(root):
    live = root / "depot/settings/live.py"
    live.write_text(live.read_text() + "\ntry:\n    from .local_settings import *\nexcept ImportError:\n    pass\n")


def test_a_star_import_in_a_try_that_names_a_missing_module_leaves_every_row_likely_and_says_which(tmp_path):
    store, _ = build(tmp_path, add_local_overrides)
    assert {reached for _file, _line, reached in middleware(store).values()} == {"likely"}
    assert set(filters(store).values()) == {"likely"}
    assert set(entries(store, "context_processor").values()) == {"likely"}
    (stamp,) = djangoregistered.registered_to(store.db, "depot.middleware.Stamp")
    assert stamp["certainty"] == "likely"
    assert "settings may be changed by `from .local_settings import *` at depot/settings/live.py:8, which is not in the repository" in stamp["why"]
    store.close()


def test_a_star_import_that_is_followed_adds_nothing_to_the_why(depot):
    store, _ = depot
    (stamp,) = [row for row in djangoregistered.registered_to(store.db, "depot.middleware.Stamp") if row["via"] == "middleware"]
    assert stamp["certainty"] == "certain" and "settings may be changed" not in stamp["why"]


# -- code that binds names when the settings run is a merge that is never followed -------------------------------------------------------

def append_to_live(code):
    def edit(root):
        live = root / "depot/settings/live.py"
        live.write_text(live.read_text() + "\n" + code)
    return edit


MERGES = [
    ('exec(open(BASE_DIR / "extra.py").read())', "exec(...)"),
    ('import importlib\nextra = importlib.import_module("depot.extra")\nglobals().update(vars(extra))', "globals().update(...)"),
    ('import importlib\nextra = importlib.import_module("depot.extra")\nfor key in dir(extra):\n    globals()[key] = getattr(extra, key)',
     "globals()[...] = ..."),
    ('import sys\nsys.modules[__name__].__dict__.update({"A": 1})', "__dict__.update(...)"),
    ('import sys\nsetattr(sys.modules[__name__], "A", 1)', "setattr(sys.modules[...], ...)"),
    ('locals().update({"A": 1})', "locals().update(...)"),
    ('from split_settings.tools import include\ninclude("extra.py")', "include(...)"),
    ('import split_settings.tools as tools\ntools.include("extra.py")', "include(...)"),
    ('def load_extra():\n    globals().update({"A": 1})\n\n\ndef load_more():\n    load_extra()\n\n\nload_more()', "load_more(...)"),
]


@pytest.mark.parametrize("code, text", MERGES)
def test_code_that_binds_names_at_run_time_leaves_every_row_likely_and_says_which(tmp_path, code, text):
    store, _ = build(tmp_path, append_to_live(code))
    assert {reached for _file, _line, reached in middleware(store).values()} == {"likely"}
    assert set(filters(store).values()) == {"likely"}
    assert set(entries(store, "context_processor").values()) == {"likely"}
    (stamp,) = [row for row in djangoregistered.registered_to(store.db, "depot.middleware.Stamp") if row["via"] == "middleware"]
    assert stamp["certainty"] == "likely"
    assert f"settings may be changed by `{text}` at depot/settings/live.py:" in stamp["why"]
    assert ", which binds names when the settings run" in stamp["why"]
    store.close()


READS = [
    'DEBUG = globals().get("DEBUG", False)',
    'if "DEBUG" in globals():\n    pass',
    'TOTAL = globals()["BASE_DIR"]',
    'def load_extra():\n    globals().update({"A": 1})',
    'import importlib\nextra = importlib.import_module("depot.extra")\nNAME = extra.NAME',
]


@pytest.mark.parametrize("code", READS)
def test_a_read_of_the_namespace_and_a_function_nothing_calls_leave_the_rows_certain(tmp_path, code):
    store, _ = build(tmp_path, append_to_live(code))
    (stamp,) = [row for row in djangoregistered.registered_to(store.db, "depot.middleware.Stamp") if row["via"] == "middleware"]
    assert stamp["certainty"] == "certain" and "settings may be changed" not in stamp["why"]
    assert set(filters(store).values()) == {"certain"}
    store.close()


def test_a_merge_before_the_lists_are_bound_changes_nothing_that_comes_after_it(tmp_path):
    def edit(root):
        live = root / "depot/settings/live.py"
        live.write_text('exec("pass")\n' + live.read_text())
    store, _ = build(tmp_path, edit)
    (stamp,) = [row for row in djangoregistered.registered_to(store.db, "depot.middleware.Stamp") if row["via"] == "middleware"]
    assert stamp["certainty"] == "certain" and set(filters(store).values()) == {"certain"}
    store.close()


def test_the_merges_of_a_module_are_listed_in_order_and_a_read_is_not_one():
    body = ast.parse('from .base import *\nexec("x")\nglobals().get("y")\nglobals().update({})').body
    assert [(merge.index, merge.text, merge.is_run_time) for merge in settingsinherit.merges_in(body)] == [
        (0, "from .base import *", False), (1, "exec(...)", True), (3, "globals().update(...)", True)]
    assert [merge.index for merge in settingsinherit.merges_after(body, 1)] == [3]


def test_installed_apps_and_root_urlconf_are_not_read_past_a_merge_at_run_time(tmp_path):
    (tmp_path / "plain.py").write_text('INSTALLED_APPS = ["a"]\nROOT_URLCONF = "a.urls"\nDEBUG = globals().get("DEBUG")\n')
    (tmp_path / "merging.py").write_text('INSTALLED_APPS = ["a"]\nROOT_URLCONF = "a.urls"\nglobals().update(vars(__import__("extra")))\n')
    (tmp_path / "silent.py").write_text('exec(open("other.py").read())\n')
    outside = unwrap.Outside([str(tmp_path)])
    assert getmodel._module_env(outside, "plain")["INSTALLED_APPS"] == ["a"]
    merged = getmodel._module_env(outside, "merging")
    assert merged["INSTALLED_APPS"] is getmodel.TAINT and "ROOT_URLCONF" not in merged
    texts = {name: (tmp_path / f"{name}.py").read_text() for name in ("plain", "merging", "silent")}
    assert urlconf._root_urlconfs(outside, ["plain"], texts) == ({"a.urls"}, True)
    # a module that mentions no ROOT_URLCONF but runs code that binds names may give one
    assert urlconf._root_urlconfs(outside, ["plain", "silent"], texts) == ({"a.urls"}, False)
    assert urlconf._root_urlconfs(outside, ["merging"], texts) == (set(), False)


# -- a merge a function, a method or a nested function hides is placed where it is called ---------------------------------------------

CALLED = [
    # a classmethod, a staticmethod that calls it, and a method called on an instance. The merge in a method body is also placed at
    # the class that holds it, as it always was, so the call sites are the ones after it
    ('class Loader:\n    @classmethod\n    def load(cls):\n        globals().update({"A": 1})\n\n    @staticmethod\n    def again():\n'
     '        Loader.load()\n\n\nA = 1\nLoader.load()\nB = 2\nLoader.again()',
     [(0, "globals().update(...)"), (0, "load(...)"), (2, "load(...)"), (4, "again(...)")]),
    ('class Loader:\n    def run(self):\n        exec("pass")\n\n\nA = 1\nLoader().run()', [(0, "exec(...)"), (2, "run(...)")]),
    # a function made by a function, the merge being in the nested one, and the name it is bound to
    ('def make():\n    def inner():\n        exec("pass")\n    return inner\n\n\nA = 1\nrun = make()\nB = 2\nrun()',
     [(2, "make(...)"), (4, "run(...)")]),
    # an alias of a function and a lambda that calls the alias
    ('def load():\n    globals().update({"A": 1})\n\n\nA = 1\nalias = load\nlater = lambda: alias()\nB = 2\nlater()',
     [(2, "load(...)"), (3, "alias(...)"), (5, "later(...)")]),
    # a class whose `__init__` merges is a merge where it is named, and a function that calls a method that merges is one
    ('class Loader:\n    def __init__(self):\n        exec("pass")\n\n\nA = 1\nLoader()\n', [(0, "exec(...)"), (2, "Loader(...)")]),
    ('class Loader:\n    def load(self):\n        exec("pass")\n\n\ndef run():\n    Loader().load()\n\n\nA = 1\nrun()',
     [(0, "exec(...)"), (3, "run(...)")]),
]


@pytest.mark.parametrize("code, expected", CALLED)
def test_a_merge_in_a_method_or_a_nested_function_is_a_merge_at_the_call(code, expected):
    found = settingsinherit.merges_in(ast.parse(code).body)
    assert [(merge.index, merge.text) for merge in found] == expected and all(merge.is_run_time for merge in found)


def test_a_call_is_a_merge_after_the_names_bound_between_the_definition_and_the_call():
    body = ast.parse('class Loader:\n    @classmethod\n    def load(cls):\n        globals().update({})\n\n\nINSTALLED_APPS = []\n'
                     'Loader.load()\nMIDDLEWARE = []').body
    assert [merge.index for merge in settingsinherit.merges_after(body, 1)] == [2]
    assert [merge.index for merge in settingsinherit.merges_after(body, 2)] == []


NOT_CALLED = [
    'def load():\n    return 1\n\n\nA = load()\nB = A',
    'class Loader:\n    def other(self):\n        return 1\n\n\nLoader().other()',
    'class Loader:\n    def __init__(self):\n        self.value = 1\n\n\nLoader()',
    'class Loader:\n    def load(self):\n        exec("pass")\n\n    def other(self):\n        return 1\n\n\nA = Loader().other',
]


@pytest.mark.parametrize("code", NOT_CALLED)
def test_a_name_that_runs_no_merge_is_no_merge_where_it_is_called(code):
    # only the class that holds a merge in a method is one (at the class), and nothing after it
    assert [merge.index for merge in settingsinherit.merges_in(ast.parse(code).body) if merge.index > 0] == []


def test_a_method_called_after_the_lists_makes_every_list_it_could_change_likely(tmp_path):
    def edit(root):
        live = root / "depot/settings/live.py"
        live.write_text(live.read_text().replace(
            "INSTALLED_APPS +=", 'class Loader:\n    @classmethod\n    def load(cls):\n        globals().update({"A": 1})\n\n\nINSTALLED_APPS +=')
            + "\nLoader.load()\n")
    store, _ = build(tmp_path, edit)
    # the class is defined before the lists are extended and called after them, so the libraries it could rebind are likely
    assert set(filters(store).values()) == {"likely"}
    store.close()
