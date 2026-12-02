"""Diagnostics fixture cases: each case's expected findings, and no unexpected confirmed finding."""
from pathlib import Path

import pytest

from case_helpers import DIAGNOSTICS_CASES as CASES, run_diagnose_case as run_case


@pytest.mark.parametrize("case", sorted(p.name for p in CASES.iterdir() if p.is_dir()))
def test_case(case):
    r = run_case(CASES / case)
    assert not r["unexpected_confirmed"], r["unexpected_confirmed"]
    assert not r["missing"], r["missing"]
    assert not r["forbidden_candidates"], r["forbidden_candidates"]
