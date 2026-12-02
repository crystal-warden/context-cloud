"""clang's JSON AST for one C file: where clang is, which flags, the dump, and its locations made explicit.

clang is an optional engine, found through `CONTEXTCLOUD_CLANG` or `clang` on the path, as scip-python is found through
`SCIP_PYTHON`. Without it nothing about C is recorded. Its version is kept on every row it gave; Apple's clang has not
been checked to give `-ast-dump=json` the same way (docs/format-contracts.md), so a version naming Apple is marked
unverified.

**Flags**, in order: the repository's `compile_commands.json` when it names the file;
else the file's own build line in its comments (`cc -O2 -std=gnu11 -I prismpath-ebpf -o gn_batch ...`), read for `-I`,
`-D`, `-U` and `-std` only; else `-I <repo>` and `-I <the file's folder>`. Which of the three was used is kept with the rows.

**Locations.** clang's JSON names a location's `file` and `line` only when they differ from the location printed
before it, in print order; every location has its `offset` and `col`. `explicit` walks the dump in that order and
writes `file` and `line` into every location, so a part of the tree can be read, or kept, on its own. Paths are made
relative to the repository; a path outside it stays absolute.

**Recordings** (`record`, for the fixtures): the dump of one file with its locations explicit, cut to the functions in
the repository's own files that hold a call of the printf or scanf families, gzipped, with the clang version, the
flags, their source, the error count and the hash of every repository file the kept functions came from. The
extractors read a recording exactly as they read a live dump, so the suite runs without clang.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import time
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple

ENV = "CONTEXTCLOUD_CLANG"
PRINTF_FAMILY = ("printf", "fprintf", "dprintf", "sprintf", "snprintf", "vprintf", "vfprintf", "vdprintf", "vsprintf",
                 "vsnprintf")
SCANF_FAMILY = ("scanf", "fscanf", "sscanf", "vscanf", "vfscanf", "vsscanf")
FORMAT_FUNCTIONS = PRINTF_FAMILY + SCANF_FAMILY
FLAG_SOURCES = ("compile_commands", "build line", "default")
_COMPILERS = ("cc", "gcc", "clang")


# -- clang itself
def find_clang(given: Optional[str] = None) -> Optional[str]:
    """The clang to run: `given`, else `$CONTEXTCLOUD_CLANG`, else `clang` on the path; None when there is none."""
    for candidate in (given, os.environ.get(ENV)):
        if candidate:
            return candidate if (Path(candidate).is_file() or shutil.which(candidate)) else None
    return shutil.which("clang")


def clang_version(clang: str) -> str:
    """clang's own first line of `--version`, with `(unverified)` when it is Apple's."""
    try:
        done = subprocess.run([clang, "--version"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return "clang (version unreadable)"
    first = (done.stdout or done.stderr).strip().splitlines()[0] if (done.stdout or done.stderr).strip() else "clang"
    return f"{first} (unverified: -ast-dump=json not checked on Apple clang)" if "Apple" in first else first


# -- flags
def _keep(args: List[str], base: Path, repo: Path) -> List[str]:
    """`-I`, `-D`, `-U` and `-std` from a command line; a relative include folder is read from `base`, else the repo root."""
    out: List[str] = []
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in ("-I", "-D", "-U") and i + 1 < len(args):
            value, flag, i = args[i + 1], arg, i + 2
        elif arg.startswith(("-I", "-D", "-U")) and len(arg) > 2:
            value, flag, i = arg[2:], arg[:2], i + 1
        elif arg.startswith("-std="):
            out.append(arg)
            i += 1
            continue
        else:
            i += 1
            continue
        if flag == "-I" and not Path(value).is_absolute():
            for root in (base, repo):
                if (root / value).is_dir():
                    value = str((root / value).resolve())
                    break
        out += [flag, value]
    return out


def build_line(text: str, name: str) -> Optional[str]:
    """The file's own build line: a comment line that starts with cc, gcc or clang and names `name`, with its
    backslash continuations joined; None when the comments hold none."""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        bare = re.sub(r"^\s*(//+|/\*+|\*+)?\s*", "", line)
        if not bare.split() or bare.split()[0] not in _COMPILERS:
            continue
        joined = bare.rstrip()
        follow = index
        while joined.endswith("\\") and follow + 1 < len(lines):
            follow += 1
            joined = joined[:-1] + " " + re.sub(r"^\s*(//+|\*+)?\s*", "", lines[follow]).rstrip()
        joined = joined.split("*/")[0]
        if re.search(rf"(^|[\s/]){re.escape(name)}(\s|$)", joined):
            return joined
    return None


def flags_for(repo: Path, rel: str, text: Optional[str] = None) -> Tuple[List[str], str]:
    """The flags to parse `rel` with and where they came from (one of FLAG_SOURCES)."""
    repo = Path(repo).resolve()
    path = repo / rel
    commands = repo / "compile_commands.json"
    if commands.is_file():
        try:
            entries = json.loads(commands.read_text())
        except (OSError, ValueError):
            entries = []
        for entry in entries if isinstance(entries, list) else []:
            directory = Path(entry.get("directory", repo))
            target = (directory / entry.get("file", "")).resolve()
            if target == path.resolve():
                args = entry.get("arguments") or shlex.split(entry.get("command", ""))
                return _keep(args, directory, repo), "compile_commands"
    text = path.read_text(errors="replace") if text is None else text
    line = build_line(text, path.name)
    if line:
        try:
            args = shlex.split(re.sub(r"\$\([^)]*\)", "", line))
        except ValueError:
            args = line.split()
        return _keep(args, repo, repo), "build line"
    return ["-I", str(repo), "-I", str(path.parent)], "default"


# -- the dump
def dump(clang: str, repo: Path, rel: str, flags: List[str], timeout: float = 120) -> dict:
    """Run clang on `rel` from the repository root: {ast, errors, first_error, bytes, seconds}. `ast` is None when
    clang wrote no JSON (it could not start, or timed out)."""
    started = time.monotonic()
    cmd = [clang, "-fsyntax-only", "-fno-color-diagnostics", "-ferror-limit=0", *flags, "-Xclang", "-ast-dump=json",
           rel]
    if not rel.endswith(".c"):
        cmd[1:1] = ["-x", "c"]
    try:
        done = subprocess.run(cmd, cwd=str(Path(repo).resolve()), capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ast": None, "errors": 1, "first_error": f"clang did not finish: {exc}", "bytes": 0,
                "seconds": round(time.monotonic() - started, 3)}
    errors = [line for line in done.stderr.decode(errors="replace").splitlines()
              if ": error:" in line or ": fatal error:" in line]
    try:
        ast = json.loads(done.stdout) if done.stdout.strip() else None
    except ValueError:
        ast = None
    return {"ast": ast, "errors": len(errors), "first_error": errors[0] if errors else "",
            "bytes": len(done.stdout), "seconds": round(time.monotonic() - started, 3)}


# -- locations
def _relative(name: str, repo: Path) -> str:
    path = Path(name)
    full = (repo / path) if not path.is_absolute() else path
    full = Path(os.path.normpath(str(full)))
    try:
        return full.relative_to(repo).as_posix()
    except ValueError:
        return full.as_posix()


def explicit(ast: dict, repo: Path) -> dict:
    """Write `file` (relative to the repository) and `line` into every location of the dump, in clang's print order.
    Returns the same tree."""
    repo = Path(repo).resolve()
    state = {"file": None, "line": None}
    names: Dict[str, str] = {}

    def location(loc: dict) -> None:
        if "file" in loc:
            raw = loc["file"]
            state["file"] = names.setdefault(raw, _relative(raw, repo))
        if "line" in loc:
            state["line"] = loc["line"]
        loc["file"], loc["line"] = state["file"], state["line"]

    def walk(value) -> None:
        if isinstance(value, dict):
            if "offset" in value and "col" in value:
                location(value)
                return
            for key, item in value.items():
                if key == "includedFrom":
                    continue                      # names a file, is not a location, changes no state
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(ast)
    return ast


def begin(node: dict) -> dict:
    """A node's first location as written (the expansion's, for a macro), or {}."""
    rng = node.get("range") or {}
    loc = rng.get("begin") or node.get("loc") or {}
    if "expansionLoc" in loc:
        loc = loc["expansionLoc"]
    return loc


def spelled(loc: dict) -> dict:
    """The spelling of a location (where the characters are), or the location itself."""
    return loc.get("spellingLoc", loc)


def nodes(tree: dict) -> Iterator[Tuple[dict, Tuple[dict, ...]]]:
    """Every node with its ancestors, outermost first."""
    stack = [(tree, ())]
    while stack:
        node, ancestors = stack.pop()
        yield node, ancestors
        inner = node.get("inner") or []
        for child in reversed(inner):
            stack.append((child, ancestors + (node,)))


def callee(call: dict) -> Optional[str]:
    """The name a CallExpr calls, through implicit casts; None for a call through a pointer."""
    inner = call.get("inner") or []
    target = inner[0] if inner else {}
    while target.get("kind") in ("ImplicitCastExpr", "ParenExpr") and target.get("inner"):
        target = target["inner"][0]
    if target.get("kind") == "DeclRefExpr":
        return (target.get("referencedDecl") or {}).get("name")
    return None


def _holds_format_call(node: dict) -> bool:
    return any(n.get("kind") == "CallExpr" and callee(n) in FORMAT_FUNCTIONS for n, _ in nodes(node))


def trim(ast: dict, repo: Path) -> dict:
    """The top-level declarations in the repository's own files that hold a printf or scanf family call; locations
    must already be explicit."""
    kept = []
    for decl in ast.get("inner") or []:
        loc = begin(decl)
        name = loc.get("file")
        if not name or Path(name).is_absolute() or not _holds_format_call(decl):
            continue
        kept.append(decl)
    return {"kind": ast.get("kind", "TranslationUnitDecl"), "inner": kept}


def files_of(tree: dict) -> List[str]:
    """The repository files any location of the tree names."""
    seen = set()

    def walk(value):
        if isinstance(value, dict):
            if "offset" in value and "col" in value:
                if value.get("file") and not Path(value["file"]).is_absolute():
                    seen.add(value["file"])
                return
            for key, item in value.items():
                if key != "includedFrom":
                    walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(tree)
    return sorted(seen)


def sha256_of(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _end_line(node: dict) -> Optional[int]:
    end = (node.get("range") or {}).get("end") or {}
    return end.get("expansionLoc", end).get("line")


def summarize(ast: dict) -> Tuple[List[dict], List[str]]:
    """The functions defined in repository files, each with its linkage, its lines and the functions it names (with
    the line of each reference), and the functions a file scope initializer names: what compiled.py's reachability
    reads. Locations must already be explicit."""
    functions, file_scope = [], []
    for decl in ast.get("inner") or []:
        loc = begin(decl)
        name = loc.get("file")
        if not name or Path(name).is_absolute():
            continue
        refs = sorted({((n.get("referencedDecl") or {}).get("name"), begin(n).get("line"))
                       for n, _ in nodes(decl) if n.get("kind") == "DeclRefExpr"
                       and (n.get("referencedDecl") or {}).get("kind") == "FunctionDecl"}, key=lambda r: (r[1] or 0, r[0]))
        if decl.get("kind") == "FunctionDecl" and any(c.get("kind") == "CompoundStmt" for c in decl.get("inner") or []):
            functions.append({"name": decl.get("name"), "static": decl.get("storageClass") == "static", "file": name,
                              "begin": loc.get("line"), "end": _end_line(decl), "refs": [list(r) for r in refs]})
        elif decl.get("kind") == "VarDecl":
            file_scope += [r[0] for r in refs]
    return functions, sorted(set(file_scope))


def parse(repo: Path, rel: str, clang: str) -> dict:
    """Parse one file live: {ast (explicit, whole), meta}."""
    repo = Path(repo).resolve()
    flags, source = flags_for(repo, rel)
    got = dump(clang, repo, rel, flags)
    ast = explicit(got["ast"], repo) if got["ast"] is not None else None
    shown = [_relative(f, repo) if Path(f).is_absolute() and f.startswith(str(repo)) else f for f in flags]
    meta = {"file": rel, "version": clang_version(clang), "flags": shown, "flags_source": source,
            "errors": got["errors"], "first_error": got["first_error"], "bytes": got["bytes"],
            "seconds": got["seconds"]}
    if ast is not None:
        meta["functions"], meta["file_scope_refs"] = summarize(ast)
    return {"ast": ast, "meta": meta}


def record_name(rel: str) -> str:
    return rel.replace("/", "__") + ".json.gz"


def record(repo: Path, rel: str, out_dir: Path, clang: Optional[str] = None) -> Path:
    """Record one file's dump for the fixtures (see the module's docstring); returns the file written."""
    repo = Path(repo).resolve()
    clang = find_clang(clang)
    if clang is None:
        raise RuntimeError("no clang: set CONTEXTCLOUD_CLANG or put clang on the path")
    got = parse(repo, rel, clang)
    if got["ast"] is None:
        raise RuntimeError(f"clang wrote no AST for {rel}: {got['meta']['first_error']}")
    kept = trim(got["ast"], repo)
    meta = dict(got["meta"])
    # flags hold absolute include folders of the machine that recorded; the repository-relative form is kept instead
    meta["flags"] = [_relative(f, repo) if Path(f).is_absolute() and f.startswith(str(repo)) else f
                     for f in meta["flags"]]
    meta["sha256"] = {name: sha256_of(repo / name) for name in sorted(set(files_of(kept)) | {rel})}
    meta["trimmed"] = True
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / record_name(rel)
    with gzip.open(path, "wt", encoding="utf-8", compresslevel=9) as handle:
        handle.write(json.dumps({"meta": meta, "ast": kept}, separators=(",", ":"), sort_keys=False))
    return path


def load_record(path: Path) -> dict:
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        return json.loads(handle.read())


def main(argv=None) -> int:
    """python -m contextcloud.formats.clang_ast record <repo> <out_dir> <file.c> [...]"""
    import sys
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) < 4 or argv[0] != "record":
        print(main.__doc__, file=sys.stderr)
        return 2
    repo, out = Path(argv[1]), Path(argv[2])
    for rel in argv[3:]:
        path = record(repo, rel, out)
        print(f"{rel}: {path} ({path.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
