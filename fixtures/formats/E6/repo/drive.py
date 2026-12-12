"""E6, round 2 development case: builds tool/walk.c and reads one number from its output by indexing."""
import subprocess


def build():
    subprocess.run(["cc", "-O2", "-std=c11", "-o", "walk", "tool/walk.c"], check=True)


def target(out):
    return int(out.split()[1])
