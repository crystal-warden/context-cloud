"""Links between format sites (K3): declared in `formats.toml`, or inferred from signs, never one for the other.

**Declared.** `formats.toml` at the repository root, one `[[format]]` table each: `id`,
`statement` (the field names in order, after an optional `...:` lead), `producers` and `consumers` as
`path::function`, and optional `[format.fields.<name>]` tables with `position`, `meaningful_when` (`<field> != 0` or
`<field> == 0`), `sentinel` and `divergent` with a `reason`. A named site **resolves** when the function holds exactly
one fixed arity site of the role (several are narrowed to the statement's arity). Every pair of a resolved declaration
is a `declared, confirmed` link; a site that does not resolve makes the declaration's links `unknown` with the reason
("declared site not found"), so a declaration cannot outlive the code it names.

**Inferred**, between a C producer of fixed arity and a Python reader with an
arity: `arity` (equal, or within the reader's bound), `conversions` (every part's conversion accepts what the producer
prints there: `int()` takes `%d %i %u` and `%o` but not hex, `float()` takes those and floating, a word only where
the reader skips it), `names` (the reader's field names, in order and together, in a comment of the producer's file
header or within a few lines above the call), `source` (the reader's module holds a path literal ending in the
producer's file name), `invocation` (the reader's module compiles that file, or runs a binary named after it). When
every build the module makes of the file leaves the print out under that build's `-D` and `-U` flags (a preprocessor
branch, or a static function nothing compiled in reaches: compiled.py), the link is `unknown` with the reason, whatever
the other signs. A reader that tests a leading word takes only producers whose line starts with it. Arity
and conversions alone are `unknown`; with any further sign `candidate`; never `confirmed`, however many signs (Q2).
Two producers are linked to each other when their literals are identical, they print at least 4 columns, and one's
file names the other in a comment (`identical_literal`, `names_other`): `candidate`.

Every sign is kept with the file and line it was read at, so the words can say why the link exists, and a reader can
check each sign against its line.
"""
from __future__ import annotations

import hashlib
import re
import tomllib
from pathlib import Path
from typing import Dict, List, Optional, Tuple

INT_ACCEPTS = set("diuo")
FLOAT_ACCEPTS = set("diuoeEfFgGaA")
NAMES_NEAR = 6


# -- the comments of a C file
def comments(text: str) -> List[Tuple[int, int, str]]:
    """Every comment of a C text: (first line, last line, its text), `/* */` and runs of `//` lines."""
    out, i, n = [], 0, len(text)
    while i < n:
        if text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append((text.count("\n", 0, i) + 1, text.count("\n", 0, j) + 1, text[i:j]))
            i = j
        elif text.startswith("//", i):
            j = text.find("\n", i)
            j = n if j < 0 else j
            first = text.count("\n", 0, i) + 1
            if out and out[-1][2].startswith("//") and out[-1][1] == first - 1:
                out[-1] = (out[-1][0], first, out[-1][2] + "\n" + text[i:j])
            else:
                out.append((first, first, text[i:j]))
            i = j
        elif text[i] in "\"'":
            quote, j = text[i], i + 1
            while j < n and text[j] != quote and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            i = j + 1
        else:
            i += 1
    return out


def _words(text: str, first_line: int) -> List[Tuple[str, int]]:
    out = []
    for offset, line in enumerate(text.split("\n")):
        for m in re.finditer(r"[A-Za-z_][A-Za-z0-9_]*", line):
            out.append((m.group(0), first_line + offset))
    return out


def names_in_order(text: str, names: List[str], call_line: int) -> Optional[Tuple[int, int]]:
    """The lines where `names` appear, in order and together, in the file's header comment or a comment ending within
    NAMES_NEAR lines above the call; None when they do not."""
    if len(names) < 2:
        return None
    blocks = comments(text)
    code_start = next((i + 1 for i, line in enumerate(text.split("\n"))
                       if line.strip() and not line.strip().startswith(("/*", "*", "//")) and
                       not any(a <= i + 1 <= b for a, b, _ in blocks)), 1)
    for first, last, body in blocks:
        header = last < code_start
        near = 0 <= call_line - last <= NAMES_NEAR
        if not (header or near):
            continue
        words = _words(body, first)
        tokens = [w for w, _ in words]
        for start in range(len(tokens) - len(names) + 1):
            if tokens[start:start + len(names)] == names:
                return words[start][1], words[start + len(names) - 1][1]
    return None


def names_other(text: str, other_stem: str) -> Optional[int]:
    """The first line of a comment of `text` that names `other_stem` as a word."""
    for first, _, body in comments(text):
        for word, line in _words(body, first):
            if word == other_stem:
                return line
    return None


# -- conversions
def accepts(reader: Optional[str], field: Optional[dict]) -> bool:
    """Whether a reader's conversion of one part accepts what the producer prints at that position."""
    if reader in (None, "", "skipped"):
        return True
    if field is None:                                  # a literal word
        return False
    letter = (field.get("conversion") or "%")[-1]
    if reader == "int":
        return letter in INT_ACCEPTS
    if reader == "float":
        return letter in FLOAT_ACCEPTS
    return False


def _leads(p: dict, wanted: str) -> bool:
    """Whether a producer's line starts with one of the words a reader names (`m`, `m|q`, a prefix `m*`)."""
    word = p.get("leading")
    if not word:
        return False
    return any(word.startswith(w[:-1]) if w.endswith("*") else word == w for w in wanted.split("|"))


def _conversion_words(reader: Optional[str], printed: str) -> str:
    """How a reader takes one printed conversion: `int() for %u`, or `text for %d` when it converts nothing there."""
    if reader in ("int", "float"):
        return f"{reader}() for {printed}"
    if reader == "skipped":
        return f"skipped for {printed}"
    if reader == "unread":
        return f"{printed} past what is read"
    return f"text for {printed}"


def _producer_fields(site: dict) -> Dict[int, dict]:
    return {f["position"]: f for f in site.get("fields", []) if f.get("position")}


def _place(site: dict) -> str:
    return f"{site['file']}:{site['line']}"


def _short(file: str) -> str:
    return file.rsplit("/", 1)[-1]


def infer(producers: List[dict], readers: List[dict], facts: Dict[str, dict], c_texts: Dict[str, str],
          summaries: Optional[Dict[str, dict]] = None) -> List[dict]:
    """Every inferred link (see the module's docstring); unknown links are kept, for the count."""
    links = []
    for p in producers:
        p_fields = _producer_fields(p)
        p_name = _short(p["file"])
        p_stem = p_name.rsplit(".", 1)[0]
        for q in readers:
            if not q.get("arity"):
                continue
            kind = q.get("arity_kind") or "exact"
            if not ((kind == "exact" and p["arity"] == q["arity"]) or (kind == "at_least" and p["arity"] >= q["arity"])
                    or (kind == "at_most" and p["arity"] <= q["arity"])):
                continue
            wanted = q.get("leading")
            if wanted and not _leads(p, wanted):
                continue                               # the reader takes only lines led by another word (round 2 (c))
            if any(_leads(p, word) for word in q.get("excluded_leading") or []):
                continue                               # the reader turns this line's word away (round 3)
            conversions = q.get("conversions") or {}
            if not all(accepts(conversions.get(str(k), q.get("conversion")), p_fields.get(k))
                       for k in range(1, p["arity"] + 1)):
                continue
            bound = {"exact": "", "at_least": "at least ", "at_most": "at most "}[kind]
            signs = [{"sign": "arity", "file": q["file"], "line": q["line"],
                      "text": f"{p['arity']} columns printed at {_short(p['file'])}:{p['line']}, {bound}{q['arity']} "
                              f"read at {_short(q['file'])}:{q['line']}"},
                     {"sign": "conversions", "file": q["file"], "line": q["line"],
                      "text": "every part's conversion accepts what is printed there ("
                              + ", ".join(sorted({_conversion_words(
                                  conversions.get(str(k), q.get("conversion")) if k <= q["arity"] or kind != "at_least"
                                  else "unread", p_fields[k]["conversion"]) for k in p_fields}))
                              + ")"}]
            spot = names_in_order(c_texts.get(p["file"], ""), q.get("names") or [], p["line"])
            if spot:
                signs.append({"sign": "names", "file": p["file"], "line": spot[0], "end_line": spot[1],
                              "text": f"{_short(p['file'])}:{spot[0]}" + (f"-{spot[1]}" if spot[1] != spot[0] else "")
                                      + f" names the {len(q['names'])} fields in order"})
            fact = facts.get(q["file"]) or {}
            lit = next((l for l in fact.get("c_literals", []) if _short(l["value"]) == p_name), None)
            if lit:
                signs.append({"sign": "source", "file": q["file"], "line": lit["line"],
                              "text": f"{_short(q['file'])}:{lit['line']} holds the path literal '{lit['value']}'"})
            invocation, left_out = _invocation(fact, p, p_name, p_stem, q["file"], c_texts.get(p["file"], ""),
                                               (summaries or {}).get(p["file"]))
            if invocation:
                signs.append(invocation)
            further = [s for s in signs if s["sign"] not in ("arity", "conversions")]
            if left_out:
                certainty, reason = "unknown", left_out
            elif further:
                certainty, reason = "candidate", ""
            else:
                certainty, reason = "unknown", "arity and conversions only: too many lines share them"
            links.append({"a": p, "b": q, "kind": "producer-consumer", "origin": "inferred",
                          "certainty": certainty, "signs": signs, "reason": reason})
    for i, p1 in enumerate(producers):
        for p2 in producers[i + 1:]:
            if p1["file"] == p2["file"] or p1.get("literal") != p2.get("literal") or (p1.get("arity") or 0) < 4:
                continue
            signs = [{"sign": "identical_literal", "file": p1["file"], "line": p1["line"],
                      "text": f"{_short(p1['file'])}:{p1['line']} and {_short(p2['file'])}:{p2['line']} print the same "
                              f"{p1['arity']} column literal"}]
            for here, other in ((p1, p2), (p2, p1)):
                line = names_other(c_texts.get(here["file"], ""), _short(other["file"]).rsplit(".", 1)[0])
                if line:
                    signs.append({"sign": "names_other", "file": here["file"], "line": line,
                                  "text": f"{_short(here['file'])}:{line} names "
                                          f"{_short(other['file']).rsplit('.', 1)[0]}"})
            if len(signs) > 1:
                links.append({"a": p1, "b": p2, "kind": "producer-producer", "origin": "inferred",
                              "certainty": "candidate", "signs": signs, "reason": ""})
    return links


def _invocation(fact: dict, p: dict, p_name: str, p_stem: str, q_file: str, text: str,
                summary: Optional[dict]) -> Tuple[Optional[dict], Optional[str]]:
    """The invocation sign, and, when every build the reader's module makes of the producer's file leaves the print
    out under its `-D` and `-U` flags (round 2 (d)), why: then the link is not made from this sign or any other."""
    from contextcloud.formats.compiled import compiled_in, parse_flags
    builds = [c for c in fact.get("subprocess", []) if c["compiles"] and any(_short(s["file"]) == p_name
                                                                          for s in c["sources"])]
    runs = [c for c in fact.get("subprocess", []) if c["first"] and _short(c["first"]) == p_stem]
    others = [c["line"] for c in fact.get("subprocess", []) if not c["literal_argv"]]
    if builds:
        verdicts = []
        for c in builds:
            defined, undefined = parse_flags(c.get("defines") or [])
            verdict, why = compiled_in(p, text, (summary or {}).get("functions"), (summary or {}).get("file_scope"),
                                       defined, undefined) if text else ("undecided", "no text")
            verdicts.append((c, verdict, why))
        kept = [v for v in verdicts if v[1] != "out"]
        if not kept:
            return None, "; ".join(f"the build at {_short(q_file)}:{c['line']} ({' '.join(c['defines']) or 'no -D'}) "
                                   f"leaves {p_name}:{p['line']} out: {why}" for c, _, why in verdicts)
        c, verdict, why = kept[0]
        through = next(s["through"] for s in c["sources"] if _short(s["file"]) == p_name)
        text_ = f"{_short(q_file)}:{c['line']} compiles {p_name} ({through}) with {c['first']}"
        if c.get("defines"):
            text_ += " " + " ".join(c["defines"])
            if verdict == "undecided":
                text_ += f" (whether {p_name}:{p['line']} is compiled in is not decided: {why})"
        if others:
            text_ += "; it runs a binary at " + ", ".join(f":{n}" for n in others) + \
                     " (the argv is built at run time and not followed)"
        return {"sign": "invocation", "file": q_file, "line": c["line"], "text": text_,
                "defines": c.get("defines") or []}, None
    if runs:
        c = runs[0]
        return {"sign": "invocation", "file": q_file, "line": c["line"],
                "text": f"{_short(q_file)}:{c['line']} runs {c['first']}"}, None
    return None, None


# -- declared
def load_declarations(path: Path) -> Tuple[List[dict], str]:
    """The `[[format]]` tables of a declaration file, and the file's hash."""
    raw = Path(path).read_bytes()
    data = tomllib.loads(raw.decode("utf-8"))
    out = []
    for entry in data.get("format", []):
        statement = entry.get("statement", "")
        body = statement.split(":", 1)[1] if ":" in statement else statement
        out.append({"id": entry["id"], "statement": statement, "names": body.split(),
                    "producers": list(entry.get("producers", [])), "consumers": list(entry.get("consumers", [])),
                    "fields": dict(entry.get("fields", {}))})
    return out, hashlib.sha256(raw).hexdigest()


def _function_matches(site: dict, function: str) -> bool:
    name = site.get("function") or ""
    return name == function or name.split(".")[-1] == function


def resolve(decl: dict, role: str, ref: str, sites: List[dict]) -> dict:
    path, _, function = ref.partition("::")
    wanted = "emits" if role == "producer" else "reads"
    found = [s for s in sites if s["file"] == path and s["role"] == wanted and _function_matches(s, function)
             and (s.get("fixed_arity") or s.get("arity"))]
    if len(found) > 1 and decl["names"]:
        found = [s for s in found if s.get("arity") == len(decl["names"])]
    if len(found) == 1:
        return {"status": "resolved", "site": found[0]}
    if not found:
        return {"status": "not found", "site": None,
                "reason": f"declared site not found: no {'line printed' if role == 'producer' else 'line read'} in "
                          f"{function} of {path}"}
    return {"status": "ambiguous", "site": None,
            "reason": f"declared site ambiguous: {len(found)} sites in {function} of {path}"}


def declared(decls: List[dict], sites: List[dict], source: str, digest: str) -> Tuple[List[dict], List[dict]]:
    """(declaration rows, declared links) for every declared format."""
    rows, links = [], []
    for decl in decls:
        resolved = {}
        for role, refs in (("producer", decl["producers"]), ("consumer", decl["consumers"])):
            for ref in refs:
                got = resolve(decl, role, ref, sites)
                resolved[(role, ref)] = got
                rows.append({"format_id": decl["id"], "role": role, "ref": ref,
                             "site": got["site"]["id"] if got["site"] else None, "status": got["status"],
                             "reason": got.get("reason", ""), "source": source, "sha256": digest,
                             "statement": decl["statement"], "fields": decl["fields"]})
        missing = [g["reason"] for g in resolved.values() if g["status"] != "resolved"]
        prods = [g["site"] for (role, _), g in resolved.items() if role == "producer" and g["site"]]
        cons = [g["site"] for (role, _), g in resolved.items() if role == "consumer" and g["site"]]
        certainty = "unknown" if missing else "confirmed"
        reason = "; ".join(missing)
        sign = [{"sign": "declared", "file": source, "line": 0, "text": f"declared as {decl['id']} in {source}"}]
        for p in prods:
            for q in cons:
                links.append({"a": p, "b": q, "kind": "producer-consumer", "origin": "declared",
                              "certainty": certainty, "signs": sign, "declared_id": decl["id"], "reason": reason})
        for i, p1 in enumerate(prods):
            for p2 in prods[i + 1:]:
                links.append({"a": p1, "b": p2, "kind": "producer-producer", "origin": "declared",
                              "certainty": certainty, "signs": sign, "declared_id": decl["id"], "reason": reason})
    return rows, links
