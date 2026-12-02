"""A workspace module named like a standard-library module must not be credited with the standard library's targets.

Expected facts, written before the fix. In a workspace holding its own `queue.py` (which defines `drain` and nothing
else) and `main.py` (`import queue`, `queue.Queue()`, `waiting.put(1)`, `queue.drain([1])`):

- Python, running `python main.py` from the root, puts the root first on `sys.path`, so `import queue` imports the
  workspace's `queue.py`: `queue.Queue()` raises AttributeError and `queue.drain` runs. Jedi, which searches the root
  after the environment's path, reads the standard library's `queue`. So neither `queue.Queue()` nor `waiting.put(1)` may
  be certain, and neither may be credited to the workspace's `queue`, which defines neither: both are unknown, with the
  reason `shadowed` naming `queue.py`. `queue.drain([1])` is unknown (Jedi found no `drain` in the module it read), and
  says the same reason. The import of `queue` is unknown for the same reason.
- `print(...)` is `builtins.print`, certain, outside in the standard library.
- A module the interpreter holds before it searches any folder is never replaced: with an `os.py` in the workspace too,
  `os.getcwd()` is `os.getcwd` in the standard library, certain, since `os` is imported while the interpreter starts.
- A target Jedi found in the workspace's own file is still credited to it: `helpers.twice(2)` is `helpers.twice`,
  `target_module` `helpers`, no `outside`.
"""
import subprocess
import sys

from contextcloud.indexer import Indexer
from contextcloud.store import Store

QUEUE = "def drain(items):\n    return list(items)\n"
OS = "def nothing():\n    return None\n"
HELPERS = "def twice(x):\n    return 2 * x\n"
MAIN = ("import os\nimport queue\nimport helpers\n\n"
        "waiting = queue.Queue()\nwaiting.put(1)\nprint(queue.drain([1]))\nprint(os.getcwd())\nhelpers.twice(2)\n")


def indexed(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    for name, text in (("queue.py", QUEUE), ("os.py", OS), ("helpers.py", HELPERS), ("main.py", MAIN)):
        (root / name).write_text(text)
    store = Store(tmp_path / "index.sqlite")
    Indexer(root, store).index_all()
    rows = {}
    for kind, line, name, target, module, resolution, outside, note in store.db.execute(
            "SELECT kind, line, name, target, target_module, resolution, outside, note FROM edges"
            " WHERE tier = 'saved' AND file = 'main.py' AND kind IN ('calls', 'imports')"):
        rows[(kind, line, name)] = {"target": target, "module": module, "resolution": resolution, "outside": outside,
                                    "note": note}
    store.close()
    return root, rows


def test_python_runs_the_workspace_module_from_the_root(tmp_path):
    """What the certified answers must match: `python main.py` imports the workspace's queue.py, whose module has no
    Queue, and keeps the interpreter's own os."""
    root = tmp_path / "ws"
    root.mkdir()
    (root / "queue.py").write_text(QUEUE)
    (root / "os.py").write_text(OS)
    (root / "probe.py").write_text("import os, queue\nprint(queue.__file__)\nprint(hasattr(queue, 'Queue'), "
                                   "hasattr(os, 'getcwd'))\n")
    out = subprocess.run([sys.executable, "probe.py"], cwd=root, capture_output=True, text=True, check=True).stdout
    lines = out.splitlines()
    assert lines[0].endswith("ws/queue.py")
    assert lines[1] == "False True"


def test_calls_into_a_shadowed_module_are_unknown_with_the_reason(tmp_path):
    _root, rows = indexed(tmp_path)
    for key in (("calls", 5, "queue.Queue"), ("calls", 6, "waiting.put"), ("imports", 2, "queue")):
        row = rows[key]
        assert row["resolution"] == "unknown", (key, row)
        assert row["target"] is None and row["module"] is None, (key, row)
        assert row["note"].startswith("shadowed: raw queue"), (key, row)
        assert "queue.py" in row["note"], (key, row)
    drain = rows[("calls", 7, "queue.drain")]
    assert drain["resolution"] == "unknown" and drain["note"].startswith("shadowed: "), drain


def test_jedi_definition_outside_is_never_credited_to_the_workspace(tmp_path):
    _root, rows = indexed(tmp_path)
    put = rows[("calls", 6, "waiting.put")]
    assert put["outside"] == "stdlib", put


def test_preloaded_module_and_own_module_keep_their_answers(tmp_path):
    _root, rows = indexed(tmp_path)
    getcwd = rows[("calls", 8, "os.getcwd")]
    assert getcwd == {"target": "os.getcwd", "module": "os", "resolution": "semantic", "outside": "stdlib", "note": None}
    printed = rows[("calls", 7, "print")]
    assert printed["target"] == "builtins.print" and printed["resolution"] == "semantic" and printed["outside"] == "stdlib"
    twice = rows[("calls", 9, "helpers.twice")]
    assert twice == {"target": "helpers.twice", "module": "helpers", "resolution": "semantic", "outside": None,
                     "note": None}


def test_the_reproduction_passes(tmp_path):
    root = tmp_path / "repro"
    root.mkdir()
    (root / "queue.py").write_text(
        '"""The project\'s own job queue, which shares the standard library\'s name."""\n\n\n'
        "def drain(items):\n    return list(items)\n"
    )
    (root / "main.py").write_text(
        "import queue\n\nwaiting = queue.Queue()\nwaiting.put(1)\nprint(queue.drain([1]))\n"
    )
    store = Store(tmp_path / "repro.sqlite")
    try:
        Indexer(root, store).index_all()
        store.db.commit()
        rows = store.db.execute(
            "SELECT e.line, e.name, e.target, e.target_module, e.resolution, e.outside, e.note FROM edges e"
            " WHERE e.tier = 'saved' AND e.file = 'main.py' AND e.kind = 'calls' ORDER BY e.line").fetchall()
        symbols = {row[0] for row in store.db.execute("SELECT symbol FROM symbols WHERE tier = 'saved'")}
        modules = {row[0] for row in store.db.execute("SELECT module FROM files WHERE tier = 'saved'")}
        wrong = []
        for line, name, target, module, resolution, outside, note in rows:
            if resolution == "semantic" and module in modules and target not in symbols and outside is None:
                wrong.append((line, name, f"certified as {target} in the workspace's module, which defines no such symbol"))
            elif resolution == "semantic" and target and target.split(".", 1)[0] in modules and target not in symbols:
                wrong.append((line, name, f"certified as {target}, though the workspace's own module of that name runs"))
            elif name.startswith("queue.") and not (note or "").startswith("shadowed: "):
                wrong.append((line, name, "is unknown without saying the workspace's queue.py shadows the module read"))
    finally:
        store.close()
    assert wrong == []
