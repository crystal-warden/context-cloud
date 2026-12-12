"""E8, round 2 development case: builds lib/eval.c with its main and reads its match line."""
import subprocess


def build():
    subprocess.run(["cc", "-O2", "-std=c11", "-o", "evalcli", "lib/eval.c"], check=True)


def matched(line):
    if line.startswith("match "):
        _m, edge, target = line.split()
        return int(edge)
    return None
