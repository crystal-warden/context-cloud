"""The functions Django calls when a signal is sent, and the workspace functions that send a signal of the workspace's own.

A receiver is connected by `@receiver(signal, sender=...)` (`django.dispatch.receiver`) or by `signal.connect(function, ...)`,
and runs when someone sends the signal. Django sends its model and request signals itself (`Model.save` sends `post_save`),
and the workspace sends its own with `signal.send(...)` or `send_robust(...)`. No call statement names the receiver, so the call
graph shows it with no callers.

Two kinds of row come out of one read.

1. `signal_receiver`. `declared_by` is `receiver` or `connect`, `pattern` is the signal's home (`django.db.models.signals.post_save`
   or `shop.signals.order_paid`), `route_name` is the sender as written (a class's dotted name or a string), and `target` is the
   receiver function. A signal is named only when it is a `Signal()` the workspace creates at module level or a name under a
   `django.*.signals` module, so a signal that cannot be resolved leaves its receiver unrecorded. A decorator over several
   signals gives one row each.
2. `signal_send`. `declared_by` is `send` or `send_robust` for a call of the workspace's own, or `save`, `create`, `get_or_create`,
   `update_or_create` or `delete` for the model call that makes Django send `pre_save`, `post_save`, `pre_delete` and
   `post_delete`. `pattern` is the signal, `route_name` is the sender the call passes, and `target` is the function that holds
   the call. `calls` and `reaches` read the pair of rows as an edge from that function to each receiver of the signal whose
   sender can be the send's (signalsenders.py), at likely.

A sender is recorded only when the text settles it, a string or a class (signalsenders.py), and the pairing drops a receiver
only when both senders are settled and differ. A send of the model signals is implied only where the model is known from the
text of the call (signalscope.py `model_of`), or from `self` and `super()` inside a model's own method, where the sender is the
class or any workspace subclass of it. A delete sends for the model and for each model that cascades from it, so its sender is the
set modelgraph.py reads when every cascade is literal, and is left unsettled otherwise. A change to a many to many field's
relation (`add`, `remove`, `clear`, `set`) sends `m2m_changed` with the through model, from either side of the relation. A call
through a related manager (`topic.entry_set.create(...)`, a `related_name` accessor, `.all().delete()` on one) and a call on
`type(self)`, `self.__class__` or a classmethod's `cls` are read by signalrelations.py. A save or delete of an instance a queryset returns
(`Model.objects.filter(...).first().delete()`, `get`, `last`, `earliest`, `latest`, their async forms, `get_object_or_404`, an int literal
index such as `Model.objects.all()[0]`, the same calls on a related manager, and a name bound once to one) sends with the model the chain
starts from, and a chain through `get_queryset()` is read the same way, both by signalquerysets.py when signalmanagers.py proves the
model's manager hands out its own class (a manager of the workspace or of an installed package, built on Django's queryset or on a
queryset class of the workspace that keeps the model), and otherwise the send is recorded with no sender. The async form of a call that sends
(`await topic.entry_set.acreate(...)`, `await order.asave()`) is read, and recorded, as the sync form it calls. A delete sends for models of an installed
package too when installedmodels.py reads every installed app. `bulk_create`, `bulk_update` and `QuerySet.update` send no save
signal in Django and are never recorded as a save. Every row is likely at best, since the call may never run.

A name inside a function resolves through the imports and plain assignments of that function (signalscope.py), so a
`connect` in `AppConfig.ready` that imports its signal and receiver there is read like one at module level. A `@receiver` on a
function defined inside another function, and a `connect` of such a function by the name its enclosing body binds once, are
recorded with the nested function's own symbol. A send inside a nested body counts for the outermost function the index holds.
"""

from __future__ import annotations

import ast
import re
from typing import Iterable, List, Optional, Set

from contextcloud import signalmanagers, signalquerysets, signalrelations, signalsenders
from contextcloud.entryreading import Reading, row
from contextcloud.signalrelations import (ASYNC_FORMS, DELETE_SIGNALS, M2M_CHANGED, RELATION_CHANGES, SAVE_SIGNALS, SAVING_METHODS,
                                          Plan)
from contextcloud.signalscope import ModelIndex, Scope, Visit, definitions, visits
from contextcloud.urlconf import CALLABLE_KINDS

RECEIVER_DECORATORS = frozenset(("django.dispatch.receiver", "django.dispatch.dispatcher.receiver"))
SIGNAL_CLASSES = frozenset(("django.dispatch.Signal", "django.dispatch.dispatcher.Signal",
                            "django.db.models.signals.ModelSignal"))
DJANGO_SIGNAL = re.compile(r"django(\.\w+)*\.signals\.\w+$")
SENDS = ("send", "send_robust")
# The model signals, the manager methods that save and the queryset steps are signalrelations.py's.


def read(reading: Reading) -> List[dict]:
    files = list(reading.files())
    own = _workspace_signals(reading, files)
    models = ModelIndex(reading)
    rows: List[dict] = []
    for file, module, tree in files:
        for symbol, node, scope in definitions(reading, models, module, tree):
            rows += _decorated_receivers(reading, own, scope, file, module, symbol, node)
        for visit in visits(reading, models, module, tree):
            rows += _connect(reading, own, visit, file, module)
            rows += _sends(reading, own, visit, file, module)
            rows += _model_sends(visit, file, module)
    reading.model_classes = models.graph.known_models()
    return rows


def _workspace_signals(reading: Reading, files) -> Set[str]:
    """The symbols of module level `name = Signal(...)` of the workspace."""
    found = set()
    for _file, module, tree in files:
        for stmt in tree.body:
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name) \
                    and isinstance(stmt.value, ast.Call) \
                    and reading.outside.dotted_name(module, stmt.value.func) in SIGNAL_CLASSES:
                found.add(f"{module}.{stmt.targets[0].id}")
    return found


def _signal(own: Set[str], scope: Scope, expr) -> Optional[str]:
    key = scope.canonical(expr)
    return key if key is not None and (key in own or DJANGO_SIGNAL.match(key)) else None


def _argument(call: ast.Call, name: str, position: int):
    """The argument a call passes for `name`, by keyword or at `position`; None when it passes none."""
    for keyword in call.keywords:
        if keyword.arg == name:
            return keyword.value
    return call.args[position] if len(call.args) > position and not isinstance(call.args[position], ast.Starred) else None


def _decorated_receivers(reading: Reading, own: Set[str], scope: Scope, file: str, module: str, symbol: str, node) -> List[dict]:
    rows = []
    for decorator in node.decorator_list:
        if not isinstance(decorator, ast.Call) or reading.outside.dotted_name(module, decorator.func) not in RECEIVER_DECORATORS \
                or not decorator.args:
            continue
        first = decorator.args[0]
        sender = signalsenders.literal(scope, next((k.value for k in decorator.keywords if k.arg == "sender"), None))
        for expr in (first.elts if isinstance(first, (ast.List, ast.Tuple)) else [first]):
            key = _signal(own, scope, expr)
            if key is not None:
                rows.append(row(file, module, decorator.lineno, "signal_receiver", "receiver", symbol, key, sender))
    return rows


def _connect(reading: Reading, own: Set[str], visit: Visit, file: str, module: str) -> List[dict]:
    call, scope = visit.call, visit.scope
    if not (isinstance(call.func, ast.Attribute) and call.func.attr == "connect"):
        return []
    key = _signal(own, scope, call.func.value)
    argument = _argument(call, "receiver", 0)
    if key is None or argument is None:
        return []
    receiver = scope.symbol(argument, CALLABLE_KINDS) or scope.nested_function(argument)
    if receiver is None:
        return []
    return [row(file, module, call.lineno, "signal_receiver", "connect", receiver, key,
                signalsenders.literal(scope, _argument(call, "sender", 1)))]


def _sends(reading: Reading, own: Set[str], visit: Visit, file: str, module: str) -> List[dict]:
    call = visit.call
    if visit.symbol is None or not (isinstance(call.func, ast.Attribute) and call.func.attr in SENDS):
        return []
    key = _signal(own, visit.scope, call.func.value)
    if key is None:
        return []
    return [row(file, module, call.lineno, "signal_send", call.func.attr, visit.symbol, key,
                signalsenders.literal(visit.scope, _argument(call, "sender", 0)))]


def _send_rows(file: str, module: str, line: int, how: str, symbol: str, plan: Plan) -> List[dict]:
    route_name, senders_set = signalsenders.set_fields(plan.senders or [], plan.base, plan.description)
    rows = [row(file, module, line, "signal_send", how, symbol, signal, route_name) for signal in plan.signals]
    for entry in rows:
        entry["may_run"] = senders_set or []
    return rows


def _model_sends(visit: Visit, file: str, module: str) -> List[dict]:
    """The sends Django makes for a model call whose model the text names. A save sends `pre_save` and `post_save` for the
    model, and a delete sends `pre_delete` and `post_delete` for the model and for each model that cascades from it, when
    modelgraph.py reads every cascade. Inside a model's own method `self`, `type(self)`, `self.__class__` and a classmethod's
    `cls` are the class or any workspace subclass of it, so the send names that set. A change to a many to many field's
    relation sends `m2m_changed` with the field's through model, and a call through a related manager is read by
    signalrelations.py. `bulk_create`, `bulk_update` and `QuerySet.update` send no signal and are not read."""
    call, scope = visit.call, visit.scope
    if visit.symbol is None or not isinstance(call.func, ast.Attribute):
        return []
    # an async form sends what the sync form it calls sends, so it is read, and recorded, as that form
    name, target = ASYNC_FORMS.get(call.func.attr, call.func.attr), call.func.value
    here = (file, module, call.lineno, name, visit.symbol)
    return [entry for plan in _plans(scope, call, name, target) for entry in _send_rows(*here, plan)]


def _plans(scope: Scope, call: ast.Call, name: str, target) -> List[Plan]:
    if name in SAVING_METHODS and isinstance(target, ast.Attribute):
        if signalrelations.is_manager(target):
            found = signalrelations.class_target(scope, target.value)
            return [Plan(SAVE_SIGNALS, found[0], found[1], found[2])] if found is not None else []
        return signalrelations.related_plans(scope, target.value, target.attr, name, call)
    if name == "save":
        found = signalrelations.instance_target(scope, target)
        if found is not None:
            return [Plan(SAVE_SIGNALS, found[0], found[1], found[2])]
        unproved = signalquerysets.instance_found(scope, target)
        return [Plan(SAVE_SIGNALS, None, "", "")] if unproved is not None else []
    if name == "delete":
        return _delete_plans(scope, target)
    if name in RELATION_CHANGES and isinstance(target, ast.Attribute):
        return _relation_plans(scope, call, name, target)
    return []


def _delete_plans(scope: Scope, target) -> List[Plan]:
    graph = scope.models.graph
    related = signalrelations.related_delete_plan(scope, target)
    if related is not None:
        return [related]
    found = _deleted_model(scope, target)
    if found is not None:
        # a model whose manager is not proved may hand out a queryset or an instance of another class, so no model is named
        return [_cascade_plan(graph.cascade(found.model) if found.proved else None, found.model, "and the models that cascade from it")]
    own = scope.self_class(target) or _own_class_manager(scope, target) \
        or (signalrelations.own_class(scope, target.func) if isinstance(target, ast.Call) else None)
    if own is not None:
        family = graph.family(own)
        members = graph.cascade_of_family(own)
        return [_cascade_plan(members if _own_manager_proved(scope, target, family) else None, own,
                              "or a subclass, and the models that cascade from them")]
    return []


def _own_manager_proved(scope: Scope, target, family: List[str]) -> bool:
    """Whether the call reads no manager, or the manager of every class the sender can be is proved (signalmanagers.py)."""
    base, _ = signalrelations.queryset_base(target)
    if not signalrelations.is_manager(base):
        return True
    return all(signalmanagers.proven(scope.reading, model, base.attr) for model in family)


def _cascade_plan(members, base: str, description: str) -> Plan:
    return Plan(DELETE_SIGNALS, sorted(members) if members else None, base, description)


def _relation_plans(scope: Scope, call: ast.Call, name: str, field_access: ast.Attribute) -> List[Plan]:
    """The `m2m_changed` send of `owner.<field>.add(...)` (and `remove`, `clear`, `set`) for a many to many field of a model
    the text names, and for any other related manager the sends signalrelations.py reads."""
    graph = scope.models.graph
    model = scope.model_of(field_access.value)
    own = scope.self_class(field_access.value) if model is None else None
    members = [model] if model is not None else graph.family(own) if own is not None else []
    members = [member for member in members if graph.many_to_many(member, field_access.attr) is not None]
    if not members:
        return signalrelations.related_plans(scope, field_access.value, field_access.attr, name, call)
    keys = [graph.through_key(member, field_access.attr) for member in members]
    return [Plan(M2M_CHANGED, None if None in keys else sorted(set(keys)),
                 f"{members[0]}.{field_access.attr}.through", "or the through model of a subclass")]


def _own_class_manager(scope: Scope, target) -> Optional[str]:
    """The model whose method this is, when `target` is `type(self).objects` narrowed by the queryset steps."""
    target, _ = signalrelations.queryset_base(target)
    if signalrelations.is_manager(target):
        return signalrelations.own_class(scope, target.value)
    return None


def _deleted_model(scope: Scope, target) -> Optional[signalquerysets.Found]:
    """The model whose rows `target.delete()` deletes, and whether its manager is proved: `Model.objects` narrowed by the queryset
    steps of signalrelations.py, an instance a queryset returns, or an instance of a known model."""
    found = signalquerysets.queryset_found(scope, target) or signalquerysets.instance_found(scope, target)
    if found is not None:
        return found
    model = scope.model_of(target)
    return None if model is None else signalquerysets.Found(model, True)
