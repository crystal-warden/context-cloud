"""Why a call the index cannot resolve has no known receiver type, when the receiver is a parameter nobody annotated.

A call such as `email.strip()` in `for email in emails` is unknown because `emails` has no annotation, so nothing says
what an element is. The call is not outside the environment the resolver was given. This module reads the source of the
function that holds the call and follows the receiver chain back to a parameter, through a for loop over it, a
subscript, a method call on it, a comprehension variable or a plain single assignment. It changes only the explanation.
The verdict stays unknown, because callers seen in the repository do not bound what other code may pass.

This is the one place that decides it and the one place that holds its sentences. The command line and the JSON read
both from here."""
import ast
import re
from pathlib import Path
from typing import Dict, List, Optional

WHY_UNKNOWN = "unannotated_parameter"

HEADING = "unresolved (receiver is an unannotated parameter)"

# The sentence for a group of such calls, where no single parameter is named.
GROUP_TEXT = ("The receiver of each call comes from a parameter with no type annotation, so its type is not known. "
              "A type annotation on the parameter would let the call resolve. Callers seen in the repository do not "
              "bound what other code may pass.")

_MAX_STEPS = 6
_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
_COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)

# `ast` ends a line at the same three marks the index does.
_NEWLINE = re.compile(r"\r\n|\r|\n")

# (path, modified time) to (tree, parent of each node, lines), so one command reads each file once.
_PARSED: Dict[tuple, tuple] = {}


def sentence(origin: Dict) -> str:
    """The plain explanation for one call, naming the parameter and the function."""
    text = (f"The receiver comes from the parameter `{origin['parameter']}` of `{origin['function']}`, which has no "
            f"type annotation, so its type is not known. Giving `{origin['parameter']}` a type annotation would let "
            "the call resolve. Callers seen in the repository do not bound what other code may pass.")
    if origin["has_default"]:
        text += " Its default value only fills in when a caller passes nothing, so it does not bound what callers pass either."
    return text


def fields(origin: Optional[Dict]) -> Dict:
    """The JSON sub-note of a site, with both keys present and null when the site has no such origin."""
    if origin is None:
        return {"why_unknown": None, "parameter": None}
    return {"why_unknown": WHY_UNKNOWN, "parameter": origin["parameter"]}


def unannotated_parameter(repo: Optional[str], file: str, line: int, col: Optional[int],
                          function: Optional[str]) -> Optional[Dict]:
    """The parameter an unknown call's receiver comes from, when it has no annotation, else None. `col` is where the
    index puts the call, the start of its last attribute name, counted in characters as Jedi counts them. `function` is the full name of the calling function,
    which is shortened to its last part in the sentence."""
    if col is None or not file.endswith(".py"):
        return None
    parsed = _parse(Path(repo) / file if repo else Path(file))
    if parsed is None:
        return None
    tree, parents, lines = parsed
    if not 0 < line <= len(lines) or col > len(lines[line - 1]):
        return None
    # `ast` counts the bytes of the line's UTF-8, so the index's character column is turned into bytes first. A line
    # with non ASCII text before the call would otherwise match a different attribute, or none.
    byte_col = len(lines[line - 1][:col].encode("utf-8"))
    attribute = next((n for n in ast.walk(tree) if isinstance(n, ast.Attribute) and n.end_lineno == line
                      and n.end_col_offset - len(n.attr.encode("utf-8")) == byte_col), None)
    if attribute is None:
        return None
    found = _origin(attribute.value, parents, 0)
    if found is None:
        return None
    parameter, owner = found
    return {"parameter": parameter.arg, "function": (function or owner.name).rsplit(".", 1)[-1],
            "has_default": _has_default(owner, parameter)}


def _parse(path: Path):
    try:
        key = (str(path), path.stat().st_mtime_ns)
    except OSError:
        return None
    if key not in _PARSED:
        try:
            text = path.read_text(encoding="utf-8")
            tree = ast.parse(text)
        except (OSError, SyntaxError, ValueError):
            return None
        _PARSED[key] = (tree, {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)},
                        _NEWLINE.split(text))
    return _PARSED[key]


def _root_name(expression) -> Optional[ast.Name]:
    """The name an attribute, subscript and call chain starts at (`a` for `a.b[0].c()`), else None."""
    while True:
        if isinstance(expression, (ast.Attribute, ast.Subscript)):
            expression = expression.value
        elif isinstance(expression, ast.Call):
            expression = expression.func
        elif isinstance(expression, ast.Name):
            return expression
        else:
            return None


def _origin(expression, parents, steps: int):
    """(the parameter, its function) the chain `expression` starts at, or None when it starts anywhere else, when the
    parameter is annotated, or when its name is bound again so the parameter's value is not what the call sees."""
    root = _root_name(expression)
    if root is None or steps > _MAX_STEPS:
        return None
    node = root
    while node in parents:
        node = parents[node]
        if isinstance(node, _COMPREHENSIONS):
            for generator in node.generators:
                if isinstance(generator.target, ast.Name) and generator.target.id == root.id:
                    return _origin(generator.iter, parents, steps + 1)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return _in_function(node, root.id, parents, steps)
        if isinstance(node, (ast.Lambda, ast.ClassDef)):
            return None
    return None


def _in_function(function, name: str, parents, steps: int):
    own = list(_own_nodes(function))
    stores = [n for n in own if isinstance(n, ast.Name) and n.id == name and isinstance(n.ctx, (ast.Store, ast.Del))]
    parameter = _parameter(function, name, parents)
    if parameter is not None:
        # An unannotated parameter that the body assigns again is not what the call sees.
        return (parameter, function) if parameter.annotation is None and not stores else None
    if len(stores) != 1 or any(isinstance(n, (ast.Global, ast.Nonlocal)) and name in n.names for n in own):
        return None
    owner = parents.get(stores[0])
    if isinstance(owner, ast.Assign) and owner.targets == [stores[0]]:
        return _origin(owner.value, parents, steps + 1)
    if isinstance(owner, ast.For) and owner.target is stores[0]:
        return _origin(owner.iter, parents, steps + 1)
    return None


def _parameter(function, name: str, parents) -> Optional[ast.arg]:
    arguments = function.args
    every: List[ast.arg] = [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]
    every += [a for a in (arguments.vararg, arguments.kwarg) if a is not None]
    found = next((a for a in every if a.arg == name), None)
    first = (arguments.posonlyargs or arguments.args or [None])[0]
    in_class = isinstance(parents.get(function), ast.ClassDef)
    static = any(isinstance(d, ast.Name) and d.id == "staticmethod" for d in function.decorator_list)
    # `self` and `cls` carry no annotation and need none, so they are not an unannotated parameter.
    return None if found is not None and found is first and in_class and not static else found


def _own_nodes(function):
    """Every node of the function's own scope, leaving out nested functions, lambdas, classes and comprehensions."""
    stack = list(ast.iter_child_nodes(function))
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, _SCOPES + _COMPREHENSIONS):
            stack.extend(ast.iter_child_nodes(node))


def _has_default(function, parameter: ast.arg) -> bool:
    arguments = function.args
    positional = [*arguments.posonlyargs, *arguments.args]
    if parameter in positional:
        return positional.index(parameter) >= len(positional) - len(arguments.defaults)
    if parameter in arguments.kwonlyargs:
        return arguments.kw_defaults[arguments.kwonlyargs.index(parameter)] is not None
    return False
