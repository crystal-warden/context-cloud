"""What the Django rules that type an object by its framework role share: which class runs a method, and what the settings say.

`adminsite` (the default admin site) and `viewrequest` (the request a view receives) both end the same way: they know
the class an object is made from, and they need the class whose definition of a method an instance runs. Both read the
classes from source, never importing them: a workspace class from the index, a package class through `unwrap.Outside`.

Two more facts are shared. The row a rule writes for a call (`certain`, `likely`, in `unwrap.COLUMNS` order), so that the
two rules and `unwrap` agree on the columns. And the settings: `SESSION_ENGINE` and the other names a settings module gives a
literal are read with `getmodel._module_env`, the reader `urlconf` and the app registry use.
"""
from __future__ import annotations

import ast
import json
from typing import List, Optional, Set, Tuple

from contextcloud import sourcetext
from contextcloud import getmodel, unwrap, urlconf

# The notes the two rules write start with these, after `unwrap.UNWRAPPED`. `unwrap.apply` leaves a row with such a note to
# the rule that wrote it, and `witness` reads the note as the rule's own assumption.
ADMIN_SITE_NOTE = f"{unwrap.UNWRAPPED}: admin site"
VIEW_REQUEST_NOTE = f"{unwrap.UNWRAPPED}: view request"
OWNED_NOTES = (ADMIN_SITE_NOTE, VIEW_REQUEST_NOTE)
MAX_CANDIDATES = 4


def likely_row(candidates: List[str], note: str) -> tuple:
    """The values (`unwrap.COLUMNS` order) of a heuristic call that offers `candidates`."""
    return ("likely", (None, None, "heuristic", json.dumps(candidates[:MAX_CANDIDATES]), note, None, None, None, None))


def restored_row(raw_target: Optional[str], raw_module: Optional[str], raw_resolution: str) -> tuple:
    """What a row goes back to when its rule no longer applies. A call Jedi gave no answer for returns to what certification
    gave it. A call Jedi did answer was downgraded by a certification rule this pass cannot rerun, so it stays unknown with
    Jedi's answer as the candidate until the file is certified again."""
    if raw_target is None:
        return "restored", (None, raw_module, raw_resolution, "[]", None, None, None, None, None)
    return "restored", (None, raw_module, "unknown", json.dumps([raw_target]),
                        "restored: a rule that typed this call no longer applies; the file is recertified at its next change",
                        None, None, None, None)


# -- classes, read from source -------------------------------------------------------------------------------------------

def binding_of(context: unwrap._Context, cls: str, name: str) -> Optional[str]:
    """How the class `cls` binds `name` in its own body: `method` for one plain `def`, `other` for any other binding
    (a property, an assignment, a decorated def), None when the body does not bind it, `unread` when the class cannot be read."""
    if cls in context.classes:
        symbol = f"{cls}.{name}"
        rows = context.db.execute(f"SELECT symbol_kind FROM {context.sym_view} WHERE symbol = ?", (symbol,)).fetchall()
        if not rows:
            return None
        if len(rows) == 1 and rows[0][0] == "method" and not context.decorators().get(symbol):
            return "method"
        return "other"
    found = context.outside.class_def(cls)
    if found is None:
        return "unread"
    module, _name, node = found
    bound = context.outside.bindings(module, name, cls=node)
    if not bound:
        return None
    if len(bound) == 1 and bound[0][0] == "def" and isinstance(bound[0][1], (ast.FunctionDef, ast.AsyncFunctionDef)) \
            and not bound[0][1].decorator_list:
        return "method"
    return "other"


def chain(context: unwrap._Context, cls: str) -> Optional[List[str]]:
    """The classes an instance of exactly `cls` looks a name up in, in order: the method resolution order when the index
    reads it, else the single base chain. A base that is a builtin (`dict`) ends the chain with its name, so a method only
    that builtin has is never named. None when a base cannot be followed."""
    line = context.mro(cls)
    if line is not None:
        return line
    out, current, seen = [], cls, set()
    while current and current not in seen:
        seen.add(current)
        if current.startswith("builtins."):
            return out + [current]
        out.append(current)
        if current in context.classes:
            bases = [t for _l, _c, t in sorted(context.bases().get(current, [])) if t != "builtins.object"]
        else:
            found = context.outside.class_def(current)
            if found is None:
                return None
            names = context.outside.class_bases(found[0], found[2])
            if names is None:
                return None
            bases = [b for b in names if b != "builtins.object"]
        if len(bases) > 1 or (bases and bases[0] is None):
            return None
        current = bases[0] if bases else None
    return out


def definer(context: unwrap._Context, cls: str, name: str) -> Optional[str]:
    """The class whose plain method `name` an instance of exactly `cls` runs; None when `name` is bound some other way, only a
    builtin has it, or a class of the chain cannot be read."""
    line = chain(context, cls)
    if line is None:
        return None
    for owner in line:
        if owner.startswith("builtins."):
            return None
        state = binding_of(context, owner, name)
        if state == "method":
            return owner
        if state is not None:
            return None
    return None


def workspace_descendants(context: unwrap._Context, cls: str) -> Set[str]:
    """The workspace classes that have `cls` among their bases, directly or through each other."""
    children: dict = {}
    for child, parents in context.bases().items():
        for _line, _col, target in parents:
            if target:
                children.setdefault(target, []).append(child)
    found, pending = set(), [cls]
    while pending:
        for child in children.get(pending.pop(), ()):
            if child not in found:
                found.add(child)
                pending.append(child)
    return found


# -- settings --------------------------------------------------------------------------------------------------------------

def settings_modules(context: unwrap._Context) -> List[str]:
    """The workspace's settings modules: the ones `urlconf` names so that also assign INSTALLED_APPS, as the app registry
    requires. A module named for settings that does not (a test of the settings, a module that only star imports a base) is
    left out, and a mention of the name in its file makes `settings_literal` incomplete."""
    return sorted(m for m in context.modules if urlconf.is_settings_module(m) and module_mentions(context, m, "INSTALLED_APPS"))


def settings_literal(context: unwrap._Context, name: str) -> Tuple[List[Optional[str]], bool]:
    """(what each settings module gives `name`, whether that is the whole story). A module that does not set it gives None, so
    the caller reads the framework's default. The second part is False when a module sets it to anything but a string literal,
    or a file other than a settings module mentions the name (`override_settings(NAME=...)`, or a base that a star import reads
    and the reader could not follow). No settings module gives an empty list."""
    modules = settings_modules(context)
    if not modules:
        return [], False
    files = [row[0] for row in context.db.execute("SELECT file FROM files WHERE tier = 'saved'")]
    settings_files = {row[0] for row in context.db.execute(
        f"SELECT file FROM files WHERE tier = 'saved' AND module IN ({','.join('?' * len(modules))})", modules)}
    complete = _files_mentioning(context, files, name) <= settings_files
    values: List[Optional[str]] = []
    for module in modules:
        value = getmodel._module_env(context.outside, module).get(name)
        if isinstance(value, str):
            values.append(value)
        else:
            values.append(None)
            if value is not None or module_mentions(context, module, name):
                complete = False
    return values, complete


def module_mentions(context: unwrap._Context, module: str, name: str) -> bool:
    found = context.outside.tree(module)
    return found is not None and any(isinstance(node, ast.Name) and node.id == name for node in ast.walk(found[0]))


def _files_mentioning(context: unwrap._Context, files: List[str], word: str) -> Set[str]:
    from pathlib import Path
    root = context.meta.get("root")
    found = set()
    for file in files:
        try:
            if word in sourcetext.text(Path(root, file), "replace"):
                found.add(file)
        except (OSError, TypeError):
            found.add(file)         # a file that cannot be read may mention it
    return found
