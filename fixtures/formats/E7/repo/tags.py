"""E7, round 2 development case: reads only the `m` lines of tag.c's output."""
import subprocess


def build():
    subprocess.run(["cc", "-O2", "-std=c11", "-o", "tag", "tag.c"], check=True)


def by_index(line):
    parts = line.split()
    if parts[0] == "m" and len(parts) == 3:
        return int(parts[1]), int(parts[2])
    return None


def by_prefix(answer):
    if answer.startswith("m "):
        _m, edge, target = answer.split()
        return int(edge), int(target)
    return None
