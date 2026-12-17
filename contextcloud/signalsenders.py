"""Which receivers of a signal a send can reach, by the sender each side names.

Django runs a receiver for a send when the receiver named no sender, or named the sender the send passed. A class sender
matches only that exact class (a subclass does not match its base), and a model signal also takes a lazy string sender,
`"app_label.ModelName"`. So two literal senders that cannot be the same object drop the link, and anything else keeps it.

A sender is stored in the `route_name` column of a `signal_receiver` and a `signal_send` row, and only when the text names it
for certain. A class is stored as its dotted home (`shop.models.Order`) and a string as its text in double quotes
(`"shop.Order"`), so the two never read alike. No stored sender means no sender was named, or the one named is a value the
text does not settle (`order.__class__`, a parameter, a name bound twice), and such a side matches every other. That is what
keeps the pairing sound: a link is dropped only when both senders are proved and differ.

A send can also name a set of classes it may pass. `self.save()` inside a model's method sends with `type(self)`, which is the
class or any of its workspace subclasses, and a delete sends once for the model and again for each model that cascades from it.
Such a row stores a description in `route_name` and the classes in `may_run` as `{"senders": [...]}`. A receiver whose sender is a
class of a known model that is not in the set is dropped, a receiver whose sender is in the set is kept, and any other receiver
is kept, since a class of a package may be a subclass of a workspace model or have a cascade the text does not show. The known
models are the workspace's, and the installed packages' when every installed app is read (installedmodels.py).

A many to many field sends `m2m_changed` with its through model. A sender key `shop.models.Item.tags.through` stands for the
model Django builds for `Item.tags`, and a through model the field names is the class itself.

`dispatch_uid` only names a connection, it never selects one, so it plays no part here.
"""
from __future__ import annotations

import ast
import json
from typing import Iterable, Optional, Sequence, Tuple

from contextcloud.signalscope import Scope


def literal(scope: Scope, expr) -> Optional[str]:
    """The stored form of the sender `expr` names, or None when it is not a string or a class the text settles."""
    if expr is None:
        return None
    if isinstance(expr, ast.Constant):
        return json.dumps(expr.value) if isinstance(expr.value, str) else None
    if isinstance(expr, ast.Attribute) and expr.attr == "through" and isinstance(expr.value, ast.Attribute):
        model = scope.model_class(expr.value.value)
        return scope.models.graph.through_key(model, expr.value.attr) if model is not None else None
    return scope.class_key(expr)


def _is_string(stored: str) -> bool:
    return stored.startswith('"')


def _is_through(stored: str) -> bool:
    return stored.endswith(".through")


def set_fields(senders: Iterable[str], base: str, description: str) -> Tuple[Optional[str], Optional[dict]]:
    """(`route_name`, `may_run`) of a send row that may pass any of `senders`. One sender is the plain stored class. `base` is
    the class the text names and `description` finishes the sentence about the rest (`"or a subclass"`)."""
    names = sorted(set(senders))
    if not names:
        return None, None
    if len(names) == 1:
        return names[0], None
    return f"{base} {description}", {"senders": names}


def _name(stored: str) -> str:
    return stored.rsplit(".", 1)[-1].lower()


def compatible_with_set(receiver_sender: Optional[str], senders: Sequence[str], models: Optional[Iterable[str]]) -> bool:
    """Whether a receiver can run for a send that passes one of `senders`. `models` is every model class whose cascade is known."""
    if receiver_sender is None or models is None:
        return True
    members = set(senders)
    workspace = set(models)
    if _is_string(receiver_sender):
        if any(_is_through(member) for member in members):
            return True
        text = json.loads(receiver_sender).rsplit(".", 1)[-1].lower()
        if text in {_name(member) for member in members}:
            return True
        return text not in {_name(model) for model in workspace}
    if receiver_sender in members:
        return True
    return not (receiver_sender in workspace or (_is_through(receiver_sender) and all(_is_through(m) for m in members)))


def compatible(receiver_sender: Optional[str], send_sender: Optional[str], senders: Optional[Sequence[str]] = None,
               models: Optional[Iterable[str]] = None) -> bool:
    """Whether a receiver registered for `receiver_sender` can run for a send that passes `send_sender`, or one of `senders`
    when the send names a set (`set_fields`)."""
    if senders:
        return compatible_with_set(receiver_sender, senders, models)
    if receiver_sender is None or send_sender is None:
        return True
    if _is_through(receiver_sender) or _is_through(send_sender):
        if _is_string(receiver_sender) or _is_string(send_sender):
            return True
        return receiver_sender == send_sender
    if _is_string(receiver_sender) and _is_string(send_sender):
        return json.loads(receiver_sender).lower() == json.loads(send_sender).lower()
    if _is_string(receiver_sender) or _is_string(send_sender):
        text, cls = (receiver_sender, send_sender) if _is_string(receiver_sender) else (send_sender, receiver_sender)
        return json.loads(text).rsplit(".", 1)[-1].lower() == cls.rsplit(".", 1)[-1].lower()
    return receiver_sender == send_sender
