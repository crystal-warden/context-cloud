"""Value flow (valueflow.py, docs/value-flow.md): calls through a value answered with their certainty and witness, by
lookup, and nothing the call graph answered changed."""
import json
import os
import sqlite3
from pathlib import Path

from contextcloud import valueflow
from contextcloud.indexer import Indexer
from contextcloud.store import Store

APP = '''
import functools

def charge(n):
    return n

def refund(n):
    return -n

def call_with_retry(fn, n=3):
    return fn(n)

class Job:
    def __init__(self, cb):
        self.cb = cb

    def run(self):
        return self.cb(1)

TABLE = {"pay": charge}

def main(kind):
    call_with_retry(charge)
    Job(refund).run()
    TABLE["pay"](2)
    TABLE[kind](3)
    p = functools.partial(charge, 4)
    return p()
'''


def index(tmp_path: Path, files: dict, value_flow: bool = True) -> Store:
    root = tmp_path / "repo"
    root.mkdir(exist_ok=True)
    for name, text in files.items():
        (root / name).write_text(text)
    old = os.environ.get("CONTEXTCLOUD_VALUEFLOW")
    os.environ["CONTEXTCLOUD_VALUEFLOW"] = "1" if value_flow else "0"
    try:
        store = Store(tmp_path / ("on.sqlite" if value_flow else "off.sqlite"))
        Indexer(root, store).index_all()
        store.db.commit()
    finally:
        if old is None:
            del os.environ["CONTEXTCLOUD_VALUEFLOW"]
        else:
            os.environ["CONTEXTCLOUD_VALUEFLOW"] = old
    return store


def rows(store: Store) -> dict:
    out = {}
    for callee, certainty, reason, targets in store.db.execute(
            "SELECT callee, certainty, reason, targets FROM value_calls WHERE tier = 'saved'"):
        out[callee] = (certainty, reason, sorted(t["target"] for t in json.loads(targets)))
    return out


def test_the_design_cases_answer(tmp_path):
    store = index(tmp_path, {"app.py": APP})
    found = rows(store)
    assert found["fn"] == ("certain", "none", ["app.charge"])
    assert found["self.cb"] == ("certain", "none", ["app.refund"])
    assert found["TABLE['pay']"] == ("certain", "none", ["app.charge"])
    # a computed index reads every element of a container whose stores are all seen, certain
    assert found["TABLE[kind]"] == ("certain", "none", ["app.charge"])
    assert found["p"][0] == "certain" and found["p"][2] == ["app.charge"]


def test_a_witness_follows_the_flows_with_file_and_line(tmp_path):
    store = index(tmp_path, {"app.py": APP})
    (targets,) = store.db.execute("SELECT targets FROM value_calls WHERE callee = 'self.cb'").fetchone()
    steps = json.loads(targets)[0]["witness"]
    kinds = [s["kind"] for s in steps]
    assert kinds[0] == "source" and "argument" in kinds and "attribute store" in kinds and kinds[-1] == "attribute load"
    assert all(s["file"] == "app.py" and s["line"] > 0 for s in steps)


def test_the_call_graph_is_unchanged(tmp_path):
    on = index(tmp_path, {"app.py": APP}, value_flow=True)
    off = index(tmp_path, {"app.py": APP}, value_flow=False)
    for table in ("edges", "symbols", "flows"):
        query = f"SELECT * FROM {table} ORDER BY 1, 2, 3, 4, 5, 6"
        a = [r[:2] + r[3:] for r in on.db.execute(query)] if table != "flows" else list(on.db.execute(query))
        b = [r[:2] + r[3:] for r in off.db.execute(query)] if table != "flows" else list(off.db.execute(query))
        assert a == b, table
    assert off.db.execute("SELECT count(*) FROM value_calls").fetchone()[0] == 0


def test_the_answer_is_the_same_when_asked_again(tmp_path):
    store = index(tmp_path, {"app.py": APP})
    first = list(store.db.execute("SELECT * FROM value_calls ORDER BY file, line, col"))
    store.db.execute("DELETE FROM vf_files")
    valueflow.solve(store.db, tmp_path / "repo")
    assert list(store.db.execute("SELECT * FROM value_calls ORDER BY file, line, col")) == first


def test_a_query_is_a_lookup_and_a_path_counts_value_calls(tmp_path):
    store = index(tmp_path, {"app.py": APP})
    flow = valueflow.ValueFlow(store.db)
    line = next(i + 1 for i, text in enumerate(APP.splitlines()) if "return fn(n)" in text)
    site = flow.site("app.py", line, None)
    assert site["answered_by"] == "value flow" and [t["target"] for t in site["targets"]] == ["app.charge"]
    path = flow.on_path("app.Job.run", "app.refund")
    assert path["certainty"] == "certain" and path["path"] == ["app.Job.run", "app.refund"]
    assert path["edges"][0]["by"] == "value flow"
    # a direct call keeps the call graph's own answer
    direct = next(r for r in store.db.execute("SELECT line, col FROM edges WHERE kind = 'calls' AND target ="
                                              " 'app.call_with_retry'"))
    assert flow.site("app.py", direct[0], direct[1])["answered_by"] == "call graph"


def test_an_edit_that_rebinds_the_value_moves_the_answer(tmp_path):
    store = index(tmp_path, {"app.py": APP})
    root = tmp_path / "repo"
    (root / "patch.py").write_text("import app\n\ndef swap():\n    app.TABLE = {}\n")
    Indexer(root, store).sync_saved(["patch.py"])
    store.db.commit()
    assert rows(store)["TABLE['pay']"][0:2] == ("unknown", "rebound_global")


def test_a_file_this_interpreter_cannot_parse_is_left_out_not_guessed(tmp_path):
    store = index(tmp_path, {"app.py": APP, "new.py": "def f(:\n    pass\n"})
    meta = json.loads(store.db.execute("SELECT value FROM meta WHERE key = 'value_flow:saved'").fetchone()[0])
    assert meta["skipped"] == 1 and "new.py" in meta["skipped_files"]


CONTAINERS = '''
import operator

def a():
    return 1

def b():
    return 2

def c():
    return 3

class Holder:
    pass

KEPT = [a]
SHARED = [b]

def wire(holder):
    holder.items = SHARED

def main():
    operator.iadd(KEPT, [c])
    for f in KEPT:
        f()
    for g in SHARED:
        g()
    local = [c]
    for h in local:
        h()
'''


def _solved(tmp_path, text):
    root = tmp_path / "repo"
    root.mkdir(exist_ok=True)
    (root / "app.py").write_text(text)
    store = Store(tmp_path / "c.sqlite")
    os.environ["CONTEXTCLOUD_VALUEFLOW"] = "0"
    try:
        Indexer(root, store).index_all()
    finally:
        del os.environ["CONTEXTCLOUD_VALUEFLOW"]
    db = store.db
    facts, _skipped = valueflow._facts_for(db, root, "saved")
    calls = {}
    for file, line, col, target, resolution, candidates, raw in db.execute(
            "SELECT file, line, col, target, resolution, candidates, raw_target FROM edges"
            " WHERE tier = 'saved' AND kind = 'calls' AND col IS NOT NULL"):
        calls.setdefault((file, line, col), []).append((target, resolution, json.loads(candidates or "[]"), raw))
    solver = valueflow.make_solver(facts, calls, {}, {})
    solver.solve()
    store.close()
    return solver


def test_what_an_escaping_container_holds_escapes_with_it(tmp_path):
    """Containers: a container handed to outside code, or held where code the analysis does not follow can read it,
    makes everything it holds reach an escape (so a reader of an unknown value can be told it may arrive); one that
    stays in the project does not."""
    solver = _solved(tmp_path, CONTAINERS)
    escaped = {valueflow._plain(solver.functions[v[1]]["symbol"]) for name, h in solver.holders.items()
               if name.startswith("esc:") for v in h.values if v[0] == "fn"}
    assert "app.a" in escaped          # KEPT is handed to operator.iadd
    assert "app.b" in escaped          # SHARED is stored as .items of another object
    assert not any(name.startswith("esc:") and ("fn", "app.main.<lambda>", 0) in h.values
                   for name, h in solver.holders.items())


OBJECTS = '''
import copy

def a():
    return 1

def b():
    return 2

class Job:
    def __init__(self, cb):
        self.cb = cb

    def run(self, extra):
        return self.cb()

class Kept:
    def __init__(self, cb):
        self.cb = cb

    def run(self, extra):
        return self.cb()

def main():
    Job(a).run(1)
    kept = Kept(b)
    copy.copy(kept)
    return kept.run(2)
'''


def test_an_object_that_reaches_outside_code_is_not_known_inside_either(tmp_path):
    """Objects: an object handed to outside code (copy.copy here) may have its attributes rebound and its methods
    called with anything; one that stays in the project keeps its certain answers."""
    solver = _solved(tmp_path, OBJECTS)
    escaped = {cls for cls, _family in solver.obj_escaped}
    assert "app.Kept" in escaped and "app.Job" not in escaped
    assert "outside_code" in solver.holders["attr:app.Kept.cb"].gaps
    assert not solver.holders["attr:app.Job.cb"].gaps
    kept_run = next(f for f in solver.functions if f == "app.Kept.run")
    assert kept_run in solver.incomplete and "app.Job.run" not in solver.incomplete
