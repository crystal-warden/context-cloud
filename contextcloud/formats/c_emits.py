"""The C producer sites (K1 emits) and the C reading sites, from clang's JSON AST (clang_ast.py).

Every call of the printf family (`printf`, `fprintf`, `dprintf`, `sprintf`, `snprintf` and their `v` forms) is a
**site**: where it is (file, line and column of the call, the expansion's place for a call written in a macro), the
function it is in, the format literal, the stream (`stdout`, `stderr`, `file`, `fd`, `buffer`), and per conversion a
**field**: its position among the line's whitespace separated tokens, the conversion, its type class (`signed`,
`unsigned`, `float`, `char`, `text`, `pointer`) and width class (the length modifier, `int` when there is none), the
argument's type as clang gives it (`qualType`), and the argument's **shape**: `plain` (a variable), `field` (a struct
member), `cast`, `literal`, `conditional_literal` (`c ? x : -1`, with the literal, its branch, the condition's text and,
when the condition is what another column prints, that column and whether the literal is printed when it is zero or
not), or `other`. The scanf family is recorded as `reads` sites, with their literal and no claim (the second slice).

**A line of fixed arity** is what the first slice compares: the literal ends in `\\n`, every token is one numeric
conversion except that the first may be a literal word (`counters %llu ...`), and the call is not part of a line
printed in a loop. Everything else is kept with its kind: `text` (a message, or a line with `%s`), `part` (does not end
the line, or part of a line in a loop), `buffer` (written into memory, not a stream).

**Certainty.** `confirmed`: one literal, every conversion
understood, the argument count matches, the file parsed with no error. `candidate`: a varargs forward, a conversion not
understood, a count that does not match, or part of a line printed in a loop. `unknown`: the file did not parse (the
reason gives clang's first error and the count), or the format is not a literal.

**Recall.** A call the parse did not show (an inactive preprocessor branch, a macro body, a file that did not parse) is
still a site: `lexical_sites` finds every call of the two families in the text, outside comments and strings, and any
the AST did not give is recorded `unknown` with the reason.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from contextcloud.formats.clang_ast import (FORMAT_FUNCTIONS, PRINTF_FAMILY, SCANF_FAMILY, begin, callee, nodes,
                                            spelled)

FORMAT_ARG = {"printf": 0, "fprintf": 1, "dprintf": 1, "sprintf": 1, "snprintf": 2, "vprintf": 0, "vfprintf": 1,
              "vdprintf": 1, "vsprintf": 1, "vsnprintf": 2, "scanf": 0, "fscanf": 1, "sscanf": 1, "vscanf": 0,
              "vfscanf": 1, "vsscanf": 1}
CONVERSION = re.compile(r"%(?P<flags>[-+ #0']*)(?P<width>\*|\d+)?(?:\.(?P<precision>\*|\d*))?"
                        r"(?P<length>hh|h|ll|l|j|z|t|L|q)?(?P<conversion>[diouxXeEfFgGaAcspnm%])")
TYPE_CLASS = {**dict.fromkeys("di", "signed"), **dict.fromkeys("ouxX", "unsigned"),
              **dict.fromkeys("eEfFgGaA", "float"), "c": "char", "s": "text", "m": "text", "p": "pointer",
              "n": "count"}
NUMERIC = ("signed", "unsigned", "float")
LOOPS = ("ForStmt", "WhileStmt", "DoStmt")
BUFFER_WRITERS = ("sprintf", "snprintf", "vsprintf", "vsnprintf")
WRAPPERS = ("ImplicitCastExpr", "ParenExpr", "ConstantExpr")
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "'": "'", "a": "\a", "b": "\b", "f": "\f",
            "v": "\v", "?": "?", "e": "\x1b"}


# -- the literal
def decode_literal(value: str) -> str:
    """A C string literal as clang prints it (`"%u %u\\n"`, quotes included) to the characters it holds. clang writes a
    byte outside ASCII as an octal (or hex) escape, so escapes are bytes, and the bytes are read as UTF-8: the em dash
    of `"a \\342\\200\\224 b"` is one character, not three."""
    text = value
    if text[:1] in "LuU8" and '"' in text:
        text = text[text.index('"'):]
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        text = text[1:-1]
    out, i = bytearray(), 0
    while i < len(text):
        ch = text[i]
        if ch != "\\" or i + 1 >= len(text):
            out += ch.encode("utf-8")
            i += 1
            continue
        nxt = text[i + 1]
        if nxt in _ESCAPES:
            out += _ESCAPES[nxt].encode("utf-8")
            i += 2
        elif nxt == "x":
            m = re.match(r"[0-9a-fA-F]+", text[i + 2:])
            out += bytes([int(m.group(0), 16) & 0xFF]) if m else b"x"
            i += 2 + (len(m.group(0)) if m else 0)
        elif nxt in "01234567":
            m = re.match(r"[0-7]{1,3}", text[i + 1:])
            out += bytes([int(m.group(0), 8) & 0xFF])
            i += 1 + len(m.group(0))
        else:
            out += nxt.encode("utf-8")
            i += 2
    return out.decode("utf-8", errors="replace")


def conversions(literal: str) -> List[dict]:
    """Every conversion of a printf literal, in order: its text, flags, width, precision, length, conversion letter,
    and how many arguments it takes (a `*` width or precision takes one more). `%%` is not a conversion."""
    out = []
    for m in CONVERSION.finditer(literal):
        if m.group("conversion") == "%":
            continue
        takes = 1 + (m.group("width") == "*") + (m.group("precision") == "*")
        out.append({"text": m.group(0), "start": m.start(), "end": m.end(), "length": m.group("length") or "",
                    "conversion": m.group("conversion"), "takes": takes if m.group("conversion") != "m" else 0})
    return out


def not_understood(literal: str) -> List[str]:
    """The `%` sequences of a literal the closed grammar does not read."""
    bad, i = [], 0
    while i < len(literal):
        if literal[i] != "%":
            i += 1
            continue
        m = CONVERSION.match(literal, i)
        if m:
            i = m.end()
        else:
            bad.append(literal[i:i + 3])
            i += 1
    return bad


# -- expressions
def strip(node: dict) -> dict:
    while node.get("kind") in WRAPPERS and node.get("inner"):
        node = node["inner"][0]
    return node


def _span(node: dict) -> Optional[Tuple[str, int, int]]:
    rng = node.get("range") or {}
    b, e = rng.get("begin") or {}, rng.get("end") or {}
    b, e = b.get("expansionLoc", b), e.get("expansionLoc", e)
    if not b.get("file") or b.get("file") != e.get("file") or "offset" not in b or "offset" not in e:
        return None
    return b["file"], b["offset"], e["offset"] + e.get("tokLen", 0)


def source_text(node: dict, texts: Dict[str, bytes]) -> str:
    span = _span(node)
    if span is None or span[0] not in texts:
        return ""
    raw = texts[span[0]][span[1]:span[2]].decode("utf-8", errors="replace")
    return re.sub(r"\s+", " ", raw).strip()


def literal_value(node: dict) -> Optional[str]:
    """The value of an integer, float or character literal, or a negated one (`-1`); None for anything else."""
    node = strip(node)
    kind = node.get("kind")
    if kind in ("IntegerLiteral", "FloatingLiteral", "CharacterLiteral"):
        return str(node.get("value"))
    if kind == "UnaryOperator" and node.get("opcode") in ("-", "+") and node.get("inner"):
        inner = literal_value(node["inner"][0])
        return (("-" if node["opcode"] == "-" else "") + inner) if inner is not None else None
    if kind == "CStyleCastExpr" and node.get("inner"):
        return literal_value(node["inner"][0])
    return None


def _condition(cond: dict, texts) -> Tuple[str, bool]:
    """The condition's subject text, and whether the condition is true when that subject is nonzero."""
    cond = strip(cond)
    if cond.get("kind") == "UnaryOperator" and cond.get("opcode") == "!" and cond.get("inner"):
        subject, truthy = _condition(cond["inner"][0], texts)
        return subject, not truthy
    if cond.get("kind") == "BinaryOperator" and cond.get("opcode") in ("!=", "==") and len(cond.get("inner", [])) == 2:
        left, right = cond["inner"]
        if literal_value(right) == "0":
            subject, truthy = _condition(left, texts)
            return subject, truthy if cond["opcode"] == "!=" else not truthy
    return source_text(cond, texts), True


def shape(arg: dict, texts) -> dict:
    """An argument's shape (see the module's docstring)."""
    node = strip(arg)
    kind = node.get("kind")
    out = {"text": source_text(node, texts), "qual_type": (node.get("type") or {}).get("qualType", "")}
    if kind == "CStyleCastExpr" and node.get("inner"):
        inner = shape(node["inner"][0], texts)
        if inner["shape"] == "conditional_literal":
            return {**inner, "text": out["text"], "qual_type": out["qual_type"]}
        return {**out, "shape": "cast"}
    if literal_value(node) is not None:
        return {**out, "shape": "literal", "literal": literal_value(node)}
    if kind == "DeclRefExpr":
        return {**out, "shape": "plain"}
    if kind == "MemberExpr":
        base = strip(node["inner"][0]) if node.get("inner") else {}
        base_type = re.sub(r"\s*\*$", "", re.sub(r"^const\s+", "", (base.get("type") or {}).get("qualType", ""))).strip()
        return {**out, "shape": "field", "base_type": base_type}
    if kind == "ConditionalOperator" and len(node.get("inner", [])) == 3:
        cond, yes, no = node["inner"]
        lit_yes, lit_no = literal_value(yes), literal_value(no)
        if (lit_yes is None) != (lit_no is None):
            subject, truthy = _condition(cond, texts)
            # the literal is printed when the condition is false (`c ? x : -1`) or true (`c ? -1 : x`)
            printed_when_true = lit_yes is not None
            when_nonzero = printed_when_true == truthy
            return {**out, "shape": "conditional_literal", "literal": lit_yes if lit_yes is not None else lit_no,
                    "condition": source_text(cond, texts), "condition_subject": subject,
                    "sentinel_when": "nonzero" if when_nonzero else "zero",
                    "value_text": source_text(no if printed_when_true else yes, texts)}
    return {**out, "shape": "other"}


# -- sites
def _function(ancestors) -> Optional[str]:
    for node in reversed(ancestors):
        if node.get("kind") == "FunctionDecl":
            return node.get("name")
    return None


def _format_literal(call: dict, name: str) -> Optional[dict]:
    args = (call.get("inner") or [])[1:]
    index = FORMAT_ARG.get(name, 0)
    if index >= len(args):
        return None
    node = strip(args[index])
    return node if node.get("kind") == "StringLiteral" else None


def _no_newline_print_in(loop: dict) -> bool:
    for node, _ in nodes(loop):
        if node.get("kind") != "CallExpr":
            continue
        name = callee(node)
        if name in PRINTF_FAMILY and name not in BUFFER_WRITERS:
            lit = _format_literal(node, name)
            if lit is not None and not decode_literal(lit.get("value", "")).endswith("\n"):
                return True
    return False


def _stream(call: dict, name: str) -> str:
    if name in ("printf", "vprintf"):
        return "stdout"
    if name in ("dprintf", "vdprintf"):
        return "fd"
    if name in BUFFER_WRITERS:
        return "buffer"
    first = strip((call.get("inner") or [{}, {}])[1]) if len(call.get("inner") or []) > 1 else {}
    if first.get("kind") == "DeclRefExpr":
        target = (first.get("referencedDecl") or {}).get("name")
        if target in ("stdout", "stderr"):
            return target
    return "file"


def tokens_of(literal: str, convs: List[dict]) -> Tuple[bool, List[dict]]:
    """The whitespace separated tokens of a line literal (without its newline), each a conversion or a word, and
    whether the line is of fixed arity in the slice's sense (every token one numeric conversion, the first may be a
    word)."""
    body = literal[:-1] if literal.endswith("\n") else literal
    by_start = {c["start"]: c for c in convs}
    out, fixed = [], True
    for m in re.finditer(r"\S+", body):
        token = m.group(0)
        conv = by_start.get(m.start())
        if conv is not None and conv["end"] == m.end():
            out.append({"token": token, "conversion": conv})
            if TYPE_CLASS.get(conv["conversion"]) not in NUMERIC:
                fixed = False
        else:
            out.append({"token": token, "conversion": None})
            if "%" in token or len(out) > 1:
                fixed = False
    if not convs:
        fixed = False
    return fixed, out


def sites_of(ast: dict, texts: Dict[str, bytes], meta: dict) -> List[dict]:
    """Every printf and scanf family call of a dump (locations explicit), in repository files, one row each."""
    rows: List[dict] = []
    errors = meta.get("errors", 0)
    for node, ancestors in nodes(ast):
        if node.get("kind") != "CallExpr":
            continue
        name = callee(node)
        if name not in FORMAT_FUNCTIONS:
            continue
        rng = node.get("range") or {}
        loc_raw = rng.get("begin") or {}
        loc = begin(node)
        spell = spelled(loc_raw)
        file = loc.get("file")
        if not file or Path(file).is_absolute():
            continue
        row = {"file": file, "language": "c", "line": loc.get("line"), "col": loc.get("col"),
               "spelling": [spell.get("file"), spell.get("line"), spell.get("col")],
               "in_macro": "spellingLoc" in loc_raw, "call": name, "function": _function(ancestors),
               "role": "reads" if name in SCANF_FAMILY else "emits", "stream": _stream(node, name), "literal": None,
               "arity": None, "fixed_arity": False, "kind": None, "fields": [], "leading": None,
               "certainty": "confirmed", "reason": "", "version": meta.get("version", ""),
               "flags_source": meta.get("flags_source", ""), "flags": list(meta.get("flags") or [])}
        rows.append(row)
        lit = _format_literal(node, name)
        if errors:
            row.update(certainty="unknown",
                       reason=f"the file did not parse: {meta.get('first_error', '')} ({errors} errors)")
        if lit is None:
            row.update(certainty="unknown", reason=row["reason"] or "the format is not a literal (built at run time "
                                                                    "or passed in)")
            continue
        literal = decode_literal(lit.get("value", ""))
        row["literal"] = literal
        if row["role"] == "reads":
            row.update(kind="reads", certainty="unknown",
                       reason=row["reason"] or "a reading site (scanf family), recorded for the second slice; no claim")
            continue
        convs = conversions(literal)
        args = (node.get("inner") or [])[1 + FORMAT_ARG.get(name, 0) + 1:]
        reasons = []
        bad = not_understood(literal)
        if name.startswith("v"):
            reasons.append("a varargs forward (va_list): the arguments are the caller's")
        if bad:
            reasons.append("conversion not understood: " + ", ".join(bad))
        wanted = sum(c["takes"] for c in convs)
        if not name.startswith("v") and wanted != len(args):
            reasons.append(f"{wanted} arguments wanted by the conversions, {len(args)} given")
        in_loop_part = any(a.get("kind") in LOOPS and _no_newline_print_in(a) for a in ancestors)
        if in_loop_part:
            reasons.append("part of a line, in a loop that prints without ending the line")
        fixed, tokens = tokens_of(literal, convs)
        # pair conversions with arguments
        fields, cursor = [], 0
        conv_position = {id(t["conversion"]): i + 1 for i, t in enumerate(tokens) if t["conversion"] is not None}
        for conv in convs:
            cursor += conv["takes"] - 1           # a `*` width or precision takes the argument before the value
            arg = args[cursor] if (conv["takes"] and cursor < len(args) and not name.startswith("v")) else None
            cursor += 1 if conv["takes"] else 0
            field = {"position": conv_position.get(id(conv)), "conversion": conv["text"],
                     "type_class": TYPE_CLASS.get(conv["conversion"], "unknown"), "width_class": conv["length"] or "int"}
            field.update(shape(arg, texts) if arg is not None else {"shape": "other", "text": "", "qual_type": ""})
            fields.append(field)
        row["fields"] = fields
        if not literal.endswith("\n"):
            kind = "part"
        elif in_loop_part:
            kind = "part"
        elif row["stream"] == "buffer":
            kind = "buffer"
        elif fixed:
            kind = "fields"
        else:
            kind = "text"
        row["kind"] = kind
        row["fixed_arity"] = kind == "fields" and not reasons
        if row["fixed_arity"]:
            row["arity"] = len(tokens)
            if tokens and tokens[0]["conversion"] is None:
                row["leading"] = tokens[0]["token"]
            # the condition of a conditional, read as a column of the same line when one prints exactly it
            texts_at = {f["position"]: f.get("text", "") for f in fields}
            for f in fields:
                if f.get("shape") == "conditional_literal":
                    f["condition_column"] = next((p for p, t in texts_at.items()
                                                  if p != f["position"] and t and t == f["condition_subject"]), None)
        if row["certainty"] == "confirmed" and reasons:
            row.update(certainty="candidate", reason="; ".join(reasons))
        elif reasons:
            row["reason"] = "; ".join([row["reason"]] + reasons)
    return _dedupe(rows)


def _dedupe(rows: List[dict]) -> List[dict]:
    seen, out = set(), []
    for row in rows:
        key = (row["file"], row["line"], row["col"], row["call"])
        if key in seen:
            continue
        seen.add(key)
        out.append(row)
    return out


# -- recall from the text
def _code_only(text: str) -> str:
    """The text with comments and string and character literals blanked (newlines kept), so offsets and lines hold."""
    out = list(text)
    i, n = 0, len(text)
    while i < n:
        two = text[i:i + 2]
        if two == "/*":
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            for k in range(i, j):
                if out[k] != "\n":
                    out[k] = " "
            i = j
        elif two == "//":
            j = text.find("\n", i)
            j = n if j < 0 else j
            for k in range(i, j):
                out[k] = " "
            i = j
        elif text[i] in "\"'":
            quote, j = text[i], i + 1
            while j < n and text[j] != quote and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            for k in range(i + 1, min(j, n)):
                if out[k] != "\n":
                    out[k] = " "
            i = j + 1
        else:
            i += 1
    return "".join(out)


ALIAS = re.compile(r"^[ \t]*#[ \t]*define[ \t]+(\w+)(\([^)]*\))?[ \t]+(" +
                   "|".join(sorted(FORMAT_FUNCTIONS, key=len, reverse=True)) + r")\b", re.M)


def aliases(text: str) -> Dict[str, str]:
    """The file's own macros that stand for a family member (`#define bench_printf printf`,
    `#define LOG(...) fprintf(stderr, __VA_ARGS__)`): macro name -> the function it calls."""
    return {m.group(1): m.group(3) for m in ALIAS.finditer(_code_only(text)) if m.group(1) not in FORMAT_FUNCTIONS}


def lexical_sites(text: str) -> List[Tuple[int, int, str, bool]]:
    """Every call of the two families in a C file's code (not its comments or strings), directly or through one of the
    file's own macros that stands for one (`aliases`): (line, col, name, in a #define)."""
    code = _code_only(text)
    names = {**{n: n for n in FORMAT_FUNCTIONS}, **aliases(text)}
    call = re.compile(r"\b(" + "|".join(sorted(map(re.escape, names), key=len, reverse=True)) + r")\s*\(")
    starts = [0] + [m.end() for m in re.finditer(r"\n", code)]
    out = []
    lines = code.split("\n")
    for m in call.finditer(code):
        line = next(i for i in range(len(starts) - 1, -1, -1) if starts[i] <= m.start()) + 1
        col = m.start() - starts[line - 1] + 1
        # a #define, with its backslash continuations
        first = line - 1
        while first > 0 and lines[first - 1].rstrip().endswith("\\"):
            first -= 1
        in_define = lines[first].lstrip().startswith("#") and "define" in lines[first]
        before = code[max(0, m.start() - 40):m.start()]
        if re.search(r"\b(int|void|extern)\s+\**\s*$", before):
            continue                                  # a declaration of the function, not a call
        if in_define and m.group(1) not in FORMAT_FUNCTIONS:
            continue                                  # an alias named inside another macro's body
        out.append((line, col, m.group(1), in_define))
    return out


def recall_rows(file: str, text: str, rows: Iterable[dict], meta: Optional[dict], version: str) -> List[dict]:
    """The sites the text holds that no AST row gave, as `unknown` rows with the reason."""
    seen = set()
    for row in rows:
        seen.add((row["file"], row["line"], row["col"]))
        spell = row.get("spelling") or [None, None, None]
        seen.add((spell[0], spell[1], spell[2]))
    out = []
    family = aliases(text)
    for line, col, name, in_define in lexical_sites(text):
        if (file, line, col) in seen:
            continue
        if name in family:
            reason_prefix = f"through {name} (#define {name} ... {family[name]}): "
        else:
            reason_prefix = ""
        if meta is None:
            reason = "not parsed: no clang"
        elif meta.get("errors"):
            reason = f"the file did not parse: {meta.get('first_error', '')} ({meta['errors']} errors)"
        elif in_define:
            reason = "inside a macro definition; each use the parse saw is its own site"
        else:
            reason = "not in the parse: a preprocessor branch not taken, or code no parsed file reaches"
        reason = reason_prefix + reason
        out.append({"file": file, "language": "c", "line": line, "col": col, "spelling": [file, line, col],
                    "in_macro": in_define or name in family, "call": name, "function": None,
                    "role": "reads" if family.get(name, name) in SCANF_FAMILY else "emits", "stream": None,
                    "literal": None,
                    "arity": None, "fixed_arity": False, "kind": None, "fields": [], "leading": None,
                    "certainty": "unknown", "reason": reason, "version": version,
                    "flags_source": (meta or {}).get("flags_source", "")})
    return out


# -- a repository
def from_dump(repo: Path, ast: Optional[dict], meta: dict) -> List[dict]:
    """The rows of one dump, its locations explicit; the texts of the repository files it names are read here."""
    from contextcloud.formats.clang_ast import files_of
    if ast is None:
        return []
    texts = {}
    for name in files_of(ast):
        try:
            texts[name] = (Path(repo) / name).read_bytes()
        except OSError:
            pass
    return sites_of(ast, texts, meta)


def _live(job: Tuple[str, str, str]) -> Tuple[str, List[dict], dict]:
    """In a worker: parse one file with clang and return its rows, so the dump never leaves the worker."""
    from contextcloud.formats.clang_ast import parse
    repo, rel, clang = job
    got = parse(Path(repo), rel, clang)
    meta = got["meta"]
    return rel, from_dump(Path(repo), got["ast"], meta), meta


def _recorded(repo: Path, rel: str, recorded: Path) -> Optional[Tuple[str, List[dict], dict]]:
    from contextcloud.formats.clang_ast import load_record, record_name, sha256_of
    path = Path(recorded) / record_name(rel)
    if not path.is_file():
        return None
    data = load_record(path)
    meta = data["meta"]
    stale = [name for name, digest in meta.get("sha256", {}).items()
             if not (Path(repo) / name).is_file() or sha256_of(Path(repo) / name) != digest]
    if stale:
        meta = {**meta, "errors": meta.get("errors", 0), "stale": stale}
        return rel, [], meta                         # a recording of other text is never read as this one
    return rel, from_dump(repo, data["ast"], meta), meta


def scan(repo: Path, files: List[str], clang: Optional[str] = None, recorded: Optional[Path] = None,
         workers: int = 4) -> Tuple[List[dict], Dict[str, dict]]:
    """Every C site of the repository's C and header files: (rows, meta per parsed file). A `.c` file is parsed as a
    translation unit; a header is parsed on its own only when its text holds a call no translation unit showed.
    `recorded` (a folder of clang_ast recordings) is read before clang is run; with neither, every site is unknown."""
    import hashlib
    from concurrent.futures import ProcessPoolExecutor
    from multiprocessing import get_context
    from contextcloud.formats.clang_ast import clang_version
    repo = Path(repo).resolve()
    version = clang_version(clang) if clang else ""
    rows: List[dict] = []
    metas: Dict[str, dict] = {}

    def take(result):
        rel, got, meta = result
        metas[rel] = meta
        rows.extend(got)

    def parse_all(names: List[str]) -> None:
        live = []
        for rel in names:
            got = _recorded(repo, rel, recorded) if recorded else None
            if got is not None and not got[2].get("stale"):
                take(got)
            elif clang:
                live.append(rel)
            elif got is not None:
                metas[rel] = got[2]
        if live and workers > 1 and len(live) > 1:
            # spawned, not forked: the caller may hold threads (an MCP server, pytest's), and a fork would copy them
            with ProcessPoolExecutor(max_workers=min(workers, len(live)), mp_context=get_context("spawn")) as pool:
                for result in pool.map(_live, [(str(repo), rel, clang) for rel in live]):
                    take(result)
        else:
            for rel in live:
                take(_live((str(repo), rel, clang)))

    parse_all([f for f in files if f.endswith(".c")])
    texts = {f: (repo / f).read_text(errors="replace") for f in files}
    covered = {(r["file"], r["line"], r["col"]) for r in rows} | {tuple(r["spelling"]) for r in rows}
    headers = [f for f in files if not f.endswith(".c")
               and any((f, line, col) not in covered for line, col, _, d in lexical_sites(texts[f]) if not d)]
    parse_all(headers)
    rows = _dedupe(rows)
    by_file: Dict[str, List[dict]] = {}
    for row in rows:
        by_file.setdefault(row["file"], []).append(row)
    for f in files:
        meta = metas.get(f)
        if meta is None and f.endswith(".h"):
            # a header no unit showed in full: the reason for what is missing is the unit's, or that none reached it
            meta = {"errors": 0, "flags_source": "", "version": version}
        rows.extend(recall_rows(f, texts[f], by_file.get(f, []), meta if (clang or recorded) else None,
                                version or (meta or {}).get("version", "")))
    digests = {f: hashlib.sha256((repo / f).read_bytes()).hexdigest() for f in {r["file"] for r in rows}
               if (repo / f).is_file()}
    for row in rows:
        row["sha256"] = digests.get(row["file"], "")
    rows.sort(key=lambda r: (r["file"], r["line"], r["col"]))
    return rows, metas
