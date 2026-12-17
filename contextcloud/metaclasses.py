"""Whether the first parameter of a method is an instance of the method's class, for the `overridable` rule.

`through_self` (overrides.py) takes `self` in a method of C to be an instance of C or of a class below it. A metaclass
can break that: urlman's `UrlsMetaclass` rewrites the namespace of a class and calls its methods with the model instance,
and a metaclass of a program's own may remove a method from the namespace and call it with any object. So `self` is
proved only when the class and every class above it are made by `type` or by a metaclass read to leave the namespace
alone and call no method. A class whose bases are not all known cannot be shown, and neither can a base outside the
repository that the environment scan did not read.

A metaclass is accepted when it is in `BENIGN`, or when it and every class above it bind none of `FORBIDDEN` and end in
`type` or a class of `BENIGN`. The list is by top level package and last name, since an import may reach a class by a
re-export (`django.db.models.ModelBase`). Each was read in the source of the version in use: they collect fields from the
namespace, or add a property to it, or build enum members, and call no method of the class with another object.
"""
from __future__ import annotations

from typing import Optional

from contextcloud.classfacts import UNREADABLE

BENIGN = frozenset((
    ("builtins", "type"), ("abc", "ABCMeta"), ("enum", "EnumMeta"), ("enum", "EnumType"), ("typing", "_ProtocolMeta"),
    ("django", "ModelBase"), ("django", "ChoicesType"), ("django", "ChoicesMeta"), ("django", "MediaDefiningClass"),
    ("django", "DeclarativeFieldsMetaclass"), ("django", "ModelFormMetaclass"), ("rest_framework", "SerializerMetaclass")))
# A metaclass that binds one of these runs code when a class is made or called, which may rewrite or call anything.
FORBIDDEN = frozenset(("__new__", "__call__", "__prepare__", "__init__", "__init_subclass__"))


def _listed(name: str) -> bool:
    return (name.split(".", 1)[0], name.rsplit(".", 1)[-1]) in BENIGN


def unproved(overrides, cls: str) -> Optional[str]:
    """Why `self` in a method of `cls` may not be an instance of `cls` or of a class below it, or None when it is."""
    return overrides._memo("metaclass", cls, lambda: _unproved(overrides, cls))


def _unproved(overrides, cls: str) -> Optional[str]:
    for above in [cls, *sorted(overrides.ancestors(cls))]:
        if above in overrides.classes:
            if above in overrides.hidden or above in overrides.opaque:
                return f"{above} has bases that are not all known, so its metaclass is not"
            for text, file in (overrides.facts.metas.get(above, ()) if overrides.facts else ()):
                why = _metaclass(overrides, above, text, file)
                if why:
                    return f"{above} is made with {text}, {why}"
        else:
            why = _outside_class(overrides, above)
            if why:
                return why
    return None


def _outside_class(overrides, name: str) -> Optional[str]:
    """A class outside the repository above the class asked about: its own metaclass and those of what it inherits."""
    if name.startswith("builtins."):
        return None
    env = overrides.env
    chain = env.reach(name) if env is not None else None
    if chain is None:
        return f"{name} or a class above it is not read from the environment, so its metaclass is not shown"
    for above in chain:
        meta = env.metas.get(above)
        if meta is not None and not _outside_metaclass(env, meta):
            return f"{above} is made with {meta}, which may rewrite the namespace or call its methods"
    return None


def _outside_metaclass(env, meta: str) -> bool:
    if meta.startswith("?"):
        return False
    if _listed(meta):
        return True
    chain = env.reach(meta)
    if chain is None:
        return False
    for above in chain:
        if above.startswith("builtins."):
            if above not in ("builtins.type", "builtins.object"):
                return False
        elif not _listed(above) and env.own_names(above) & FORBIDDEN:
            return False
    return True


def _metaclass(overrides, cls: str, text: str, file: str) -> Optional[str]:
    """Why the metaclass `text` that `cls` is written with may not leave the namespace alone, or None."""
    if text == UNREADABLE:
        return "which is not a name the repository reads"
    module, scope = overrides.module_of.get(file), cls.rpartition(".")[0]
    kind, found = overrides.reader.resolve(module, scope, text)
    if kind == "class":
        for above in [found, *sorted(overrides.ancestors(found))]:
            if above in overrides.classes:
                if above in overrides.hidden or above in overrides.opaque:
                    return "whose bases are not all known"
                bound = set(overrides.members.get(above, ())) & FORBIDDEN
                if bound:
                    return f"which binds {sorted(bound)[0]}"
            elif not (above.startswith("builtins.") and above in ("builtins.type", "builtins.object")) and not _listed(above):
                env = overrides.env
                if env is None or not _outside_metaclass(env, above):
                    return f"which has the base {above}, not shown to leave the namespace alone"
        return None
    if kind == "outside":
        name = overrides.reader.outside_name(module, scope, text)
        if name is None:
            return "which is not read"
        env = overrides.env
        if _listed(name) or (env is not None and _outside_metaclass(env, name)):
            return None
        return "which is not shown to leave the namespace alone and call no method"
    return "which is not a class the repository names"
