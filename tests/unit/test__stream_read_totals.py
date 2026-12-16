"""Characterize the exact incremental accumulator against the established batch total."""

from __future__ import annotations

import math
import random

from ka_telemetry import _stream_read_totals as _stream_read, stream_usage


def _outcome(produce):
    """What `produce()` came to: the value, or the type and message of what it raised."""
    try:
        return ("value", produce())
    except Exception as failure:  # the test compares failures, so it must catch any
        return ("raised", type(failure), str(failure))


def _base_total(values):
    return _outcome(lambda: stream_usage._total(list(values)))


def _folded_total(values):
    def produce():
        total = _stream_read._Total()
        for value in values:
            total.add(value)
        return total.result()

    return _outcome(produce)


def _assert_total_matches_the_base(values):
    expected = _base_total(values)
    actual = _folded_total(values)
    assert actual[0] == expected[0], (values, expected, actual)
    if expected[0] == "value":
        assert type(actual[1]) is type(expected[1]), (values, expected, actual)
        assert repr(actual[1]) == repr(expected[1]), (values, expected, actual)
    else:
        assert actual[1:] == expected[1:], (values, expected, actual)


# ── Task 1: the incremental numeric total ────────────────────────────────────


def test_integer_only_total_stays_an_int():
    _assert_total_matches_the_base([1, 2, 3])
    _assert_total_matches_the_base([10**30, -5, 7])
    _assert_total_matches_the_base([])
    assert type(_folded_total([4, 5])[1]) is int


def test_late_float_gives_the_fsum_result():
    _assert_total_matches_the_base([1, 2, 3, 0.5])
    _assert_total_matches_the_base([10**17 + 1, 1, 0.5])
    assert type(_folded_total([1, 2, 0.5])[1]) is float


def test_float_first_then_integers_gives_the_fsum_result():
    _assert_total_matches_the_base([0.5, 1, 2])
    _assert_total_matches_the_base([0.1, 0.2, 0.3, 1, 2])
    _assert_total_matches_the_base([2, 1, 0.5])


def test_integers_beyond_float_precision_convert_individually():
    values = [2**53 + 1] * 6 + [0.5]
    _assert_total_matches_the_base(values)
    assert _folded_total(values)[1] != float(sum(values[:6])) + 0.5
    _assert_total_matches_the_base([2**60 + 1, 2**60 + 3, -(2**60), 0.25])


def test_cancelling_values_total_exactly():
    _assert_total_matches_the_base([1e100, 1.0, -1e100])
    assert _folded_total([1e100, 1.0, -1e100]) == ("value", 1.0)
    _assert_total_matches_the_base([0.1] * 10 + [-1.0])


def test_extreme_exponents_match_the_base():
    _assert_total_matches_the_base([1e308, 1e-308, -1e308])
    _assert_total_matches_the_base([5e-324] * 3)
    _assert_total_matches_the_base([1.7976931348623157e308, 2.0**970])
    _assert_total_matches_the_base([1e308, 1e-300, 1e-320, -1e308, 4.9e-324])


def test_nonfinite_and_overflow_match_the_base():
    infinity, nan = math.inf, math.nan
    for values in (
        [infinity, 1.0],
        [1.0, -infinity],
        [nan, 1.0],
        [infinity, nan],
        [infinity, -infinity],
        [1e308, 1e308],
        [1e308, 1e308, -1e308],
        [1e308, 1e308, infinity],
        [infinity, 10**400],
        [10**400, 1.5],
        [1.5, 10**400, infinity],
        [1e308, 1e308, 10**400],
        [-infinity, infinity, 3],
    ):
        _assert_total_matches_the_base(values)


def test_pending_float_failure_does_not_break_an_integer_only_total():
    _assert_total_matches_the_base([10**400, 1])
    assert _folded_total([10**400, 1]) == ("value", 10**400 + 1)
    _assert_total_matches_the_base([1, 10**400, 2, 10**400])


def test_repeated_additions_do_not_grow_retained_state():
    generator = random.Random(2026)
    total = _stream_read._Total()
    for _ in range(20000):
        total.add(generator.choice([1, 7, 0.1, 1e-300, 1e300, -1e300, 3.5, 2**70]))
    assert len(total._partials) < 50


def test_random_mixtures_match_the_base():
    generator = random.Random(24)
    pool = [0, 1, -1, 2**53 + 1, 10**20, 0.1, 0.25, -0.7, 1e-300, 1e300, -1e300, 5e-324, 3.5]
    for _ in range(300):
        values = [generator.choice(pool) for _ in range(generator.randint(0, 12))]
        _assert_total_matches_the_base(values)


