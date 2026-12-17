"""A call through a relation that a model names by a bare string, which Django and Jedi read in different places.

`target = models.ForeignKey("Employer")` names a model without an app label. Django resolves such a name against the app of
the model the field ends up on: the model that declares it, or for the field of an abstract base each concrete model that
inherits it, and for a proxy the concrete model it stands for. So an abstract base's field is a relation to `shared.Employer`
on a model of the `shared` app and to `catalog.Employer` on a model of the `catalog` app, and a concrete model's field is read
in its own app by every child of it, a child in another app and a proxy included. Jedi's Django plugin reads the string in the
module of the class the attribute is read from (the class Jedi types the object as), through the names that module binds. Inside
a method of the abstract base that is the base's module. For `tiger.keeper` with `Tiger(Creature)` in another app it is
`Tiger`'s module, which may bind `Keeper` to its own app's model, and for a model whose module imports another app's `Keeper`
it is that import, where Django reads the model of the holder's own app.

This pass runs after certification and the passes of `unwrap` (`store.certify_full` and `incremental.State.certify` call
`apply`). It reads each model class of the workspace that assigns a `ForeignKey`, `OneToOneField` or `ManyToManyField` whose
target is a string with no dot and is not `"self"`. For each class that may be the one Jedi types an object as (the model and
every class below it), it compares the class Jedi reads the string as in that class's module with the model Django reads it as
for every concrete class that object may be an instance of (the class and every class below it): the one model of that name in
the app of the class that holds the field. They differ when Django reads another model or none, and then a certain call whose
callee is read through that attribute of the first parameter (`self.target.describe`, `self.target.items.all`) in a method of
the class or of a class below it becomes unknown. A class that declares the attribute again is not read for that attribute. The
note names the attribute, the model that declares it, the classes Jedi reads, and the first class for which Django reads another
model. A string with a dot (`"app.Employer"`) is not read by Jedi's plugin, so such a call is not certain to begin with. A
relation named by the class itself (`ForeignKey(Employer)`) is read where it is written, which is the same for every heir.

The same question is asked of any other call that reaches a method of a class Jedi reads the string as where Django reads
another, through an attribute of that name. Jedi's answer there is the class it read in the module, and an object read through
the relation is of the class Django reads. That covers the relation read through any object of the model's type
(`other.target.describe()` with another parameter, a local, a queryset result), and a receiver that is a name, an element or a
call result, such as `target = self.target` and then `target.describe()`, or a tuple or loop variable. The call stays certain when
the receiver is shown to be made from the class (`Employer().describe()`), when the class is named directly
(`Employer.describe(obj)`) and when it is read through an attribute that is no bare string relation whose readings differ
(`self.employer.describe()`). A row with this pass's note that no longer qualifies goes back as `djangoruntime.restored_row` says.
"""
from __future__ import annotations

import ast
import json
import re
import sqlite3
from typing import Dict, NamedTuple, Optional, Tuple

from contextcloud import djangoruntime, relatedmanagers, unwrap

NOTE = "relation:"
RELATION_MAKERS = frozenset((
    "django.db.models.ForeignKey", "django.db.models.fields.related.ForeignKey", "django.db.models.OneToOneField",
    "django.db.models.fields.related.OneToOneField", "django.db.models.ManyToManyField",
    "django.db.models.fields.related.ManyToManyField"))
RELATION_CLASSES = ("django.db.models.fields.related.ForeignKey", "django.db.models.fields.related.OneToOneField",
                    "django.db.models.fields.related.ManyToManyField")
SELECT = ("SELECT rowid, file, name, subject, raw_target, raw_module, raw_resolution, " + ", ".join(unwrap.COLUMNS)
          + ", via, via_binding FROM edges WHERE tier = ? AND kind = 'calls' AND name LIKE '%.%' AND "
          "(resolution = 'semantic' OR note LIKE ?)")


def has_relations(db: sqlite3.Connection, tier: str) -> bool:
    """The cheap test before anything is read: whether any call in the workspace makes a relation field."""
    return db.execute("SELECT 1 FROM edges WHERE tier = ? AND kind = 'calls' AND raw_target IN (?, ?, ?) LIMIT 1",
                      (tier, *RELATION_CLASSES)).fetchone() is not None


class BareRelations:
    """For each model that names a model by a bare string, where Jedi's reading of the string and Django's differ: the
    classes Jedi reads the string as, by attribute, with the first class below the model for which they differ."""

    def __init__(self, context: unwrap._Context) -> None:
        self.context = context
        self.fields: Dict[str, Dict[str, str]] = {}        # model -> attribute -> the bare string it names
        # a class Jedi reads a string as that Django does not, or one it inherits from -> attribute -> the difference
        self.named: Dict[str, Dict[str, Difference]] = {}
        self.read_as: Dict[str, set] = {}                  # a class Jedi reads a string as, where they differ -> the strings
        self.by_class: Dict[str, Dict[str, str]] = {}      # model -> attribute -> string, for the models with a difference
        self._binding: Dict[Tuple[str, str], bool] = {}
        self._below: Optional[Dict[str, set]] = None
        self._abstract_models: Dict[str, bool] = {}
        self._named: Dict[str, list] = {}
        self._seen: Dict[Tuple[str, str, str, str], Optional[Difference]] = {}
        self._read()

    def _read(self) -> None:
        context = self.context
        root = context.meta.get("root")
        if not root:
            return
        files = [row[0] for row in context.db.execute(
            "SELECT DISTINCT file FROM edges WHERE tier = ? AND kind = 'calls' AND raw_target IN (?, ?, ?)",
            (context.tier, *RELATION_CLASSES))]
        nodes: Dict[str, tuple] = {}
        relatedmanagers._read_classes(context, root, files, nodes)
        for symbol, (module, _file, node) in sorted(nodes.items()):
            if unwrap.MODEL not in (context.mro(symbol) or ()):
                continue
            bare = dict(self._bare_fields(module, node))
            if bare:
                self.fields[symbol] = bare
        for symbol, bare in sorted(self.fields.items()):
            for attribute, text in sorted(bare.items()):
                for reader in sorted({symbol, *self.below(symbol)}):
                    found = self.difference(symbol, attribute, text, reader)
                    if found is None:
                        continue
                    self.by_class.setdefault(symbol, {})[attribute] = text
                    for read in found.jedi:
                        self.read_as.setdefault(read, set()).add(text)
                        for owner in context.mro(read) or [read]:
                            self.named.setdefault(owner, {}).setdefault(attribute, found)

    # -- the classes below a model, and whether a model is abstract
    def below(self, cls: str) -> set:
        if self._below is None:
            self._below = {}
            for other in self.context.classes:
                for above in (self.context.mro(other) or ())[1:]:
                    self._below.setdefault(above, set()).add(other)
        return self._below.get(cls, set())

    def meta_value(self, cls: str, name: str):
        """What `Meta.<name>` is for a model, as Django reads it: the value its own `Meta` body assigns, or its `Meta` bases do
        (`class Meta(BaseMeta)`), else for a class with no `Meta` of its own the value of the abstract model it inherits the
        `Meta` of; None when nothing assigns it, UNREAD when what assigns it is not a literal or a base cannot be read."""
        located = self.context.outside.class_def(cls) if cls in self.context.classes else None
        if located is None:
            return UNREAD
        meta = next((n for n in located[2].body if isinstance(n, ast.ClassDef) and n.name == "Meta"), None)
        if meta is not None:
            return self._meta_chain(located[0], meta, name, 0)
        if name == "abstract":
            return None      # Django makes the child of an abstract model concrete unless its own `Meta` says otherwise
        for base in (self.context.mro(cls) or [cls])[1:]:
            if base in self.context.classes and unwrap.MODEL in (self.context.mro(base) or ()) and self.abstract(base):
                return self.meta_value(base, name)
        return None

    def _meta_chain(self, module: str, meta: ast.ClassDef, name: str, depth: int):
        for statement in meta.body:
            if isinstance(statement, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in statement.targets):
                value = statement.value
                return value.value if isinstance(value, ast.Constant) and isinstance(value.value, (bool, str)) else UNREAD
        for base in meta.bases:
            dotted = self.context.outside.dotted_name(module, base) if depth < 6 else None
            located = self.context.outside.class_def(dotted) if dotted else None
            if located is None:
                return UNREAD
            found = self._meta_chain(located[0], located[2], name, depth + 1)
            if found is not None:
                return found
        return None

    def abstract(self, cls: str) -> bool:
        """Whether a model's `Meta` makes it abstract, or says something this reader does not follow."""
        if cls not in self._abstract_models:
            self._abstract_models[cls] = False
            value = self.meta_value(cls, "abstract")
            self._abstract_models[cls] = value is UNREAD or value is True
        return self._abstract_models[cls]

    def app_label(self, cls: str) -> Optional[str]:
        """The label of the app a model is registered in: its `Meta.app_label`, else the last name of the package that holds its
        models module. None when `Meta.app_label` is not a literal."""
        value = self.meta_value(cls, "app_label")
        if value is UNREAD:
            return None
        if isinstance(value, str):
            return value
        parts = cls.rsplit(".", 1)[0].split(".")
        return ".".join(parts[:parts.index("models")] if "models" in parts else parts[:-1]).rsplit(".", 1)[-1]

    def declares(self, cls: str, attribute: str) -> bool:
        """Whether the body of a class assigns the attribute itself."""
        located = self.context.outside.class_def(cls) if cls in self.context.classes else None
        if located is None:
            return False
        for statement in located[2].body:
            targets = statement.targets if isinstance(statement, ast.Assign) else [getattr(statement, "target", None)]
            if any(isinstance(t, ast.Name) and t.id == attribute for t in targets):
                return True
        return False

    # -- the two readings of a string
    def holder_of(self, runtime: str, base: str, attribute: str) -> Optional[str]:
        """The model whose table holds the field `base` declares, for an object of the class `runtime`: `base` when it is not
        abstract, else the model nearest `base` in the order of `runtime` that is not abstract, whose app each copy of an
        abstract base's field is read in. None when the order is not known, `runtime` is abstract or a class between them
        declares the attribute again."""
        order = [c for c in (self.context.mro(runtime) or ()) if base in (self.context.mro(c) or ())]
        if not order or self.abstract(runtime) or any(self.declares(c, attribute) for c in order if c != base):
            return None
        for cls in reversed(order):
            if not self.abstract(cls):
                return cls
        return None

    def resolved(self, holder: str, text: str) -> Optional[str]:
        """The model Django reads a bare string as for a field held by `holder`: the one concrete or proxy model of that name
        registered in the holder's app, None when there is none, several, or the holder's app is not known."""
        label = self.app_label(holder)
        if label is None:
            return None
        found = [c for c in self.models_named(text) if not self.abstract(c) and self.app_label(c) == label]
        return found[0] if len(found) == 1 else None

    def models_named(self, text: str) -> list:
        """The model classes of the workspace called `text`."""
        if text not in self._named:
            self._named[text] = sorted(c for c in self.context.classes if c.rsplit(".", 1)[-1] == text
                                       and unwrap.MODEL in (self.context.mro(c) or ()))
        return self._named[text]

    def difference(self, base: str, attribute: str, text: str, reader: str) -> Optional["Difference"]:
        """Where Jedi's reading of the string differs from Django's, for the attribute `base` declares, read through an object
        Jedi types as `reader` (the module of `reader` is where Jedi reads the name): the first class `reader` or one below it
        that Django resolves to another model, or to none. None when Jedi reads no class or every object resolves as Jedi
        reads."""
        key = (base, attribute, text, reader)
        if key not in self._seen:
            self._seen[key] = None
            jedi = self._read_as(reader.rsplit(".", 1)[0], text)
            if jedi:
                for runtime in sorted({reader, *self.below(reader)}):
                    holder = self.holder_of(runtime, base, attribute)
                    if holder is None:
                        continue
                    django = self.resolved(holder, text)
                    if django is None or django not in jedi:
                        self._seen[key] = Difference(base, text, runtime, django, tuple(jedi))
                        break
        return self._seen[key]

    def another_binds(self, text: str, method: str) -> bool:
        """Whether a class of the workspace named `text` that Jedi does not read the string as defines `method` itself."""
        key = (text, method)
        if key not in self._binding:
            like = "%." + text + "." + method
            self._binding[key] = any(
                owner.rsplit(".", 1)[-1] == text and owner in self.context.classes and owner not in self.read_as
                for owner in (symbol.rsplit(".", 1)[0] for (symbol,) in self.context.db.execute(
                    f"SELECT DISTINCT symbol FROM {self.context.sym_view} WHERE symbol LIKE ?", (like,))))
        return self._binding[key]

    def _read_as(self, module: str, text: str):
        """The classes Jedi reads a bare string as in the module of the class the attribute is read from: the class the name is
        bound to there, or every class of the workspace with that name when the name is not bound once."""
        bound = self.context.outside.dotted_name(module, ast.Name(id=text))
        if bound in self.context.classes:
            return [bound]
        return sorted(c for c in self.context.classes if c.rsplit(".", 1)[-1] == text) if bound is None else []

    def _bare_fields(self, module: str, node: ast.ClassDef):
        for stmt in node.body:
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
                name, call = stmt.targets[0].id, stmt.value
            elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.value is not None:
                name, call = stmt.target.id, stmt.value
            else:
                continue
            if not isinstance(call, ast.Call) or self.context.outside.dotted_name(module, call.func) not in RELATION_MAKERS:
                continue
            target = call.args[0] if call.args else next((k.value for k in call.keywords if k.arg == "to"), None)
            if isinstance(target, ast.Constant) and isinstance(target.value, str) and "." not in target.value \
                    and target.value != "self":
                yield name, target.value

    def attributes(self) -> set:
        """The names of the bare string relations whose reading differs for some class."""
        return {attribute for found in self.by_class.values() for attribute in found}

    def reaching(self, cls: str) -> Dict[str, "Difference"]:
        """The bare attributes a method of `cls` reads through `self` where the two readings differ for an object of `cls` or
        of a class below it: attribute -> the difference."""
        found: Dict[str, Difference] = {}
        for ancestor in reversed(self.context.mro(cls) or [cls]):
            for attribute, text in self.fields.get(ancestor, {}).items():
                difference = self.difference(ancestor, attribute, text, cls)
                if difference is not None:
                    found[attribute] = difference
        return found


UNREAD = object()      # a `Meta` value that is not a literal, or a `Meta` base that cannot be read


class Difference(NamedTuple):
    """A bare string relation that Jedi and Django read differently: the model that declares it, the string, the first class
    whose objects Django reads it for differently, the model Django reads (None when none or several), and the classes Jedi
    reads."""
    base: str
    text: str
    runtime: str
    django: Optional[str]
    jedi: tuple


def apply(db: sqlite3.Connection, tier: str) -> Dict[str, int]:
    """Run the pass over `tier`; the counts of rows by what they were made."""
    if not has_relations(db, tier):
        return {}
    meta = dict(db.execute("SELECT key, value FROM meta"))
    if not meta.get("root"):
        return {}
    context = unwrap._Context(db, tier, meta["root"])
    facts = BareRelations(context)
    rows = db.execute(SELECT, (tier, NOTE + "%")).fetchall()
    counts: Dict[str, int] = {}
    writes, files = [], set()
    for rowid, file, name, subject, raw, raw_module, raw_resolution, *current in rows:
        via, via_binding = current[-2:]
        current = tuple(current[:-2])
        owned = bool(current[4] and current[4].startswith(NOTE))
        answer = _answer(context, facts, name, subject, raw, raw_module, raw_resolution, via, via_binding) if (
            raw_resolution == "semantic" and raw) else None
        if answer is None:
            if not owned:
                continue
            answer = djangoruntime.restored_row(raw, raw_module, raw_resolution)
        kind, values = answer
        counts[kind] = counts.get(kind, 0) + 1
        if tuple(values) != current:
            writes.append((*values, rowid))
            files.add(file)
    if writes:
        with db:
            db.executemany(unwrap.UPDATE, writes)
        from contextcloud import incremental
        state = incremental.state_of(db, tier)
        if state is not None and state.changed_files is not None:
            state.changed_files |= files
    return counts


def _answer(context: unwrap._Context, facts: BareRelations, name: str,
            subject: Optional[str], raw: str, raw_module: Optional[str], raw_resolution: str,
            via: Optional[str] = None, via_binding: Optional[str] = None):
    """The row of a call read through a relation of a model that names its target by a bare string, else None."""
    if not facts.by_class:
        return None
    return (_first_parameter_answer(context, facts, name, subject, raw)
            or _any_receiver_answer(facts, name, raw, via, via_binding))


def _row(raw: str, note: str):
    return "unknown", (None, None, "unknown", json.dumps([raw]), note, None, None, None, None)


def _first_parameter_answer(context, facts, name, subject, raw):
    """A call read through an attribute of the first parameter of a method of the model or of a class below it."""
    if not subject or "." not in name:
        return None
    cls = subject.rsplit(".", 1)[0]
    if cls not in context.classes:
        return None
    first = context.first_parameter(subject)
    if not first or not name.startswith(first + "."):
        return None
    attribute = re.match(r"([A-Za-z_]\w*)", name[len(first) + 1:])
    if attribute is None:
        return None
    found = facts.reaching(cls).get(attribute.group(1))
    if found is None:
        return None
    return _row(raw, f"{NOTE} raw {raw}; {attribute.group(1)} is a relation of the model {found.base} to \"{found.text}\", "
                     + _readings(found))


def _readings(found: "Difference") -> str:
    """The two readings of a string in words: Jedi's class, and what Django makes of it for the first class that differs."""
    return (f"which Jedi reads as {', '.join(found.jedi)} and Django resolves in the app of the model that holds the field, "
            f"for {found.runtime} as {found.django or 'no one model'}")


def _any_receiver_answer(facts, name, raw, via, via_binding):
    """A call that reaches a method of a class Jedi reads a bare string as where Django reads another, on a receiver that is
    not shown to be made from that class or to be the class itself."""
    owner, _, method = raw.rpartition(".")
    found = facts.named.get(owner)
    if found is None or name.rsplit(".", 1)[-1] != method:
        return None
    short = owner.rsplit(".", 1)[-1]
    parts = name.split(".")
    if len(parts) > 2 and parts[-2].isidentifier():
        difference = found.get(parts[-2])
        if difference is None:
            return None      # read through another attribute (`self.employer.describe()`), which is not this bare string relation
    else:
        difference = found[sorted(found)[0]]
    if via == "receiver_call" and via_binding and name.startswith(via_binding + "(") and via_binding.rsplit(".", 1)[-1] == short:
        return None
    if name.rsplit(".", 2)[-2:-1] == [short]:
        return None
    if owner not in facts.context.classes and not facts.another_binds(difference.text, method):
        return None      # a method of Django's `Model` or a package: the other app's class would have to define it
    return _row(raw, f"{NOTE} raw {raw}; the receiver is not shown to be a {short}, and {difference.base} names a model "
                     f"\"{difference.text}\" by a bare string, " + _readings(difference))
