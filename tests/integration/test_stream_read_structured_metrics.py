"""Verify stream read structured metrics."""

from __future__ import annotations

from test_stream_read import (
    _FakeHandle,
    _FakePath,
    _GROUP_POLICIES,
    _LABEL_LIST,
    _LABEL_OBJECT,
    _OVERFLOWING_B,
    _SESSION_A_LOGS,
    _attempt_over,
    _check_of,
    _fake_reader,
    _group_options,
    _group_reader,
    _log_line,
    _logs_path,
    _metric_export,
    _metric_line,
    _outcome,
    _read_metric_keys,
    _request,
    _session_attribute,
    collision_store,
    errno,
    json,
    pytest,
    stream_usage,
)


@pytest.mark.parametrize("policy", _GROUP_POLICIES)
@pytest.mark.parametrize("held", [_LABEL_LIST, _LABEL_OBJECT])
def test_a_data_point_with_a_structured_session_counts_towards_no_session(tmp_path, policy, held):
    report, keys = _read_metric_keys(tmp_path, [_metric_line((held, 0.5))], policy=policy)
    check = _check_of(report)
    assert (check.log_cost_usd, check.metric_cost_usd) == (0.5, None)  # `no metric export`
    assert report.metrics_state is stream_usage.ReadState.READ
    assert keys == ("session.id",)


def test_the_point_is_kept_beside_a_good_point_of_session_a(tmp_path):
    report, keys = _read_metric_keys(tmp_path, [_metric_line((_LABEL_LIST, 0.75), ("A", 0.5))])
    assert _check_of(report).metric_cost_usd == 0.5
    assert keys == ("session.id",)


@pytest.mark.parametrize("held", [_LABEL_LIST, _LABEL_OBJECT])
def test_an_invalid_cost_on_a_structured_session_point_counts_against_no_session(tmp_path, held):
    report, keys = _read_metric_keys(tmp_path, [_metric_line((held, "x"), ("A", 0.5))])
    check = _check_of(report)
    assert (check.metric_cost_usd, check.invalid_metric_cost_count) == (0.5, 0)
    assert keys == ("session.id",)


def test_a_good_session_with_an_invalid_cost_still_counts_against_that_session(tmp_path):
    metrics = [_metric_line(("A", "x"), ("A", 0.5))]
    report, keys = _read_metric_keys(tmp_path, metrics)
    plain, _ = _read_metric_keys(tmp_path, metrics, group=False)
    assert _check_of(report).invalid_metric_cost_count == 1
    assert keys == () and repr(report) == repr(plain)


def test_duplicate_session_ids_with_a_structured_effective_value_leave_no_session(tmp_path):
    text = _session_attribute("A")
    structured = _session_attribute(_LABEL_LIST)
    last_wins, keys = _read_metric_keys(tmp_path, [_metric_export(([text, structured], 0.5))])
    assert _check_of(last_wins).metric_cost_usd is None  # the earlier text does not resurface
    assert keys == ("session.id",)
    kept, none = _read_metric_keys(tmp_path, [_metric_export(([structured, text], 0.5))])
    assert _check_of(kept).metric_cost_usd == 0.5 and none == ()  # the effective value is text


def test_an_unreadable_line_names_nothing_even_after_a_structured_sibling(tmp_path):
    structured = [_session_attribute(_LABEL_LIST)]
    unreadable = [{"key": ["k"], "value": {}}]  # a key that is an array stops the whole line
    metrics = [_metric_export((structured, 0.5), (unreadable, 0.25)), _metric_line(("A", 0.5))]
    report, keys = _read_metric_keys(tmp_path, metrics)
    assert report.skipped_metric_lines == 1
    assert _check_of(report).metric_cost_usd == 0.5
    assert keys == ()


def test_malformed_json_and_a_missing_body_are_skipped_as_before(tmp_path):
    metrics = ["not json", json.dumps({"no": "body"}), _metric_line((_LABEL_LIST, 0.5))]
    report, keys = _read_metric_keys(tmp_path, metrics)
    assert report.skipped_metric_lines == 2
    assert keys == ("session.id",)


def test_other_metric_names_and_resource_session_ids_are_untouched(tmp_path):
    other = _metric_export(([_session_attribute(_LABEL_LIST)], 0.5), name="other.metric")
    resource = _metric_export(
        ([_session_attribute("A")], 0.5), resource={"session.id": _LABEL_LIST}
    )
    for metrics in ([other], [resource]):
        report, keys = _read_metric_keys(tmp_path, metrics)
        plain, _ = _read_metric_keys(tmp_path, metrics, group=False)
        assert keys == () and repr(report) == repr(plain)


@pytest.mark.parametrize("held", [{"intValue": 7}, {"doubleValue": 1.5}, {"boolValue": True}])
def test_numbers_in_session_id_are_used_as_today(tmp_path, held):
    metrics = [_metric_line((held, 0.5), ("A", 0.25))]
    report, keys = _read_metric_keys(tmp_path, metrics)
    plain, _ = _read_metric_keys(tmp_path, metrics, group=False)
    assert keys == () and repr(report) == repr(plain)


def test_many_points_in_one_export_keep_their_order_and_values(tmp_path):
    points = [("A", 0.25), (_LABEL_LIST, 0.125), ("A", 0.5), (_LABEL_OBJECT, 1.0), ("B", 2.0)]
    logs = [_log_line(_request("A", cost_usd=0.75), _request("B", cost_usd=2.0))]
    report, keys = _read_metric_keys(tmp_path, [_metric_line(*points)], logs=logs)
    assert (_check_of(report).metric_cost_usd, _check_of(report, "B").metric_cost_usd) == (0.75, 2.0)
    assert keys == ("session.id",)


def test_metric_repetition_gives_one_name(tmp_path):
    metrics = [_metric_line(*([(_LABEL_LIST, 0.5)] * 4))] * 3
    _, keys = _read_metric_keys(tmp_path, metrics)
    assert keys == ("session.id",)


def test_metric_snapshot_is_empty_before_a_report_with_the_option_off_and_after_close(tmp_path):
    logs = [_log_line(_request("A", cost_usd=0.5), *_OVERFLOWING_B)]
    reader = _group_reader(tmp_path, logs, [_metric_line((_LABEL_LIST, 0.5))])
    with _attempt_over(reader, **_group_options("agents-text")) as attempt:
        assert attempt.metric_keys_not_used == ()
        assert _outcome(attempt.original)[0] == "raised"
        assert attempt.metric_keys_not_used == ()
        assert attempt.recover() is not None
        first = attempt.metric_keys_not_used
        assert first == ("session.id",)
        assert attempt.recover() is not None and attempt.metric_keys_not_used == first
    assert first == ("session.id",) and attempt.metric_keys_not_used == ()
    off = _group_reader(tmp_path, _SESSION_A_LOGS, [_metric_line(("A", 0.5))])
    with _attempt_over(off, omit_structured_row_keys=True) as plain:
        plain.original()
        assert plain.metric_keys_not_used == ()


def test_evidence_from_a_metrics_read_that_fails_is_discarded(tmp_path):
    good = _metric_line((_LABEL_LIST, 0.5)).encode() + b"\n"
    failure = OSError(errno.EIO, "Input/output error")
    metrics = _FakePath(_FakeHandle([good, good], read_error=failure))
    logs = [_log_line(_request("A", cost_usd=0.5), *_OVERFLOWING_B)]
    with _attempt_over(_fake_reader(_logs_path(logs), metrics), **_group_options()) as attempt:
        recovery = attempt.recover()
        assert recovery.result.report.metrics_state is stream_usage.ReadState.UNOPENABLE
        assert attempt.metric_keys_not_used == ()
        assert metrics.opened == 1  # the one outcome is shared across the recovery


def test_the_legacy_parser_still_raises_on_a_structured_session():
    import inspect

    with pytest.raises(TypeError):
        stream_usage._parse_metric_lines([_metric_line((_LABEL_LIST, "x"))])
    assert list(inspect.signature(stream_usage._parse_metric_lines).parameters) == ["lines"]
