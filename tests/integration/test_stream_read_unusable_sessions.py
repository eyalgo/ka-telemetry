"""Verify stream read unusable sessions."""

from __future__ import annotations

from test_stream_read import (
    _CLEAN_B,
    _LinePort,
    _MISSING,
    _STOPPER,
    _STOPPING_NEIGHBOURS,
    _UNHASHABLE,
    _log_line,
    _lookup_outcome,
    _lookup_over,
    _one_row_costing,
    _request,
    _rows_costing,
    _spilling,
    collision_store,
    pytest,
)


def test_an_asked_session_with_two_overflowing_costs_gets_no_pointer():
    across_rows = _rows_costing("A", 1e308, 1e308)
    assert _lookup_over(_LinePort(across_rows), ["A"]) == ()
    assert _lookup_over(_LinePort([*across_rows, _CLEAN_B]), ["A", "B"]) == ("B",)
    # In one row, the session's own sum fails and it is left out alone.
    same_row = _one_row_costing("A", 1e308, 1e308)
    assert _lookup_outcome(same_row, ["A"]) == ("value", ())
    assert _lookup_outcome([*same_row, _CLEAN_B], ["A", "B"]) == ("value", ("B",))


@pytest.mark.parametrize("extra", ["nothing", "a list run id", "a structured model"])
def test_an_asked_session_with_text_and_number_models_gets_no_pointer(extra):
    # The session is left out for its models, and no other session asked with it loses its place.
    # With the list run id taken off, the two records are one row (the other has none).
    listed = extra == "a list run id"
    lines = [
        _log_line(_request("A", model="m", run=_UNHASHABLE if listed else "r1")),
        _log_line(_request("A", model=7, run=_MISSING if listed else "r1")),
    ]
    if extra == "a structured model":
        lines.append(_log_line(_request("A", agent="other", model=_UNHASHABLE)))
    assert _lookup_outcome(lines, ["A"]) == ("value", ())
    assert _lookup_outcome([*lines, _CLEAN_B], ["A", "B"]) == ("value", ("B",))


@pytest.mark.parametrize("spilling", [False, True])
@pytest.mark.parametrize(
    "unasked",
    [
        pytest.param(_one_row_costing("U", 1e308, 1e308), id="a row whose costs overflow"),
        pytest.param([_log_line(_request("U", run=_UNHASHABLE))], id="a structured row key"),
        pytest.param(
            [_log_line(_request("U", run=_UNHASHABLE)), *_one_row_costing("U", 1e308, 1e308)],
            id="a structured row key and a row whose costs overflow",
        ),
    ],
)
def test_an_overflowing_session_beside_an_unasked_blocker_agents_recovers_from_gets_no_pointer(
    unasked, spilling, monkeypatch
):
    # The owner-ruled cases: `agents` finishes and leaves `A` out, where the lookup used to keep it.
    if spilling:
        _spilling(monkeypatch)
    lines = [*_rows_costing("A", 1e308, 1e308), *unasked]
    assert _lookup_over(_LinePort(lines), ["A"]) == ()
    assert _lookup_over(_LinePort([*unasked, *lines]), ["A"]) == ()
    assert _lookup_over(_LinePort([*lines, _CLEAN_B]), ["A", "B"]) == ("B",)


def test_an_overflowing_session_beside_a_cost_too_large_for_a_float_keeps_its_old_answer():
    lines = [*_rows_costing("A", 1e308, 1e308), _STOPPER]
    assert _lookup_over(_LinePort(lines), ["A"]) == ("A",)
    assert _lookup_over(_LinePort(lines[::-1]), ["A"]) == ("A",)


@pytest.mark.parametrize("place", ["before", "after", "around"])
@pytest.mark.parametrize("name", sorted(_STOPPING_NEIGHBOURS))
def test_a_structured_value_before_or_after_a_stopping_cost_keeps_the_baseline_answer(name, place):
    # `agents` stops on the cost too large for a float, so the answer is the one the lookup gave
    # before this change, whatever sits beside the cost: the unasked model that stops the lookup
    # there is raised, and no id is newly matched.
    neighbour = _STOPPING_NEIGHBOURS[name]
    base = [*_rows_costing("A", 1e308, 1e308), _CLEAN_B]
    lines = {
        "before": [*neighbour, _STOPPER, *base],
        "after": [_STOPPER, *base, *neighbour],
        "around": [neighbour[0], _STOPPER, *base, *neighbour[1:]],
    }[place]
    assert _lookup_outcome(lines, ["A", "B"]) == ("raised", TypeError)


@pytest.mark.parametrize("place", ["before", "after"])
def test_an_asked_sessions_own_structured_model_beside_a_stopping_cost_keeps_the_baseline(place):
    own = _log_line(_request("A", model=_UNHASHABLE))
    lines = [_STOPPER, own] if place == "after" else [own, _STOPPER]
    # The baseline fails the call on the asked session's own list model.
    assert _lookup_outcome(lines, ["A"]) == ("raised", TypeError)


def test_an_unasked_structured_key_beside_a_stopping_cost_keeps_the_baseline_answer():
    lines = [
        *_rows_costing("A", 1e308, 1e308),
        _log_line(_request("W", run=_UNHASHABLE)),
        _STOPPER,
    ]
    assert _lookup_over(_LinePort(lines), ["A"]) == ("A",)


@pytest.mark.parametrize("spilling", [False, True])
def test_a_recoverably_excluded_unasked_session_does_not_keep_an_apparent_blocker(
    spilling, monkeypatch
):
    if spilling:
        _spilling(monkeypatch)
    overflowing = [_log_line(_request("A")), *_rows_costing("O", 1e308, 1e308)]
    # `U`'s costs overflow in one row, so `agents` leaves it out, and the cost too large for a
    # float on its other row goes with it: nothing stops the command and `O` is left out.
    left_out = [*_one_row_costing("U", 1e308, 1e308), _STOPPER]
    assert _lookup_over(_LinePort([*overflowing, *left_out]), ["A", "O"]) == ("A",)
    assert _lookup_over(_LinePort([*left_out, *overflowing]), ["A", "O"]) == ("A",)
    # A session that is not recoverable still stops it.
    assert _lookup_over(_LinePort([*overflowing, _STOPPER]), ["A", "O"]) == ("A", "O")
    still_stopped = [*overflowing, *left_out, _log_line(_request("V", cost_usd=10**400))]
    assert _lookup_over(_LinePort(still_stopped), ["A", "O"]) == ("A", "O")


@pytest.mark.parametrize("spilling", [False, True])
def test_a_left_out_session_stays_left_out_when_key_removal_merges_rows(spilling, monkeypatch):
    if spilling:
        _spilling(monkeypatch)
    # Taking the list `workflow.run_id` off its record puts the two costs in one row, which
    # overflows, so `U` is left out and its other row's cost too large for a float stops nothing.
    merged = [
        _log_line(_request("U", agent="x", run=_UNHASHABLE, cost_usd=1e308)),
        _log_line(_request("U", agent="x", run=_MISSING, cost_usd=1e308)),
    ]
    lines = [_log_line(_request("A")), *_rows_costing("O", 1e308, 1e308), *merged, _STOPPER]
    assert _lookup_over(_LinePort(lines), ["A", "O"]) == ("A",)
    # With the two rows told apart they add up, `U` stays, and its cost stops the command.
    apart = [
        _log_line(_request("U", agent="x", run="r1", cost_usd=1e308)),
        _log_line(_request("U", agent="x", run="r2", cost_usd=1e308)),
    ]
    lines = [_log_line(_request("A")), *_rows_costing("O", 1e308, 1e308), *apart, _STOPPER]
    assert _lookup_over(_LinePort(lines), ["A", "O"]) == ("A", "O")


@pytest.mark.parametrize("spilling", [False, True])
def test_a_ranked_intermediate_overflow_with_later_cancellation_keeps_its_answer(
    spilling, monkeypatch
):
    if spilling:
        _spilling(monkeypatch)
    blocker = _one_row_costing("U", 1e308, 1e308)  # recoverable: `agents` finishes
    cancelled = _rows_costing("A", 1e308, -1e308, 1e308 / 4)
    overflowing = _rows_costing("A", 1e308, 1e308, -1e308)
    assert _lookup_over(_LinePort([*cancelled, *blocker]), ["A"]) == ("A",)
    assert _lookup_over(_LinePort([*overflowing, *blocker]), ["A"]) == ()


@pytest.mark.parametrize("beside", ["nothing", "an unasked list model", "an own list run id"])
@pytest.mark.parametrize("failure", ["a one-row overflow", "text and a number"])
def test_an_asked_rows_own_one_row_failure_leaves_only_its_session_out_beside_structured_values(
    failure, beside
):
    own = {
        "a one-row overflow": (_one_row_costing("A", 1e308, 1e308), OverflowError),
        "text and a number": (
            [_log_line(_request("A", model="m")), _log_line(_request("A", model=7))],
            TypeError,
        ),
    }[failure]
    extra = {
        "nothing": [],
        "an unasked list model": [_log_line(_request("U", model=_UNHASHABLE))],
        "an own list run id": [_log_line(_request("A", agent="other", run=_UNHASHABLE))],
    }[beside]
    outcome = _lookup_outcome([*own[0], _CLEAN_B, *extra], ["A", "B"])
    assert outcome == ("value", ("B",))
