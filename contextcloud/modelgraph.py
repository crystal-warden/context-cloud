"""The workspace's models as their class bodies declare them: which fields relate models, which classes a model's own class
stands for, and which models a delete reaches.

Django sends `pre_delete` and `post_delete` for every model whose rows a delete removes, and a `ForeignKey` or `OneToOneField`
with `on_delete=models.CASCADE` makes the rows that point at a deleted row go with it. The sender of those signals is each
model's class, so a receiver for one of them can run when a model other than the one the call names is deleted. This module
follows the cascades through the workspace's models so the pairing can drop a receiver only when the whole set of deleted models
is known. It also gives the through model that a `ManyToManyField` sends `m2m_changed` with, and the workspace classes an
instance of a model's class may belong to (`family`), since `self.save()` sends with `type(self)`.

Nothing here imports or runs the code. A relation that cannot be read poisons what it can touch and never reads as no relation:

- a field call that is not one of Django's relation fields but resolves to a workspace class built on one, or is a
  `GenericRelation`, or a relation whose target is not a class, a string or `self` or `settings.AUTH_USER_MODEL`, makes every
  cascade unknown (`unreadable`),
- a relation to a known model whose `on_delete` is not one of Django's own names (a function, `SET(...)`, `RESTRICT`) makes the
  cascades that reach that model unknown,
- a model with a model of the workspace as a base that is not abstract (multi table inheritance and proxies, where Django deletes
  the parent rows and the child rows together) is unknown, and so is that base,
- a target that names a model of no workspace app and no installed app is left out, since a workspace model's delete does not
  depend on it.

The models of the installed packages (installedmodels.py) are part of the graph when every installed app can be read. Then a
workspace model's delete includes the package models that point at it with a literal cascade, a package's `User` has a known
cascade, and a relation read from a package that cannot be understood (a field class the reader does not know, a
`GenericRelation`, a target it cannot name) takes the packages out of the graph again. A package model then has no known cascade
and a workspace model's cascade is the one the workspace's own relations give.
"""
from __future__ import annotations

import ast
import re
from typing import Dict, FrozenSet, List, NamedTuple, Optional, Set, Tuple

from contextcloud.entryreading import FUNCTIONS, Reading
from contextcloud.installedmodels import InstalledModels

RELATION = re.compile(r"django\.db\.models(\.\w+)*\.(ForeignKey|OneToOneField)$")
MANY_TO_MANY = re.compile(r"django\.db\.models(\.\w+)*\.ManyToManyField$")
RELATION_BASE = re.compile(r"django\.db\.models(\.\w+)*\.(ForeignKey|OneToOneField|ForeignObject)$")
GENERIC_RELATION = re.compile(r"django\.contrib\.contenttypes(\.\w+)*\.GenericRelation$")
ON_DELETE = re.compile(r"django\.db\.models(\.\w+)*\.(CASCADE|PROTECT|SET_NULL|SET_DEFAULT|DO_NOTHING)$")
AUTH_USER_SETTING = "django.conf.settings.AUTH_USER_MODEL"
AUTH_USER_BASE = "django.contrib.auth.base_user.AbstractBaseUser"
THROUGH = "through"
CASCADE = "CASCADE"
Field = NamedTuple("Field", [("name", str), ("owner", str), ("module", str), ("call", ast.Call)])


class ModelGraph:
    """The relations of the workspace's models, read once per run."""

    def __init__(self, reading: Reading, models) -> None:
        self.reading, self.models = reading, models
        self._fields: Dict[str, Dict[str, Optional[Field]]] = {}
        self._cascades: Optional[Dict[str, List[Tuple[str, bool]]]] = None
        # the relations whose source is a model of an installed package, used only when every installed app is read
        self._outside_cascades: Dict[str, List[Tuple[str, bool]]] = {}
        self._poisoned: Set[str] = set()
        self._outside_poisoned: Set[str] = set()
        self._unreadable = False
        self._outside_unread = False
        self._installed: Optional[InstalledModels] = None
        self._models: Optional[List[str]] = None
        self._families: Dict[str, List[str]] = {}

    # -- classes
    def _all(self) -> List[str]:
        if self._models is None:
            self._models = [cls for cls in sorted(self.reading.context.classes) if self.models.is_model(cls)]
        return self._models

    def installed(self) -> InstalledModels:
        if self._installed is None:
            self._installed = InstalledModels(self.reading)
        return self._installed

    def _outside_models(self) -> List[str]:
        return self.installed().classes or []

    def known_models(self) -> List[str]:
        """Every model class whose cascade this graph can give: the workspace's, and the installed packages' when they are all
        read and none of their relations is beyond the reader."""
        self._ensure_built()
        return sorted({*self._all(), *(self._outside_models() if self._outside_read() else [])})

    def _outside_read(self) -> bool:
        return self.installed().classes is not None and not self._outside_unread

    def _ensure_built(self) -> None:
        if self._cascades is None:
            self._cascades = self._build()

    def _meta_flag(self, cls: str, name: str) -> Optional[bool]:
        """What the body of `cls` assigns to `name` in its `Meta`: True or False when it is that literal or a test of
        `settings.INSTALLED_APPS` that every settings module answers the same way, None when it is something else, and False when
        `Meta` does not assign it."""
        located = self.reading.outside.class_def(cls)
        if located is None:
            return False
        for statement in located[2].body:
            if isinstance(statement, ast.ClassDef) and statement.name == "Meta":
                for item in statement.body:
                    if isinstance(item, ast.Assign) and len(item.targets) == 1 and isinstance(item.targets[0], ast.Name) \
                            and item.targets[0].id == name:
                        if isinstance(item.value, ast.Constant) and isinstance(item.value.value, bool):
                            return item.value.value
                        return self.installed().listed(located[0], item.value)
        return False

    def is_abstract(self, cls: str) -> bool:
        return self._meta_flag(cls, "abstract") is True

    def _is_proxy(self, cls: str) -> Optional[bool]:
        """Whether `cls` is a proxy of its base model (`proxy = True`), which has the rows and the relations of the base and
        no relation of its own; None when `proxy` is not a literal."""
        return self._meta_flag(cls, "proxy")

    def family(self, cls: str) -> List[str]:
        """`cls` and every workspace model whose order holds it: the classes `type(self)` can be inside a method of `cls`."""
        if cls not in self._families:
            self._families[cls] = [cls, *[other for other in self._all() if other != cls and cls in (self.reading.chain(other) or [])]]
        return self._families[cls]

    # -- fields
    def fields(self, cls: str) -> Dict[str, Optional[Field]]:
        """The call each plain `name = Call(...)` of the bodies along the order of `cls` assigns, nearest class first. A name that a body assigns more than once reads None."""
        if cls not in self._fields:
            found: Dict[str, Optional[Field]] = {}
            for owner in self.reading.chain(cls) or [cls]:
                located = self.reading.outside.class_def(owner) if self._has_fields(owner) else None
                if located is None:
                    continue
                counts: Dict[str, int] = {}
                here: Dict[str, Field] = {}
                for statement in located[2].body:
                    if isinstance(statement, (ast.Assign, ast.AnnAssign)):
                        targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
                        for target in targets:
                            if isinstance(target, ast.Name):
                                counts[target.id] = counts.get(target.id, 0) + 1
                                if isinstance(statement.value, ast.Call) and len(targets) == 1:
                                    here[target.id] = Field(target.id, owner, located[0], statement.value)
                    elif isinstance(statement, FUNCTIONS) or isinstance(statement, ast.ClassDef):
                        counts[statement.name] = counts.get(statement.name, 0) + 1
                for name, count in counts.items():
                    if name not in found:
                        found[name] = here.get(name) if count == 1 else None
            self._fields[cls] = found
        return self._fields[cls]

    def _has_fields(self, owner: str) -> bool:
        """Whether the body of `owner` is read for fields: a workspace class or a class of a package, and never Django's own
        `Model` and its bases."""
        return owner in self.reading.context.classes or not owner.startswith(("django.db.models.", "builtins."))

    def _call_name(self, field: Field) -> Optional[str]:
        return self.reading.outside.dotted_name(field.module, field.call.func)

    def many_to_many(self, cls: str, name: str) -> Optional[Field]:
        field = self.fields(cls).get(name)
        found = self._call_name(field) if field is not None else None
        return field if found is not None and MANY_TO_MANY.match(found) else None

    # -- the through model of a many to many field
    def through_key(self, cls: str, name: str) -> Optional[str]:
        """The sender of `m2m_changed` for `cls.<name>`: the class a literal `through=` names, or the auto created model, named
        `<model>.<field>.through` where the field is declared (the class that declares it, unless that one is abstract)."""
        field = self.many_to_many(cls, name)
        if field is None:
            return None
        explicit = next((k.value for k in field.call.keywords if k.arg == THROUGH), None)
        if explicit is not None:
            return self._model_named(explicit, field.module, field.owner)
        home = cls if self.is_abstract(field.owner) else field.owner
        return f"{home}.{name}.{THROUGH}"

    # -- cascades
    def _model_named(self, expr, module: str, owner: str) -> Optional[str]:
        """The one model `expr` names in a field's arguments, a workspace model or an installed package's: a class, `"self"`,
        `"Name"` or `"label.Name"`. A bare name is a model of the same app as the class that holds the field."""
        if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
            text = expr.value
            if text == "self":
                return owner
            label, _dot, name = text.rpartition(".")
            installed = self.installed()
            if label:
                found = [*self.models.candidates(name, label), *installed.candidates(name, label)]
            elif owner in installed.placement:
                found = installed.candidates(name, package=installed.placement[owner][0])
            else:
                home = re.match(r"(.+?)\.models(?:\.|$)", module)
                found = self.models.candidates(name, package=home.group(1) if home else None)
            if len(found) != 1:
                return None
            names_other = installed.names_other_app(found[0]) if found[0] in installed.placement else self.models._names_other_app(found[0])
            return None if names_other else found[0]
        key = self.reading.class_key(self.reading.canonical(module, expr))
        return key if key is not None and self.models.is_model(key) else None

    def _target(self, field: Field, owner_model: str) -> Tuple[Optional[List[str]], bool]:
        """(the models the relation points at, whether the target was read). A target no known model can be is read and empty."""
        call = field.call
        expr = call.args[0] if call.args else next((k.value for k in call.keywords if k.arg == "to"), None)
        if expr is None:
            return None, False
        if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
            text = expr.value
            if text == "self":
                return [owner_model], True
            found = self._model_named(expr, field.module, owner_model)
            if found is not None:
                return [found], True
            label, _dot, name = text.rpartition(".")
            return ([], True) if not [*self.models.candidates(name, label or None), *self.installed().candidates(name, label or None)] \
                else (None, False)
        if self.reading.outside.dotted_name(field.module, expr) == AUTH_USER_SETTING:
            users = [*self._all(), *self._outside_models()]
            return [cls for cls in users if AUTH_USER_BASE in (self.reading.chain(cls) or []) and not self.is_abstract(cls)], True
        found = self._model_named(expr, field.module, owner_model)
        if found is not None:
            return [found], True
        dotted = self.reading.canonical(field.module, expr)
        return ([], True) if dotted is not None and self._is_package_model(dotted) else (None, False)

    def _is_package_model(self, dotted: str) -> bool:
        """Whether `dotted` is a class outside the workspace (a package's model), which no workspace delete depends on."""
        return dotted not in self.reading.context.classes and self.reading.outside.class_def(dotted) is not None

    def _on_delete(self, field: Field) -> Optional[str]:
        call = field.call
        expr = next((k.value for k in call.keywords if k.arg == "on_delete"), call.args[1] if len(call.args) > 1 else None)
        found = self.reading.outside.dotted_name(field.module, expr) if expr is not None else None
        match = ON_DELETE.match(found) if found else None
        return match.group(2) if match else None

    def _build(self) -> Dict[str, List[Tuple[str, bool]]]:
        """target model -> [(source model, cascades)] for the relations of workspace models, where `cascades` False means the
        relation's `on_delete` is not read. The relations of installed packages' models go to `_outside_cascades`."""
        incoming: Dict[str, List[Tuple[str, bool]]] = {}
        workspace = self._all()
        outside = self._outside_models()
        for cls in [*workspace, *outside]:
            for base in (self.reading.chain(cls) or [])[1:]:
                if (base in self.reading.context.classes or base in outside) and self.models.is_model(base) and not self.is_abstract(base):
                    # a proxy leaves its base as it is, any other concrete base is a parent table Django deletes with the child
                    for member in (cls,) if self._is_proxy(cls) is True else (cls, base):
                        (self._poisoned if member in self.reading.context.classes else self._outside_poisoned).add(member)
        for cls in [*workspace, *outside]:
            if self.is_abstract(cls) or self._is_proxy(cls) is True:
                continue
            from_workspace = cls in self.reading.context.classes
            edges = incoming if from_workspace else self._outside_cascades
            for field in self.fields(cls).values():
                if field is None:
                    continue
                name = self._call_name(field)
                if name is not None and GENERIC_RELATION.match(name):
                    self._give_up(from_workspace)
                if name is not None and MANY_TO_MANY.match(name):
                    continue            # the rows of an auto created through model go with no signal, an explicit one has its own keys
                if name is None or not RELATION.match(name):
                    line = self.reading.chain(self.reading.class_key(self.reading.canonical(field.module, field.call.func)) or "") or []
                    if any(RELATION_BASE.match(base) for base in line):
                        self._give_up(from_workspace)
                    continue
                targets, read = self._target(field, cls)
                if not read:
                    self._give_up(from_workspace)
                    continue
                behavior = self._on_delete(field)
                for target in targets or []:
                    if behavior == CASCADE:
                        edges.setdefault(target, []).append((cls, True))
                    elif behavior is None:
                        edges.setdefault(target, []).append((cls, False))
        return incoming

    def _give_up(self, from_workspace: bool) -> None:
        """A relation the reader cannot follow. In the workspace it makes every cascade unknown, in a package it takes the
        packages' models out of the graph."""
        if from_workspace:
            self._unreadable = True
        else:
            self._outside_unread = True

    def cascade(self, model: str) -> Optional[FrozenSet[str]]:
        """The models whose rows a delete of `model` removes and sends signals for, `model` among them, or None when the set is
        not known. A model of an installed package is known only when every installed app is read (installedmodels.py), since
        models of other packages and a project's `settings.AUTH_USER_MODEL` relations point at it."""
        self._ensure_built()
        with_packages = self._outside_read()
        if self._unreadable or not (model in self.reading.context.classes or (with_packages and model in self._outside_models())):
            return None            # a package's model has relations from other packages' models that the text does not show
        seen = {model}
        pending = [model]
        while pending:
            current = pending.pop()
            if current in self._poisoned or (with_packages and current in self._outside_poisoned):
                return None
            for source, cascades in [*self._cascades.get(current, ()), *(self._outside_cascades.get(current, ()) if with_packages else ())]:
                if not cascades:
                    return None
                if source not in seen:
                    seen.add(source)
                    pending.append(source)
        return frozenset(seen)

    def cascade_of_family(self, cls: str) -> Optional[FrozenSet[str]]:
        """The union of `cascade` over `cls` and every workspace model below it, which a delete inside a method of `cls` may
        send for. None when one is not known."""
        union: Set[str] = set()
        for member in self.family(cls):
            if self.is_abstract(member):
                continue
            found = self.cascade(member)
            if found is None:
                return None
            union |= found
        return frozenset(union) if union else None
