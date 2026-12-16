"""Verify stream read report fold."""

from __future__ import annotations

from test_stream_read import (
    _DECODER_FAILURE_LINE,
    _MISSING,
    _REJECTED_METRICS_LINES,
    _UNHASHABLE_ATTRIBUTE_KEY,
    _assert_same_report,
    _attributes,
    _batch_report,
    _completed,
    _completed_line_with_unhashable_session,
    _fail_the_log_decoder_on_the_marker_line,
    _fold_report,
    _inputs,
    _log_line,
    _metric_line,
    _rendered,
    _request,
    _retained,
    _stream_read,
    collision_store,
    json,
    math,
    pytest,
    stream_usage,
)


def test_fold_matches_the_batch_rows_for_repeated_and_interleaved_groups():
    logs = [
        _log_line(
            _request("s1", agent="a1", cost_usd=0.25), _request("s1", agent="a2", cost_usd=0.5)
        ),
        _log_line(_request("s2", agent="a1", cost_usd=0.25, model="m2")),
        _log_line(_request("s1", agent="a1", cost_usd=0.125, model="m2")),
        _log_line(_request("s1", agent="a2", cost_usd=0.5, model=_MISSING)),
        "",
        "not json",
        _log_line(_request("s2", agent="a1", cost_usd=0.25, input_tokens=2.5)),
        _log_line(_request("s3", agent=_MISSING, run=_MISSING, source=_MISSING, cost_usd=0.5)),
    ]
    outcome = _assert_same_report(logs)
    rows = outcome[1].rows
    # The ties keep the order each group first appeared in, and the fold must not reorder them.
    assert [(row.session_id, row.agent_name) for row in rows][:3] == [
        ("s1", "a2"),
        ("s2", "a1"),
        ("s3", None),
    ]
    assert outcome[1].skipped_lines == 1
    _assert_same_report([])
    _assert_same_report(["", "   "])


def test_prefix_labels_resource_fallback_and_filters_match_the_batch():
    logs = [
        _log_line(
            _request("s1", **{"team.name": "alpha", "team.run_id": "x"}),
            _request("s1", **{"team.name": "beta", "team.run_id": "x"}),
            resource={"team.name": "gamma", "deployment": "prod"},
        ),
        _log_line(
            _request("s2", **{"team.name": "alpha\x00" + "00E9"}),
            _request("s2"),
            resource={"deployment": "dev", "team.run_id": "y"},
        ),
        _log_line(_request("s3", agent="a9"), resource={"deployment": "prod"}),
    ]
    _assert_same_report(logs, prefix="team")
    _assert_same_report(logs, where=(("deployment", "prod"),))
    _assert_same_report(logs, prefix="team", where=(("team.name", "alpha"), ("deployment", "dev")))
    _assert_same_report(logs, prefix="team", where=(("team.name", "alpha\u00e9"),))
    _assert_same_report(logs, where=(("agent.name", "nothing-has-this"),))
    _assert_same_report(logs, where=(("absent.key", "None"),))
    with_prefix = _assert_same_report(logs, prefix="team")[1]
    assert any(row.labels for row in with_prefix.rows)


def test_session_check_rounds_per_row_then_per_session():
    # Row one's cost is 0.1 + 0.2 rounded once; the session adds row two's 0.3 to that. Summing
    # the three request costs together would give 0.6, not the 0.6000000000000001 the check shows.
    logs = [
        _log_line(
            _request("s1", agent="a1", cost_usd=0.1), _request("s1", agent="a2", cost_usd=0.3)
        ),
        _log_line(_request("s1", agent="a1", cost_usd=0.2)),
        _log_line(_request("s2", agent="a3", cost_usd=1.0)),
    ]
    metrics = [_metric_line(("s1", 0.6), ("s2", 1.0))]
    unfiltered = _assert_same_report(logs, metrics)[1]
    assert {c.session_id: c.log_cost_usd for c in unfiltered.metrics_check}["s1"] == 0.1 + 0.2 + 0.3
    assert unfiltered.metrics_check[0].log_cost_usd != math.fsum([0.1, 0.3, 0.2])
    # A filter that selects part of the session still holds the metric against the whole session.
    filtered = _assert_same_report(logs, metrics, where=(("agent.name", "a2"),))[1]
    assert [c.session_id for c in filtered.metrics_check] == ["s1"]
    assert filtered.metrics_check[0].log_cost_usd == unfiltered.metrics_check[0].log_cost_usd
    _assert_same_report(logs, metrics, prefix="team")


def test_metric_deltas_add_in_encounter_order():
    logs = [
        _log_line(
            _request("s1", cost_usd=1.0), _request("s2", cost_usd=2.0), _request("s3", cost_usd=3.0)
        )
    ]
    metrics = [
        _metric_line(("s1", 1e16), ("s2", 0)),
        _metric_line(("s1", 1.0, "asDouble"), ("orphan", 4.0)),
        _metric_line(("s1", -1e16), (None, 9.0), ("s2", 0, "asInt")),
        _metric_line(("s1", 5, "asInt"), ("s1", None, "asInt")),
    ]
    report = _assert_same_report(logs, metrics)[1]
    by_session = {c.session_id: c for c in report.metrics_check}
    # Added one delta at a time: 1e16 + 1.0 loses the 1.0, the next delta cancels the 1e16.
    assert by_session["s1"].metric_cost_usd == 5.0
    assert by_session["s2"].metric_cost_usd == 0.0  # a zero metric is a metric
    assert by_session["s3"].metric_cost_usd is None  # no metric at all
    assert "orphan" not in by_session  # a metric session with no log rows is not checked
    _assert_same_report(logs, [])
    _assert_same_report(logs, None)
    _assert_same_report(logs, ["{}", "[]", "oops", _metric_line(("s1", 1.0), name="other.metric")])


def test_completed_agents_match_subagent_rows():
    request = _log_line(_request("s1"), _request("s2", agent="a2"))
    only_completed = [_log_line(_completed("s1"), _completed("s1", "explore"), _completed("s2"))]
    mixed = [
        request,
        _log_line(
            _completed("s1", duration_ms=1.5), _completed("s2", "explore", total_tool_uses="4")
        ),
        _log_line(_completed("s1", duration_ms="slow", total_tool_uses=None), _completed("s9")),
        _log_line(_completed("s1", duration_ms=_MISSING, total_tool_uses=True)),
    ]
    assert _assert_same_report([request])[1].subagent_rows == ()
    assert _assert_same_report(only_completed)[1].rows == ()
    assert _assert_same_report(only_completed)[1].subagent_rows
    shown = _assert_same_report(mixed)[1]
    assert {r.session_id for r in shown.subagent_rows} == {"s1", "s2", "s9"}
    # Completed records of a session no row shows are left out, and the report says it did.
    narrowed = _assert_same_report(mixed, where=(("agent.name", "a2"),))[1]
    assert {r.session_id for r in narrowed.subagent_rows} == {"s2"}
    assert narrowed.subagents_filtered_out is False
    filtered_out = _assert_same_report(mixed, where=(("agent.name", "nobody"),))[1]
    assert filtered_out.subagent_rows == () and filtered_out.subagents_filtered_out is True
    nothing_to_filter = _assert_same_report([request], where=(("agent.name", "nobody"),))[1]
    assert nothing_to_filter.subagents_filtered_out is False


def test_comparison_sides_match_compare():
    logs = [
        _log_line(
            _request("s1", **{"arm": "a", "team.run_id": "r1"}, cost_usd=1.0),
            _request("s1", **{"arm": "a", "team.run_id": "r2"}, cost_usd=2.0),
            _request("s2", **{"arm": "b", "team.run_id": "r3"}, cost_usd=0.5, input_tokens="x"),
            _request("s3", **{"arm": "c"}, cost_usd=0.0),
            _request("s4", **{"arm": "z"}, cost_usd=0.0),
            _request("s4", **{"arm": "z"}, cost_usd=0.0),
        ),
        _log_line(_request("s2", **{"arm": "b"}, cost_usd=1.5), resource={"arm": "a"}),
    ]
    comparisons = (
        ("arm", "a", "b"),
        ("arm", "a", "nothing"),
        ("arm", "nothing", "b"),
        ("arm", "x", "y"),
        ("arm", "z", "z"),
        ("arm", "z", "a"),
        ("arm", "c", "z"),
        ("arm", "a", "a"),
    )
    for comparison in comparisons:
        _assert_same_report(logs, comparison=comparison)
        _assert_same_report(logs, comparison=comparison, prefix="team")
        _assert_same_report(logs, comparison=comparison, where=(("session.id", "s2"),))
    report = _assert_same_report(logs, comparison=("arm", "a", "b"))[1]
    assert report.compare.a.run_count == 1 and report.compare.b.run_count == 1
    assert _assert_same_report(logs, comparison=("arm", "x", "y"))[1].compare.diff is None
    assert _assert_same_report(logs, comparison=("arm", "z", "a"))[1].compare.ratio is None
    labelled = _assert_same_report(logs, comparison=("arm", "a", "b"), prefix="team")[1]
    assert labelled.compare.a.run_count == 2


def test_missing_and_invalid_numbers_are_counted_as_in_the_batch():
    logs = [
        _log_line(
            _request("s1", input_tokens="oops", cost_usd=_MISSING, duration_ms=None),
            _request("s1", input_tokens=True, output_tokens={"stringValue": "7"}, cost_usd="1.5"),
            _request("s1", cache_read_tokens="12", cache_creation_tokens="1e3", duration_ms="  "),
        ),
        "{not json",
        "[1, 2]",
        '{"body": {}}',
        '{"body": {"resourceLogs": "x"}}',
        _log_line(_request("s2", cost_usd="bad")),
    ]
    metrics = [
        _metric_line(("s1", "bad", "asDouble"), ("s1", "5", "asInt"), ("s2", True, "asInt")),
        "nope",
        '{"body": []}',
        _metric_line((None, "bad", "asDouble")),
    ]
    report = _assert_same_report(logs, metrics)[1]
    assert report.skipped_lines == 4 and report.skipped_metric_lines == 2
    assert {row.session_id: row.invalid_values for row in report.rows}["s2"] == {"cost_usd": 1}
    assert sum(check.invalid_metric_cost_count for check in report.metrics_check) == 2


def test_text_and_json_output_are_byte_identical():
    logs = [
        _log_line(
            _request("s1", agent="a1", cost_usd=0.1, **{"team.name": "alpha", "arm": "a"}),
            _request(
                "s1",
                agent="a2",
                cost_usd=0.3,
                input_tokens=2.5,
                **{"team.name": "beta", "arm": "b"},
            ),
            _completed("s1"),
        ),
        _log_line(
            _request("s1", agent="a1", cost_usd=0.2, **{"team.name": "alpha", "arm": "a"}),
            _request("s2", cost_usd=2),
        ),
        "garbage",
    ]
    metrics = [_metric_line(("s1", 0.6), ("s3", 1.0)), "bad line"]
    for options in (
        {},
        {"prefix": "team"},
        {"prefix": "team", "comparison": ("arm", "a", "b")},
        {"where": (("agent.name", "a2"),), "comparison": ("arm", "a", "b")},
    ):
        expected = _batch_report(logs, metrics, **options)
        actual = _fold_report(logs, metrics, **options)
        prefix = options.get("prefix")
        assert _rendered(actual, prefix) == _rendered(expected, prefix)
        assert _rendered(actual, prefix)[0]


def test_a_failed_metrics_read_gives_no_checks_and_no_metric_counts():
    logs = [_log_line(_request("s1"))]
    fold = _stream_read._ReportFold(prefix=None, where=(), comparison=None, bindings=_inputs())
    fold.add_line(logs[0])
    for state, reason in (
        (stream_usage.ReadState.UNOPENABLE, "Permission denied"),
        (stream_usage.ReadState.UNINSPECTABLE, "Input/output error"),
    ):
        report = fold.report(None, state, reason)
        assert report.metrics_check is None
        assert (report.metrics_state, report.metrics_reason) == (state, reason)
        assert report.skipped_metric_lines == 0
        assert [row.session_id for row in report.rows] == ["s1"]
    absent = fold.report(None, stream_usage.ReadState.NOTHING_RECEIVED, None)
    assert absent.metrics_reason is None and absent.metrics_check[0].metric_cost_usd is None


def test_data_errors_surface_where_the_batch_raises_them(monkeypatch):
    _fail_the_log_decoder_on_the_marker_line(monkeypatch)
    decoder_failure = _DECODER_FAILURE_LINE
    unhashable_session = _log_line(_request({"stringValue": ["s"]}), _request("s2", agent="keep"))
    huge = _log_line(_request("s1", cost_usd=10**400), _request("s1", cost_usd=1.5))
    mixed_models = _log_line(_request("s1", model="m"), _request("s1", model=7))
    unhashable_model = _log_line(
        _request("s1", model={"stringValue": ["m"]}), _request("s1", model="m")
    )
    mixed_sessions = _log_line(_request("s1"), _request(7))
    ok = _log_line(_request("s5"))
    for logs in (
        [unhashable_session],
        # A later parse error is raised ahead of an earlier grouping error: the batch parses first.
        [unhashable_session, decoder_failure],
        [huge],
        [mixed_models],
        [unhashable_model],
        [mixed_sessions, mixed_models],
    ):
        outcome = _assert_same_report(logs)
        assert outcome[0] == "raised", logs
    # Text beside a number is no data error: both reads finish and agree (CP-871, CP-872).
    assert _assert_same_report([mixed_sessions])[0] == "value"
    parse_first = _assert_same_report([unhashable_session, decoder_failure])
    assert parse_first == ("raised", RuntimeError, "the decoder failed")
    # A line whose attribute key is an array is no data error: both reads skip and count it, and
    # report only the valid records' figures (CP-771).
    for logs in ([_UNHASHABLE_ATTRIBUTE_KEY], [ok, _UNHASHABLE_ATTRIBUTE_KEY, ok]):
        outcome = _assert_same_report(logs)
        assert outcome[0] == "value", logs
        assert outcome[1].skipped_lines == 1
        valid_only = [line for line in logs if line != _UNHASHABLE_ATTRIBUTE_KEY]
        assert outcome[1].rows == _batch_report(valid_only, None).rows
    # Raised only by a projection the filter keeps, or only when the check runs.
    assert _assert_same_report([unhashable_session], where=(("agent.name", "keep"),))[0] == "raised"
    assert _assert_same_report([ok, huge], where=(("session.id", "s5"),))[0] == "raised"
    metrics = [_metric_line(({"stringValue": ["s"]}, 1.0))]
    assert _assert_same_report([ok], metrics)[0] == "raised"
    assert _assert_same_report([ok], [_metric_line(("s5", 10**400, "asInt"))])[0] == "raised"
    assert _assert_same_report([_completed_line_with_unhashable_session()])[0] == "raised"
    assert _assert_same_report([_log_line(_completed(7), _completed("s"))])[0] == "value"
    overflowing_side = _log_line(
        _request("s1", arm="a", cost_usd=10**400), _request("s1", arm="a", cost_usd=1.5)
    )
    assert _assert_same_report([overflowing_side], comparison=("arm", "a", "b"))[0] == "raised"


def test_a_rejected_key_line_is_counted_and_adds_no_figures_in_the_fold_and_the_whole_file_read():
    key_line = _UNHASHABLE_ATTRIBUTE_KEY
    ok = _log_line(_request("s5"))
    for logs, others in (([key_line], []), ([ok, key_line, ok], [ok, ok])):
        report = _assert_same_report(logs)[1]
        without = _batch_report(others, None)
        assert report.skipped_lines == 1
        assert report.rows == without.rows
        assert [row.session_id for row in report.rows] == ([] if not others else ["s5"])


def test_the_ranked_rows_are_available_before_the_metrics_are_read():
    fold = _stream_read._ReportFold(prefix=None, where=(), comparison=None, bindings=_inputs())
    fold.add_line(_log_line(_request("s1", cost_usd=1.0), _request("s2", cost_usd=2.0)))
    assert [row.session_id for row in fold.ranked_rows()] == ["s2", "s1"]
    skipped = _stream_read._ReportFold(prefix=None, where=(), comparison=None, bindings=_inputs())
    skipped.add_line(_UNHASHABLE_ATTRIBUTE_KEY)
    skipped.add_line(_log_line(_request("s3", cost_usd=3.0)))
    assert [row.session_id for row in skipped.ranked_rows()] == ["s3"]
    assert skipped.report(None, stream_usage.ReadState.NOTHING_RECEIVED, None).skipped_lines == 1
    broken = _stream_read._ReportFold(prefix=None, where=(), comparison=None, bindings=_inputs())
    broken.add_line(_log_line(_request({"stringValue": ["s"]})))
    with pytest.raises(TypeError):
        broken.ranked_rows()


def test_repeating_records_into_the_same_groups_does_not_grow_retained_collections():
    request_line = _log_line(
        _request("s1", **{"team.name": "alpha", "arm": "a", "team.run_id": "r1"}),
        _request("s2", agent="a2", **{"arm": "b"}),
        _completed("s1"),
        _completed("s2", "explore"),
    )
    metric_line = _metric_line(("s1", 0.25), ("s2", 0.5))

    def fold_of(repeats):
        fold = _stream_read._ReportFold(
            prefix="team", where=(("arm", "a"),), comparison=("arm", "a", "b"), bindings=_inputs()
        )
        unfiltered = _stream_read._ReportFold(
            prefix=None, where=(), comparison=("arm", "a", "b"), bindings=_inputs()
        )
        metrics = _stream_read._MetricFold( bindings=_inputs())
        for _ in range(repeats):
            for each in (fold, unfiltered):
                each.add_line(request_line)
                each.add_line("not json")
            metrics.add_line(metric_line)
        return _retained((fold, unfiltered, metrics))

    assert fold_of(3) == fold_of(2500)


def test_repeating_rejected_key_lines_retains_nothing_per_line():
    key_line = _UNHASHABLE_ATTRIBUTE_KEY
    resource_key_line = json.dumps(
        {
            "body": {
                "resourceLogs": [
                    {
                        "resource": {"attributes": [{"key": {}, "value": {"stringValue": "x"}}]},
                        "scopeLogs": [
                            {"logRecords": [{"attributes": _attributes(_request("s9"))}]}
                        ],
                    }
                ]
            }
        }
    )
    request_line = _log_line(_request("s1"), _completed("s1"))

    def fold_of(repeats):
        fold = _stream_read._ReportFold(prefix=None, where=(), comparison=None, bindings=_inputs())
        for _ in range(repeats):
            for line in (request_line, key_line, resource_key_line):
                fold.add_line(line)
        return _retained(fold)

    assert fold_of(3) == fold_of(2500)


def test_a_rejected_metrics_line_is_counted_and_adds_no_points_in_the_fold_and_the_whole_file_read():  # noqa: E501
    ok = _log_line(_request("s1"))
    valid = _metric_line(("s1", 0.5))
    others = [valid, _metric_line(("s3", 2.0))]
    rejected = list(_REJECTED_METRICS_LINES)
    for metrics in (
        [*rejected, *others],
        [*others, *rejected],
        [others[0], *rejected, others[1]],
        rejected,
    ):
        kept = [line for line in metrics if line not in rejected]
        report = _assert_same_report([ok], metrics)[1]
        without = _batch_report([ok], kept)
        parsed = stream_usage._parse_metric_lines(metrics)
        assert report.skipped_metric_lines == len(rejected)
        assert report.skipped_metric_lines == without.skipped_metric_lines + len(rejected)
        assert report.metrics_check == without.metrics_check
        assert parsed.invalid_cost_values_by_session == {}
        assert len(parsed.lines.points) == len(kept)
    # The fold counts the same lines the whole-file read does, one at a time.
    metric_fold = _stream_read._MetricFold( bindings=_inputs())
    for line in rejected:
        metric_fold.add_line(line)
    assert metric_fold.skipped == len(rejected)
    assert metric_fold.invalid_cost_values_by_session == {}


def test_repeating_rejected_metrics_lines_retains_nothing_per_line():
    valid = _metric_line(("s1", 0.25), ("s2", 0.5))

    def fold_of(repeats):
        metrics = _stream_read._MetricFold( bindings=_inputs())
        for _ in range(repeats):
            metrics.add_line(valid)
            for line in _REJECTED_METRICS_LINES:
                metrics.add_line(line)
        return _retained(metrics)

    # `skipped` is a count and grows by value only; no container grows with the lines.
    assert fold_of(3) == fold_of(2500)
