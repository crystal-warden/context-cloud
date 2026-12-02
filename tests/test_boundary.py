"""D3 O1, certain up to the boundary: an edge that resolves into an installed package or the standard library keeps its
target, carries the distribution and its version, and says, in words a learner reads, that the package's interior was not
examined. No certification rule speaks about the inside of a package it never read; what the workspace itself does to a
package (a patch, an override) is the workspace's, and is seen.

Expected facts, written before the code: in `app.py` below, `get(url)` (line 7) is `fakepkg.api.get`, semantic, in
fakepkg 1.0; `fakepkg.Client()` (line 8) is `fakepkg.client.Client`; `client.send(data)` (line 9) is
`fakepkg.client.Client.send`; `json.dumps(data)` (line 10) is `json.dumps` in Python's standard library; `main("x")`
(line 14) is the workspace's own `app.main`, with no boundary at all. None of them carries a certification note.
"""
import platform
import sqlite3

from contextcloud.context import ContextBuilder
from contextcloud.diagnose import diagnose, from_python_output
from contextcloud.indexer import Indexer
from contextcloud.journeyman import INDEX, as_text, index, where
from contextcloud.store import Store

from fakeenv import install

PACKAGE = {
    "fakepkg/__init__.py": "from fakepkg.api import get\nfrom fakepkg.client import Client\n\n__all__ = ['get', 'Client']\n",
    "fakepkg/api.py": "def get(url: str, timeout: float = 1.0) -> dict:\n    \"\"\"Fetch a URL.\"\"\"\n    raise ValueError(url)\n",
    "fakepkg/client.py": "class Client:\n    def send(self, data: dict) -> None:\n        return None\n",
}
APP = ("import json\nimport fakepkg\nfrom fakepkg.api import get\n\n\n"
       "def main(url):\n    data = get(url)\n    client = fakepkg.Client()\n    client.send(data)\n    return json.dumps(data)\n\n\n"
       "def local():\n    return main(\"x\")\n")
PACKAGE_NOTE = "in fakepkg 1.0; Context Cloud does not read inside installed packages"
STDLIB_NOTE = f"in Python {platform.python_version()}'s standard library; Context Cloud does not read inside it"


def make(tmp_path, extra=None):
    site = tmp_path / "site-packages"
    install(site, "fakepkg", "1.0", PACKAGE, typed=True)
    root = tmp_path / "ws"
    root.mkdir()
    (root / "app.py").write_text(APP)
    for name, text in (extra or {}).items():
        (root / name).write_text(text)
    return root, site


def indexed(tmp_path, extra=None):
    root, site = make(tmp_path, extra)
    store = Store(tmp_path / "index.sqlite")
    Indexer(root, store, sys_path=(str(site),)).index_all()
    store.db.row_factory = sqlite3.Row
    return root, site, store


def calls(store, file="app.py"):
    return {row["line"]: dict(row) for row in store.db.execute(
        "SELECT * FROM edges WHERE tier = 'saved' AND kind = 'calls' AND file = ?", (file,))}


def test_an_edge_into_a_package_keeps_its_target_and_names_the_distribution(tmp_path):
    _root, _site, store = indexed(tmp_path)
    edges = calls(store)
    for line, target in ((7, "fakepkg.api.get"), (8, "fakepkg.client.Client"), (9, "fakepkg.client.Client.send")):
        e = edges[line]
        assert (e["target"], e["resolution"], e["outside"], e["dist"], e["dist_version"]) == (
            target, "semantic", "package", "fakepkg", "1.0"), e
        assert e["note"] is None and e["dist_hash"]
    stdlib = edges[10]
    assert (stdlib["target"], stdlib["resolution"], stdlib["outside"], stdlib["dist"], stdlib["dist_version"]) == (
        "json.dumps", "semantic", "stdlib", "python", platform.python_version())
    own = edges[14]
    assert (own["target"], own["resolution"], own["outside"], own["dist"]) == ("app.main", "semantic", None, None)


def test_imports_and_reads_into_a_package_carry_the_boundary_too(tmp_path):
    _root, _site, store = indexed(tmp_path)
    rows = store.db.execute("SELECT target, outside, dist FROM edges WHERE tier = 'saved' AND kind = 'imports'").fetchall()
    assert ("fakepkg.api.get", "package", "fakepkg") in [tuple(r) for r in rows]
    assert ("json", "stdlib", "python") in [tuple(r) for r in rows]


def test_where_says_the_binding_is_certain_and_the_inside_unread(tmp_path):
    root, site = make(tmp_path)
    index(root, sys_path=(str(site),))
    answer = where(root, "app.main")
    installed = {c["name"]: c for c in answer["callsInstalled"]}
    get = installed["fakepkg.api.get"]
    assert get["certainty"] == "semantic" and get["note"] == PACKAGE_NOTE
    assert get["outside"] == {"kind": "package", "distribution": "fakepkg", "version": "1.0",
                              "label": "binding certain; interior unexamined"}
    assert "fakepkg.api.get" not in answer["callsPython"]        # a package is not Python's own
    assert "json.dumps" in answer["callsPython"]
    text = as_text("where", answer)
    assert "(certain up to fakepkg 1.0)" in text and PACKAGE_NOTE in text


def test_where_on_a_package_name_answers_from_its_callers(tmp_path):
    root, site = make(tmp_path)
    index(root, sys_path=(str(site),))
    answer = where(root, "fakepkg.api.get")
    assert answer["symbol"] == "fakepkg.api.get" and answer["python"] is False and answer["defined"] == []
    assert answer["installed"]["distribution"] == "fakepkg" and answer["installed"]["note"] == PACKAGE_NOTE
    assert [s["name"] for s in answer["calledFrom"]] == ["app.main"]
    assert answer["calledFrom"][0]["note"] == PACKAGE_NOTE
    assert "In fakepkg 1.0, an installed package, not defined in your code." in as_text("where", answer)
    stdlib = where(root, "json.dumps")
    assert stdlib["python"] is True and stdlib["calledFrom"][0]["note"] == STDLIB_NOTE


def test_a_pack_shows_the_external_callee_and_its_boundary(tmp_path):
    root, _site, store = indexed(tmp_path)
    store.close()
    builder = ContextBuilder(tmp_path / "index.sqlite", root)
    pack = builder.pack("app.main", 10 ** 6)
    external = {i.symbol: i for i in pack.items if i.role == "external_callee"}
    assert set(external) >= {"fakepkg.api.get", "fakepkg.client.Client", "fakepkg.client.Client.send", "json.dumps"}
    assert PACKAGE_NOTE in external["fakepkg.api.get"].note
    assert external["fakepkg.api.get"].resolution == "semantic"
    assert not any(i.role == "callee" and i.symbol.startswith("fakepkg") for i in pack.items)
    assert "Calls outside the workspace" in pack.render()
    builder.close()


def test_a_workspace_patch_of_a_package_function_is_seen(tmp_path):
    patch = "from fakepkg import api\n\n\ndef fake(url, timeout=1.0):\n    return {}\n\n\napi.get = fake\n"
    _root, _site, store = indexed(tmp_path, {"patch.py": patch})
    e = calls(store)[7]
    assert e["resolution"] == "unknown" and e["note"].startswith("patched: raw fakepkg.api.get")


def test_a_workspace_override_of_a_package_method_is_seen(tmp_path):
    mine = ("import fakepkg\n\n\nclass Mine(fakepkg.Client):\n    def send(self, data):\n        return 1\n\n\n"
            "def deliver(c: fakepkg.Client):\n    c.send({})\n")
    _root, _site, store = indexed(tmp_path, {"mine.py": mine})
    e = calls(store, "mine.py")[10]
    assert e["resolution"] == "unknown" and e["note"].startswith("overridable: raw fakepkg.client.Client.send")
    assert calls(store)[9]["resolution"] == "semantic"     # `client` is built here as a Client: its class is certain


def test_diagnose_names_the_package_a_failure_was_raised_inside(tmp_path):
    root, site = make(tmp_path)
    index(root, sys_path=(str(site),))
    output = (f'Traceback (most recent call last):\n  File "{root}/app.py", line 7, in main\n    data = get(url)\n'
              f'  File "{site}/fakepkg/api.py", line 3, in get\n    raise ValueError(url)\nValueError: x\n')
    event = from_python_output(output, root)
    findings = diagnose(event, root, sqlite3.connect(root / INDEX))
    inside = [f for f in findings if f["claim"] == "inside_package"]
    assert len(inside) == 1 and inside[0]["subject"] == "fakepkg" and inside[0]["version"] == "1.0"
    assert inside[0]["outcome"] == "unknown"
    assert inside[0]["reason"] == ("raised inside fakepkg 1.0 (fakepkg/api.py:3, in get), called from app.py:7; "
                                   "Context Cloud does not read inside installed packages, so why it failed there is "
                                   "not in the code map")
