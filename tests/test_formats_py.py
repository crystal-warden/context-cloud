"""The Python consumer extractor (format contracts S2): the incident's readers, the shapes a split can feed, the
field reads and the guards over them, and the facts the inferred signs use."""
from pathlib import Path

from contextcloud.formats import py_reads

ROOT = Path(__file__).resolve().parent.parent
E1A = ROOT / "fixtures" / "formats" / "E1a" / "repo"
GN_NAMES = "outcome reason edge cause emitted request_id cmd hclass arg0 arg1 name_len data_len handle image_index " \
           "src_port src_ip".split()


def scan(repo):
    return py_reads.scan(repo, sorted(str(p.relative_to(repo)) for p in repo.rglob("*.py")))


def at(rows, file, line, **match):
    found = [r for r in rows if r["file"].endswith(file) and r["line"] == line
             and all(r.get(k) == v for k, v in match.items())]
    assert len(found) == 1, (file, line, match, [(r["file"], r["line"]) for r in rows])
    return found[0]


def test_parse_reads_sixteen_named_integers():
    row = at(scan(E1A)["sites"], "xdp_userspace.py", 70)
    assert row["certainty"] == "confirmed" and row["arity"] == 16 and row["conversion"] == "int"
    assert row["names"] == GN_NAMES and row["function"] == "_parse"
    assert row["constructor"] == "integrations.governed_net.xdp_userspace.XdpDecision"


def test_parse_counters_gives_the_arity_of_the_remainder():
    row = at(scan(E1A)["sites"], "xdp_userspace.py", 87)
    assert row["certainty"] == "candidate" and row["arity"] == 5 and row["arity_kind"] == "exact"
    assert row["conversions"]["1"] == "skipped" and row["conversions"]["5"] == "int"
    assert "len(parts) == 4" in row["reason"]


def test_the_readers_of_edge_are_guarded_through_one_assignment_and_one_call():
    rows = scan(E1A)["depends"]
    diff = at(rows, "differential.py", 193, field="edge")
    assert diff["certainty"] == "candidate" and diff["guard_line"] == 192 and diff["condition"] == "guarded through a variable"
    assert "through ok, assigned at line 191" in diff["reason"]
    gate = at(rows, "receipt_logger.py", 74, field="edge")
    assert gate["certainty"] == "candidate" and gate["via"] == "integrations/governed_net/gate.py:104"
    assert gate["condition"] == "caller's guard" and "row.outcome != fr.OTHER" in gate["reason"]
    # `py = fr.decide(...)` is the Python decision, from a module outside these files: never taken as a row
    assert not [r for r in rows if r["value"] == "py"]
    assert not [r for r in rows if r["certainty"] == "confirmed"]


def test_the_consumer_module_names_and_builds_the_producer():
    facts = scan(E1A)["facts"]["integrations/governed_net/xdp_userspace.py"]
    assert {"value": "gn_batch.c", "line": 25} in facts["c_literals"]
    build = [c for c in facts["subprocess"] if c["compiles"]]
    assert len(build) == 1 and build[0]["line"] == 60 and build[0]["first"] == "cc"
    assert {"file": "gn_batch.c", "through": "SOURCES[0]"} in build[0]["sources"]
    assert sorted(c["line"] for c in facts["subprocess"] if not c["literal_argv"]) == [96, 109]


def test_shapes_a_split_can_feed(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text("")
    (tmp_path / "pkg" / "rows.py").write_text(
        "from typing import NamedTuple\n"
        "from dataclasses import dataclass\n"
        "class Row(NamedTuple):\n"
        "    a: int\n"
        "    b: int\n"
        "@dataclass\n"
        "class Loose:\n"
        "    a: int\n"
        "    b: int = 0\n")
    (tmp_path / "pkg" / "use.py").write_text(
        "from .rows import Row, Loose\n"
        "def one(line):\n"
        "    return Row(*map(int, line.split()))\n"
        "def two(line):\n"
        "    x, y, z = line.split()\n"
        "    return x\n"
        "def three(line):\n"
        "    return Loose(*line.split())\n"
        "def four(line):\n"
        "    for word in line.split():\n"
        "        print(word)\n"
        "def five(line):\n"
        "    parts = line.split()\n"
        "    return int(parts[3])\n"
        "def six(line):\n"
        "    return line.split(',')\n"
        "def reads(r: Row):\n"
        "    if r.a == 0:\n"
        "        return r.b\n"
        "    return r.a >= -1\n")
    got = scan(tmp_path)
    sites = got["sites"]
    assert len(sites) == 5                                   # split(',') has a separator: not this slice's shape
    one = at(sites, "use.py", 3)
    assert one["certainty"] == "candidate" and one["arity"] == 2 and "another file" in one["reason"]
    two = at(sites, "use.py", 5)
    assert two["certainty"] == "confirmed" and two["arity"] == 3 and two["names"] == ["x", "y", "z"]
    three = at(sites, "use.py", 8)
    assert three["certainty"] == "candidate" and "defaults" in three["reason"]
    assert at(sites, "use.py", 10)["certainty"] == "unknown"
    five = at(sites, "use.py", 13)
    assert five["arity"] == 4 and five["arity_kind"] == "at_least" and five["conversions"]["4"] == "int"
    reads = got["depends"]
    guarded = at(reads, "use.py", 19, field="b")
    assert guarded["certainty"] == "confirmed" and guarded["condition"] == "guarded" and guarded["guard_line"] == 18
    compared = at(reads, "use.py", 20, field="a")
    assert compared["certainty"] == "confirmed" and compared["literal"] == {"op": "GtE", "value": -1}
