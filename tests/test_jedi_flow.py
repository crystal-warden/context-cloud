"""A call on a name or a return that holds more than one value, and on a parameter an `isinstance` test narrows, is
certain only when Jedi's type is the whole truth (contextcloud/receiverflow.py `alternatives` and `return_alternatives`,
`store._Rules.through_partial_union` and `through_unfollowed_returns`, and the setting in contextcloud/semantic.py).

The workspace is `tests/jedi_flow_case`, two unrelated classes that both bind `speak`. `run_checks.py` runs each
function and prints which `speak` ran, so a certified answer is compared with what the program does. Each function
without `control` in its name makes a call that Jedi answers as `Alpha.speak` while a run reaches `Beta.speak`.
"""
import ast
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from contextcloud import receiverflow
from contextcloud.indexer import Indexer
from contextcloud.store import Store

CASE = Path(__file__).resolve().parent / "jedi_flow_case"

WRONG_ANSWER = "animals.Alpha.speak"
UNKNOWN_BY_UNION = [
    "partial_unions.union_with_a_value_nothing_follows",
    "partial_unions.parameter_beside_a_binding",
    "partial_unions.nonlocal_rebinding",
    "partial_unions.suppressed_binding",
    "partial_unions.call_on_a_function_with_two_returns",
    "partial_unions.Chooser.describe",
]
UNKNOWN_BY_NARROWING = [
    "narrowing.else_branch",
    "narrowing.elif_then_else",
    "narrowing.loop_in_the_else_branch",
    "narrowing.display_in_the_else_branch",
    "narrowing.assert_in_another_branch",
]
UNKNOWN_BY_SECOND_REVIEW = [
    "second_review.chained_same_method",
    "second_review.chained_three_times",
    "second_review.chained_static",
    "second_review.chained_through_walrus",
    "second_review.chained_in_parentheses",
    "second_review.chained_classmethod",
    "second_review.module_attribute_rebound_between",
    "second_review.through_a_generator_that_is_returned",
    "second_review.through_yield_from",
    "second_review.through_identity",
    "second_review.through_identity_and_a_name",
    "second_review.through_each_of_a_list",
    "second_review.through_a_property_that_returns_a_generator",
    "second_review.through_partial",
    "second_review.through_partial_called_at_once",
    "second_review.through_copy",
    "second_review.through_max",
    "second_review.through_ensure_future_inner",
    "second_review.through_an_instance_call",
    "second_review.through_an_instance_call_at_once",
    "second_review.through_an_instance_call_and_a_name",
    "second_review.through_a_name_of_a_class_with_new",
]
CERTAIN_SECOND_REVIEW = [
    "second_review.control_chain_of_one_class",
    "second_review.control_module_attribute_read_twice",
    "second_review.control_function_that_returns_one_class",
    "second_review.control_single_return_of_a_class",
]
CERTAIN_CHOOSER = "holes.control_method_that_itself_returns_several_values"
UNKNOWN_BY_REVIEW = [
    "holes.same_call_rebound_between",
    "holes.whole_value_beside_a_tuple_position",
    "holes.outside_class_beside_a_repository_class",
    "holes.outside_class_through_a_return",
    "holes.Factory.through_cls",
    "holes.Factory.through_self",
    "holes.classmethod_through_the_class",
    "holes.lambda_return",
    "holes.nonlocal_through_an_import",
    "holes.nonlocal_through_a_class_body",
    "holes.nonlocal_through_a_def",
    "holes.from_a_generator",
    "holes.from_a_context_manager",
]
CERTAIN = [
    "holes.control_same_call_name_bound_once",
    "holes.control_tuple_positions_of_one_class",
    "partial_unions.control_same_class_in_both_branches",
    "partial_unions.control_later_binding_overwrites_the_earlier",
    "partial_unions.control_none_beside_a_class",
    "partial_unions.control_binding_in_a_with_body_with_one_class",
    "partial_unions.control_one_binding_in_a_with_body",
    "partial_unions.control_nested_function_only_reads",
    "partial_unions.control_function_that_returns_one_class",
    "partial_unions.control_name_bound_from_a_function_that_returns_one_class",
    "partial_unions.control_function_that_returns_a_class_or_none",
    "narrowing.control_annotated_parameter",
]
HELD_BY_GETTER = ["partial_unions.AlphaHolder.describe"]


def test_a_call_on_a_cached_property_is_held_by_the_getter_rule(case):
    """A cached property is a getter, which main holds whatever it returns, so the one class it returns is no proof."""
    row = only_call(case, "partial_unions.AlphaHolder.describe")
    assert case[1]["partial_unions.AlphaHolder.describe"] == "Alpha"
    assert row["resolution"] == "unknown", row


@pytest.fixture(scope="module")
def case(tmp_path_factory):
    work = tmp_path_factory.mktemp("jedi_flow")
    root = work / "ws"
    shutil.copytree(CASE, root, ignore=shutil.ignore_patterns("__pycache__"))
    store = Store(work / "index.sqlite")
    Indexer(root, store).index_all()
    store.db.row_factory = sqlite3.Row
    answers = {}
    case_rows = {}
    for row in store.db.execute("SELECT * FROM edges WHERE tier = 'saved' AND kind = 'calls' AND (name LIKE '%.speak' OR name LIKE '%.write' OR name LIKE '%.step' OR name LIKE '%.stat' OR name LIKE '%.again' OR name LIKE '%.make')"):
        answers.setdefault(row["subject"], []).append(dict(row))
    case_rows["super"] = [dict(row) for row in store.db.execute(
        "SELECT * FROM edges WHERE tier = 'saved' AND kind = 'calls' AND subject = 'second_review.Child.ping' AND name = 'super().ping'")]
    answers.pop("second_review.Child.ping", None)
    environment = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    ran = json.loads(subprocess.run([sys.executable, "run_checks.py"], cwd=root, env=environment, check=True,
                                    capture_output=True, text=True).stdout)
    return answers, ran, case_rows


def only_call(case, subject):
    found = [row for row in case[0].get(subject, ()) if row["name"].endswith((".speak", ".write", ".step", ".stat", ".again", ".make"))]
    assert found, subject
    return max(found, key=lambda row: (row["line"], row["col"]))     # the outermost call of a chain


def test_every_function_of_the_case_was_run_and_makes_one_call(case):
    answers, ran, _rows = case
    assert set(ran) == set(UNKNOWN_BY_UNION + UNKNOWN_BY_NARROWING + UNKNOWN_BY_REVIEW + UNKNOWN_BY_SECOND_REVIEW + CERTAIN_SECOND_REVIEW + CERTAIN + [CERTAIN_CHOOSER] + HELD_BY_GETTER + ["narrowing.true_branch"]), sorted(ran)
    assert set(answers) == set(ran), sorted(set(answers) ^ set(ran))


@pytest.mark.parametrize("subject", UNKNOWN_BY_UNION)
def test_a_value_jedi_does_not_follow_makes_the_call_unknown(case, subject):
    row = only_call(case, subject)
    assert case[1][subject] == "Beta", "the run reaches the other class"
    assert row["raw_target"] == WRONG_ANSWER and row["resolution"] == "unknown", row
    assert row["note"].startswith("receiver:") and "binds speak" in row["note"], row["note"]


@pytest.mark.parametrize("subject", UNKNOWN_BY_REVIEW)
def test_a_shape_a_review_found_is_unknown_whether_or_not_another_class_binds_the_name(case, subject):
    row = only_call(case, subject)
    assert case[1][subject] not in ("Alpha", "Sink"), "the run reaches another class"
    assert row["resolution"] == "unknown", row


@pytest.mark.parametrize("subject", UNKNOWN_BY_SECOND_REVIEW)
def test_a_value_that_is_not_shown_to_be_a_call_of_a_class_makes_the_call_unknown(case, subject):
    row = only_call(case, subject)
    assert case[1][subject] in ("Beta", "Rival"), "the run reaches the other class"
    assert row["resolution"] == "unknown", row


@pytest.mark.parametrize("subject", CERTAIN_SECOND_REVIEW)
def test_a_value_shown_to_be_a_call_of_one_class_stays_certain(case, subject):
    row = only_call(case, subject)
    assert row["resolution"] == "semantic", row


@pytest.mark.parametrize("subject", UNKNOWN_BY_NARROWING)
def test_a_parameter_narrowed_outside_the_true_branch_has_no_type(case, subject):
    row = only_call(case, subject)
    assert case[1][subject] == "Beta", "the run reaches the other class"
    assert row["raw_resolution"] == "unknown" and row["resolution"] == "unknown", row


def test_narrowing_in_the_true_branch_is_given_up_too(case):
    row = only_call(case, "narrowing.true_branch")
    assert row["resolution"] != "semantic", "isinstance narrowing is off, so the parameter has no type"


@pytest.mark.parametrize("subject", CERTAIN)
def test_a_call_whose_values_are_all_one_class_stays_certain(case, subject):
    row = only_call(case, subject)
    assert case[1][subject] == "Alpha"
    assert row["resolution"] == "semantic" and row["target"] == WRONG_ANSWER, row


def test_a_method_that_returns_several_values_is_not_a_receiver_that_does(case):
    row = only_call(case, CERTAIN_CHOOSER)
    assert row["resolution"] == "semantic" and row["target"] == "holes.Chooser.speak", row


def test_a_call_on_super_is_judged_by_the_super_rule_and_stays_certain(case):
    (row,) = case[2]["super"]
    assert row["resolution"] == "semantic" and row["target"] == "second_review.Parent.ping", row


def test_no_certain_call_runs_another_classes_method(case):
    answers, ran, _rows = case
    for subject in answers:
        row = only_call(case, subject)       # the outermost call of the function, whose result the run reports
        if row["resolution"] == "semantic":
            assert row["target"].split(".")[-2] == ran[subject], (subject, row["target"], ran[subject])


# ------------------------------------------------------------------------------------------ the reading, by text
def alternatives_of(text):
    return receiverflow.FileReader(ast.parse(text)).alternatives


@pytest.mark.parametrize("body, expected", [
    ("pet = Alpha()\n    if flag:\n        pet = make(flag)\n    pet.speak()", ["call:Alpha", "call:make"]),
    ("pet = Beta()\n    pet = Alpha()\n    pet.speak()", []),
    ("pet = None\n    if flag:\n        pet = Alpha()\n    pet.speak()", []),
    ("pet = Beta()\n    with guard():\n        pet = Alpha()\n    pet.speak()", ["call:Beta", "call:Alpha"]),
    ("if flag:\n        pet = Alpha()\n    else:\n        pet = Alpha()\n    pet.speak()", ["call:Alpha", "call:Alpha"]),
    ("pet = Alpha()\n    for pet in items:\n        pass\n    pet.speak()", ["call:Alpha", "?"]),
])
def test_the_values_that_reach_a_call_are_read_from_the_text(body, expected):
    found = alternatives_of("def f(flag, items):\n    " + body + "\n")
    assert [value for values in found.values() for value in values] == expected


def test_a_nested_function_that_rebinds_through_nonlocal_adds_a_value():
    found = alternatives_of("def f():\n    pet = Alpha()\n\n    def swap():\n        nonlocal pet\n        pet = Beta()\n\n"
                            "    swap()\n    pet.speak()\n")
    assert list(found.values()) == [["call:Alpha", "?"]]


def test_a_parameter_that_a_branch_rebinds_is_a_value_nothing_follows():
    found = alternatives_of("def f(pet=None):\n    if pet is None:\n        pet = Alpha()\n    pet.speak()\n")
    assert list(found.values()) == [["?", "call:Alpha"]]


@pytest.mark.parametrize("body, expected", [
    ("if flag:\n        return Alpha()\n    return make(flag)", [(3, "call:Alpha"), (4, "call:make")]),
    ("if flag:\n        return Alpha()\n    return None", [(3, "call:Alpha")]),
    ("return None", [(1, "none")]),
    ("pet = Alpha()\n    if flag:\n        pet = make(flag)\n    return pet", [(5, "call:Alpha"), (5, "call:make")]),
    ("return Alpha() if flag else self.other", [(2, "call:Alpha"), (2, "?")]),
    ("return Alpha()", [(2, "call:Alpha")]),
])
def test_the_values_a_function_returns_are_read_when_there_are_several(body, expected):
    tree = ast.parse("def f(flag):\n    " + body + "\n")
    assert receiverflow.return_alternatives(tree.body[0]) == expected


def test_a_tuple_is_read_by_position_so_one_call_returned_twice_is_one_value():
    tree = ast.parse("def f(flag):\n    p = make()\n    if flag:\n        return p, True\n    return p, other.rw\n")
    assert receiverflow.return_alternatives(tree.body[0]) == [(4, "0|call:make"), (5, "0|call:make"), (5, "1|?")]


@pytest.mark.parametrize("rebind", [
    "from other import PET as pet",
    "import pet",
    "def pet():\n            pass",
    "class pet:\n            pass",
    "for pet in items:\n            pass",
    "with guard() as pet:\n            pass",
    "(pet := make())",
    "try:\n            run()\n        except ValueError as pet:\n            pass",
    "match items:\n            case [pet]:\n                pass",
    "del pet",
])
def test_every_form_of_binding_a_nonlocal_name_adds_a_value(rebind):
    text = ("def f(items):\n    pet = Alpha()\n\n    def swap():\n        nonlocal pet\n        " + rebind
            + "\n\n    swap()\n    pet.speak()\n")
    assert list(alternatives_of(text).values()) == [["call:Alpha", "?"]]


def test_a_class_body_that_declares_nonlocal_runs_at_once_and_adds_a_value():
    found = alternatives_of("def f():\n    pet = Alpha()\n\n    class Swap:\n        nonlocal pet\n        pet = make()\n\n"
                            "    pet.speak()\n")
    assert list(found.values()) == [["call:Alpha", "?"]]


def test_a_function_that_declares_global_adds_a_value_to_the_module_name():
    found = alternatives_of("pet = Alpha()\n\n\ndef swap():\n    global pet\n    pet = make()\n\n\npet.speak()\n")
    assert list(found.values()) == [["call:Alpha", "?"]]


@pytest.mark.parametrize("body, expected", [
    ("yield Alpha()\n    yield make()", [(2, "call:Alpha"), (3, "call:make")]),
    ("yield Alpha()\n    yield from others()", [(2, "call:Alpha"), (3, "?")]),
    ("yield Alpha()", [(2, "call:Alpha")]),
])
def test_the_values_a_function_yields_are_read_like_those_it_returns(body, expected):
    tree = ast.parse("def f(flag):\n    " + body + "\n")
    assert receiverflow.return_alternatives(tree.body[0]) == expected


def test_the_value_a_lambda_gives_is_read_from_its_body():
    tree = ast.parse("pick = lambda flag: Alpha() if flag else make()\n")
    assert receiverflow.lambda_alternatives(tree.body[0].value) == [(1, "call:Alpha"), (1, "call:make")]
