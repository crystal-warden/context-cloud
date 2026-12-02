"""Check whether C producers of a text line format disagree on a column under a condition.

    contextcloud formats <repo> [index.sqlite] [--clang PATH] [--declared formats.toml] [--json]

**Groups.** Producers of fixed arity are one format when they share a declaration, share a reader that states the
whole arity (each linked to it at candidate or better; a reader with only a lower bound groups nothing), or are linked
to each other (identical literals and a naming comment). A group is
`confirmed` when its confirmed links alone connect it (a declaration whose sites resolve), else `candidate`. A
producer with a reader and no second producer is a group of one, said so.

**Per column**, across a group's producers: the conversion's type class and width class, then the **sentinel
shape**: a bare value (a variable, a field, a cast: no literal is printed under a condition), a conditional with a
literal branch (its literal, the column its condition prints and whether the literal is printed when that column is
zero), or a literal. `equal` when they are the same; `differ_boundable` when type classes, widths or literals differ,
or conditionals differ in their literal or condition; `differ_unboundable` when one producer prints a literal under a
condition and another a bare value: whether the bare value equals the literal then depends on code this check does
not follow (no data flow, by design). A finding is `confirmed` when every producer's K1 and the group are confirmed;
what is confirmed for an unboundable one is the disagreement of shape, never that the values differ.

**Declared fields.** `sentinel` and `meaningful_when` for a field: a producer that does not print the sentinel when the
field is not meaningful is noted on that column's finding (one is made when there is none); `divergent = true` accepts
a column's difference with the declared reason, and it no longer sets the exit status.

**Readers.** For a finding's column, every recorded read of that field of the group's reader classes (K5), with its
guard; the impact line says whether any reader reads it under no guard on another column.

**Exit status**, as `audit`: 0 nothing differs, 3 a difference reported (advisory, never a build failure), 2 no C engine
(no clang and no recording; nothing is recorded) or no line of fixed arity found.
"""
from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Dict, List, Optional, Tuple

STRONG = ("confirmed", "candidate")


def _short(file: str) -> str:
    return file.rsplit("/", 1)[-1]


def _place(site: dict) -> str:
    return f"{site['file']}:{site['line']}"


def _short_place(site: dict) -> str:
    return f"{_short(site['file'])}:{site['line']}"


# -- groups
class _Union:
    def __init__(self):
        self.parent = {}

    def find(self, x):
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def join(self, a, b):
        self.parent[self.find(a)] = self.find(b)


def groups(sites: List[dict], links: List[dict]) -> List[dict]:
    producers = {s["id"]: s for s in sites if s["language"] == "c" and s["role"] == "emits" and s["fixed_arity"]}
    every, sure = _Union(), _Union()
    for wanted, union in ((STRONG, every), (("confirmed",), sure)):
        by_reader: Dict[int, List[int]] = {}
        for l in links:
            if l["certainty"] not in wanted or l["a"]["id"] not in producers:
                continue
            if l["kind"] == "producer-producer" and l["b"]["id"] in producers:
                union.join(l["a"]["id"], l["b"]["id"])
            elif l["kind"] == "producer-consumer" and (l["b"].get("arity_kind") or "exact") == "exact":
                # only a reader that states the whole arity makes its producers one format: a lower bound
                # (`split()[1]`) is read by lines of any length, so it groups nothing (round 2 (b))
                by_reader.setdefault(l["b"]["id"], []).append(l["a"]["id"])
        for ids in by_reader.values():
            for other in ids[1:]:
                union.join(ids[0], other)
    linked = {l["a"]["id"] for l in links if l["certainty"] in STRONG} | \
             {l["b"]["id"] for l in links if l["certainty"] in STRONG and l["kind"] == "producer-producer"}
    out: Dict[int, dict] = {}
    for pid, site in producers.items():
        if pid in linked:
            out.setdefault(every.find(pid), {"producers": [], "links": [], "readers": {}})["producers"].append(site)
    for g in out.values():
        ids = {p["id"] for p in g["producers"]}
        g["producers"].sort(key=lambda s: (s["file"], s["line"]))
        g["links"] = [l for l in links if l["a"]["id"] in ids and (l["kind"] == "producer-consumer" or l["b"]["id"] in ids)]
        for l in g["links"]:
            if l["kind"] == "producer-consumer" and l["certainty"] in STRONG:
                g["readers"][l["b"]["id"]] = l["b"]
        declared = sorted({l["declared_id"] for l in g["links"] if l.get("declared_id") and l["certainty"] == "confirmed"})
        connected = len({sure.find(i) for i in ids}) == 1
        if len(ids) == 1:
            connected = any(l["certainty"] == "confirmed" for l in g["links"])
        g["declared"] = declared
        g["certainty"] = "confirmed" if (declared and connected) else "candidate"
        g["origin"] = "declared" if g["certainty"] == "confirmed" else "inferred"
    return sorted(out.values(), key=lambda g: (g["producers"][0]["file"], g["producers"][0]["line"]))


def _names(group: dict, declarations: List[dict]) -> Dict[int, str]:
    for decl in declarations:
        if decl.get("format_id") in group["declared"]:
            body = decl["statement"].split(":", 1)[1] if ":" in decl["statement"] else decl["statement"]
            return {i + 1: n for i, n in enumerate(body.split())}
    for reader in group["readers"].values():
        names = reader.get("names") or []
        if names:
            return {i + 1: n for i, n in enumerate(names)}
    return {}


# -- per column
def _sentinel_shape(field: Optional[dict], site: dict, position: int) -> tuple:
    if field is None:
        token = (site.get("leading") if position == 1 else None)
        return ("word", token)
    shape = field.get("shape")
    if shape == "conditional_literal":
        return ("conditional", str(field.get("literal")), field.get("condition_column") or
                f"text:{field.get('condition')}", field.get("sentinel_when"))
    if shape == "literal":
        return ("literal", str(field.get("literal")))
    return ("bare",)


def _fields_by_position(site: dict) -> Dict[int, dict]:
    return {f["position"]: f for f in site.get("fields", []) if f.get("position")}


def compare(group: dict) -> List[dict]:
    """One row per column of a group of two or more producers."""
    prods = group["producers"]
    arity = {p["arity"] for p in prods}
    if len(arity) > 1:
        return [{"column": None, "outcome": "differ_boundable", "detail": "the producers print "
                 + ", ".join(f"{p['arity']} columns at {_short_place(p)}" for p in prods)}]
    rows = []
    for k in range(1, arity.pop() + 1):
        fields = [(_fields_by_position(p).get(k), p) for p in prods]
        if any(p["certainty"] == "unknown" for _, p in fields):
            rows.append({"column": k, "outcome": "unknown"})
            continue
        classes = {(f or {}).get("type_class") for f, _ in fields}
        widths = {(f or {}).get("width_class") for f, _ in fields}
        shapes = [_sentinel_shape(f, p, k) for f, p in fields]
        kinds = {s[0] for s in shapes}
        if len(classes) > 1 or len(widths) > 1:
            rows.append({"column": k, "outcome": "differ_boundable", "why": "type",
                         "detail": "; ".join(f"{_short_place(p)} prints {(f or {}).get('conversion')}" for f, p in fields)})
        elif len(set(shapes)) == 1:
            rows.append({"column": k, "outcome": "equal"})
        elif kinds <= {"conditional", "literal", "word"} or kinds == {"word"}:
            rows.append({"column": k, "outcome": "differ_boundable", "why": "literal"})
        else:
            rows.append({"column": k, "outcome": "differ_unboundable", "why": "shape"})
    return rows


# -- the check
def _declared_fields(group: dict, declarations: List[dict], names: Dict[int, str]) -> Dict[int, dict]:
    out = {}
    for decl in declarations:
        if decl.get("format_id") not in group["declared"]:
            continue
        positions = {n: p for p, n in names.items()}
        for name, spec in (decl.get("fields") or {}).items():
            position = spec.get("position") or positions.get(name)
            if position:
                out[int(position)] = {"name": name, **spec}
        break
    return out


def _meaningful(spec: dict, names: Dict[int, str]) -> Optional[Tuple[int, str]]:
    """`emitted != 0` -> (column of emitted, 'zero'): the column, and when the field is not meaningful."""
    m = re.match(r"^\s*(\w+)\s*(!=|==)\s*0\s*$", spec.get("meaningful_when", ""))
    if not m:
        return None
    column = next((p for p, n in names.items() if n == m.group(1)), None)
    return (column, "zero" if m.group(2) == "!=" else "nonzero") if column else None


def check(sites: List[dict], links: List[dict], depends: List[dict], declarations: List[dict]) -> dict:
    found = groups(sites, links)
    findings, reports = [], []
    for g in found:
        names = _names(g, declarations)
        declared_fields = _declared_fields(g, declarations, names)
        g["names"] = names
        if len(g["producers"]) < 2:
            g["columns"] = []
        else:
            g["columns"] = compare(g)
        by_column = {c["column"]: c for c in g["columns"]}
        group_findings = []
        for column in g["columns"]:
            if column["outcome"] in ("differ_boundable", "differ_unboundable", "unknown") and column["outcome"] != "unknown":
                group_findings.append(_finding(g, column, names))
        # declared sentinels
        for position, spec in declared_fields.items():
            if "sentinel" not in spec:
                continue
            when = _meaningful(spec, names)
            missing = []
            for p in g["producers"]:
                f = _fields_by_position(p).get(position) or {}
                ok = (f.get("shape") == "conditional_literal" and str(f.get("literal")) == str(spec["sentinel"])
                      and (when is None or (f.get("condition_column") == when[0] and f.get("sentinel_when") == when[1])))
                if not ok:
                    missing.append(p)
            if not missing:
                continue
            note = (f"declared ({', '.join(g['declared'])}): {spec['name']} is sentinel {spec['sentinel']}"
                    + (f" when column {when[0]} ({names.get(when[0], '?')}) is {'0' if when[1] == 'zero' else 'not 0'}"
                       if when else "")
                    + "; " + ", ".join(_short_place(p) for p in missing) + " does not print it under that condition")
            existing = next((f for f in group_findings if f["column"] == position), None)
            if existing:
                existing["declared_notes"].append(note)
            else:
                column = by_column.get(position) or {"column": position, "outcome": "differ_unboundable"}
                made = _finding(g, {**column, "outcome": column["outcome"] if column["outcome"] != "equal"
                                    else "differ_unboundable"}, names)
                made["declared_notes"].append(note)
                group_findings.append(made)
        for f in group_findings:
            spec = declared_fields.get(f["column"] or -1) or {}
            if spec.get("divergent"):
                f["accepted"] = spec.get("reason", "declared divergent")
            f["readers"] = _readers(g, f, depends)
            f["impact"] = _impact(f)
            f["text"] = finding_text(g, f)
        findings += group_findings
        reports.append({"producers": [_place(p) for p in g["producers"]], "readers": [_place(r) for r in
                        g["readers"].values()], "certainty": g["certainty"], "origin": g["origin"],
                        "declared": g["declared"], "columns": g["columns"], "names": names,
                        "text": group_text(g, group_findings)})
    return {"groups": reports, "findings": findings}


def _finding(g: dict, column: dict, names: Dict[int, str]) -> dict:
    k = column["column"]
    conditions = [f for p in g["producers"] for f in [_fields_by_position(p).get(k or -1)]
                  if f and f.get("shape") == "conditional_literal"]
    cond = conditions[0] if conditions else None
    sure = g["certainty"] == "confirmed" and all(p["certainty"] == "confirmed" for p in g["producers"])
    return {"claim": "K4", "producers": [_place(p) for p in g["producers"]], "column": k, "name": names.get(k),
            "outcome": column["outcome"], "why": column.get("why"), "detail": column.get("detail"),
            "condition_column": cond.get("condition_column") if cond else None,
            "when": cond.get("sentinel_when") if cond else None, "literal": cond.get("literal") if cond else None,
            "certainty": "confirmed" if sure else "candidate", "group": g["declared"][0] if g["declared"] else None,
            "declared_notes": [], "accepted": None,
            "file": g["producers"][0]["file"], "line": g["producers"][0]["line"], "col": g["producers"][0]["col"]}


def _readers(g: dict, finding: dict, depends: List[dict]) -> List[dict]:
    classes = {r.get("constructor") for r in g["readers"].values() if r.get("constructor")}
    return [d for d in depends if d["record"] in classes and d["position"] == finding["column"]]


def _impact(finding: dict) -> str:
    readers = finding["readers"]
    k = finding["column"]
    if not readers:
        return f"No read of column {k} was found."
    bare = [d for d in readers if d["condition"] == "none"]
    if bare:
        return f"Read under no guard on another column at " + ", ".join(f"{_short(d['file'])}:{d['line']}" for d in bare) \
               + f": these act on column {k} whatever the other columns hold."
    return (f"No reader found that reads column {k} outside a guard on another column (guards followed through one "
            f"assignment and one call; whether each guard excludes "
            + (f"column {finding['condition_column']} = 0" if finding.get("condition_column") else "the condition")
            + " is not decided).")


# -- the words
def _column_name(names, k):
    return f"column {k} ({names[k]})" if names.get(k) else f"column {k}"


def _expression(site: dict, k: int, finding: dict, names: Dict[int, str]) -> str:
    f = _fields_by_position(site).get(k) or {}
    if not f:
        if k == 1 and site.get("leading"):
            return f"{_short_place(site)} prints the word '{site['leading']}'"      # a literal word, not a conversion
        return f"{_short_place(site)} prints no conversion at column {k}"
    if f.get("shape") == "conditional_literal":
        when = "0" if f.get("sentinel_when") == "zero" else "not 0"
        return f"{_short_place(site)} prints {f.get('literal')} when {f.get('condition_subject') or f.get('condition')} " \
               f"is {when}, else {f.get('value_text')}"
    if f.get("shape") == "literal":
        return f"{_short_place(site)} prints the literal {f.get('literal')}"
    what = {"field": "a field" + (f" of {f['base_type']}" if f.get("base_type") else ""), "plain": "a variable",
            "cast": "a cast"}.get(f.get("shape"), "an expression")
    text = f"{_short_place(site)} prints {f.get('text')}, {what}, under no condition"
    if finding.get("literal") is not None and finding.get("condition_column"):
        subject = (_fields_by_position(site).get(finding["condition_column"]) or {}).get("text", "")
        value = "0" if finding.get("when") == "zero" else "not 0"
        text += (f"; whether it is {finding['literal']} when {subject or _column_name(names, finding['condition_column'])}"
                 f" is {value} depends on code this check did not follow (it follows no data flow)")
    return text


def _header(g: dict) -> str:
    if g["declared"] and g["certainty"] == "confirmed":
        return f"{g['declared'][0]} (declared in formats.toml)"
    readers = list(g["readers"].values())
    if not readers:
        return "a line printed by " + " and ".join(_short_place(p) for p in g["producers"]) + " (linked to each other)"
    r = readers[0]
    module = _short(r["file"]).rsplit(".", 1)[0]
    parts = [f"inferred from {r['arity']} columns read by {module}.{r['function']}"]
    for l in g["links"]:
        if l["origin"] != "inferred" or l["certainty"] not in STRONG:
            continue
        for s in l["signs"]:
            if s["sign"] in ("names", "invocation", "names_other", "source"):
                parts.append(s["text"])
    seen, kept = set(), []
    for p in parts:
        if p not in seen:
            seen.add(p)
            kept.append(p)
    name = g["declared"][0] if g["declared"] else "a line format"
    note = f"; the declaration {g['declared'][0]} does not resolve" if g["declared"] else ""
    return f"{name} ({'; '.join(kept)}{note})"


def finding_text(g: dict, f: dict) -> str:
    names = g["names"]
    k = f["column"]
    if k is None:
        return f"{_header(g)}: {f['certainty']} disagreement on the number of columns: {f['detail']}."
    word = {"differ_unboundable": "disagreement of shape" if f["certainty"] == "confirmed" else "disagreement",
            "differ_boundable": "disagreement"}[f["outcome"]]
    when = ""
    if f.get("condition_column"):
        when = f" when {_column_name(names, f['condition_column'])} is {'0' if f['when'] == 'zero' else 'not 0'}"
    lines = [f"{_header(g)}: {f['certainty']} {word} on {_column_name(names, k)}{when}."]
    if f.get("why") == "type":
        lines.append("  " + f["detail"])
    else:
        for p in g["producers"]:
            lines.append("  " + _expression(p, k, f, names))
    for note in f["declared_notes"]:
        lines.append("  " + note)
    if f["accepted"]:
        lines.append(f"  accepted as divergent: {f['accepted']}")
    if f["readers"]:
        lines.append("  readers: " + "; ".join(_reader_text(d) for d in f["readers"]) + ".")
    lines.append("  " + f["impact"])
    return "\n".join(lines)


def _reader_text(d: dict) -> str:
    place = f"{_short(d['file'])}:{d['line']}"
    guards = d.get("guards") or []
    g = guards[0] if guards else {}
    if d["condition"] == "guarded":
        return f"{place} reads {d['field']} only under `{g.get('test')}` (line {g.get('line')}) ({d['certainty']})"
    if d["condition"] == "guarded through a variable":
        t = g["through"][0]
        return (f"{place} reads {d['field']} only under `{g.get('test')}` (line {g.get('line')}), through {t['name']} "
                f"(line {t['line']}, a test of {', '.join(t['fields'])}) ({d['certainty']})")
    if d["condition"] == "caller's guard":
        via = d.get("via") or ""
        caller = _short(via.rsplit(":", 1)[0])
        return (f"{place} reads {d['field']}, reached from {caller}:{via.rsplit(':', 1)[-1]} only under the caller's "
                f"`{g.get('test')}` ({caller}:{g.get('line')}) ({d['certainty']})")
    return f"{place} reads {d['field']} under no guard on another column ({d['certainty']})"


def group_text(g: dict, group_findings: List[dict]) -> str:
    if len(g["producers"]) == 1:
        p = g["producers"][0]
        readers = ", ".join(f"{_short(r['file']).rsplit('.', 1)[0]}.{r['function']} ({_short_place(r)})"
                            for r in g["readers"].values())
        signs = sorted({s["sign"] for l in g["links"] for s in l["signs"] if l["certainty"] in STRONG})
        return (f"{_short_place(p)} prints a {p['arity']} column line"
                + (f" led by '{p['leading']}'" if p.get("leading") else "")
                + f", read by {readers} ({g['certainty']} link: {', '.join(signs)}): one producer, nothing to compare.")
    differ = [f for f in group_findings]
    if not differ:
        return (f"{_header(g)}: the {len(g['producers'])} producers ({', '.join(_short_place(p) for p in g['producers'])}) "
                f"agree on every column ({g['certainty']}" + ("" if g["certainty"] == "confirmed" else
                                                              ": the link is inferred") + ").")
    return "\n".join(f["text"] for f in differ)


# -- the command
def run(repo: Path, index: Path, clang: Optional[str] = None, declared: Optional[Path] = None,
        recorded: Optional[Path] = None, workers: int = 4) -> dict:
    from contextcloud.formats.record import record
    from contextcloud.store import Store
    s = Store(Path(index))
    try:
        got = record(Path(repo), s.db, clang, recorded, declared, workers=workers)
    finally:
        s.db.commit()
        s.db.close()
    if got["engine"] is None:
        return {"repo": str(Path(repo).resolve()), "exit": 2, "why": got["meta"]["why"], "groups": [], "findings": [],
                "sites": [], "links": [], "meta": got["meta"]}
    result = check(got["sites"], got["links"], got["depends"], got["declarations"])
    producers = [x for x in got["sites"] if x["language"] == "c" and x["role"] == "emits" and x["fixed_arity"]]
    live = [f for f in result["findings"] if not f["accepted"]]
    status = 3 if live else (2 if not producers else 0)
    return {"repo": str(Path(repo).resolve()), "engine": got["engine"], "version": got["version"],
            "exit": status, "why": "" if producers else "no line of fixed arity was found",
            "groups": result["groups"], "findings": result["findings"],
            "sites": [_public_site(x) for x in got["sites"]], "depends": got["depends"],
            "links": [_public_link(l) for l in got["links"]], "declarations": got["declarations"],
            "stale": got["stale"], "unreadable_python": got.get("unreadable_python", []), "meta": got["meta"],
            "counts": _counts(got)}


def _public_site(s: dict) -> dict:
    return {k: v for k, v in s.items() if k != "id"} | {"site": s["id"]}


def _public_link(l: dict) -> dict:
    return {**{k: v for k, v in l.items() if k not in ("a", "b")}, "a": _place(l["a"]), "a_col": l["a"]["col"],
            "b": _place(l["b"]), "b_col": l["b"]["col"]}


def _counts(got: dict) -> dict:
    from collections import Counter
    sites = got["sites"]
    c = [s for s in sites if s["language"] == "c"]
    unknown_reasons = Counter(re.sub(r": .*", "", s["reason"]) for s in c if s["certainty"] == "unknown")
    return {"c_sites": len(c), "c_by_certainty": dict(Counter(s["certainty"] for s in c)),
            "c_fixed_arity": sum(s["fixed_arity"] for s in c), "c_unknown_reasons": dict(unknown_reasons),
            "python_reads": sum(1 for s in sites if s["language"] == "python"),
            "python_by_certainty": dict(Counter(s["certainty"] for s in sites if s["language"] == "python")),
            "links_by_certainty": dict(Counter(f"{l['origin']} {l['certainty']}" for l in got["links"])),
            "links_on_arity_and_conversions_only": sum(1 for l in got["links"] if l["origin"] == "inferred"
                                                       and l["certainty"] == "unknown")}


def as_text(report: dict) -> str:
    if report.get("why") and report["exit"] == 2 and not report.get("groups"):
        return f"Format contracts of {report['repo']}: {report['why']}."
    counts = report.get("counts", {})
    lines = [f"Format contracts of {report['repo']} ({report.get('version') or report.get('engine')}): "
             f"{counts.get('c_sites', 0)} C sites ({counts.get('c_fixed_arity', 0)} lines of fixed arity), "
             f"{counts.get('python_reads', 0)} Python reads, {len(report['groups'])} formats, "
             f"{len([f for f in report['findings'] if not f['accepted']])} differences."]
    for g in report["groups"]:
        lines.append("")
        lines.append(g["text"])
    if report.get("stale"):
        lines.append("\nNot read (changed since recorded): " + ", ".join(report["stale"]))
    return "\n".join(lines)
