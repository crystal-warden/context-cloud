"""What `viewrequest.py` and `registeredrequest.py` share about the receiver of a call on a request.

A `Receiver` is the request a function or a method gets, as the call writes it. The two modules each decide which functions get
an `HttpRequest` (a routed view, a context processor, a middleware), build a receiver for the call, and leave the answer from
Django's source to `viewrequest`.
"""
from __future__ import annotations

import ast
from typing import List, Optional

from contextcloud import unwrap


class Receiver:
    """The request a method or function gets, as the call writes it: `shown` is its text (`request`, `self.request`), `rest` what
    follows it, `authenticated` whether the code only runs for a logged in user. `before` names the middleware entries of the
    settings that decide whether `request.user` and `request.session` are set yet, for code that runs before the request is
    handed on; an empty list means they are."""

    def __init__(self, shown: str, rest: List[str], role: str, problems: List[str], authenticated: bool,
                 annotation=None, module: str = "", before: Optional[List[str]] = None) -> None:
        self.shown, self.rest, self.role, self.problems = shown, rest, role, problems
        self.authenticated, self.annotation, self.module = authenticated, annotation, module
        self.before = before or []


def decorator_targets(context: unwrap._Context, subject: str, function, problems: List[str]) -> List[str]:
    """The resolved decorators of `function`; a decorator that is not resolved is a problem, since it may change the call."""
    targets = list(context.decorators().get(subject, []))
    targets += [None] * (len(function.decorator_list) - len(targets))
    found = []
    for target in targets:
        if target is None:
            problems.append("a decorator of it is not resolved and may change what it is called with")
        else:
            found.append(target)
    return found


def unchanged(function, name: str) -> bool:
    """Whether `name`, the parameter holding the request, is the same object in the whole function: no other parameter,
    assignment, loop, import, handler, pattern or declaration binds it, and it is not deleted."""
    seen = 0
    for node in ast.walk(function):
        if isinstance(node, ast.arg) and node.arg == name:
            seen += 1
        elif isinstance(node, ast.Name) and node.id == name and not isinstance(node.ctx, ast.Load):
            return False
        elif isinstance(node, (ast.Global, ast.Nonlocal)) and name in node.names:
            return False
        elif isinstance(node, ast.ExceptHandler) and node.name == name:
            return False
        elif isinstance(node, ast.alias) and (node.asname or node.name.split(".")[0]) == name:
            return False
        elif type(node).__name__ in ("MatchAs", "MatchStar") and getattr(node, "name", None) == name:
            return False
        elif type(node).__name__ == "MatchMapping" and getattr(node, "rest", None) == name:
            return False
    return seen == 1
