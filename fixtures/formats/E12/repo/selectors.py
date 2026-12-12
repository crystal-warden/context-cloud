"""E12, round 3 development case: readers that select their lines by a regex on the line's start or by the first
word's membership in a set, before splitting."""
import re
import subprocess

M_LINE = re.compile(r"^m\s")


def build():
    subprocess.run(["cc", "-O2", "-std=c11", "-o", "lines", "lines.c"], check=True)


def by_regex(line):
    if re.match(r"m ", line):
        _m, edge, target = line.split()
        return edge
    return None


def by_compiled(stream):
    for line in stream:
        if not M_LINE.match(line):
            continue
        _m, edge, target = line.split()
        yield edge


def by_alternation(line):
    if re.match(r"^(m|q)\s+", line):
        _w, edge, target = line.split()
        return edge
    return None


def by_member(line):
    if line.split()[0] in {"m", "q"}:
        _w, edge, target = line.split()
        return edge
    return None


def by_member_parts(line):
    parts = line.split()
    if parts[0] not in ("m", "q"):
        return None
    _w, edge, target = parts
    return edge


def by_prefix_regex(line):
    if re.search(r"^t", line):
        _t, edge, target = line.split()
        return edge
    return None
