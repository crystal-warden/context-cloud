"""E13, round 5 development case: readers that select their lines by a boolean combination of tests, which reduces by
De Morgan to a set of leading words (negated tests joined by `and`, `not (A or B)`, nested parentheses, `or` of
exits, an unreadable test beside a readable one)."""
import subprocess


def build():
    subprocess.run(["cc", "-O2", "-std=c11", "-o", "lines", "lines.c"], check=True)


def negated_and(stream):
    for line in stream:
        if not line.startswith("m ") and not line.startswith("q "):
            continue
        _w, edge, target = line.split()
        yield edge


def not_of_or(line):
    if not (line.startswith("m ") or line.startswith("t ")):
        return None
    _w, edge, target = line.split()
    return edge


def enclosing_double_negation(line):
    if not (not line.startswith("m ") and not (line.startswith("t ") or line.startswith("q "))):
        _w, edge, target = line.split()
        return edge
    return None


def parts_negated_and(stream):
    for line in stream:
        parts = line.split()
        if not parts or (parts[0] != "m" and parts[0] != "q"):
            continue
        _w, edge, target = parts
        yield edge


def exits_joined_by_or(stream):
    for line in stream:
        if line.startswith("t ") or line.startswith("q "):
            continue
        _w, edge, target = line.split()
        yield edge


def one_test_unreadable(stream):
    for line in stream:
        if not line.startswith("m ") and not line.strip():
            continue
        _w, edge, target = line.split()
        yield edge
