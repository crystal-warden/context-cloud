"""The SCIP reader on hand built protobuf bytes, and the scip-python edge adapter on a tiny index."""
from pathlib import Path

import pytest

from contextcloud.scip import Mapper, descriptor_kind, scip_edges
from contextcloud.scip_read import (DEFINITION, Document, Index, Occurrence, fields, packed_int32, parse_index,
                                    read_varint)


def varint(value: int) -> bytes:
    value &= 0xFFFFFFFFFFFFFFFF
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def key(number: int, wire: int) -> bytes:
    return varint(number << 3 | wire)


def length_delimited(number: int, payload: bytes) -> bytes:
    return key(number, 2) + varint(len(payload)) + payload


def string(number: int, text: str) -> bytes:
    return length_delimited(number, text.encode("utf-8"))


def packed(number: int, values) -> bytes:
    return length_delimited(number, b"".join(varint(v) for v in values))


def int_field(number: int, value: int) -> bytes:
    return key(number, 0) + varint(value)


def test_varint_and_packed():
    assert read_varint(b"\x96\x01", 0) == (150, 2)
    assert read_varint(b"\x00", 0) == (0, 1)
    assert packed_int32(varint(3) + varint(300) + varint(-1)) == [3, 300, -1]
    with pytest.raises(ValueError):
        read_varint(b"\x80", 0)


def test_unknown_fields_of_every_wire_type_are_skipped():
    message = (int_field(9, 7) + key(10, 1) + b"\x01" * 8 + key(11, 5) + b"\x02" * 4
               + string(1, "a.py"))
    assert [(n, w) for n, w, _ in fields(message)] == [(9, 0), (10, 1), (11, 5), (1, 2)]


def hand_built_index() -> bytes:
    definition = (packed(1, [0, 4, 7]) + string(2, "scip-python python p 0 m/f().")
                  + int_field(3, DEFINITION) + packed(7, [0, 0, 1, 12]))
    reference = packed(1, [3, 4, 3, 5]) + string(2, "scip-python python p 0 m/f().") + int_field(3, 8)
    typed = (length_delimited(8, int_field(1, 5) + int_field(2, 1) + int_field(3, 2)) + string(2, "local 0")
             + length_delimited(11, int_field(1, 4) + int_field(2, 0) + int_field(3, 6) + int_field(4, 1)))
    symbol_info = string(1, "scip-python python p 0 m/f().") + int_field(5, 17) + string(6, "f")
    document = (string(4, "python") + string(1, "m.py") + length_delimited(2, definition)
                + length_delimited(2, reference) + length_delimited(2, typed) + length_delimited(3, symbol_info))
    external = string(1, "scip-python python python-stdlib 3.11 os/getcwd().")
    metadata = length_delimited(2, string(1, "scip-python") + string(2, "0.6.8"))
    return length_delimited(1, metadata) + length_delimited(2, document) + length_delimited(3, external)


def test_index_documents_occurrences_and_external_symbols():
    index = parse_index(hand_built_index())
    assert [d.relative_path for d in index.documents] == ["m.py"]
    occ = index.documents[0].occurrences
    assert occ[0] == Occurrence((0, 4, 0, 7), "scip-python python p 0 m/f().", DEFINITION, (0, 0, 1, 12))
    assert occ[0].is_definition and not occ[1].is_definition
    assert occ[1].range == (3, 4, 3, 5) and occ[1].enclosing_range is None
    assert occ[2].range == (5, 1, 5, 2)                  # a typed single line range
    assert occ[2].enclosing_range == (4, 0, 6, 1)        # a typed multi line enclosing range
    info = index.documents[0].symbols[0]
    assert (info.symbol, info.kind, info.display_name) == ("scip-python python p 0 m/f().", 17, "f")
    assert [s.symbol for s in index.external_symbols] == ["scip-python python python-stdlib 3.11 os/getcwd()."]


def test_typed_range_takes_precedence_over_packed():
    occurrence = packed(1, [9, 9, 9]) + length_delimited(8, int_field(1, 2) + int_field(2, 0) + int_field(3, 3))
    document = string(1, "m.py") + length_delimited(2, occurrence)
    index = parse_index(length_delimited(2, document))
    assert index.documents[0].occurrences[0].range == (2, 0, 2, 3)


def test_descriptor_kinds():
    assert descriptor_kind("scip-python python p 0 m/A#run().") == "method"
    assert descriptor_kind("scip-python python p 0 m/A#run().(self)") == "parameter"
    assert descriptor_kind("scip-python python p 0 m/A#") == "class"
    assert descriptor_kind("scip-python python p 0 m/x.") == "term"
    assert descriptor_kind("scip-python python p 0 m/__init__:") == "module"
    assert descriptor_kind("local 3") == "local"


def test_edges_attribute_to_the_innermost_definition_and_drop_locals(tmp_path: Path):
    (tmp_path / "m.py").write_text("def f():\n    return 1\n\ndef g():\n    h = f\n    return f() + h()\n\nf()\n")
    sym = "scip-python python p 0 m/"
    doc = Document("m.py", [
        Occurrence((0, 4, 0, 5), sym + "f().", DEFINITION, (0, 0, 1, 12)),
        Occurrence((3, 4, 3, 5), sym + "g().", DEFINITION, (3, 0, 5, 23)),
        Occurrence((4, 8, 4, 9), sym + "f().", 8),              # h = f: a reference, not a call
        Occurrence((5, 11, 5, 12), sym + "f().", 8),            # f(): a call inside g
        Occurrence((5, 17, 5, 18), "local 0", 8),               # h(): a local, silent
        Occurrence((7, 0, 7, 1), sym + "f().", 8),              # f() at module level
        Occurrence((7, 0, 7, 1), sym + "gone().", 8),           # defined nowhere in the index: outside, dropped
    ])
    mapper = Mapper({"facts": [{"kind": "defines", "file": "m.py", "line": 1, "symbol": "m.f", "symbol_kind": "function"},
                               {"kind": "defines", "file": "m.py", "line": 4, "symbol": "m.g", "symbol_kind": "function"}]})
    edges, skipped = scip_edges(Index([doc]), tmp_path, mapper)
    got = [(e["line"], e["caller"], e["callee"], e["definite"], e["called"]) for e in edges]
    assert got == [(5, "m.g", "m.f", True, False), (6, "m.g", "m.f", True, True), (8, "m", "m.f", True, True)]
    assert sum(skipped.values()) == 2
