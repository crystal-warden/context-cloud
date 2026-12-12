"""A small pure-Python reader for SCIP indexes (https://github.com/sourcegraph/scip, scip.proto).

Only the fields the scip-python cross-check needs are decoded; every other field is skipped by its
wire type, so a newer producer's additions do not break the reader.

    Index            documents = 2 (Document), external_symbols = 3 (SymbolInformation)
    Document         relative_path = 1, occurrences = 2 (Occurrence), symbols = 3 (SymbolInformation)
    Occurrence       range = 1 (packed int32), symbol = 2, symbol_roles = 3, enclosing_range = 7 (packed int32),
                     single_line_range = 8, multi_line_range = 9,
                     single_line_enclosing_range = 10, multi_line_enclosing_range = 11
    SymbolInformation symbol = 1, kind = 5, display_name = 6, enclosing_symbol = 8
    SingleLineRange  line = 1, start_character = 2, end_character = 3
    MultiLineRange   start_line = 1, start_character = 2, end_line = 3, end_character = 4

Ranges are returned as `(start_line, start_char, end_line, end_char)`, 0-based and half-open, as the
schema writes them; a typed range takes precedence over the deprecated packed one, as the schema says.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterator, List, Optional, Tuple

Range = Tuple[int, int, int, int]

DEFINITION = 0x1
IMPORT = 0x2
WRITE_ACCESS = 0x4
READ_ACCESS = 0x8


def read_varint(buf: bytes, pos: int) -> Tuple[int, int]:
    result = shift = 0
    while True:
        if pos >= len(buf):
            raise ValueError("truncated varint")
        byte = buf[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, pos
        shift += 7
        if shift > 70:
            raise ValueError("varint too long")


def _int32(value: int) -> int:
    """A varint decoded as int32: negative int32 values are written as 64-bit two's complement."""
    value &= 0xFFFFFFFFFFFFFFFF
    return value - (1 << 64) if value >= 1 << 63 else value


def fields(buf: bytes) -> Iterator[Tuple[int, int, object]]:
    """(field number, wire type, value) for each field of one message: an int for varints and fixed
    widths, the raw bytes for length-delimited fields."""
    pos = 0
    while pos < len(buf):
        key, pos = read_varint(buf, pos)
        number, wire = key >> 3, key & 7
        if wire == 0:
            value, pos = read_varint(buf, pos)
        elif wire == 1:
            value, pos = int.from_bytes(buf[pos:pos + 8], "little"), pos + 8
        elif wire == 2:
            length, pos = read_varint(buf, pos)
            if pos + length > len(buf):
                raise ValueError("truncated length-delimited field")
            value, pos = buf[pos:pos + length], pos + length
        elif wire == 5:
            value, pos = int.from_bytes(buf[pos:pos + 4], "little"), pos + 4
        else:
            raise ValueError(f"unsupported wire type {wire} for field {number}")
        yield number, wire, value


def packed_int32(buf: bytes) -> List[int]:
    out, pos = [], 0
    while pos < len(buf):
        value, pos = read_varint(buf, pos)
        out.append(_int32(value))
    return out


def _repeated_int32(wire: int, value, into: List[int]) -> None:
    """A repeated int32 arrives packed (wire type 2) or, from an old writer, one varint per element."""
    if wire == 2:
        into.extend(packed_int32(value))
    else:
        into.append(_int32(value))


def _as_range(values: List[int]) -> Optional[Range]:
    if len(values) == 3:
        return (values[0], values[1], values[0], values[2])
    if len(values) == 4:
        return (values[0], values[1], values[2], values[3])
    return None


def _single_line(buf: bytes) -> Range:
    line = start = end = 0
    for number, _, value in fields(buf):
        if number == 1:
            line = _int32(value)
        elif number == 2:
            start = _int32(value)
        elif number == 3:
            end = _int32(value)
    return (line, start, line, end)


def _multi_line(buf: bytes) -> Range:
    parts = [0, 0, 0, 0]
    for number, _, value in fields(buf):
        if 1 <= number <= 4:
            parts[number - 1] = _int32(value)
    return (parts[0], parts[1], parts[2], parts[3])


@dataclass
class Occurrence:
    range: Range
    symbol: str = ""
    symbol_roles: int = 0
    enclosing_range: Optional[Range] = None

    @property
    def is_definition(self) -> bool:
        return bool(self.symbol_roles & DEFINITION)


@dataclass
class SymbolInformation:
    symbol: str
    kind: int = 0
    display_name: str = ""
    enclosing_symbol: str = ""


@dataclass
class Document:
    relative_path: str
    occurrences: List[Occurrence] = field(default_factory=list)
    symbols: List[SymbolInformation] = field(default_factory=list)


@dataclass
class Index:
    documents: List[Document] = field(default_factory=list)
    external_symbols: List[SymbolInformation] = field(default_factory=list)


def parse_occurrence(buf: bytes) -> Occurrence:
    packed: List[int] = []
    packed_enclosing: List[int] = []
    typed = typed_enclosing = None
    symbol, roles = "", 0
    for number, wire, value in fields(buf):
        if number == 1:
            _repeated_int32(wire, value, packed)
        elif number == 2:
            symbol = value.decode("utf-8")
        elif number == 3:
            roles = _int32(value)
        elif number == 7:
            _repeated_int32(wire, value, packed_enclosing)
        elif number == 8:
            typed = _single_line(value)
        elif number == 9:
            typed = _multi_line(value)
        elif number == 10:
            typed_enclosing = _single_line(value)
        elif number == 11:
            typed_enclosing = _multi_line(value)
    span = typed or _as_range(packed)
    if span is None:
        raise ValueError(f"occurrence of {symbol!r} has no valid range")
    return Occurrence(span, symbol, roles, typed_enclosing or _as_range(packed_enclosing))


def parse_symbol_information(buf: bytes) -> SymbolInformation:
    info = SymbolInformation("")
    for number, _, value in fields(buf):
        if number == 1:
            info.symbol = value.decode("utf-8")
        elif number == 5:
            info.kind = _int32(value)
        elif number == 6:
            info.display_name = value.decode("utf-8")
        elif number == 8:
            info.enclosing_symbol = value.decode("utf-8")
    return info


def parse_document(buf: bytes) -> Document:
    doc = Document("")
    for number, _, value in fields(buf):
        if number == 1:
            doc.relative_path = value.decode("utf-8")
        elif number == 2:
            doc.occurrences.append(parse_occurrence(value))
        elif number == 3:
            doc.symbols.append(parse_symbol_information(value))
    return doc


def parse_index(buf: bytes) -> Index:
    index = Index()
    for number, _, value in fields(buf):
        if number == 2:
            index.documents.append(parse_document(value))
        elif number == 3:
            index.external_symbols.append(parse_symbol_information(value))
    return index


def read_index(path) -> Index:
    with open(path, "rb") as handle:
        return parse_index(handle.read())
