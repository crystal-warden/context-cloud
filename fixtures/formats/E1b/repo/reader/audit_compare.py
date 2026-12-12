"""Compares the program's decision for each frame with the reference decision."""
from __future__ import annotations

from typing import Dict, List

from . import decision_reader
from . import frames as fr


def compare(policy, frames: List[bytes], rows) -> Dict:
    counts = {"frames": len(frames), "agree": 0, "disagree": 0}
    for frame_bytes, row in zip(frames, rows):
        py = fr.decide(frame_bytes, policy)
        ok = py.outcome == row.outcome and py.reason == row.reason and row.emitted == (py.outcome != fr.OTHER)
        if ok and py.outcome in (fr.ALLOW, fr.DROP):
            verdict = policy.verdict_of_edge(row.edge)
            ok = py.verdict == verdict
        counts["agree" if ok else "disagree"] += 1
    return counts


def run(binary, policy, frames: List[bytes]) -> Dict:
    rows = decision_reader.batch(binary, frames)
    return compare(policy, frames, rows)
