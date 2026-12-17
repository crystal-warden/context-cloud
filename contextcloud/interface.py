"""The declared public interface of what the workspace uses outside itself: symbols without bodies.

For each installed package an edge reaches, and each standard-library module, the surface it declares is read with
Python's own parser and kept as signatures, never as code to certify:

- **stubs**: a stubs distribution installed beside the package (`types-requests`, `requests-stubs`);
- **typeshed**: the stubs Jedi ships, for the standard library and for the third-party packages typeshed covers;
- **typed**: a package that ships `py.typed` declares its own types: its public names (no leading underscore), limited to
  a module's `__all__` when it has one;
- **__all__**: an untyped package's names listed in its modules' `__all__`, with their signatures as written.

A package with none of these declares nothing readable, and the index says so rather than reading its body. The surface is
scoped to the units the workspace's edges reach and cached by (distribution, version, source hash): a re-index that leaves
the environment as it was reads none of it again. A `Protocol` class is marked, so a call through one is never certain.
"""
from __future__ import annotations

import ast
import hashlib
import time
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from contextcloud import sourcetext
from contextcloud.external import STDLIB, Dist, Environment, canonical
from contextcloud import pyparse

KEEP_DUNDERS = {"__init__", "__call__", "__enter__", "__exit__", "__iter__", "__next__", "__getitem__", "__len__"}
Row = Dict


def _public(name: str) -> bool:
    return not name.startswith("_") or name in KEEP_DUNDERS


def _doc(node) -> Optional[str]:
    doc = ast.get_docstring(node) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) else None
    if not doc:
        return None
    lines = doc.strip().splitlines()
    first = lines[0].strip() if lines else ""
    return first[:200] or None


def _signature(node) -> str:
    if isinstance(node, ast.ClassDef):
        bases = [ast.unparse(b) for b in node.bases] + [ast.unparse(k) for k in node.keywords]
        return f"class {node.name}({', '.join(bases)})" if bases else f"class {node.name}"
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    returns = f" -> {ast.unparse(node.returns)}" if node.returns is not None else ""
    return f"{prefix} {node.name}({_arguments(node.args)}){returns}"


def _arguments(args: ast.arguments) -> str:
    """A parameter list as PEP 8 writes it: `n: int = -1`, but `n=-1` without an annotation."""
    def one(arg: ast.arg, default=None, star: str = "") -> str:
        text = star + arg.arg + (f": {ast.unparse(arg.annotation)}" if arg.annotation is not None else "")
        if default is not None:
            text += (" = " if arg.annotation is not None else "=") + ast.unparse(default)
        return text
    positional = args.posonlyargs + args.args
    defaults = [None] * (len(positional) - len(args.defaults)) + list(args.defaults)
    out = [one(a, d) for a, d in zip(positional, defaults)]
    if args.posonlyargs:
        out.insert(len(args.posonlyargs), "/")
    if args.vararg:
        out.append(one(args.vararg, star="*"))
    elif args.kwonlyargs:
        out.append("*")
    out += [one(a, d) for a, d in zip(args.kwonlyargs, args.kw_defaults)]
    if args.kwarg:
        out.append(one(args.kwarg, star="**"))
    return ", ".join(out)


def _is_overload(node) -> bool:
    for decorator in getattr(node, "decorator_list", []):
        text = ast.unparse(decorator)
        if text in ("overload", "typing.overload", "typing_extensions.overload", "t.overload"):
            return True
    return False


def _is_protocol(node: ast.ClassDef) -> bool:
    for base in node.bases:
        text = ast.unparse(base)
        head = text.split("[", 1)[0]
        if head in ("Protocol", "typing.Protocol", "typing_extensions.Protocol", "t.Protocol"):
            return True
    return False


def _all_names(tree: ast.Module) -> Optional[set]:
    """A module's `__all__` when it is written as a literal list or tuple of strings (with `+=` additions)."""
    names, found = set(), False
    for node in tree.body:
        targets, value = [], None
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
            targets, value = [node.target], node.value
        if any(isinstance(t, ast.Name) and t.id == "__all__" for t in targets) and isinstance(value, (ast.List, ast.Tuple)):
            found = True
            names |= {e.value for e in value.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)}
    return names if found else None


def _statements(body) -> Iterable:
    """A module or class body's statements, with those under `if` and `try` (typeshed's version checks) flattened in."""
    for node in body:
        if isinstance(node, ast.If):
            yield from _statements(node.body)
            yield from _statements(node.orelse)
        elif isinstance(node, ast.Try):
            yield from _statements(node.body)
            for handler in node.handlers:
                yield from _statements(handler.body)
            yield from _statements(node.orelse)
        else:
            yield node


class _Collector:
    def __init__(self, unit: str, dist: str, version: Optional[str], source: str, source_dist: Optional[str]) -> None:
        self.base = {"unit": unit, "dist": dist, "version": version, "source": source, "source_dist": source_dist}
        self.rows: Dict[str, Row] = {}

    def add(self, symbol: str, kind: str, node, file: str, overload: bool, protocol: bool = False,
            signature: Optional[str] = None) -> None:
        signature = signature or _signature(node)
        returns = ast.unparse(node.returns) if getattr(node, "returns", None) is not None else None
        row = self.rows.get(symbol)
        if row is None:
            self.rows[symbol] = {**self.base, "symbol": symbol, "kind": kind, "signature": signature, "doc": _doc(node),
                                 "returns": returns, "overloads": 1, "protocol": int(protocol), "file": file,
                                 "line": node.lineno, "_overload": overload}
            return
        if overload and row["_overload"]:
            row["signature"] += "\n" + signature
            row["overloads"] += 1
        elif overload and not row["_overload"]:
            pass                       # an implementation already seen, then its overloads: keep the first reading
        # A redefinition that is not an overload (a typeshed version branch, an implementation after its overloads) adds
        # nothing to what is declared: the first signatures stand.
        if not row["doc"]:
            row["doc"] = _doc(node)

    def module(self, module: str, tree: ast.Module, file: str, only: Optional[set], public_only: bool = True) -> None:
        for node in _statements(tree.body):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                name = node.name
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                name = node.target.id
            else:
                continue
            if (only is not None and name not in only) or (only is None and public_only and name.startswith("_")):
                continue
            symbol = f"{module}.{name}"
            if isinstance(node, ast.ClassDef):
                self.add(symbol, "class", node, file, False, _is_protocol(node))
                for member in _statements(node.body):
                    if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)) and _public(member.name):
                        self.add(f"{symbol}.{member.name}", "method", member, file, _is_overload(member))
                    elif isinstance(member, ast.AnnAssign) and isinstance(member.target, ast.Name) and _public(member.target.id):
                        self.add(f"{symbol}.{member.target.id}", "variable", member, file, False,
                                 signature=f"{member.target.id}: {ast.unparse(member.annotation)}")
            elif isinstance(node, ast.AnnAssign):
                self.add(symbol, "variable", node, file, False, signature=f"{name}: {ast.unparse(node.annotation)}")
            else:
                self.add(symbol, "function", node, file, _is_overload(node))

    def result(self) -> List[Row]:
        return [{k: v for k, v in row.items() if not k.startswith("_")} for row in self.rows.values()]


def _module_of(rel: str, stub_suffix: bool = False) -> str:
    parts = list(Path(rel).with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    if stub_suffix and parts and parts[0].endswith("-stubs"):
        parts[0] = parts[0][:-len("-stubs")]
    return ".".join(parts)


def _parse(path: Path) -> Optional[ast.Module]:
    try:
        return pyparse.parse(sourcetext.text(path, "replace"))
    except (OSError, SyntaxError, ValueError):
        return None


def _sources(folder: Path, files: Iterable[str]) -> Dict[str, str]:
    """module -> the file declaring it, a `.pyi` preferred over the `.py` beside it."""
    chosen: Dict[str, str] = {}
    for rel in sorted(files):
        module = _module_of(rel, stub_suffix=True)
        if module not in chosen or rel.endswith(".pyi"):
            chosen[module] = rel
    return chosen


def _typeshed_stubs(env: Environment, top: str) -> Optional[Tuple[Path, List[str]]]:
    """The typeshed folder holding stubs for the third-party module `top`, and its .pyi files relative to that folder."""
    if not env.typeshed:
        return None
    stubs = Path(env.typeshed) / "stubs"
    if not stubs.is_dir():
        return None
    for owner in sorted(stubs.iterdir()):
        if (owner / top).is_dir() or (owner / f"{top}.pyi").is_file():
            base = owner / top
            files = ([p.relative_to(owner).as_posix() for p in base.rglob("*.pyi")] if base.is_dir() else [f"{top}.pyi"])
            return owner, files
    return None


def package_plan(env: Environment, dist: Dist) -> Tuple[str, Optional[str], List[Tuple[Path, str]], str]:
    """Where a package's surface comes from: (source, source distribution, [(folder, file)], key hash)."""
    digest = hashlib.sha256(dist.source_hash().encode())
    for top in dist.tops:
        stubs = env.stub_dists(top)
        if stubs:
            stub = stubs[0]
            digest.update(f"{stub.key}\0{stub.version}\0{stub.source_hash()}".encode())
            files = [(Path(stub.location), rel) for rel in stub.files if rel.endswith(".pyi")]
            return "stubs", f"{stub.name} {stub.version}", files, digest.hexdigest()[:16]
    if not dist.typed:
        for top in dist.tops:
            found = _typeshed_stubs(env, top)
            if found:
                owner, files = found
                digest.update(f"typeshed\0{owner.name}\0{_jedi_version()}".encode())
                return "typeshed", f"typeshed stubs for {owner.name}, bundled with Jedi {_jedi_version()}", \
                    [(owner, rel) for rel in files], digest.hexdigest()[:16]
    files = [(Path(dist.location), rel) for rel in dist.files]
    return ("typed" if dist.typed else "__all__"), None, files, digest.hexdigest()[:16]


def _jedi_version() -> str:
    try:
        import jedi
        return jedi.__version__
    except Exception:
        return "unknown"


def build_package(env: Environment, dist: Dist) -> Tuple[str, Optional[str], List[Row], str]:
    source, source_dist, files, key = package_plan(env, dist)
    collector = _Collector(dist.key, dist.name, dist.version, source, source_dist)
    for module, (folder, rel) in sorted(_sources_pairs(files).items()):
        tree = _parse(folder / rel)
        if tree is None:
            continue
        listed = _all_names(tree)
        if source == "__all__":
            if listed:
                collector.module(module, tree, rel, listed)
        else:
            collector.module(module, tree, rel, listed)
    rows = collector.result()
    return (source if rows else "none"), source_dist, rows, key


def _sources_pairs(files: List[Tuple[Path, str]]) -> Dict[str, Tuple[Path, str]]:
    by_folder: Dict[str, Tuple[Path, str]] = {}
    for folder, rel in sorted(files, key=lambda pair: pair[1]):
        module = _module_of(rel, stub_suffix=True)
        if module not in by_folder or rel.endswith(".pyi"):
            by_folder[module] = (folder, rel)
    return by_folder


def build_stdlib(env: Environment, top: str) -> Tuple[str, Optional[str], List[Row], str]:
    unit = f"{STDLIB}:{top}"
    key = hashlib.sha256(f"{env.python_version}\0{_jedi_version()}".encode()).hexdigest()[:16]
    collector = _Collector(unit, STDLIB, env.python_version, "typeshed", f"typeshed bundled with Jedi {_jedi_version()}")
    if env.typeshed:
        stdlib = Path(env.typeshed) / "stdlib"
        base = stdlib / top
        files = ([p.relative_to(stdlib).as_posix() for p in base.rglob("*.pyi")] if base.is_dir()
                 else [f"{top}.pyi"] if (stdlib / f"{top}.pyi").is_file() else [])
        for module, rel in sorted(_sources(stdlib, files).items()):
            tree = _parse(stdlib / rel)
            if tree is not None:
                collector.module(module, tree, rel, _all_names(tree))
    rows = collector.result()
    return ("typeshed" if rows else "none"), collector.base["source_dist"], rows, key


def units_used(db) -> Tuple[set, set]:
    """The packages (canonical names) and standard-library top modules the workspace's edges reach."""
    dists = {canonical(row[0]) for row in db.execute(
        "SELECT DISTINCT dist FROM edges WHERE outside = 'package' AND dist IS NOT NULL")}
    tops = {row[0].split(".", 1)[0] for row in db.execute(
        "SELECT DISTINCT COALESCE(target, raw_target) FROM edges WHERE outside = 'stdlib' AND COALESCE(target, raw_target) IS NOT NULL")}
    tops.discard("builtins")
    return dists, tops


COLUMNS = ("unit", "dist", "version", "symbol", "kind", "signature", "doc", "returns", "overloads", "protocol", "source",
           "source_dist", "file", "line")


def refresh(db, env: Environment) -> Dict:
    """Bring the interface up to date with the units the edges reach: build what is new or changed, keep the rest, and
    drop what nothing uses any more."""
    t0 = time.time()
    dists, tops = units_used(db)
    keys = {row[0]: row[1:] for row in db.execute("SELECT unit, version, hash FROM interface_keys")}
    built, cached = [], []
    plans = []
    for key in sorted(dists):
        dist = env.dists.get(key)
        if dist is not None:
            plans.append((key, dist.name, dist.version, lambda d=dist: build_package(env, d),
                          lambda d=dist: package_plan(env, d)[3]))
    for top in sorted(tops):
        unit = f"{STDLIB}:{top}"
        plans.append((unit, STDLIB, env.python_version, lambda t=top: build_stdlib(env, t),
                      lambda: hashlib.sha256(f"{env.python_version}\0{_jedi_version()}".encode()).hexdigest()[:16]))
    wanted = {plan[0] for plan in plans}
    with db:
        for unit in set(keys) - wanted:
            db.execute("DELETE FROM interface WHERE unit = ?", (unit,))
            db.execute("DELETE FROM interface_keys WHERE unit = ?", (unit,))
        for unit, dist_name, version, build, key_of in plans:
            if keys.get(unit) == (version, key_of()):
                cached.append(unit)
                continue
            started = time.time()
            source, _source_dist, rows, key = build()
            db.execute("DELETE FROM interface WHERE unit = ?", (unit,))
            db.executemany(f"INSERT INTO interface ({', '.join(COLUMNS)}) VALUES ({', '.join('?' * len(COLUMNS))})",
                           [tuple(row.get(c) for c in COLUMNS) for row in rows])
            db.execute("INSERT OR REPLACE INTO interface_keys VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (unit, dist_name, version, key, source, len(rows), round(time.time() - started, 4)))
            built.append(unit)
    return {"built": sorted(built), "cached": sorted(cached), "seconds": round(time.time() - t0, 3)}


def lookup(db, symbol: str) -> Optional[Dict]:
    row = db.execute("SELECT symbol, kind, signature, doc, returns, overloads, protocol, source, source_dist, dist, version, file,"
                     " line FROM interface WHERE symbol = ? LIMIT 1", (symbol,)).fetchone()
    if row is None:
        return None
    return dict(zip(("symbol", "kind", "signature", "doc", "returns", "overloads", "protocol", "source", "source_dist",
                     "dist", "version", "file", "line"), row))


def _possessive(name: str) -> str:
    return f"{name}'" if name.endswith("s") else f"{name}'s"


def declared_by(source: str, dist: str, source_dist: Optional[str]) -> str:
    """Where a signature came from, in words."""
    if source == "stubs":
        return f"from the stubs in {source_dist}"
    if source == "typeshed":
        return f"from the {source_dist}" if source_dist and source_dist.startswith("typeshed") else "from typeshed"
    if source == "typed":
        return f"from {_possessive(dist)} own typed sources (py.typed)"
    if source == "__all__":
        return f"from the names {dist} lists in __all__, as written (no declared types)"
    return f"{dist} declares no interface Context Cloud can read (no stubs, no py.typed, no __all__)"
