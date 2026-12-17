"""What Django calls because a template library or a settings list names it, read from the source and never imported.

Django runs a template tag or filter when a template uses it, a context processor on each render with a request, and a
middleware class (then its `__call__` and hooks) on each request. No call statement in the application does any of that,
so the call graph shows the function with no callers. This pass runs after `urlconf` (`store.certify_full` and
`incremental.State.certify` call `apply`) and writes one row per registration into the `framework_entries` table, beside the
URLconf rows and replacing only its own kinds:

1. `template_tag` and `template_filter`: a module level function of a `templatetags` module, registered on a
   `template.Library()` instance by decorator (`@register.filter`, `@register.simple_tag`, `@register.simple_block_tag`,
   `@register.inclusion_tag(...)`, `@register.tag`, with or without a name) or by call (`register.filter("name", fn)`). The
   row's `pattern` is the name a template writes, `declared_by` the registering method. A tag or filter is `likely`, always:
   Django runs it only when a template that loads the library uses it, and templates are not read here.
2. `context_processor`: a dotted string in a `"context_processors"` list of a TEMPLATES entry of a settings module that names
   a function of the workspace.
3. `middleware`: a dotted string in a MIDDLEWARE list that names a workspace class or factory function. For a class,
   `middleware_method` rows name what Django then calls, each as `owner.method` of the first workspace class of the method
   resolution order that defines it, with the class the settings name in `pattern`: `__init__`, `__call__`, `process_view`,
   `process_exception` and `process_template_response`, and `process_request` and `process_response` only where Django's
   `MiddlewareMixin.__call__` is the one that runs (a class of the same names with no such base is never called that way).

A settings entry is `certain` only by the rule `urlconf` uses for a route being reached: every settings module that mentions
the setting (MIDDLEWARE, or `context_processors`) is read completely, as plain literals, and every one of them names the
entry. Otherwise it is `likely`: the text names it, but another settings module, a computed list or a statement this reader
does not follow may mean it is not the one in use. A TEMPLATES entry whose BACKEND is another engine's is left out. Three hooks
are `likely` whatever the settings say, because the request or the response decides whether Django calls them:
`process_exception` (the view raised), `process_template_response` (the response has a `render` method), and any hook
whose class was not named by a literal.

Only the saved tier is read. `registered_to` is what `calls` prints.
"""
from __future__ import annotations

import ast
import json
import sqlite3
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple

from contextcloud import settingsinherit, sourcetext, templaterenders, templatesettings, templateuses, unwrap, urlconf

# The meta key holding the template folders inside the workspace (a JSON list, relative to the root) the last pass searched, which
# `is_template_file` reads so a save of a template file there makes the pass run again. Written here, read by `indexer.sync_saved`
# and the language server proxy.
UNFOLLOWED_META = "settings_star_unfollowed"     # JSON list of {file, line, text, in_workspace}, each star import of settings left unfollowed
TEMPLATE_FOLDERS_META = "template_folders"

# The kinds of row this module writes and replaces.
KINDS = ("template_tag", "template_filter", "context_processor", "middleware", "middleware_method")

LIBRARY_CLASSES = frozenset(("django.template.Library", "django.template.library.Library"))
TAG_REGISTRARS = ("simple_tag", "simple_block_tag", "inclusion_tag", "tag")
FILTER_REGISTRARS = ("filter",)
# Of the registering methods, the two whose first positional argument is the name a template writes.
NAME_FIRST = ("filter", "tag")
# What Django calls on a middleware class by name, and whether the settings alone decide that it is called.
MIDDLEWARE_HOOKS = (("process_view", True), ("process_exception", False), ("process_template_response", False))
MIDDLEWARE_MIXIN = "django.utils.deprecation.MiddlewareMixin"
MIXIN_HOOKS = ("process_request", "process_response")

WHY_HOOK = {
    "__init__": "Django builds the middleware with get_response when it loads MIDDLEWARE",
    "__call__": "Django calls the middleware instance for each request that reaches it",
    "process_request": "MiddlewareMixin.__call__ calls it for each request that reaches the middleware",
    "process_response": "MiddlewareMixin.__call__ calls it for each request that reaches the middleware",
    "process_view": "Django calls it just before the view runs, when no earlier middleware answered first",
    "process_exception": "Django calls it only when the view raises",
    "process_template_response": "Django calls it only when the view returns a response that has a render method",
    "returned_function": "the factory the settings name returns it, and Django calls it for each request that reaches the middleware",
}

# The same moments in a few words, which `calls` prints at the end of the line.
WHEN_HOOK = {
    "__init__": "when MIDDLEWARE loads the class",
    "__call__": "on each request",
    "process_request": "on each request, through MiddlewareMixin",
    "process_response": "on each request, through MiddlewareMixin",
    "process_view": "before each view",
    "process_exception": "when the view raises",
    "process_template_response": "when the response has a render method",
    "returned_function": "on each request",
}


# -- reading a template library module ---------------------------------------------------------------------------------------

def _literal_text(node) -> Optional[str]:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _keyword(call: ast.Call, name: str):
    for keyword in call.keywords:
        if keyword.arg == name:
            return keyword.value
    return None


def _library_names(outside: unwrap.Outside, module: str, tree: ast.Module) -> Set[str]:
    """The module level names bound to a `template.Library()` instance."""
    names = set()
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign) and isinstance(stmt.value, ast.Call):
            if outside.dotted_name(module, stmt.value.func) in LIBRARY_CLASSES:
                names |= {target.id for target in stmt.targets if isinstance(target, ast.Name)}
    return names


def _registrar(expr, libraries: Set[str]) -> Optional[str]:
    """`method` of an expression `register.method` where register is a library instance."""
    if isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name) and expr.value.id in libraries \
            and expr.attr in TAG_REGISTRARS + FILTER_REGISTRARS:
        return expr.attr
    return None


def _registered_name(method: str, call: Optional[ast.Call], function_name: str, decorator: bool) -> Optional[str]:
    """The name a template writes for a function registered by `method`: the `name=` literal, the first positional literal of
    `filter` and `tag`, or the function's own name when no name is given. None when a name is given and is not a literal. In a
    direct call (`register.filter(fn)`) a first argument that is not a literal is the function, not a name."""
    if call is None:
        return function_name
    given = _keyword(call, "name")
    if given is None and method in NAME_FIRST and call.args and not isinstance(call.args[0], ast.Starred):
        first = call.args[0]
        if decorator or _literal_text(first) is not None:
            given = first
    return function_name if given is None else _literal_text(given)


def _inclusion_template(method: str, call: Optional[ast.Call]) -> Optional[str]:
    """The template name an `inclusion_tag` registration writes as a literal, which the tag renders each time it runs; None for
    any other registration or a name that is not a literal. It is kept on the row in memory only, for `templateuses`."""
    if method != "inclusion_tag" or call is None:
        return None
    given = _keyword(call, "filename")
    if given is None and call.args and not isinstance(call.args[0], ast.Starred):
        given = call.args[0]
    return _literal_text(given) if given is not None else None


def read_library(reader: urlconf.Reader, file: str, module: str, tree: ast.Module) -> List[dict]:
    """The registrations of one `templatetags` module, in source order."""
    outside = reader.outside
    libraries = _library_names(outside, module, tree)
    if not libraries:
        return []
    found: List[dict] = []

    def add(method: str, line: int, call: Optional[ast.Call], function: str, decorator: bool = False) -> None:
        kind = "template_filter" if method in FILTER_REGISTRARS else "template_tag"
        found.append({"file": file, "module": module, "line": line, "kind": kind, "declared_by": method, "target": function,
                      "pattern": _registered_name(method, call, function.rsplit(".", 1)[1], decorator), "may_run": [],
                      "reached": "likely", "renders": _inclusion_template(method, call)})

    for stmt in tree.body:
        if isinstance(stmt, ast.FunctionDef):
            for decorator in stmt.decorator_list:
                call = decorator if isinstance(decorator, ast.Call) else None
                method = _registrar(call.func if call else decorator, libraries)
                if method is not None:
                    add(method, decorator.lineno, call, f"{module}.{stmt.name}", decorator=True)
            continue
        calls = [stmt.value] if isinstance(stmt, (ast.Expr, ast.Assign)) and isinstance(stmt.value, ast.Call) else []
        for call in calls:
            _registration_call(reader, module, call, libraries, add)
    return found


def _registration_call(reader: urlconf.Reader, module: str, call: ast.Call, libraries: Set[str], add) -> None:
    """`register.filter("name", fn)`, `register.tag(fn)`, and the decorator applied by hand,
    `register.inclusion_tag("t.html")(fn)`."""
    if isinstance(call.func, ast.Call):                    # the registrar's own call, then applied to the function
        method = _registrar(call.func.func, libraries)
        applied = call.args[:1]
        options = call.func
    else:
        method = _registrar(call.func, libraries)
        options = call
        applied = [] if method is None else _function_arguments(method, call)
    if method is None or not applied:
        return
    function = reader.workspace_symbol(module, applied[0], ("function",))
    if function is not None:
        add(method, call.lineno, options, function)


def _function_arguments(method: str, call: ast.Call) -> List[ast.expr]:
    """The expression a direct registering call hands in as the function: `fn` of `register.simple_tag(fn)`, the second
    positional argument of `register.filter("name", fn)`, or the `filter_func` or `compile_function` keyword."""
    for word in ("filter_func", "compile_function", "func"):
        if _keyword(call, word) is not None:
            return [_keyword(call, word)]
    plain = [argument for argument in call.args if not isinstance(argument, ast.Starred)]
    if method in NAME_FIRST and plain and _literal_text(plain[0]) is not None:
        return plain[1:2]
    return plain[:1] if method not in ("inclusion_tag",) else []


# -- reading a settings list ---------------------------------------------------------------------------------------------------

Strings = List[Tuple[int, str]]


def _strings(expr, env: Dict[str, Strings]) -> Optional[Strings]:
    """The (line, text) of each string a literal list or tuple of strings holds, a name already read, or a `+` of those;
    None when the expression is anything else."""
    if isinstance(expr, (ast.List, ast.Tuple)):
        found: Strings = []
        for item in expr.elts:
            text = _literal_text(item)
            if text is None:
                return None
            found.append((item.lineno, text))
        return found
    if isinstance(expr, ast.Name):
        return list(env[expr.id]) if expr.id in env else None
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
        left, right = _strings(expr.left, env), _strings(expr.right, env)
        return None if left is None or right is None else left + right
    if isinstance(expr, ast.ListComp):
        return _comprehension(expr, env)
    return None


def _comprehension(expr: ast.ListComp, env: Dict[str, Strings]) -> Optional[Strings]:
    """The strings of `[element for name in values]`, when `values` is a list of literal strings (or a name or sum of them already
    read) and the element is built from the loop name and literal strings alone: the name, an f-string of it, or a `+` of those.
    One loop, no condition, no unpacking. A loop over anything that depends on the environment or a call is not read."""
    if len(expr.generators) != 1:
        return None
    loop = expr.generators[0]
    if loop.ifs or loop.is_async or not isinstance(loop.target, ast.Name):
        return None
    values = _strings(loop.iter, env)
    if values is None:
        return None
    found: Strings = []
    for _line, value in values:
        text = _built(expr.elt, loop.target.id, value)
        if text is None:
            return None
        found.append((expr.elt.lineno, text))
    return found


def _built(expr, loop_name: str, value: str) -> Optional[str]:
    """The string `expr` builds when the loop name is `value`; None when it uses anything else."""
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return expr.value
    if isinstance(expr, ast.Name) and expr.id == loop_name:
        return value
    if isinstance(expr, ast.JoinedStr):
        parts: List[str] = []
        for piece in expr.values:
            if isinstance(piece, ast.FormattedValue):
                if piece.conversion != -1 or piece.format_spec is not None or not isinstance(piece.value, ast.Name) \
                        or piece.value.id != loop_name:
                    return None
                parts.append(value)
            elif isinstance(piece, ast.Constant) and isinstance(piece.value, str):
                parts.append(piece.value)
            else:
                return None
        return "".join(parts)
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
        left, right = _built(expr.left, loop_name, value), _built(expr.right, loop_name, value)
        return None if left is None or right is None else left + right
    return None


def _mentions(node, name: str) -> bool:
    return any(isinstance(inner, ast.Name) and inner.id == name for inner in ast.walk(node))


def read_setting_list(tree: ast.Module, name: str) -> Tuple[Strings, bool, Strings]:
    """(the strings the top level statements leave in the list `name`, whether every statement that touches it was read, the
    strings an `if` may add). A statement that mentions `name` and is not a plain assignment, `+=`, `append`, `extend` or
    `insert` of literals makes the reading incomplete, and so does a star import after the list is bound, which may replace
    it. An `if` that only appends literals (`if DEBUG: MIDDLEWARE.append("debug_toolbar.middleware.DebugToolbarMiddleware")`)
    cannot take out what the list already holds, so the list stays complete and the strings it may add come back apart."""
    env: Dict[str, Strings] = {}
    clean = True
    bound = False
    maybe: Strings = []
    blocked = _changed_in_blocks(tree, name)
    merging = {merge.index for merge in settingsinherit.merges_in(tree.body)}
    for index, stmt in enumerate(tree.body):
        if isinstance(stmt, ast.ImportFrom) and any(alias.name == "*" for alias in stmt.names):
            if bound:
                clean = False
            continue
        if bound and index in merging:
            clean = False                   # a star import inside an `if` or `try`, or a merge at run time, may rebind the list
        if isinstance(stmt, ast.If) and _mentions(stmt, name):
            added = _optional_additions([stmt], name, env)
            if added is None:
                clean = False
            else:
                maybe += added
            continue
        target, value, previous = None, None, env.get(name)
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
            target, value = stmt.targets[0].id, _strings(stmt.value, env)
            if value is None:
                env.pop(target, None)
            else:
                env[target] = value
        elif isinstance(stmt, ast.AugAssign) and isinstance(stmt.op, ast.Add) and isinstance(stmt.target, ast.Name):
            target, added = stmt.target.id, _strings(stmt.value, env)
            value = None if added is None or target not in env else env[target] + added
            if value is None:
                env.pop(target, None)
            else:
                env[target] = value
        elif isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call) and isinstance(stmt.value.func, ast.Attribute) \
                and isinstance(stmt.value.func.value, ast.Name) and stmt.value.func.attr in ("append", "extend", "insert"):
            call = stmt.value
            target, method = call.func.value.id, call.func.attr
            value = _grown(env.get(target), method, call, env)
            if value is None:
                env.pop(target, None)
            else:
                env[target] = value
        if target in blocked:
            env.pop(target, None)           # a helper list a block may change is not what its plain assignment says
        if target == name:
            bound = bound or value is not None
            if value is None and previous is not None:
                env[name] = previous          # still the best reading of the list, and the reading is marked incomplete
        if value is None and _mentions(stmt, name):
            clean = False
    return env.get(name, []), clean and name in env, maybe


def _changed_in_blocks(tree: ast.Module, name: str) -> Set[str]:
    """The names, other than `name`, that a top level `if`, loop, `try` or `with` assigns or grows (`.append`, `.extend`,
    `.insert` and `+=` included), so a plain assignment of one of them is not the value a later statement reads."""
    found: Set[str] = set()
    for stmt in tree.body:
        if not isinstance(stmt, (ast.If, ast.For, ast.While, ast.Try, ast.With)):
            continue
        for node in ast.walk(stmt):
            if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
                found.add(node.id)
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
                found.add(node.func.value.id)
    found.discard(name)
    return found


def _optional_additions(body: List[ast.stmt], name: str, env: Dict[str, Strings]) -> Optional[Strings]:
    """The strings the statements of an `if` may add to the list `name`, when each statement that mentions it is an append,
    an extend, an insert or a `+=` of literals or a nested `if` of those; None when one is anything else."""
    added: Strings = []
    for stmt in body:
        if isinstance(stmt, ast.If):
            if _mentions(stmt.test, name):
                return None
            inner = _optional_additions(stmt.body + stmt.orelse, name, env)
            if inner is None:
                return None
            added += inner
        elif isinstance(stmt, ast.AugAssign) and isinstance(stmt.op, ast.Add) and isinstance(stmt.target, ast.Name) \
                and stmt.target.id == name:
            more = _strings(stmt.value, env)
            if more is None:
                return None
            added += more
        elif isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call) and isinstance(stmt.value.func, ast.Attribute) \
                and isinstance(stmt.value.func.value, ast.Name) and stmt.value.func.value.id == name \
                and stmt.value.func.attr in ("append", "extend", "insert"):
            more = _grown([], stmt.value.func.attr, stmt.value, env)
            if more is None:
                return None
            added += more
        elif _mentions(stmt, name):
            return None
    return added


def _grown(current: Optional[Strings], method: str, call: ast.Call, env: Optional[Dict[str, Strings]] = None) -> Optional[Strings]:
    """`current` after `.append(text)`, `.extend([...])` or `.insert(position, text)` with literals; None when it is not that."""
    if current is None or call.keywords or len(call.args) != (2 if method == "insert" else 1):
        return None
    payload = call.args[-1]
    if method == "extend":
        added = _strings(payload, env or {})
    else:
        text = _literal_text(payload)
        added = None if text is None else [(payload.lineno, text)]
    if added is None:
        return None
    place = len(current)
    if method == "insert":
        position = call.args[0]
        if not (isinstance(position, ast.Constant) and isinstance(position.value, int)):
            return None
        place = position.value if position.value >= 0 else max(0, len(current) + position.value)
    return current[:place] + added + current[place:]


# -- context processors ---------------------------------------------------------------------------------------------------------

def read_context_processors(tree: ast.Module) -> Tuple[Strings, bool, Strings]:
    """(the strings of each `"context_processors"` list of a TEMPLATES entry with Django's backend, whether every mention of
    the key was read). The list is a literal in the entry's OPTIONS, or a name the module bound to literals before it; a
    `TEMPLATES[...]["OPTIONS"]["context_processors"]` statement that appends or `+=` literals is read too. An entry whose
    BACKEND is a literal naming another engine is left out. An entry with no literal BACKEND makes the reading incomplete,
    because the backend decides whether the list means anything."""
    env: Dict[str, Strings] = {}
    for stmt in tree.body:                          # names for lists written apart from the entry
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
            value = _strings(stmt.value, env)
            if value is not None:
                env[stmt.targets[0].id] = value
    found: Strings = []
    handled = 0
    clean = True
    parents = {id(child): node for node in ast.walk(tree) if isinstance(node, ast.Dict) for child in node.values}
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if _literal_text(key) != "context_processors":
                    continue
                handled += 1
                strings = _strings(value, env)
                outer = parents.get(id(node))
                backend = None
                if outer is not None:
                    backend = next((_literal_text(entry_value) for entry_key, entry_value in zip(outer.keys, outer.values)
                                    if _literal_text(entry_key) == "BACKEND"), None)
                if backend is not None and not backend.endswith("DjangoTemplates"):
                    continue                    # another engine's option, which Django's render never reads
                if strings is None or backend is None:
                    clean = False
                else:
                    found += strings
        elif isinstance(node, (ast.AugAssign, ast.Expr)) and _subscripts_key(node):
            statement_value = node.value
            added = None
            if isinstance(node, ast.AugAssign) and isinstance(node.op, ast.Add):
                added = _strings(statement_value, env)
            elif isinstance(node, ast.Expr) and isinstance(statement_value, ast.Call) \
                    and isinstance(statement_value.func, ast.Attribute) and statement_value.func.attr in ("append", "extend") \
                    and len(statement_value.args) == 1:
                argument = statement_value.args[0]
                text = _literal_text(argument)
                added = [(argument.lineno, text)] if statement_value.func.attr == "append" and text is not None else (
                    _strings(argument, env) if statement_value.func.attr == "extend" else None)
            handled += _subscripts_key(node)
            if added is None:
                clean = False
            else:
                found += added
    mentions = sum(1 for node in ast.walk(tree) if _literal_text(node) == "context_processors")
    last = max((index for index, stmt in enumerate(tree.body) if _names_text(stmt, "context_processors")), default=-1)
    unchanged = not settingsinherit.merges_after(tree.body, last)        # a star import or a run time merge after the list may rebind TEMPLATES
    return found, clean and unchanged and mentions == handled and mentions > 0, []


def _subscripts_key(node) -> int:
    """How many times the target of an `+=` or the receiver of a method call subscripts `"context_processors"`."""
    holder = node.target if isinstance(node, ast.AugAssign) else (
        node.value.func.value if isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Attribute) else None)
    count = 0
    while isinstance(holder, ast.Subscript):
        if _literal_text(holder.slice) == "context_processors":
            count += 1
        holder = holder.value
    return count


# -- the pass --------------------------------------------------------------------------------------------------------------------

def _resolve_string(reader: urlconf.Reader, dotted: str, kinds: Tuple[str, ...]) -> Optional[str]:
    """The workspace symbol of one of `kinds` that the string `dotted` imports, through a re-export; None otherwise."""
    if not urlconf._DOTTED.match(dotted):
        return None
    if reader.kind_of(dotted) in kinds:
        return dotted
    home, rest = reader.outside.split(dotted)
    if home is None or len(rest) != 1:
        return None
    found = reader.outside.canonical(home, rest[0])
    if found is None:
        return None
    symbol = f"{found[0]}.{found[1]}"
    return symbol if reader.kind_of(symbol) in kinds else None


def _agreed(readings: Dict[str, Tuple[Strings, bool, Strings]]) -> Tuple[Set[str], bool]:
    """(the strings every settings module names without a condition, whether every module's reading was complete)."""
    if not readings:
        return set(), False
    sets = [{text for _line, text in strings} for strings, _clean, _maybe in readings.values()]
    return set.intersection(*sets), all(clean for _strings, clean, _maybe in readings.values())


def _flagged(strings: Strings, maybe: Strings) -> List[Tuple[int, str, bool]]:
    """(line, text, whether an `if` adds it) for what a settings module names, the unconditional strings first."""
    return [(line, text, False) for line, text in strings] + [(line, text, True) for line, text in maybe]


def _middleware_rows(reader: urlconf.Reader, base: dict, cls: str, certainty: str) -> List[dict]:
    """The `middleware_method` rows of a middleware class: what Django calls on it, each by its first workspace definer."""
    line = reader.context.mro(cls) or [cls]
    rows = []

    def workspace_owner(method: str) -> Optional[str]:
        for owner in line:
            if reader._defines(owner, method):
                return owner if owner in reader.context.classes else None
        return None

    def add(method: str, owner: str, how: str) -> None:
        rows.append({**base, "kind": "middleware_method", "declared_by": method, "target": f"{owner}.{method}",
                     "pattern": cls, "reached": how})

    for method in ("__init__", "__call__"):
        owner = workspace_owner(method)
        if owner is not None:
            add(method, owner, certainty)
    for method, settled in MIDDLEWARE_HOOKS:
        owner = workspace_owner(method)
        if owner is not None:
            add(method, owner, certainty if settled else "likely")
    # MiddlewareMixin.__call__ is the code that calls the two legacy hooks, so they run only when it is the `__call__` in use.
    caller = next((owner for owner in line if reader._defines(owner, "__call__")), None)
    if caller == MIDDLEWARE_MIXIN:
        for method in MIXIN_HOOKS:
            owner = workspace_owner(method)
            if owner is not None:
                add(method, owner, certainty)
    return rows


def apply(db: sqlite3.Connection, tier: str, proofs: Optional[dict] = None) -> Dict[str, int]:
    """Rewrite the rows of this module's kinds for `tier`; the counts by kind. Only the saved tier holds any. A dict passed as
    `proofs` is filled with what made each tag or filter certain, `{(function, name): [(view, template name, file:line of the
    use)]}`, which no command reads and a check against a trace can."""
    if tier != "saved":
        return {}
    urlconf.allow_kinds(db)
    meta = dict(db.execute("SELECT key, value FROM meta"))
    root = meta.get("root")
    rows: List[dict] = []
    folders: List[str] = []
    unfollowed: List[dict] = []
    if root:
        library_files: Dict[str, str] = {}
        settings_files: Dict[str, str] = {}
        module_files: Dict[str, str] = {}
        for file, module in db.execute("SELECT file, module FROM files WHERE tier = 'saved'"):
            module_files[module] = file
            library = ".templatetags." in f".{module}." and not module.endswith(".templatetags")
            settings = urlconf.is_settings_module(module)
            if library or settings:
                (library_files if library else settings_files)[module] = file
        texts = {}
        for module, file in {**library_files, **settings_files}.items():
            try:
                texts[module] = sourcetext.text(Path(root, file), "replace")
            except OSError:
                continue
        context = unwrap._Context(db, tier, root)
        reader = urlconf.Reader(context)
        flattener = settingsinherit.Flattener(context)
        flat: Dict[str, settingsinherit.Flattened] = {}
        apps: Set[str] = set()
        middleware: Dict[str, Tuple[Strings, bool, Strings]] = {}
        processors: Dict[str, Tuple[Strings, bool, Strings]] = {}
        installed: Dict[str, Tuple[Strings, bool, Strings]] = {}
        engines: Dict[str, templatesettings.Engine] = {}
        template_modules: List[str] = []
        for module, file in sorted(settings_files.items()):
            if module not in texts or context.outside.tree(module) is None:
                continue
            # The module as Django runs it: the settings it star imports from the workspace come first, in place (settingsinherit).
            flat[module] = flattener.flattened(module)
            tree = flat[module].tree
            if _mentions(tree, "INSTALLED_APPS"):
                apps |= {name for _line, name in urlconf.installed_app_strings(tree)}
                installed[module] = read_setting_list(tree, "INSTALLED_APPS")
            if _mentions(tree, "MIDDLEWARE"):
                middleware[module] = read_setting_list(tree, "MIDDLEWARE")
            if _names_text(tree, "context_processors"):
                processors[module] = read_context_processors(tree)
            # A module that only inherits TEMPLATES from a settings module shares that module's engine, which is counted there.
            if _mentions(tree, "TEMPLATES") and any(
                    writer == module or writer not in settings_files for writer in flat[module].writers("TEMPLATES")):
                template_modules.append(module)
                engine = templatesettings.read_engine(tree, file, root, [root, *context.sites])
                if engine is not None:
                    engines[module] = engine
        # The template libraries an engine names apart from any app are libraries too, read wherever they are.
        engine = next(iter(engines.values())) if len(template_modules) == 1 and len(engines) == 1 else None
        explicit = set()
        if engine is not None:
            explicit = {module for module in [*engine.libraries.values(), *engine.builtins] if module in module_files}
            for module in sorted(explicit):
                library_files.setdefault(module, module_files[module])
                if module not in texts:
                    try:
                        texts[module] = sourcetext.text(Path(root, module_files[module]), "replace")
                    except OSError:
                        explicit = explicit - {module}
        library = _library_rows(reader, library_files, texts, apps, explicit)
        rows += library
        for module in sorted(flat):
            for found in flattener.unfollowed(flat[module]):
                if found not in unfollowed:
                    unfollowed.append(found)
        places = _Places(flat, module_files)
        rows += _processor_rows(reader, places, processors)
        rows += _middleware_entry_rows(reader, places, middleware)
        rows = _without_repeats(rows)
        proved, folders = _read_templates(db, context, library, engine, installed, apps, root)
        if proofs is not None:
            proofs.update(proved)
    counts: Dict[str, int] = {}
    with db:
        db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (TEMPLATE_FOLDERS_META, json.dumps(folders)))
        db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (UNFOLLOWED_META, json.dumps(unfollowed)))
        db.execute("DELETE FROM framework_entries WHERE tier = ? AND kind IN (%s)" % ",".join("?" * len(KINDS)), (tier, *KINDS))
        db.executemany(urlconf.INSERT, [
            (row["file"], tier, row["line"], row["kind"], row["module"], row["declared_by"], row["pattern"], None, row["target"],
             json.dumps(row["may_run"]), row["reached"]) for row in rows])
    for row in rows:
        counts[row["kind"]] = counts.get(row["kind"], 0) + 1
    return counts


def _read_templates(db: sqlite3.Connection, context: unwrap._Context, library: List[dict],
                    engine: Optional[templatesettings.Engine], installed: Dict[str, Tuple[Strings, bool, Strings]],
                    apps: Set[str], root: str) -> Tuple[Dict[Tuple[str, Optional[str]], list], List[str]]:
    """Read the template files and set `may_run` and `reached` on the tag and filter rows, as `templateuses` says; the proofs
    of the certain ones, by (function, name), and the template folders inside the workspace, relative to it."""
    tags = [row for row in library if row["kind"] in ("template_tag", "template_filter")]
    if not tags:
        return {}, []
    usage = None
    folders: List[str] = []
    routed: Dict[str, List[str]] = {}
    tags_by_id = {id(row): row for row in tags}
    if engine is not None:
        ordered: List[str] = []
        for strings, _clean, maybe in installed.values():
            for _line, name in [*strings, *maybe]:
                if name not in ordered:
                    ordered.append(name)
        apps_read = bool(installed) and all(clean for _strings, clean, _maybe in installed.values())
        templates = templatesettings.build(engine, ordered, apps_read, [root, *context.sites], root)
        usage = templateuses.Usage(tags, templates, context.outside, ordered, apps_read, root)
        folders = templates.workspace_folders()
        certain = [{"kind": kind, "target": target, "module": module, "may_run": json.loads(may_run)}
                   for kind, target, module, may_run in db.execute(
                       "SELECT kind, target, module, may_run FROM framework_entries WHERE tier = 'saved' AND reached = 'certain'"
                       " AND kind IN ('route_function', 'route_class')")]
        routed = templaterenders.read(context, certain)
    proved = {(tags_by_id[key]["target"], tags_by_id[key]["pattern"]): proof
              for key, proof in templateuses.annotate(tags, usage, routed).items()}
    return proved, folders


def _library_rows(reader: urlconf.Reader, files: Dict[str, str], texts: Dict[str, str], apps: Set[str],
                  explicit: Set[str]) -> List[dict]:
    """The registrations of every `templatetags` module whose app INSTALLED_APPS names, and of each module `explicit` names (an
    engine's `libraries` or `builtins`, which need no app). When no settings module names any app the text gives no answer, so
    every module is read; when some do, a module of an app none names is left out, since Django loads a library only from an
    installed app."""
    rows: List[dict] = []
    for module, file in sorted(files.items()):
        text, found = texts.get(module), reader.outside.tree(module)
        if text is None or found is None or "Library" not in text:
            continue
        app = module.split(".templatetags.")[0]
        if module not in explicit and apps and not any(entry == app or entry.startswith(app + ".") for entry in apps):
            continue
        rows += read_library(reader, file, module, found[0])
    return rows


class _Places:
    """Where a string of a settings reading is written: the file, module and line, which for a string a module inherits by a star
    import are those of the module that wrote it."""

    def __init__(self, flat: Dict[str, settingsinherit.Flattened], files: Dict[str, str]) -> None:
        self.flat, self.files = flat, files

    def of(self, module: str, line: int) -> Tuple[str, str, int]:
        written_in, written_at = self.flat[module].locate(line)
        return self.files[written_in], written_in, written_at


def _names_text(tree: ast.Module, text: str) -> bool:
    return any(_literal_text(node) == text for node in ast.walk(tree))


def _without_repeats(rows: List[dict]) -> List[dict]:
    """The rows with those written twice kept once. Two settings modules that star import the same base each read its strings, and
    the row is the base's own, so it is certain only when both readings made it certain."""
    kept: Dict[tuple, dict] = {}
    for row in rows:
        key = (row["file"], row["line"], row["kind"], row["declared_by"], row["pattern"], row["target"], json.dumps(row["may_run"]))
        if key not in kept:
            kept[key] = row
        elif row["reached"] != "certain":
            kept[key] = {**kept[key], "reached": row["reached"]}
    return list(kept.values())


def _processor_rows(reader: urlconf.Reader, places: _Places, readings: Dict[str, Tuple[Strings, bool, Strings]]) -> List[dict]:
    agreed, clean = _agreed(readings)
    rows: List[dict] = []
    for module, (strings, _clean, maybe) in sorted(readings.items()):
        for line, text, conditional in _flagged(strings, maybe):
            function = _resolve_string(reader, text, ("function",))
            if function is not None:
                file, written_in, written_at = places.of(module, line)
                rows.append({"file": file, "module": written_in, "line": written_at, "kind": "context_processor",
                             "declared_by": "context_processors", "pattern": None, "target": function, "may_run": [],
                             "reached": "certain" if clean and text in agreed and not conditional else "likely"})
    return rows


def _middleware_entry_rows(reader: urlconf.Reader, places: _Places,
                           readings: Dict[str, Tuple[Strings, bool, Strings]]) -> List[dict]:
    agreed, clean = _agreed(readings)
    rows: List[dict] = []
    for module, (strings, _clean, maybe) in sorted(readings.items()):
        for line, text, conditional in _flagged(strings, maybe):
            target = _resolve_string(reader, text, ("class", "function"))
            if target is None:
                continue
            certainty = "certain" if clean and text in agreed and not conditional else "likely"
            file, written_in, written_at = places.of(module, line)
            base = {"file": file, "module": written_in, "line": written_at, "pattern": None, "may_run": []}
            rows.append({**base, "kind": "middleware", "declared_by": "MIDDLEWARE", "target": target,
                         "reached": certainty})
            if target in reader.context.classes:
                rows += _middleware_rows(reader, {**base, "declared_by": "MIDDLEWARE"}, target, certainty)
            elif reader.kind_of(target) == "function":
                rows += _factory_rows(reader, {**base, "declared_by": "MIDDLEWARE"}, target, certainty)
    return rows


def _factory_rows(reader: urlconf.Reader, base: dict, factory: str, certainty: str) -> List[dict]:
    """The `middleware_method` rows of a function middleware factory: each function the factory defines and returns, which is the
    function Django calls for each request. The factory's own certainty carries over only when the factory has one `return`
    and it returns a function defined in its body; any other `return` (the get_response itself, a call) may hand Django
    something else, so the rows are `likely`."""
    module, _, name = factory.rpartition(".")
    tree = reader.outside.tree(module) if module in reader.context.modules else None
    node = next((stmt for stmt in tree[0].body if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and stmt.name == name),
                None) if tree else None
    if node is None:
        return []
    defined = {stmt.name for stmt in node.body if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef))}
    returns: List[ast.Return] = []
    pending: List[ast.AST] = list(node.body)
    while pending:
        inner = pending.pop()
        if isinstance(inner, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        if isinstance(inner, ast.Return):
            returns.append(inner)
        pending.extend(ast.iter_child_nodes(inner))
    returned = sorted({r.value.id for r in returns if isinstance(r.value, ast.Name) and r.value.id in defined})
    only = len(returns) == 1 and len(returned) == 1
    return [{**base, "kind": "middleware_method", "declared_by": "returned_function", "target": f"{factory}.{function}",
             "pattern": factory, "reached": certainty if only else "likely"}
            for function in returned if reader.kind_of(f"{factory}.{function}") == "function"]


# -- a template file saved ----------------------------------------------------------------------------------------------------------

def is_template_file(db: sqlite3.Connection, file: str) -> bool:
    """Whether `file` (relative to the workspace) is a template file under a folder the last pass searched. A save of one changes
    what the pass reads without changing any Python, so it is not indexed but makes the saved tier certify again."""
    if not file.endswith(templatesettings.TEMPLATE_SUFFIXES) or file.startswith("/") or ".." in file.split("/"):
        return False
    row = db.execute("SELECT value FROM meta WHERE key = ?", (TEMPLATE_FOLDERS_META,)).fetchone()
    try:
        folders = json.loads(row[0]) if row else []
    except ValueError:
        return False
    return any(folder == "." or file.startswith(folder.rstrip("/") + "/") for folder in folders)


# -- what the commands read --------------------------------------------------------------------------------------------------------

def _changed(root: Optional[str], row: dict) -> bool:
    """Whether a template file a certain row was proved from is now different, gone, or a file has appeared at a place the
    search looked and found none. A file that cannot be read counts as changed."""
    if not row["may_run"] or row["reached"] != "certain" or not root:
        return False
    for place, expected in (row["may_run"].get("depends") or {}).items():
        if templateuses.digest(Path(root, place)) != expected:
            return True
    return not row["may_run"].get("depends")


def registered_to(db: sqlite3.Connection, function: str) -> List[dict]:
    """The registrations by which Django runs `function` (a function, a method or a class): where each is written, `module`
    (the settings or template library module), `declared_by`, `via` (`tag`, `filter`, `context_processor`, `middleware` or
    `middleware_method`), `name` (what a template writes for a tag or filter, otherwise null), `class` (the middleware class
    or factory a method runs through, otherwise null), `used_in` (for a tag or filter, the templates that use it as `file` and
    `line`, otherwise empty), `certainty`, `when` Django calls it in a few words and `why` it is that."""
    found = []
    root = dict(db.execute("SELECT key, value FROM meta")).get("root")
    note = _unfollowed_note(db)
    for row in urlconf._rows(db, "kind IN (%s) AND target = ?" % ",".join("?" * len(KINDS)), (*KINDS, function)):
        if row["kind"] in ("template_tag", "template_filter") and _changed(root, row):
            row = {**row, "reached": "likely", "stale": True}
        via = {"template_tag": "tag", "template_filter": "filter"}.get(row["kind"], row["kind"])
        found.append({"file": row["file"], "line": row["line"], "module": row["module"], "declared_by": row["declared_by"],
                      "via": via, "name": row["pattern"] if via in ("tag", "filter") else None,
                      "class": row["pattern"] if via == "middleware_method" else None,
                      "used_in": _used_in(row) if via in ("tag", "filter") else [], "certainty": row["reached"],
                      "when": _when(row, via), "why": _why(row, via) + (
                          f", and {note}" if note and row["reached"] != "certain" else "")})
    return found


def _used_in(row: dict) -> List[dict]:
    found = []
    for place in (row["may_run"] or {}).get("used_in") or ():
        file, _, line = place.rpartition(":")
        found.append({"file": file, "line": int(line)})
    return found


def _when(row: dict, via: str) -> str:
    if via in ("tag", "filter"):
        return "when a template that loads the library uses it"
    if via == "context_processor":
        return "on each render with a request"
    return WHEN_HOOK[row["declared_by"]] if via == "middleware_method" else "when MIDDLEWARE loads it"


def _unfollowed_note(db: sqlite3.Connection) -> str:
    """The sentence part that names each star import of settings the reader did not follow, or an empty string."""
    row = db.execute("SELECT value FROM meta WHERE key = ?", (UNFOLLOWED_META,)).fetchone()
    parts = [f"`{found['text']}` at {found['file']}:{found['line']}, which " + (
        "binds names when the settings run" if found.get("run_time") else
        "is not followed" if found["in_workspace"] else "is not in the repository") for found in json.loads(row[0] if row else "[]")]
    return ("settings may be changed by " + " and by ".join(parts)) if parts else ""


def _why(row: dict, via: str) -> str:
    if via in ("tag", "filter"):
        if row["may_run"] is None:
            return f"Django calls it when a template that loads this library uses the {via}, and the settings do not say where templates are"
        if row["reached"] == "certain":
            return (f"a template that a certain route's view renders by a literal name loads this library and uses the {via} on "
                    "every render, and the name means only this function")
        if row.get("stale"):
            return f"a template this {via} was proved from has changed since it was read, so it is no longer shown to run"
        if not row["may_run"]["used_in"]:
            return f"no template was found using this {via}, so Django may never call it"
        return (f"templates use this {via}, but no certain route is proved to render one that runs it on every render, with the "
                "library and the name settled by the text")
    if row["reached"] == "certain":
        scope = {"context_processor": "TEMPLATES names it in every settings module that sets context_processors, and Django "
                                      "calls it on each render with a request",
                 "middleware": "MIDDLEWARE names it in every settings module that sets MIDDLEWARE, and Django builds it when it "
                               "loads them"}.get(via)
        owner = "factory" if row["declared_by"] == "returned_function" else "class"
        return scope or f"MIDDLEWARE names its {owner} in every settings module that sets it, and {WHY_HOOK[row['declared_by']]}"
    if via == "middleware_method" and row["declared_by"] in ("process_exception", "process_template_response"):
        return WHY_HOOK[row["declared_by"]]
    return "the settings text names it, but the settings modules do not provably agree or are not plain literals, so it may not be the one in use"
