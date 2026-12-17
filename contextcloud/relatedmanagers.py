"""Related managers: `topic.entry_set.order_by(...)`, a many-to-many `channel.checks.add(...)`.

Django adds a reverse accessor to the target of every `ForeignKey(T)` and `ManyToManyField(T)` when the model class is
built, and a forward accessor named after a many-to-many field. Jedi sees neither: `entry_set` is declared in no class
body, so the call has no answer (or, for a many-to-many field, a class that only Jedi's plugin stub has). `unwrap` calls
this module for those rows, and the module answers from the workspace's model classes and from Django's own source,
never importing either.

**What is read.** In each workspace file that calls `ForeignKey` or `ManyToManyField`, every module level class that is a
model and each field it assigns at class level. The target is a class name, `'self'`, a class of the same module named
by a string, or `'app.Model'`, which is read through the app registry that `getmodel` reads from INSTALLED_APPS (so
a relation read that way is never certain, as there). `related_name` is a literal string; without one the reverse
accessor is `<lowercased model name>_set`. A name ending in `+` hides the accessor, as does a symmetrical many-to-many
field to `'self'`. A `%(class)s` is the lower case name of the model the field belongs to; `%(app_label)s`, a name that is
not a literal and a `OneToOneField` (one object, not a manager) are not read as relations. The fields of an abstract base
are read once for each concrete model that inherits them, which is the model the relation is on. The manager classes Django
builds for the accessors, and the methods each defines itself, are read from
`django/db/models/fields/related_descriptors.py` in the environment.

**What runs.** A method the related manager class defines itself (`add`, `create`, `set`, a many-to-many `count`)
is that class's, spelled the way the tracer spells a closure's class: `<function>.<class>.<method>`, with no `<locals>`.
Any other method of the manager is the QuerySet method of the listed model's queryset, through the manager's generated
method, as for `Model.objects` in `unwrap`. The listed model is the model whose rows the manager returns: the model that
holds the key for a reverse accessor, the target for a forward many-to-many accessor.

**Certain, likely, unknown.**

- *certain* when the receiver's class is known (the first parameter of a method of a model, or the class Jedi infers for
  the object the accessor is read from), that class has exactly one relation by that accessor, the relation was read
  from a literal, and either the method is one the related manager defines itself or the listed model is proved to
  use the default Manager (the proof `unwrap` uses for `Model.objects`);
- *likely*, the runtime method as the candidate, when the receiver's class is not known and one relation in the
  workspace has the accessor (or several that all run the same method), when the relation came through the app registry,
  or when the listed model's manager is not proved;
- *unknown* with a note saying how far the reading got, when the accessor names a relation but the receiver or the method
  could not be tied to it: the note names the relation and the step that failed.

A call whose accessor name no relation has is left as it was.
"""
from __future__ import annotations

import ast
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from contextcloud import sourcetext
from contextcloud import pyparse, unwrap

RELATED_STUBS = ("django.db.models.manager.RelatedManager.", "django.db.models.manager.ManyRelatedManager.")
# What Jedi's answer is when it types an accessor as a class only its plugin's stub has.
STUB_ANSWERS = RELATED_STUBS + ("django.db.models.query._BaseQuerySet.",)
RELATION_CLASSES = ("django.db.models.fields.related.ForeignKey", "django.db.models.fields.related.ManyToManyField")
FOREIGN_KEYS = frozenset(("django.db.models.ForeignKey", RELATION_CLASSES[0]))
MANY_TO_MANY = frozenset(("django.db.models.ManyToManyField", RELATION_CLASSES[1]))
DESCRIPTORS_MODULE = "django.db.models.fields.related_descriptors"
# The function that builds each kind of related manager class.
MANAGER_BUILDERS = {"reverse_many_to_one": "create_reverse_many_to_one_manager",
                    "many_to_many": "create_forward_many_to_many_manager"}
MAX_CANDIDATES = 4


@dataclass(frozen=True)
class Relation:
    owner: str                  # the model class that assigns the field
    field: str
    kind: str                   # "foreign_key" or "many_to_many"
    target: Optional[str]       # the class symbol the field points to, None when it could not be read
    target_text: str            # the target as written
    via_registry: bool          # the target was found through INSTALLED_APPS, which a static read only claims
    nullable: bool             # `null=True` written as a literal
    file: str
    line: int


@dataclass(frozen=True)
class Accessor:
    name: str
    holder: Optional[str]       # the class the attribute is set on, None when the relation's target was not read
    listed: Optional[str]       # the model whose rows the manager returns, None when not read
    manager: str                # a key of MANAGER_BUILDERS
    forward: bool
    relation: Relation


class RelationTable:
    """Every accessor the workspace's model fields create, by name."""

    def __init__(self) -> None:
        self.by_name: Dict[str, List[Accessor]] = {}

    def add(self, accessor: Accessor) -> None:
        self.by_name.setdefault(accessor.name, []).append(accessor)


def table(context: unwrap._Context) -> RelationTable:
    """The accessors of a tier, built once per context."""
    found = context.__dict__.get("related_table")
    if found is None:
        found = context.__dict__["related_table"] = _build(context)
    return found


def has_relations(db, edge_view: str) -> bool:
    """Whether any workspace call makes a foreign key or a many-to-many field, the cheap test before anything is read."""
    return db.execute(f"SELECT 1 FROM {edge_view} WHERE kind = 'calls' AND raw_target IN (?, ?) LIMIT 1",
                      RELATION_CLASSES).fetchone() is not None


# -- reading the model fields ---------------------------------------------------------------------------------------

def _build(context: unwrap._Context) -> RelationTable:
    found = RelationTable()
    root = context.meta.get("root")
    if not root:
        return found
    registry = _Lazy(context)
    nodes: Dict[str, tuple] = {}
    files = [row[0] for row in context.db.execute(
        f"SELECT DISTINCT file FROM {context.edge_view} WHERE kind = 'calls' AND raw_target IN (?, ?)", RELATION_CLASSES)]
    _read_classes(context, root, files, nodes)
    # a model that inherits fields from an abstract base may be in a file that makes no field of its own
    abstracts = {symbol for symbol, (_m, _f, node) in nodes.items() if _abstract(node)}
    if abstracts:
        heirs = {c for c in context.classes if c not in nodes and abstracts & set((context.mro(c) or ())[1:])}
        _read_classes(context, root, sorted({file for symbol, file in context.db.execute(
            f"SELECT symbol, file FROM {context.sym_view} WHERE symbol_kind = 'class'") if symbol in heirs}), nodes)
    for symbol, (_module, _file, node) in sorted(nodes.items()):
        line = context.mro(symbol)
        if line is None or unwrap.MODEL not in line or _abstract(node):
            continue
        # a model's own fields, and those of the abstract bases it inherits, which each concrete subclass makes its own
        for ancestor in line:
            if ancestor in nodes and (ancestor == symbol or _abstract(nodes[ancestor][2])):
                ancestor_module, ancestor_file, ancestor_node = nodes[ancestor]
                for pair in _fields(context, registry, ancestor_module, ancestor_file, symbol, ancestor_node,
                                    nodes[symbol][0]):
                    _accessors(pair, node.name, found)
    return found


def _read_classes(context: unwrap._Context, root: str, files: List[str], nodes: Dict[str, tuple]) -> None:
    """The module level classes of each file, by symbol: (module, file, the class's syntax tree)."""
    for file in sorted(files):
        module = context.module_of.get(file)
        text = _source(context, root, file)
        if not module or text is None:
            continue
        try:
            tree = pyparse.parse(text)
        except (SyntaxError, ValueError):
            continue
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and f"{module}.{node.name}" in context.classes:
                nodes.setdefault(f"{module}.{node.name}", (module, file, node))


def _source(context: unwrap._Context, root: str, file: str) -> Optional[str]:
    if context.tier == "working":
        row = context.db.execute("SELECT text FROM buffers WHERE file = ?", (file,)).fetchone()
        if row is not None:
            return row[0]
    try:
        return sourcetext.text(Path(root, file), "replace")
    except OSError:
        return None


def _abstract(node: ast.ClassDef) -> bool:
    """A model whose `Meta` says `abstract = True`, or says something this reader does not follow: its fields belong to
    every subclass and are named per subclass."""
    for stmt in node.body:
        if isinstance(stmt, ast.ClassDef) and stmt.name == "Meta":
            for inner in stmt.body:
                if isinstance(inner, ast.Assign) and any(
                        isinstance(t, ast.Name) and t.id == "abstract" for t in inner.targets):
                    return not (isinstance(inner.value, ast.Constant) and inner.value.value is False)
    return False


class _Lazy:
    """The app registry `getmodel` reads from the settings, built when a relation first names `'app.Model'`."""

    def __init__(self, context: unwrap._Context) -> None:
        self.context, self._registry = context, None

    def find(self, label: str, name: str) -> Optional[str]:
        from contextcloud import getmodel
        if self._registry is None:
            self._registry = getmodel._Registry(self.context)
        app = self._registry.labels.get(label) if self._registry.ok else None
        if app is None:
            return None
        found = getmodel._find_class(self.context.outside, f"{app[1]}.models", name.lower())
        symbol = f"{found[0]}.{found[1]}" if found else None
        return symbol if symbol in self.context.classes else None


def _fields(context: unwrap._Context, registry: _Lazy, module: str, file: str, owner: str, node: ast.ClassDef,
            owner_module: Optional[str] = None):
    """The relations a class body makes. `module` is where the class is written and `owner_module` where the model that
    has the fields is (they differ for the fields of an abstract base), which is the app that reads a bare model name."""
    for stmt in node.body:
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
            name, call = stmt.targets[0].id, stmt.value
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.value is not None:
            name, call = stmt.target.id, stmt.value
        else:
            continue
        if not isinstance(call, ast.Call):
            continue
        made = context.outside.dotted_name(module, call.func)
        kind = "foreign_key" if made in FOREIGN_KEYS else "many_to_many" if made in MANY_TO_MANY else None
        if kind is None or any(k.arg is None for k in call.keywords) or any(isinstance(a, ast.Starred) for a in call.args):
            continue
        target_node = call.args[0] if call.args else next((k.value for k in call.keywords if k.arg == "to"), None)
        if target_node is None:
            continue
        target, via_registry = _target(context, registry, module, owner, target_node, owner_module or module)
        nullable = any(k.arg == "null" and isinstance(k.value, ast.Constant) and k.value.value is True
                       for k in call.keywords)
        yield Relation(owner, name, kind, target, ast.unparse(target_node)[:40], via_registry, nullable, file,
                       stmt.lineno), call


def _target(context: unwrap._Context, registry: _Lazy, module: str, owner: str, node,
            owner_module: Optional[str] = None) -> Tuple[Optional[str], bool]:
    """(class symbol, whether it came through the app registry) of a relation's target. A name written without an app label
    is read in the app of the model that has the field (`owner_module`), which for the field of an abstract base is the
    concrete model's app, not the base's."""
    owner_module = owner_module or module
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        text = node.value
        if text == "self":
            return owner, False
        if "." not in text:
            symbol = f"{owner_module}.{text}"
            return (symbol if symbol in context.classes else _in_same_app(context, owner_module, text)), False
        label, _, model = text.partition(".")
        return registry.find(label, model), True
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None, False
    placed = context.identity(module, None, [node.id, *reversed(parts)])
    if placed is not None and placed[0] == "def" and placed[1] in context.classes:
        return placed[1], False
    return None, False


def _in_same_app(context: unwrap._Context, module: str, name: str) -> Optional[str]:
    """The one model class called `name` in the app that `module` belongs to (`'Routine'` written in `app/models/day.py`
    reads the `Routine` of that Django application wherever its models package defines it); None when there is none or several."""
    parts = module.split(".")
    app = ".".join(parts[:parts.index("models")] if "models" in parts else parts[:-1])
    found = [c for c in context.classes if c.endswith("." + name) and c.rsplit(".", 1)[0].startswith(app + ".")
             and unwrap.MODEL in (context.mro(c) or ())]
    return found[0] if len(found) == 1 else None


def _accessors(pair, owner_name: str, found: RelationTable) -> None:
    relation, call = pair
    related = next((k.value for k in call.keywords if k.arg == "related_name"), None)
    if related is None:
        reverse = f"{owner_name.lower()}_set"
    elif isinstance(related, ast.Constant) and isinstance(related.value, str) and "%(" not in related.value.replace(
            "%(class)s", ""):
        reverse = None if related.value.endswith("+") else related.value.replace("%(class)s", owner_name.lower())
    else:
        reverse = None                  # a name this reader does not compute: no accessor is claimed for it
    symmetrical = relation.kind == "many_to_many" and relation.target == relation.owner and not any(
        k.arg == "symmetrical" and isinstance(k.value, ast.Constant) and k.value.value is False for k in call.keywords)
    if relation.kind == "foreign_key":
        if reverse:
            found.add(Accessor(reverse, relation.target, relation.owner, "reverse_many_to_one", False, relation))
        return
    found.add(Accessor(relation.field, relation.owner, relation.target, "many_to_many", True, relation))
    if reverse and not symmetrical:
        found.add(Accessor(reverse, relation.target, relation.owner, "many_to_many", False, relation))


# -- what Django's own source says each manager class defines -------------------------------------------------------

def manager_class(context: unwrap._Context, manager: str):
    """(function, class, methods the class defines, methods it defines only under a condition) of one manager builder in
    Django's `related_descriptors`, read from source; None when the environment has no such module."""
    cache = context.__dict__.setdefault("related_classes", {})
    if manager not in cache:
        cache[manager] = _read_manager_class(context, MANAGER_BUILDERS[manager])
    return cache[manager]


def _read_manager_class(context: unwrap._Context, builder: str):
    found = context.outside.tree(DESCRIPTORS_MODULE)
    if found is None or context.distribution(DESCRIPTORS_MODULE) is None:
        return None
    for stmt in found[0].body:
        if isinstance(stmt, ast.FunctionDef) and stmt.name == builder:
            classes = [n for n in stmt.body if isinstance(n, ast.ClassDef)]
            if len(classes) != 1:
                return None
            always, sometimes = set(), set()
            _defined(classes[0].body, always, sometimes, False)
            return builder, classes[0].name, always, sometimes - always
    return None


def _defined(body: list, always: Set[str], sometimes: Set[str], conditional: bool) -> None:
    for stmt in body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            (sometimes if conditional else always).add(stmt.name)
        elif isinstance(stmt, (ast.If, ast.Try)):
            _defined(stmt.body, always, sometimes, True)
            _defined(stmt.orelse, always, sometimes, True)


# -- the call -------------------------------------------------------------------------------------------------------

def _shape(text: str):
    """(object the accessor is read from, accessor, QuerySet methods called after it, the method) for
    `x.accessor.f(..).g(..).method`; None for any other callee."""
    try:
        node = ast.parse("(" + text + ")", mode="eval").body
    except (SyntaxError, ValueError):
        return None
    if not isinstance(node, ast.Attribute):
        return None
    method, links, receiver = node.attr, [], node.value
    while isinstance(receiver, ast.Call) and isinstance(receiver.func, ast.Attribute):
        links.append(receiver.func.attr)
        receiver = receiver.func.value
    if not isinstance(receiver, ast.Attribute):
        return None
    return receiver.value, receiver.attr, list(reversed(links)), method


def _describe(accessor: Accessor) -> str:
    relation = accessor.relation
    owner = relation.owner.rsplit(".", 1)[-1]
    where = f"({relation.file}:{relation.line})"
    if accessor.forward:
        return f"{accessor.name} is the many-to-many field {owner}.{relation.field} {where}"
    return f"{accessor.name} is the reverse of {owner}.{relation.field} {where}"


def _receiver_class(context: unwrap._Context, base, subject: Optional[str], owner_class: Optional[str]):
    """(class symbol, how it is known) of the object the accessor is read from; (None, None) when not known. A
    receiver Jedi types as several classes (not counting None) is not known."""
    if isinstance(base, ast.Name) and base.id == "self" and subject:
        klass = subject.rpartition(".")[0]
        if klass in context.classes and context.symbol_exists(f"{subject}.self") and not context.decorators().get(subject):
            return klass, "self is the first parameter of a method of it"
    if owner_class:
        held = sorted(set(json.loads(owner_class)) - {"builtins.NoneType"})
        if len(held) == 1:
            return held[0], "the type Jedi infers for it"
    return None, None


def _manager_proof(context: unwrap._Context, listed: Optional[str], links: List[str], method: str) -> Optional[str]:
    """What proves the listed model's manager is the default one, or a manager that overrides neither get_queryset, the
    methods called nor the hooks (`unwrap.MANAGER_HOOKS`); None when nothing does."""
    if listed is None or listed not in context.classes:
        return None
    home, _, short = listed.rpartition(".")
    if context.name_replaced(home, home, [short]):
        return None
    state = context.model(listed)
    if state == "plain":
        return f"{short} uses the default Manager"
    if state == "model":
        managed = context.model_manager(listed)
        names = {method, *links} | unwrap.MANAGER_HOOKS
        if managed is not None and not any(context.symbol_exists(f"{c}.{n}") for c in managed[1] for n in names):
            return f"{short}.objects is a {managed[0]}, which overrides neither get_queryset nor the methods called"
    return None


def _runtime(context: unwrap._Context, accessor: Accessor, links: List[str], method: str):
    """(target, whether it is the related manager's own, what is missing) for a method called through the accessor: the
    target is None when the method is not one the table knows."""
    built = manager_class(context, accessor.manager)
    if built is None:
        return None, False, "Django's related_descriptors module is not in the environment"
    function, klass, always, sometimes = built
    if not links and method in always:
        return f"{DESCRIPTORS_MODULE}.{function}.{klass}.{method}", True, None
    if not links and method in sometimes:
        if accessor.relation.nullable and accessor.manager == "reverse_many_to_one":
            return f"{DESCRIPTORS_MODULE}.{function}.{klass}.{method}", True, None
        return None, False, (f"{method} exists on the related manager only when the key can be null, and the field does "
                             "not say so")
    if links and links[0] in always:
        return None, False, (f"{links[0]} is a method the related manager defines itself, and its result is not "
                             "followed")
    target = unwrap.runtime_method(links, method)
    if target is None or not unwrap._runtime_known(context, target):
        return None, False, f"{method} is neither a QuerySet method nor one the related manager defines"
    return target, False, None


def _typed(context: unwrap._Context, chosen: Accessor, short: str, how: str, links: List[str], method: str, unknown, likely):
    """The answer for a receiver whose class has exactly one relation by the accessor."""
    target, own, missing = _runtime(context, chosen, links, method)
    if target is None:
        return unknown(f"{_describe(chosen)} and the receiver is of class {short} ({how}), but {missing}")
    proof = None if own else _manager_proof(context, chosen.listed, links, method)
    relation = chosen.relation
    if (own or proof) and not relation.via_registry:
        found = unwrap._certain(context, target, f"{unwrap.UNWRAPPED}: {_describe(chosen)}; the receiver is of class "
                                                 f"{short} ({how}), so {method} runs {target}"
                                                 + ("" if own else f", and {proof}"))
        if found is not None:
            return found
    if relation.via_registry:
        reason = f"the target {relation.target_text} was found through INSTALLED_APPS, which a static read only claims"
    elif not own:
        listed = chosen.listed.rsplit(".", 1)[-1] if chosen.listed else "the listed model"
        reason = f"the manager of {listed} is not proved to be the default Manager"
    else:
        reason = f"{target} is not found in the environment"
    return likely([target], f"{_describe(chosen)} and the receiver is of class {short} ({how}); {method} runs {target}, "
                            f"but {reason}")


def answer(context: unwrap._Context, name: Optional[str], subject: Optional[str], owner_class: Optional[str],
           raw_module: Optional[str], raw_resolution: str):
    """The row for a call through a related manager, or None when the callee names no relation of the workspace. The
    values are in `unwrap.COLUMNS` order."""
    shape = _shape(name or "") if name and ("." in name) else None
    if shape is None:
        return None
    base, accessor_name, links, method = shape
    entries = table(context).by_name.get(accessor_name)
    if not entries:
        return None
    anywhere = "; ".join(_describe(a) for a in entries[:2]) + (f"; and {len(entries) - 2} more" if len(entries) > 2 else "")

    def unknown(why: str, candidates: Optional[List[str]] = None):
        return ("unknown", (None, raw_module, raw_resolution, json.dumps(candidates or []), f"{unwrap.UNWRAPPED}: {why}",
                            None, None, None, None))

    def likely(chosen: List[str], why: str):
        return ("likely", (None, None, "heuristic", json.dumps(chosen[:MAX_CANDIDATES]),
                           f"{unwrap.UNWRAPPED}: {why}", None, None, None, None))

    klass, how = _receiver_class(context, base, subject, owner_class)
    line = ([klass] if klass and klass.startswith("builtins.") else context.mro(klass)) if klass else None
    unproven = "the receiver's type is not known"
    if klass is not None and line is not None:
        short = klass.rsplit(".", 1)[-1]
        matches = [a for a in entries if a.holder in line]
        if len(matches) > 1:
            return unknown(f"{anywhere}, and {short} has more than one relation by that name")
        if not matches and unwrap.MODEL not in line:
            return unknown(f"{anywhere}, but the receiver is of class {short} ({how}), which is not a model")
        if not matches:
            # a declared class, and an object of a subclass of it may be the one the relation is on
            unproven = f"the receiver is declared as {short} ({how}), which none of the relations read are on"
        else:
            return _typed(context, matches[0], short, how, links, method, unknown, likely)
    options, missing = [], None
    for found_accessor in entries:
        target, _own, missing = _runtime(context, found_accessor, links, method)
        if target is not None and target not in options:
            options.append(target)
        if target is None:
            options = []
            break
    if not options:
        return unknown(f"{anywhere}, but {unproven}" + (f" and {missing}" if missing else ""))
    if len(options) > 1:
        return unknown(f"{anywhere}, but {unproven}, and the relations run different methods", options)
    return likely(options, f"{anywhere}, {unproven}; no other relation of the workspace has that accessor, so {method} "
                           f"probably runs {options[0]}" if len(entries) == 1 else
                  f"{anywhere}, {unproven}; every relation with that accessor runs {options[0]} for {method}")
