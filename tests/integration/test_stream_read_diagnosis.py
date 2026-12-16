"""Verify stream read diagnosis."""

from __future__ import annotations

from test_stream_read import (
    _BIG,
    _FIGURES,
    _MISSING,
    _UNHASHABLE_ATTRIBUTE_KEY,
    _diagnosis,
    _inputs,
    _log_line,
    _named,
    _pair,
    _request,
    _stream_read,
    collision_store,
    math,
    pytest,
)


@pytest.mark.parametrize("figure", _FIGURES)
def test_two_values_of_1e308_in_one_row_fail_that_figure(figure):
    found = _diagnosis([_pair(**{figure: _BIG})])
    assert found.excluded == {"B"}
    assert _named(found) == {"B": ((figure,), False)}


def test_several_figures_fail_together_in_the_fixed_order():
    found = _diagnosis([_pair(**{figure: _BIG for figure in reversed(_FIGURES)})])
    assert _named(found) == {"B": (_FIGURES, False)}
    some = _diagnosis([_pair(duration_ms=_BIG, cost_usd=_BIG, input_tokens=_BIG)])
    assert _named(some) == {"B": (("input_tokens", "cost_usd", "duration_ms"), False)}


@pytest.mark.parametrize(
    "values",
    [
        (math.inf, -math.inf),
        (-math.inf, math.inf),
        ("Infinity", "-Infinity"),
        (math.inf, 1.0, -math.inf),
    ],
)
def test_plus_and_minus_infinity_in_one_row_fail_the_figure(values):
    found = _diagnosis([[_request("B", cost_usd=value) for value in values]])
    assert _named(found) == {"B": (("cost_usd",), False)}


def test_two_whole_number_costs_of_10_to_the_308_fail_cost_usd():
    # Each converts to a float; their total as a whole number does not.
    found = _diagnosis([_pair(cost_usd=10**308)])
    assert _named(found) == {"B": (("cost_usd",), False)}


def test_1e308_1e308_minus_1e308_in_arrival_order_fails_but_other_orders_are_the_totals_own():
    def costs(*values):
        return _diagnosis([[_request("B", cost_usd=value) for value in values]])

    assert _named(costs(_BIG, _BIG, -_BIG)) == {"B": (("cost_usd",), False)}
    assert _named(costs(_BIG, -_BIG, _BIG)) == {}
    assert _named(costs(-_BIG, _BIG, _BIG)) == {}


def test_pure_integer_non_cost_totals_beyond_float_range_are_not_a_failure():
    found = _diagnosis([_pair(input_tokens=10**308, output_tokens=10**400)])
    assert found.excluded == frozenset() and found.left_out == ()


@pytest.mark.parametrize("value", [math.inf, -math.inf, math.nan])
def test_a_single_infinity_minus_infinity_or_nan_is_not_in_the_class(value):
    assert _diagnosis([[_request("B", cost_usd=value)]]).excluded == frozenset()


def test_one_value_too_large_for_a_float_on_its_own_is_not_in_the_class():
    assert _diagnosis([[_request("B", cost_usd=10**400)]]).excluded == frozenset()
    assert _diagnosis([[_request("B", cost_usd=10**400), _request("B", cost_usd=0.5)]]
                      ).excluded == frozenset()
    assert _diagnosis([[_request("B", input_tokens=10**400), _request("B", input_tokens=0.5)]]
                      ).excluded == frozenset()


def test_costs_that_overflow_only_across_rows_of_one_session_fail_cost_usd_over_the_shown_rows():
    two_rows = [_request("B", agent="main", cost_usd=_BIG), _request("B", agent="x", cost_usd=_BIG)]
    assert _named(_diagnosis([two_rows])) == {"B": (("cost_usd",), False)}
    # Added in the order the report lists its rows, highest cost first, whatever the source order.
    reordered = [
        _request("B", agent="a", cost_usd=-_BIG),
        _request("B", agent="b", cost_usd=_BIG),
        _request("B", agent="c", cost_usd=_BIG),
    ]
    assert _named(_diagnosis([reordered])) == {"B": (("cost_usd",), False)}
    # Whole numbers whose total is too large for a float, across rows.
    integers = [
        _request("B", agent="a", cost_usd=10**308),
        _request("B", agent="b", cost_usd=10**308),
    ]
    assert _named(_diagnosis([integers])) == {"B": (("cost_usd",), False)}
    # A model failure in one row does not hide it.
    mixed = [_request("B", agent="a", cost_usd=_BIG, model="m"), _request("B", agent="a", model=7),
             _request("B", agent="b", cost_usd=_BIG)]
    assert _named(_diagnosis([mixed])) == {"B": (("cost_usd",), True)}


def test_only_the_shown_rows_are_added_for_cross_row_cost():
    rows = [_request("B", agent="main", cost_usd=_BIG), _request("B", agent="x", cost_usd=_BIG)]
    only_x = _diagnosis([rows], where=(("agent.name", "x"),))
    assert only_x.excluded == frozenset() and only_x.left_out == ()
    assert _named(_diagnosis([rows], where=(("session.id", "B"),))) == {"B": (("cost_usd",), False)}


def test_costs_of_different_sessions_are_never_added_to_decide_a_session():
    found = _diagnosis([[_request("A", cost_usd=_BIG), _request("B", cost_usd=_BIG)]])
    assert found.excluded == frozenset() and found.left_out == ()


@pytest.mark.parametrize("other", [7, 7.5, True, False])
def test_text_with_a_number_or_a_boolean_in_one_row_fails_models(other):
    found = _diagnosis([[_request("B", model="m"), _request("B", model=other)]])
    assert _named(found) == {"B": ((), True)}


@pytest.mark.parametrize(
    "models",
    [("m", "n"), (7, 8.5), (True, False), (7, True)],
    ids=["all text", "all numeric", "all boolean", "number and boolean"],
)
def test_all_text_all_numeric_or_all_boolean_models_in_one_row_do_not_fail(models):
    found = _diagnosis([[_request("B", model=model) for model in models]])
    assert found.excluded == frozenset()


def test_models_in_different_rows_never_compare():
    rows = [_request("B", agent="a", model="m"), _request("B", agent="b", model=7)]
    assert _diagnosis([rows]).excluded == frozenset()


def test_list_and_object_models_are_not_a_model_diagnosis():
    for odd in ({"stringValue": ["x"]}, {"stringValue": {"k": "v"}}):
        assert _diagnosis([[_request("B", model=odd)]]).excluded == frozenset()
        assert _diagnosis([[_request("B", model="m"), _request("B", model=odd)]]
                          ).excluded == frozenset()
        assert _diagnosis([[_request("B", model="m"), _request("B", model=odd),
                            _request("B", model=7)]]).excluded == frozenset()


def test_a_model_failure_and_a_figure_failure_are_both_reported():
    both = [_request("B", model="m", cost_usd=_BIG), _request("B", model=7, cost_usd=_BIG)]
    assert _named(_diagnosis([both])) == {"B": (("cost_usd",), True)}
    split = [
        _request("B", agent="a", input_tokens=_BIG), _request("B", agent="a", input_tokens=_BIG),
        _request("B", agent="b", cost_usd=_BIG), _request("B", agent="b", cost_usd=_BIG),
    ]
    assert _named(_diagnosis([split])) == {"B": (("input_tokens", "cost_usd"), False)}


def test_a_failing_row_the_where_does_not_show_still_diagnoses_its_session():
    entries = [[_request("A"), *_pair("C", cost_usd=_BIG), *_pair("D", model="m")[:1],
                _request("D", model=7)]]
    unselected = _diagnosis(entries, where=(("session.id", "A"),))
    assert unselected.excluded == {"C", "D"} and unselected.left_out == ()
    # A session is named when the filter selects any of its requests, a good row of it included.
    rows = [_request("B", agent="ok", cost_usd=0.25), *_pair("B", agent="bad", cost_usd=_BIG)]
    named = _diagnosis([rows], where=(("agent.name", "ok"),))
    assert named.excluded == {"B"} and _named(named) == {"B": (("cost_usd",), False)}


def test_the_prefix_does_not_change_which_sessions_are_diagnosed():
    split_models = [
        _request("B", model="m", **{"team.k": "1"}),
        _request("B", model=7, **{"team.k": "2"}),
    ]
    split_costs = [_request("C", cost_usd=_BIG, **{"team.k": "1"}),
                   _request("C", cost_usd=_BIG, **{"team.k": "2"})]
    for prefix in (None, "team"):
        found = _diagnosis([split_models, split_costs], prefix=prefix)
        assert _named(found) == {"B": ((), True), "C": (("cost_usd",), False)}


def test_the_missing_session_id_is_one_session_and_a_resource_only_id_is_not():
    records = _pair(_MISSING, cost_usd=_BIG)
    found = _stream_read._diagnose(
        [_log_line(*records, resource={"session.id": "R"})], prefix=None, where=(), bindings=_inputs())
    assert found.excluded == {None}
    assert [(item.session_id, item.figures_not_added_up) for item in found.left_out] == [
        (None, ("cost_usd",))]
    assert found.left_out[0].session_id is None  # an identity, never its text
    resource_wins = _diagnosis([_pair("B", cost_usd=_BIG), _pair(_MISSING, cost_usd=0.5)])
    assert resource_wins.excluded == {"B"}


def test_no_selected_requests_gives_no_diagnostic_values():
    entries = [_pair("B", cost_usd=_BIG)]
    nothing = _diagnosis(entries, where=(("session.id", "Z"),))
    assert nothing.excluded == {"B"} and nothing.left_out == ()
    empty = _stream_read._diagnose([], prefix=None, where=(), bindings=_inputs())
    assert empty.excluded == frozenset() and empty.left_out == ()


def test_a_line_the_parser_refuses_or_a_key_nothing_can_hash_adds_no_diagnosis():
    entries = ["garbage {", _UNHASHABLE_ATTRIBUTE_KEY, [_request("B")]]
    assert _diagnosis(entries).excluded == frozenset()
    unhashable = [_log_line({"event.name": "api_request", "session.id": ["l"], "cost_usd": 1.0})]
    assert _stream_read._diagnose(unhashable, prefix=None, where=(), bindings=_inputs()).excluded == frozenset()
