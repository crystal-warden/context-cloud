"""The model a queryset holds and the model of an instance a queryset hands back, for the sender of a save or a delete.

`Order.objects.filter(...).delete()` deletes the rows of `Order` and of the models that cascade from it, and
`Order.objects.filter(...).first().delete()` or `.save()` does the same for the one instance the call returns. Both send with the
model class the chain starts from, so the text of the chain settles the sender.

1. A queryset is `Model.objects` (or `_default_manager`, `_base_manager`) narrowed by the steps of `signalrelations.QUERYSET_STEPS`,
   or a name the function binds once to one. `get_queryset()` with no argument is a step.
2. An instance is what `first`, `last`, `get`, `earliest` and `latest` return from a queryset (`first` and `last` give None when
   there is no row), what `await` gives for their async forms `afirst`, `alast`, `aget`, `aearliest` and `alatest`, and what
   `get_object_or_404(klass, ...)` and `await aget_object_or_404(...)` return, `klass` being a model, a manager or a queryset.
   Each is `QuerySet.get` or a one row read of the queryset in `django/db/models/query.py`, and `get_object_or_404` calls `get` on
   `klass._default_manager.all()` or on `klass` itself in `django/shortcuts.py`. The instance is of `queryset.model`, the class
   the chain starts from, and never of a subclass of it. A name the function binds once to one of these is the same instance.

3. An index of a queryset gives an instance when it is an int literal (`Model.objects.all()[0]`, `rows[0]` for a name bound once to a
   queryset), and a slice gives a queryset (`QuerySet.__getitem__` in `django/db/models/query.py` returns `qs` for a slice and
   `qs._result_cache[0]` for an int, both of `self.model`). Any other index may be an int or a slice at run time, so it is an instance of the model that is not
   proved. The index of a manager is no queryset index, so it is not read, and a slice is a queryset only for the call that
   returns an instance, since `delete()` raises after one.
4. A related manager is read like `objects`. `topic.entry_set.first()` and `obj.related_name.filter(...).get()` return an
   instance of the model the accessor lists, whose rows `RelatedManager.get_queryset` takes from the listed model's default manager
   (`create_reverse_many_to_one_manager` and `create_forward_many_to_many_manager` in `related_descriptors.py` subclass
   `related_model._default_manager.__class__`, and `self.model` is the listed model). So the chain is proved when the accessor is
   settled (signalrelations.py `resolve`) and the listed model's `_default_manager` is. An accessor that is not settled, or that
   lists more than one model, is a chain of a model that is not proved, which records the send with no sender.

A chain is proved only when the manager under it is (signalmanagers.py), of the workspace or of an installed package, whose manager
is read from its source. A chain whose model is known but whose manager is not proved comes back with `proved` false, so the caller
records the send with no sender and keeps every receiver.
"""
from __future__ import annotations

import ast
from typing import NamedTuple, Optional

from contextcloud import signalmanagers, signalrelations
from contextcloud.signalrelations import ASYNC_FORMS, INSTANCE_METHODS, is_manager, queryset_base
from contextcloud.signalscope import Scope

GET_OR_404 = frozenset(("django.shortcuts.get_object_or_404", "rest_framework.generics.get_object_or_404"))
AWAITED_GET_OR_404 = frozenset(("django.shortcuts.aget_object_or_404",))
DEPTH_LIMIT = 6


class Found(NamedTuple):
    """The model a chain is of, whether its manager is proved to hand out that model's own class, and whether the chain holds a
    queryset (a step, a slice or a name bound to one) and not a bare manager."""
    model: str
    proved: bool
    queryset: bool = True


def queryset_found(scope: Scope, expr, depth: int = 0, instance: bool = False) -> Optional[Found]:
    """The model whose rows the queryset or manager `expr` holds, None when the text does not name one. `instance` says the
    caller takes an instance from it, which is the only use that reads a slice or a related manager."""
    if depth > DEPTH_LIMIT:
        return None
    base, steps = queryset_base(expr)
    if isinstance(base, ast.Name):
        once = scope.assigned_once(base)
        found = None if once is None else queryset_found(once[0], once[1], depth + 1, instance)
        return found if found is None or not steps else found._replace(queryset=True)
    if isinstance(base, ast.Subscript) and instance and isinstance(base.slice, ast.Slice):
        found = queryset_found(scope, base.value, depth + 1, instance)
        return found if found is not None and found.queryset else None
    if not is_manager(base):
        return _related(scope, base, steps, depth) if instance else None
    model = scope.model_class(base.value)
    if model is None:
        return None
    return Found(model, signalmanagers.proven(scope.reading, model, base.attr), steps > 0)


def _related(scope: Scope, base, steps: int, depth: int) -> Optional[Found]:
    """The model a related manager `owner.<accessor>` lists, proved when the accessor is settled, lists one model, and that
    model's default manager is proved. An accessor the text does not settle is a chain of the first model it may list, not proved."""
    if not isinstance(base, ast.Attribute):
        return None
    resolved = signalrelations.resolve(scope, base.value, base.attr, depth + 1)
    if resolved is None:
        return None
    listed = sorted({accessor.listed for accessor in resolved.accessors if accessor.listed is not None})
    if not listed:
        return None
    unread = any(accessor.listed is None for accessor in resolved.accessors)
    proved = resolved.settled and not unread and len(listed) == 1 \
        and signalmanagers.proven(scope.reading, listed[0], "_default_manager")
    return Found(listed[0], proved, steps > 0)


def instance_found(scope: Scope, expr, awaited: bool = False, depth: int = 0) -> Optional[Found]:
    """The model of the instance `expr` returns from a queryset, None when it is not one of the calls above."""
    if depth > DEPTH_LIMIT:
        return None
    if isinstance(expr, ast.Await):
        return instance_found(scope, expr.value, True, depth + 1)
    if isinstance(expr, ast.Name):
        once = scope.assigned_once(expr)
        return None if once is None else instance_found(once[0], once[1], False, depth + 1)
    if isinstance(expr, ast.Subscript):
        return _indexed(scope, expr, depth)
    if not isinstance(expr, ast.Call):
        return None
    func = expr.func
    if isinstance(func, ast.Attribute):
        # an async form hands back the instance only when it is awaited, and a sync one only when it is not
        if ASYNC_FORMS.get(func.attr, func.attr) in INSTANCE_METHODS and (func.attr in ASYNC_FORMS) == awaited:
            return queryset_found(scope, func.value, depth + 1, True)
    canonical = scope.canonical(func)
    if canonical in (AWAITED_GET_OR_404 if awaited else GET_OR_404):
        return _given(scope, expr, depth)
    return None


def _indexed(scope: Scope, expr: ast.Subscript, depth: int) -> Optional[Found]:
    """The instance `queryset[index]` returns. An int literal is one of the queryset's model. A slice is a queryset, so no
    instance, and any other index may be either, so it is an instance of the model that is not proved."""
    if isinstance(expr.slice, ast.Slice):
        return None
    found = queryset_found(scope, expr.value, depth + 1, True)
    if found is None or not found.queryset:
        return None
    literal = isinstance(expr.slice, ast.Constant) and type(expr.slice.value) is int and expr.slice.value >= 0
    return found if literal else found._replace(proved=False)


def _given(scope: Scope, call: ast.Call, depth: int) -> Optional[Found]:
    """The model of the first argument of `get_object_or_404`: a model class (its `_default_manager`), a manager or a queryset."""
    first = call.args[0] if call.args and not isinstance(call.args[0], ast.Starred) else next(
        (keyword.value for keyword in call.keywords if keyword.arg in ("klass", "queryset")), None)
    if first is None:
        return None
    model = scope.model_class(first)
    if model is not None:
        return Found(model, signalmanagers.proven(scope.reading, model, "_default_manager"))
    return queryset_found(scope, first, depth + 1, True)
