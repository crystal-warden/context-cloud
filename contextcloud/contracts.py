# SPDX-License-Identifier: Apache-2.0
"""Contract statements: short facts about a program, signed by its owner, that Context Cloud checks on the index.

A contract is a list of statements from a closed set. Context Cloud checks each on the index it answers from and says
`holds`, `broken` with a witness (the file, line and column of the use that breaks it), or `unchecked` with a reason
(a statement or statement format version it does not know, arguments it cannot read, a file it cannot read or that
is not the version the index holds). Only a statement that holds may narrow a walk, and only by the part of the walk
it makes unnecessary. A broken or unchecked statement is not used, and the answer is the one without it, so no
statement's failure ever makes an answer `no`.

The contract is JSON: `{"format": 1, "statements": [{"statement": "test_roots", "globs": ["tests/**"]},
{"statement": "no_rebinding"}]}`.

  test_roots     The indexed files matching the globs are tests, and no other file reaches them by any route the
                 walk knows. Checked on every file outside them: no import of a module inside them (absolute,
                 relative, or a bare name a test module's last name spells), no import of a test runner (`pytest`,
                 `unittest` other than `unittest.mock`, `doctest`, `nose`), which finds and runs tests by itself, no
                 text with no white space (a dotted name, a path or an entry point an outside loader may import) that
                 names a test module, a test symbol or a top package only tests have, no `__all__` text of a package
                 that names a test module in it, and no entry point, script or plugin section of `pyproject.toml` or
                 `setup.cfg` that names one. A call, store or value flow from code outside the roots into a test
                 symbol needs a value or module a test made, which exists only once a test module runs, so these are
                 the routes for code. A file under the roots may also be read as data, so test_roots holds only
                 when the reflection allowlist holds on every production file and no production file names an
                 outside name that reaches the file system by a path (`FILE_READERS`); otherwise it is unchecked.
                 Reflection outside the roots still reads `dynamic_code`. With it, what protected code
                 does means what it does when no test runs, so the walks drop every test file's symbols, calls,
                 stores and texts (`apply`).
  no_rebinding   Outside the test roots (everywhere when test_roots does not hold), every name is bound once and
                 looked up by name. Checked: no reflection or code run from a string (`implicit.dynamic_code`), no
                 `setattr` or `delattr` (nor `__setattr__`, `__delattr__`), no `global` statement, no name of a
                 module or class body bound by a def, class or import and bound again, no assignment expression and
                 no import in a class body or at module level by `:=`, and every attribute store is into an instance:
                 never a special attribute, never a name (or an attribute of a name) a module binds to an import,
                 class or def, never `cls`, `type(...)`, `super()` or `__class__`, and only of a name the index
                 records as stored
                 (`writes_attribute`), so that every name a value is held under is one the walk knows. The walks of
                 widening rules version 8 have no part this statement makes unnecessary: a call through a name may
                 still be a call of outside code or of a lambda a variable holds, so it is checked and reported, and
                 used by nothing.

The binding of a check is `binding`, the sha256 of every indexed file's path and sha256, one `path<TAB>sha256` line
each in path order. A reader that uses a statement checks on every call that the disk still gives the same digest.
"""
from __future__ import annotations

from contextcloud import sourcetext
import ast
import hashlib
import json
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

FORMAT = 1
STATEMENTS = ("test_roots", "no_rebinding")
HOLDS, BROKEN, UNCHECKED = "holds", "broken", "unchecked"
# outside code that finds and runs tests without a name a text spells
TEST_RUNNERS = ("pytest", "_pytest", "unittest", "doctest", "nose", "nose2")
TEST_RUNNERS_NOT = ("unittest.mock",)
METADATA_FILES = ("pyproject.toml", "setup.cfg")
# the sections of those files that name code an installer or a tool loads (entry points, scripts, plugins)
ENTRY_SECTIONS = ("entry-points", "entry_points", "scripts", "plugins")
_WORD = re.compile(r"[A-Za-z_][\w.]*")
_DUNDER = re.compile(r"__\w+__")
_CLASS_FIRST = ("__new__", "__init_subclass__", "__class_getitem__")


def glob_regex(glob: str) -> "re.Pattern[str]":
    """A glob over relative paths with `/` separators: `**/` any directories (none included), `**` anything, `*` and
    `?` within one path part."""
    out, i = "", 0
    while i < len(glob):
        if glob.startswith("**/", i):
            out += "(?:.*/)?"
            i += 3
        elif glob.startswith("**", i):
            out += ".*"
            i += 2
        elif glob[i] == "*":
            out += "[^/]*"
            i += 1
        elif glob[i] == "?":
            out += "[^/]"
            i += 1
        else:
            out += re.escape(glob[i])
            i += 1
    return re.compile(out + r"\Z")


def matches(path: str, globs: Iterable[str]) -> bool:
    return any(glob_regex(g).match(path) for g in globs)


def binding(db) -> str:
    """The digest the statements of a check are bound to: every indexed file's path and sha256, the same digest a `no`
    of `reaches` rests on (`index_digest`, cli.py `_index_digest`)."""
    from contextcloud import cli
    return cli._index_digest(cli._rests_on(db))


def read(text: str) -> Tuple[Optional[int], List[Dict[str, Any]], str]:
    """(format, statements, problem) of a contract's text. A text that is not a contract gives no statements and a
    problem."""
    try:
        doc = json.loads(text)
    except ValueError:
        return None, [], "the contract is not JSON"
    if not isinstance(doc, dict) or not isinstance(doc.get("statements"), list):
        return None, [], "the contract is not an object with a list of statements"
    fmt = doc.get("format")
    items = [s for s in doc["statements"]]
    return (fmt if isinstance(fmt, int) and not isinstance(fmt, bool) else None), items, ""


def _result(name: str, state: str, witness: Optional[Dict[str, Any]] = None, reason: Optional[str] = None,
            uses: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    return {"statement": name, "state": state, "witness": witness, "reason": reason, "uses": uses or {}}


def _at(file: str, line: int, col: Optional[int], what: str) -> Dict[str, Any]:
    return {"file": file, "line": int(line or 0), "col": int(col or 0), "what": what}


def check(db, text: str, repo: Optional[str]) -> Dict[str, Any]:
    """Every statement of the contract `text`, checked on the index `db` against the files of `repo` (each must be the
    version the index holds). test_roots is checked first, and no_rebinding reads outside its roots when it holds."""
    from contextcloud import implicit
    fmt, items, problem = read(text)
    out = {"format": FORMAT, "binding": binding(db), "statements": []}
    if problem:
        out["problem"] = problem
        return out
    names = [i.get("statement") if isinstance(i, dict) else None for i in items]
    if fmt != FORMAT:
        reason = f"statement format {fmt} is not one this Context Cloud knows ({FORMAT})"
        out["statements"] = [_result(n if isinstance(n, str) else "", UNCHECKED, reason=reason) for n in names]
        return out
    sources = implicit.Sources(repo)
    files = {f: s for f, s in db.execute("SELECT file, sha256 FROM main.files WHERE tier = 'saved'")}
    order = sorted(range(len(items)), key=lambda i: (names[i] != "test_roots", i))
    results: Dict[int, Dict[str, Any]] = {}
    tests: Optional[Set[str]] = None
    for i in order:
        item, name = items[i], names[i]
        if not isinstance(name, str) or name not in STATEMENTS:
            results[i] = _result(name if isinstance(name, str) else "", UNCHECKED,
                                 reason="not a statement this Context Cloud knows")
            continue
        args = {k: v for k, v in item.items() if k != "statement"}
        if name == "test_roots":
            found = _test_roots(db, args, sources, files, repo)
            if found["state"] == HOLDS:
                tests = set(found["uses"]["test_files"])
        else:
            found = _no_rebinding(db, args, sources, files, set(files) - (tests or set()))
        results[i] = found
    out["statements"] = [results[i] for i in range(len(items))]
    return out


def _unread(sources, files: Dict[str, str], wanted: Iterable[str], repo: Optional[str]) -> Optional[str]:
    """The first file of `wanted` that is not on the disk as the version the index holds, or cannot be parsed."""
    for file in sorted(wanted):
        try:
            data = sourcetext.data(Path(repo or "", file)) if repo else None
        except OSError:
            data = None
        if data is None or hashlib.sha256(data).hexdigest() != files[file]:
            return f"{file} on the disk is not the version the index holds"
        if file.endswith(".py") and sources.tree(file) is None:
            return f"{file} cannot be parsed"
    return None


def _strings(tree: ast.AST) -> Iterable[Tuple[ast.AST, str]]:
    """Every string constant of the tree but docstrings, which code does not hand on."""
    docs = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body and \
                isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant):
            docs.add(id(node.body[0].value))
    for node in ast.walk(tree):
        if id(node) in docs:
            continue
        if isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
            value = node.value if isinstance(node.value, str) else node.value.decode("latin-1")
            yield node, value


def _named(text: str) -> Iterable[str]:
    """The dotted names a text may stand for when outside code imports or loads what it names: a text with no white
    space, read as a dotted name, a path (`/` or `\\` for dots, `.py` dropped) or an entry point (`module:attr`), each
    part between `:`, `,` and `;`. A text with white space is prose or a command line, which no import reads."""
    text = text.strip()
    if not text or any(c.isspace() for c in text):
        return
    for part in re.split(r"[:,;]", text):
        word = part.replace("/", ".").replace("\\", ".").strip(".")
        if word.endswith(".py"):
            word = word[:-3]
        if word and _WORD.fullmatch(word):
            yield word


def _absolute(node: ast.ImportFrom, module: str, package: bool) -> str:
    if not node.level:
        return node.module or ""
    parts = module.split(".") if module else []
    base = parts if package else parts[:-1]
    base = base[:len(base) - (node.level - 1)] if node.level > 1 else base
    return ".".join(base + ([node.module] if node.module else []))


def _test_roots(db, args: Dict[str, Any], sources, files: Dict[str, str], repo: Optional[str]) -> Dict[str, Any]:
    name = "test_roots"
    globs = args.get("globs")
    if set(args) != {"globs"} or not isinstance(globs, list) or not globs or \
            not all(isinstance(g, str) and g and not g.startswith("/") for g in globs):
        return _result(name, UNCHECKED, reason="test_roots takes exactly `globs`, a list of relative path globs")
    tests = {f for f in files if matches(f, globs)}
    production = set(files) - tests
    problem = _unread(sources, files, production, repo)
    if problem:
        return _result(name, UNCHECKED, reason=problem)
    module_of = {f: m for f, m in db.execute("SELECT file, module FROM main.files WHERE tier = 'saved'")}
    test_modules = {module_of[f] for f in tests if module_of.get(f)}
    prod_modules = {module_of[f] for f in production if module_of.get(f)}
    tops = {m.split(".")[0] for m in test_modules} - {m.split(".")[0] for m in prod_modules}
    lasts = {m.rsplit(".", 1)[-1] for m in test_modules}
    test_symbols = {s for s, f in db.execute("SELECT symbol, file FROM main.symbols WHERE tier = 'saved'")
                    if f in tests}

    def names_test(word: str) -> bool:
        return word in test_symbols or word.split(".")[0] in tops or \
            any(word == m or word.startswith(m + ".") for m in test_modules)

    witnesses: List[Dict[str, Any]] = []
    for file, line, col, target, target_module in db.execute(
            "SELECT file, line, col, target, target_module FROM main.edges WHERE tier = 'saved' AND kind = 'imports'"):
        if file in production and (target_module in test_modules or (target and names_test(target))):
            witnesses.append(_at(file, line, col, f"imports {target or target_module}"))
    for file in sorted(f for f in production if f.endswith(".py")):
        tree = sources.tree(file)
        module = module_of.get(file, "")
        package = module if file.endswith("__init__.py") else module.rpartition(".")[0]
        for node in ast.walk(tree):
            imported: List[str] = []
            if isinstance(node, ast.Import):
                imported = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = _absolute(node, module, file.endswith("__init__.py"))
                imported = [base] + [f"{base}.{a.name}" if base else a.name for a in node.names if a.name != "*"]
            for dotted in imported:
                runner = any(dotted == r or dotted.startswith(r + ".") for r in TEST_RUNNERS) and not \
                    any(dotted == r or dotted.startswith(r + ".") for r in TEST_RUNNERS_NOT)
                bare = "." not in dotted and dotted in lasts and dotted not in prod_modules
                if names_test(dotted) or runner or bare:
                    witnesses.append(_at(file, node.lineno, node.col_offset, f"imports {dotted}"))
        for node, text in _strings(tree):
            word = next((w for w in _named(text) if names_test(w) or (
                file.endswith("__init__.py") and "." not in w and f"{package}.{w}" in test_modules)), None)
            if word:
                witnesses.append(_at(file, node.lineno, node.col_offset, f"a text names {word}"))
    for meta in METADATA_FILES:
        path = Path(repo or "", meta)
        if repo and path.is_file():
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, ValueError):
                return _result(name, UNCHECKED, reason=f"{meta} cannot be read")
            section = ""
            for number, row in enumerate(text.splitlines(), 1):
                head = re.match(r"\s*\[([^\]]+)\]", row)
                if head:
                    section = head.group(1).strip().lower()
                    continue
                if not any(w in section for w in ENTRY_SECTIONS):
                    continue
                hit = next((w for part in re.split(r"[\s=\"',\[\]]+", row) for w in _named(part) if names_test(w)),
                           None)
                if hit:
                    witnesses.append(_at(meta, number, 0, f"an entry point names {hit}"))
    if witnesses:
        return _result(name, BROKEN, witness=min(witnesses, key=lambda w: (w["file"], w["line"], w["col"])))
    # A file under the roots may also be read as data (`open`, `pathlib`, `importlib.resources`, `pkgutil.get_data`,
    # `glob`, a computed path), and an edit to it would then change what production code does. So test_roots holds
    # only when no production code can read a file by any route: the reflection allowlist holds on every production
    # file (no reflection, no node kind without a rule, no outside code off the allowlist, which keeps out
    # `importlib`, `pkgutil`, `linecache`, `runpy` and every package outside the standard library), and no production
    # file names one of the listed outside names that reach the file system (`FILE_READERS`). Otherwise it is
    # unchecked: a read cannot be ruled out, which is not a witness that one happens.
    from contextcloud import implicit
    dynamic = implicit.dynamic_code(db, sources, production)
    if dynamic:
        return _result(name, UNCHECKED, reason=f"{dynamic[1]} holds {dynamic[2] or dynamic[0]}, so a read of a file "
                                               f"under the roots by production code cannot be ruled out")
    reads = []
    for file in sorted(f for f in production if f.endswith(".py")):
        found = _file_read(sources.tree(file), lambda dotted: dotted in module_of.values() or
                           dotted.split(".")[0] in {m.split(".")[0] for m in module_of.values() if m})
        if found:
            reads.append((file, found[0], found[1], found[2]))
    if reads:
        file, line, col, what = min(reads)
        return _result(name, UNCHECKED, reason=f"{file}:{line}:{col} names {what}, which may read a file under the "
                                               f"roots")
    return _result(name, HOLDS, uses={"globs": list(globs), "test_files": sorted(tests)})


# Outside names a production file may not name for test_roots to hold: each reaches the file system by a path, so it
# may read a file under the roots as data, or (`sys.path`) make an import find one. The rest of the reflection
# allowlist (contextcloud/walkrules.py OUTSIDE_MODULES, OUTSIDE_NAMES and the builtins) reaches no file by a path.
FILE_READERS = ("builtins.open", "io", "os", "posixpath", "ntpath", "pathlib", "glob", "shutil", "tempfile", "gzip",
                "bz2", "lzma", "zipfile", "tarfile", "sqlite3", "subprocess", "socket", "ssl", "select", "selectors",
                "logging.handlers", "logging.FileHandler", "logging.basicConfig", "logging.config", "sys.path",
                "fileinput", "linecache", "tokenize", "importlib", "pkgutil", "pkg_resources", "runpy", "codecs.open",
                "mmap", "dbm", "shelve", "pickle", "marshal", "configparser", "netrc", "mailbox", "plistlib",
                "wave", "aifc", "sunau", "imghdr", "sndhdr", "filecmp", "zipimport", "ctypes", "multiprocessing")


def _reads_files(dotted: str) -> bool:
    return any(dotted == m or dotted.startswith(m + ".") for m in FILE_READERS)


def _file_read(tree: ast.AST, is_project) -> Optional[Tuple[int, int, str]]:
    """(line, col, what) of the first name of the tree that reaches the file system by a path (`FILE_READERS`): an
    import of such a module or name, the builtin `open` read anywhere, or `sys.path`. None when there is none."""
    for node in ast.walk(tree):
        names: List[str] = []
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names if not is_project(a.name)]
        elif isinstance(node, ast.ImportFrom) and not node.level and not is_project(node.module or ""):
            names = [node.module or ""] + [f"{node.module}.{a.name}" for a in node.names if a.name != "*"]
            names = [n for n in names if n != "builtins" and n != "logging" and n != "sys"] + \
                [f"{node.module}.{a.name}" for a in node.names if node.module in ("builtins", "logging", "sys")]
        elif isinstance(node, ast.Name) and node.id == "open":
            names = ["builtins.open"]
        elif isinstance(node, ast.Attribute) and node.attr == "path" and isinstance(node.value, ast.Name) and \
                node.value.id == "sys":
            names = ["sys.path"]
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "logging" and \
                _reads_files(f"logging.{node.attr}"):
            names = [f"logging.{node.attr}"]
        for dotted in names:
            if _reads_files(dotted):
                return node.lineno, node.col_offset, dotted
    return None


def _first_params(tree: ast.AST) -> Tuple[Set[int], Set[int]]:
    """(id of each `self` Name node, id of each class first parameter Name node) of the tree's methods, for every load
    of those parameters within each method's own body. A method is a def directly in a class body; `self` is the first
    parameter of one that is not a static or class method, `__new__`, `__init_subclass__` or `__class_getitem__`."""
    selfs: Set[int] = set()
    classes: Set[int] = set()
    for cls in ast.walk(tree):
        if not isinstance(cls, ast.ClassDef):
            continue
        for fn in cls.body:
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) or not fn.args.args:
                continue
            first = fn.args.args[0].arg
            decorators = {d.id if isinstance(d, ast.Name) else d.attr if isinstance(d, ast.Attribute) else ""
                          for d in fn.decorator_list}
            if "staticmethod" in decorators:
                continue
            is_class = "classmethod" in decorators or fn.name in _CLASS_FIRST
            rebound = any(isinstance(n, ast.Name) and n.id == first and isinstance(n.ctx, (ast.Store, ast.Del))
                          for n in ast.walk(fn))
            for node in ast.walk(fn):
                if isinstance(node, ast.Name) and node.id == first and isinstance(node.ctx, ast.Load):
                    (classes if is_class or rebound else selfs).add(id(node))
    return selfs, classes


def _targets(node: ast.AST) -> Iterable[ast.AST]:
    """Every expression a statement or comprehension stores into or deletes, nested tuples and stars opened."""
    if isinstance(node, ast.Assign):
        roots = list(node.targets)
    elif isinstance(node, (ast.AugAssign, ast.AnnAssign, ast.For, ast.AsyncFor, ast.comprehension)):
        roots = [node.target]
    elif isinstance(node, ast.Delete):
        roots = list(node.targets)
    elif isinstance(node, (ast.With, ast.AsyncWith)):
        roots = [i.optional_vars for i in node.items if i.optional_vars is not None]
    else:
        roots = []
    while roots:
        t = roots.pop()
        if isinstance(t, (ast.Tuple, ast.List)):
            roots.extend(t.elts)
        elif isinstance(t, ast.Starred):
            roots.append(t.value)
        else:
            yield t


def _body_bindings(body: List[ast.stmt]) -> Dict[str, List[Tuple[str, ast.AST]]]:
    """Each name a module or class body binds, with how (`def`, `import`, `assign`) and where, through its compound
    statements but not into a def or class."""
    out: Dict[str, List[Tuple[str, ast.AST]]] = {}
    stack = list(body)
    while stack:
        node = stack.pop(0)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.setdefault(node.name, []).append(("def", node))
            continue
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for a in node.names:
                if a.name != "*":
                    out.setdefault(a.asname or a.name.split(".")[0], []).append(("import", node))
            continue
        for t in _targets(node):
            if isinstance(t, ast.Name):
                out.setdefault(t.id, []).append(("assign", node))
        if isinstance(node, ast.ExceptHandler) and node.name:
            out.setdefault(node.name, []).append(("assign", node))
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.stmt, ast.ExceptHandler, ast.match_case)):
                stack.append(child)
    return out


def _dotted(node: ast.AST) -> str:
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    parts.append(node.id if isinstance(node, ast.Name) else "?")
    return ".".join(reversed(parts))


def _no_rebinding(db, args: Dict[str, Any], sources, files: Dict[str, str], scope: Set[str]) -> Dict[str, Any]:
    from contextcloud import implicit
    name = "no_rebinding"
    if args:
        return _result(name, UNCHECKED, reason="no_rebinding takes no arguments")
    repo = sources.repo
    problem = _unread(sources, files, scope, repo)
    if problem:
        return _result(name, UNCHECKED, reason=problem)
    witnesses: List[Dict[str, Any]] = []
    dynamic = implicit.dynamic_code(db, sources, scope)
    if dynamic:
        reason, at, what = dynamic
        file, line, col = at.rsplit(":", 2)
        witnesses.append(_at(file, int(line), int(col), "reflection or code run from a string" if reason ==
                             "dynamic_code" else f"a node kind the walk has no rule for ({what})"))
    stored = {n.rsplit(".", 1)[-1] for (n,) in db.execute(
        "SELECT name FROM main.edges WHERE tier = 'saved' AND kind = 'writes_attribute' AND name IS NOT NULL")}
    for file in sorted(f for f in scope if f.endswith(".py")):
        tree = sources.tree(file)
        selfs, cls_params = _first_params(tree)
        module_names: Set[str] = set()      # every name the file binds to a module, class or def, at any level
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                module_names |= {a.asname or a.name.split(".")[0] for a in node.names if a.name != "*"}
            elif isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                module_names.add(node.name)

        def hit(node: ast.AST, what: str) -> None:
            witnesses.append(_at(file, getattr(node, "lineno", 0), getattr(node, "col_offset", 0), what))

        for body, where in [(tree.body, "module")] + [(c.body, "class") for c in ast.walk(tree)
                                                       if isinstance(c, ast.ClassDef)]:
            for bound, how in _body_bindings(body).items():
                kinds = [k for k, _ in how]
                if len(how) > 1 and ("def" in kinds or "import" in kinds):
                    hit(how[1][1], f"{bound} is bound more than once in a {where} body")
            if where == "class":
                for _bound, how in _body_bindings(body).items():
                    for kind, node in how:
                        if kind == "import":
                            hit(node, "an import in a class body")
        for node in ast.walk(tree):
            if isinstance(node, ast.Global):
                hit(node, "a global statement")
            elif isinstance(node, ast.NamedExpr):
                hit(node, "an assignment expression")
            elif isinstance(node, ast.Name) and node.id in ("setattr", "delattr"):
                hit(node, node.id)
            elif isinstance(node, ast.Attribute) and node.attr in ("__setattr__", "__delattr__", "setattr", "delattr"):
                hit(node, node.attr)
            for target in _targets(node):
                if not isinstance(target, ast.Attribute):
                    continue
                receiver = target.value
                root = receiver
                while isinstance(root, ast.Attribute):
                    root = root.value
                if _DUNDER.fullmatch(target.attr):
                    hit(target, f"a store into the special attribute {target.attr}")
                elif isinstance(receiver, ast.Name) and id(receiver) in selfs:
                    continue
                elif isinstance(root, ast.Name) and (root.id in module_names or id(root) in cls_params) and \
                        not (receiver is not root and id(root) in selfs):
                    hit(target, f"a store into {_dotted(receiver)}.{target.attr}, a module or class")
                elif isinstance(receiver, ast.Call) or (isinstance(receiver, ast.Attribute) and
                                                        receiver.attr == "__class__"):
                    hit(target, f"a store into an attribute {target.attr} of a computed object")
                elif target.attr not in stored:
                    hit(target, f"a store of {target.attr} the index does not record")
    if witnesses:
        return _result(name, BROKEN, witness=min(witnesses, key=lambda w: (w["file"], w["line"], w["col"])))
    return _result(name, HOLDS, uses={})


def apply(db, test_files: Iterable[str]) -> Set[str]:
    """Hide every row of every table of the index that belongs to a test file from the queries of this connection,
    by a temporary view of each table's name (SQLite reads the temporary schema first), and return the symbols the
    test files define. Idempotent on one connection."""
    tests = sorted(set(test_files))
    symbols = {s for s, f in db.execute("SELECT symbol, file FROM main.symbols") if f in set(tests)}
    if db.execute("SELECT 1 FROM sqlite_temp_master WHERE name = 'cc_contract_tests'").fetchone():
        return symbols
    db.execute("CREATE TEMP TABLE cc_contract_tests (file TEXT PRIMARY KEY)")
    db.executemany("INSERT INTO temp.cc_contract_tests VALUES (?)", [(f,) for f in tests])
    for (table,) in list(db.execute("SELECT name FROM main.sqlite_master WHERE type = 'table'")):
        columns = [r[1] for r in db.execute(f"PRAGMA main.table_info({table})")]
        if "file" in columns:
            db.execute(f"CREATE TEMP VIEW {table} AS SELECT * FROM main.{table} WHERE file NOT IN "
                       "(SELECT file FROM temp.cc_contract_tests)")
    return symbols
