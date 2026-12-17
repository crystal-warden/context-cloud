"""The template names a routed view renders by a literal, read from the view's source.

Three shapes give a literal name, and nothing else does:

1. A function view whose own body (nested functions and classes left out) renders a template with a string literal for its name,
   by one of these forms, with no `using=` and no star argument:
   `django.shortcuts.render(request, name)`, `django.template.loader.render_to_string(name)`,
   `django.template.loader.get_template(name).render(...)` (the call chained, or the name it was bound to once in the body),
   `django.template.response.TemplateResponse(request, name)` and `SimpleTemplateResponse(name)`, and
   `django.template.loader.select_template([...])` rendered the same way, which Django resolves to the first name of the list
   that exists, so only a list of literals gives a name and the name is the first of them. A list with anything but a literal
   in it gives none.
2. A class view whose method resolution order is known, holds Django's `TemplateResponseMixin`, and whose first class that sets
   `template_name` is a workspace class setting a string literal. The reading is refused when a workspace class of the order
   defines `get_template_names` or `render_to_response` or assigns `self.template_name`, or when an `as_view(...)` call of
   the class anywhere in the workspace passes `template_name=` or a `**` argument, because the name is then not the class's.

3. A class view's own methods, the verb methods and the hooks the route row lists as ones Django calls (`get`, `post`,
   `form_valid`, `render_to_response` and the rest of `urlconf.HOOKS`), each defined once by a plain `def` in a workspace class.
   The forms of the first shape count in them, `render(self.request, name)` and `render(request, name)` alike, with the same
   refusals (`using=`, a star argument, a name that is not a literal). Only the method's own body is read. A helper it calls is
   not, and a method that no route row lists is not.

The view having rendered the template on a given request is a runtime fact, so the caller decides what a name is worth.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass
from typing import Dict, Iterator, List, Optional, Set

from contextcloud import unwrap

TEMPLATE_MIXIN = "django.views.generic.base.TemplateResponseMixin"
OVERRIDES = ("get_template_names", "render_to_response")


@dataclass(frozen=True)
class Form:
    """How one Django function takes the name of the template it renders. `using` is the position of its `using` parameter, which
    names another engine and so leaves the name unproved for the engine this reader knows."""
    position: int                       # of the name among the positional arguments
    keyword: str                        # of the name
    using: int
    names_a_list: bool = False          # the argument is a list of names and Django takes the first that exists
    rendered_later: bool = False        # the call finds the template, and a `.render(...)` on its result renders it


# Each function Django ships that renders a template by the name it is handed, by where Django defines it.
FORMS: Dict[str, Form] = {
    "django.shortcuts.render": Form(1, "template_name", 5),
    "django.template.loader.render_to_string": Form(0, "template_name", 3),
    "django.template.response.TemplateResponse": Form(1, "template", 6),
    "django.template.response.SimpleTemplateResponse": Form(0, "template", 5),
    "django.template.loader.get_template": Form(0, "template_name", 1, rendered_later=True),
    "django.template.loader.select_template": Form(0, "template_name_list", 1, names_a_list=True, rendered_later=True),
}


def _literal(node) -> Optional[str]:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _own_nodes(body: List[ast.stmt]) -> Iterator[ast.AST]:
    """Each node in the statements, not entering a nested function, class or lambda."""
    pending: List[ast.AST] = list(body)
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        yield node
        pending.extend(ast.iter_child_nodes(node))


def _own_calls(body: List[ast.stmt]) -> Iterator[ast.Call]:
    return (node for node in _own_nodes(body) if isinstance(node, ast.Call))


def _top_level(tree: ast.Module, name: str, kind):
    return next((stmt for stmt in tree.body if isinstance(stmt, kind) and stmt.name == name), None)


def _name_of(form: Form, call: ast.Call) -> Optional[str]:
    """The literal template name a call of `form` hands over, or None when it is not a literal or the call is not one this reader
    trusts (a star argument, a `using`, positional or by keyword)."""
    if any(isinstance(argument, ast.Starred) for argument in call.args) or len(call.args) > form.using \
            or any(keyword.arg in (None, "using") for keyword in call.keywords):
        return None
    given = next((keyword.value for keyword in call.keywords if keyword.arg == form.keyword), None)
    if given is None and len(call.args) > form.position:
        given = call.args[form.position]
    if given is None:
        return None
    if not form.names_a_list:
        return _literal(given)
    # Django renders the first name of the list that exists, so the list proves a name only when every entry is a literal.
    if not isinstance(given, (ast.List, ast.Tuple)) or not given.elts or any(_literal(item) is None for item in given.elts):
        return None
    return _literal(given.elts[0])


def _bound_once(body: List[ast.stmt], arguments: ast.arguments) -> Dict[str, ast.Call]:
    """{name: the call it is bound to} for each name that the body binds exactly once, by a plain assignment of a call, and that
    is not a parameter, so a read of the name reads that call's result."""
    parameters = {argument.arg for argument in [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs,
                                                 *([arguments.vararg] if arguments.vararg else []),
                                                 *([arguments.kwarg] if arguments.kwarg else [])]}
    stores: Dict[str, int] = {}
    for node in _own_nodes(body):
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            stores[node.id] = stores.get(node.id, 0) + 1
    found: Dict[str, ast.Call] = {}
    for node in _own_nodes(body):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) \
                and isinstance(node.value, ast.Call):
            name = node.targets[0].id
            if stores.get(name) == 1 and name not in parameters:
                found[name] = node.value
    return found


def function_templates(outside: unwrap.Outside, module: str, function: ast.FunctionDef) -> List[str]:
    """The literal template names the function's own body renders, in the forms the module docstring lists."""
    found: List[str] = []
    bound = _bound_once(function.body, function.args)
    for call in _own_calls(function.body):
        form = FORMS.get(outside.dotted_name(module, call.func) or "")
        if form is not None and not form.rendered_later:
            name = _name_of(form, call)
            if name is not None:
                found.append(name)
            continue
        # `get_template(name).render(...)`, or `.render(...)` on a name the body bound once to that call
        if isinstance(call.func, ast.Attribute) and call.func.attr == "render":
            receiver = call.func.value
            if isinstance(receiver, ast.Name):
                receiver = bound.get(receiver.id)
            if isinstance(receiver, ast.Call):
                form = FORMS.get(outside.dotted_name(module, receiver.func) or "")
                name = _name_of(form, receiver) if form is not None and form.rendered_later else None
                if name is not None:
                    found.append(name)
    return found


def method_templates(context: unwrap._Context, listed: List[str]) -> List[str]:
    """The literal template names the listed methods of a class view render (shape 3 of the module docstring). `listed` holds
    `owner.method` symbols as the route row's `may_run` has them. A method that is not a workspace class's, or that its class
    body binds other than once by a `def`, is left out."""
    found: List[str] = []
    for symbol in listed:
        owner, _, name = symbol.rpartition(".")
        located = context.outside.class_def(owner) if owner in context.classes else None
        if located is None:
            continue
        module, _owner_name, node = located
        defined = [stmt for stmt in node.body if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and stmt.name == name]
        if len(defined) == 1 and len(context.outside.bindings(module, name, cls=node) or []) == 1:
            found += function_templates(context.outside, module, defined[0])
    return found


def _as_view_overrides(outside: unwrap.Outside, modules: Set[str]) -> Set[str]:
    """The last name of the class of each `K.as_view(...)` in these modules that hands the view a `template_name` or a `**`."""
    found: Set[str] = set()
    for module in modules:
        tree = outside.tree(module)
        if tree is None:
            continue
        for node in ast.walk(tree[0]):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "as_view" \
                    and any(keyword.arg in (None, "template_name") for keyword in node.keywords):
                receiver = node.func.value
                found.add(receiver.id if isinstance(receiver, ast.Name) else receiver.attr
                          if isinstance(receiver, ast.Attribute) else "")
    return found


def _class_node(context: unwrap._Context, symbol: str) -> Optional[ast.ClassDef]:
    module, _, name = symbol.rpartition(".")
    tree = context.outside.tree(module) if module in context.modules else None
    return _top_level(tree[0], name, ast.ClassDef) if tree else None


def _sets_template_name(node: ast.ClassDef):
    """(whether the class body sets `template_name`, the literal it sets)."""
    for stmt in node.body:
        targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target] if isinstance(stmt, ast.AnnAssign) else []
        if any(isinstance(target, ast.Name) and target.id == "template_name" for target in targets):
            return True, _literal(stmt.value)
    return False, None


def class_template(context: unwrap._Context, cls: str, overridden: Set[str]) -> Optional[str]:
    line = context.mro(cls)
    if not line or TEMPLATE_MIXIN not in line or cls.rsplit(".", 1)[1] in overridden:
        return None
    chosen: Optional[str] = None
    decided = False
    for symbol in line:
        if symbol not in context.classes:
            continue
        node = _class_node(context, symbol)
        if node is None:
            return None
        if any(isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and stmt.name in OVERRIDES for stmt in node.body):
            return None
        for inner in ast.walk(node):
            if isinstance(inner, ast.Attribute) and inner.attr == "template_name" and isinstance(inner.ctx, ast.Store):
                return None
        sets, literal = _sets_template_name(node)
        if sets and not decided:
            decided, chosen = True, literal
    return chosen


def read(context: unwrap._Context, routes: List[dict]) -> Dict[str, List[str]]:
    """{view symbol: the literal template names it renders} for each route row (`kind`, `target`, `module`, and for a class view
    the `may_run` methods) given."""
    outside = context.outside
    overridden = _as_view_overrides(outside, {row["module"] for row in routes if row["kind"] == "route_class"})
    found: Dict[str, List[str]] = {}
    for row in routes:
        target = row["target"]
        module, _, name = target.rpartition(".")
        if row["kind"] == "route_function":
            tree = outside.tree(module) if module in context.modules else None
            node = _top_level(tree[0], name, ast.FunctionDef) if tree else None
            names = function_templates(outside, module, node) if node is not None else []
        else:
            literal = class_template(context, target, overridden)
            names = ([literal] if literal else []) + method_templates(context, row.get("may_run", []))
            names = list(dict.fromkeys(names))
        if names:
            found[target] = names
    return found
