"""A file that names a module by a string reaches the module's functions: the map follows the names the file spells out."""
from contextcloud import answers
from contextcloud.layout import Layout
from contextcloud.string_links import string_imports

MODULES = {"shop", "shop.rules", "shop.exports", "triage", "tests.test_x"}
LAYOUT = Layout(link_resolvers=("contextcloud.string_links:string_imports",))


def links(text):
    result = string_imports("tests/test_x.py", text, "tests.test_x", MODULES, lambda path: None)
    return [(l.subject, l.target, l.direct) for l in result.links]


def test_import_module_attribute_passed_to_a_check():
    text = ("import importlib\n\n\nclass Check:\n    def test_a(self):\n        rules = importlib.import_module('shop.rules')\n"
            "        check_call(self, rules.disposition, [1], 'hold')\n")
    assert links(text) == [("tests.test_x.Check.test_a", "shop.rules.disposition", False)]


def test_a_call_through_the_module_and_through_a_chained_import():
    text = ("def test():\n    exports = importlib.import_module('shop.exports')\n    exports.read()\n"
            "    read = importlib.import_module('shop.exports').read_findings\n    read('today.csv')\n")
    assert links(text) == [("tests.test_x.test", "shop.exports.read", True),
                           ("tests.test_x.test", "shop.exports.read_findings", True)]


def test_a_loop_over_literal_names_binds_each_candidate():
    text = ("def test(self):\n    for module in ('shop.rules', 'rules'):\n        r = importlib.import_module(module)\n"
            "    r.go()\n")
    assert links(text) == [("tests.test_x.test", "shop.rules.go", True)]


def test_no_link_for_a_module_the_project_lacks_or_a_builtin_call():
    text = ("def test(self):\n    other = importlib.import_module('elsewhere.mod')\n    check_call(self, other.f, [], 1)\n"
            "    rules = importlib.import_module('shop.rules')\n    hasattr(rules, 'disposition')\n"
            "    getattr(rules.disposition, 'x')\n")
    assert links(text) == []


def test_a_name_rebound_to_something_else_is_not_followed():
    text = ("def test(self):\n    rules = importlib.import_module('shop.rules')\n    rules = None\n    check_call(self, rules.f, [], 1)\n")
    assert links(text) == []


def test_a_file_that_does_not_parse_has_no_links():
    assert links("import_module('shop.rules'\n") == []


def test_the_helpers_of_a_host_are_not_followed_by_the_generic_reader():
    assert links("def test(self):\n    rules = harness.fresh('shop.rules')\n    rules.disposition()\n") == []


def test_where_lists_the_test_as_tested_by_with_the_reason(tmp_path):
    (tmp_path / "shop").mkdir()
    (tmp_path / "shop" / "__init__.py").write_text("")
    (tmp_path / "shop" / "rules.py").write_text("def disposition(c, u):\n    return 'hold'\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_rules.py").write_text(
        "import importlib\n\n\nclass Check:\n    def test_it(self):\n        rules = importlib.import_module('shop.rules')\n"
        "        check_call(self, rules.disposition, ['x', 1], 'hold')\n")
    answers.index(tmp_path, layout=LAYOUT)
    answer = answers.where(tmp_path, "disposition", LAYOUT)
    assert [(s["file"], s["certainty"]) for s in answer["testedBy"]] == [("tests/test_rules.py", "heuristic")]
    assert "import_module('shop.rules')" in answer["testedBy"][0]["note"]
