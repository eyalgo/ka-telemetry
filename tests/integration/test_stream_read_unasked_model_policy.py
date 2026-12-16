"""Verify stream read unasked model policy."""

from __future__ import annotations

from test_stream_read import (
    _LinePort,
    _NUMBER_MODELS,
    _STRUCTURED_MODELS,
    _generated_stream,
    _log_line,
    _lookup_outcome,
    _lookup_over,
    _request,
    _rows_costing,
    _spilling,
    collision_store,
    itertools,
    pytest,
)


@pytest.mark.parametrize("order", ["text first", "number first"])
@pytest.mark.parametrize("kind", sorted(_NUMBER_MODELS))
def test_an_unasked_sessions_text_and_number_models_leave_the_match_in_place(kind, order):
    models = ["m", _NUMBER_MODELS[kind]]
    models = models if order == "text first" else models[::-1]
    lines = [
        _log_line(_request("A")),
        *(_log_line(_request("U", model=model)) for model in models),
    ]
    assert _lookup_over(_LinePort(lines), ["A"]) == ("A",)
    assert _lookup_over(_LinePort(lines[::-1]), ["A"]) == ("A",)


@pytest.mark.parametrize("position", ["before", "between", "after"])
@pytest.mark.parametrize("models", ["list", "object", "text beside list"])
def test_an_unasked_sessions_structured_model_leaves_the_match_in_place(models, position):
    unasked = {
        "list": [_STRUCTURED_MODELS["list"]],
        "object": [_STRUCTURED_MODELS["object"]],
        "text beside list": ["m", _STRUCTURED_MODELS["list"]],
    }[models]
    bad = [_log_line(_request("U", model=model)) for model in unasked]
    first = _log_line(_request("A"))
    second = _log_line(_request("A2", agent="a2"))
    lines = {
        "before": [*bad, first, second],
        "between": [first, *bad, second],
        "after": [first, second, *bad],
    }[position]
    assert _lookup_over(_LinePort(lines), ["A", "A2", "absent"]) == ("A", "A2")
    assert _lookup_over(_LinePort(lines), ["absent", "A2", "A", "A2"]) == ("A2", "A")


def test_a_text_and_number_model_alone_or_in_distinct_rows_keeps_its_old_answer():
    # `O` is asked and overflows, so it is left out only when `agents` finishes. The unasked
    # session's cost too large for a float stops `agents` unless the session is left out, and a
    # scalar model alone, or text and a scalar in rows of their own, leaves nothing out.
    overflowing = _rows_costing("O", 1e308, 1e308)
    stopper = _log_line(_request("U", agent="stopper", cost_usd=10**400))
    alone = [_log_line(_request("U", model=7)), stopper]
    distinct = [
        _log_line(_request("U", agent="a1", model="m")),
        _log_line(_request("U", agent="a2", model=7)),
        stopper,
    ]
    for unasked in (alone, distinct):
        lines = [_log_line(_request("A")), *overflowing, *unasked]
        assert _lookup_over(_LinePort(lines), ["A", "O"]) == ("A", "O")


def test_own_structured_values_beside_an_unasked_mixed_session_keep_the_match():
    own = _request("A", model=_STRUCTURED_MODELS["list"], run=_STRUCTURED_MODELS["object"])
    lines = [
        _log_line(own),
        _log_line(_request("U", model="m")),
        _log_line(_request("U", model=7)),
    ]
    assert _lookup_over(_LinePort(lines), ["A"]) == ("A",)


@pytest.mark.parametrize("shape", sorted(_STRUCTURED_MODELS))
def test_an_overflowing_asked_session_beside_clean_b_and_an_unasked_list_model_answers_b_alone(
    shape,
):
    lines = [
        *_rows_costing("A", 1e308, 1e308),
        _log_line(_request("B")),
        _log_line(_request("U", model=_STRUCTURED_MODELS[shape])),
    ]
    assert _lookup_over(_LinePort(lines), ["A", "B"]) == ("B",)
    assert _lookup_over(_LinePort(lines), ["B", "A"]) == ("B",)


@pytest.mark.parametrize("spilling", [False, True])
@pytest.mark.parametrize("seed", range(40))
def test_the_answer_equals_the_answer_with_each_value_made_ordinary(seed, spilling, monkeypatch):
    if spilling:
        _spilling(monkeypatch)
    stream, ordinary, asked = _generated_stream(seed)

    expected = _lookup_outcome(ordinary, asked)

    assert expected[0] == "value", (seed, asked)
    assert _lookup_outcome(stream, asked) == expected, (seed, asked)
    assert expected[1] == tuple(
        dict.fromkeys(session for session in asked if session in expected[1])
    ), (seed, asked)  # distinct ids, in the order first asked


@pytest.mark.parametrize("spilling", [False, True])
def test_a_late_record_changes_an_unasked_sessions_recovery(spilling, monkeypatch):
    # `O` is asked and overflows; it is left out only if `agents` finishes. `U`'s cost too large
    # for a float stops `agents`, unless `U` is left out for its models, which depends on whether
    # its text and number models share a row: a record that arrives late decides it.
    if spilling:
        _spilling(monkeypatch)
    overflowing = _rows_costing("O", 1e308, 1e308)
    stopper = _log_line(_request("U", agent="stopper", cost_usd=10**400))
    text = _log_line(_request("U", agent="same", model="m"))
    number_same_row = _log_line(_request("U", agent="same", model=7))
    number_other_row = _log_line(_request("U", agent="other", model=7))
    filler = [_log_line(_request("F", agent=f"filler-{n}")) for n in range(8)]
    base = [_log_line(_request("A")), *overflowing]

    for arrival in itertools.permutations([text, number_same_row, stopper]):
        lines = [*base, arrival[0], *filler, arrival[1], *filler, arrival[2]]
        assert _lookup_over(_LinePort(lines), ["A", "O"]) == ("A",), arrival
    for arrival in itertools.permutations([text, number_other_row, stopper]):
        lines = [*base, arrival[0], *filler, arrival[1], *filler, arrival[2]]
        assert _lookup_over(_LinePort(lines), ["A", "O"]) == ("A", "O"), arrival
    # Without the late number, `U` is clean and its stopper stops the command.
    assert _lookup_over(_LinePort([*base, text, *filler, stopper]), ["A", "O"]) == ("A", "O")


def test_a_session_that_is_not_recoverable_still_stops_the_lookup_beside_a_recovered_one():
    overflowing = _rows_costing("O", 1e308, 1e308)
    recovered = [
        _log_line(_request("U", model="m")),
        _log_line(_request("U", model=7)),
    ]
    stopper = _log_line(_request("V", agent="stopper", cost_usd=10**400))
    lines = [_log_line(_request("A")), *overflowing, *recovered, stopper]
    # `agents` stops on `V`, so the answer is the one the lookup gave before this change, which
    # raised on `U`'s models (the stopped-stream boundary).
    assert _lookup_outcome(lines, ["A", "O"]) == ("raised", TypeError)
