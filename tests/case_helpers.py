"""Shared fixture runners for diagnostics and evidence tests."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import shutil
from pathlib import Path

from contextcloud.diagnose import diagnose, from_python_output
from contextcloud.evidence import record, since_green
from contextcloud.journeyman import INDEX, index

ROOT = Path(__file__).resolve().parent.parent
DIAGNOSTICS_CASES = ROOT / "fixtures" / "diagnostics"
EVIDENCE_CASES = ROOT / "fixtures" / "evidence"

DIAGNOSE_KEYS = ("subject", "site", "module", "name", "params")
EVIDENCE_KEYS = ("subject", "run", "reach")


def _matches(expected: dict, finding: dict, keys: tuple[str, ...]) -> bool:
    return finding["claim"] == expected["claim"] and all(finding.get(k) == expected[k] for k in keys if k in expected)


def run_diagnose_case(case: Path) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        shutil.copytree(case / "workspace", ws)
        index(ws)
        text = (case / "run.txt").read_text().replace("{ws}", str(ws.resolve()))
        hashes = json.loads((case / "hashes.json").read_text()) if (case / "hashes.json").exists() else None
        event = from_python_output(text, ws, hashes)
        db = sqlite3.connect(ws / INDEX)
        try:
            findings = diagnose(event, ws, db)
        finally:
            db.close()
    expected = json.loads((case / "expected.json").read_text())
    got = {o: [f for f in findings if f["outcome"] == o] for o in ("confirmed", "candidate", "unknown")}
    missing = [(o, e) for o, key in (("confirmed", "confirmed"), ("candidate", "candidates"), ("unknown", "unknown"))
               for e in expected.get(key, []) if not any(_matches(e, f, DIAGNOSE_KEYS) for f in got[o])]
    unexpected_confirmed = [f for f in got["confirmed"]
                            if not any(_matches(e, f, DIAGNOSE_KEYS) for e in expected.get("confirmed", []))]
    forbidden_candidates = got["candidate"] if expected.get("no_candidates") else []
    return {"passed": not missing and not unexpected_confirmed and not forbidden_candidates, "event": event,
            "findings": findings, "missing": missing, "unexpected_confirmed": unexpected_confirmed,
            "forbidden_candidates": forbidden_candidates}


def run_evidence_case(case: Path) -> dict:
    steps = json.loads((case / "steps.json").read_text())
    expected = json.loads((case / "expected.json").read_text())
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp)
        for n, step in enumerate(steps, 1):
            for rel, text in step["write"].items():
                (ws / rel).parent.mkdir(parents=True, exist_ok=True)
                (ws / rel).write_text(text)
            index(ws)
            output = (case / f"run_{n}.txt").read_text().replace("{ws}", str(ws))
            db = sqlite3.connect(ws / INDEX)
            try:
                record(ws, output, "python -m unittest -v", db)
            finally:
                db.close()
        db = sqlite3.connect(ws / INDEX)
        try:
            findings = since_green(ws, expected["test"], db)
        finally:
            db.close()
    got = {o: [f for f in findings if f["outcome"] == o] for o in ("confirmed", "candidate", "unknown")}
    missing = [(o, e) for o, key in (("confirmed", "confirmed"), ("candidate", "candidates"), ("unknown", "unknown"))
               for e in expected.get(key, []) if not any(_matches(e, f, EVIDENCE_KEYS) for f in got[o])]
    unexpected_confirmed = [f for f in got["confirmed"]
                            if not any(_matches(e, f, EVIDENCE_KEYS) for e in expected.get("confirmed", []))]
    extra_candidates = ([f for f in got["candidate"]
                         if not any(_matches(e, f, EVIDENCE_KEYS) for e in expected.get("candidates", []))]
                        if expected.get("candidates_exact") else [])
    overclaimed = [f for f in got["candidate"] for e in expected.get("candidates", [])
                   if f["subject"] == e.get("subject") and e.get("reach") == "unresolved" and f.get("reach") == "certain"]
    return {"passed": not (missing or unexpected_confirmed or extra_candidates or overclaimed), "findings": findings,
            "missing": missing, "unexpected_confirmed": unexpected_confirmed, "extra_candidates": extra_candidates,
            "overclaimed_reach": overclaimed}
