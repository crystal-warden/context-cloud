"""Evidence per edge and the narrow `contested` status (edge_evidence.py).

No real disagreement exists on main, so most tests use an engine that gives recorded answers: the adapter's own `Answer`
and `Target`, at the positions Context Cloud stores. One test runs the real Pyrefly when it is found.
"""
import json
import sqlite3
from pathlib import Path

import pytest

from contextcloud import answers
from contextcloud.analytics import Analytics
from contextcloud.context import ContextBuilder
from contextcloud.edge_evidence import EvidencePass, configured, contests, record_scip, why_certain
from contextcloud.engines.pyrefly import Answer, Target, find_binary
from contextcloud.events import timeline
from contextcloud.indexer import Indexer
from contextcloud.store import Store

PAYMENTS = "def charge(total):\n    return total\n\n\ndef refund(total):\n    return -total\n"
ORDERS = ("from payments import charge\nimport payments\n\n\ndef checkout(total):\n    charge(total)\n"
          "    payments.refund(total)\n    unknown_thing(total)\n")
CHARGE, REFUND, UNKNOWN = ("orders.py", 6, 4), ("orders.py", 7, 13), ("orders.py", 8, 4)


def definite(target, file, line):
    return {"status": "definite", "targets": [Target(target, file, line, "function")]}


class Recorded:
    """An engine with the adapter's interface whose answers are recorded: {(file, line, col): Answer fields}."""
    name = "pyrefly"
    version = "pyrefly 1.4.0 (recorded)"
    snapshot = 7
    reason = None

    def __init__(self, answers=None, available=True):
        self.answers = dict(answers or {})
        self.available = available
        self.asked, self.buffers, self.saves = [], [], []

    def resolve_calls(self, file, sites):
        self.asked.append(file)
        return [Answer(file, line, col, **self.answers.get((file, line, col), {"status": "unavailable", "why": "no reply"}))
                for line, col in sites]

    def set_buffer(self, file, text):
        self.buffers.append(file)
        return self.available

    def drop_buffer(self, file):
        pass

    def saved(self, changed=(), deleted=(), created=()):
        self.saves.append((list(changed), list(deleted), list(created)))
        return True

    def close(self):
        pass


def repo(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    root.mkdir()
    (root / "payments.py").write_text(PAYMENTS)
    (root / "orders.py").write_text(ORDERS)
    return root


def build(tmp_path: Path, engine) -> tuple:
    root = repo(tmp_path)
    (root / answers.INDEX.parent).mkdir()
    index = root / answers.INDEX
    store = Store(index)
    indexer = Indexer(root, store, evidence=[engine] if engine is not None else ())
    indexer.index_all()
    store.db.commit()
    return root, index, store, indexer


DISAGREES = {CHARGE: definite("payments.refund", "payments.py", 5), REFUND: definite("payments.refund", "payments.py", 5),
             UNKNOWN: definite("payments.charge", "payments.py", 1)}


def test_contested_end_to_end_where_packs_and_mcp(tmp_path):
    root, index, store, indexer = build(tmp_path, Recorded(DISAGREES))
    # Context Cloud's own verdicts are unchanged: certain, certain, unknown
    rows = {r[0]: r[1:] for r in store.db.execute(
        "SELECT line, resolution, target FROM edges WHERE tier = 'saved' AND file = 'orders.py' AND kind = 'calls'")}
    assert rows[6] == ("semantic", "payments.charge") and rows[7] == ("semantic", "payments.refund")
    assert rows[8][0] == "unknown"
    found = contests(store.db, "saved")
    assert [(c["file"], c["line"]) for c in found] == [("orders.py", 6)]    # not the unknown, not the agreeing one
    c = found[0]
    assert c["context_cloud"]["target"] == "payments.charge" and c["context_cloud"]["certainty"] == "semantic"
    assert c["engines"][0]["engine"] == "pyrefly" and c["engines"][0]["target"] == "payments.refund"
    assert not c["engines"][0]["agrees"] and c["trace"] == "orders.py:6"
    assert any(r.startswith("Jedi resolved") for r in c["context_cloud"]["why"])
    assert "contested" in c["note"] and "trace the call at orders.py:6" in c["note"]

    # the MCP tools' `where`
    analytics = Analytics(index, root)
    try:
        answer = analytics.where("payments.charge")
        assert [x["line"] for x in answer["contested"]] == [6]
        assert ("orders.py", 6, "orders.checkout", "semantic") in answer["called_from"]    # still semantic
        assert [x["line"] for x in analytics.where("payments.refund")["contested"]] == [6]   # Pyrefly says it reaches refund
    finally:
        analytics.close()

    # the context pack: the callee, the caller, and the contested caller of the other target
    builder = ContextBuilder(index, root)
    try:
        pack = builder.pack("orders.checkout")
        callee = [i for i in pack.items if i.role == "callee" and i.symbol == "payments.charge"][0]
        assert callee.resolution == "semantic" and callee.contest["trace"] == "orders.py:6"
        text = pack.render()
        assert "[semantic, contested]" in text and "CONTESTED at orders.py:6" in text
        assert "Pyrefly (pyrefly 1.4.0 (recorded)): payments.refund at payments.py:5 (names a different target)" in text
        assert pack.to_dict()["items"][0].get("contest", "absent") is None        # additive: every item has the key
        refund = builder.pack("payments.refund").render()
        assert "Contested calls another engine says reach this" in refund
    finally:
        builder.close()

    # the answers module
    store.close()
    answer = answers.where(root, "payments.charge")
    site = [s for s in answer["calledFrom"] if s["line"] == 6][0]
    assert site["certainty"] == "semantic" and site["contested"]["word"] == "contested"
    assert site["contested"]["engines"][0]["target"] == "payments.refund"
    assert "(contested)" in answers.as_text("where", answer)
    other = answers.where(root, "payments.refund")
    assert [s["line"] for s in other["contestedFrom"]] == [6]
    calls = answers.where(root, "orders.checkout")["calls"]
    assert [s for s in calls if s["line"] == 6][0]["contested"]["contextCloud"] == "payments.charge"
    assert "contested" not in [s for s in calls if s["line"] == 7][0]


@pytest.mark.parametrize("answer", [
    {"status": "none", "why": "any"},
    {"status": "candidates", "targets": [Target("payments.refund", "payments.py", 5, "function"),
                                         Target("payments.charge", "payments.py", 1, "function")]},
    {"status": "unavailable", "why": "timeout"},
    {"status": "definite", "targets": [Target("os.getcwd", "/usr/lib/python3/os.py", 1, "function", outside=True)]},
])
def test_none_candidates_unavailable_and_outside_never_contest(tmp_path, answer):
    root, index, store, indexer = build(tmp_path, Recorded({CHARGE: answer, UNKNOWN: definite("payments.charge", "payments.py", 1)}))
    assert contests(store.db, "saved") == []
    statuses = {r[0]: r[1] for r in store.db.execute(
        "SELECT line, status FROM edge_evidence WHERE file = 'orders.py' AND engine = 'pyrefly'")}
    if answer["status"] == "unavailable":
        assert 6 not in statuses                       # no answer is not recorded, so it is never read as one
    else:
        assert statuses[6] == answer["status"]
    assert statuses[8] == "definite"                   # Context Cloud unknown there: a definite answer upgrades nothing
    assert store.db.execute("SELECT resolution FROM edges WHERE file = 'orders.py' AND line = 8 AND kind = 'calls'"
                            ).fetchone()[0] == "unknown"


def test_an_engine_that_is_down_records_nothing(tmp_path):
    engine = Recorded(DISAGREES, available=False)
    root, index, store, indexer = build(tmp_path, engine)
    assert store.db.execute("SELECT count(*) FROM edge_evidence").fetchone()[0] == 0
    assert engine.asked == [] and contests(store.db, "saved") == []


def test_no_engine_by_default(tmp_path, monkeypatch):
    monkeypatch.delenv("CONTEXTCLOUD_EVIDENCE", raising=False)
    root = repo(tmp_path)
    assert not Indexer(root, Store(tmp_path / "i.sqlite")).evidence.active
    assert configured("pyrefly") == ("pyrefly",) and configured("off") == () and configured("") == ()
    assert configured("pyrefly, unknown-engine") == ("pyrefly",)


def test_a_reindex_replaces_the_rows_and_a_stale_hash_is_not_read(tmp_path):
    engine = Recorded(DISAGREES)
    root, index, store, indexer = build(tmp_path, engine)
    assert len(contests(store.db, "saved")) == 1
    # the engine now agrees; the file is saved: its rows are replaced with the facts
    engine.answers[CHARGE] = definite("payments.charge", "payments.py", 1)
    (root / "orders.py").write_text(ORDERS + "# saved again\n")
    indexer.sync_saved(["orders.py"])
    assert contests(store.db, "saved") == []
    assert engine.saves[-1] == (["orders.py"], [], [])            # the engine was told of the save before it was asked
    # an answer read against other text is never used
    engine.answers[CHARGE] = definite("payments.refund", "payments.py", 5)
    indexer.sync_saved(["orders.py"])
    assert len(contests(store.db, "saved")) == 1
    store.db.execute("UPDATE edge_evidence SET sha256 = 'other text'")
    assert contests(store.db, "saved") == []
    # a deleted file takes its rows with it
    indexer.sync_saved([], ["orders.py"])
    assert store.db.execute("SELECT count(*) FROM edge_evidence WHERE file = 'orders.py'").fetchone()[0] == 0


def test_the_edit_log_records_a_call_becoming_and_ceasing_to_be_contested(tmp_path):
    engine = Recorded({CHARGE: definite("payments.charge", "payments.py", 1)})
    root, index, store, indexer = build(tmp_path, engine)
    engine.answers[CHARGE] = definite("payments.refund", "payments.py", 5)
    (root / "orders.py").write_text(ORDERS + "# one\n")
    indexer.sync_saved(["orders.py"])
    engine.answers[CHARGE] = definite("payments.charge", "payments.py", 1)
    (root / "orders.py").write_text(ORDERS + "# two\n")
    indexer.sync_saved(["orders.py"])
    store.db.commit()
    session = timeline(store.db)["sessions"][-1]
    moves = [(c["direction"], c["target"]) for c in session["certainty_changed"]]
    assert moves == [("contested", "payments.charge"), ("uncontested", "payments.charge")]
    words = [c["words"] for c in session["certainty_changed"]]
    assert words[0] == ("orders.checkout's call to payments.charge is now contested: Pyrefly names payments.refund; "
                        "Context Cloud's answer stays certain")
    assert words[1] == "orders.checkout's call to payments.charge is no longer contested (Pyrefly named payments.refund)"
    assert session["certainty"] == {"less_certain": 0, "more_certain": 0, "reason_only": 0, "contested": 1,
                                    "uncontested": 1}
    assert "1 call became contested" in session["certainty_words"]
    event = [e for e in session["events"] if e["certainty_changed"]][0]
    assert "is now contested: Pyrefly names payments.refund" in event["words"]


def test_the_working_tier_asks_after_resolution_never_in_the_syntax_stage(tmp_path):
    engine = Recorded({CHARGE: definite("payments.charge", "payments.py", 1)})
    root, index, store, indexer = build(tmp_path, engine)
    asked = len(engine.asked)
    buffer = ORDERS + "    charge(1)\n"
    indexer.set_working_syntax("orders.py", buffer)
    assert len(engine.asked) == asked                        # the syntax stage asks no engine
    engine.answers[("orders.py", 9, 4)] = definite("payments.refund", "payments.py", 5)
    indexer.set_working("orders.py", buffer)
    assert engine.buffers[-1] == "orders.py"                  # the buffer's own text was shown to it
    assert [(c["line"], c["tier"]) for c in contests(store.db, "working")] == [(9, "working")]
    assert contests(store.db, "saved") == []                 # the saved tier never sees a buffer's evidence
    indexer.closed("orders.py")
    assert contests(store.db, "working") == []


def test_scip_python_results_import_as_their_own_engine(tmp_path):
    root, index, store, indexer = build(tmp_path, Recorded({CHARGE: definite("payments.charge", "payments.py", 1)}))
    edges = [
        {"file": "orders.py", "line": 6, "col": 4, "callee": "payments.refund", "definite": True, "called": True},
        {"file": "orders.py", "line": 7, "col": 13, "callee": "payments.refund", "definite": True, "called": True},
        {"file": "orders.py", "line": 8, "col": 4, "callee": None, "definite": False, "called": True, "raw": "term x"},
        {"file": "orders.py", "line": 1, "col": 21, "callee": "payments.charge", "definite": True, "called": False},
        {"file": "orders.py", "line": 30, "col": 0, "callee": "payments.charge", "definite": True, "called": True},
    ]
    counts = record_scip(store.db, root, edges, "scip-python 0.6.8", snapshot="commit abc")
    assert counts == {"definite": 2, "candidates": 0, "none": 1, "unmatched": 1}
    c = contests(store.db, "saved")[0]
    assert c["line"] == 6
    assert {a["engine"]: a["agrees"] for a in c["engines"]} == {"pyrefly": True, "scip-python": False}
    assert "scip-python (scip-python 0.6.8) names payments.refund" in c["note"]
    assert "Pyrefly" not in c["note"]                         # an engine that agrees is shown, but contests nothing


def test_a_contested_edge_still_scores_as_semantic(tmp_path):
    root, index, store, indexer = build(tmp_path, Recorded(DISAGREES))
    analytics = Analytics(index, root)
    try:
        edge = [e for e in analytics.edges("saved") if e["kind"] == "calls" and e["line"] == 6][0]
    finally:
        analytics.close()
    assert edge["resolution"] == "semantic" and edge["target"] == "payments.charge"


def test_an_index_made_before_the_table_has_no_contests(tmp_path):
    db = sqlite3.connect(tmp_path / "old.sqlite")
    db.executescript("CREATE TABLE edges (file, tier, kind, line, col, subject, name, target, raw_target, raw_resolution,"
                     " via, via_binding, outside, dist, dist_version, resolution); CREATE TABLE files (file, tier, sha256);")
    assert contests(db, "saved") == []


@pytest.mark.skipif(find_binary() is None, reason="pyrefly not found")
def test_the_real_pyrefly_agrees_on_the_fixture(tmp_path):
    root = repo(tmp_path)
    store = Store(tmp_path / "i.sqlite")
    indexer = Indexer(root, store, evidence=["pyrefly"])
    try:
        indexer.index_all()
        rows = {(r[0], r[1]): r[2:] for r in store.db.execute(
            "SELECT line, col, status, target FROM edge_evidence WHERE file = 'orders.py' AND engine = 'pyrefly'")}
        assert rows[(6, 4)] == ("definite", "payments.charge")
        assert rows[(7, 13)] == ("definite", "payments.refund")
        assert contests(store.db, "saved") == []
        # a buffer: the new call is answered from the buffer's own text, and the saved tier keeps its rows
        indexer.set_working("orders.py", ORDERS + "    payments.charge(2)\n")
        working = {r[0]: r[1:] for r in store.db.execute(
            "SELECT line, status, target FROM edge_evidence WHERE file = 'orders.py' AND tier = 'working'")}
        assert working[9] == ("definite", "payments.charge")
        assert store.db.execute("SELECT count(*) FROM edge_evidence WHERE tier = 'saved' AND line = 9").fetchone()[0] == 0
    finally:
        indexer.evidence.close()


def test_a_save_can_leave_the_engines_for_later_without_logging_a_false_uncontest(tmp_path):
    engine = Recorded(DISAGREES)
    root, index, store, indexer = build(tmp_path, engine)
    (root / "orders.py").write_text(ORDERS + "# one\n")
    result = indexer.sync_saved(["orders.py"], evidence_later=True)
    assert result["evidence_pending"]["saved"] == ["orders.py"]
    assert contests(store.db, "saved") == []                  # withheld until the engine is asked, never wrong
    done = indexer.evidence_after_save([result["evidence_pending"]])
    assert done["files"] == 1 and len(contests(store.db, "saved")) == 1
    store.db.commit()
    moves = [c["direction"] for s in timeline(store.db)["sessions"] for c in s["certainty_changed"]]
    assert "uncontested" not in moves                         # the late answers were not logged as a lifted contest
    assert engine.saves[-1] == (["orders.py"], [], [])


def test_why_certain_names_every_rule_certify_applies():
    # A certain call passed every rule; the reasons a model reads must name each, so a rule added to certify and
    # not here fails this test. overridable and stale are said only when they apply (a parameter receiver, a package).
    from contextcloud import store
    rules = set(store.RULES)              # what certify counts, one entry per rule
    said = {r.split(":")[0] for r in why_certain({"target": "billing.charge", "name": "charge", "via": "param",
                                                   "via_binding": "make.fn", "outside": "package",
                                                   "dist": "x", "dist_version": "1"})}
    assert rules - said == set(), rules - said


ENTRY = ("from orders import checkout\n\n\ndef start(total):\n    return checkout(total)\n\n\n"
         "def idle(total):\n    return total\n")
START_CALL = ("entry.py", 5, 11)


def _run_reaches(capsys, index, fn, protected, as_json=True):
    from contextcloud import cli
    argv = ["reaches", fn, "--protected", protected, "--index", str(index)]
    if as_json:
        argv.append("--json")
    code = cli.main(argv)
    captured = capsys.readouterr()
    assert code == 0, captured.err
    if not as_json:
        return captured.out
    out = json.loads(captured.out)
    files = out.pop("files", None)      # what a `no` rests on (test_cli.py tests it); these tests are about the engines
    assert (files is None) == (out["certainty"] != "no")
    assert files is None or all(set(f) == {"file", "sha256"} for f in files)
    digest = out.pop("index_digest", None)      # and one digest over every indexed file (rules version 7)
    assert (digest is None) == (out["certainty"] != "no")
    rules = out.pop("widening_rules", None)     # every `no` says which widening rules reached it
    assert (rules is None) == (out["certainty"] != "no") and rules in (None, cli.WIDENING_RULES)
    return out


def _make_standin(tmp_path, monkeypatch):
    import stat
    import sys
    standin = Path(__file__).resolve().parent / "pyrefly_standin.py"
    exe = tmp_path / "bin" / "pyrefly"
    exe.parent.mkdir()
    exe.write_text(f"#!/bin/sh\nexec '{sys.executable}' '{standin}' \"$@\"\n")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    for name in ("STANDIN_MODE", "STANDIN_VERSION", "STANDIN_PROTOCOL", "STANDIN_LOG"):
        monkeypatch.delenv(name, raising=False)
    return exe


def test_reaches_pyrefly_standin_agrees_no_answer_and_no_path(tmp_path, monkeypatch, capsys):
    import shutil
    from contextcloud.engines.pyrefly import PyreflyEngine

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    root = tmp_path / "repo"
    shutil.copytree(Path(__file__).resolve().parent.parent / "fixtures" / "cross_file_call" / "repo", root)
    (root / "entry.py").write_text(ENTRY)
    index = tmp_path / "index.sqlite"
    exe = _make_standin(tmp_path, monkeypatch)
    store = Store(index)
    with PyreflyEngine(root, binary=str(exe)) as engine:
        assert engine.available, engine.reason
        indexer = Indexer(root, store, evidence=[engine])
        indexer.index_all()
        store.db.commit()
    store.close()

    # Pyrefly stand-in agrees on the whole path orders.checkout -> payments.charge
    assert _run_reaches(capsys, index, "orders.checkout", "payments.charge") == {
        "command": "reaches",
        "from": "orders.checkout",
        "protected": ["payments.charge"],
        "certainty": "certain",
        "to": "payments.charge",
        "path": ["orders.checkout", "payments.charge"],
        "reason": None,
        "reason_text": None,
        "why_unknown": None,
        "parameter": None,
        "reason_witness": None,
        "direct": [],
        "weakest": None,
        "witness": [
            {"caller": "orders.checkout", "call": "payments.charge", "certainty": "certain", "by": "call graph",
             "file": "orders.py", "line": 7, "col": 4},
        ],
        "engines": [{"engine": "pyrefly", "verdict": "agree", "edges": []}],
        "engines_agree": 1,
        "engines_disagree": 0,
        "unknown_calls_in_reach": None,
        "functions_in_reach": None,
    }

    # Pyrefly stand-in has no reply on entry.py (answers any -> none) and agrees on orders.py
    assert _run_reaches(capsys, index, "entry.start", "payments.charge") == {
        "command": "reaches",
        "from": "entry.start",
        "protected": ["payments.charge"],
        "certainty": "certain",
        "to": "payments.charge",
        "path": ["entry.start", "orders.checkout", "payments.charge"],
        "reason": None,
        "reason_text": None,
        "why_unknown": None,
        "parameter": None,
        "reason_witness": None,
        "direct": [],
        "weakest": None,
        "witness": [
            {"caller": "entry.start", "call": "orders.checkout", "certainty": "certain", "by": "call graph",
             "file": "entry.py", "line": 5, "col": 11},
            {"caller": "orders.checkout", "call": "payments.charge", "certainty": "certain", "by": "call graph",
             "file": "orders.py", "line": 7, "col": 4},
        ],
        "engines": [{"engine": "pyrefly", "verdict": "no_answer", "edges": []}],
        "engines_agree": 0,
        "engines_disagree": 0,
        "unknown_calls_in_reach": None,
        "functions_in_reach": None,
    }

    # No path from entry.idle to payments.charge
    assert _run_reaches(capsys, index, "entry.idle", "payments.charge") == {
        "command": "reaches",
        "from": "entry.idle",
        "protected": ["payments.charge"],
        "certainty": "no",
        "to": None,
        "path": [],
        "reason": None,
        "reason_text": None,
        "why_unknown": None,
        "parameter": None,
        "reason_witness": None,
        "direct": [],
        "weakest": None,
        "witness": [],
        "engines": [],
        "engines_agree": 0,
        "engines_disagree": 0,
        "unknown_calls_in_reach": 0,
        "functions_in_reach": 1,
    }


def test_reaches_multi_edge_agree_disagree_and_plain_text(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    root = repo(tmp_path)
    (root / "entry.py").write_text(ENTRY)
    index = tmp_path / "index.sqlite"
    store = Store(index)
    engine = Recorded({
        START_CALL: definite("orders.checkout", "orders.py", 5),
        CHARGE: definite("payments.charge", "payments.py", 1),
    })
    indexer = Indexer(root, store, evidence=[engine])
    indexer.index_all()
    store.db.commit()

    # One engine agrees on every edge of a two edge path
    expected_witness = [
        {"caller": "entry.start", "call": "orders.checkout", "certainty": "certain", "by": "call graph",
         "file": "entry.py", "line": 5, "col": 11},
        {"caller": "orders.checkout", "call": "payments.charge", "certainty": "certain", "by": "call graph",
         "file": "orders.py", "line": 6, "col": 4},
    ]
    assert _run_reaches(capsys, index, "entry.start", "payments.charge") == {
        "command": "reaches",
        "from": "entry.start",
        "protected": ["payments.charge"],
        "certainty": "certain",
        "to": "payments.charge",
        "path": ["entry.start", "orders.checkout", "payments.charge"],
        "reason": None,
        "reason_text": None,
        "why_unknown": None,
        "parameter": None,
        "reason_witness": None,
        "direct": [],
        "weakest": None,
        "witness": expected_witness,
        "engines": [{"engine": "pyrefly", "verdict": "agree", "edges": []}],
        "engines_agree": 1,
        "engines_disagree": 0,
        "unknown_calls_in_reach": None,
        "functions_in_reach": None,
    }
    plain_agree = _run_reaches(capsys, index, "entry.start", "payments.charge", as_json=False)
    assert "disagreeing engines" not in plain_agree

    # A second engine disagrees on one edge while Pyrefly agrees: both are kept
    record_scip(store.db, root, [
        {"file": "entry.py", "line": 5, "col": 11, "callee": "orders.checkout", "definite": True, "called": True},
        {"file": "orders.py", "line": 6, "col": 4, "callee": "payments.refund", "definite": True, "called": True},
    ], "scip-python 0.6.8")
    store.db.commit()
    assert _run_reaches(capsys, index, "entry.start", "payments.charge") == {
        "command": "reaches",
        "from": "entry.start",
        "protected": ["payments.charge"],
        "certainty": "certain",
        "to": "payments.charge",
        "path": ["entry.start", "orders.checkout", "payments.charge"],
        "reason": None,
        "reason_text": None,
        "why_unknown": None,
        "parameter": None,
        "reason_witness": None,
        "direct": [],
        "weakest": None,
        "witness": expected_witness,
        "engines": [
            {"engine": "pyrefly", "verdict": "agree", "edges": []},
            {"engine": "scip-python", "verdict": "disagree", "edges": [
                {"caller": "orders.checkout", "call": "payments.charge", "file": "orders.py", "line": 6, "col": 4,
                 "target": "payments.refund"},
            ]},
        ],
        "engines_agree": 1,
        "engines_disagree": 1,
        "unknown_calls_in_reach": None,
        "functions_in_reach": None,
    }
    plain_disagree = _run_reaches(capsys, index, "entry.start", "payments.charge", as_json=False)
    assert "disagreeing engines: scip-python" in plain_disagree

    # An engine with an unavailable (unrecorded) edge and an agreeing edge gets no_answer
    engine.answers.pop(START_CALL)
    (root / "entry.py").write_text(ENTRY + "# second pass\n")
    indexer.sync_saved(["entry.py"])
    store.db.commit()
    assert _run_reaches(capsys, index, "entry.start", "payments.charge") == {
        "command": "reaches",
        "from": "entry.start",
        "protected": ["payments.charge"],
        "certainty": "certain",
        "to": "payments.charge",
        "path": ["entry.start", "orders.checkout", "payments.charge"],
        "reason": None,
        "reason_text": None,
        "why_unknown": None,
        "parameter": None,
        "reason_witness": None,
        "direct": [],
        "weakest": None,
        "witness": expected_witness,
        "engines": [
            {"engine": "pyrefly", "verdict": "no_answer", "edges": []},
            {"engine": "scip-python", "verdict": "disagree", "edges": [
                {"caller": "orders.checkout", "call": "payments.charge", "file": "orders.py", "line": 6, "col": 4,
                 "target": "payments.refund"},
            ]},
        ],
        "engines_agree": 0,
        "engines_disagree": 1,
        "unknown_calls_in_reach": None,
        "functions_in_reach": None,
    }
    store.close()


def test_reaches_replaced_file_old_evidence_no_longer_counts(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    root = repo(tmp_path)
    index = tmp_path / "index.sqlite"
    store = Store(index)
    engine = Recorded({CHARGE: definite("payments.charge", "payments.py", 1)})
    indexer = Indexer(root, store, evidence=[engine])
    indexer.index_all()
    store.db.commit()

    base = {
        "command": "reaches",
        "from": "orders.checkout",
        "protected": ["payments.charge"],
        "certainty": "certain",
        "to": "payments.charge",
        "path": ["orders.checkout", "payments.charge"],
        "reason": None,
        "reason_text": None,
        "why_unknown": None,
        "parameter": None,
        "reason_witness": None,
        "direct": [],
        "weakest": None,
        "witness": [
            {"caller": "orders.checkout", "call": "payments.charge", "certainty": "certain", "by": "call graph",
             "file": "orders.py", "line": 6, "col": 4},
        ],
        "unknown_calls_in_reach": None,
        "functions_in_reach": None,
    }
    assert _run_reaches(capsys, index, "orders.checkout", "payments.charge") == {
        **base,
        "engines": [{"engine": "pyrefly", "verdict": "agree", "edges": []}],
        "engines_agree": 1,
        "engines_disagree": 0,
    }

    # Replacing orders.py without engine evidence drops the old rows
    (root / "orders.py").write_text(ORDERS + "# changed\n")
    Indexer(root, store, evidence=()).sync_saved(["orders.py"])
    store.db.commit()
    assert _run_reaches(capsys, index, "orders.checkout", "payments.charge") == {
        **base,
        "engines": [],
        "engines_agree": 0,
        "engines_disagree": 0,
    }

    # Stale hash rows are also ignored (including a disagreement)
    engine.answers[CHARGE] = definite("payments.refund", "payments.py", 5)
    indexer.sync_saved(["orders.py"])
    store.db.commit()
    assert _run_reaches(capsys, index, "orders.checkout", "payments.charge") == {
        **base,
        "engines": [{"engine": "pyrefly", "verdict": "disagree", "edges": [
            {"caller": "orders.checkout", "call": "payments.charge", "file": "orders.py", "line": 6, "col": 4,
             "target": "payments.refund"},
        ]}],
        "engines_agree": 0,
        "engines_disagree": 1,
    }
    store.db.execute("UPDATE edge_evidence SET sha256 = 'stale'")
    store.db.commit()
    assert _run_reaches(capsys, index, "orders.checkout", "payments.charge") == {
        **base,
        "engines": [],
        "engines_agree": 0,
        "engines_disagree": 0,
    }
    store.close()


SAFE = ("from payments import refund\n\n\n"
        "def helper(total):\n    return refund(total)\n\n\n"
        "def entry(total):\n    return helper(total)\n")
SAFE_REFUND = ("safe.py", 5, 11)
SAFE_HELPER = ("safe.py", 9, 11)


def test_reaches_no_reach_engine_disagreement_becomes_unknown(tmp_path, monkeypatch, capsys):
    from contextcloud.cli import REASON_TEXT

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    root = repo(tmp_path)
    (root / "safe.py").write_text(SAFE)
    index = tmp_path / "index.sqlite"
    store = Store(index)
    engine = Recorded({
        SAFE_HELPER: definite("safe.helper", "safe.py", 4),
        SAFE_REFUND: definite("payments.charge", "payments.py", 1),
    })
    Indexer(root, store, evidence=[engine]).index_all()
    store.db.commit()

    assert _run_reaches(capsys, index, "safe.entry", "payments.charge") == {
        "command": "reaches",
        "from": "safe.entry",
        "protected": ["payments.charge"],
        "certainty": "unknown",
        "to": None,
        "path": [],
        "reason": "engine_disagreement",
        "reason_text": REASON_TEXT["engine_disagreement"],
        "why_unknown": None,
        "parameter": None,
        "reason_witness": None,
        "direct": [],
        "weakest": None,
        "witness": [],
        "engines": [
            {"engine": "pyrefly", "verdict": "disagree", "edges": [
                {"caller": "safe.helper", "call": "payments.refund", "file": "safe.py", "line": 5, "col": 11,
                 "target": "payments.charge"},
            ]},
        ],
        "engines_agree": 0,
        "engines_disagree": 1,
        "unknown_calls_in_reach": None,
        "functions_in_reach": None,
        "disagreement_edges": {"added": 1, "by_engine": {"pyrefly": 1}, "rounds": 1},
    }
    plain = _run_reaches(capsys, index, "safe.entry", "payments.charge", as_json=False)
    assert "reaches  unknown" in plain
    assert "engine_disagreement" in plain
    assert "disagreeing engines: Pyrefly" in plain

    # Adding a second engine that agrees keeps the answer unknown and reports both engines
    record_scip(store.db, root, [
        {"file": "safe.py", "line": 9, "col": 11, "callee": "safe.helper", "definite": True, "called": True},
        {"file": "safe.py", "line": 5, "col": 11, "callee": "payments.refund", "definite": True, "called": True},
    ], "scip-python 0.6.8")
    store.db.commit()
    both = _run_reaches(capsys, index, "safe.entry", "payments.charge")
    assert both["certainty"] == "unknown" and both["reason"] == "engine_disagreement"
    assert both["engines_agree"] == 1 and both["engines_disagree"] == 1
    assert both["engines"] == [
        {"engine": "pyrefly", "verdict": "disagree", "edges": [
            {"caller": "safe.helper", "call": "payments.refund", "file": "safe.py", "line": 5, "col": 11,
             "target": "payments.charge"},
        ]},
        {"engine": "scip-python", "verdict": "agree", "edges": []},
    ]
    store.close()


def test_reaches_no_reach_every_engine_agrees_stays_no(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    root = repo(tmp_path)
    (root / "safe.py").write_text(SAFE)
    index = tmp_path / "index.sqlite"
    store = Store(index)
    engine = Recorded({
        SAFE_HELPER: definite("safe.helper", "safe.py", 4),
        SAFE_REFUND: definite("payments.refund", "payments.py", 5),
    })
    Indexer(root, store, evidence=[engine]).index_all()
    record_scip(store.db, root, [
        {"file": "safe.py", "line": 9, "col": 11, "callee": "safe.helper", "definite": True, "called": True},
        {"file": "safe.py", "line": 5, "col": 11, "callee": "payments.refund", "definite": True, "called": True},
    ], "scip-python 0.6.8")
    store.db.commit()

    assert _run_reaches(capsys, index, "safe.entry", "payments.charge") == {
        "command": "reaches",
        "from": "safe.entry",
        "protected": ["payments.charge"],
        "certainty": "no",
        "to": None,
        "path": [],
        "reason": None,
        "reason_text": None,
        "why_unknown": None,
        "parameter": None,
        "reason_witness": None,
        "direct": [],
        "weakest": None,
        "witness": [],
        "engines": [
            {"engine": "pyrefly", "verdict": "agree", "edges": []},
            {"engine": "scip-python", "verdict": "agree", "edges": []},
        ],
        "engines_agree": 2,
        "engines_disagree": 0,
        "unknown_calls_in_reach": 0,
        "functions_in_reach": 3,
    }
    store.close()


def test_reaches_no_reach_outside_target_stays_no(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    root = repo(tmp_path)
    (root / "safe.py").write_text(SAFE)
    index = tmp_path / "index.sqlite"
    store = Store(index)
    engine = Recorded({
        SAFE_HELPER: definite("safe.helper", "safe.py", 4),
        SAFE_REFUND: {
            "status": "definite",
            "targets": [Target("builtins.abs", "/usr/lib/python3/builtins.py", 1, "function", outside=True)],
        },
    })
    Indexer(root, store, evidence=[engine]).index_all()
    store.db.commit()

    assert _run_reaches(capsys, index, "safe.entry", "payments.charge") == {
        "command": "reaches",
        "from": "safe.entry",
        "protected": ["payments.charge"],
        "certainty": "no",
        "to": None,
        "path": [],
        "reason": None,
        "reason_text": None,
        "why_unknown": None,
        "parameter": None,
        "reason_witness": None,
        "direct": [],
        "weakest": None,
        "witness": [],
        "engines": [
            {"engine": "pyrefly", "verdict": "no_answer", "edges": []},
        ],
        "engines_agree": 0,
        "engines_disagree": 0,
        "unknown_calls_in_reach": 0,
        "functions_in_reach": 3,
    }
    store.close()


def test_reaches_no_reach_unknown_site_disagreement(tmp_path, monkeypatch, capsys):
    from contextcloud.cli import REASON_TEXT

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    root = repo(tmp_path)
    (root / "mystery.py").write_text("def entry(total):\n    return mystery_call(total)\n")
    site = ("mystery.py", 2, 11)
    index = tmp_path / "index.sqlite"
    store = Store(index)
    engine = Recorded({site: definite("payments.charge", "payments.py", 1)})
    Indexer(root, store, evidence=[engine]).index_all()
    store.db.commit()

    out = _run_reaches(capsys, index, "mystery.entry", "payments.charge")
    assert out["certainty"] == "unknown"
    assert out["reason"] == "engine_disagreement"
    assert out["reason_text"] == REASON_TEXT["engine_disagreement"]
    assert out["engines_disagree"] == 1
    assert out["engines"] == [
        {"engine": "pyrefly", "verdict": "disagree", "edges": [
            {"caller": "mystery.entry", "call": "mystery_call", "file": "mystery.py", "line": 2, "col": 11,
             "target": "payments.charge"},
        ]},
    ]
    store.close()


def test_reaches_reverse_no_is_checked_across_the_protected_reach(tmp_path, monkeypatch, capsys):
    """`reaches --reverse`: a `no` (no protected function reaches the one asked about) is compared across engines at
    every call site of the protected set's reach, as a forward `no` is across its own reach."""
    from contextcloud import cli
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    root = repo(tmp_path)
    (root / "safe.py").write_text(SAFE)
    index = tmp_path / "index.sqlite"
    store = Store(index)
    engine = Recorded({
        SAFE_HELPER: definite("safe.helper", "safe.py", 4),
        SAFE_REFUND: definite("payments.charge", "payments.py", 1),
    })
    Indexer(root, store, evidence=[engine]).index_all()
    store.db.commit()

    def reverse(fn, protected):
        assert cli.main(["reaches", fn, "--reverse", "--protected", protected, "--index", str(index), "--json"]) == 0
        return json.loads(capsys.readouterr().out)

    out = reverse("payments.charge", "safe.entry")
    assert out["direction"] == "reverse" and out["certainty"] == "unknown" and out["reason"] == "engine_disagreement"
    assert out["engines_disagree"] == 1 and out["engines"][0]["edges"][0]["target"] == "payments.charge"
    found = reverse("payments.refund", "safe.entry")
    assert found["certainty"] == "certain" and found["path"] == ["safe.entry", "safe.helper", "payments.refund"]
    store.close()
