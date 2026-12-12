"""The environment's own classes in the `overridable` rule (contextcloud/envclasses.py): a call through a receiver typed as a
class of the standard library or an installed package is not certain when a class of the environment below it runs
another definition of the method, unless the program makes the receiver from classes that all run the target. The
standard library cases live under `tests/data/envclasses/override_environment_stdlib`."""
import json
from pathlib import Path

import pytest

from contextcloud import envclasses, external
from contextcloud.indexer import Indexer
from contextcloud.store import Store

from fakeenv import install

PACKAGE = {
    "shapes_pkg/__init__.py": "from shapes_pkg.base import Base\nfrom shapes_pkg.sub import Sub\n",
    "shapes_pkg/base.py": ("class Base:\n    def step(self):\n        return 1\n\n    def shared(self):\n        return 2\n"
                           "\n    def twice(self):\n        return 3\n"),
    "shapes_pkg/sub.py": ("from shapes_pkg.base import Base\n\n\nclass Sub(Base):\n    def step(self):\n        return 4\n"
                          "\n\nclass Deeper(Sub):\n    twice = Base.shared\n"),
}
APP = """import shapes_pkg


class Mine(shapes_pkg.Base):
    pass


def by_declaration(base: shapes_pkg.Base):
    base.step()
    base.shared()
    base.twice()


def made():
    plain = shapes_pkg.Base()
    plain.step()
    shapes_pkg.Base().shared()
    sub = shapes_pkg.Sub()
    sub.step()
    mine = Mine()
    mine.step()
    mine.shared()
"""


@pytest.fixture
def index(tmp_path, monkeypatch):
    monkeypatch.setenv("CONTEXTCLOUD_CACHE", str(tmp_path / "cache"))
    site = tmp_path / "site-packages"
    install(site, "shapes-pkg", "1.0", PACKAGE)
    root = tmp_path / "ws"
    root.mkdir()
    (root / "app.py").write_text(APP)
    store = Store(tmp_path / "index.sqlite")
    Indexer(root, store, sys_path=(str(site),)).index_all()
    yield store
    store.close()


def calls(store):
    rows = store.db.execute("SELECT line, name, target, resolution, note FROM edges WHERE tier = 'saved' AND kind = 'calls'"
                            " AND name LIKE '%.%'").fetchall()
    return {(line, name): (target, resolution, note) for line, name, target, resolution, note in rows}


def test_a_package_class_below_a_package_class_that_binds_the_method_makes_the_call_unknown(index):
    found = calls(index)
    target, resolution, note = found[(9, "base.step")]
    assert target is None and resolution == "unknown"
    assert "shapes_pkg.sub.Sub binds step" in note and "shapes-pkg 1.0" in note
    # a method inherited from the base, or bound by a class two below it (`twice = Base.shared`)
    assert found[(11, "base.twice")][1] == "unknown" and "shapes_pkg.sub.Deeper binds twice" in found[(11, "base.twice")][2]


def test_a_method_no_class_below_binds_stays_certain(index):
    assert calls(index)[(10, "base.shared")][:2] == ("shapes_pkg.base.Base.shared", "semantic")


def test_a_receiver_the_program_makes_from_classes_that_run_the_target_stays_certain(index):
    found = calls(index)
    assert found[(16, "plain.step")][:2] == ("shapes_pkg.base.Base.step", "semantic")
    assert found[(17, "shapes_pkg.Base().shared")][:2] == ("shapes_pkg.base.Base.shared", "semantic")
    assert found[(19, "sub.step")][:2] == ("shapes_pkg.sub.Sub.step", "semantic")
    # a workspace class below the package's, made by the program: it runs the package's own
    assert found[(21, "mine.step")][:2] == ("shapes_pkg.base.Base.step", "semantic")
    assert found[(22, "mine.shared")][:2] == ("shapes_pkg.base.Base.shared", "semantic")


def test_the_standard_library_cases_of_the_probe(tmp_path, monkeypatch):
    monkeypatch.setenv("CONTEXTCLOUD_CACHE", str(tmp_path / "cache"))
    source = Path(__file__).parent / "data" / "envclasses" / "override_environment_stdlib" / "repo"
    root = tmp_path / "ws"
    root.mkdir()
    for path in source.glob("*.py"):
        (root / path.name).write_text(path.read_text())
    store = Store(tmp_path / "index.sqlite")
    Indexer(root, store).index_all()
    found = calls(store)
    store.close()
    assert found[(7, "handler.close")][1] == "unknown"                       # typed logging.Handler: FileHandler binds close
    assert "logging.FileHandler binds close" in found[(7, "handler.close")][2]
    assert found[(20, "to_file.close")][1] == "unknown"                      # made from FileHandler, Jedi names Handler.close
    assert "which runs logging.FileHandler.close" in found[(20, "to_file.close")][2]
    assert found[(17, "plain.close")][:2] == ("logging.Handler.close", "semantic")
    assert found[(18, "logging.Handler().close")][:2] == ("logging.Handler.close", "semantic")
    assert found[(11, "jobs.put")][:2] == ("queue.Queue.put", "semantic")    # nothing below Queue binds put
    assert found[(12, "jobs.qsize")][:2] == ("queue.Queue.qsize", "semantic")


def test_the_table_is_read_once_per_environment_and_again_when_it_changes(tmp_path, monkeypatch):
    monkeypatch.setenv("CONTEXTCLOUD_CACHE", str(tmp_path / "cache"))
    site = tmp_path / "site-packages"
    install(site, "shapes-pkg", "1.0", PACKAGE)
    described = {"site_dirs": [str(site)], "stdlib_dirs": [], "python_version": "3.12.0"}
    envclasses._LOADED.clear()
    first = envclasses.load(described)
    assert first.knows("shapes_pkg.sub.Sub") and first.differs("shapes_pkg.base.Base", "step")[0] == "shapes_pkg.sub.Sub"
    envclasses._LOADED.clear()
    monkeypatch.setattr(envclasses, "scan", lambda *a, **k: pytest.fail("read the sources again"))
    assert envclasses.load(described).knows("shapes_pkg.sub.Sub")           # from the cache file
    monkeypatch.undo()
    monkeypatch.setenv("CONTEXTCLOUD_CACHE", str(tmp_path / "cache"))
    install(site, "shapes-pkg", "2.0", {**PACKAGE, "shapes_pkg/more.py": "from shapes_pkg.base import Base\n\n\n"
                                                                       "class More(Base):\n    def shared(self):\n        return 5\n"})
    envclasses._LOADED.clear()
    after = envclasses.load(described)
    assert after.differs("shapes_pkg.base.Base", "shared")[0] == "shapes_pkg.more.More"


def test_a_workspace_module_of_the_same_name_replaces_the_environment_s(tmp_path, monkeypatch):
    monkeypatch.setenv("CONTEXTCLOUD_CACHE", str(tmp_path / "cache"))
    site = tmp_path / "site-packages"
    install(site, "shapes-pkg", "1.0", PACKAGE)
    envclasses._LOADED.clear()
    env = envclasses.load({"site_dirs": [str(site)], "stdlib_dirs": [], "python_version": "3.12.0"})
    assert env.knows("shapes_pkg.base.Base")
    assert not env.with_workspace({"shapes_pkg"}).knows("shapes_pkg.base.Base")


def test_the_order_of_a_class_is_c3_and_a_mixin_before_the_definition_counts():
    classes = {"m.Base": ([], ["go"], False), "m.Mix": ([], ["go"], False), "m.Plain": (["m.Base"], [], False),
               "m.Mixed": (["m.Mix", "m.Base"], [], False)}
    env = envclasses.EnvClasses(classes, {"m": "m"}, "3.12")
    assert env.mro("m.Mixed") == ["m.Mixed", "m.Mix", "m.Base", "builtins.object"]
    assert env.runs("m.Plain", "go", "m.Base") == "m.Base"
    assert env.runs("m.Mixed", "go", "m.Base") == "m.Mix"
    assert env.differs("m.Base", "go") == ("m.Mix", "m.Mix binds go and m.Mixed inherits it")


def test_base_preserving_class_decorators_are_not_wild_and_base_changing_ones_stay_wild(tmp_path):
    site = tmp_path / "site-packages"
    install(site, "pkg-a", "1.0", {
        "pkg_a/__init__.py": "",
        "pkg_a/api.py": "class Thing:\n    def size(self) -> int:\n        return 1\n",
    })
    install(site, "pkg-b", "1.0", {
        "pkg_b/__init__.py": "",
        "pkg_b/decos.py": (
            "def keep_class(cls):\n"
            "    cls.__setstate__ = lambda self, s: None\n"
            "    return cls\n\n"
            "def register_factory(tag):\n"
            "    def inner(cls):\n"
            "        return cls\n"
            "    return inner\n\n"
            "def replace_class(cls):\n"
            "    return type(cls.__name__, (cls,), {})\n"
        ),
        "pkg_b/models.py": (
            "from pkg_b.decos import keep_class, register_factory, replace_class\n\n"
            "@keep_class\n"
            "class Kept:\n"
            "    size = None\n\n"
            "@register_factory('x')\n"
            "class Registered:\n"
            "    size = None\n\n"
            "@replace_class\n"
            "class Replaced:\n"
            "    size = None\n"
        ),
    })
    env = envclasses.scan([str(site)], [], "3.12.0")
    assert "pkg_b.models.Kept" not in env._wild
    assert "__setstate__" in env.names("pkg_b.models.Kept")
    assert "pkg_b.models.Registered" not in env._wild
    assert "pkg_b.models.Replaced" in env._wild
    # pkg_b does not import pkg_a, so even the genuinely wild Replaced cannot subclass pkg_a.api.Thing
    assert env.differs("pkg_a.api.Thing", "size") is None
    # within pkg_b itself, Replaced can still subclass another pkg_b class
    assert env.differs("pkg_b.models.Kept", "size")[0] == "pkg_b.models.Replaced"


def test_wild_class_in_a_package_that_imports_owner_still_flags_differs(tmp_path):
    site = tmp_path / "site-packages"
    install(site, "base-pkg", "1.0", {
        "base_pkg/__init__.py": "",
        "base_pkg/api.py": "class Thing:\n    def size(self) -> int:\n        return 1\n",
    })
    install(site, "ext-pkg", "1.0", {
        "ext_pkg/__init__.py": "",
        "ext_pkg/dyn.py": (
            "import base_pkg.api\n"
            "def pick():\n"
            "    return base_pkg.api.Thing\n\n"
            "class DynamicSub(pick()):\n"
            "    def size(self) -> int:\n"
            "        return 2\n"
        ),
    })
    env = envclasses.scan([str(site)], [], "3.12.0")
    assert "ext_pkg.dyn.DynamicSub" in env._wild
    assert env.differs("base_pkg.api.Thing", "size")[0] == "ext_pkg.dyn.DynamicSub"
