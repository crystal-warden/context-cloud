"""The relational solver (derive.py) against the reference: the same rounds over SQL rows and over Python dictionaries
give the same value_calls rows, witnesses and detail texts included (docs/value-flow.md, "The relational solver")."""
import json
import os
import shutil
from collections import defaultdict
from pathlib import Path

import pytest

from contextcloud import derive, valueflow
from contextcloud.indexer import Indexer
from contextcloud.store import Store

PROBES = Path(__file__).resolve().parent / "data" / "value_flow"
CASES = ["container_nested", "object_in_container", "passthrough_thread_args", "escape_star_import_rebinds",
         "source_decorator", "object_patch_target_isolated", "escape_exec_name_made_late", "with_enter_returns_self"]


def _inputs(tmp_path: Path, case: str):
    root = tmp_path / "repo"
    shutil.copytree(PROBES / case / "repo", root)
    store = Store(tmp_path / "index.sqlite")
    os.environ["CONTEXTCLOUD_VALUEFLOW"] = "0"
    try:
        Indexer(root, store).index_all()
    finally:
        del os.environ["CONTEXTCLOUD_VALUEFLOW"]
    db = store.db
    facts, _skipped = valueflow._facts_for(db, root, "saved")
    calls = defaultdict(list)
    for file, line, col, target, resolution, candidates, raw in db.execute(
            "SELECT file, line, col, target, resolution, candidates, raw_target FROM edges"
            " WHERE tier = 'saved' AND kind = 'calls' AND col IS NOT NULL"):
        calls[(file, line, col)].append((target, resolution, json.loads(candidates or "[]"), raw))
    decorators = {(f, l, c): (t, r) for f, l, c, t, r in db.execute(
        "SELECT file, line, col, target, resolution FROM edges WHERE tier = 'saved' AND kind = 'decorated_by'")}
    inherits = defaultdict(list)
    for subject, target in db.execute("SELECT subject, target FROM edges WHERE tier = 'saved' AND kind = 'inherits'"
                                      " AND resolution = 'semantic' AND target IS NOT NULL"):
        inherits[subject].append(target)
    store.close()
    return facts, calls, decorators, inherits


def _rows(solver):
    solver.solve()
    return sorted(valueflow._rows(solver, "saved")), sorted(solver.derived_values()), sorted(solver.derived_gaps())


@pytest.mark.parametrize("case", CASES)
def test_the_sql_rounds_equal_the_python_rounds(tmp_path, case):
    inputs = _inputs(tmp_path, case)
    reference = _rows(derive.RoundSolver(*inputs))
    assert reference[0], "the case has calls through a value"
    assert _rows(derive.RelSolver(*inputs)) == reference


def test_duckdb_runs_the_same_text(tmp_path):
    pytest.importorskip("duckdb")
    inputs = _inputs(tmp_path, "container_nested")
    reference = _rows(derive.RoundSolver(*inputs))
    os.environ["CONTEXTCLOUD_ENGINE"] = "duckdb"
    try:
        assert _rows(derive.RelSolver(*inputs)) == reference
    finally:
        del os.environ["CONTEXTCLOUD_ENGINE"]


def test_the_relational_solver_is_the_solver_and_the_worklist_is_retired(tmp_path, monkeypatch):
    """The SQL rounds are the default solver, the Python rounds remain available as the reference oracle,
    and the retired worklist solver raises NotImplementedError."""
    inputs = _inputs(tmp_path, "object_in_container")
    monkeypatch.delenv("CONTEXTCLOUD_VALUEFLOW", raising=False)
    assert type(valueflow.make_solver(*inputs)) is derive.RelSolver
    monkeypatch.setenv("CONTEXTCLOUD_VALUEFLOW", "python")
    assert type(valueflow.make_solver(*inputs)) is derive.RoundSolver
    with pytest.raises(NotImplementedError):
        valueflow.Solver(*inputs).solve()
    assert _rows(derive.RoundSolver(*inputs))[0] == _rows(derive.RelSolver(*inputs))[0]

def test_a_pass_through_carrier_is_named_the_same_in_every_solve(tmp_path):
    """A function handed to pytest.raises reaches the escape through a carrier holder; its name once held the
    constraint's address in memory, so two solves of the same facts named the same rows differently (step 4's parity,
    pyjwt). Both stores, solved twice each, now derive the same values and escape flows."""
    root = tmp_path / "probe"
    (root / "repo").mkdir(parents=True)
    (root / "repo" / "test_app.py").write_text(
        "import pytest\n\n\ndef boom():\n    raise ValueError\n\n\ndef test_boom():\n"
        "    pytest.raises(ValueError, boom)\n    pytest.raises(ValueError, lambda: boom())\n")
    global PROBES
    saved, PROBES = PROBES, root.parent
    try:
        inputs = _inputs(tmp_path / "work", "probe")
    finally:
        PROBES = saved
    seen = set()
    for cls in (derive.RoundSolver, derive.RelSolver, derive.RoundSolver, derive.RelSolver):
        s = cls(*inputs)
        s.solve()
        found = (json.dumps(sorted(json.dumps(r, default=str) for r in s.derived_values())),
                 json.dumps(sorted(json.dumps([a, b, c]) for a, b, c in s.escape_edges)))
        assert "tmp:sinkfns:" in found[1] or (s.lattice and "tmp:" in found[1])
        seen.add(found)
    assert len(seen) == 1
