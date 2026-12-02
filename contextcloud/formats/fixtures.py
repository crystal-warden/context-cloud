"""The shape of a format case's `expected.json` (fixtures/formats/<case>/), checked before any extractor reads it.

A case names its repository copy (`repo`), its recorded C dumps (`ast`), an optional declaration file (`declared`),
the exit status the check must give, and labelled rows: `sites` (K1, K2), `links` (K3), `findings` (K4), `depends`
(K5), and optionally `groups`, `equal_columns`, `k1_counts` and `only_listed_findings`. A place is `file:line`, the
file relative to the repository.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import List

CASES = Path(__file__).resolve().parent.parent.parent / "fixtures" / "formats"
CERTAINTIES = ("confirmed", "candidate", "unknown")
OUTCOMES = ("equal", "differ_boundable", "differ_unboundable", "unknown")
ORIGINS = ("declared", "inferred", "observed")
SIGNS = ("arity", "conversions", "names", "source", "invocation", "identical_literal", "names_other")
PLACE = re.compile(r"^[^:]+:\d+$")


def problems(spec: dict, case_dir: Path) -> List[str]:
    """What is wrong with one case's labels; empty when the shape is right."""
    out: List[str] = []

    def need(cond: bool, message: str) -> None:
        if not cond:
            out.append(message)

    for key in ("case", "about", "repo", "exit"):
        need(key in spec, f"missing {key}")
    need(spec.get("exit") in (0, 2, 3), "exit is 0, 2 or 3")
    need((case_dir / spec.get("repo", "")).is_dir(), "repo is not a folder")
    if spec.get("ast"):
        need((case_dir / spec["ast"]).is_dir(), "ast is not a folder")
    if spec.get("declared"):
        need((case_dir / spec["declared"]).is_file(), "declared names no file")
    for row in spec.get("sites", []):
        need(row.get("claim") in ("K1", "K2"), f"site claim {row.get('claim')}")
        need(isinstance(row.get("file"), str) and isinstance(row.get("line"), int), f"site place {row}")
        need(row.get("certainty") in CERTAINTIES, f"site certainty {row.get('certainty')}")
        for position, column in (row.get("columns") or {}).items():
            need(position.isdigit() and "shape" in column, f"column {position} of {row.get('file')}:{row.get('line')}")
    for row in spec.get("links", []):
        need(row.get("claim") == "K3", "link claim")
        need(all(PLACE.match(str(row.get(k, ""))) for k in ("a", "b")), f"link places {row}")
        need(row.get("origin") in ORIGINS and row.get("certainty") in CERTAINTIES, f"link origin/certainty {row}")
        need(all(sign in SIGNS for sign in row.get("signs", [])), f"link signs {row.get('signs')}")
    for row in spec.get("findings", []):
        need(row.get("claim") == "K4", "finding claim")
        need(row.get("outcome") in OUTCOMES and row.get("certainty") in CERTAINTIES, f"finding {row}")
        need(isinstance(row.get("column"), int), "finding column")
        need(all(PLACE.match(p) for p in row.get("producers", [])), "finding producers")
    for row in spec.get("depends", []):
        need(row.get("claim") == "K5" and row.get("certainty") in CERTAINTIES, f"depends {row}")
        need(isinstance(row.get("field"), str) and isinstance(row.get("line"), int), f"depends place {row}")
    for name, counts in (spec.get("k1_counts") or {}).items():
        need(isinstance(counts.get("reads", 0), int), f"k1_counts reads {name}")
        need(all(k in CERTAINTIES and isinstance(v, int) for k, v in counts.get("emits", {}).items()),
             f"k1_counts emits {name}")
    return out


def cases(root: Path = CASES) -> List[Path]:
    """The case folders under `root` (fixtures/formats by default): each one holding an expected.json."""
    return sorted(path for path in Path(root).iterdir() if (path / "expected.json").is_file())


def load(case_dir: Path) -> dict:
    return json.loads((case_dir / "expected.json").read_text())
