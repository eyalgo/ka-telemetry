"""Verify stream read excluded sessions."""

from __future__ import annotations

from test_stream_read import (
    _EXCLUSION_OPTIONS,
    _EXCLUSION_STREAM,
    _MISSING,
    _assert_same_report,
    _completed,
    _excluding_report,
    _log_line,
    _outcome,
    _request,
    _stream_lines,
    collision_store,
    pytest,
)


def test_a_fold_with_no_exclusion_is_unchanged():
    lines = _stream_lines(_EXCLUSION_STREAM)
    for options in _EXCLUSION_OPTIONS:
        _assert_same_report(lines, None, **options)  # the default fold is the whole-file oracle's


@pytest.mark.parametrize(
    "excluded", [{"B"}, {"A", "C"}, {None}, {"B", None}, {"A", "B", "C", None}]
)
def test_excluding_a_session_equals_removing_its_request_records(excluded):
    excluded = frozenset(excluded)
    full = _stream_lines(_EXCLUSION_STREAM)
    removed = _stream_lines(_EXCLUSION_STREAM, without=excluded)
    for options in _EXCLUSION_OPTIONS:
        assert repr(_excluding_report(full, excluded=excluded, **options)) == repr(
            _excluding_report(removed, **options)
        ), options


def test_exclusion_leaves_the_unreadable_line_count_alone():
    entries = [[_request("B", cost_usd=1e308)], "garbage {", [_request("A")], [_request("B")]]
    report = _excluding_report(_stream_lines(entries), excluded=frozenset({"B"}))
    assert report.skipped_lines == 1  # the two lines holding only B's requests are not unreadable
    assert [row.session_id for row in report.rows] == ["A"]


def test_subagent_completed_records_of_an_excluded_session_stay():
    entries = [[_request("A"), _request("B")], [_completed("B"), _completed("A")]]
    full, removed = _stream_lines(entries), _stream_lines(entries, without={"B"})
    kept = _excluding_report(full, excluded=frozenset({"B"}))
    assert sorted(row.session_id for row in kept.subagent_rows) == ["A", "B"]
    for options in ({}, {"where": (("session.id", "A"),)}, {"where": (("session.id", "B"),)}):
        assert repr(_excluding_report(full, excluded=frozenset({"B"}), **options)) == repr(
            _excluding_report(removed, **options)
        )


def test_comparison_sides_are_computed_without_the_excluded_session():
    # Costs that only cancel in one order: a subtotal taken out of, or regrouped into, a side would
    # round differently from the side built from the surviving records alone.
    entries = [
        [_request("A", cost_usd=1e16, arm="x")],
        [_request("B", cost_usd=0.3, arm="x")],
        [_request("A", cost_usd=1.0, arm="x")],
        [_request("B", cost_usd=1e16, arm="x")],
        [_request("A", cost_usd=-1e16, arm="x")],
        [_request("C", cost_usd=0.1, arm="y")],
    ]
    comparison = ("arm", "x", "y")
    kept = _excluding_report(
        _stream_lines(entries), excluded=frozenset({"B"}), comparison=comparison
    )
    base = _excluding_report(_stream_lines(entries, without={"B"}), comparison=comparison)
    assert repr(kept.compare) == repr(base.compare)
    assert kept.compare.a.totals.cost_usd == base.compare.a.totals.cost_usd == 1.0


def test_a_resource_only_session_id_is_not_an_exclusion_key():
    entries = [[_request(_MISSING, cost_usd=3.0)], [_request("B", cost_usd=1.0)]]
    lines = _stream_lines(entries, resource={"session.id": "R"})
    unchanged = _excluding_report(lines)
    assert repr(_excluding_report(lines, excluded=frozenset({"R"}))) == repr(unchanged)
    gone = _excluding_report(lines, excluded=frozenset({None}))
    assert [row.session_id for row in gone.rows] == ["B"]


def test_an_excluded_key_absent_from_the_stream_changes_nothing():
    lines = _stream_lines(_EXCLUSION_STREAM)
    for excluded in (frozenset(), frozenset({"nobody"})):
        assert repr(_excluding_report(lines, excluded=excluded)) == repr(_excluding_report(lines))


def test_a_session_id_that_cannot_be_hashed_is_no_exclusion_key_and_fails_as_before():
    lines = [_log_line({"event.name": "api_request", "session.id": ["l"], "cost_usd": 1.0})]
    for excluded in (frozenset(), frozenset({"A"})):
        assert _outcome(lambda: _excluding_report(lines, excluded=excluded)) == _outcome(
            lambda: _excluding_report(lines)
        )
