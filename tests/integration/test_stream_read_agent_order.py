"""Verify stream read agent order."""

from __future__ import annotations

from test_stream_read import (
    _FakePath,
    _MISSING,
    _OVERFLOWING_SESSION,
    _assert_same_report,
    _attempt_over,
    _completed,
    _completed_sessions,
    _fake_reader,
    _group_lines,
    _group_options,
    _group_reader,
    _log_line,
    _numeric_pairs,
    _numeric_types,
    _outcome,
    _request,
    _row,
    _stream_read,
    _subagent_pairs,
    collision_store,
    pytest,
    stream_usage,
)


def test_read_report_and_subagent_rows_return_the_same_rows_on_a_mixed_stream(tmp_path):
    lines = [_log_line(_request("s"), _completed("s", 7), _completed("s", "general"),
                       _completed("s", _MISSING), _completed("s", 1.5), _completed("s", True))]
    reader = _group_reader(tmp_path, lines)
    report = stream_usage.read_report(reader)
    batch = stream_usage.subagent_rows(stream_usage.read_log_lines(lines).records)
    assert repr(report.subagent_rows) == repr(batch)
    assert [row.agent_type for row in batch] == [None, "general", True, 1.5, 7]
    _assert_same_report(lines)


def test_rows_within_a_session_come_in_the_cp_895_order():
    pairs, _ = _subagent_pairs([7, "b", _MISSING, 1.5, "a", True, 0, 10])
    assert [repr(agent_type) for _, agent_type in pairs] == [
        "None", "0", "'a'", "'b'", "True", "1.5", "7", "10",
    ]


def test_the_order_of_sessions_is_unchanged_by_the_agent_type_order():
    records = [
        _completed("B", 7), _completed("B", "z"), _completed(3, "y"), _completed(3, 2),
        _completed("A", "b"), _completed("A", 1),
    ]
    pairs = _completed_sessions([_log_line(*records)])
    assert pairs == [("A", "b"), ("A", 1), ("B", "z"), ("B", 7), (3, "y"), (3, 2)]


def test_equal_empty_agent_types_keep_first_read_order():
    first, _ = _subagent_pairs(["x", 0, _MISSING, "", False, 7])
    assert [repr(agent_type) for _, agent_type in first] == ["0", "None", "''", "'x'", "7"]
    second, _ = _subagent_pairs(["x", "", _MISSING, 0, 7])
    assert [repr(agent_type) for _, agent_type in second] == ["''", "None", "0", "'x'", "7"]


def test_seven_and_text_seven_stay_two_rows():
    pairs, _ = _subagent_pairs([7, "7"])
    assert [repr(agent_type) for _, agent_type in pairs] == ["'7'", "7"]


@pytest.mark.parametrize("held", [[1, 1.0, True], [True, 1.0, 1], [1.0, True, 1]])
def test_one_and_one_point_zero_and_true_merge_and_keep_the_first_value(held):
    pairs, report = _subagent_pairs(held + ["general"])
    assert [repr(agent_type) for _, agent_type in pairs] == ["'general'", repr(held[0])]
    assert [row.count for row in report.subagent_rows] == [1, 3]
    assert [row.duration_ms for row in report.subagent_rows] == [1000, 3000]


def test_the_sort_key_is_never_a_grouping_key():
    # Rows that tie on the key but are not natively equal stay separate rows in the report, and
    # the key itself is only an ordering token: it names no row and holds no row's values.
    tied = [_row("s", ""), _row("s", 0), _row("s", None)]
    keys = [_stream_read._subagent_sort_key(row) for row in tied]
    assert keys[0] == keys[1] == keys[2]
    pairs, report = _subagent_pairs(["", 0, _MISSING, "x"])
    assert [row.count for row in report.subagent_rows] == [1, 1, 1, 1]
    ordered = sorted(
        [_row("s", 7), _row("s", "b"), _row("s", None), _row("s", True)],
        key=_stream_read._subagent_sort_key,
    )
    assert [repr(row.agent_type) for row in ordered] == ["None", "'b'", "True", "7"]


def test_the_summary_names_the_numeric_values_of_every_session_once(tmp_path):
    entries = [[
        _completed("A", 10), _completed("A", "g"), _completed("B", True), _completed("B", ""),
        _completed("C", 1.5), _completed("C", _MISSING), _completed("D", 7), _completed("D", 0),
        _completed("E", 9), _completed("F", 7),
    ]]
    assert _numeric_types(tmp_path, entries) == ["True", "1.5", "7", "9", "10"]


def test_a_value_in_a_mixed_and_a_nonmixed_session_is_named_once(tmp_path):
    entries = [[_completed("A", 7), _completed("A", "g"), _completed("B", 7), _completed("C", 7)]]
    assert _numeric_types(tmp_path, entries) == ["7"]


@pytest.mark.parametrize("a_first", [True, False])
def test_the_first_eligible_representative_wins_in_either_arrival_order(tmp_path, a_first):
    z = [_completed("Z", 1), _completed("Z", "g")]
    y = [_completed("Y", True), _completed("Y", "g")]
    entries = [z + y] if a_first else [y + z]
    assert _numeric_types(tmp_path, entries) == (["1"] if a_first else ["True"])


def test_a_session_made_mixed_by_a_late_text_record_is_reported(tmp_path):
    entries = [[_completed("A", 7)], [_request("B")], [_completed("A", "late")]]
    assert _numeric_types(tmp_path, entries) == ["7"]


def test_empty_session_ids_are_one_session_and_equal_session_ids_are_one_session(tmp_path):
    entries = [[
        _completed(1, 7), _completed(1.0, "x"), _completed(True, 9),
        _completed(_MISSING, 1.5), _completed("", "y"), _completed(0, 3),
    ]]
    assert _numeric_types(tmp_path, entries) == ["1.5", "3", "7", "9"]


def test_the_summary_is_empty_before_a_report_after_close_and_on_an_unread_source(tmp_path):
    entries = [[_request("A"), _completed("A", 7), _completed("A", "general")]]
    reader = _group_reader(tmp_path, _group_lines(entries))
    with _attempt_over(reader) as attempt:
        assert attempt.agent_types_not_used == ()
        assert attempt.original().report is not None
        held = attempt.agent_types_not_used
        assert held == (7,) and isinstance(held, tuple)
    assert attempt.agent_types_not_used == ()
    unreadable = _fake_reader(_FakePath(open_error=PermissionError(13, "Permission denied")))
    with _attempt_over(unreadable) as nothing:
        assert nothing.original().report is None
        assert nothing.agent_types_not_used == ()


def test_the_summary_names_the_numeric_values_of_sessions_that_are_not_mixed(tmp_path):
    entries = [[_completed("A", 7), _completed("B", "general"), _completed("C", 1.5),
                _completed("C", 2)]]
    assert _numeric_types(tmp_path, entries) == ["1.5", "2", "7"]


def test_every_session_is_eligible_for_the_numeric_agent_type_summary(tmp_path):
    mixed = [[_completed("A", 7), _completed("A", "g")]]
    alone = [[_completed("A", 7)]]
    assert _numeric_types(tmp_path, mixed) == _numeric_types(tmp_path, alone) == ["7"]


def test_pair_order_equals_the_completed_row_order_under_shuffled_arrival(tmp_path):
    entries = [[
        _completed("B", 7), _completed("A", 9), _completed("A", 7), _completed("B", 7),
        _completed("A", 3), _completed(_MISSING, 2), _completed("B", "g"), _completed("B", 0),
        _completed("B", False), _completed("C", ""),
    ]]
    pairs = _numeric_pairs(tmp_path, entries)
    assert pairs == [
        ("None", "2"), ("'A'", "3"), ("'A'", "7"), ("'A'", "9"), ("'B'", "7"),
    ]
    reversed_entries = [list(reversed(entries[0]))]
    assert _numeric_pairs(tmp_path, reversed_entries) == pairs


@pytest.mark.parametrize("true_first", [True, False])
def test_equal_true_and_one_values_keep_the_first_arriving_representative_in_either_arrival_order(
    tmp_path, true_first
):
    held = [_completed("A", True), _completed("B", 1)]
    entries = [held if true_first else list(reversed(held))]
    reader = _group_reader(tmp_path, _group_lines(entries))
    with _attempt_over(reader) as attempt:
        assert attempt.original().report is not None
        assert [repr(v) for v in attempt.agent_types_not_used] == (
            ["True"] if true_first else ["1"]
        )
        pairs = [(session, repr(value)) for session, value in attempt.agent_type_sessions_not_used]
    assert pairs == [("A", "True"), ("B", "1")]


def test_summaries_are_empty_before_a_report_and_after_close_and_empty_from_a_failed_source(
    tmp_path,
):
    entries = [[_completed("A", 7), _completed("B", "g")]]
    reader = _group_reader(tmp_path, _group_lines(entries))
    with _attempt_over(reader) as attempt:
        assert attempt.agent_type_sessions_not_used == ()
        assert attempt.original().report is not None
        assert attempt.agent_type_sessions_not_used == (("A", 7),)
    assert attempt.agent_type_sessions_not_used == ()
    assert attempt.agent_types_not_used == ()
    unreadable = _fake_reader(_FakePath(open_error=PermissionError(13, "Permission denied")))
    with _attempt_over(unreadable) as nothing:
        assert nothing.original().report is None
        assert nothing.agent_type_sessions_not_used == ()
        assert nothing.agent_types_not_used == ()


def test_a_session_whose_requests_are_left_out_still_supplies_its_completed_agent_notice(
    tmp_path,
):
    entries = [
        _OVERFLOWING_SESSION,
        [_completed("B", 5), _completed("A", 7), _completed("A", "g")],
    ]
    reader = _group_reader(tmp_path, _group_lines(entries))
    with _attempt_over(reader, **_group_options(_stream_read._ModelPolicy.CHECK)) as attempt:
        assert attempt.recover(for_check=True) is not None
        assert attempt.agent_type_sessions_not_used == (("A", 7), ("B", 5))
        assert attempt.agent_types_not_used == (5, 7)


def test_a_recovered_report_publishes_the_summary_of_its_own_fold(tmp_path):
    entries = [_OVERFLOWING_SESSION, [_request("A"), _completed("A", 7), _completed("A", "g")]]
    reader = _group_reader(tmp_path, _group_lines(entries))
    options = _group_options(_stream_read._ModelPolicy.CHECK)
    with _attempt_over(reader, **options) as attempt:
        assert _outcome(attempt.original)[0] == "raised"
        assert attempt.agent_types_not_used == ()
        recovery = attempt.recover(for_check=True)
        assert recovery is not None
        assert attempt.agent_types_not_used == (7,)
    assert attempt.agent_types_not_used == ()


def test_a_mixed_stream_with_another_session_left_out_still_gives_check_the_complete_summary(
    tmp_path,
):
    # Session B is left out by the recovery; the mixed session is B's own, so the exclusion of
    # B's requests must not take its completed agents out of the summary.
    entries = [
        _OVERFLOWING_SESSION,
        [_completed("B", 5), _completed("B", "g"), _completed("A", 7), _completed("A", "g")],
    ]
    reader = _group_reader(tmp_path, _group_lines(entries))
    with _attempt_over(reader, **_group_options(_stream_read._ModelPolicy.CHECK)) as attempt:
        assert attempt.recover(for_check=True) is not None
        assert attempt.agent_types_not_used == (5, 7)


def test_a_cost_too_large_for_a_float_beside_a_mixed_session_still_stops_with_overflowerror():
    logs = [_log_line(_request("A"), _completed("A", 7), _completed("A", "general"),
                      _request("C", cost_usd=10**400))]
    outcome = _assert_same_report(logs)
    assert outcome[:2] == ("raised", OverflowError)
