"""The model that `Model.objects.get(...)` builds, as the calls it makes inside Django that no call names.

`QuerySet.get` evaluates the queryset (`len(clone)`, then `_fetch_all`), and `ModelIterable` builds each row through
`Model.from_db`, which calls `cls(*values)`. So the model's constructor runs for every row the query returns, and `get`
returns only when it did (no row and many rows raise). Django's code reaches the class through `klass_info["model"]`,
a value no call graph names, so the index has no edge from the caller to the constructor.

This module adds that edge, at `certain`, only where each step is proved:

- the call is the one `unwrap` made certain for `Model.objects.get` itself (rule 1: `Model` is proved to use the default
  Manager, or a workspace subclass of it that overrides neither `get_queryset` nor `get`), so the queryset is a plain
  `QuerySet` and `get` is Django's;
- the receiver is `Model.objects` with no call between, so the queryset yields instances of `Model` (a `values()`,
  `values_list()`, `dates()` or `iterator` chain would not, and is left alone);
- every class from `Model` up to `django.db.models.Model` is a workspace class that does not define `from_db` or
  `__new__`, is not written from outside, and does not name a metaclass, so `from_db` is Django's and `cls(...)` runs the
  class's `__init__`.

Any other `get` stays what it was: the walk reads the class as a value handed to outside code, at `unknown`."""
from __future__ import annotations

import ast
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from contextcloud import sourcetext
from contextcloud import unwrap

# What a class between the model and `django.db.models.Model` must not define: it would change how `from_db` builds.
BUILD_HOOKS = ("from_db", "__new__")


def _metaclass_free(tree, symbol: str, line: int) -> bool:
    """Whether the class statement of `symbol` at `line` names no metaclass (whose `__call__` may build otherwise)."""
    name = symbol.rsplit(".", 1)[-1]
    found = [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == name and n.lineno == line]
    return len(found) == 1 and not any(k.arg == "metaclass" or k.arg is None for k in found[0].keywords)


def edges(db, repo: Optional[str]) -> List[Tuple[str, List[str], str]]:
    """(caller, [the model, its constructor], `file:line:col` of the call) for each `Model.objects.get` proved to build
    its model. `repo` is the folder the indexed files are read from."""
    rows = db.execute(
        "SELECT file, line, col, subject, name FROM edges WHERE tier = 'saved' AND kind = 'calls' AND resolution = "
        "'semantic' AND target = ? AND note LIKE ? AND subject IS NOT NULL ORDER BY file, line, col",
        (f"{unwrap.QUERYSET}.get", f"{unwrap.UNWRAPPED}: %")).fetchall()
    if not rows or not repo:
        return []
    meta = dict(db.execute("SELECT key, value FROM meta"))
    context = unwrap._Context(db, "saved", meta.get("root"))
    trees: Dict[str, Optional[ast.Module]] = {}
    where = {s: (f, ln) for s, f, ln in db.execute(
        "SELECT symbol, file, line FROM symbols WHERE tier = 'saved' AND symbol_kind = 'class'")}
    proved: Dict[str, bool] = {}

    def builds(model: str) -> bool:
        line = context.mro(model)
        if line is None or unwrap.MODEL not in line:
            return False
        for cls in line[:line.index(unwrap.MODEL)]:
            if cls not in context.classes or cls not in where or context.is_written([cls], None) or \
                    any(context.symbol_exists(f"{cls}.{hook}") for hook in BUILD_HOOKS):
                return False
            file, at = where[cls]
            if file not in trees:
                try:
                    trees[file] = ast.parse(sourcetext.text(Path(repo, file)))
                except (OSError, SyntaxError, ValueError, RecursionError):
                    trees[file] = None
            if trees[file] is None or not _metaclass_free(trees[file], cls, at):
                return False
        return True

    out = []
    for file, line, col, subject, name in rows:
        chain = unwrap._chain(name or "")
        module = context.module_of.get(file)
        if chain is None or chain[1] or chain[2] != "get" or not module:
            continue
        placed = context.identity(module, subject, chain[0])
        if placed is None or placed[0] != "def" or placed[1] not in context.classes:
            continue
        model = placed[1]
        if model not in proved:
            proved[model] = builds(model)
        if proved[model]:
            out.append((subject, [model, f"{model}.__init__"], f"{file}:{line}:{col}"))
    return out
