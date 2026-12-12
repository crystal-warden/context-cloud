"""E14, round 5 development case: a positive `if` whose body holds the split, its test a tuple `startswith` and
other words under `or`, so the selection is every word named."""
import subprocess


def build():
    subprocess.run(["cc", "-O2", "-std=c11", "-o", "lines", "lines.c"], check=True)


def tuple_or_string(stream):
    found = []
    for line in stream:
        if line.startswith(("m ", "q ")) or line.startswith("w "):
            _w, edge, target = line.split()
            found.append(edge)
    return found


def tuple_alone(line):
    if line.startswith(("t ", "q ")):
        _w, edge, target = line.split()
        return edge
    return None


def or_of_comparisons(line):
    parts = line.split()
    if parts[0] == "m" or parts[0] == "t":
        _w, edge, target = parts
        return edge
    return None


def or_with_unreadable(stream):
    for line in stream:
        if line.startswith(("m ", "q ")) or len(line) > 40:
            _w, edge, target = line.split()
            yield edge
