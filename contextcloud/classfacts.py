"""What a file says about how its classes are made, for the rules that ask which method a call runs (overrides.py).

The class statements of a file are read by Jedi and by `class_base` flows (indexer.py). Four other things decide which
class an object is and which methods it runs, and none of them is a class statement:

* `dynamic_class`: a class made with `type(name, bases, namespace)` or `types.new_class(name, bases)`. One row per base
  as written (`base:` and a dotted name, or `?` for anything else, which includes a base list that is not a literal tuple
  or list) and one per name its namespace binds (`key:` and the name, or `?` when they are not all literal). Its `name` is
  the scope the call is in, so the bases are read as that scope binds names.
* `class_meta`: a class with `metaclass=` (a dotted name, or `?`), `**kwargs` among its keywords, or a decorator that
  adds a metaclass. A metaclass may rewrite the namespace and call the methods with an object that is not an instance.
* `model_field`: a name a class body binds to a call (`state = models.CharField(choices=...)`), as the JSON list
  [name, callee, choices, related_name, target]. Django writes attributes over a model's methods when it reads a field
  (`get_state_display`, `get_next_by_created`, the reverse accessor of a relation), so which names a model may have
  installed is read from these.
* `url_overrides`: a mention of the name `ABSOLUTE_URL_OVERRIDES`, the setting that replaces `get_absolute_url`.

They are rows of the `flows` table with no holder, as `class_base` is, so the loaded value rule never reads them. The
readers are `dynamicclasses.py`, `metaclasses.py` and `djangoinstalls.py`; `ClassFacts` here is the rows grouped for them.
"""
from __future__ import annotations

import ast
import json
from typing import Dict, Iterable, List, Optional, Tuple

ROW_KINDS = ("dynamic_class", "class_meta", "model_field", "url_overrides")
URL_SETTING = "ABSOLUTE_URL_OVERRIDES"
METACLASS_DECORATORS = ("add_metaclass", "with_metaclass")
UNREADABLE = "?"

# One row as certification keeps it: (kind, file, line, col, name, target).
Row = Tuple[str, str, int, int, str, str]


def _dotted(node) -> Optional[str]:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        inner = _dotted(node.value)
        return f"{inner}.{node.attr}" if inner else None
    return None


def _base_text(node) -> str:
    head = node.value if isinstance(node, ast.Subscript) else node
    return _dotted(head) or UNREADABLE


def _call_made(call: ast.Call) -> Optional[Tuple[List[str], Optional[List[str]]]]:
    """(the bases as written, the names the namespace binds) of a `type(name, bases, ns)` or `types.new_class(name, bases)`
    call, or None when the call is not one of those. The names are None when they are not all literal (`{**more}`, a variable,
    an `exec_body`). An empty bases literal gives `[]`, a class of `object` alone, below no class of the repository."""
    callee = _dotted(call.func)
    names: Optional[List[str]]
    if callee in ("type", "builtins.type") and len(call.args) == 3 and not call.keywords:
        bases, space = call.args[1], call.args[2]
        keys = space.keys if isinstance(space, ast.Dict) else None
        literal = keys is not None and all(isinstance(k, ast.Constant) and isinstance(k.value, str) for k in keys)
        names = [k.value for k in keys] if literal else None
    elif callee and callee.rsplit(".", 1)[-1] == "new_class":
        bases = call.args[1] if len(call.args) >= 2 else next((k.value for k in call.keywords if k.arg == "bases"), None)
        if bases is None:
            return None
        names = [] if len(call.args) < 4 and not any(k.arg == "exec_body" for k in call.keywords) else None
    else:
        return None
    if isinstance(bases, (ast.Tuple, ast.List)):
        return [UNREADABLE if isinstance(e, ast.Starred) else _base_text(e) for e in bases.elts], names
    return [UNREADABLE], names


def _field_row(attribute: str, call: ast.Call) -> List:
    callee = _dotted(call.func) or UNREADABLE
    choices, related = 0, ""
    target = UNREADABLE
    for keyword in call.keywords:
        if keyword.arg is None:
            choices = 1                     # `**options` may hold choices
            related = related or UNREADABLE
        elif keyword.arg == "choices" and not (isinstance(keyword.value, ast.Constant) and keyword.value.value is None):
            choices = 1
        elif keyword.arg == "related_name":
            value = keyword.value
            related = f"lit:{value.value}" if isinstance(value, ast.Constant) and isinstance(value.value, str) else UNREADABLE
    first = call.args[0] if call.args else next((k.value for k in call.keywords if k.arg == "to"), None)
    if isinstance(first, ast.Constant) and isinstance(first.value, str):
        target = f"str:{first.value}"
    elif first is not None and _dotted(first):
        target = f"name:{_dotted(first)}"
    return [attribute, callee, choices, related, target]


def _body_statements(body: List[ast.stmt]):
    """The statements a class body runs, `if`, `try` and `with` blocks included, not a nested def or class."""
    for node in body:
        yield node
        if isinstance(node, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith, ast.Try)):
            for field in ("body", "orelse", "finalbody"):
                yield from _body_statements(getattr(node, field, []) or [])
            for handler in getattr(node, "handlers", []) or []:
                yield from _body_statements(handler.body)


def rows(tree, module: str) -> List[Dict]:
    """The flows rows of one parsed file, in the form `indexer._class_reads` returns them."""
    if tree is None:
        return []
    out: List[Dict] = []

    def emit(kind: str, node, name: str, target: str) -> None:
        out.append({"kind": "flows", "line": node.lineno, "col": node.col_offset, "subject": None, "binding": kind,
                    "name": name, "target": target})

    def visit(root, root_scope: str) -> None:
        # a stack and not recursion, since a long chain of operators makes a tree deeper than Python's limit
        stack = [(child, root_scope) for child in reversed(list(ast.iter_child_nodes(root)))]
        while stack:
            child, scope = stack.pop()
            inner = scope
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                inner = f"{scope}.{child.name}"
            if isinstance(child, ast.ClassDef):
                _class(child, inner)
            elif isinstance(child, ast.Call):
                made = _call_made(child)
                if made is not None and made[0]:
                    for text in made[0]:
                        emit("dynamic_class", child, scope, f"base:{text}")
                    for key in (made[1] if made[1] is not None else [UNREADABLE]):
                        emit("dynamic_class", child, scope, f"key:{key}")
            stack.extend((grandchild, inner) for grandchild in reversed(list(ast.iter_child_nodes(child))))

    def _class(node: ast.ClassDef, qual: str) -> None:
        for keyword in node.keywords:
            if keyword.arg == "metaclass":
                emit("class_meta", node, qual, _dotted(keyword.value) or UNREADABLE)
            elif keyword.arg is None:
                emit("class_meta", node, qual, UNREADABLE)
        for deco in node.decorator_list:
            text = _dotted(deco.func if isinstance(deco, ast.Call) else deco) or ""
            if text.rsplit(".", 1)[-1] in METACLASS_DECORATORS:
                emit("class_meta", node, qual, UNREADABLE)
        for statement in _body_statements(node.body):
            if isinstance(statement, ast.Assign) and isinstance(statement.value, ast.Call):
                targets = [t for t in statement.targets if isinstance(t, ast.Name)]
            elif isinstance(statement, ast.AnnAssign) and isinstance(statement.value, ast.Call) \
                    and isinstance(statement.target, ast.Name):
                targets = [statement.target]
            else:
                continue
            for target in targets:
                emit("model_field", statement, qual, json.dumps(_field_row(target.id, statement.value), separators=(",", ":")))

    visit(tree, module)
    for node in ast.walk(tree):
        if (isinstance(node, ast.Name) and node.id == URL_SETTING) or (isinstance(node, ast.Attribute) and node.attr == URL_SETTING) \
                or (isinstance(node, ast.keyword) and node.arg == URL_SETTING) \
                or (isinstance(node, ast.Constant) and node.value == URL_SETTING):
            emit("url_overrides", node if hasattr(node, "lineno") else tree.body[0], module, URL_SETTING)
            break
    return out


class ClassFacts:
    """The rows of every file, grouped for the readers. `dynamic`: (file, line, col, scope, [bases], names or None) for each
    call that makes a class, `names` the ones its namespace binds (None when not all literal); `metas`: class ->
    [(metaclass text, file)]; `fields`: class -> [(name, callee, choices, related_name, target)]; `overrides_url`: whether
    any file mentions `ABSOLUTE_URL_OVERRIDES`."""

    def __init__(self, found: Iterable[Row] = ()) -> None:
        by_site: Dict[Tuple[str, int, int, str], List[str]] = {}
        keyed: Dict[Tuple[str, int, int, str], List[str]] = {}
        self.metas: Dict[str, List[str]] = {}
        self.fields: Dict[str, List[tuple]] = {}
        self.overrides_url = False
        for kind, file, line, col, name, target in sorted(set(found)):
            if kind == "dynamic_class":
                kind_of, _, text = target.partition(":")
                (by_site if kind_of == "base" else keyed).setdefault((file, line, col, name), []).append(text)
            elif kind == "class_meta":
                self.metas.setdefault(name, []).append((target, file))
            elif kind == "model_field":
                attribute, callee, choices, related, aim = json.loads(target)
                self.fields.setdefault(name, []).append((attribute, callee, bool(choices), related, aim))
            elif kind == "url_overrides":
                self.overrides_url = True
        self.dynamic = [(file, line, col, scope, bases, None if UNREADABLE in keyed.get(site, ())
                         else frozenset(keyed.get(site, ())))
                        for site, bases in sorted(by_site.items()) for file, line, col, scope in [site]]
        self.has_fields = bool(self.fields)
        self.has_dynamic = bool(self.dynamic)
