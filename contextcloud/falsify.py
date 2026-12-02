"""Proof that a witness holds: its evidence checks against the index, and violating a listed assumption un-certifies the call.

    python -m contextcloud.falsify <case_dir...> [--workers 4] [--out report.json]

**Consistency** (`consistency`): for every certified call of an index, the witness's assumptions each have evidence and
places; every place is a real line of a real file; the rules are the certification's; and the claims that can be read
from the tables independently are (a definition count against `symbols`, the absence of a write against the
`writes_attribute` edges, the absence of an override against the `inherits` edges and the symbols of the subclasses).

**Falsification** (`falsify_repo`): for each certified call and each assumption that names a `violation`, copy the
repository, apply the edit that breaks the assumption (a second definition, a patch from a new file, a subclass
overriding the method, a workspace module with the name of a standard library module), index the copy from scratch, and
assert the call is no longer certain. A call that stays certain is a bug in the witness (it names an assumption
certification does not need) or in certification (it needs less than the assumption); every such case is reported.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from contextcloud import witness as W
from contextcloud.indexer import Indexer
from contextcloud.store import RULES, Store


# --------------------------------------------------------------------------------------------------- consistency
def _calls(db: sqlite3.Connection, tier: str) -> List[Tuple[str, int, int]]:
    return [tuple(r) for r in db.execute(
        "SELECT file, line, col FROM edges WHERE tier = ? AND kind = 'calls' AND resolution = 'semantic'"
        " AND col IS NOT NULL ORDER BY file, line, col", (tier,))]


def _line_count(root: Optional[Path], db, file: str, tier: str) -> Optional[int]:
    row = db.execute("SELECT text FROM buffers WHERE file = ?", (file,)).fetchone() if tier == "working" else None
    if row:
        return len(row[0].splitlines())
    if root and (root / file).is_file():
        return len((root / file).read_text(errors="replace").splitlines())
    return None


def _subclasses(db, owner: str, tier: str) -> set:
    """Every class below `owner` by the semantic `inherits` edges, read independently of the engine's tables."""
    seen, todo = set(), [owner]
    while todo:
        top = todo.pop()
        for (child,) in db.execute("SELECT subject FROM edges WHERE tier = ? AND kind = 'inherits' AND target = ?",
                                   (tier, top)):
            if child not in seen:
                seen.add(child)
                todo.append(child)
    return seen


def consistency(db: sqlite3.Connection, tier: str = "saved", root: Optional[Path] = None) -> List[str]:
    """The ways the witnesses of every certified call in the tier fail to hold against the index (empty when sound)."""
    problems: List[str] = []
    files = {r[0] for r in db.execute("SELECT file FROM files WHERE tier = 'saved' UNION SELECT file FROM files WHERE tier = ?",
                                      (tier,))}
    for file, line, col in _calls(db, tier):
        here = f"{file}:{line}:{col}"
        try:
            w = W.witness(db, tier, file, line, col)
        except W.Disagreement as error:
            problems.append(f"{here}: {error}")
            continue
        if not w or not w["certified"]:
            problems.append(f"{here}: a certified edge has no certified witness")
            continue
        seen = {a["rule"] for a in w["assumptions"]}
        if not seen <= set(RULES) | {"unwrapped"}:     # `unwrapped`: contextcloud/unwrap.py's own assumption
            problems.append(f"{here}: rules outside certification's: {sorted(seen - set(RULES) - {'unwrapped'})}")
        for need in ("rebound", "patched"):
            if need not in seen:
                problems.append(f"{here}: no {need} assumption")
        for a in w["assumptions"]:
            tag = f"{here} [{a['rule']}]"
            if not a["evidence"] or not a["locations"] or not a["claim"] or not a["breaks"]:
                problems.append(f"{tag}: empty claim, evidence, places or breaks")
            for place in a["locations"]:
                f, _, l = place.rpartition(":")
                if f not in files or not l.isdigit() or int(l) < 1:
                    problems.append(f"{tag}: {place} is not a place in the index")
                    continue
                n = _line_count(root, db, f, tier)
                if n is not None and int(l) > n:
                    problems.append(f"{tag}: {place} is past the end of the file ({n} lines)")
        target = w["target"]
        owner = target.rsplit(".", 1)[0]
        short = target.rsplit(".", 1)[-1]
        outside = db.execute("SELECT outside FROM edges WHERE tier = ? AND file = ? AND line = ? AND col = ? AND kind = 'calls'",
                             (tier, file, line, col)).fetchone()[0]
        by = {a["rule"]: a for a in w["assumptions"]}
        if not outside:
            count = db.execute("SELECT count(*) FROM symbols WHERE tier = ? AND symbol = ?", (tier, target)).fetchone()[0]
            if count < 1:
                problems.append(f"{here} [rebound]: {target} has no definition in the index")
            claimed = by["rebound"]["evidence"][0]
            if f"has {max(count, 1)} definition" not in claimed:
                problems.append(f"{here} [rebound]: evidence says {claimed!r}, the index has {count}")
        patched = db.execute(
            "SELECT file, line FROM edges WHERE tier = ? AND kind = 'writes_attribute' AND "
            "((binding = ? AND name = ?) OR binding || '.' || name = ?)", (tier, owner, short, target)).fetchall()
        if patched:
            problems.append(f"{here} [patched]: the index has a write of {target} at {patched[0]}, yet the edge is certain")
        violation = (by.get("overridable") or {}).get("violation")
        if violation and violation["kind"] == "override":
            for child in _subclasses(db, violation["owner"], tier):
                if db.execute("SELECT 1 FROM symbols WHERE tier = ? AND symbol = ?", (tier, f"{child}.{short}")).fetchone():
                    problems.append(f"{here} [overridable]: {child}.{short} exists, yet the edge is certain")
        cw = W.counter_witness(db, tier, file, line, col)
        applicable = [a["violation"] for a in w["assumptions"] if a.get("violation") and edit_for(db, a["violation"])]
        if applicable and cw is None:
            problems.append(f"{here} [counter_witness]: has applicable violations but no counter-witness")
        elif cw is not None:
            if not cw.get("claim") or not cw.get("change") or not cw.get("today") or cw.get("seen") not in ("indexed", "outside"):
                problems.append(f"{here} [counter_witness]: missing claim, change, today or valid seen")
            if cw.get("violation") not in applicable:
                problems.append(f"{here} [counter_witness]: violation is not among the witness's applicable violations")
    return problems


BINDINGS = {"function": 0, "bound method": 1, "functools.partial": 2}


def value_consistency(db: sqlite3.Connection, tier: str = "saved", root: Optional[Path] = None) -> Dict:
    """Spine, WP3 and WP6: every witness of a call through a value (value_calls) is rebuilt from the derived rows
    (spine.rebuild_chain over vf_values and vf_gaps) and must equal the stored one, and every place on it must be a real
    line of a real file of the index. The same check the call graph's witnesses get, with no second checker."""
    from contextcloud import spine
    files = {r[0] for r in db.execute("SELECT file FROM files WHERE tier = ?", (tier,))}
    holders = {(f, l, c, el, ec): {"holder": h, "targets": []} for f, l, c, el, ec, h in db.execute(
        "SELECT file, line, col, end_line, end_col, holder FROM vf_call_holders WHERE tier = ?", (tier,))}
    for file, line, col, end_line, end_col, target, fid, binding in db.execute(
            "SELECT file, line, col, end_line, end_col, target, fid, binding FROM vf_call_targets WHERE tier = ?",
            (tier,)):
        holders.setdefault((file, line, col, end_line, end_col), {"holder": None, "targets": []})["targets"].append(
            (target, fid, binding))
    problems: List[str] = []
    counts = {"calls": 0, "chains": 0, "rebuilt": 0, "places": 0, "steps_without_a_place": 0}
    lines: Dict[str, Optional[int]] = {}
    for file, line, col, end_line, end_col, reason, targets, witness in db.execute(
            "SELECT file, line, col, end_line, end_col, reason, targets, witness FROM value_calls WHERE tier = ?",
            (tier,)):
        counts["calls"] += 1
        here = f"{file}:{line}:{col}"
        found = holders.get((file, line, col, end_line, end_col), {})
        holder = found.get("holder")
        fids = {}
        for target, fid, _b in found.get("targets", []):
            fids.setdefault(target, []).append(fid)
        chains = []
        for t in json.loads(targets):
            fid = fids.get(t["target"], [None]).pop(0) if fids.get(t["target"]) else None
            chains.append((t["witness"], None if fid is None else ["fn", fid, BINDINGS[t["binding"]]]))
        stored = json.loads(witness)
        if stored:
            chains.append((stored, reason))
        for chain, value in chains:
            counts["chains"] += 1
            if holder is None or value is None:
                if chain:
                    problems.append(f"{here}: no holder or function id to rebuild its witness from")
                continue
            rebuilt = spine.rebuild_chain(db, tier, holder, value)
            if rebuilt != chain:
                problems.append(f"{here}: the witness of {value} is not what the rows give")
                continue
            counts["rebuilt"] += 1
            for step in chain:
                counts["places"] += 1
                f, l = step["file"], step["line"]
                if not f or l == 0:         # a step that names no place (a builtin read, a holder's bookkeeping)
                    counts["steps_without_a_place"] += 1
                    continue
                if f not in files or not isinstance(l, int) or l < 0:
                    problems.append(f"{here}: {f}:{l} is not a place in the index")
                    continue
                if f not in lines:
                    lines[f] = _line_count(root, db, f, tier)
                if lines[f] is not None and l > lines[f]:
                    problems.append(f"{here}: {f}:{l} is past the end of the file ({lines[f]} lines)")
    return {"counts": counts, "problems": problems}


# -------------------------------------------------------------------------------------------------- falsification
_short = W._short
_home = W._home
edit_for = W.edit_for


def _apply(root: Path, edit: Dict[str, Tuple[str, str]]) -> List[str]:
    for file, (how, text) in edit.items():
        path = root / file
        if how == "append":
            path.write_text(path.read_text() + text)
        else:
            if path.exists():
                return []
            path.write_text(text)
    return list(edit)


def _index(root: Path, index: Path) -> Store:
    store = Store(index)
    Indexer(root, store).index_all()
    store.db.commit()
    return store


def falsify_repo(repo: Path, label: str, limit: Optional[int] = None) -> Dict:
    """Consistency and falsification for the certified calls of one repository."""
    result = {"repo": label, "calls": 0, "consistency": [], "attempts": [], "unfalsified": [], "not_applicable": 0,
              "counter_witnesses": 0, "counter_witness_falsified": 0, "counter_witness_unfalsified": []}
    with tempfile.TemporaryDirectory(prefix="cc-witness-") as tmp:
        root = Path(tmp) / "repo"
        shutil.copytree(repo, root)
        store = _index(root, Path(tmp) / "base.sqlite")
        result["consistency"] = consistency(store.db, "saved", root)
        # spine WP6: the value flow witnesses of the same index, by the same check (one witness, no second checker)
        found = value_consistency(store.db, "saved", root)
        result["value_witness_chains"] = found["counts"]["chains"]
        result["consistency"] += [f"value flow {p}" for p in found["problems"]]
        calls = _calls(store.db, "saved")[:limit]
        result["calls"] = len(calls)
        plans = []
        for file, line, col in calls:
            w = W.witness(store.db, "saved", file, line, col)
            cw = W.counter_witness(store.db, "saved", file, line, col)
            cw_matched = False
            for a in w["assumptions"]:
                if a.get("violation"):
                    edit = edit_for(store.db, a["violation"])
                    if edit is None:
                        result["not_applicable"] += 1
                    else:
                        is_cw = bool(cw and not cw_matched and a["violation"] == cw["violation"])
                        cw_matched = cw_matched or is_cw
                        plans.append((file, line, col, a["rule"], a["breaks"], edit, is_cw))
            if cw and not cw_matched:
                edit = edit_for(store.db, cw["violation"])
                if edit is not None:
                    plans.append((file, line, col, cw["rule"], cw["change"], edit, True))
        store.close()
        for n, (file, line, col, rule, breaks, edit, is_cw) in enumerate(plans):
            work = Path(tmp) / f"try{n}"
            shutil.copytree(root, work / "repo")
            applied = _apply(work / "repo", edit)
            if not applied:
                result["not_applicable"] += 1
                continue
            try_store = _index(work / "repo", work / "i.sqlite")
            row = try_store.db.execute(
                "SELECT resolution, note FROM edges WHERE tier = 'saved' AND kind = 'calls' AND file = ? AND line = ? AND col = ?",
                (file, line, col)).fetchone()
            try_store.close()
            shutil.rmtree(work)
            entry = {"call": f"{file}:{line}:{col}", "rule": rule, "edit": sorted(edit), "after": row[0] if row else "gone",
                     "note": row[1] if row else None, "counter_witness": is_cw}
            result["attempts"].append(entry)
            if row and row[0] == "semantic":
                result["unfalsified"].append({**entry, "breaks": breaks})
            if is_cw:
                result["counter_witnesses"] += 1
                if row and row[0] == "semantic":
                    result["counter_witness_unfalsified"].append({**entry, "breaks": breaks})
                else:
                    result["counter_witness_falsified"] += 1
    return result


def _cases(roots: List[Path]) -> List[Path]:
    found = []
    for base in roots:
        for spec in sorted(base.glob("*/expected.json")):
            steps = json.loads(spec.read_text())["steps"]
            first = next((s["files_dir"] for s in steps if "files_dir" in s), None)
            if first:
                found.append(spec.parent / first)
    return found


def _work(args):
    return falsify_repo(args[0], args[1])


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="contextcloud.falsify")
    parser.add_argument("roots", nargs="*", default=["probes", "fixtures"])
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--out", default="witness_falsify.json")
    args = parser.parse_args(argv)
    repos = _cases([Path(r) for r in args.roots])
    jobs = [(r, str(r.parent.parent.name + "/" + r.parent.name)) for r in repos]
    with ProcessPoolExecutor(max_workers=min(args.workers, 4)) as pool:
        reports = list(pool.map(_work, jobs))
    total = {"repos": len(reports), "calls": sum(r["calls"] for r in reports),
             "attempts": sum(len(r["attempts"]) for r in reports),
             "unfalsified": sum(len(r["unfalsified"]) for r in reports),
             "counter_witnesses": sum(r["counter_witnesses"] for r in reports),
             "counter_witness_falsified": sum(r["counter_witness_falsified"] for r in reports),
             "counter_witness_unfalsified": sum(len(r["counter_witness_unfalsified"]) for r in reports),
             "consistency_problems": sum(len(r["consistency"]) for r in reports),
             "value_witness_chains": sum(r.get("value_witness_chains", 0) for r in reports),
             "not_applicable": sum(r["not_applicable"] for r in reports)}
    Path(args.out).write_text(json.dumps({"totals": total, "reports": reports}, indent=1))
    print(json.dumps(total))
    for r in reports:
        for p in r["consistency"]:
            print("CONSISTENCY", r["repo"], p)
        for u in r["unfalsified"]:
            print("UNFALSIFIED", r["repo"], json.dumps(u))
        for u in r["counter_witness_unfalsified"]:
            print("COUNTER_WITNESS_UNFALSIFIED", r["repo"], json.dumps(u))
    return 0 if not total["unfalsified"] and not total["consistency_problems"] and not total["counter_witness_unfalsified"] else 1


if __name__ == "__main__":
    sys.exit(main())
