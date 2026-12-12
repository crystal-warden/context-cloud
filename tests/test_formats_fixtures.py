"""The format cases' labels have the shape the gate reads, and their recorded dumps match the files they were made from."""
import gzip
import hashlib
import json
from pathlib import Path

from contextcloud.formats import fixtures

# The tests run from an installed package, so the cases are found from this file and not from the package's own location.
CASES = Path(__file__).resolve().parent.parent / "fixtures" / "formats"


def test_every_case_has_labels_of_the_right_shape():
    found = fixtures.cases(CASES)
    assert {case.name for case in found} >= {"E1a", "E1b", "E1c", "E4"}
    for case in found:
        assert fixtures.problems(fixtures.load(case), case) == [], case.name


def test_recorded_dumps_were_made_from_the_files_beside_them():
    for case in fixtures.cases(CASES):
        spec = fixtures.load(case)
        if spec.get("ast") != "ast":
            continue
        repo = case / spec["repo"]
        for recorded in (case / "ast").glob("*.json.gz"):
            meta = json.loads(gzip.open(recorded, "rt").read())["meta"]
            assert meta["trimmed"] and (meta["errors"] == 0 or recorded.name == "board.c.json.gz")  # E9 records a failed parse
            for name, digest in meta["sha256"].items():
                assert hashlib.sha256((repo / name).read_bytes()).hexdigest() == digest, (recorded.name, name)
