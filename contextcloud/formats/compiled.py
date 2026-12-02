"""Whether a C print is compiled into a build made with given `-D` and `-U` flags (round 2 (d)).

A reader's module that compiles a producer's file with `-DPPT_INTERP_NO_MAIN` cannot read what that file prints in
`main` or in a static function only `main` calls. Two readings decide it, neither of them clang's own:

- **The preprocessor**, read from the text (`active`): `#if`, `#ifdef`, `#ifndef`, `#elif`, `#else`, `#endif`, with
  `defined X`, `!`, `&&`, `||`, parentheses, integers and macro values. A macro is known when the flags name it or the
  file defines or undefines it above; a condition on any other macro (one a header may define) is **undecided**, and
  so is every line under it.
- **Reachability** from the file's function summary (clang_ast `functions`): the roots are the functions with external
  linkage whose definition is compiled in, and whatever a file scope initializer names; a static function is compiled
  into the program only when a root reaches it through references on compiled lines. (A static function nothing
  reaches is still parsed, but nothing in the build can run it.)

The answer is `in`, `out` with the reason, or `undecided`; only `out` changes a link.
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional, Set, Tuple

from contextcloud.formats.c_emits import _code_only

DIRECTIVE = re.compile(r"^\s*#\s*(if|ifdef|ifndef|elif|else|endif|define|undef)\b(.*)$")


def parse_flags(args: List[str]) -> Tuple[Dict[str, str], Set[str]]:
    """`-DX`, `-DX=1`, `-D X`, `-UX`, `-U X` from an argv: (defined name -> value, undefined names)."""
    defined, undefined = {}, set()
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in ("-D", "-U") and i + 1 < len(args):
            flag, value, i = arg, args[i + 1], i + 2
        elif arg.startswith(("-D", "-U")) and len(arg) > 2:
            flag, value, i = arg[:2], arg[2:], i + 1
        else:
            i += 1
            continue
        name, _, val = value.partition("=")
        if flag == "-D":
            defined[name] = val or "1"
            undefined.discard(name)
        else:
            undefined.add(name)
            defined.pop(name, None)
    return defined, undefined


class _Undecided(Exception):
    pass


def _evaluate(expr: str, defined: Dict[str, str], undefined: Set[str]) -> bool:
    expr = re.sub(r"/\*.*?\*/|//.*$", "", expr).strip()

    def known(name: str) -> bool:
        if name in defined:
            return True
        if name in undefined:
            return False
        raise _Undecided(name)

    expr = re.sub(r"\bdefined\s*\(\s*(\w+)\s*\)|\bdefined\s+(\w+)",
                  lambda m: " 1 " if known(m.group(1) or m.group(2)) else " 0 ", expr)

    def value(m):
        name = m.group(0)
        if name in ("and", "or", "not"):
            raise _Undecided(name)
        if name in defined:
            v = defined[name]
            if not re.fullmatch(r"\d+", v):
                raise _Undecided(name)
            return f" {v} "
        if name in undefined:
            return " 0 "
        raise _Undecided(name)

    expr = re.sub(r"\b[A-Za-z_]\w*\b", value, expr)
    expr = re.sub(r"(\d+)[uUlL]+\b", r"\1", expr).replace("&&", " and ").replace("||", " or ")
    expr = re.sub(r"!(?!=)", " not ", expr)
    if not re.fullmatch(r"[\d\s()<>=!andortn]*", expr):
        raise _Undecided(expr)
    try:
        return bool(eval(expr, {"__builtins__": {}}, {}))          # digits, comparisons, and/or/not only
    except Exception as exc:                                       # a malformed condition is not decided
        raise _Undecided(expr) from exc


def active(text: str, defined: Dict[str, str], undefined: Set[str]) -> Dict[int, Tuple[Optional[bool], str]]:
    """Per line: (True compiled, False left out, None undecided) and the directive that decided it (`#ifndef X`)."""
    defined, undefined = dict(defined), set(undefined)
    lines = _code_only(text).split("\n")
    out: Dict[int, Tuple[Optional[bool], str]] = {}
    stack: List[dict] = []                    # {state: True/False/None, taken: bool|None, why}

    def current() -> Tuple[Optional[bool], str]:
        state, why = True, ""
        for frame in stack:
            if frame["state"] is False:
                return False, frame["why"]
            if frame["state"] is None:
                state, why = None, frame["why"]
        return state, why

    joined, i = [], 0
    while i < len(lines):
        line, first = lines[i], i
        while line.rstrip().endswith("\\") and i + 1 < len(lines):
            i += 1
            line = line.rstrip()[:-1] + " " + lines[i]
        joined.append((first + 1, i + 1, line))
        i += 1
    for first, last, line in joined:
        m = DIRECTIVE.match(line)
        here = current()
        if not m:
            for n in range(first, last + 1):
                out[n] = here
            continue
        kind, rest = m.group(1), m.group(2).strip()
        for n in range(first, last + 1):
            out[n] = here
        if kind in ("if", "ifdef", "ifndef"):
            try:
                if kind == "if":
                    value = _evaluate(rest, defined, undefined)
                else:
                    name = rest.split()[0] if rest.split() else ""
                    value = (name in defined) if (name in defined or name in undefined) else None
                    if value is None:
                        raise _Undecided(name)
                    value = value if kind == "ifdef" else not value
            except _Undecided:
                value = None
            stack.append({"state": value, "taken": value, "why": f"#{kind} {rest}".strip()})
        elif kind == "elif" and stack:
            frame = stack[-1]
            if frame["taken"] is True:
                frame["state"] = False
            elif frame["taken"] is None:
                frame["state"] = None
            else:
                try:
                    frame["state"] = _evaluate(rest, defined, undefined)
                except _Undecided:
                    frame["state"] = None
                frame["taken"] = frame["state"]
            frame["why"] = f"#elif {rest}"
        elif kind == "else" and stack:
            frame = stack[-1]
            frame["state"] = None if frame["taken"] is None else not frame["taken"]
            frame["why"] = f"#else of {frame['why']}"
        elif kind == "endif" and stack:
            stack.pop()
        elif kind in ("define", "undef") and here[0] is True:
            name = re.match(r"(\w+)", rest)
            if name:
                if kind == "define" and "(" != rest[len(name.group(1)):len(name.group(1)) + 1]:
                    value = rest[len(name.group(1)):].strip() or "1"
                    defined[name.group(1)] = value
                    undefined.discard(name.group(1))
                elif kind == "undef":
                    undefined.add(name.group(1))
                    defined.pop(name.group(1), None)
    return out


def compiled_in(site: dict, text: str, functions: Optional[List[dict]], file_scope: Optional[List[str]],
                defined: Dict[str, str], undefined: Set[str]) -> Tuple[str, str]:
    """('in' | 'out' | 'undecided', why) for one print site under the flags."""
    lines = active(text, defined, undefined)
    state, why = lines.get(site["line"], (True, ""))
    if state is False:
        return "out", f"line {site['line']} is under {why}"
    if functions is None:
        return ("undecided", "no function summary for this file") if state is True else \
               ("undecided", f"line {site['line']} is under {why}, not decided")
    mine = [f for f in functions if f["file"] == site["file"]]
    host = next((f for f in mine if f["begin"] <= site["line"] <= f["end"]), None)
    if host is None or not host["static"]:
        return ("in", "") if state is True else ("undecided", f"line {site['line']} is under {why}, not decided")
    live_line = {n for n, (s, _) in lines.items() if s is not False}
    roots = [f for f in mine if not f["static"] and f["begin"] in live_line]
    by_name = {f["name"]: f for f in mine}
    seen = {f["name"] for f in roots} | {n for n in (file_scope or []) if n in by_name}
    todo = list(seen)
    while todo:
        fn = by_name.get(todo.pop())
        if fn is None:
            continue
        for name, line in fn["refs"]:
            if name in by_name and name not in seen and line in live_line:
                seen.add(name)
                todo.append(name)
    if host["name"] not in seen:
        out_roots = [f for f in mine if not f["static"] and f["begin"] not in live_line]
        callers = sorted({f["name"] for f in mine if any(r[0] == host["name"] for r in f["refs"])})
        detail = f"{host['name']} is a static function"
        if callers:
            detail += " called only from " + ", ".join(callers)
        if out_roots:
            detail += ", and " + ", ".join(f"{f['name']} (line {f['begin']}, under {lines[f['begin']][1]})"
                                          for f in out_roots) + " is left out"
        return "out", detail + "; nothing compiled in reaches it"
    return ("in", "") if state is True else ("undecided", f"line {site['line']} is under {why}, not decided")
