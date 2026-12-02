"""A patch by name is an attribute write that certification sees, and a binding site is never a read.
The fallback parser must read both the same way as the parso walker."""
from pathlib import Path

import pytest

from contextcloud import astsyntax
from contextcloud.syntax import Parser

DATA = Path(__file__).parent / "data" / "realcode_rules"


@pytest.mark.parametrize("file", [
    "string_patch_test_orders.py",
    "patch_forms_test_orders.py",
    "comprehension_targets_rows.py",
])
def test_the_fallback_parser_agrees(file):
    text = (DATA / file).read_text()
    walker, fallback = Parser().analyze(text, "m"), astsyntax.analyze(text, "m")
    assert walker.writes == fallback.writes
    assert {(r.name, r.line, r.col) for r in walker.reads} == {(r.name, r.line, r.col) for r in fallback.reads}


def test_what_is_not_a_patch_by_name_is_not_one():
    text = ("def f(client, mp, patch, name, value):\n"
            "    mp.delattr(f'pkg.{name}.x')\n"           # an f-string is not a literal
            "    client.patch('/v1.0/items', json={})\n"  # an HTTP verb, not a dotted name
            "    client.patch(f'pkg.{name}.x')\n"         # an f-string is not a literal
            "    patch.multiple('/v1.0/items', a=1)\n"    # not a dotted identifier path
            "    patch.multiple(f'pkg.{name}', a=1)\n"    # an f-string is not a literal
            "    setattr(value, 'not a name', 1)\n"
            "    delattr(value, 'not a name')\n")
    for syntax in (Parser().analyze(text, "m"), astsyntax.analyze(text, "m")):
        assert syntax.writes == []


def test_a_computed_attribute_name_follows_simple_constants_else_any_attribute():
    """A name provably one string constant is that attribute; a name whose one binding is a `for` over a literal
    tuple of strings is exactly those names; any other computed name is any attribute."""
    text = ("import shop\n"
            "KEY = 'tax'\n"
            "def f(mp, name, value):\n"
            "    mp.setattr(value, name, 1)\n"            # a parameter: any attribute
            "    mp.delattr(value, name)\n"
            "    one = 'charge'\n"
            "    setattr(shop, one, 1)\n"                 # assigned one literal, never changed: charge
            "    delattr(shop, KEY)\n"                    # the module's constant: tax
            "    two = 'a'\n"
            "    two = 'b'\n"
            "    setattr(shop, two, 1)\n"                 # bound twice: any attribute
            "    for each in ('a',):\n"
            "        setattr(shop, each, 1)\n"            # a loop over literal strings: those names
            "    setattr(shop, 'a' + 'b', 1)\n")          # an expression: any attribute
    for syntax in (Parser().analyze(text, "m"), astsyntax.analyze(text, "m")):
        assert [(w.line, w.attribute, w.binding_name) for w in syntax.writes] == [
            (4, "*", "value"), (5, "*", "value"), (7, "charge", "shop"), (8, "tax", "shop"), (11, "*", "shop"),
            (13, "a", "shop"), (14, "*", "shop")]
