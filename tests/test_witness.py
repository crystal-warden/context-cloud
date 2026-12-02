"""Witnesses (witness.py, falsify.py): the assumptions behind a certified call, with evidence that holds against the index,
and a violation of each that un-certifies the call."""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from contextcloud import falsify, witness as W
from contextcloud.context import ContextBuilder
from contextcloud.edge_evidence import why_certain
from contextcloud.indexer import Indexer
from contextcloud.store import RULES, Store

ROOT = Path(__file__).parent.parent
DATA = Path(__file__).parent / "data" / "witness"
BILLING = "def charge(total):\n    return total\n"
LEDGER = ("class Ledger:\n    def apply(self, n):\n        return n\n\n    def run(self, n):\n        return self.apply(n)\n\n\n"
          "class Sub(Ledger):\n    def other(self):\n        return 1\n")
MAIN = ("import billing\nimport ledger\n\n\ndef pay(total):\n    return billing.charge(total)\n\n\n"
        "def post(obj: ledger.Ledger, n):\n    return obj.apply(n)\n")


def build(tmp_path, files):
    repo = tmp_path / "repo"
    repo.mkdir()
    for name, text in files.items():
        (repo / name).write_text(text)
    store = Store(tmp_path / "index.sqlite")
    Indexer(repo, store).index_all()
    store.db.commit()
    return repo, store


def test_witness_of_a_certified_call(tmp_path):
    repo, store = build(tmp_path, {"billing.py": BILLING, "ledger.py": LEDGER, "main.py": MAIN})
    w = W.witness(store.db, "saved", "main.py", 6)
    assert w["certified"] and w["target"] == "billing.charge"
    by = {a["rule"]: a for a in w["assumptions"]}
    assert set(by) <= set(RULES) and {"rebound", "patched", "descriptor", "loaded"} <= set(by)
    assert "billing.charge has one definition" in by["rebound"]["claim"]
    assert "billing.py:1" in by["rebound"]["locations"]
    assert "no assignment, deletion or patch of billing.charge in 3 indexed files" in by["patched"]["evidence"][0]
    assert all(a["evidence"] and a["locations"] and a["breaks"] for a in w["assumptions"])
    # through a parameter: the subclasses checked are counted and named
    w = W.witness(store.db, "saved", "main.py", 10)
    over = {a["rule"]: a for a in w["assumptions"]}.get("overridable")
    if w["certified"]:
        assert "1 class(es) below ledger.Ledger checked" in over["evidence"][0] or "subclass" in over["evidence"][0]
    assert falsify.consistency(store.db, "saved", repo) == []


def test_witness_of_a_call_that_is_not_certain(tmp_path):
    repo, store = build(tmp_path, {"billing.py": BILLING, "main.py": MAIN.split("import ledger")[0] + "\n\ndef pay(t):\n"
                                   "    return billing.charge(t)\n",
                                   "plug.py": "import billing\nbilling.charge = lambda t: 0\n"})
    w = W.witness(store.db, "saved", "main.py", 5)
    assert not w["certified"] and w["rule"] == "patched" and "plug.py:2" in w["note"]
    assert W.witness(store.db, "saved", "main.py", 1) is None          # an import line holds no call


def test_the_witness_is_computed_not_stored(tmp_path):
    repo, store = build(tmp_path, {"billing.py": BILLING, "main.py": MAIN.split("import ledger")[0] + "\n\ndef pay(t):\n"
                                   "    return billing.charge(t)\n"})
    before = [store.db.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ("edges", "symbols", "flows", "files")]
    tables = {r[0] for r in store.db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    W.witness(store.db, "saved", "main.py", 5)
    assert before == [store.db.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ("edges", "symbols", "flows", "files")]
    assert tables == {r[0] for r in store.db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def test_why_certain_is_a_view_over_the_witness(tmp_path):
    repo, store = build(tmp_path, {"billing.py": BILLING, "main.py": "import billing\n\n\ndef pay(t):\n    return billing.charge(t)\n"})
    w = W.witness(store.db, "saved", "main.py", 5)
    lines = why_certain({"target": w["target"], "name": w["call"], "file": "main.py", "line": 5, "col": w["col"],
                         "tier": "saved"}, store.db)
    assert [l.split(":")[0] for l in lines[1:]] == [a["rule"] for a in w["assumptions"]]
    assert all(a["claim"] in l for a, l in zip(w["assumptions"], lines[1:]))


def test_pack_with_witness_is_optional(tmp_path):
    repo, store = build(tmp_path, {"billing.py": BILLING, "main.py": "import billing\n\n\ndef pay(t):\n    return billing.charge(t)\n"})
    builder = ContextBuilder(tmp_path / "index.sqlite", repo, witness_db=store.db)
    plain = builder.pack("billing.charge").render()
    with_witness = builder.pack("billing.charge", witness=True).render()
    assert "rests on:" not in plain and "rests on: charge defined once (billing.py:1)" in with_witness
    builder.close()


def test_counter_witness_choice_order_and_seen(tmp_path):
    solo = "class Solo:\n    def step(self, n):\n        return n\n\n    def go(self, n):\n        return self.step(n)\n"
    exact = "class Box:\n    def pack(self):\n        return 1\n\n\ndef use():\n    b = Box()\n    return b.pack()\n"
    shadow = "import unittest.mock\n\n\ndef patch_it(obj):\n    return unittest.mock.patch.object(obj, 'x', 1)\n"
    repo, store = build(tmp_path, {"billing.py": BILLING, "ledger.py": LEDGER, "solo.py": solo, "exact.py": exact,
                                   "shadow.py": shadow, "main.py": MAIN})
    assert W.COUNTER_ORDER == ("override_existing", "override_new", "second_definition", "patch", "shadow")
    # 1. existing subclass in the repo (override_existing < patch): seen is "indexed"
    cw_sub = W.counter_witness(store.db, "saved", "main.py", 10)
    assert cw_sub["rule"] == "overridable" and cw_sub["kind"] == "override_existing" and cw_sub["seen"] == "indexed"
    assert cw_sub["claim"] == "main.post calls obj.apply -> ledger.Ledger.apply"
    assert "ledger.Sub" in cw_sub["change"] and "defines apply" in cw_sub["change"]
    assert "ledger.Ledger has 1 subclass in 6 files (ledger.Sub); none defines apply" == cw_sub["today"]
    assert [a["kind"] for a in cw_sub["alternatives"]] == ["patch"]
    assert cw_sub["alternatives"][0]["seen"] == "outside"
    # 2. new subclass when the class has none in the workspace (override_new < patch): seen is "outside"
    cw_new = W.counter_witness(store.db, "saved", "solo.py", 6)
    assert cw_new["rule"] == "overridable" and cw_new["kind"] == "override_new" and cw_new["seen"] == "outside"
    assert cw_new["change"] == "a subclass of solo.Solo defines step"
    assert cw_new["today"] == "solo.Solo has 0 subclasses in 6 files; none defines step"
    assert [a["kind"] for a in cw_new["alternatives"]] == ["patch"]
    # 3. top-level function (second_definition < patch): seen is "indexed", alternative is outside patch
    cw_def = W.counter_witness(store.db, "saved", "main.py", 6)
    assert cw_def["rule"] == "rebound" and cw_def["kind"] == "second_definition" and cw_def["seen"] == "indexed"
    assert cw_def["change"] == "a second definition of billing.charge is added in billing.py"
    assert [a["kind"] for a in cw_def["alternatives"]] == ["patch"]
    assert cw_def["alternatives"][0]["seen"] == "outside"
    # 4. method on an exact receiver (neither override nor top-level second_definition applies -> patch): seen is "outside"
    cw_patch = W.counter_witness(store.db, "saved", "exact.py", 8)
    assert cw_patch["rule"] == "patched" and cw_patch["kind"] == "patch" and cw_patch["seen"] == "outside"
    assert cw_patch["change"] == "exact.Box.pack is assigned, deleted or patched"
    assert cw_patch["alternatives"] == []
    # 5. outside stdlib module not preloaded (shadow): seen is "indexed"
    cw_shadow = W.counter_witness(store.db, "saved", "shadow.py", 5)
    assert cw_shadow["rule"] == "shadowed" and cw_shadow["kind"] == "shadow" and cw_shadow["seen"] == "indexed"
    assert "unittest" in cw_shadow["change"]
    assert W.COUNTER_ORDER.index(cw_sub["kind"]) < W.COUNTER_ORDER.index(cw_new["kind"]) < W.COUNTER_ORDER.index(
        cw_def["kind"]) < W.COUNTER_ORDER.index(cw_patch["kind"]) < W.COUNTER_ORDER.index(cw_shadow["kind"])
    store.close()


def test_counter_witness_text(tmp_path):
    repo, store = build(tmp_path, {"billing.py": BILLING, "ledger.py": LEDGER, "main.py": MAIN})
    cw = W.counter_witness(store.db, "saved", "main.py", 10)
    expected = ("certain unless a subclass of ledger.Ledger (ledger.Sub) defines apply (indexed); "
                "today: ledger.Ledger has 1 subclass in 3 files (ledger.Sub); none defines apply")
    assert W.as_text(cw) == expected and W.counter_as_text(cw) == expected and cw["summary"] == expected
    assert W.counter_witness(store.db, "saved", "main.py", 1) is None
    store.close()


@pytest.mark.parametrize("case", ["class_patch", "deep_override", "override_mro", "star_import", "conditional_def",
                                  "factory_decorator_factory_call", "exact_receiver"])
def test_probe_witnesses_hold_and_break(case):
    report = falsify.falsify_repo(DATA / case / "repo", case)
    assert report["consistency"] == [] and report["unfalsified"] == []
    assert report["counter_witnesses"] == report["calls"]
    assert report["counter_witness_falsified"] == report["counter_witnesses"]
    assert report["counter_witness_unfalsified"] == []


def test_every_public_witness_is_consistent():
    problems = []
    for repo in falsify._cases([DATA]):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "repo"
            shutil.copytree(repo, work)
            store = Store(Path(tmp) / "i.sqlite")
            Indexer(work, store).index_all()
            problems += [f"{repo.parent.name}: {p}" for p in falsify.consistency(store.db, "saved", work)]
            store.close()
    assert problems == []
