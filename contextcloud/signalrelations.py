"""The signals a call sends through a related manager or through the class of a model's own method.

Three reads of a call share this module because each answers which model class Django passes as the sender.

1. A related manager is the attribute a relation adds to a model, `topic.entry_set` for `ForeignKey(Topic)` on `Entry`, a
   `related_name` accessor, and the field a many to many relation is declared as. `relatedmanagers.py` reads the accessors, and a
   call on one is read here by what Django's `related_descriptors` does for that method.

   - `create`, `get_or_create` and `update_or_create` save the listed model, so they send `pre_save` and `post_save` with it.
   - A reverse foreign key manager's `add`, `remove`, `clear` and `set` update the rows in one query, and send no save signal,
     unless the call passes `bulk=False`, which saves each object. A call whose `bulk` is anything but a missing argument or the
     literal `True` is recorded as a send.
   - A many to many manager's `add`, `remove`, `clear` and `set` send `m2m_changed` with the through model, also when the
     accessor is the reverse side (`tag.article_set.add(...)`), and its `create`, `get_or_create` and `update_or_create` save the
     listed model and then add it.
   - A queryset step followed by `delete` deletes the listed model's rows and the models that cascade from them. The steps are
     the ones that return a queryset of the same model (`QUERYSET_STEPS`). A step that changes the rows to values or dates, or
     combines querysets, is not one, since Django refuses the delete after it. The manager itself has no `delete`.
   - The async forms `acreate`, `aget_or_create`, `aupdate_or_create`, `asave`, `adelete`, `aadd`, `aremove`, `aclear` and `aset`
     call their sync form through `sync_to_async` in Django's `related_descriptors.py`, `query.py` and `base.py`, so they send
     the same signals and are read as that form (`ASYNC_FORMS`).

   An accessor is settled when the receiver's model is known from the text (a model call, `self`) and one of its relations has
   the name, or when the receiver is not known and the name is an accessor of the workspace's relations with no property of that
   name anywhere in the workspace. Then the sender is each model the accessors list. Otherwise the send is recorded with no
   sender, which keeps every receiver of the signal.

2. `type(self)`, `self.__class__` and the `cls` of a classmethod name the class of a model's method or any workspace subclass of
   it, so `type(self)(...).save()` and `self.__class__.objects.create(...)` send for that set, as `self.save()` does.

3. `Model.objects`, `Model._default_manager` and `Model._base_manager` are the managers a call of the model class goes through.

The instance a queryset chain returns (`first`, `get` and the rest of `INSTANCE_METHODS`) and the model a manager's own
`get_queryset` hands out are read by signalquerysets.py and signalmanagers.py.
"""
from __future__ import annotations

import ast
from typing import List, NamedTuple, Optional, Tuple

from contextcloud import relatedmanagers
from contextcloud.relatedmanagers import Accessor
from contextcloud.signalscope import Scope

MODEL_SIGNALS = "django.db.models.signals."
SAVE_SIGNALS = (MODEL_SIGNALS + "pre_save", MODEL_SIGNALS + "post_save")
DELETE_SIGNALS = (MODEL_SIGNALS + "pre_delete", MODEL_SIGNALS + "post_delete")
M2M_CHANGED = (MODEL_SIGNALS + "m2m_changed",)
MANAGER_ATTRIBUTES = ("objects", "_default_manager", "_base_manager")
SAVING_METHODS = ("create", "get_or_create", "update_or_create")
RELATION_CHANGES = ("add", "remove", "clear", "set")
# Each of these returns a queryset of the same model, so a delete after it deletes that model's rows. `distinct` is one only
# without field names, since `delete()` raises after `distinct(*fields)`. `values`, `values_list`, `dates`, `datetimes` and the
# combining `union`, `intersection` and `difference` are left out, since `delete()` raises after each, and a slice is no call.
# `get_queryset` is one too, with no argument, on a manager (`Model.objects.get_queryset()`), and a custom manager's own
# `get_queryset` is read by signalmanagers.py.
QUERYSET_STEPS = ("all", "filter", "exclude", "order_by", "reverse", "distinct", "select_related", "prefetch_related", "only",
                  "defer", "using", "annotate", "alias", "none", "select_for_update", "extra", "complex_filter", "get_queryset")
# These return one instance of the queryset's model, or None for `first` and `last` (`QuerySet.get` raises when there is none).
# `signalquerysets.py` reads the model of what they return.
INSTANCE_METHODS = ("first", "last", "get", "earliest", "latest")
# The async form of each call that sends signals or returns an instance, and the sync call it makes
# (`await sync_to_async(self.<form>)`).
ASYNC_FORMS = {"acreate": "create", "aget_or_create": "get_or_create", "aupdate_or_create": "update_or_create",
               "asave": "save", "adelete": "delete", "aadd": "add", "aremove": "remove", "aclear": "clear", "aset": "set",
               "afirst": "first", "alast": "last", "aget": "get", "aearliest": "earliest", "alatest": "latest"}
FOREIGN_KEY_MANAGER = "reverse_many_to_one"
SUBCLASS_NOTE = "or a subclass"


class Plan(NamedTuple):
    """The signals one call sends and the classes that can be the sender. `senders` is None when the text does not settle them.
    `base` names the first class and `description` finishes the sentence about the others (`signalsenders.set_fields`)."""
    signals: Tuple[str, ...]
    senders: Optional[List[str]]
    base: str
    description: str


# -- the class of a model's own method ---------------------------------------------------------------------------------

def own_class(scope: Scope, expr) -> Optional[str]:
    """The model whose method this is, when `expr` is `type(self)`, `self.__class__` or the `cls` of a classmethod of it: the
    class or any workspace subclass of it."""
    if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name) and expr.func.id == "type" and scope._owning("type") is None \
            and len(expr.args) == 1 and not expr.keywords and isinstance(expr.args[0], ast.Name):
        return scope.self_class(expr.args[0])
    if isinstance(expr, ast.Attribute) and expr.attr == "__class__" and isinstance(expr.value, ast.Name):
        return scope.self_class(expr.value)
    if isinstance(expr, ast.Name):
        return scope.classmethod_class(expr)
    return None


def class_target(scope: Scope, expr) -> Optional[Tuple[List[str], str, str]]:
    """(the classes the sender can be, the class the text names, how the rest is described) of the class `expr` names: a
    model class, or the class of a model's own method."""
    model = scope.model_class(expr)
    if model is not None:
        return [model], model, ""
    own = own_class(scope, expr)
    if own is not None:
        return scope.models.graph.family(own), own, SUBCLASS_NOTE
    return None


def instance_target(scope: Scope, expr) -> Optional[Tuple[List[str], str, str]]:
    """The same for an object: an instance of a model class the text names, `self`, or `type(self)(...)`."""
    model = scope.model_of(expr)
    if model is not None:
        return [model], model, ""
    own = scope.self_class(expr)
    if own is None and isinstance(expr, ast.Call):
        own = own_class(scope, expr.func)
    if own is not None:
        return scope.models.graph.family(own), own, SUBCLASS_NOTE
    return None


def is_step(target) -> bool:
    """Whether `target` is a call of one of the queryset steps. `distinct` is one only without field names and `get_queryset`
    only without arguments, since `delete()` raises after `distinct(*fields)`."""
    return isinstance(target, ast.Call) and isinstance(target.func, ast.Attribute) and target.func.attr in QUERYSET_STEPS \
        and not (target.func.attr in ("distinct", "get_queryset") and (target.args or target.keywords))


def queryset_base(target) -> Tuple[object, int]:
    """(the expression under the queryset steps of `target`, how many steps there were), so `objects.filter(...).order_by(...)`
    gives `objects` and 2. A step the list does not hold ends the walk, and what is left is not a manager."""
    steps = 0
    while is_step(target):
        target, steps = target.func.value, steps + 1
    return target, steps


def is_manager(target) -> bool:
    return isinstance(target, ast.Attribute) and target.attr in MANAGER_ATTRIBUTES


# -- related managers --------------------------------------------------------------------------------------------------

class Resolved(NamedTuple):
    accessors: List[Accessor]
    settled: bool


def resolve(scope: Scope, owner, name: str, depth: int = 0) -> Optional[Resolved]:
    """The relations `owner.<name>` can be the manager of, None when `name` is no accessor of the workspace's relations or the
    receiver's model has none by that name."""
    found = relatedmanagers.table(scope.reading.context).by_name.get(name)
    if not found or scope.is_self_of_other_class(owner):
        return None
    graph = scope.models.graph
    typed = scope.model_of(owner, depth)
    own = scope.self_class(owner) if typed is None else None
    classes = [typed] if typed is not None else graph.family(own) if own is not None else None
    unread = any(accessor.holder is None or accessor.listed is None for accessor in found)
    if classes is not None:
        chains = [scope.reading.chain(cls) or [cls] for cls in classes]
        matches = [accessor for accessor in found if accessor.holder is not None and any(accessor.holder in line for line in chains)]
        if not matches:
            return Resolved(list(found), False) if unread else None
        return Resolved(matches, not unread)
    return Resolved(list(found), not unread and not _defined_elsewhere(scope, name))


def _defined_elsewhere(scope: Scope, name: str) -> bool:
    """Whether a decorated method of the workspace has this name (a property, a cached property), so an object that is not a
    model may answer to it with something that has `create` and `add` of its own. A plain method or a function has no such
    methods to call, and a field of another model is a value."""
    context = scope.reading.context
    decorated = context.decorators()
    return any(symbol in decorated for (symbol,) in context.db.execute(
        f"SELECT symbol FROM {context.sym_view} WHERE symbol_kind = 'method' AND symbol LIKE ?", ("%." + name,)))


def _saves_each_object(call: ast.Call) -> bool:
    """Whether a reverse foreign key manager's `add`, `remove`, `clear` or `set` can pass `bulk=False`: it names `bulk` as
    anything but `True`, or passes `**options` that may hold it."""
    for keyword in call.keywords:
        if keyword.arg is None:
            return True
        if keyword.arg == "bulk":
            return not (isinstance(keyword.value, ast.Constant) and keyword.value.value is True)
    return False


def related_plans(scope: Scope, owner, name: str, method: str, call: ast.Call) -> List[Plan]:
    """The sends of `owner.<name>.<method>(...)` for a call of a related manager's own method."""
    resolved = resolve(scope, owner, name)
    if resolved is None:
        return []
    graph = scope.models.graph
    accessors, settled = resolved
    foreign = [a for a in accessors if a.manager == FOREIGN_KEY_MANAGER]
    many = [a for a in accessors if a.manager != FOREIGN_KEY_MANAGER]
    listed = sorted({a.listed for a in accessors if a.listed is not None})
    plans: List[Plan] = []
    if method in SAVING_METHODS:
        plans.append(_plan(SAVE_SIGNALS, listed, settled, "or the models of the other relations of that name"))
    elif method in RELATION_CHANGES and foreign and _saves_each_object(call):
        members = sorted({member for a in foreign if a.listed is not None for member in graph.family(a.listed)})
        plans.append(_plan(SAVE_SIGNALS, members, settled, "or a subclass, or the models of the other relations of that name"))
    if many and (method in SAVING_METHODS or method in RELATION_CHANGES):
        keys = [graph.through_key(a.relation.owner, a.relation.field) for a in many]
        plans.append(Plan(M2M_CHANGED, None if None in keys or not settled else sorted(set(keys)),
                          f"{many[0].relation.owner}.{many[0].relation.field}.through", "or the through model of another relation"))
    return plans


def _plan(signals: Tuple[str, ...], models: List[str], settled: bool, description: str) -> Plan:
    return Plan(signals, models if settled and models else None, models[0] if models else "", description)


def related_delete_plan(scope: Scope, target) -> Optional[Plan]:
    """The delete signals of `owner.<name>.all().delete()` (through the queryset steps of `QUERYSET_STEPS`): the listed model
    and the models that cascade from it."""
    target, steps = queryset_base(target)
    if not steps or not isinstance(target, ast.Attribute):
        return None
    resolved = resolve(scope, target.value, target.attr)
    if resolved is None:
        return None
    graph = scope.models.graph
    sets = [graph.cascade(a.listed) if a.listed is not None else None for a in resolved.accessors]
    if not resolved.settled or any(found is None for found in sets):
        return Plan(DELETE_SIGNALS, None, "", "")
    members = sorted(set().union(*sets))
    return Plan(DELETE_SIGNALS, members, resolved.accessors[0].listed, "and the models that cascade from it")
