"""Verify agent usage metrics."""

from __future__ import annotations

from test_agent_usage import (
    _NO_COST_EXPORT,
    _cost_datapoint,
    _cost_metric,
    _logs_line,
    _metrics_line,
    _skipped_metric_lines,
    _write_stream,
    dataclasses,
    directory_named_logs,
    logs_link_into_mode_000_directory,
    metrics_is_a_directory,
    metrics_link_into_mode_000_directory,
    metrics_mode_000,
    mode_000_directory,
    mode_000_logs,
    pytest,
    stream_usage,
)


class TestReadMetricLines:
    def test_reads_cost_usage_datapoints_carrying_session_id(self):
        line = _metrics_line(_cost_metric([_cost_datapoint("sid-1", 0.0503237)]))
        points = stream_usage.read_metric_lines([line])
        assert len(points) == 1
        assert points[0].attrs["session.id"] == "sid-1"
        assert points[0].value == pytest.approx(0.0503237)

    def test_datapoints_of_any_other_metric_name_are_ignored(self):
        other_metric = {
            "resourceMetrics": [
                {
                    "scopeMetrics": [
                        {
                            "metrics": [
                                {
                                    "name": "claude_code.token.usage",
                                    "unit": "tokens",
                                    "sum": {
                                        "aggregationTemporality": 1,
                                        "dataPoints": [_cost_datapoint("sid-1", 10)],
                                    },
                                }
                            ]
                        }
                    ]
                }
            ]
        }
        points = stream_usage.read_metric_lines([_metrics_line(other_metric)])
        assert points == ()

    def test_a_missing_metrics_file_reads_as_no_points(self):
        assert stream_usage.read_metric_lines(None) == ()


class TestMetricsLineCoverage:
    """CP-295, CP-296, CP-298: a non-blank metrics line that is not JSON, not an object, or an
    object whose `body` is missing, not an object, or `{}` is counted — a readable export with no
    cost point is not."""

    def test_blank_and_whitespace_metrics_lines_are_not_counted(self, tmp_path):
        assert _skipped_metric_lines(tmp_path, ["", "   ", "\t"]) == 0

    def test_invalid_json_metrics_line_counts_one(self, tmp_path):
        assert _skipped_metric_lines(tmp_path, ["not json"]) == 1

    @pytest.mark.parametrize("line", ["[1, 2]", "7", "null", '""', "true"])
    def test_scalar_or_array_metrics_line_counts_one(self, tmp_path, line):
        assert _skipped_metric_lines(tmp_path, [line]) == 1

    @pytest.mark.parametrize(
        "line",
        ['{"signal": "metrics"}', '{"body": null}', '{"body": []}', '{"body": 3}', '{"body": {}}'],
    )
    def test_metrics_object_without_usable_body_counts_one(self, tmp_path, line):
        assert _skipped_metric_lines(tmp_path, [line]) == 1

    def test_readable_export_with_no_cost_point_is_not_counted(self, tmp_path):
        assert _skipped_metric_lines(tmp_path, [_NO_COST_EXPORT]) == 0

    def test_example_file_counts_four(self, tmp_path):
        lines = ["", "not json", "[1, 2]", '{"body": {}}', '{"body": []}', _NO_COST_EXPORT]
        assert _skipped_metric_lines(tmp_path, lines) == 4

    def test_count_covers_the_whole_file_whatever_the_selection(self, tmp_path):
        _write_stream(
            tmp_path,
            [_logs_line([{"event.name": "api_request", "session.id": "s"}])],
            ["not json"],
        )
        reader = stream_usage.build_reader(tmp_path)
        everything = stream_usage.read_report(reader)
        nothing = stream_usage.read_report(reader, where=(("session.id", "other"),))
        assert everything is not None and nothing is not None
        assert nothing.rows == ()
        assert everything.skipped_metric_lines == nothing.skipped_metric_lines == 1

    def test_public_read_metric_lines_returns_the_same_points_in_order(self):
        lines = [
            _metrics_line(_cost_metric([_cost_datapoint("a", 0.1), _cost_datapoint("b", 0.2)])),
            "not json",
            _metrics_line(_cost_metric([_cost_datapoint("c", 0.3)])),
        ]
        points = stream_usage.read_metric_lines(lines)
        assert [p.attrs["session.id"] for p in points] == ["a", "b", "c"]
        assert stream_usage.read_metric_lines(None) == ()

    def test_stream_report_constructs_with_the_old_five_arguments(self):
        report = stream_usage.StreamReport((), (), None, 0, None)
        assert report.skipped_metric_lines == 0
        names = [f.name for f in dataclasses.fields(stream_usage.StreamReport)]
        # CP-360 appends `metrics_state` and `metrics_reason`; the seven old fields keep their
        # order, and `TestLibraryCarriesMetricsState` pins the two that follow.
        assert names[:7] == [
            "rows", "subagent_rows", "metrics_check", "skipped_lines", "compare",
            "skipped_metric_lines", "subagents_filtered_out",
        ]

    def test_read_report_carries_zero_without_metrics(self, tmp_path):
        _write_stream(tmp_path, [_logs_line([{"event.name": "api_request", "session.id": "s"}])])
        report = stream_usage.read_report(stream_usage.build_reader(tmp_path))
        assert report is not None and report.skipped_metric_lines == 0

    def test_read_report_carries_zero_for_an_unreadable_metrics_file(self, tmp_path):
        _write_stream(tmp_path, [_logs_line([{"event.name": "api_request", "session.id": "s"}])])
        (tmp_path / "metrics.jsonl").mkdir()
        report = stream_usage.read_report(stream_usage.build_reader(tmp_path))
        assert report is not None and report.skipped_metric_lines == 0


class TestMetricsCheck:
    def _row(self, session_id: str, cost_usd: float) -> stream_usage.AgentRow:
        return stream_usage.AgentRow(
            session_id=session_id,
            workflow_run_id=None,
            query_source="main",
            agent_name=None,
            labels={},
            models=("claude-opus-5",),
            request_count=1,
            input_tokens=0,
            output_tokens=0,
            cache_read_tokens=0,
            cache_creation_tokens=0,
            cost_usd=cost_usd,
            duration_ms=0,
        )

    def test_two_delta_exports_for_one_session_are_summed_never_reading_only_the_last(self):
        rows = (self._row("sid-1", 0.07),)
        points = stream_usage.read_metric_lines(
            [
                _metrics_line(_cost_metric([_cost_datapoint("sid-1", 0.05)])),
                _metrics_line(_cost_metric([_cost_datapoint("sid-1", 0.02)])),
            ]
        )
        checks = stream_usage.metrics_check(rows, points)
        assert len(checks) == 1
        assert checks[0].metric_cost_usd == pytest.approx(0.07)
        assert checks[0].within_tolerance is True

    def test_a_session_with_requests_and_no_metric_export_is_named_as_such(self):
        rows = (self._row("sid-no-export", 0.05),)
        checks = stream_usage.metrics_check(rows, ())
        assert len(checks) == 1
        assert checks[0].session_id == "sid-no-export"
        assert checks[0].metric_cost_usd is None
        assert checks[0].within_tolerance is None

    def test_a_greater_than_one_percent_difference_is_flagged(self):
        rows = (self._row("sid-1", 1.00),)
        points = stream_usage.read_metric_lines(
            [_metrics_line(_cost_metric([_cost_datapoint("sid-1", 1.02)]))]
        )
        checks = stream_usage.metrics_check(rows, points)
        assert checks[0].within_tolerance is False

    def test_a_one_percent_or_smaller_difference_is_not_flagged(self):
        rows = (self._row("sid-1", 1.00),)
        points = stream_usage.read_metric_lines(
            [_metrics_line(_cost_metric([_cost_datapoint("sid-1", 1.005)]))]
        )
        checks = stream_usage.metrics_check(rows, points)
        assert checks[0].within_tolerance is True
