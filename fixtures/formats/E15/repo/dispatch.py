"""E15, round 5 development case: one split, a dispatch on its first part after it. Each branch reads its own
columns, so each is a reader with its own leading word and arity. `read_first` reads every line of its arity before
it dispatches, so no word selects its lines."""
import subprocess


def build():
    subprocess.run(["cc", "-O2", "-std=c11", "-o", "lines", "lines.c"], check=True)


def branches(line):
    parts = line.split()
    if parts[0] == "m":
        _m, edge, target = parts
        return int(edge), int(target)
    elif parts[0] == "t":
        _t, edge = parts
        return int(edge)
    elif parts[0] == "q":
        _q, a, b, c = parts
        return a, b, c
    return None


def read_first(line):
    parts = line.split()
    _kind, edge, target = parts
    if parts[0] == "m":
        return "edge", int(edge)
    if parts[0] == "t":
        return "tail", int(target)
    return None
