"""The methods of a model or a form that Django's own code calls when the matching runtime action happens.

Each is a `model_hook` or `form_hook` row, `declared_by` is the method's name and `pattern` is the class. Only a method a
workspace class binds in its own body is listed, so an override and the class it overrides each get a row of their own.

**A model** (a class whose order holds Django's `Model`): `save` (Django runs it for `Model.objects.create` and for a form or an
admin page that saves), `delete` (the admin's single delete and `DeleteView` run it, a queryset delete does not), `clean`,
`clean_fields` and `validate_unique` (`full_clean` runs all three, and so does every ModelForm validation), `full_clean` (the
admin and ModelForm validation call it, and `save` does not), `__str__` and `get_absolute_url` (the admin, templates and redirect
helpers call them).

**A form** (a class whose order holds Django's `BaseForm`): `clean`, which validation runs after the fields; `clean_<field>`, which
validation runs for the field of that name. For a plain form the field must be declared in the body of the class or of a workspace
base, since a `clean_x` of a form with no field `x` never runs. A ModelForm takes its fields from the model, so any `clean_x` of
one is listed. A ModelForm's `save` is one a model form view calls, so only a class below `BaseModelForm` lists it.

All of these run only when a request, a command or a test does the action, so each is likely and never certain.
"""
from __future__ import annotations

import ast
from typing import List, Set

from contextcloud.entryreading import FORM, MODEL, MODEL_FORM, Reading, row

MODEL_METHODS = ("save", "delete", "clean", "full_clean", "clean_fields", "validate_unique", "__str__", "get_absolute_url")
FORM_CLEAN = "clean_"


def read(reading: Reading) -> List[dict]:
    rows = []
    for cls, file, module, node in reading.classes_below((MODEL,)):
        for name in MODEL_METHODS:
            body = reading.own_method(cls, node, name)
            if body is not None:
                rows.append(row(file, module, body.lineno, "model_hook", name, f"{cls}.{name}", cls))
    for cls, file, module, node in reading.classes_below((FORM,)):
        rows += _form(reading, cls, file, module, node)
    return rows


def _form(reading: Reading, cls: str, file: str, module: str, node: ast.ClassDef) -> List[dict]:
    model_form = MODEL_FORM in (reading.chain(cls) or [])
    fields = None if model_form else _declared_fields(reading, cls)
    names = [stmt.name for stmt in node.body if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef))]
    rows = []
    for name in dict.fromkeys(names):
        wanted = name == "clean" or (model_form and name == "save") or (
            name.startswith(FORM_CLEAN) and len(name) > len(FORM_CLEAN)
            and (model_form or (fields is not None and name[len(FORM_CLEAN):] in fields)))
        body = reading.own_method(cls, node, name) if wanted else None
        if body is not None:
            rows.append(row(file, module, body.lineno, "form_hook", name, f"{cls}.{name}", cls))
    return rows


def _declared_fields(reading: Reading, cls: str) -> Set[str]:
    """The names a call is assigned to in the body of `cls` and of each workspace class of its order (`name = forms.CharField()`)."""
    names: Set[str] = set()
    for owner in reading.chain(cls) or []:
        located = reading.outside.class_def(owner) if owner in reading.context.classes else None
        if located is None:
            continue
        for stmt in located[2].body:
            if isinstance(stmt, ast.Assign) and isinstance(stmt.value, ast.Call):
                names.update(target.id for target in stmt.targets if isinstance(target, ast.Name))
    return names
