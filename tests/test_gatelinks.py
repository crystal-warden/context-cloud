"""A lesson's test reaches the learner's code through the harness: the map follows the module names the test spells out."""
from contextcloud.gatelinks import gate_links
from contextcloud.journeyman import index, where

MODULES = {"qdesk", "qdesk.rules", "qdesk.exports", "triage", "gates.test_x"}


def links(text):
    return [(l.subject, l.target, l.direct) for l in gate_links(text, "gates.test_x", MODULES)]


def test_fresh_module_attribute_passed_to_a_check():
    text = ("class Gate:\n    def test_a(self):\n        rules = harness.fresh('qdesk.rules')\n"
            "        check_call(self, rules.disposition, [1], 'hold')\n")
    assert links(text) == [("gates.test_x.Gate.test_a", "qdesk.rules.disposition", False)]


def test_a_call_through_the_module_and_through_a_chained_import():
    text = ("def test():\n    exports = harness.fresh('qdesk.exports')\n    exports.read()\n"
            "    read = harness.fresh('qdesk.exports').read_findings\n    read('today.csv')\n")
    assert links(text) == [("gates.test_x.test", "qdesk.exports.read", True),
                           ("gates.test_x.test", "qdesk.exports.read_findings", True)]


def test_named_and_load_namespace_and_loop_candidates():
    text = ("def test(self):\n    _m, push = web.named(self, 'qdesk.rules', 'push')\n    check_call(self, push, [], 1)\n"
            "    _printed, names = harness.load('triage.py')\n    check_call(self, names['main'], [], 1)\n"
            "    for module in ('qdesk.rules', 'rules'):\n        r = harness.fresh(module)\n    r.go()\n")
    assert links(text) == [("gates.test_x.test", "qdesk.rules.push", False), ("gates.test_x.test", "triage.main", False),
                           ("gates.test_x.test", "qdesk.rules.go", True)]


def test_no_link_for_a_module_the_workspace_lacks_or_a_builtin_check():
    text = ("def test(self):\n    other = harness.fresh('elsewhere.mod')\n    check_call(self, other.f, [], 1)\n"
            "    rules = harness.fresh('qdesk.rules')\n    hasattr(rules, 'disposition')\n    getattr(rules.disposition, 'x')\n")
    assert links(text) == []


def test_a_name_rebound_to_something_else_is_not_followed():
    text = ("def test(self):\n    rules = harness.fresh('qdesk.rules')\n    rules = None\n    check_call(self, rules.f, [], 1)\n")
    assert links(text) == []


def test_where_lists_the_gate_as_tested_by(tmp_path):
    (tmp_path / "qdesk").mkdir()
    (tmp_path / "qdesk" / "__init__.py").write_text("")
    (tmp_path / "qdesk" / "rules.py").write_text("def disposition(c, u):\n    return 'hold'\n")
    (tmp_path / "gates").mkdir()
    (tmp_path / "gates" / "__init__.py").write_text("")
    (tmp_path / "gates" / "test_rules.py").write_text(
        "from gates import harness\n\n\nclass Gate:\n    def test_it(self):\n        rules = harness.fresh('qdesk.rules')\n"
        "        check_call(self, rules.disposition, ['x', 1], 'hold')\n")
    index(tmp_path)
    answer = where(tmp_path, "disposition")
    assert [(s["file"], s["certainty"]) for s in answer["testedBy"]] == [("gates/test_rules.py", "heuristic")]
    assert "fresh('qdesk.rules')" in answer["testedBy"][0]["note"]


def test_a_helper_that_returns_the_learners_function_is_followed():
    helpers = (("gates.harness", "def rule():\n    for module in ('qdesk.rules', 'rules'):\n        return fresh(module).disposition\n"),)
    text = ("def the_rule(test):\n    return harness.rule()\n\n\nclass Gate:\n    def test_a(self):\n"
            "        disposition = the_rule(self)\n        check_call(self, disposition, [1], 'hold')\n")
    found = gate_links(text, "gates.test_x", MODULES, helpers)
    assert [(l.subject, l.target, l.direct) for l in found] == [("gates.test_x.Gate.test_a", "qdesk.rules.disposition", False)]
    assert "which returns it" in found[0].note
