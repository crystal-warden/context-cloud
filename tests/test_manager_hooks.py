"""The methods of Django's generated related managers that `managerhooks` lists are the ones Django defines.

The authority is `django/db/models/fields/related_descriptors.py`. Point `CONTEXTCLOUD_DJANGO_SOURCE` at a folder holding
`django/` (a virtual environment's site-packages) to check the list against it; without one the check is skipped.
"""
import ast
import os
from pathlib import Path

import pytest

from contextcloud import managerhooks

SOURCE = os.environ.get("CONTEXTCLOUD_DJANGO_SOURCE")


def _defined(body):
    """The methods a class body defines, through the `if` blocks that choose them (a nullable key adds `remove`)."""
    found = set()
    for statement in body:
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)) and statement.name not in ("__init__", "__call__"):
            found.add(statement.name)
        elif isinstance(statement, ast.If):
            found |= _defined(statement.body) | _defined(statement.orelse)
    return found


@pytest.mark.skipif(not SOURCE, reason="CONTEXTCLOUD_DJANGO_SOURCE names no Django source")
def test_the_list_is_what_the_two_related_manager_classes_define():
    tree = ast.parse((Path(SOURCE) / "django/db/models/fields/related_descriptors.py").read_text())
    found = set()
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in ("create_reverse_many_to_one_manager",
                                                               "create_forward_many_to_many_manager"):
            for cls in (n for n in ast.walk(node) if isinstance(n, ast.ClassDef)):
                found |= _defined(cls.body)
    assert found <= managerhooks.RELATED_MANAGER_METHODS, found - managerhooks.RELATED_MANAGER_METHODS
    assert not managerhooks.RELATED_MANAGER_METHODS - found, managerhooks.RELATED_MANAGER_METHODS - found


def test_the_manager_bases_are_djangos_manager_classes():
    assert all(name.startswith("django.db.models") for name in managerhooks.MANAGER_BASES)
