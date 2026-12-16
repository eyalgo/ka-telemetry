"""Verify stream read session rows."""

from __future__ import annotations

from test_stream_read import (
    _LinePort,
    _ORACLE_FIXTURES,
    _UNHASHABLE,
    _agents_command_shows,
    _log_line,
    _lookup_outcome,
    _lookup_over,
    _oracle_outcome,
    _request,
    collision_store,
    pytest,
    stream_usage,
)


def test_two_cost_values_that_overflow_in_one_row_leave_the_session_out():
    lines = [_log_line(_request("A", cost_usd=1e308)), _log_line(_request("A", cost_usd=1e308))]
    assert _lookup_over(_LinePort(lines), ["A"]) == ()


def test_overflow_across_records_of_one_export_leaves_the_session_out():
    lines = [_log_line(_request("A", cost_usd=1e308), _request("A", cost_usd=1e308))]
    assert _lookup_over(_LinePort(lines), ["A"]) == ()


def test_a_model_that_is_a_string_and_an_integer_in_one_row_leaves_the_session_out():
    lines = [_log_line(_request("A", model="m")), _log_line(_request("A", model=3))]
    assert _lookup_over(_LinePort(lines), ["A"]) == ()


def test_an_asked_sessions_structured_model_is_a_match():
    lines = [_log_line(_request("A", model=_UNHASHABLE))]
    assert _lookup_over(_LinePort(lines), ["A"]) == ("A",)


def test_an_asked_sessions_structured_row_key_part_is_a_match():
    lines = [_log_line(_request("A", run=_UNHASHABLE))]
    assert _lookup_over(_LinePort(lines), ["A"]) == ("A",)


@pytest.mark.parametrize("key", ["run", "source", "agent"])
@pytest.mark.parametrize("value", [_UNHASHABLE, {"stringValue": {"n": "x"}}, [], {}])
def test_every_structured_row_key_part_of_an_asked_session_is_a_match(key, value):
    lines = [_log_line(_request("A")), _log_line(_request("A", **{key: value}))]
    assert _lookup_over(_LinePort(lines), ["A"]) == ("A",)


def test_a_structured_model_beside_text_models_in_one_row_is_a_match():
    lines = [
        _log_line(_request("A", model="m")),
        _log_line(_request("A", model=_UNHASHABLE)),
        _log_line(_request("A", model="n")),
    ]
    assert _lookup_over(_LinePort(lines), ["A"]) == ("A",)


def test_a_structured_model_does_not_hide_a_text_and_number_pair_of_the_same_row():
    lines = [
        _log_line(_request("A", model=_UNHASHABLE)),
        _log_line(_request("A", model="m")),
        _log_line(_request("A", model=3)),
    ]
    assert _lookup_over(_LinePort(lines), ["A"]) == ()


@pytest.mark.parametrize("field", stream_usage.SUMMED_FIELDS)
def test_an_aggregate_failure_in_each_summed_field_leaves_the_session_out(field):
    lines = [
        _log_line(_request("A", **{field: 1e308})),
        _log_line(_request("A", **{field: 1e308})),
    ]
    assert _lookup_over(_LinePort(lines), ["A"]) == ()
    assert _lookup_over(_LinePort([*lines, _log_line(_request("C"))]), ["A", "C"]) == ("C",)


def test_one_failing_asked_session_leaves_the_ordinary_one_asked_with_it_in_place():
    lines = [
        _log_line(_request("A")),
        _log_line(_request("B", cost_usd=1e308)),
        _log_line(_request("B", cost_usd=1e308)),
    ]
    assert _lookup_over(_LinePort(lines), ["A", "B"]) == ("A",)


def test_a_structured_key_after_an_earlier_match_is_still_a_match():
    lines = [_log_line(_request("A")), _log_line(_request("A", run=_UNHASHABLE))]
    assert _lookup_over(_LinePort(lines), ["A"]) == ("A",)


def test_a_structured_value_on_one_asked_session_keeps_a_clean_asked_sessions_match():
    lines = [_log_line(_request("A", model=_UNHASHABLE)), _log_line(_request("B"))]
    assert _lookup_over(_LinePort(lines), ["A", "B"]) == ("A", "B")
    assert _lookup_over(_LinePort(lines), ["B", "absent", "A", "B"]) == ("B", "A")


@pytest.mark.parametrize("name", sorted(_ORACLE_FIXTURES))
def test_outcomes_equal_what_the_agents_command_shows(name, tmp_path):
    lines = _ORACLE_FIXTURES[name]
    shown = {
        session: _agents_command_shows(tmp_path, lines, session) for session in ("A", "U", "nobody")
    }
    for asked in (["A"], ["A", "U"], ["U", "A"], ["nobody"]):
        expected = tuple(dict.fromkeys(session for session in asked if shown[session]))
        assert _lookup_outcome(lines, asked) == ("value", expected), (name, asked)


def test_the_oracle_fixtures_cover_both_answers_and_both_failures():
    outcomes = {_oracle_outcome(lines, ["A"]) for lines in _ORACLE_FIXTURES.values()}
    assert ("value", ("A",)) in outcomes and ("value", ()) in outcomes
    assert ("raised", OverflowError) in outcomes and ("raised", TypeError) in outcomes
    assert ("raised", ValueError) in outcomes


def test_costs_in_different_rows_that_each_build_but_overflow_together_leave_the_session_out():
    lines = [_log_line(_request("A", agent=f"a{n}", cost_usd=1e308)) for n in range(4)]
    assert _lookup_over(_LinePort(lines), ["A"]) == ()


def test_an_unasked_session_with_text_and_number_models_does_not_stop_the_lookup():
    lines = [
        _log_line(_request("U", model="m")),
        _log_line(_request("U", model=3)),
        _log_line(_request("A")),
    ]
    assert _lookup_over(_LinePort(lines), ["A"]) == ("A",)
