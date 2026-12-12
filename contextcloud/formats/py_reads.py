"""The Python consumer sites (K2 reads), what reads their fields (K5 depends), and the facts the inferred links use,
from the standard library's `ast` over the workspace's files as they are on disk.

**K2.** Every `str.split()` with no separator is a site. Where its parts go, in the same function, decides what is
known. A **constructor**: `C(*(int(part) for part in line.split()))`, `C(*line.split())`, `C(*map(int, ...))`, or a
name the parts were assigned to, passed starred; when `C` is a `NamedTuple` or a `dataclass` of the same file with no
defaults, the site is `confirmed` with C's arity, field names and the conversion; a class of another workspace file,
reached through the module's imports, or one with defaults, makes it `candidate`.
A **tuple unpacking** of n names is `confirmed`, arity n. **Indexing** (`parts[2]`, `line.split()[1:]`) is `candidate`
with a lower bound; a `len(parts) == n` test on the slice is read as the arity of the remainder. Anything else is
`unknown`: the parts flow where this reading does not follow.

**K5.** For every record class some K2 site constructs, the values of that class are found in each function: assigned
from the constructor (confirmed); assigned from a call whose return annotation names the class, the callee resolved
through the module's imports or, for a method call on a value, matched by name among the methods of the modules the
file imports (candidate); a parameter annotated with the class (confirmed); a `for` target over such values, `zip`
and `enumerate` included; and, **one call hop**, a parameter of a function that a caller passes such a value (candidate,
with the caller's guard). Every read of a field of such a value is a row, with the tests it sits under: a test of
another field of the same value (direct), a test of a variable assigned in the same function from such a test (one
assignment: candidate), or the caller's tests at the call that passed it (candidate). A comparison of the field with a
literal records the literal. Nothing is followed further: no data flow, one assignment, one call.

**Module facts** for the inferred signs (link.py): every string literal that names a C file, every module level tuple or
list of such paths, and every `subprocess` call with its argv when the argv is a list literal, with the `-D` and `-U`
flags its literal elements give.
"""
from __future__ import annotations

import ast
from contextcloud import pyparse
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

SUBPROCESS_CALLS = ("run", "Popen", "check_output", "check_call", "call")
COMPILERS = ("cc", "gcc", "clang")
CONVERTERS = ("int", "float")
MANY = ("List", "list", "Sequence", "Iterable", "Iterator", "Tuple", "tuple", "Generator", "Set", "set")


def module_of(file: str) -> str:
    parts = Path(file).with_suffix("").parts
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


@dataclass
class Record:
    module: str
    name: str
    file: str
    line: int
    fields: List[str]
    defaults: bool
    kind: str                                   # NamedTuple or dataclass


@dataclass
class Module:
    file: str
    name: str
    tree: ast.Module
    text: str
    package: str
    aliases: Dict[str, Tuple[str, Optional[str]]] = field(default_factory=dict)   # local name -> (module, name|None)
    records: Dict[str, Record] = field(default_factory=dict)
    functions: Dict[str, ast.AST] = field(default_factory=dict)                   # qualname -> def
    parents: Dict[int, ast.AST] = field(default_factory=dict)

    def resolve(self, local: str) -> Optional[Tuple[str, Optional[str]]]:
        """What a local name is bound to by an import: (module, None) for a module, (module, name) for a name."""
        return self.aliases.get(local)


def _parents(tree: ast.AST) -> Dict[int, ast.AST]:
    out = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            out[id(child)] = node
    return out


def _absolute(module: Module, level: int, target: Optional[str]) -> str:
    if level == 0:
        return target or ""
    base = module.package.split(".") if module.package else []
    if level > 1:
        base = base[:len(base) - (level - 1)]
    return ".".join([*base, target] if target else base)


def load(repo: Path, file: str) -> Optional[Module]:
    try:
        text = (Path(repo) / file).read_text(encoding="utf-8", errors="replace")
        tree = pyparse.parse(text)
    except (OSError, SyntaxError, ValueError):
        return None
    name = module_of(file)
    package = name if file.endswith("__init__.py") else name.rpartition(".")[0]
    mod = Module(file=file, name=name, tree=tree, text=text, package=package)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    mod.aliases[alias.asname] = (alias.name, None)
                else:
                    mod.aliases[alias.name.split(".")[0]] = (alias.name.split(".")[0], None)
        elif isinstance(node, ast.ImportFrom):
            source = _absolute(mod, node.level, node.module)
            for alias in node.names:
                mod.aliases[alias.asname or alias.name] = (source, alias.name)
    for node, qual in _defs(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            mod.functions[qual] = node
        elif isinstance(node, ast.ClassDef):
            rec = _record(mod, node, qual)
            if rec:
                mod.records[qual] = rec
    mod.parents = _parents(tree)
    return mod


def _defs(tree, prefix=""):
    for node in ast.iter_child_nodes(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            qual = f"{prefix}{node.name}"
            yield node, qual
            yield from _defs(node, qual + ".")


def _record(mod: Module, node: ast.ClassDef, qual: str) -> Optional[Record]:
    bases = [ast.unparse(b) for b in node.bases]
    decorators = [ast.unparse(d) for d in node.decorator_list]
    if any(b.split(".")[-1] == "NamedTuple" for b in bases):
        kind = "NamedTuple"
    elif any(re.match(r"^(dataclasses\.)?dataclass\b", d) for d in decorators):
        kind = "dataclass"
    else:
        return None
    fields, defaults = [], False
    for stmt in node.body:
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            if "ClassVar" in ast.unparse(stmt.annotation):
                continue
            fields.append(stmt.target.id)
            if stmt.value is not None:
                defaults = True
    return Record(module=mod.name, name=qual, file=mod.file, line=node.lineno, fields=fields, defaults=defaults,
                  kind=kind)


def _enclosing(mod: Module, node: ast.AST) -> Optional[ast.AST]:
    cur = mod.parents.get(id(node))
    while cur is not None and not isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        cur = mod.parents.get(id(cur))
    return cur


def _qualname(mod: Module, fn: Optional[ast.AST]) -> str:
    if fn is None:
        return "<module>"
    for qual, node in mod.functions.items():
        if node is fn:
            return qual
    return "<lambda>"


def _no_arg_split(node: ast.AST) -> bool:
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "split"
            and not node.args and not node.keywords)


class Workspace:
    """The workspace's modules, read once."""

    def __init__(self, repo: Path, files: List[str]) -> None:
        self.repo = Path(repo)
        self.modules: Dict[str, Module] = {}
        self.unreadable: List[str] = []
        for file in files:
            mod = load(self.repo, file)
            if mod is None:
                self.unreadable.append(file)
            else:
                self.modules[mod.name] = mod

    def record_named(self, mod: Module, expr: ast.AST) -> Tuple[Optional[Record], str]:
        """The record class an expression names, and how: `same file`, `import`, or '' when it is none."""
        if isinstance(expr, ast.Name):
            if expr.id in mod.records:
                return mod.records[expr.id], "same file"
            bound = mod.resolve(expr.id)
            if bound and bound[1]:
                target = self.modules.get(bound[0])
                if target and bound[1] in target.records:
                    return target.records[bound[1]], "import"
        elif isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name):
            target = self.module_named(mod, expr.value.id)
            if target and expr.attr in target.records:
                return target.records[expr.attr], "import"
        return None, ""

    def module_named(self, mod: Module, local: str) -> Optional[Module]:
        """The workspace module a local name is bound to by an import (`import x`, `from . import x`), or None."""
        bound = mod.resolve(local)
        if not bound:
            return None
        if bound[1] is None:
            return self.modules.get(bound[0])
        return self.modules.get(f"{bound[0]}.{bound[1]}")

    def connected(self, mod: Module) -> List[Module]:
        """The module and every workspace module it imports, or imports a name from."""
        out = [mod]
        for source, name in mod.aliases.values():
            for candidate in (source, f"{source}.{name}" if name else None):
                if candidate and candidate in self.modules and self.modules[candidate] not in out:
                    out.append(self.modules[candidate])
        return out


# -- K2
def _starred_source(call: ast.Call) -> Optional[ast.AST]:
    stars = [a for a in call.args if isinstance(a, ast.Starred)]
    return stars[0].value if len(stars) == 1 and len(call.args) == 1 else None


def _conversion_of(gen: ast.AST, part_source: ast.AST) -> Optional[str]:
    """For `conv(x) for x in <part_source>` or `map(conv, <part_source>)`: conv, '' for none, None when not this shape."""
    if isinstance(gen, (ast.GeneratorExp, ast.ListComp)) and len(gen.generators) == 1:
        comp = gen.generators[0]
        if comp.iter is part_source and isinstance(comp.target, ast.Name) and not comp.ifs:
            elt = gen.elt
            if isinstance(elt, ast.Name) and elt.id == comp.target.id:
                return ""
            if (isinstance(elt, ast.Call) and isinstance(elt.func, ast.Name) and elt.func.id in CONVERTERS
                    and len(elt.args) == 1 and isinstance(elt.args[0], ast.Name) and elt.args[0].id == comp.target.id):
                return elt.func.id
    if (isinstance(gen, ast.Call) and isinstance(gen.func, ast.Name) and gen.func.id == "map" and len(gen.args) == 2
            and gen.args[1] is part_source and isinstance(gen.args[0], ast.Name) and gen.args[0].id in CONVERTERS):
        return gen.args[0].id
    return None


def _uses(fn: ast.AST, name: str) -> List[ast.Name]:
    return [n for n in ast.walk(fn) if isinstance(n, ast.Name) and n.id == name and isinstance(n.ctx, ast.Load)]


def k2_sites(ws: Workspace) -> List[dict]:
    rows = []
    for mod in ws.modules.values():
        for node in ast.walk(mod.tree):
            if _no_arg_split(node):
                rows.extend(_k2(ws, mod, node))
    rows.sort(key=lambda r: (r["file"], r["line"], r["col"]))
    return rows


EXITS = (ast.Continue, ast.Break, ast.Return, ast.Raise)
_STRIPS = re.compile(r"(\.(?:l|r)?strip\([^)]*\)|\.decode\([^)]*\))+$")


def _same(expr: ast.AST, subject: str) -> bool:
    """Whether an expression is the split's subject, up to strip() and decode() calls."""
    return _STRIPS.sub("", ast.unparse(expr)) == _STRIPS.sub("", subject)


def _words_of_literal(text: str) -> Set[str]:
    """What a prefix test with this literal lets through: an exact word when the literal ends the word (a trailing or
    inner space), else a prefix, kept as `w*`."""
    word = text.split()[0] if text.strip() else ""
    if not word:
        return set()
    return {word} if (text[len(text.rstrip()):] or " " in text.strip()) else {word + "*"}


def _words_of_regex(pattern: str, anchored: bool) -> Set[str]:
    """`m\\s`, `^m `, `^(m|q)\\s+`, `^t` (a prefix): the words a regex on the line's start lets through; empty when
    the pattern is not of that shape."""
    if pattern.startswith("^"):
        pattern = pattern[1:]
    elif not anchored:
        return set()
    m = re.match(r"^(?:\(\??:?((?:\w+\|)*\w+)\)|(\w+))", pattern)
    if not m:
        return set()
    words = (m.group(1) or m.group(2)).split("|")
    rest = pattern[m.end():]
    if re.match(r"^(\\s|\\b| |\[ \\t\]|$)", rest) and rest:
        return set(words)
    return {w + "*" for w in words} if not re.match(r"^\w", rest) else set()


def _module_regex(mod: Module, name: str) -> Optional[str]:
    for stmt in mod.tree.body:
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name) \
                and stmt.targets[0].id == name and isinstance(stmt.value, ast.Call) \
                and ast.unparse(stmt.value.func) in ("re.compile", "compile") and stmt.value.args \
                and isinstance(stmt.value.args[0], ast.Constant) and isinstance(stmt.value.args[0].value, str):
            return stmt.value.args[0].value
    return None


def _strings(node: ast.AST) -> Optional[Set[str]]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return {node.value}
    if isinstance(node, (ast.Set, ast.Tuple, ast.List)) and node.elts and all(
            isinstance(e, ast.Constant) and isinstance(e.value, str) for e in node.elts):
        return {e.value for e in node.elts}
    return None


def _atom(mod: Module, node: ast.AST, subject: str, split: ast.Call, holder: Optional[str]) -> Optional[Tuple[Set[str], bool]]:
    """The words one test selects, and whether it selects them (True) or turns them away (False) when it is true."""
    def first_word_of(expr) -> bool:
        if not (isinstance(expr, ast.Subscript) and isinstance(expr.slice, ast.Constant) and expr.slice.value == 0):
            return False
        target = expr.value
        if holder and isinstance(target, ast.Name) and target.id == holder:
            return True
        return target is split or (_no_arg_split(target) and _same(target.func.value, subject))

    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        f = node.func
        if f.attr == "startswith" and _same(f.value, subject) and len(node.args) == 1:
            texts = _strings(node.args[0])
            if texts:
                return set().union(*(_words_of_literal(t) for t in texts)), True
        if f.attr in ("match", "fullmatch", "search"):
            pattern, target = None, None
            if ast.unparse(f.value) == "re" and len(node.args) >= 2 and isinstance(node.args[0], ast.Constant) \
                    and isinstance(node.args[0].value, str):
                pattern, target = node.args[0].value, node.args[1]
            elif isinstance(f.value, ast.Name) and node.args:
                pattern, target = _module_regex(mod, f.value.id), node.args[0]
            if pattern is not None and target is not None and _same(target, subject):
                words = _words_of_regex(pattern, anchored=f.attr != "search")
                if words:
                    return words, True
    if isinstance(node, ast.Compare) and len(node.ops) == 1:
        op, left, right = node.ops[0], node.left, node.comparators[0]
        if isinstance(op, (ast.Eq, ast.NotEq)) and isinstance(left, ast.Constant):
            left, right = right, left
        positive = isinstance(op, (ast.Eq, ast.In))
        if isinstance(op, (ast.Eq, ast.NotEq)) and isinstance(left, ast.Subscript) and isinstance(left.slice, ast.Slice) \
                and _same(left.value, subject) and left.slice.step is None and \
                (left.slice.lower is None or (isinstance(left.slice.lower, ast.Constant) and left.slice.lower.value == 0)):
            texts = _strings(right)
            if texts and len(texts) == 1:
                return _words_of_literal(texts.pop()), positive
        if isinstance(op, (ast.Eq, ast.NotEq, ast.In, ast.NotIn)) and first_word_of(left):
            texts = _strings(right)
            if texts and all(t.strip() for t in texts):
                return {t.strip() for t in texts}, positive
    return None


Constraint = Tuple[Optional[Set[str]], Set[str]]       # (words allowed or None when unconstrained, words turned away)


def _both(a: Constraint, b: Constraint) -> Constraint:
    """Both tests hold: the words must satisfy each, and every word either turns away stays turned away."""
    if a[0] is None or b[0] is None:
        allow = a[0] if b[0] is None else b[0]
    else:
        allow = (a[0] & b[0]) or a[0]
    return allow, a[1] | b[1]


def _either(a: Constraint, b: Constraint) -> Constraint:
    """One of the two tests holds: a word is allowed when either allows it (a test that says nothing allows all), and
    only a word both turn away is turned away."""
    allow = None if (a[0] is None or b[0] is None) else a[0] | b[0]
    return allow, a[1] & b[1]


def _constraint(mod: Module, node: ast.AST, holds: bool, subject: str, split: ast.Call,
                holder: Optional[str]) -> Constraint:
    """The words a boolean test lets through, and turns away, when it is `holds`, reduced through not, and and or by De
    Morgan: `not A and not B` false is `A or B` true, so the words of A and B together."""
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return _constraint(mod, node.operand, not holds, subject, split, holder)
    if isinstance(node, ast.BoolOp):
        parts = [_constraint(mod, v, holds, subject, split, holder) for v in node.values]
        join = _both if (isinstance(node.op, ast.And) == holds) else _either
        out = parts[0]
        for part in parts[1:]:
            out = join(out, part)
        return out
    got = _atom(mod, node, subject, split, holder)
    if got is None:
        return None, set()
    words, selects = got
    return (set(words), set()) if selects == holds else (None, set(words))


def _is_guard_body(body: List[ast.stmt]) -> bool:
    """Whether an `if` body only turns the line away: `continue`, `break`, `raise`, or a `return` of nothing or a
    constant or an empty collection. A body that does other work, or returns a computed value, is a branch that
    handles those lines (a dispatch), not a guard."""
    if len(body) != 1:
        return False
    stmt = body[0]
    if isinstance(stmt, (ast.Continue, ast.Break, ast.Raise)):
        return True
    if isinstance(stmt, ast.Return):
        v = stmt.value
        return v is None or isinstance(v, ast.Constant) or (
            isinstance(v, (ast.List, ast.Tuple, ast.Set, ast.Dict)) and not (getattr(v, "elts", None) or getattr(v, "keys", None)))
    return False


def _early_exits(mod: Module, stmt: ast.AST, scope: ast.AST, after: bool = False):
    """`if T: continue` (or break, return, raise; no else) before `stmt` in its block and in every block around it,
    up to the function; with `after`, the same in `stmt`'s own block after it. Each is (T, False): T fails past it."""
    child, cur = stmt, mod.parents.get(id(stmt))
    first = True
    while cur is not None:
        for field in ("body", "orelse", "finalbody"):
            block = getattr(cur, field, None)
            if isinstance(block, list) and child in block:
                index = block.index(child)
                siblings = block[:index] + (block[index + 1:] if (after and first) else [])
                for sibling in siblings:
                    if isinstance(sibling, ast.If) and not sibling.orelse and _is_guard_body(sibling.body):
                        word = type(sibling.body[-1]).__name__.lower()
                        yield sibling.test, False, f"past `if {ast.unparse(sibling.test)}: {word}` (line {sibling.lineno})"
        if cur is scope:
            break
        first = False
        child, cur = cur, mod.parents.get(id(cur))


def _statement(mod: Module, node: ast.AST) -> ast.AST:
    cur = node
    while cur is not None and not isinstance(cur, ast.stmt):
        cur = mod.parents.get(id(cur))
    return cur


def _leading(mod: Module, split: ast.Call, scope: ast.AST, holder: Optional[str],
             use: Optional[ast.Name] = None) -> Tuple[Optional[str], List[str], str]:
    """The words a reader lets through before it reads a line's parts (round 2 (c), widened in round 3), and the words
    it turns away: from the tests above the split and above the first read of the parts, and from the early exits
    (`if not line.startswith("m "): continue`, `if not parts or parts[0] != "m": return`) before them. A test reads
    `startswith`, a slice of the line's start, the first part (`== "m"`, `!= "m"`, `in {...}`), or a regex on the
    line's start (`re.match`, `re.search` with `^`, a module level `re.compile`). Returns (required, excluded, how):
    the required words joined by `|`, a prefix as `w*`, or None."""
    subject = ast.unparse(split.func.value)
    def above(node):
        return [(t, h, f"under `{ast.unparse(t) if h else 'not ' + ast.unparse(t)}` (line {t.lineno})")
                for t, h in _tests_above(mod, node, scope)]

    tests = above(split)
    up = mod.parents.get(id(split))
    if isinstance(up, ast.Subscript) and isinstance(mod.parents.get(id(up)), ast.Compare):
        test = mod.parents[id(up)]                     # `line.split()[0] in {"m", "q"}`: this split only selects
        tests.append((test, True, f"in `{ast.unparse(test)}` (line {test.lineno})"))
    stmt = _statement(mod, split)
    if stmt is not None:
        tests += list(_early_exits(mod, stmt, scope, after=bool(holder)))
    if use is not None:                                # a branch's own read (a dispatch after one split)
        tests += above(use)
    elif holder:
        for candidate in _uses(scope, holder):
            up = mod.parents.get(id(candidate))
            reading = (isinstance(up, ast.Subscript) and isinstance(up.slice, ast.Constant)
                       and isinstance(up.slice.value, int) and up.slice.value >= 1) or isinstance(up, ast.Starred) or \
                      (isinstance(up, ast.Assign) and up.value is candidate)
            if reading:
                tests += above(candidate)
                break
    total: Constraint = (None, set())
    how = []
    for test, holds, label in tests:
        got = _constraint(mod, test, holds, subject, split, holder)
        if got[0] is None and not got[1]:
            continue
        total = _both(total, got)
        if label not in how:
            how.append(label)
    required, excluded = total
    return ("|".join(sorted(required)) if required else None), sorted(excluded), "; ".join(how)


def _branches(mod: Module, scope: ast.AST, split: ast.Call, name: str, subject: str):
    """A dispatch after one split (`parts = line.split()`, then `if parts[0] == "m": ... elif parts[0] == "t": ...`,
    each branch reading its own columns): the reads of `name` grouped by the words their branch selects, relative to
    the tests the split itself sits under. Returns [(first read, ids of the group's reads)], one per branch, or None
    when the reads are not in two or more branches that select different words. Reads under no branch test of their
    own (a read before the dispatch) belong to every branch."""
    base = {(id(t), h) for t, h in _tests_above(mod, split, scope)}
    shared, groups = [], {}
    for use in _uses(scope, name):
        up = mod.parents.get(id(use))
        if isinstance(up, ast.Subscript) and isinstance(up.slice, ast.Constant) and up.slice.value == 0:
            continue                                   # the first part, tested by the dispatch itself
        total: Constraint = (None, set())
        for test, holds in _tests_above(mod, use, scope):
            if (id(test), holds) not in base:
                total = _both(total, _constraint(mod, test, holds, subject, split, name))
        key = (tuple(sorted(total[0])) if total[0] else None, tuple(sorted(total[1])))
        if key == (None, ()):
            shared.append(use)
        else:
            groups.setdefault(key, []).append(use)
    if len(groups) < 2:
        return None
    out = []
    for key, uses in groups.items():
        uses.sort(key=lambda u: (u.lineno, u.col_offset))
        out.append((uses[0], {id(u) for u in uses + shared}))
    out.sort(key=lambda g: (g[0].lineno, g[0].col_offset))
    return out


def _k2(ws: Workspace, mod: Module, split: ast.Call) -> List[dict]:
    """The row of a split, or one row per branch when the reads of its parts sit in branches of a dispatch."""
    fn = _enclosing(mod, split)
    parent = mod.parents.get(id(split))
    holder = None
    if isinstance(parent, ast.Assign) and len(parent.targets) == 1 and isinstance(parent.targets[0], ast.Name):
        holder = parent.targets[0].id
    elif isinstance(parent, ast.Subscript):
        up = mod.parents.get(id(parent))
        if isinstance(up, ast.Assign) and len(up.targets) == 1 and isinstance(up.targets[0], ast.Name):
            holder = up.targets[0].id
    scope = fn if fn is not None else mod.tree
    branches = _branches(mod, scope, split, holder, ast.unparse(split.func.value)) \
        if holder and isinstance(parent, ast.Assign) else None
    if branches:
        rows = []
        for use, ids in branches:
            row = _k2_shape(ws, mod, split, only=ids)
            row.update(line=use.lineno, col=use.col_offset + 1)
            rows.append(_with_leading(mod, split, scope, holder, row, use))
        return rows
    return [_with_leading(mod, split, scope, holder, _k2_shape(ws, mod, split), None)]


def _with_leading(mod: Module, split: ast.Call, scope: ast.AST, holder: Optional[str], row: dict,
                  use: Optional[ast.Name]) -> dict:
    word, excluded, how = _leading(mod, split, scope, holder, use)
    if word:
        row["leading"] = word
        row["reason"] += "; a line led by " + " or ".join(
            f"a word starting '{w[:-1]}'" if w.endswith("*") else f"'{w}'" for w in word.split("|"))
    if excluded:
        row["excluded_leading"] = excluded
        row["reason"] += "; not a line led by " + " or ".join(f"'{w}'" for w in excluded)
    if how:
        row["reason"] += f" ({how})"
    if use is not None:
        row["reason"] += f"; the branch's own read, one reader of a dispatch on the split at line {split.lineno}"
    return row


def _k2_shape(ws: Workspace, mod: Module, split: ast.Call, only: Optional[Set[int]] = None) -> dict:
    fn = _enclosing(mod, split)
    row = {"file": mod.file, "language": "python", "line": split.lineno, "col": split.col_offset + 1,
           "role": "reads", "call": "split", "function": _qualname(mod, fn), "literal": None,
           "subject": ast.unparse(split.func.value), "arity": None, "arity_kind": None, "conversion": None,
           "conversions": {}, "names": [], "constructor": None, "leading": None, "fixed_arity": False,
           "certainty": "unknown", "reason": "the split result flows somewhere this reading does not follow",
           "version": "ast"}
    parent = mod.parents.get(id(split))
    scope = fn if fn is not None else mod.tree

    def constructed(call: ast.Call, conversion: str, how: str) -> dict:
        rec, found = ws.record_named(mod, call.func)
        if rec is None:
            row["reason"] = f"the parts go to {ast.unparse(call.func)}(), which is not a NamedTuple or dataclass " \
                            f"this reading finds"
            return row
        row.update(constructor=f"{rec.module}.{rec.name}", names=list(rec.fields), arity=len(rec.fields),
                   arity_kind="exact", conversion=conversion or None, fixed_arity=True,
                   conversions={str(i + 1): conversion or None for i in range(len(rec.fields))})
        if found == "same file" and not rec.defaults:
            row.update(certainty="confirmed",
                       reason=f"{how} {rec.name}, a {rec.kind} of {len(rec.fields)} fields at {rec.file}:{rec.line}")
        elif rec.defaults:
            row.update(certainty="candidate", arity_kind="at_most",
                       reason=f"{how} {rec.name} ({rec.file}:{rec.line}), whose fields have defaults, so fewer parts "
                              f"are accepted")
        else:
            row.update(certainty="candidate",
                       reason=f"{how} {rec.name}, a {rec.kind} defined in another file ({rec.file}:{rec.line}), "
                              f"reached through the module's imports")
        return row

    # C(*(conv(p) for p in X.split())) or C(*map(conv, X.split())) or C(*X.split())
    if isinstance(parent, ast.comprehension) or (isinstance(parent, ast.Call) and _starred_source(parent) is not split):
        holder = mod.parents.get(id(parent)) if isinstance(parent, ast.comprehension) else parent
        conv = _conversion_of(holder, split)
        outer = mod.parents.get(id(holder))
        if conv is not None and isinstance(outer, ast.Starred):
            call = mod.parents.get(id(outer))
            if isinstance(call, ast.Call) and _starred_source(call) is holder:
                return constructed(call, conv, "the parts, each through " + (conv or "no conversion") + "(), build")
    if isinstance(parent, ast.Starred):
        call = mod.parents.get(id(parent))
        if isinstance(call, ast.Call) and _starred_source(call) is split:
            return constructed(call, "", "the parts build")
    # a, b, c = X.split()
    if isinstance(parent, ast.Assign) and len(parent.targets) == 1 and isinstance(parent.targets[0], ast.Tuple) \
            and all(isinstance(e, ast.Name) for e in parent.targets[0].elts):
        names = [e.id for e in parent.targets[0].elts]
        row.update(arity=len(names), arity_kind="exact", names=names, fixed_arity=True, certainty="confirmed",
                   conversions={str(i + 1): None for i in range(len(names))},
                   reason=f"a tuple unpacking of {len(names)} names")
        return row
    # X.split()[i] or X.split()[k:]
    if isinstance(parent, ast.Subscript) and parent.value is split:
        index = parent.slice
        if isinstance(index, ast.Constant) and isinstance(index.value, int) and index.value >= 0:
            row.update(arity=index.value + 1, arity_kind="at_least", certainty="candidate",
                       reason=f"indexed at {index.value}, so at least {index.value + 1} parts")
            conv = mod.parents.get(id(parent))
            if isinstance(conv, ast.Call) and isinstance(conv.func, ast.Name) and conv.func.id in CONVERTERS \
                    and len(conv.args) == 1 and conv.args[0] is parent:
                row["conversions"][str(index.value + 1)] = conv.func.id
            return row
        if isinstance(index, ast.Slice) and index.upper is None and index.step is None and \
                (index.lower is None or (isinstance(index.lower, ast.Constant) and isinstance(index.lower.value, int))):
            skip = index.lower.value if index.lower is not None else 0
            holder = mod.parents.get(id(parent))
            if isinstance(holder, ast.Assign) and len(holder.targets) == 1 and isinstance(holder.targets[0], ast.Name):
                return _named_parts(mod, scope, holder.targets[0].id, skip, row, None)
            row.update(arity=skip, arity_kind="at_least", certainty="candidate",
                       reason=f"sliced from {skip}, so at least {skip} parts")
            return row
    # parts = X.split()
    if isinstance(parent, ast.Assign) and len(parent.targets) == 1 and isinstance(parent.targets[0], ast.Name):
        name = parent.targets[0].id
        for use in _uses(scope, name):
            if only is not None and id(use) not in only:
                continue
            holder = mod.parents.get(id(use))
            if isinstance(holder, ast.Starred):
                call = mod.parents.get(id(holder))
                if isinstance(call, ast.Call) and _starred_source(call) is use:
                    return constructed(call, "", f"the parts, as {name}, build")
            if isinstance(holder, ast.Assign) and isinstance(holder.targets[0], ast.Tuple) and holder.value is use:
                names = [e.id for e in holder.targets[0].elts if isinstance(e, ast.Name)]
                row.update(arity=len(names), arity_kind="exact", names=names, fixed_arity=True, certainty="confirmed",
                           conversions={str(i + 1): None for i in range(len(names))},
                           reason=f"{name} is unpacked into {len(names)} names")
                return row
        return _named_parts(mod, scope, name, 0, row, only)
    return row


def _named_parts(mod: Module, scope: ast.AST, name: str, skip: int, row: dict, only: Optional[Set[int]] = None) -> dict:
    """Parts kept in a name: the largest constant index, a `len(name) == n` test, and conversions applied to them."""
    indices, exact, conv_all = [], None, None
    for use in _uses(scope, name):
        if only is not None and id(use) not in only:
            continue
        holder = mod.parents.get(id(use))
        if isinstance(holder, ast.Subscript) and isinstance(holder.slice, ast.Constant) \
                and isinstance(holder.slice.value, int) and holder.slice.value >= 0:
            indices.append(holder.slice.value)
            conv = mod.parents.get(id(holder))
            if isinstance(conv, ast.Call) and isinstance(conv.func, ast.Name) and conv.func.id in CONVERTERS:
                row["conversions"][str(skip + holder.slice.value + 1)] = conv.func.id
        elif isinstance(holder, ast.Call) and isinstance(holder.func, ast.Name) and holder.func.id == "len":
            compare = mod.parents.get(id(holder))
            if isinstance(compare, ast.Compare) and compare.left is holder and len(compare.ops) == 1 \
                    and isinstance(compare.ops[0], ast.Eq) and isinstance(compare.comparators[0], ast.Constant) \
                    and isinstance(compare.comparators[0].value, int):
                exact = compare.comparators[0].value
        elif isinstance(holder, ast.comprehension) and holder.iter is use:
            conv = _conversion_of(mod.parents.get(id(holder)), use)
            if conv:
                conv_all = conv
    if exact is not None:
        arity = skip + exact
        row.update(arity=arity, arity_kind="exact", fixed_arity=True, certainty="candidate",
                   reason=f"{name} holds the parts from {skip}; len({name}) == {exact} is read as the arity of the "
                          f"remainder, so {arity} parts")
    elif indices:
        arity = skip + max(indices) + 1
        row.update(arity=arity, arity_kind="at_least", certainty="candidate",
                   reason=f"{name} is indexed up to {max(indices)}, so at least {arity} parts")
    else:
        return row
    if conv_all:
        row["conversion"] = conv_all
        for position in range(skip + 1, row["arity"] + 1):
            row["conversions"][str(position)] = conv_all
    for position in range(1, skip + 1):
        row["conversions"].setdefault(str(position), "skipped")
    return row


# -- K5
@dataclass
class Binding:
    record: Record
    many: bool
    certainty: str
    how: str
    via: Optional[str] = None                   # file:line of the call that passed it (one hop)
    caller_guards: List[dict] = field(default_factory=list)


def _annotation_names(annotation: Optional[ast.AST], rec: Record) -> Optional[bool]:
    """None when the annotation does not name the record; else whether it is a collection of them."""
    if annotation is None:
        return None
    text = ast.unparse(annotation).strip("'\"")
    short = rec.name.split(".")[-1]
    if not re.search(rf"\b{re.escape(short)}\b", text):
        return None
    outer = re.match(r"^(?:typing\.)?(\w+)\[", text)
    return bool(outer and outer.group(1) in MANY)


class Values:
    """Where values of the record classes are, per function."""

    def __init__(self, ws: Workspace, records: List[Record]) -> None:
        self.ws = ws
        self.records = records
        self.returns: Dict[str, List[Tuple[Module, str, Record, bool]]] = {}   # function's last name -> returners
        for mod in ws.modules.values():
            for qual, fn in mod.functions.items():
                for rec in records:
                    many = _annotation_names(fn.returns, rec)
                    if many is not None:
                        self.returns.setdefault(qual.split(".")[-1], []).append((mod, qual, rec, many))
        self.bound: Dict[Tuple[str, str], Dict[str, Binding]] = {}               # (module, function) -> name -> binding

    def _returning(self, mod: Module, func: ast.AST) -> Optional[Tuple[Record, bool, str]]:
        """The record a call returns by its callee's annotation, with how the callee was found."""
        if isinstance(func, ast.Name):
            bound = mod.resolve(func.id)
            target_mod, last = (mod, func.id) if func.id in mod.functions else (
                (self.ws.modules.get(bound[0]), bound[1]) if bound and bound[1] else (None, None))
            if target_mod is not None and last in target_mod.functions:
                fn = target_mod.functions[last]
                for rec in self.records:
                    many = _annotation_names(fn.returns, rec)
                    if many is not None:
                        return rec, many, f"the return annotation of {target_mod.name}.{last} ({target_mod.file}:" \
                                          f"{fn.lineno}), resolved through the imports"
            return None
        if isinstance(func, ast.Attribute):
            if isinstance(func.value, ast.Name) and (mod.resolve(func.value.id) or func.value.id in mod.records):
                # an imported module, an imported name or a class: resolved exactly or not at all, never by name
                target = self.ws.module_named(mod, func.value.id)
                fn = target.functions.get(func.attr) if target else None
                if fn is None:
                    return None
                for rec in self.records:
                    many = _annotation_names(fn.returns, rec)
                    if many is not None:
                        return rec, many, f"the return annotation of {target.name}.{func.attr} ({target.file}:" \
                                          f"{fn.lineno}), resolved through the imports"
                return None
            connected = {m.name for m in self.ws.connected(mod)}
            hits = [(m, q, r, many) for m, q, r, many in self.returns.get(func.attr, [])
                    if m.name in connected and "." in q]
            if len({(r.module, r.name) for _, _, r, _ in hits}) == 1:
                m, q, r, many = hits[0]
                return r, many, f"the return annotation of {q} ({m.file}:{m.functions[q].lineno}), matched by the " \
                                f"method's name"
        return None

    def bind(self, mod: Module, fn: ast.AST, seeds: Optional[Dict[str, Binding]] = None) -> Dict[str, Binding]:
        names: Dict[str, Binding] = dict(seeds or {})
        args = fn.args
        for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs):
            for rec in self.records:
                many = _annotation_names(arg.annotation, rec)
                if many is not None:
                    names[arg.arg] = Binding(rec, many, "confirmed", f"{arg.arg} is annotated {ast.unparse(arg.annotation)}")
        for _ in range(2):                             # assignments, then loops over what they bound
            for node in ast.walk(fn):
                if isinstance(node, (ast.Assign, ast.AnnAssign)):
                    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                    if len(targets) != 1 or node.value is None:
                        continue
                    target = targets[0]
                    if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name):
                        key = ast.unparse(target)
                    elif isinstance(target, ast.Name):
                        key = target.id
                    else:
                        continue
                    if isinstance(node, ast.AnnAssign):
                        for rec in self.records:
                            many = _annotation_names(node.annotation, rec)
                            if many is not None:
                                names[key] = Binding(rec, many, "confirmed", f"{key} is annotated")
                    value = node.value
                    if isinstance(value, ast.Call):
                        rec, _ = self.ws.record_named(mod, value.func)
                        if rec is not None and rec in self.records:
                            names[key] = Binding(rec, False, "confirmed",
                                                 f"{key} is built by {rec.name}(...) at line {node.lineno}")
                            continue
                        got = self._returning(mod, value.func)
                        if got:
                            names[key] = Binding(got[0], got[1], "candidate", f"{key} is taken as {got[0].name} by {got[2]}")
                elif isinstance(node, (ast.For, ast.comprehension)):
                    self._loop(node.target, node.iter, names)
        return names

    @staticmethod
    def _loop(target: ast.AST, source: ast.AST, names: Dict[str, Binding]) -> None:
        def many(expr) -> Optional[Binding]:
            key = ast.unparse(expr)
            b = names.get(key)
            return b if b and b.many else None

        if isinstance(target, ast.Name):
            b = many(source)
            if b:
                names[target.id] = Binding(b.record, False, b.certainty, f"{target.id} iterates over {ast.unparse(source)}"
                                           f" ({b.how})", b.via, b.caller_guards)
            return
        if isinstance(target, ast.Tuple) and isinstance(source, ast.Call) and isinstance(source.func, ast.Name):
            if source.func.id == "zip":
                pairs = list(zip(target.elts, source.args))
            elif source.func.id == "enumerate" and len(target.elts) == 2 and source.args:
                pairs = [(target.elts[1], source.args[0])]
            else:
                return
            for elt, arg in pairs:
                b = many(arg)
                if b and isinstance(elt, ast.Name):
                    names[elt.id] = Binding(b.record, False, b.certainty,
                                            f"{elt.id} iterates over {ast.unparse(arg)} ({b.how})", b.via, b.caller_guards)

    def run(self) -> None:
        for mod in self.ws.modules.values():
            for qual, fn in mod.functions.items():
                got = self.bind(mod, fn)
                if got:
                    self.bound[(mod.name, qual)] = got
        # one hop: a function called with such a value binds its parameter
        hops: Dict[Tuple[str, str], Dict[str, Binding]] = {}
        for (mname, qual), names in list(self.bound.items()):
            mod = self.ws.modules[mname]
            fn = mod.functions[qual]
            for call in (n for n in ast.walk(fn) if isinstance(n, ast.Call)):
                passed = [(i, a) for i, a in enumerate(call.args) if ast.unparse(a) in names]
                passed += [(k.arg, k.value) for k in call.keywords if k.arg and ast.unparse(k.value) in names]
                if not passed:
                    continue
                for target_mod, target_qual, target_fn in self._callees(mod, call.func):
                    params = [a.arg for a in (*target_fn.args.posonlyargs, *target_fn.args.args)]
                    shift = 1 if ("." in target_qual and params[:1] and params[0] in ("self", "cls")
                                  and isinstance(call.func, ast.Attribute)) else 0
                    for where, arg in passed:
                        param = where if isinstance(where, str) else (
                            params[where + shift] if where + shift < len(params) else None)
                        if param is None or param in ("self", "cls"):
                            continue
                        b = names[ast.unparse(arg)]
                        guards = [g for g in guards_of(mod, call, ast.unparse(arg), b.record, fn)]
                        hops.setdefault((target_mod.name, target_qual), {})[param] = Binding(
                            b.record, b.many, "candidate",
                            f"{param} is passed {ast.unparse(arg)} at {mod.file}:{call.lineno} ({b.how})",
                            f"{mod.file}:{call.lineno}", guards)
        for (mname, qual), seeds in hops.items():
            mod = self.ws.modules[mname]
            current = self.bound.get((mname, qual), {})
            fresh = {k: v for k, v in seeds.items() if k not in current}
            if fresh:
                got = self.bind(mod, mod.functions[qual], fresh)
                self.bound[(mname, qual)] = {**got, **current}

    def _callees(self, mod: Module, func: ast.AST):
        """The workspace functions a call reaches: through the imports, or by a method's name in connected modules."""
        out = []
        if isinstance(func, ast.Name):
            if func.id in mod.functions:
                out.append((mod, func.id, mod.functions[func.id]))
            else:
                bound = mod.resolve(func.id)
                target = self.ws.modules.get(bound[0]) if bound and bound[1] else None
                if target and bound[1] in target.functions:
                    out.append((target, bound[1], target.functions[bound[1]]))
        elif isinstance(func, ast.Attribute):
            receiver = func.value
            if isinstance(receiver, ast.Name):
                bound = mod.resolve(receiver.id)
                target = self.ws.module_named(mod, receiver.id)
                if target is not None:
                    if func.attr in target.functions:
                        out.append((target, func.attr, target.functions[func.attr]))
                    return out
                cls = None
                if receiver.id in mod.functions or any(q == receiver.id for q in mod.records):
                    cls = (mod, receiver.id)
                elif bound and bound[1]:
                    cls = (self.ws.modules.get(bound[0]), bound[1])
                if cls and cls[0] is not None and f"{cls[1]}.{func.attr}" in cls[0].functions:
                    out.append((cls[0], f"{cls[1]}.{func.attr}", cls[0].functions[f"{cls[1]}.{func.attr}"]))
        return out


def _mentions(expr: ast.AST) -> Tuple[Set[Tuple[str, str]], Set[str]]:
    """The attribute reads (receiver text, attribute) and the bare names an expression holds."""
    attrs, names = set(), set()
    for node in ast.walk(expr):
        if isinstance(node, ast.Attribute):
            attrs.add((ast.unparse(node.value), node.attr))
        elif isinstance(node, ast.Name):
            names.add(node.id)
    return attrs, names


def _tests_above(mod: Module, node: ast.AST, stop: ast.AST) -> List[Tuple[ast.AST, bool]]:
    """The tests a node sits under inside `stop`, innermost first: (test, whether the node runs when it is true)."""
    out, child, cur = [], node, mod.parents.get(id(node))
    while cur is not None and cur is not stop:
        if isinstance(cur, (ast.If, ast.While, ast.IfExp)):
            if child in (cur.body if isinstance(cur.body, list) else [cur.body]) or child is cur.body:
                out.append((cur.test, True))
            elif child in (cur.orelse if isinstance(cur.orelse, list) else [cur.orelse]) or child is cur.orelse:
                out.append((cur.test, False))
        elif isinstance(cur, ast.BoolOp) and isinstance(cur.op, ast.And) and child in cur.values:
            for earlier in cur.values[:cur.values.index(child)]:
                out.append((earlier, True))
        elif isinstance(cur, ast.comprehension):
            pass
        elif isinstance(cur, (ast.GeneratorExp, ast.ListComp, ast.SetComp)):
            for comp in cur.generators:
                for test in comp.ifs:
                    if child is cur.elt:
                        out.append((test, True))
        child, cur = cur, mod.parents.get(id(cur))
    return out


def guards_of(mod: Module, node: ast.AST, value: str, rec: Record, fn: ast.AST, field_name: Optional[str] = None) -> List[dict]:
    """The tests above `node` that test another field of `value` directly or through one assigned variable."""
    # the nearest assignment before the node, of a name from a test of another field (one assignment, no more)
    assigned: Dict[str, Tuple[int, Set[str]]] = {}
    for stmt in sorted((s for s in ast.walk(fn) if isinstance(s, ast.Assign)), key=lambda s: s.lineno):
        if (stmt.end_lineno or stmt.lineno) >= getattr(node, "lineno", 0) or len(stmt.targets) != 1 or not isinstance(stmt.targets[0], ast.Name):
            continue
        is_test = isinstance(stmt.value, (ast.Compare, ast.BoolOp)) or (
            isinstance(stmt.value, ast.UnaryOp) and isinstance(stmt.value.op, ast.Not))
        attrs, _ = _mentions(stmt.value)
        tested = {a for r, a in attrs if r == value and a in rec.fields and a != field_name} if is_test else set()
        if tested:
            assigned[stmt.targets[0].id] = (stmt.lineno, tested)
        else:
            assigned.pop(stmt.targets[0].id, None)
    out = []
    for test, positive in _tests_above(mod, node, fn):
        attrs, names = _mentions(test)
        direct = sorted({a for r, a in attrs if r == value and a in rec.fields and a != field_name})
        through = sorted(n for n in names if n in assigned)
        if not direct and not through:
            continue
        out.append({"test": ast.unparse(test), "line": test.lineno, "positive": positive, "fields": direct,
                    "through": [{"name": n, "line": assigned[n][0], "fields": sorted(assigned[n][1])} for n in through]})
    return out


def k5_rows(ws: Workspace, records: List[Record]) -> List[dict]:
    values = Values(ws, records)
    values.run()
    rows = []
    for (mname, qual), names in values.bound.items():
        mod = ws.modules[mname]
        fn = mod.functions[qual]
        for node in ast.walk(fn):
            if not (isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load)):
                continue
            key = ast.unparse(node.value)
            b = names.get(key)
            if b is None or b.many or node.attr not in b.record.fields:
                continue
            rows.append(_k5(mod, fn, qual, node, key, b))
    rows.sort(key=lambda r: (r["file"], r["line"], r["col"]))
    return rows


def _k5(mod: Module, fn: ast.AST, qual: str, node: ast.Attribute, value: str, b: Binding) -> dict:
    rec = b.record
    guards = guards_of(mod, node, value, rec, fn, node.attr)
    parent = mod.parents.get(id(node))
    literal = None
    if isinstance(parent, ast.Compare) and len(parent.ops) == 1:
        other = parent.comparators[0] if parent.left is node else parent.left
        if isinstance(other, ast.Constant) and isinstance(other.value, (int, float)) and not isinstance(other.value, bool):
            literal = other.value
        elif isinstance(other, ast.UnaryOp) and isinstance(other.op, ast.USub) and isinstance(other.operand, ast.Constant):
            literal = -other.operand.value
        if literal is not None:
            literal = {"op": type(parent.ops[0]).__name__, "value": literal}
    certainty, reasons = b.certainty, [f"{value} is taken as {rec.name}: {b.how}"]
    direct = [g for g in guards if g["fields"]]
    through = [g for g in guards if g["through"] and not g["fields"]]
    if direct:
        reasons.append("read under " + "; ".join(f"`{g['test']}` (line {g['line']}), a test of {', '.join(g['fields'])}"
                                                 for g in direct))
        condition = "guarded"
    elif through:
        g = through[0]
        t = g["through"][0]
        reasons.append(f"read under `{g['test']}` (line {g['line']}), through {t['name']}, assigned at line {t['line']} "
                       f"from a test of {', '.join(t['fields'])}")
        certainty, condition = "candidate", "guarded through a variable"
    elif b.caller_guards:
        g = b.caller_guards[0]
        fields = g["fields"] or [f for t in g["through"] for f in t["fields"]]
        reasons.append(f"reached through the call at {b.via}, under the caller's `{g['test']}` "
                       f"({b.via.rsplit(':', 1)[0]}:{g['line']}), a test of {', '.join(fields)}")
        certainty, condition = "candidate", "caller's guard"
    else:
        reasons.append("read under no test of another field")
        condition = "none"
    if literal is not None:
        reasons.append(f"compared with {literal['value']}")
    return {"file": mod.file, "line": node.lineno, "col": node.col_offset + 1, "function": qual,
            "record": f"{rec.module}.{rec.name}", "field": node.attr, "position": rec.fields.index(node.attr) + 1,
            "value": value, "condition": condition, "guards": guards or b.caller_guards,
            "guard_line": (direct or through or [{}])[0].get("line") if (direct or through) else
            (b.caller_guards[0]["line"] if b.caller_guards else None),
            "via": b.via, "literal": literal, "certainty": certainty, "reason": "; ".join(reasons)}


# -- module facts for the signs
def _path_tail(expr: ast.AST) -> Optional[str]:
    """The last string literal of a path expression (`EBPF / "gnet" / "gn_batch.c"`, `"a/b.c"`, `Path("b.c")`)."""
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return expr.value
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Div):
        return _path_tail(expr.right)
    if isinstance(expr, ast.Call) and expr.args:
        return _path_tail(expr.args[-1])
    return None


def module_facts(mod: Module) -> dict:
    """String literals naming C files, module level sequences of paths, and subprocess calls with their argv."""
    literals = []
    for node in ast.walk(mod.tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and re.search(r"\.(c|h)$", node.value) \
                and len(node.value) < 300 and "\n" not in node.value:
            literals.append({"value": node.value, "line": node.lineno})
    sequences: Dict[str, List[Optional[str]]] = {}
    for stmt in mod.tree.body:
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name) \
                and isinstance(stmt.value, (ast.Tuple, ast.List)):
            sequences[stmt.targets[0].id] = [_path_tail(e) for e in stmt.value.elts]
    calls = []
    for node in ast.walk(mod.tree):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        name = f.attr if isinstance(f, ast.Attribute) else (f.id if isinstance(f, ast.Name) else None)
        receiver = ast.unparse(f.value) if isinstance(f, ast.Attribute) else None
        if name not in SUBPROCESS_CALLS:
            continue
        if isinstance(f, ast.Attribute) and receiver != "subprocess":
            continue
        if isinstance(f, ast.Name) and mod.resolve(name) != ("subprocess", name):
            continue
        argv = node.args[0] if node.args else None
        entry = {"line": node.lineno, "call": f"subprocess.{name}", "argv": ast.unparse(argv) if argv else "",
                 "literal_argv": isinstance(argv, ast.List), "first": None, "compiles": False, "sources": [],
                 "defines": []}
        if isinstance(argv, ast.List):
            words = [e.value if isinstance(e, ast.Constant) and isinstance(e.value, str) else None for e in argv.elts]
            for i, word in enumerate(words):
                if word in ("-D", "-U") and i + 1 < len(words) and words[i + 1]:
                    entry["defines"] += [word, words[i + 1]]
                elif word and word.startswith(("-D", "-U")) and len(word) > 2:
                    entry["defines"].append(word)
        if isinstance(argv, ast.List) and argv.elts:
            first = argv.elts[0]
            entry["first"] = _literal_text(first, mod)
            entry["compiles"] = entry["first"] in COMPILERS
            for elt in argv.elts:
                for sub in ast.walk(elt):
                    if isinstance(sub, ast.Subscript) and isinstance(sub.value, ast.Name) \
                            and sub.value.id in sequences and isinstance(sub.slice, ast.Constant) \
                            and isinstance(sub.slice.value, int) and sub.slice.value < len(sequences[sub.value.id]):
                        tail = sequences[sub.value.id][sub.slice.value]
                        if tail:
                            entry["sources"].append({"file": tail, "through": ast.unparse(sub)})
                    elif isinstance(sub, ast.Constant) and isinstance(sub.value, str) and re.search(r"\.(c|h)$", sub.value):
                        entry["sources"].append({"file": sub.value, "through": repr(sub.value)})
        calls.append(entry)
    return {"file": mod.file, "module": mod.name, "c_literals": literals, "sequences": sequences, "subprocess": calls}


def _literal_text(expr: ast.AST, mod: Module) -> Optional[str]:
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return expr.value
    if isinstance(expr, ast.Name):
        for stmt in mod.tree.body:
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name) \
                    and stmt.targets[0].id == expr.id and isinstance(stmt.value, ast.Constant) \
                    and isinstance(stmt.value.value, str):
                return stmt.value.value
    return None


def scan(repo: Path, files: List[str]) -> dict:
    """K2 sites, K5 rows and module facts for the workspace's Python files."""
    ws = Workspace(repo, files)
    sites = k2_sites(ws)
    records = []
    for row in sites:
        if row["constructor"]:
            module, _, name = row["constructor"].rpartition(".")
            mod = ws.modules.get(module)
            while mod is None and "." in module:          # a nested class: module.Outer.Inner
                module, _, outer = module.rpartition(".")
                name = f"{outer}.{name}"
                mod = ws.modules.get(module)
            rec = mod.records.get(name) if mod else None
            if rec and rec not in records:
                records.append(rec)
    return {"sites": sites, "depends": k5_rows(ws, records) if records else [],
            "facts": {m.file: module_facts(m) for m in ws.modules.values()}, "unreadable": ws.unreadable,
            "texts": {m.file: m.text for m in ws.modules.values()}}
