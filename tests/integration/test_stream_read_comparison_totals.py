"""Verify stream read comparison totals."""

from __future__ import annotations

from test_stream_read import (
    _BIG,
    _FIGURES,
    _MISSING,
    _MODES,
    _RECOVERING_MODES,
    _across_sessions,
    _inputs,
    _request,
    _side_over,
    _stream_read,
    _unavailable,
    collision_store,
    math,
    pytest,
    stream_usage,
)


def test_strict_mode_side_group_is_what_it_was():
    finite = _side_over(_request("s1"), _request("s2", cost_usd=0.25))
    expected = finite.group("x")
    assert finite.group("x", totals_mode="strict") == expected
    assert expected.totals.cost_usd == 0.75 and expected.run_count == 2
    for keyword in ({}, {"totals_mode": "strict"}):
        overflowing = _side_over(*_across_sessions("cost_usd", _BIG, _BIG))
        with pytest.raises(OverflowError):
            overflowing.group("x", **keyword)


@pytest.mark.parametrize("mode", _RECOVERING_MODES)
def test_a_cost_that_overflows_across_sessions_is_left_out_with_its_means(mode):
    group = _side_over(*_across_sessions("cost_usd", _BIG, _BIG)).group("x", totals_mode=mode)
    assert group.totals.cost_usd is None
    assert group.mean_per_run.cost_usd is None
    assert group.mean_cost_per_run is None
    assert (group.totals.input_tokens, group.mean_per_run.input_tokens) == (20, 10.0)
    assert (group.totals.output_tokens, group.mean_per_run.output_tokens) == (10, 5.0)
    assert (group.totals.cache_read_tokens, group.mean_per_run.cache_read_tokens) == (0, 0.0)
    assert (group.totals.duration_ms, group.mean_per_run.duration_ms) == (200, 100.0)
    assert type(group.totals.input_tokens) is int and type(group.mean_per_run.input_tokens) is float


@pytest.mark.parametrize("figure", _FIGURES)
def test_each_of_the_six_figures_fails_independently(figure):
    group = _side_over(*_across_sessions(figure, _BIG, _BIG)).group("x", totals_mode="json")
    assert _unavailable(group) == {figure}
    means = {name: getattr(group.mean_per_run, name) for name in _FIGURES}
    assert {name for name, mean in means.items() if mean is None} == {figure}
    assert (group.mean_cost_per_run is None) == (figure == "cost_usd")


def test_several_figures_failing_together_leave_the_others_available():
    requests = _across_sessions("input_tokens", _BIG, _BIG, cost_usd=_BIG)
    group = _side_over(*requests).group("x", totals_mode="json")
    assert _unavailable(group) == {"input_tokens", "cost_usd"}
    assert group.totals.output_tokens == 10 and group.totals.duration_ms == 200
    assert group.mean_cost_per_run is None


@pytest.mark.parametrize("mode", _RECOVERING_MODES)
def test_opposite_infinities_across_sessions_are_left_out(mode):
    side = _side_over(*_across_sessions("cost_usd", math.inf, -math.inf))
    group = side.group("x", totals_mode=mode)
    assert _unavailable(group) == {"cost_usd"} and group.mean_cost_per_run is None


@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("nonfinite", [math.inf, -math.inf, math.nan], ids=repr)
def test_a_single_nonfinite_result_is_available(mode, nonfinite):
    alone = _side_over(_request("s1", cost_usd=nonfinite)).group("x", totals_mode=mode)
    summed = _side_over(*_across_sessions("cost_usd", nonfinite, 0.5)).group("x", totals_mode=mode)
    for group in (alone, summed):
        assert group.totals.cost_usd is not None and group.mean_cost_per_run is not None
        assert repr(group.totals.cost_usd) == repr(nonfinite)


@pytest.mark.parametrize("mode", _MODES)
def test_one_session_that_overflows_alone_still_raises(mode):
    side = _side_over(_request("s1", cost_usd=_BIG), _request("s1", cost_usd=_BIG))
    with pytest.raises(OverflowError):
        side.group("x", totals_mode=mode)


def test_a_none_session_counts_as_a_session():
    unnamed = _request(_MISSING, cost_usd=_BIG)
    beside_a_named_one = _side_over(unnamed, _request("s1", cost_usd=_BIG))
    assert beside_a_named_one.group("x", totals_mode="json").totals.cost_usd is None
    # Two requests that carry no session are one session, the identity `None`: nothing to recover.
    with pytest.raises(OverflowError):
        _side_over(unnamed, unnamed).group("x", totals_mode="json")


def test_text_mode_leaves_out_an_integer_cost_total_too_large_to_print():
    tall = 10**308
    requests = _across_sessions("cost_usd", tall, tall)
    in_text = _side_over(*requests).group("x", totals_mode="text")
    assert in_text.totals.cost_usd is None and in_text.mean_per_run.cost_usd is None
    assert in_text.mean_cost_per_run is None
    in_json = _side_over(*requests).group("x", totals_mode="json")
    assert in_json.totals.cost_usd == 2 * tall and type(in_json.totals.cost_usd) is int
    assert in_json.mean_cost_per_run == 1e308


def test_equal_compare_values_are_finalized_per_side():
    cost_fails = _side_over(*_across_sessions("cost_usd", _BIG, _BIG), value="x")
    input_fails = _side_over(*_across_sessions("input_tokens", _BIG, _BIG), value="x")
    first = cost_fails.group("x", totals_mode="json")
    second = input_fails.group("x", totals_mode="json")
    assert (_unavailable(first), _unavailable(second)) == ({"cost_usd"}, {"input_tokens"})
    assert first is not second and first.value == second.value == "x"


def test_mean_of_an_absent_total_is_absent():
    totals = stream_usage.CompareTotals(input_tokens=4, cost_usd=None)
    group = _stream_read._compare_group_of("x", 2, totals, {}, totals_factory=_inputs().values.CompareTotals, group_factory=_inputs().values.CompareGroup)
    assert group.mean_per_run.input_tokens == 2.0
    assert group.mean_per_run.cost_usd is None and group.mean_cost_per_run is None
    no_runs = _stream_read._compare_group_of("x", 0, stream_usage.CompareTotals(), {}, totals_factory=_inputs().values.CompareTotals, group_factory=_inputs().values.CompareGroup)
    assert no_runs.mean_cost_per_run == 0.0 and no_runs.mean_per_run.input_tokens == 0.0


def test_diff_and_ratio_need_both_costs():
    def group(cost):
        totals = stream_usage.CompareTotals(cost_usd=cost)
        return _stream_read._compare_group_of("x", 1, totals, {}, totals_factory=_inputs().values.CompareTotals, group_factory=_inputs().values.CompareGroup)

    def result(a, b):
        return _stream_read._compare_result_of("arm", "x", "y", a, b, result_factory=_inputs().values.CompareResult)

    for a, b in ((group(None), group(1.0)), (group(1.0), group(None)), (group(None), group(None))):
        assert (result(a, b).diff, result(a, b).ratio) == (None, None)
    assert (result(group(2.0), group(3.0)).diff, result(group(2.0), group(3.0)).ratio) == (1.0, 1.5)
    zero_mean = result(group(0.0), group(3.0))
    assert (zero_mean.diff, zero_mean.ratio) == (3.0, None)
    assert result(None, group(None)).diff is None


@pytest.mark.parametrize("mode", _RECOVERING_MODES)
def test_failure_computing_a_mean_from_available_totals_still_propagates(mode):
    side = _side_over(*_across_sessions("input_tokens", 10**400, 10**400))
    with pytest.raises(OverflowError):
        side.group("x", totals_mode=mode)
    with pytest.raises(OverflowError):
        _stream_read._compare_group_of("x", 1, stream_usage.CompareTotals(input_tokens=10**400), {}, totals_factory=_inputs().values.CompareTotals, group_factory=_inputs().values.CompareGroup)
