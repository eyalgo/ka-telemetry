"""Verify stream read invalid lines."""

from __future__ import annotations

from test_stream_read import (
    _METRICS,
    _VALID_AMONG,
    _assert_same_report,
    _batch_report,
    _completed,
    _fold_report,
    _log_line,
    _rejected_line,
    _report_without_the_tally,
    _request,
    collision_store,
    stream_usage,
)


def test_a_rejected_line_among_valid_ones_leaves_the_report_unchanged():
    bad = _rejected_line(_request("s2", agent="a2", cost_usd=9.0), _completed("s2", "general"))
    with_bad = [_VALID_AMONG[0], bad, _VALID_AMONG[1], bad, _VALID_AMONG[2]]

    shown_with, tally_with = _report_without_the_tally(with_bad, _METRICS)
    shown_without, tally_without = _report_without_the_tally(_VALID_AMONG, _METRICS)

    assert (tally_without, tally_with) == (0, 2)
    assert shown_with == shown_without
    assert stream_usage.read_log_lines(with_bad).skipped == 2
    assert stream_usage.read_log_lines(_VALID_AMONG).skipped == 0
    batch = _batch_report(with_bad, _METRICS)
    assert repr(_fold_report(with_bad, _METRICS)) == repr(batch)


def test_a_stream_of_only_rejected_lines_gives_an_empty_report_and_a_tally():
    only_bad = [_rejected_line(), _rejected_line(_completed("s1", "general")), _rejected_line()]

    report = _assert_same_report(only_bad)[1]

    assert report.rows == () and report.subagent_rows == ()
    assert report.skipped_lines == 3


def test_a_rejected_line_with_a_matching_record_adds_nothing_under_where():
    where = (("session.id", "s2"),)
    bad = _rejected_line(_request("s2", agent="a2", cost_usd=9.0))
    with_bad = [_VALID_AMONG[0], bad, _VALID_AMONG[1]]
    without_bad = [_VALID_AMONG[0], _VALID_AMONG[1]]

    shown_with, tally = _report_without_the_tally(with_bad, where=where)
    shown_without, _ = _report_without_the_tally(without_bad, where=where)

    assert tally == 1 and shown_with == shown_without
    only_bad = _assert_same_report([bad], where=where)[1]
    assert only_bad.rows == () and only_bad.skipped_lines == 1


def test_a_rejected_line_with_a_labelled_record_adds_nothing_under_a_label_prefix():
    labelled = _request("s9", agent="a9", cost_usd=9.0, **{"team.name": "zeta"})
    bad = _rejected_line(labelled)
    kept = _log_line(_request("s2", agent="a2", cost_usd=1.5, **{"team.name": "alpha"}))
    with_bad = [kept, bad, _VALID_AMONG[2]]
    without_bad = [kept, _VALID_AMONG[2]]

    shown_with, tally = _report_without_the_tally(with_bad, prefix="team")
    shown_without, _ = _report_without_the_tally(without_bad, prefix="team")

    assert tally == 1 and shown_with == shown_without
    labels = [row.labels for row in _assert_same_report(with_bad, prefix="team")[1].rows]
    assert {"team.name": "alpha"} in labels
    assert all(row_labels.get("team.name") != "zeta" for row_labels in labels)
    # The control: read from a line of the right shape, the same record is a labelled row.
    readable = _assert_same_report([kept, _log_line(labelled)], prefix="team")[1]
    assert {"team.name": "zeta"} in [row.labels for row in readable.rows]


def test_a_rejected_line_adds_nothing_to_a_comparison():
    comparison = ("arm", "a", "b")
    bad = _rejected_line(
        _request("s8", **{"arm": "b"}, cost_usd=9.0), _request("s8", **{"arm": "a"}, cost_usd=9.0)
    )
    base = [
        _log_line(_request("s1", **{"arm": "a"}, cost_usd=0.5)),
        _log_line(_request("s2", **{"arm": "b"}, cost_usd=1.5)),
    ]
    with_bad = [base[0], bad, base[1]]

    shown_with, tally = _report_without_the_tally(with_bad, comparison=comparison)
    shown_without, _ = _report_without_the_tally(base, comparison=comparison)

    assert tally == 1 and shown_with == shown_without
    compared = _assert_same_report(with_bad, comparison=comparison)[1].compare
    assert (compared.a.run_count, compared.b.run_count) == (1, 1)
