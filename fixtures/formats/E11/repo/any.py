"""E11, round 3 development case: a reader of every 3 part line lines.c prints, whatever its word."""
import subprocess


def build():
    subprocess.run(["cc", "-O2", "-std=c11", "-o", "lines", "lines.c"], check=True)


def read(line):
    word, edge, target = line.split()
    return word, int(edge), int(target)
