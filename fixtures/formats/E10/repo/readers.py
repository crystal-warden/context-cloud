"""E10, round 3 development case: readers that select their lines by a negated guard before or after splitting."""
import subprocess


def build():
    subprocess.run(["cc", "-O2", "-std=c11", "-o", "lines", "lines.c"], check=True)


def by_continue(stream):
    for line in stream:
        if not line.startswith("m "):
            continue
        _m, edge, target = line.split()
        yield int(edge), int(target)


def by_parts(stream):
    for line in stream:
        parts = line.split()
        if not parts or parts[0] != "m":
            continue
        _m, edge, target = parts
        yield int(edge)


def by_slice(stream):
    for line in stream:
        if line[:2] != "m ":
            continue
        _m, edge, target = line.split()
        yield edge


def by_return(line):
    if not line.startswith("m "):
        return None
    _m, edge, target = line.split()
    return edge


def by_break(stream):
    for line in stream:
        if not line.startswith("m "):
            break
        _m, edge, target = line.split()
        yield edge


def other_word(stream):
    for line in stream:
        if not line.startswith("t "):
            continue
        _t, edge, target = line.split()
        yield edge


def skips_a_word(stream):
    for line in stream:
        if line.startswith("t "):
            continue
        _w, edge, target = line.split()
        yield edge
