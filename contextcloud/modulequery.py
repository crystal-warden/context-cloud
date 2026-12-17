"""Questions about whole modules, answered from the index: `between` (the calls and imports that cross from one module,
package or name prefix to another) and `outline` (what a module, package or file defines).

Both take an open index and return a dict. A name that matches nothing comes back as {"error": ..., "suggestions": [...]}
and two names that overlap as {"error": ...}. The command line (cli.py) and the MCP server (mcp_server.py) print or send
the same dict. Nothing here is new analysis: the edges are the call graph's, as `calls` reads them, and the imports
are the `imports` rows the indexer already wrote.
"""
from __future__ import annotations

import os
import re
from collections import Counter
from pathlib import Path, PurePosixPath
from typing import Dict, List, Optional, Tuple

from contextcloud.certainty import NAMES

CAP = 50                 # the edges (or symbols) listed when the caller does not ask for all
RANK = {"certain": 0, "likely": 1, "unknown": 2}
_RESOLUTION = {"semantic": "certain", "heuristic": "likely", "unknown": "unknown"}


def under(name: Optional[str], scope: str) -> bool:
    return bool(name) and (name == scope or name.startswith(scope + "."))


def modules(db) -> Dict[str, str]:
    """{file: dotted module} for every file of the index. A file with symbols is named by them (the longest tail of its
    path that its symbols start with). A file with none borrows the leading directories its neighbours drop."""
    shortest: Dict[str, str] = {}
    for file, symbol in db.execute("SELECT file, symbol FROM symbols WHERE tier = 'saved'"):
        if file not in shortest or len(symbol) < len(shortest[file]):
            shortest[file] = symbol
    found: Dict[str, str] = {}
    dropped: Dict[str, int] = {}
    for file, symbol in shortest.items():
        parts = _parts(file)
        for i in range(len(parts)):
            if symbol.startswith(".".join(parts[i:]) + "."):
                found[file] = ".".join(parts[i:])
                dropped[str(PurePosixPath(file).parent)] = i
                break
    for (file,) in db.execute("SELECT DISTINCT file FROM edges WHERE tier = 'saved'"):
        if file in found:
            continue
        parts = _parts(file)
        folder = PurePosixPath(file).parent
        drop = 0
        for ancestor in [folder, *folder.parents]:
            if str(ancestor) in dropped:
                drop = dropped[str(ancestor)]
                break
        found[file] = ".".join(parts[drop:]) if parts[drop:] else ".".join(parts)
    return found


def _parts(file: str) -> List[str]:
    parts = file[:-3].split("/") if file.endswith(".py") else file.split("/")
    return parts[:-1] if parts[-1] == "__init__" else parts


def _is_file(text: str) -> bool:
    return text.endswith(".py") or "/" in text or "\\" in text


def _file_of(text: str, files: Dict[str, str], repo: Optional[str]) -> Optional[str]:
    """The index's spelling of a file path given (relative, ./relative or absolute), or None."""
    text = text.replace("\\", "/")
    if repo and os.path.isabs(text):
        try:
            text = str(Path(text).resolve().relative_to(repo))
        except ValueError:
            pass
    text = text[2:] if text.startswith("./") else text
    if text in files:
        return text
    tails = [f for f in files if f.endswith("/" + text)]
    return tails[0] if len(tails) == 1 else None


def suggestions(text: str, files: Dict[str, str], symbols: List[str]) -> List[str]:
    """Up to five near names: modules, packages and symbols whose last dotted part matches the last part of what was
    given (or the stem of the file given), ignoring case; failing that, ones that contain it."""
    last = PurePosixPath(text.replace("\\", "/")).stem if _is_file(text) else text.split(".")[-1]
    last = last.lower()
    pool = set()
    for module in files.values():
        parts = module.split(".")
        pool.update(".".join(parts[:i]) for i in range(1, len(parts) + 1))
    pool.update(s for s in symbols if s.count(".") <= 3)
    exact = sorted(n for n in pool if n.split(".")[-1].lower() == last)
    near = sorted(n for n in pool if last and last in n.split(".")[-1].lower() and n not in exact)
    return (exact + near)[:5]


def _scope(db, text: str, files: Dict[str, str], repo: Optional[str]) -> Tuple[Optional[Tuple[str, Optional[str]]], Dict]:
    """(name, the one file it is, when a file was given) or an error dict."""
    given = text.strip()
    if _is_file(given):
        file = _file_of(given, files, repo)
        if file is not None:
            return (files[file], file), {}
    else:
        if any(under(m, given) for m in files.values()):
            return (given, None), {}
        if any(under(sym, given) for (sym,) in db.execute("SELECT DISTINCT symbol FROM symbols WHERE tier = 'saved'")):
            return (given, None), {}
    symbols = [s for (s,) in db.execute("SELECT DISTINCT symbol FROM symbols WHERE tier = 'saved' AND"
                                        " symbol_kind IN ('class', 'function')")]
    near = suggestions(given, files, symbols)
    what = "file" if _is_file(given) else "module, package or name"
    message = f"no {what} named {given!r} in the index"
    if near:
        message += "\nnear names:\n" + "\n".join(f"  {n}" for n in near)
    return None, {"error": message, "not_found": given, "suggestions": near}


def _place(at: str) -> Dict:
    file, line, col = at.rsplit(":", 2)
    return {"file": file, "line": int(line), "col": int(col)}


def between(db, graph: Dict, a: str, b: str, repo: Optional[str] = None, cap: Optional[int] = CAP) -> Dict:
    """Every call edge, and every import, from `a` to `b` and from `b` to `a`. `graph` is ValueFlow.graph()."""
    files = modules(db)
    scopes = []
    for text in (a, b):
        found, error = _scope(db, text, files, repo)
        if found is None:
            return error
        scopes.append(found[0])
    sa, sb = scopes
    if under(sa, sb) or under(sb, sa):
        return {"error": f"{a!r} and {b!r} overlap ({sa} and {sb}), so there is no crossing to report; give two "
                         "separate modules, packages or names", "overlap": [sa, sb]}
    known = {s for (s,) in db.execute("SELECT symbol FROM symbols WHERE tier = 'saved' AND symbol_kind IN"
                                      " ('function', 'method', 'class')")}
    classes = {s for (s,) in db.execute("SELECT symbol FROM symbols WHERE tier = 'saved' AND symbol_kind = 'class'")}

    def calls(src: str, dst: str) -> List[Dict]:
        seen, out = set(), []
        for caller, edges in graph.items():
            if not under(caller, src):
                continue
            for callee, rank, ev in edges:
                if not under(callee, dst) or (callee.endswith(".__init__") and callee not in known
                                              and callee[:-9] in classes):
                    continue
                key = (caller, callee, ev["at"])
                if key in seen:
                    continue
                seen.add(key)
                out.append(dict(caller=caller, callee=callee, certainty=NAMES[rank], **_place(ev["at"])))
        return sorted(out, key=lambda e: (RANK[e["certainty"]], e["file"], e["line"], e["col"], e["caller"], e["callee"]))

    def imports(src: str, dst: str) -> List[Dict]:
        out = []
        for file, line, name, target, target_module, resolution in db.execute(
                "SELECT file, line, name, target, target_module, resolution FROM edges WHERE tier = 'saved'"
                " AND kind = 'imports' ORDER BY file, line"):
            if under(files.get(file), src) and (under(target_module, dst) or under(target, dst)):
                out.append({"importer": files[file], "name": name, "imports": target or target_module,
                            "certainty": _RESOLUTION.get(resolution, "unknown"), "file": file, "line": line})
        return out

    def named_by_django(src: str, dst: str) -> List[Dict]:
        """The `include` and INSTALLED_APPS strings (urlconf.py) written under `src` that name something under `dst`."""
        from contextcloud import urlconf
        return [{"referrer": files[e["file"]], "kind": e["kind"], "names": e["names"], "file": e["file"], "line": e["line"]}
                for e in urlconf.string_entries(db) if under(files.get(e["file"]), src) and under(e["names"], dst)]

    def shape(items: List[Dict]) -> Dict:
        count = Counter(i["certainty"] for i in items)
        shown = items if cap is None else items[:cap]
        return {"counts": {"total": len(items), **{k: count[k] for k in RANK}}, "shown": len(shown),
                "truncated": len(shown) < len(items), "edges": shown}

    def strings(items: List[Dict]) -> Dict:
        """The same list shape as `shape`, without certainty: a string in the text is there or it is not."""
        shown = items if cap is None else items[:cap]
        return {"counts": {"total": len(items)}, "shown": len(shown), "truncated": len(shown) < len(items), "edges": shown}

    return {"command": "between", "a": sa, "b": sb, "cap": cap,
            "a_to_b": shape(calls(sa, sb)), "b_to_a": shape(calls(sb, sa)),
            "imports": {"a_to_b": shape(imports(sa, sb)), "b_to_a": shape(imports(sb, sa))},
            "django_strings": {"a_to_b": strings(named_by_django(sa, sb)), "b_to_a": strings(named_by_django(sb, sa))}}


def _migrations_folder(file: str) -> bool:
    return "migrations" in PurePosixPath(file).parts[:-1]


def outline(db, x: str, repo: Optional[str] = None, cap: Optional[int] = CAP, fold_migrations: bool = False) -> Dict:
    """What a module, package or file defines: name, kind, file and line, ordered by file then line. A package also
    gets the count per submodule. A class or other name prefix is accepted too.

    Each symbol of a Django migration module (a module in a `migrations` folder that defines a `Migration` class, or
    any module of that folder defining one when its text cannot be read) carries `migration: true`, and `migrations`
    holds one summary per migrations package. With `fold_migrations` the migration symbols and submodules are left
    out of the listing and the counts, unless the outline was asked for inside the migrations folder itself. A class
    that is a Django model carries `model: true` and each field it assigns carries `field: {type, to}`, both read from
    the module text (modelfields.py)."""
    from contextcloud.modelfields import ModelReader
    files = modules(db)
    found, error = _scope(db, x, files, repo)
    if found is None:
        return error
    name, only = found
    mine = {only} if only else {f for f, m in files.items() if under(m, name)}
    rows = []
    for file, symbol, kind, line in db.execute("SELECT file, symbol, symbol_kind, line FROM symbols WHERE tier = 'saved'"
                                               " ORDER BY file, line, col"):
        if file in mine or (not mine and under(symbol, name)):
            rows.append((file, symbol, kind, line))
    # parameters and locals belong to their function, not to the module
    functions = {s for _, s, k, _ in rows if k in ("function", "method")}
    def local(symbol: str) -> bool:
        parts = symbol.split(".")
        return any(".".join(parts[:i]) in functions for i in range(1, len(parts)))

    top = [r for r in rows if r[2] != "parameter" and not local(r[1])]
    top.sort(key=lambda r: (r[0], r[3]))
    reader = ModelReader(repo, {m: f for f, m in files.items()})
    classes = {s for _, s, k, _ in top if k == "class"}
    migration_files = {f for f in {r[0] for r in top}
                       if _migrations_folder(f) and f"{files.get(f)}.Migration" in classes and reader.migration(f) is not False}
    summaries = []
    for package in sorted({files[f].rsplit(".", 1)[0] for f in migration_files}):
        members = sorted(f for f in migration_files if files[f].rsplit(".", 1)[0] == package)
        summaries.append({"package": package, "modules": len(members), "newest": files[members[-1]].rsplit(".", 1)[1],
                          "symbols": sum(1 for r in top if r[0] in members)})
    inside = "migrations" in name.split(".") or (only is not None and only in migration_files)
    folded = fold_migrations and not inside
    if folded:
        top = [r for r in top if r[0] not in migration_files]
    shown = top if cap is None else top[:cap]
    models = {file: reader.models(file) for file in {r[0] for r in shown}}
    symbols = []
    for file, symbol, kind, line in shown:
        entry = {"name": symbol, "kind": kind, "file": file, "line": line}
        module = files.get(file, "")
        local_name = symbol[len(module) + 1:] if symbol.startswith(module + ".") else ""
        owner, _, attribute = local_name.rpartition(".")
        if kind == "class" and local_name in models[file]:
            entry["model"] = True
        elif kind == "variable" and owner in models[file]:
            field = next((f for f in models[file][owner] if f.attribute == attribute and f.line == line), None)
            if field is not None:
                entry["field"] = {"type": field.type, "to": field.to}
        if file in migration_files:
            entry["migration"] = True
        symbols.append(entry)
    result = {"command": "outline", "name": name, "kind": "file" if only else ("module" if mine else "name"), "cap": cap,
              "count": len(top), "shown": len(shown), "truncated": len(shown) < len(top),
              "symbols": symbols, "migrations": summaries, "migrations_folded": bool(folded and summaries)}
    submodules = Counter(files.get(f, f) for f, _, _, _ in top)
    if not only and any(m != name for m in submodules):
        result["kind"] = "package"
        result["submodules"] = [{"module": m, "symbols": n} for m, n in sorted(submodules.items())]
    return result
