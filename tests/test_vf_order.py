"""The reference solver's rows do not depend on the order anything ran in (docs/value-flow.md, "The lattice semantics"):
the facts, the calls, every round's buffers and the order the holders' rules fire in are shuffled, and every value, gap,
escape flow and value_calls row is the same. Cases past MAX_VALUES make holders MANY."""
import json
import os
import random
import shutil
from collections import defaultdict
from pathlib import Path

import pytest

from contextcloud import derive, valueflow
from contextcloud.indexer import Indexer
from contextcloud.store import Store

PROBES = Path(__file__).resolve().parent / "data" / "value_flow"
CASES = sorted(p.name for p in PROBES.iterdir() if (p / "repo").is_dir())


def _index(root: Path, path: Path):
    store = Store(path)
    os.environ["CONTEXTCLOUD_VALUEFLOW"] = "0"
    try:
        Indexer(root, store).index_all()
    finally:
        del os.environ["CONTEXTCLOUD_VALUEFLOW"]
    db = store.db
    facts, _ = valueflow._facts_for(db, root, "saved")
    calls = defaultdict(list)
    for file, line, col, target, resolution, candidates, raw in db.execute(
            "SELECT file, line, col, target, resolution, candidates, raw_target FROM edges WHERE tier = 'saved'"
            " AND kind = 'calls' AND col IS NOT NULL"):
        calls[(file, line, col)].append((target, resolution, json.loads(candidates or "[]"), raw))
    decorators = {(f, l, c): (t, r) for f, l, c, t, r in db.execute(
        "SELECT file, line, col, target, resolution FROM edges WHERE tier = 'saved' AND kind = 'decorated_by'")}
    inherits = defaultdict(list)
    for subject, target in db.execute("SELECT subject, target FROM edges WHERE tier = 'saved' AND kind = 'inherits'"
                                      " AND resolution = 'semantic' AND target IS NOT NULL"):
        inherits[subject].append(target)
    store.close()
    return facts, calls, decorators, inherits


def _shuffled(inputs, seed):
    rnd = random.Random(seed)
    facts, calls, decorators, inherits = inputs
    f2 = {}
    for file in rnd.sample(sorted(facts), len(facts)):
        g = {}
        for k in rnd.sample(list(facts[file]), len(facts[file])):
            v = facts[file][k]
            if isinstance(v, list):
                v = list(v)
                rnd.shuffle(v)
            elif isinstance(v, dict):
                v = {kk: v[kk] for kk in rnd.sample(list(v), len(v))}
            g[k] = v
        f2[file] = g
    c2 = defaultdict(list)
    for k in rnd.sample(list(calls), len(calls)):
        c2[k] = rnd.sample(calls[k], len(calls[k]))
    d2 = {k: decorators[k] for k in rnd.sample(list(decorators), len(decorators))}
    i2 = defaultdict(list)
    for k in rnd.sample(list(inherits), len(inherits)):
        i2[k] = rnd.sample(inherits[k], len(inherits[k]))
    return f2, c2, d2, i2


def _tables(solver):
    solver.solve()
    return (sorted(solver.derived_values(), key=repr), sorted(solver.derived_gaps(), key=repr),
            sorted({(s, e, json.dumps(st)) for s, e, st in solver.escape_edges}),
            sorted(valueflow._rows(solver, "saved"), key=repr))


def _many_cases(root: Path, which: str) -> None:
    root.mkdir(parents=True)
    lines = [f"def f{i}():\n    return {i}\n" for i in range(130)]
    if which == "a":
        lines += ["class C:\n    def go(self):\n        return 1\n"]
        lines += [f"x = f{i}" for i in range(60)] + [f"y = f{i}" for i in range(60, 120)]
        lines += ["h = x\nh = y\nr = h()\nbox = [h]\nz = box[0]\nw = z()\n",
                  "class D:\n    def __init__(self):\n        self.fn = h\n    def run(self):\n        return self.fn()\n",
                  "d = D()\nv = d.fn\nu = v()\nsmall = x\nt = small()\n"]
    else:
        lines += ["big = []"] + [f"big.append(f{i})" for i in range(120)]
        lines += ["e = big[0]\nq = e()\nfor item in big:\n    item()\n", "m1 = [f1, f2]\nm2 = [m1, big]\nn = m2[1]\no = n[0]\n"]
    (root / "m.py").write_text("\n".join(lines) + "\n")


def _check(tmp_path, root, stores=(derive.RoundSolver, derive.RelSolver)):
    inputs = _index(root, tmp_path / "index.sqlite")
    base = _tables(derive.RoundSolver(*inputs))
    for cls in stores:
        assert _tables(cls(*inputs)) == base
        for seed in (1, 2):
            assert _tables(cls(*_shuffled(inputs, seed), shuffle=seed)) == base, (cls.__name__, seed)
    return base


@pytest.mark.parametrize("case", CASES)
def test_the_rows_of_a_probe_do_not_depend_on_the_order(tmp_path, case):
    root = tmp_path / "repo"
    shutil.copytree(PROBES / case / "repo", root)
    _check(tmp_path, root, (derive.RoundSolver,))


@pytest.mark.parametrize("which", ["a", "b"])
def test_holders_past_the_cap_are_many_whatever_the_order(tmp_path, which):
    root = tmp_path / "repo"
    _many_cases(root, which)
    values, gaps, _esc, _rows = _check(tmp_path, root)
    many = {g[0] for g in gaps if g[2] == derive.MANY_DETAIL and g[3] is None}
    assert many and not any(v[0] in many for v in values)       # a MANY holder keeps no value


def test_the_legacy_cap_is_still_there(tmp_path):
    root = tmp_path / "repo"
    _many_cases(root, "a")
    inputs = _index(root, tmp_path / "index.sqlite")
    solver = derive.RoundSolver(*inputs, semantics="legacy")
    solver.solve()
    held = defaultdict(int)
    for v in solver.derived_values():
        held[v[0]] += 1
    assert held["var:m.h"] == 100
