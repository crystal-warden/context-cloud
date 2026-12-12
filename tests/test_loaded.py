"""The `loaded` certification rule (store.certify, loaded.py): a call whose callee comes from a value that may be code
loaded by name at run time is not certain, however many hops the value took."""
from contextcloud.indexer import Indexer
from contextcloud.store import Store, certify


def _calls(store, file, tier="saved"):
    view = "working_edges" if tier == "working" else "(SELECT * FROM edges WHERE tier = 'saved')"
    return {line: (target, resolution, note) for line, target, resolution, note in store.db.execute(
        f"SELECT line, target, resolution, note FROM {view} WHERE kind = 'calls' AND file = ? AND name LIKE '%.%'", (file,))}


LOADERS = '''import importlib
import sys


class Local:
    def run(self):
        return 1


def by_getattr(name):
    if name == "local":
        return Local()
    return getattr(importlib.import_module(name), "Plugin")()


def by_sys_modules(name):
    if name == "local":
        return Local()
    return sys.modules[name]


REGISTRY = {"local": Local()}


def register(name):
    REGISTRY[name] = importlib.import_module(name)


def by_registry(name):
    return REGISTRY[name]


def fixed():
    return Local()


PLUGINS = {"local": Local()}


def load_all(names):
    for name in names:
        PLUGINS[name] = importlib.import_module(name)


def lookup(name):
    found = PLUGINS.get(name)
    return found


def summary(name):
    module = importlib.import_module(name)
    return (module.__doc__ or "").strip()
'''

USE = '''from loaders import by_getattr, by_sys_modules, by_registry, fixed, lookup


def use(name):
    a = by_getattr(name)
    b = by_sys_modules(name)
    c = by_registry(name)
    d = fixed()
    e = lookup(name)
    return a.run(), b.run(), c.run(), d.run(), e.run()
'''


def test_getattr_sys_modules_and_registries_are_loaded_values_and_a_plain_factory_or_the_registry_itself_is_not(tmp_path):
    (tmp_path / "loaders.py").write_text(LOADERS)
    (tmp_path / "use.py").write_text(USE)
    store = Store(tmp_path.with_suffix(".sqlite"))
    Indexer(tmp_path, store).index_all()
    calls = {name: row for name, *row in store.db.execute(
        "SELECT name, target, resolution, note FROM edges WHERE kind = 'calls' AND file = 'use.py' AND name LIKE '%.run'")}
    for name in ("a.run", "b.run", "c.run", "e.run"):
        assert calls[name][1] == "unknown" and calls[name][2].startswith("loaded:"), (name, calls[name])
    assert calls["d.run"][:2] == ["loaders.Local.run", "semantic"], calls["d.run"]
    # A registry filled with loaded modules is still a dict, and a module's docstring is set by the import system.
    own = {name: row for name, *row in store.db.execute(
        "SELECT name, target, resolution FROM edges WHERE kind = 'calls' AND file = 'loaders.py'")}
    assert own["PLUGINS.get"] == ["builtins.dict.get", "semantic"], own["PLUGINS.get"]
    assert own['(module.__doc__ or "").strip'] == ["builtins.str.strip", "semantic"]


FACTORY = '''import importlib


class Local:
    def run(self):
        return 1


def pick(name):
    if name == "local":
        return Local()
    return importlib.import_module(name)
'''
CALLER = '''from factory import pick


def go(name):
    chosen = pick(name)
    return chosen.run()
'''


def test_a_buffer_that_drops_the_loaded_branch_lifts_the_rule_in_the_working_view_only(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "factory.py").write_text(FACTORY)
    (root / "caller.py").write_text(CALLER)
    store = Store(tmp_path / "index.sqlite")
    indexer = Indexer(root, store)
    indexer.index_all()
    assert _calls(store, "caller.py")[6][1] == "unknown"
    indexer.set_working("caller.py", CALLER)            # a buffer is certified in the working view
    assert _calls(store, "caller.py", "working")[6][1] == "unknown"
    static = FACTORY.replace("    return importlib.import_module(name)\n", "    return Local()\n")
    # The fast syntax stage keeps the factory's flows, so the call in the other buffer is not certain while it waits.
    indexer.set_working_syntax("factory.py", static)
    certify(store.db, "working")
    assert _calls(store, "caller.py", "working")[6][1] == "unknown"
    indexer.set_working("factory.py", static)
    assert _calls(store, "caller.py", "working")[6][:2] == ("factory.Local.run", "semantic")
    assert _calls(store, "caller.py")[6][1] == "unknown"


def test_a_return_that_reads_a_rebound_or_patched_name_is_not_certain_and_one_bound_once_stays_certain(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "orders.py").write_text("def settle():\n    return 1\ndef refund():\n    return 2\nhook = settle\n")
    (root / "main.py").write_text(
        "import orders\n"
        "from orders import settle as post\n"
        "def deco(fn):\n"
        "    return post\n"
        "def make():\n"
        "    return orders.hook\n"
        "def keep(fn):\n"
        "    return orders.refund\n"
        "@deco\n"
        "def a():\n"
        "    return 3\n"
        "@keep\n"
        "def b():\n"
        "    return 4\n"
        "from orders import refund as post\n"
        "orders.hook = orders.refund\n"
        "fn = make()\n"
        "a()\n"
        "fn()\n"
        "b()\n"
    )
    store = Store(tmp_path / "index.sqlite")
    Indexer(root, store).index_all()
    calls = {name: (target, res, note) for name, target, res, note in store.db.execute(
        "SELECT name, target, resolution, note FROM edges WHERE kind = 'calls' AND file = 'main.py'")}
    assert calls["a"][1] == "unknown" and "main.py:4" in calls["a"][2] and "main.post" in calls["a"][2]
    assert calls["fn"][1] == "unknown" and "main.py:6" in calls["fn"][2] and "orders.hook" in calls["fn"][2]
    assert calls["b"][:2] == ("orders.refund", "semantic")

