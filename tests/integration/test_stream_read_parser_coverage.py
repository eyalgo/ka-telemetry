"""Verify stream read parser coverage."""

from __future__ import annotations

from test_stream_read import (
    _batch_report,
    _cost_metrics_line,
    _default_reader,
    _log_line,
    _request,
    _write_stream,
    collision_store,
    json,
    stream_usage,
)


def test_batch_readers_folds_and_read_report_agree_on_records_and_counts(tmp_path):
    stray_logs = json.dumps(
        {"body": {"resourceLogs": [{"scopeLogs": [{"logRecords": [5, {"attributes": []}]}]}]}}
    )
    good_logs = _log_line(_request("s1"))
    logs = [good_logs, stray_logs, good_logs]
    stray_metrics = json.dumps({"body": {"resourceMetrics": 0}})
    metrics = [_cost_metrics_line(), stray_metrics, _cost_metrics_line(), "not json"]
    _write_stream(tmp_path, logs, metrics)

    parsed_logs = stream_usage.read_log_lines(logs)
    parsed_metrics = stream_usage._parse_metric_lines(metrics)
    report = stream_usage.read_report(_default_reader(tmp_path))
    result = stream_usage.read_report_result(_default_reader(tmp_path))
    expected = _batch_report(logs, metrics)

    assert parsed_logs.skipped == 1 and len(parsed_logs.records) == 2
    assert parsed_metrics.lines.skipped == 2
    assert len(stream_usage.read_metric_lines(metrics)) == 2
    assert report.skipped_lines == parsed_logs.skipped
    assert report.skipped_metric_lines == parsed_metrics.lines.skipped
    assert repr(report) == repr(expected) == repr(result.report)
