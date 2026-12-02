"""Run evidence fixture cases: what changed since a failing test last passed, and which changes lie on its path."""
import pytest

from case_helpers import EVIDENCE_CASES as CASES, run_evidence_case as run_case


@pytest.mark.parametrize("case", sorted(p.name for p in CASES.iterdir() if p.is_dir()))
def test_case(case):
    r = run_case(CASES / case)
    for label in ("missing", "unexpected_confirmed", "extra_candidates", "overclaimed_reach"):
        assert not r[label], (label, r[label])
