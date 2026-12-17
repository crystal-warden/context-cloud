"""A patch of an object's attribute whose module the text names writes into that module alone.

`patch.object(mod, "f")` where `mod` comes from `importlib.import_module` was kept as a write into any module, which made
every call that reads an `f` from a module unknown. The module is read from a literal, a constant bound once, or a helper
of the same file (a function, or a method called through `self`), and anything else keeps the wide reading. The cases are
small workspaces written here.
"""
import pytest

from contextcloud import astsyntax
from contextcloud.patchmodules import module_names
from contextcloud.syntax import Parser

from test_certain_wrong_causes import SHOP, answer, certain, index

PREFIX = "import importlib\nfrom unittest.mock import patch\n\n\n"


def patch_text(body):
    return PREFIX + body


def narrowed(tmp_path, body, extra=None):
    """The checkout module's `gateway.refund` after a test patches `refund` of the module the text names."""
    store = index(tmp_path, {**SHOP, **(extra or {})}, patch_text(body))
    return answer(store, "shop/checkout.py", "gateway.refund")


def test_a_module_named_by_a_literal_leaves_other_modules_calls_certain(tmp_path):
    body = "def test_pay():\n    mod = importlib.import_module('shop.billing')\n    with patch.object(mod, 'refund'):\n        pass\n"
    assert certain(narrowed(tmp_path, body))


def test_the_module_named_is_still_patched(tmp_path):
    body = "def test_pay():\n    mod = importlib.import_module('shop.gateway')\n    with patch.object(mod, 'refund'):\n        pass\n"
    row = narrowed(tmp_path, body)
    assert row["resolution"] == "unknown" and row["note"].startswith("patched"), row["note"]


def test_a_module_named_through_a_helper_with_a_parameter(tmp_path):
    body = ("def load(name):\n    return importlib.import_module(name)\n\n\n"
            "def test_pay():\n    mod = load('shop.billing')\n    with patch.object(mod, 'refund'):\n        pass\n")
    assert certain(narrowed(tmp_path, body))


def test_a_module_named_by_a_constant_bound_once(tmp_path):
    body = ("TARGET = 'shop.billing'\n\n\ndef test_pay():\n    mod = importlib.import_module(TARGET)\n"
            "    with patch.object(mod, 'refund'):\n        pass\n")
    assert certain(narrowed(tmp_path, body))


def test_a_constant_bound_twice_is_not_a_name(tmp_path):
    body = ("TARGET = 'shop.billing'\nTARGET = 'shop.gateway'\n\n\ndef test_pay():\n"
            "    mod = importlib.import_module(TARGET)\n    with patch.object(mod, 'refund'):\n        pass\n")
    assert narrowed(tmp_path, body)["resolution"] == "unknown"


def test_a_name_bound_twice_in_the_function_is_not_a_module(tmp_path):
    body = ("def test_pay():\n    mod = importlib.import_module('shop.billing')\n"
            "    mod = importlib.import_module('shop.gateway')\n    with patch.object(mod, 'refund'):\n        pass\n")
    assert narrowed(tmp_path, body)["resolution"] == "unknown"


def test_a_parameter_the_caller_decides_is_not_a_module(tmp_path):
    body = "def test_pay(name):\n    mod = importlib.import_module(name)\n    with patch.object(mod, 'refund'):\n        pass\n"
    assert narrowed(tmp_path, body)["resolution"] == "unknown"


METHOD = ("class PayTest:\n    def module(self):\n        return importlib.import_module('shop.billing')\n\n"
          "    def test_pay(self):\n        mod = self.module()\n        with patch.object(mod, 'refund'):\n            pass\n")


def test_a_module_named_through_a_method_of_the_class(tmp_path):
    assert certain(narrowed(tmp_path, METHOD))


def test_a_method_a_class_below_overrides_may_name_another_module(tmp_path):
    below = {"shop/test_more.py": ("import importlib\n\nfrom shop.test_it import PayTest\n\n\nclass MoreTest(PayTest):\n"
                                   "    def module(self):\n        return importlib.import_module('shop.gateway')\n")}
    row = narrowed(tmp_path, METHOD, below)
    assert row["resolution"] == "unknown" and "does not identify" in row["note"], row["note"]


def test_a_helper_function_another_module_assigns_may_name_another_module(tmp_path):
    body = ("def load():\n    return importlib.import_module('shop.billing')\n\n\n"
            "def test_pay():\n    mod = load()\n    with patch.object(mod, 'refund'):\n        pass\n\n\n"
            "def test_swap():\n    with patch('shop.test_it.load'):\n        pass\n")
    assert narrowed(tmp_path, body)["resolution"] == "unknown"


@pytest.mark.parametrize("analyze", [lambda text: Parser().analyze(text, "m"), lambda text: astsyntax.analyze(text, "m")])
def test_both_syntax_readers_narrow_the_same_write(analyze):
    text = patch_text("def test_pay():\n    mod = importlib.import_module('shop.billing')\n"
                      "    with patch.object(mod, 'refund'):\n        pass\n")
    writes = [w for w in analyze(text).writes if w.attribute == "refund"]
    assert [w.binding_target for w in writes] == ["shop.billing|via="]


def test_a_decorator_reads_the_names_around_the_definition_not_the_ones_inside():
    text = patch_text("MODULE = 'shop.billing'\n\n\n@patch.object(importlib.import_module(MODULE), 'refund')\n"
                      "def test_pay(mock):\n    MODULE = 'shop.gateway'\n")
    assert list(module_names(text, "m").values()) == ["shop.billing|via=m.MODULE"]


def test_an_import_inside_the_helper_counts(tmp_path):
    body = ("class PayTest:\n    def module(self):\n        import importlib\n\n"
            "        return importlib.import_module('shop.billing')\n\n"
            "    def test_pay(self):\n        mod = self.module()\n        with patch.object(mod, 'refund'):\n            pass\n")
    assert certain(narrowed(tmp_path, body))


def test_a_test_method_with_mock_decorators_still_reaches_its_helper(tmp_path):
    body = ("class PayTest:\n    def module(self):\n        return importlib.import_module('shop.billing')\n\n"
            "    @patch('shop.gateway.charge')\n    def test_pay(self, charge):\n        mod = self.module()\n"
            "        with patch.object(mod, 'refund'):\n            pass\n")
    assert certain(narrowed(tmp_path, body))
