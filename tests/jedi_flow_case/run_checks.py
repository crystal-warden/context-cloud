"""Runs each function of the case with arguments that reach the method Jedi does not name, and prints what each returned.

`RUNS` is the one list of the functions that make a call on `speak`, as the index names the function that holds the call,
with the arguments of a run and a callable that makes it. The test reads the printed answers to compare what a run
reaches with what the index certified.
"""
import io
import json

import animals
import holes
import narrowing
import partial_unions as unions
import second_review as second

RUNS = {
    "partial_unions.union_with_a_value_nothing_follows": lambda: unions.union_with_a_value_nothing_follows("Beta"),
    "partial_unions.parameter_beside_a_binding": lambda: unions.parameter_beside_a_binding(animals.Beta()),
    "partial_unions.nonlocal_rebinding": unions.nonlocal_rebinding,
    "partial_unions.suppressed_binding": unions.suppressed_binding,
    "partial_unions.call_on_a_function_with_two_returns": lambda: unions.call_on_a_function_with_two_returns("Beta"),
    "partial_unions.Chooser.describe": lambda: unions.Chooser("Beta").describe(),
    "partial_unions.control_same_class_in_both_branches": lambda: unions.control_same_class_in_both_branches(True),
    "partial_unions.control_later_binding_overwrites_the_earlier":
        lambda: unions.control_later_binding_overwrites_the_earlier(True),
    "partial_unions.control_none_beside_a_class": lambda: unions.control_none_beside_a_class(True),
    "partial_unions.control_binding_in_a_with_body_with_one_class": unions.control_binding_in_a_with_body_with_one_class,
    "partial_unions.control_one_binding_in_a_with_body": unions.control_one_binding_in_a_with_body,
    "partial_unions.control_nested_function_only_reads": unions.control_nested_function_only_reads,
    "partial_unions.control_function_that_returns_one_class": lambda: unions.control_function_that_returns_one_class(True),
    "partial_unions.control_name_bound_from_a_function_that_returns_one_class":
        lambda: unions.control_name_bound_from_a_function_that_returns_one_class(True),
    "partial_unions.control_function_that_returns_a_class_or_none":
        lambda: unions.control_function_that_returns_a_class_or_none(True),
    "partial_unions.AlphaHolder.describe": lambda: unions.AlphaHolder().describe(),
    "holes.same_call_rebound_between": lambda: holes.same_call_rebound_between(True),
    "holes.control_same_call_name_bound_once": lambda: holes.control_same_call_name_bound_once(True),
    "holes.whole_value_beside_a_tuple_position": lambda: holes.whole_value_beside_a_tuple_position(True),
    "holes.control_tuple_positions_of_one_class": lambda: holes.control_tuple_positions_of_one_class(True),
    "holes.outside_class_beside_a_repository_class": lambda: holes.outside_class_beside_a_repository_class(io.StringIO()),
    "holes.outside_class_through_a_return": lambda: holes.outside_class_through_a_return(False),
    "holes.Factory.through_cls": lambda: holes.Factory.through_cls(False),
    "holes.Factory.through_self": lambda: holes.Factory().through_self(False),
    "holes.classmethod_through_the_class": lambda: holes.classmethod_through_the_class(False),
    "holes.lambda_return": lambda: holes.lambda_return(False),
    "holes.nonlocal_through_an_import": holes.nonlocal_through_an_import,
    "holes.nonlocal_through_a_class_body": holes.nonlocal_through_a_class_body,
    "holes.nonlocal_through_a_def": holes.nonlocal_through_a_def,
    "holes.from_a_generator": holes.from_a_generator,
    "holes.from_a_context_manager": lambda: holes.from_a_context_manager(False),
    "holes.control_method_that_itself_returns_several_values":
        lambda: holes.control_method_that_itself_returns_several_values(True, holes.Chooser()),
    "second_review.chained_same_method": lambda: second.chained_same_method(False),
    "second_review.chained_three_times": lambda: second.chained_three_times(False),
    "second_review.chained_static": lambda: second.chained_static(False),
    "second_review.chained_through_walrus": lambda: second.chained_through_walrus(False),
    "second_review.chained_in_parentheses": lambda: second.chained_in_parentheses(False),
    "second_review.chained_classmethod": lambda: second.chained_classmethod(False),
    "second_review.control_chain_of_one_class": lambda: str(second.control_chain_of_one_class().__class__.__name__),
    "second_review.module_attribute_rebound_between": lambda: second.module_attribute_rebound_between(True),
    "second_review.control_module_attribute_read_twice": lambda: second.control_module_attribute_read_twice(True),
    "second_review.through_a_generator_that_is_returned": second.through_a_generator_that_is_returned,
    "second_review.through_yield_from": second.through_yield_from,
    "second_review.through_identity": lambda: second.through_identity(False),
    "second_review.through_identity_and_a_name": lambda: second.through_identity_and_a_name(False),
    "second_review.through_each_of_a_list": second.through_each_of_a_list,
    "second_review.through_a_property_that_returns_a_generator": second.through_a_property_that_returns_a_generator,
    "second_review.through_partial": lambda: second.through_partial(False),
    "second_review.through_partial_called_at_once": lambda: second.through_partial_called_at_once(False),
    "second_review.through_copy": lambda: second.through_copy(False),
    "second_review.through_max": lambda: second.through_max(False),
    "second_review.through_ensure_future_inner": lambda: second.through_ensure_future(False),
    "second_review.through_an_instance_call": lambda: second.through_an_instance_call(False),
    "second_review.through_an_instance_call_at_once": lambda: second.through_an_instance_call_at_once(False),
    "second_review.through_an_instance_call_and_a_name": lambda: second.through_an_instance_call_and_a_name(False),
    "second_review.through_a_name_of_a_class_with_new": second.through_a_name_of_a_class_with_new,
    "second_review.control_function_that_returns_one_class": lambda: second.control_function_that_returns_one_class(True),
    "second_review.control_single_return_of_a_class": second.control_single_return_of_a_class,
    "narrowing.else_branch": lambda: narrowing.else_branch(animals.Beta()),
    "narrowing.elif_then_else": lambda: narrowing.elif_then_else(animals.Beta()),
    "narrowing.loop_in_the_else_branch": lambda: narrowing.loop_in_the_else_branch(animals.Beta(), [1]),
    "narrowing.display_in_the_else_branch": lambda: narrowing.display_in_the_else_branch(animals.Beta()),
    "narrowing.assert_in_another_branch": lambda: narrowing.assert_in_another_branch(animals.Beta(), False),
    "narrowing.true_branch": lambda: narrowing.true_branch(animals.Alpha()),
    "narrowing.control_annotated_parameter": lambda: narrowing.control_annotated_parameter(animals.Alpha()),
}


if __name__ == "__main__":
    print(json.dumps({subject: run() for subject, run in RUNS.items()}))
