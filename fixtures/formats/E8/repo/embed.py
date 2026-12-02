"""E8, round 2 development case: builds lib/eval.c without its main and reads lines it cannot print."""
import subprocess


def build():
    subprocess.run(["cc", "-O2", "-std=c11", "-DEVAL_NO_MAIN", "-c", "-o", "eval.o", "lib/eval.c"], check=True)


def matched(line):
    if line.startswith("match "):
        _m, edge, target = line.split()
        return int(edge)
    return None


def finished(line):
    if line.startswith("done "):
        _d, count, zero = line.split()
        return int(count)
    return None
