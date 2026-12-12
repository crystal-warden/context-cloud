# SPDX-License-Identifier: Apache-2.0
"""An engine disagreement in the reach of a `no` is one more possible edge, not a blanket `unknown` (cli._widen).

The other engine's target at the call site joins the walk at `unknown`, the walk goes on from it with every rule it has,
and the call sites of the new reach are cross checked too, until a round adds nothing. A function outside the final
closure reads `no`, one inside reads `unknown`. Each case says which rule it holds."""
import json
from pathlib import Path

from contextcloud import cli
from contextcloud.edge_evidence import record_scip
from contextcloud.engines.pyrefly import Answer, Target
from contextcloud.indexer import Indexer
from contextcloud.store import Store

PAYMENTS = "def charge(total):\n    return total\n\n\ndef refund(total):\n    return -total\n"
TOOLS = ("from payments import charge\n\n\n"
         "def a(total):\n    return total\n\n\n"
         "def b(total):\n    return c(total)\n\n\n"
         "def c(total):\n    return total\n\n\n"
         "def d(total):\n    return charge(total)\n")
SAFE = ("from tools import a\n\n\n"
        "def helper(total):\n    return a(total)\n\n\n"
        "def entry(total):\n    return helper(total)\n")
HELPER_CALL = ("safe.py", 5, 11)        # helper -> tools.a
ENTRY_CALL = ("safe.py", 9, 11)         # entry -> safe.helper
B_CALL = ("tools.py", 9, 11)            # tools.b -> tools.c
D_CALL = ("tools.py", 17, 11)           # tools.d -> payments.charge


def definite(target, file, line):
    return {"status": "definite", "targets": [Target(target, file, line, "function")]}


class Recorded:
    """An engine whose answers are recorded: {(file, line, col): Answer fields}."""
    name = "pyrefly"
    version = "pyrefly 1.4.0 (recorded)"
    snapshot = 7
    reason = None
    available = True

    def __init__(self, answers):
        self.answers = dict(answers)

    def resolve_calls(self, file, sites):
        return [Answer(file, line, col, **self.answers.get((file, line, col), {"status": "unavailable", "why": "no reply"}))
                for line, col in sites]

    def set_buffer(self, file, text):
        return True

    def drop_buffer(self, file):
        pass

    def saved(self, changed=(), deleted=(), created=()):
        return True

    def close(self):
        pass


AGREEING = {ENTRY_CALL: definite("safe.helper", "safe.py", 4), HELPER_CALL: definite("tools.a", "tools.py", 4),
            B_CALL: definite("tools.c", "tools.py", 12), D_CALL: definite("payments.charge", "payments.py", 1)}


def build(tmp_path: Path, monkeypatch, answers) -> tuple:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    root = tmp_path / "ws"
    root.mkdir()
    (root / "payments.py").write_text(PAYMENTS)
    (root / "tools.py").write_text(TOOLS)
    (root / "safe.py").write_text(SAFE)
    index = tmp_path / "index.sqlite"
    store = Store(index)
    Indexer(root, store, evidence=[Recorded({**AGREEING, **answers})]).index_all()
    store.db.commit()
    return root, index, store


def reaches(capsys, index, fn, protected, reverse=False):
    argv = ["reaches", fn, "--protected", protected, "--index", str(index), "--json"] + (["--reverse"] if reverse else [])
    code = cli.main(argv)
    captured = capsys.readouterr()
    assert code == 0, captured.err
    return json.loads(captured.out)


def test_the_control_reads_no_with_every_engine_agreeing(tmp_path, monkeypatch, capsys):
    _, index, store = build(tmp_path, monkeypatch, {})
    out = reaches(capsys, index, "safe.entry", "payments.charge")
    assert out["certainty"] == "no" and out["engines_disagree"] == 0 and out["engines_agree"] == 1
    assert "disagreement_edges" not in out and "disagreements_absorbed" not in out
    assert out["widening_rules"] == cli.WIDENING_RULES      # every `no` says which rules reached it
    store.close()


def test_a_disagreement_whose_target_reaches_protected_code_reads_unknown(tmp_path, monkeypatch, capsys):
    # The other target, tools.d, is not in the reach on the graph without the widening, and it calls the protected
    # function: dropping the disagreement because its target "does not reach" would read `no`.
    _, index, store = build(tmp_path, monkeypatch, {HELPER_CALL: definite("tools.d", "tools.py", 16)})
    out = reaches(capsys, index, "safe.entry", "payments.charge")
    assert out["certainty"] == "unknown" and out["reason"] == "engine_disagreement"
    assert out["disagreement_edges"] == {"added": 1, "by_engine": {"pyrefly": 1}, "rounds": 1}
    assert out["engines_disagree"] == 1
    store.close()


def test_a_disagreement_whose_target_is_protected_reads_unknown(tmp_path, monkeypatch, capsys):
    _, index, store = build(tmp_path, monkeypatch, {HELPER_CALL: definite("payments.charge", "payments.py", 1)})
    out = reaches(capsys, index, "safe.entry", "payments.charge")
    assert out["certainty"] == "unknown" and out["reason"] == "engine_disagreement"
    store.close()


def test_a_disagreement_that_leads_nowhere_near_protected_code_reads_no(tmp_path, monkeypatch, capsys):
    _, index, store = build(tmp_path, monkeypatch, {HELPER_CALL: definite("tools.c", "tools.py", 12)})
    out = reaches(capsys, index, "safe.entry", "payments.charge")
    assert out["certainty"] == "no" and out["reason"] is None
    assert out["disagreements_absorbed"] is True
    assert out["widening_rules"] == cli.WIDENING_RULES == 8
    assert out["disagreement_edges"] == {"added": 1, "by_engine": {"pyrefly": 1}, "rounds": 1}
    # the disagreement is kept: the engine disagrees, and it is not counted as agreeing with the `no`
    assert out["engines_disagree"] == 1 and out["engines_agree"] == 0
    assert out["engines"] == [{"engine": "pyrefly", "verdict": "disagree", "edges": [
        {"caller": "safe.helper", "call": "tools.a", "file": "safe.py", "line": 5, "col": 11, "target": "tools.c"}]}]
    assert out["functions_in_reach"] == 4          # entry, helper, tools.a and the added tools.c
    store.close()


def test_a_chain_of_two_disagreements_is_followed_to_protected_code(tmp_path, monkeypatch, capsys):
    # Round one adds tools.b. Only a cross check of tools.b's own call site finds the second disagreement, to tools.d,
    # which calls the protected function. Cross checking once reads `no`.
    _, index, store = build(tmp_path, monkeypatch, {HELPER_CALL: definite("tools.b", "tools.py", 8),
                                                    B_CALL: definite("tools.d", "tools.py", 16)})
    out = reaches(capsys, index, "safe.entry", "payments.charge")
    assert out["certainty"] == "unknown" and out["reason"] == "engine_disagreement"
    assert out["disagreement_edges"] == {"added": 2, "by_engine": {"pyrefly": 2}, "rounds": 2}
    store.close()


def test_a_chain_of_two_disagreements_that_stays_clear_reads_no(tmp_path, monkeypatch, capsys):
    _, index, store = build(tmp_path, monkeypatch, {HELPER_CALL: definite("tools.b", "tools.py", 8),
                                                    B_CALL: definite("tools.a", "tools.py", 4)})
    out = reaches(capsys, index, "safe.entry", "payments.charge")
    assert out["certainty"] == "no" and out["disagreements_absorbed"] is True
    assert out["disagreement_edges"] == {"added": 2, "by_engine": {"pyrefly": 2}, "rounds": 2}
    store.close()


def test_a_disagreement_that_makes_a_cycle_ends_and_reads_no(tmp_path, monkeypatch, capsys):
    # helper -> tools.b by the engine, tools.b -> safe.helper by the engine: a cycle through both added edges
    _, index, store = build(tmp_path, monkeypatch, {HELPER_CALL: definite("tools.b", "tools.py", 8),
                                                    B_CALL: definite("safe.entry", "safe.py", 8)})
    out = reaches(capsys, index, "safe.entry", "payments.charge")
    assert out["certainty"] == "no" and out["disagreements_absorbed"] is True
    assert out["disagreement_edges"] == {"added": 2, "by_engine": {"pyrefly": 2}, "rounds": 2}
    store.close()


def test_a_cycle_that_also_leaves_for_protected_code_reads_unknown(tmp_path, monkeypatch, capsys):
    _, index, store = build(tmp_path, monkeypatch, {HELPER_CALL: definite("tools.b", "tools.py", 8),
                                                    B_CALL: definite("safe.entry", "safe.py", 8),
                                                    ENTRY_CALL: definite("tools.d", "tools.py", 16)})
    out = reaches(capsys, index, "safe.entry", "payments.charge")
    assert out["certainty"] == "unknown" and out["reason"] == "engine_disagreement"
    store.close()


def test_a_target_the_index_does_not_hold_reads_unknown(tmp_path, monkeypatch, capsys):
    _, index, store = build(tmp_path, monkeypatch, {HELPER_CALL: definite("tools.gone", "tools.py", 30)})
    out = reaches(capsys, index, "safe.entry", "payments.charge")
    assert out["certainty"] == "unknown" and out["reason"] == "engine_disagreement"
    store.close()


def test_agreement_on_the_widened_closure_counts_only_engines_that_agree_at_every_site(tmp_path, monkeypatch, capsys):
    # scip-python agrees at every site of the final closure, Pyrefly's disagreement is absorbed: one agreeing engine
    root, index, store = build(tmp_path, monkeypatch, {HELPER_CALL: definite("tools.c", "tools.py", 12)})
    record_scip(store.db, root, [
        {"file": "safe.py", "line": 9, "col": 11, "callee": "safe.helper", "definite": True, "called": True},
        {"file": "safe.py", "line": 5, "col": 11, "callee": "tools.a", "definite": True, "called": True},
    ], "scip-python 0.6.8")
    store.db.commit()
    out = reaches(capsys, index, "safe.entry", "payments.charge")
    assert out["certainty"] == "no" and out["engines_agree"] == 1 and out["engines_disagree"] == 1
    assert [(e["engine"], e["verdict"]) for e in out["engines"]] == [("pyrefly", "disagree"), ("scip-python", "agree")]
    store.close()


def test_reverse_a_disagreement_in_the_protected_reach_reaches_the_other_target(tmp_path, monkeypatch, capsys):
    # protected safe.helper calls tools.a; the engine says tools.c. Asked whether it reaches tools.c: `unknown`.
    _, index, store = build(tmp_path, monkeypatch, {HELPER_CALL: definite("tools.c", "tools.py", 12)})
    out = reaches(capsys, index, "tools.c", "safe.helper", reverse=True)
    assert out["certainty"] == "unknown" and out["reason"] == "engine_disagreement"
    assert out["disagreement_edges"]["added"] == 1
    # tools.d is outside the widened closure: `no`, with the disagreement absorbed
    out = reaches(capsys, index, "tools.d", "safe.helper", reverse=True)
    assert out["certainty"] == "no" and out["disagreements_absorbed"] is True
    store.close()


def test_reverse_a_chain_of_two_disagreements_is_followed(tmp_path, monkeypatch, capsys):
    _, index, store = build(tmp_path, monkeypatch, {HELPER_CALL: definite("tools.b", "tools.py", 8),
                                                    B_CALL: definite("tools.d", "tools.py", 16)})
    out = reaches(capsys, index, "tools.d", "safe.helper", reverse=True)
    assert out["certainty"] == "unknown" and out["reason"] == "engine_disagreement"
    assert out["disagreement_edges"]["rounds"] == 2
    store.close()


def test_the_plain_answer_names_an_absorbed_disagreement(tmp_path, monkeypatch, capsys):
    _, index, store = build(tmp_path, monkeypatch, {HELPER_CALL: definite("tools.c", "tools.py", 12)})
    assert cli.main(["reaches", "safe.entry", "--protected", "payments.charge", "--index", str(index)]) == 0
    plain = capsys.readouterr().out
    assert "reaches  no" in plain and "disagreeing engines: Pyrefly" in plain and "1 edge in all" in " ".join(plain.split())
    store.close()


def test_a_target_that_names_only_a_module_reads_unknown(tmp_path, monkeypatch, capsys):
    """The review's module target fixture. A module is not a function, method or class, so the walk cannot follow it,
    even though functions of the index start with its name. Here it is the module that holds the protected function."""
    _, index, store = build(tmp_path, monkeypatch, {HELPER_CALL: definite("payments", "payments.py", 1)})
    out = reaches(capsys, index, "safe.entry", "payments.charge")
    assert out["certainty"] == "unknown" and out["reason"] == "engine_disagreement"
    out = reaches(capsys, index, "tools.c", "safe.helper", reverse=True)
    assert out["certainty"] == "unknown" and out["reason"] == "engine_disagreement"
    store.close()


def test_the_json_guide_names_the_current_widening_rules_version():
    from pathlib import Path
    guide = (Path(__file__).resolve().parent.parent / "docs" / "cli-json.md").read_text(encoding="utf-8")
    assert f"({cli.WIDENING_RULES} now)" in guide
