"""Shared fixtures for the private stream reader tests against the public transformations it replaces on the report path.

`ka_telemetry._stream_read` folds the receiver's two files into the report a line at a time. Every
case here holds one of its units to the behaviour `ka_telemetry.stream_usage` has always had, by
running both on the same input and comparing the answers, numeric types and raised errors included.
Nothing here patches the report implementation: the units are driven through their own seams.
"""


from __future__ import annotations


import errno


from functools import partial


import io


import itertools


import json


import os


import math


import random


from dataclasses import dataclass


from dataclasses import replace


from pathlib import Path


import pytest


from ka_telemetry import _stream_read, stream_usage


def _inputs():
    return stream_usage.Reader(files=None, directory=Path("."))._inputs


def _outcome(produce):
    """What `produce()` came to: the value, or the type and message of what it raised."""
    try:
        return ("value", produce())
    except Exception as failure:  # the test compares failures, so it must catch any
        return ("raised", type(failure), str(failure))


_MISSING = object()


def _envelope(value):
    if isinstance(value, dict):
        return value
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, int):
        return {"intValue": value}
    if isinstance(value, float):
        return {"doubleValue": value}
    return {"stringValue": value}


def _attributes(mapping):
    return [{"key": key, "value": _envelope(value)} for key, value in mapping.items()]


def _log_line(*records, resource=None):
    """One `logs.jsonl` line: one export holding `records`, each a mapping of attribute to value."""
    export = {
        "resourceLogs": [
            {
                "resource": {"attributes": _attributes(resource or {})},
                "scopeLogs": [{"logRecords": [{"attributes": _attributes(r)} for r in records]}],
            }
        ]
    }
    return json.dumps({"body": export})


def _request(session="s1", *, run="r1", source="main", agent="a1", model="m1", **fields):
    record = {
        "event.name": "api_request",
        "session.id": session,
        "workflow.run_id": run,
        "query_source": source,
        "agent.name": agent,
        "model": model,
        "input_tokens": 10,
        "output_tokens": 5,
        "cache_read_tokens": 0,
        "cache_creation_tokens": 0,
        "cost_usd": 0.5,
        "duration_ms": 100,
    }
    record.update(fields)
    return {key: value for key, value in record.items() if value is not _MISSING}


def _completed(session="s1", agent_type="general", **fields):
    record = {
        "event.name": "subagent_completed",
        "session.id": session,
        "agent_type": agent_type,
        "duration_ms": 1000,
        "total_tool_uses": 3,
        "total_tokens": 99,
    }
    record.update(fields)
    return {key: value for key, value in record.items() if value is not _MISSING}


def _metric_line(*points, name="claude_code.cost.usage"):
    """One `metrics.jsonl` line; each point is `(session, value)` or `(session, value, key)` with
    `key` the member that carries the value (`asDouble` by default)."""
    data_points = []
    for point in points:
        session, value, *key = point
        entry = {"attributes": _attributes({"session.id": session} if session is not None else {})}
        entry[key[0] if key else "asDouble"] = value
        data_points.append(entry)
    metric = {"name": name, "sum": {"dataPoints": data_points}}
    export = {"resourceMetrics": [{"scopeMetrics": [{"metrics": [metric]}]}]}
    return json.dumps({"body": export})


_UNHASHABLE_ATTRIBUTE_KEY = (
    '{"body":{"resourceLogs":[{"resource":{"attributes":[{"key":["k"],"value":{}}]}}]}}'
)


_DECODER_FAILURE_LINE = "decoder-failure-marker"


def _fail_the_log_decoder_on_the_marker_line(monkeypatch):
    """Make `read_log_lines` raise when it is handed `_DECODER_FAILURE_LINE`, and read every other
    line as before. The seam tests the timing of a parse failure without widening what the reader
    accepts or rejects."""
    real = stream_usage.read_log_lines

    def read(lines):
        if _DECODER_FAILURE_LINE in lines:
            raise RuntimeError("the decoder failed")
        return real(lines)

    monkeypatch.setattr(stream_usage, "read_log_lines", read)


def _batch_report(logs, metrics, *, prefix=None, where=(), comparison=None):
    """The report the whole-file path builds from the same lines: the retained transformations in
    the order `read_report_result` has always called them. The oracle every fold case is held to."""
    stream_usage.validate_prefix(prefix)
    parsed = stream_usage.read_log_lines(list(logs))
    rows = stream_usage._by_cost(stream_usage.agent_rows(parsed.records, where, prefix=prefix))
    parsed_metrics = stream_usage._parse_metric_lines(None if metrics is None else list(metrics))
    metrics_state = (
        stream_usage.ReadState.NOTHING_RECEIVED if metrics is None else stream_usage.ReadState.READ
    )
    checks = stream_usage._shown_checks(parsed.records, rows, parsed_metrics)
    compare_result = None
    if comparison is not None:
        attr, a_value, b_value = comparison
        compare_result = stream_usage.compare(
            parsed.records, attr, a_value, b_value, where, prefix=prefix
        )
    completed = stream_usage.subagent_rows(parsed.records)
    shown_completed = stream_usage._shown_sessions_only(completed, rows) if where else completed
    return stream_usage.StreamReport(
        rows=rows,
        subagent_rows=shown_completed,
        metrics_check=checks,
        skipped_lines=parsed.skipped,
        compare=compare_result,
        skipped_metric_lines=parsed_metrics.lines.skipped,
        subagents_filtered_out=bool(where and completed and not shown_completed),
        metrics_state=metrics_state,
        metrics_reason=None,
    )


def _fold_report(logs, metrics, *, prefix=None, where=(), comparison=None):
    fold = _stream_read._ReportFold(prefix=prefix, where=where, comparison=comparison, bindings=_inputs())
    for line in logs:
        fold.add_line(line)
    metric_fold = None
    if metrics is not None:
        metric_fold = _stream_read._MetricFold( bindings=_inputs())
        for line in metrics:
            metric_fold.add_line(line)
    states = stream_usage.ReadState
    state = states.READ if metrics is not None else states.NOTHING_RECEIVED
    return fold.report(metric_fold, state, None)


def _assert_same_report(logs, metrics=None, **options):
    """The fold's report is the batch report: same values, same numeric types, same order, or the
    same exception. Returns the batch outcome so a case can also assert what it is."""
    expected = _outcome(lambda: _batch_report(logs, metrics, **options))
    actual = _outcome(lambda: _fold_report(logs, metrics, **options))
    assert actual[0] == expected[0], (expected, actual)
    if expected[0] == "value":
        assert repr(actual[1]) == repr(expected[1])
    else:
        assert actual[1:] == expected[1:]
    return expected


def _rendered(report, prefix=None):
    shown = (
        report.rows,
        report.subagent_rows,
        report.metrics_check,
        report.skipped_lines,
        report.compare,
    )
    metrics_file = {
        "metrics_state": report.metrics_state,
        "metrics_reason": report.metrics_reason,
        "directory": Path("/stream"),
    }
    return (
        stream_usage.render(
            *shown, prefix=prefix, skipped_metric_lines=report.skipped_metric_lines,
            subagents_filtered_out=report.subagents_filtered_out, **metrics_file,
        ),
        stream_usage.render_json(
            *shown, prefix=prefix, skipped_metric_lines=report.skipped_metric_lines, **metrics_file
        ),
    )


def _completed_line_with_unhashable_session():
    return _log_line(_completed({"stringValue": ["s"]}))


def _retained(root) -> int:
    """How much the objects reachable from `root` hold: the length of every container and string
    inside the package's own objects. Growth with the number of records shows up here."""
    seen: set[int] = set()
    pending = [root]
    held = 0
    while pending:
        obj = pending.pop()
        if id(obj) in seen:
            continue
        seen.add(id(obj))
        if isinstance(obj, (str, bytes)):
            held += len(obj)
        elif isinstance(obj, dict):
            held += len(obj)
            pending.extend(obj.keys())
            pending.extend(obj.values())
        elif isinstance(obj, (list, tuple, set, frozenset)):
            held += len(obj)
            pending.extend(obj)
        elif type(obj).__module__.startswith("ka_telemetry"):
            names = [n for klass in type(obj).__mro__ for n in getattr(klass, "__slots__", ())]
            pending.extend(getattr(obj, name) for name in names if hasattr(obj, name))
            pending.extend(getattr(obj, "__dict__", {}).values())
    return held


_REJECTED_METRICS_LINES = (
    '{"signal": "metrics", "body": {"resourceMetrics": 5}}',
    json.dumps(
        {
            "body": {
                "resourceMetrics": [
                    {
                        "scopeMetrics": [
                            {"metrics": [{"name": "claude_code.cost.usage", "sum": 5}]}
                        ]
                    }
                ]
            }
        }
    ),
    json.dumps(
        {
            "body": {
                "resourceMetrics": [
                    {
                        "scopeMetrics": [
                            {
                                "metrics": [
                                    {
                                        "name": "claude_code.cost.usage",
                                        "sum": {
                                            "dataPoints": [
                                                {
                                                    "attributes": [
                                                        {"key": ["k"], "value": {}},
                                                        {
                                                            "key": "session.id",
                                                            "value": {"stringValue": "s2"},
                                                        },
                                                    ],
                                                    "asDouble": "not a number",
                                                }
                                            ]
                                        },
                                    }
                                ]
                            }
                        ]
                    }
                ]
            }
        }
    ),
)


class _RecordingFold:
    """A fold that keeps the lines it was given, so a case can see what a read fed it."""

    def __init__(self) -> None:
        self.lines: list[str] = []

    def add_line(self, line: str) -> None:
        self.lines.append(line)


class _FakeHandle:
    """A read handle that answers from scripted chunks, and then either ends or fails."""

    def __init__(self, chunks, *, read_error=None, close_error=None) -> None:
        self._chunks = list(chunks)
        self._read_error = read_error
        self._close_error = close_error
        self.closed = 0

    def read(self, size=-1):
        if self._chunks:
            return self._chunks.pop(0)
        if self._read_error is not None:
            raise self._read_error
        return b""

    def close(self) -> None:
        self.closed += 1
        if self._close_error is not None:
            raise self._close_error


class _FakePath:
    """A path the file seam can open: it hands out `handle`, or fails to; and inspects as present,
    absent or uninspectable."""

    def __init__(self, handle=None, *, open_error=None, stat_error=None) -> None:
        self._handle = handle
        self._open_error = open_error
        self._stat_error = stat_error
        self.opened = 0

    def open(self, mode="r"):
        assert mode == "rb"
        self.opened += 1
        if self._open_error is not None:
            raise self._open_error
        return self._handle

    def stat(self):
        if self._stat_error is not None:
            raise self._stat_error


_NEEDS_A_NORMAL_USER = pytest.mark.skipif(
    os.geteuid() == 0, reason="root reads a file whatever its mode"
)


def _new_report_fold():
    return _stream_read._ReportFold(prefix=None, where=(), comparison=None, bindings=_inputs())


def _fold_read(path, factory=_RecordingFold):
    made: list = []

    def new_fold():
        made.append(factory())
        return made[-1]

    return _stream_read._fold_outcome(stream_usage.Files(), path, new_fold, read_state=_inputs().read.states.READ, failed_read_state=_inputs().read._failed_read_state), made


_BASE_INVENTORY = {
    "all": ["context_gauge", "flow_usage", "run_usage"],
    "names": [
        "AGENTS_METRIC_COVERAGE", "AgentRow", "Any", "CAUSES_LEAD_IN", "CHECK_LOGS_COVERAGE",
        "CHECK_METRIC_COVERAGE", "COST_ESTIMATE_NOTE", "COST_ESTIMATE_NOTE_MEMBER",
        "CUSTOM_AGENT_EXPLANATION", "CUSTOM_AGENT_NAME", "CompareGroup", "CompareResult",
        "CompareTotals", "EVENT_API_REQUEST", "EVENT_SUBAGENT_COMPLETED", "Enum", "Files",
        "INVALID_VALUES_MEMBER", "InitVar", "LOGS_FILE", "LogLines", "LogRecord",
        "METRICS_ABSENT_LINE", "METRICS_FILE", "METRICS_FILE_MEMBER",
        "METRICS_UNDETERMINED_STATEMENT", "METRICS_UNOPENABLE_STATEMENT", "METRIC_COST_USAGE",
        "MISMATCH_CAUSES", "MetricLines", "MetricPoint", "NOTHING_RECEIVED_LINES",
        "NO_METRIC_CAUSES", "NO_SUBAGENT_RECORDS_LINE", "Path", "PrefixProblem", "Presence",
        "ROW_KEYS", "ReadOutcome", "ReadState", "Reader", "ReportResult", "SKIPPED_LINES_MEMBER",
        "SUBAGENTS_FILTERED_OUT_LINE", "SUBAGENT_COVERAGE_NOTE", "SUBAGENT_FIELDS",
        "SUMMED_FIELDS", "SessionMetricsCheck", "StreamReport", "SubagentRow",
        "TOTAL_COST_INVALID_KEY", "UNDETERMINED_LOGS_STATEMENT", "UNOPENABLE_STATEMENT",
        "UNREADABLE_METRIC_LINES_MEMBER", "_CommandParser", "_DIR_HELP", "_ESCAPE_DIGITS",
        "_ESCAPE_DIGIT_COUNT", "_ESCAPE_MARKER", "_FAILED_METRICS_STATEMENTS",
        "_FAILED_METRICS_STATES", "_INVALID_VALUES_PREFIX_REFUSAL", "_PREFIX_REFUSALS",
        "_ParsedMetrics", "_SECOND_LINE_FIGURES", "_SURROGATES", "__builtins__", "__doc__",
        "__file__", "__loader__", "__name__", "__package__", "__spec__", "__version__",
        "_agents_parser", "_attr", "_by_cost", "_causes_text", "_check_lines", "_check_parser",
        "_check_payload", "_checks_payload", "_compare_figures_text", "_compare_group",
        "_compare_group_json", "_context_directory", "_failed_read_state", "_flatten_attributes",
        "_invalid_costs_by_session", "_invalid_value_counts", "_is_label", "_label_attrs",
        "_marked", "_metrics_failure", "_metrics_file_member", "_no_stream_line",
        "_number_or_none", "_parse_metric_lines", "_parse_where", "_positive_counts",
        "_print_unread_state", "_render_compare", "_report_value", "_row_json", "_row_label",
        "_run_key", "_shown_checks", "_shown_sessions_only", "_shown_value",
        "_shows_custom_agent", "_subagent_row_json", "_summed_field", "_total",
        "_total_cost_invalid", "_unread_state_payload", "_where_matches", "_with_leading_members",
        "agent_rows", "annotations", "api_request_records", "argparse", "as_number", "asdict",
        "build_reader", "check_main", "check_prefix", "compare", "dataclass", "decode_value",
        "field", "fields", "json", "main", "math", "metrics_check", "read_log_lines",
        "read_metric_lines", "read_report", "read_report_result", "render", "render_checks",
        "render_checks_json", "render_json", "stream_paths", "subagent_records", "subagent_rows",
        "sys", "validate_prefix",
    ],
    "sigs": {
        "Files._presence": "(self, path: 'Path') -> 'Presence'",
        "Files.is_missing": "(self, path: 'Path') -> 'bool'",
        "Files.read_lines": "(self, path: 'Path') -> 'list[str] | None'",
        "Files.read_outcome": "(self, path: 'Path') -> 'ReadOutcome'",
        "_CommandParser.error": "(self, message: 'str') -> 'None'",
        "_agents_parser": "() -> '_CommandParser'",
        "_attr": "(record: 'LogRecord', key: 'str') -> 'Any'",
        "_by_cost": "(rows: 'tuple[AgentRow, ...]') -> 'tuple[AgentRow, ...]'",
        "_causes_text": "(check: 'SessionMetricsCheck') -> 'str'",
        "_check_lines": (
            "(checks: 'tuple[SessionMetricsCheck, ...] | None', *, metrics_state: 'ReadState | No"
            "ne' = None, metrics_reason: 'str | None' = None, directory: 'Path | str | None' = No"
            "ne) -> 'list[str]'"
        ),
        "_check_parser": "() -> '_CommandParser'",
        "_check_payload": "(check: 'SessionMetricsCheck') -> 'dict[str, Any]'",
        "_checks_payload": (
            "(checks: 'tuple[SessionMetricsCheck, ...] | None') -> 'list[dict[str, Any]] | None'"
        ),
        "_compare_figures_text": (
            "(figures: 'CompareTotals', invalid_values: 'dict[str, int]', omit_unaddable: 'bool'"
            ") -> 'str'"
        ),
        "_compare_group": (
            "(records: 'tuple[LogRecord, ...]', attr: 'str', value: 'str', prefix: 'str | None') "
            "-> 'CompareGroup | None'"
        ),
        "_compare_group_json": (
            "(group: 'CompareGroup | None', omit_unaddable: 'bool') -> 'dict[str, Any] | None'"
        ),
        "_context_directory": "(directory: 'Path | str | None') -> 'str'",
        "_failed_read_state": "(presence: 'Presence') -> 'ReadState'",
        "_flatten_attributes": "(attrs: 'list[dict] | None') -> 'dict[str, Any]'",
        "_invalid_costs_by_session": "(rows: 'tuple[AgentRow, ...]') -> 'dict[str, int]'",
        "_invalid_value_counts": (
            "(records: 'tuple[LogRecord, ...]', fields: 'tuple[str, ...]' = ('input_tokens', 'out"
            "put_tokens', 'cache_read_tokens', 'cache_creation_tokens', 'cost_usd', 'duration_ms'"
            ")) -> 'dict[str, int]'"
        ),
        "_is_label": "(key: 'str', prefix: 'str | None') -> 'bool'",
        "_label_attrs": "(record: 'LogRecord', prefix: 'str | None') -> 'dict[str, Any]'",
        "_marked": "(figure: 'str', count: 'int') -> 'str'",
        "_metrics_failure": (
            "(metrics_state: 'ReadState | None', metrics_reason: 'str | None', directory: 'Path |"
            " str | None') -> 'str | None'"
        ),
        "_metrics_file_member": (
            "(metrics_state: 'ReadState | None', metrics_reason: 'str | None', directory: 'Path |"
            " str | None') -> 'dict[str, Any] | None'"
        ),
        "_no_stream_line": "(reader: 'Reader') -> 'str'",
        "_number_or_none": "(raw: 'Any') -> 'int | float | None'",
        "_parse_metric_lines": "(lines: 'list[str] | None') -> '_ParsedMetrics'",
        "_parse_where": "(pairs: 'list[str] | None') -> 'tuple[tuple[str, str], ...]'",
        "_positive_counts": "(invalid_values: 'dict[str, int]') -> 'dict[str, int]'",
        "_print_unread_state": (
            "(reader: 'Reader', result: 'ReportResult', *, as_json: 'bool') -> 'None'"
        ),
        "_render_compare": "(result: 'CompareResult', omit_unaddable: 'bool') -> 'list[str]'",
        "_report_value": "(record: 'LogRecord', key: 'str', prefix: 'str | None') -> 'Any'",
        "_row_json": "(row: 'AgentRow', prefix: 'str | None') -> 'dict[str, Any]'",
        "_row_label": "(row: 'AgentRow') -> 'str'",
        "_run_key": "(record: 'LogRecord', prefix: 'str | None') -> 'str'",
        "_shown_checks": (
            "(records: 'tuple[LogRecord, ...]', shown_rows: 'tuple[AgentRow, ...]', metrics: '_Pa"
            "rsedMetrics') -> 'tuple[SessionMetricsCheck, ...]'"
        ),
        "_shown_sessions_only": (
            "(completed: 'tuple[SubagentRow, ...]', shown_rows: 'tuple[AgentRow, ...]') -> 'tuple"
            "[SubagentRow, ...]'"
        ),
        "_shown_value": "(received: 'Any') -> 'Any'",
        "_shows_custom_agent": (
            "(rows: 'tuple[AgentRow, ...]', sub_rows: 'tuple[SubagentRow, ...]') -> 'bool'"
        ),
        "_subagent_row_json": "(row: 'SubagentRow') -> 'dict[str, Any]'",
        "_summed_field": "(records: 'tuple[LogRecord, ...]', field: 'str') -> 'int | float'",
        "_total": "(values) -> 'int | float'",
        "_total_cost_invalid": "(rows: 'tuple[AgentRow, ...]') -> 'int'",
        "_unread_state_payload": "(reader: 'Reader', result: 'ReportResult') -> 'dict[str, Any]'",
        "_where_matches": (
            "(record: 'LogRecord', where: 'tuple[tuple[str, str], ...]', prefix: 'str | None' = N"
            "one) -> 'bool'"
        ),
        "_with_leading_members": (
            "(payload: 'dict[str, Any]', skipped_metric_lines: 'int | None', metrics_file: 'dict["
            "str, Any] | None', skipped_lines: 'int | None' = None) -> 'dict[str, Any]'"
        ),
        "agent_rows": (
            "(records: 'tuple[LogRecord, ...]', where: 'tuple[tuple[str, str], ...]' = (), *, pre"
            "fix: 'str | None' = None) -> 'tuple[AgentRow, ...]'"
        ),
        "api_request_records": (
            "(records: 'tuple[LogRecord, ...]', where: 'tuple[tuple[str, str], ...]' = (), *, pre"
            "fix: 'str | None' = None) -> 'tuple[LogRecord, ...]'"
        ),
        "as_number": "(raw: 'Any') -> 'int | float'",
        "build_reader": "(directory: 'Path | str | None' = None) -> 'Reader'",
        "check_main": "(argv: 'list[str] | None' = None) -> 'int'",
        "check_prefix": "(prefix: 'str | None') -> 'PrefixProblem | None'",
        "compare": (
            "(records: 'tuple[LogRecord, ...]', attr: 'str', a_value: 'str', b_value: 'str', wher"
            "e: 'tuple[tuple[str, str], ...]' = (), *, prefix: 'str | None' = None) -> 'CompareRe"
            "sult'"
        ),
        "decode_value": "(value: 'dict[str, Any] | None') -> 'Any'",
        "main": "(argv: 'list[str] | None' = None) -> 'int'",
        "metrics_check": (
            "(rows: 'tuple[AgentRow, ...]', metric_points: 'tuple[MetricPoint, ...]', tolerance: "
            "'float' = 0.01) -> 'tuple[SessionMetricsCheck, ...]'"
        ),
        "read_log_lines": "(lines: 'list[str]') -> 'LogLines'",
        "read_metric_lines": "(lines: 'list[str] | None') -> 'tuple[MetricPoint, ...]'",
        "read_report": (
            "(reader: 'Reader', *, prefix: 'str | None' = None, where: 'tuple[tuple[str, str], .."
            ".]' = (), comparison: 'tuple[str, str, str] | None' = None) -> 'StreamReport | None'"
        ),
        "read_report_result": (
            "(reader: 'Reader', *, prefix: 'str | None' = None, where: 'tuple[tuple[str, str], .."
            ".]' = (), comparison: 'tuple[str, str, str] | None' = None) -> 'ReportResult'"
        ),
        "render": (
            "(rows: 'tuple[AgentRow, ...]', sub_rows: 'tuple[SubagentRow, ...]', checks: 'tuple[S"
            "essionMetricsCheck, ...] | None', skipped_lines: 'int', compare_result: 'CompareResu"
            "lt | None', *, prefix: 'str | None' = None, skipped_metric_lines: 'int' = 0, subagen"
            "ts_filtered_out: 'bool' = False, metrics_state: 'ReadState | None' = None, metrics_r"
            "eason: 'str | None' = None, directory: 'Path | str | None' = None, omit_unaddable_to"
            "tals: 'bool' = False) -> 'str'"
        ),
        "render_checks": (
            "(checks: 'tuple[SessionMetricsCheck, ...] | None', *, skipped_metric_lines: 'int' = "
            "0, skipped_lines: 'int | None' = None, metrics_state: 'ReadState | None' = None, met"
            "rics_reason: 'str | None' = None, directory: 'Path | str | None' = None) -> 'str'"
        ),
        "render_checks_json": (
            "(checks: 'tuple[SessionMetricsCheck, ...] | None', *, skipped_metric_lines: 'int | N"
            "one' = None, skipped_lines: 'int | None' = None, metrics_state: 'ReadState | None' ="
            " None, metrics_reason: 'str | None' = None, directory: 'Path | str | None' = None) -"
            "> 'str'"
        ),
        "render_json": (
            "(rows: 'tuple[AgentRow, ...]', sub_rows: 'tuple[SubagentRow, ...]', checks: 'tuple[S"
            "essionMetricsCheck, ...] | None', skipped_lines: 'int', compare_result: 'CompareResu"
            "lt | None', *, prefix: 'str | None' = None, skipped_metric_lines: 'int | None' = Non"
            "e, metrics_state: 'ReadState | None' = None, metrics_reason: 'str | None' = None, di"
            "rectory: 'Path | str | None' = None, omit_unaddable_totals: 'bool' = False) -> 'str"
            "'"
        ),
        "subagent_records": "(records: 'tuple[LogRecord, ...]') -> 'tuple[LogRecord, ...]'",
        "subagent_rows": "(records: 'tuple[LogRecord, ...]') -> 'tuple[SubagentRow, ...]'",
        "validate_prefix": "(prefix: 'str | None') -> 'None'",
    },
    "fields": {
        "AgentRow": [
            "session_id", "workflow_run_id", "query_source", "agent_name", "labels", "models",
            "request_count", "input_tokens", "output_tokens", "cache_read_tokens",
            "cache_creation_tokens", "cost_usd", "duration_ms", "invalid_values",
        ],
        "CompareGroup": [
            "value", "run_count", "totals", "mean_per_run", "mean_cost_per_run", "invalid_values",
        ],
        "CompareResult": ["attr", "a_value", "b_value", "a", "b", "diff", "ratio"],
        "CompareTotals": [
            "input_tokens", "output_tokens", "cache_read_tokens", "cache_creation_tokens",
            "cost_usd", "duration_ms",
        ],
        "LogLines": ["records", "skipped"],
        "LogRecord": ["record_attrs", "resource_attrs"],
        "MetricLines": ["points", "skipped"],
        "MetricPoint": ["attrs", "value"],
        "ReadOutcome": ["state", "lines", "reason"],
        "Reader": ["files", "directory"],
        "ReportResult": ["state", "report", "reason"],
        "SessionMetricsCheck": [
            "session_id", "log_cost_usd", "metric_cost_usd", "within_tolerance",
            "possible_causes",
        ],
        "StreamReport": [
            "rows", "subagent_rows", "metrics_check", "skipped_lines", "compare",
            "skipped_metric_lines", "subagents_filtered_out", "metrics_state", "metrics_reason",
        ],
        "SubagentRow": ["session_id", "agent_type", "count", "duration_ms", "total_tool_uses"],
        "_ParsedMetrics": ["lines", "invalid_cost_values_by_session"],
    },
}


_PRIVATE_VALIDATORS = ("_has_array_or_object_key", "_stops_a_loop", "_cost_datapoints")


_LEFT_OUT_FUNCTIONS = ("_left_out_notice", "_left_out_entry")


_LEFT_OUT_HELPERS = ("_FIGURE_LABELS", "_AGENTS_LEFT_OUT", "_CHECK_LEFT_OUT", *_LEFT_OUT_FUNCTIONS)


_NOT_ADDED_UP_FUNCTIONS = ("_report_total", "_not_added_up_groups", "_not_added_up_notice")


_NOT_ADDED_UP_HELPERS = ("_COMPARE_LABELS", "_NOT_ADDED_UP", *_NOT_ADDED_UP_FUNCTIONS)


def _current_inventory():
    import dataclasses
    import inspect

    module = stream_usage
    found = {"all": list(__import__("ka_telemetry").__all__), "names": sorted(vars(module)),
             "sigs": {}, "fields": {}}
    for name, value in sorted(vars(module).items()):
        if name.startswith("__"):
            continue
        if inspect.isfunction(value) and value.__module__ == module.__name__:
            found["sigs"][name] = str(inspect.signature(value))
        elif inspect.isclass(value) and value.__module__ == module.__name__:
            if dataclasses.is_dataclass(value):
                found["fields"][name] = [f.name for f in dataclasses.fields(value)]
            for member, method in sorted(vars(value).items()):
                # Only what the class defines: an Enum on 3.11 also carries one inherited from Enum.
                defined_here = getattr(method, "__qualname__", "") == f"{name}.{member}"
                if inspect.isfunction(method) and not member.startswith("__") and defined_here:
                    found["sigs"][name + "." + member] = str(inspect.signature(method))
    return found


def _public_fold_read(path, factory=_RecordingFold):
    made: list = []

    def new_fold():
        made.append(factory())
        return made[-1]

    return stream_usage.Files().fold_outcome(path, new_fold), made


_STREAM = Path("/stream")


_UNHASHABLE = {"stringValue": ["not", "hashable"]}


@dataclass(frozen=True)
class _FoldAnswer:
    """What a port's line-by-line read answers: its state and, when it read, the fold."""

    state: stream_usage.ReadState
    fold: object = None


class _LinePort:
    """A hand-written port for the lookup: feeds scripted lines to the fold, then answers or fails
    as scripted, hands out real scratch directories, and records what it was asked for."""

    def __init__(self, lines=(), *, state=stream_usage.ReadState.READ, failure=None,
                 scratch_failure=None):
        self._lines = tuple(lines)
        self._state = state
        self._failure = failure
        self._scratch_failure = scratch_failure
        self.read_paths: list[Path] = []
        self.scratch_allocations = 0

    def fold_outcome(self, path, new_fold):
        self.read_paths.append(path)
        if self._state is not stream_usage.ReadState.READ:
            return _FoldAnswer(state=self._state)
        fold = new_fold()
        for line in self._lines:
            fold.add_line(line)
        if self._failure is not None:
            raise self._failure
        return _FoldAnswer(state=stream_usage.ReadState.READ, fold=fold)

    def temporary_directory(self):
        import tempfile

        self.scratch_allocations += 1
        if self._scratch_failure is not None:
            raise self._scratch_failure
        return tempfile.TemporaryDirectory()


def _lookup_over(port, ids):
    return stream_usage.agent_session_matches(
        tuple(ids), stream_usage.Reader(files=port, directory=_STREAM)
    )


def _lookup_outcome(lines, ids):
    """What the lookup came to over `lines`: the matched ids, or the type of what it raised."""
    try:
        return ("value", _lookup_over(_LinePort(lines), ids))
    except Exception as failure:  # the test compares failures, so it must catch any
        return ("raised", type(failure))


def _lookup_outcome_over(port, ids):
    """`_lookup_outcome` over a port the caller keeps, to read what it was asked for."""
    try:
        return ("value", _lookup_over(port, ids))
    except Exception as failure:  # the test compares failures, so it must catch any
        return ("raised", type(failure))


def _oracle_outcome(lines, ids):
    """What `agents --where session.id=<id>` computes for each asked id: `agent_rows` over the same
    decoded records, a row for an id meaning a match, and whatever it raises."""
    try:
        records = stream_usage.read_log_lines(list(lines)).records
        return (
            "value",
            tuple(
                session
                for session in dict.fromkeys(ids)
                if stream_usage.agent_rows(records, (("session.id", session),))
            ),
        )
    except Exception as failure:  # the test compares failures, so it must catch any
        return ("raised", type(failure))


_ORACLE_FIXTURES = {
    "ordinary": [_log_line(_request("A")), _log_line(_request("A", agent="a2"))],
    "overflow in one row": [
        _log_line(_request("A", cost_usd=1e308)),
        _log_line(_request("A", cost_usd=1e308)),
    ],
    "overflow then relief": [
        _log_line(_request("A", cost_usd=1e308)),
        _log_line(_request("A", cost_usd=1e308)),
        _log_line(_request("A", cost_usd=-1e308)),
    ],
    "infinities that cancel": [
        _log_line(_request("A", cost_usd="inf")),
        _log_line(_request("A", cost_usd="-inf")),
    ],
    "keys equal in Python, of different types, share one row": [
        _log_line(_request("A", run=1, cost_usd=1e308)),
        _log_line(_request("A", run=1.0, cost_usd=1e308)),
    ],
    "keys equal in Python, int and bool, share one row": [
        _log_line(_request("A", run=1, cost_usd=1e308)),
        _log_line(_request("A", run=True, cost_usd=1e308)),
    ],
    "keys that differ stay two rows": [
        _log_line(_request("A", run=1, cost_usd=1e308)),
        _log_line(_request("A", run=2, cost_usd=-1e308)),
    ],
    "equal models merge": [
        _log_line(_request("A", model=1)),
        _log_line(_request("A", model=1.0)),
        _log_line(_request("A", model=True)),
    ],
    "numeric models sort": [_log_line(_request("A", model=2)), _log_line(_request("A", model=1.5))],
    "text models sort": [_log_line(_request("A", model="b")), _log_line(_request("A", model="a"))],
    "text and number models do not": [
        _log_line(_request("A", model="a")),
        _log_line(_request("A", model=1)),
    ],
    "text and number models in different rows": [
        _log_line(_request("A", model="a")),
        _log_line(_request("A", agent="a2", model=1)),
    ],
    "unhashable model": [_log_line(_request("A", model=_UNHASHABLE))],
    "unhashable key part": [_log_line(_request("A", agent=_UNHASHABLE))],
    "unhashable model among others": [
        _log_line(_request("A", model="a")),
        _log_line(_request("A", model=_UNHASHABLE)),
    ],
    "numbers that are not numbers": [
        _log_line(_request("A", cost_usd="many", input_tokens=True, duration_ms=_MISSING)),
    ],
    "no asked session": [_log_line(_request("U"))],
}


def _agents_command_shows(directory, lines, session):
    """Whether the real `ka-telemetry agents --where session.id=<session>` over `lines` exits 0 and
    shows a row for `session`: the independent oracle, never the lookup itself."""
    import subprocess
    import sys

    (directory / "logs.jsonl").write_text("".join(f"{line}\n" for line in lines))
    product = Path(__file__).resolve().parent.parent
    result = subprocess.run(
        [sys.executable, "-B", "-m", "ka_telemetry", "agents", "--dir", str(directory),
         "--where", f"session.id={session}"],
        capture_output=True, text=True, check=False, cwd=directory,
        env={"HOME": str(directory), "PYTHONPATH": str(product)},
    )
    assert result.returncode == 0, (session, result.stderr)
    return f"session={session} " in result.stdout


def _form_two_stream(model_records):
    return [_log_line(_request("A")), *(_log_line(rec) for rec in model_records)]


def _rows_costing(session, *costs, models=None):
    """One record for each cost, each in a row of its own (`worker-0`, `worker-1`, ...)."""
    return [
        _log_line(_request(session, agent=f"worker-{n}", cost_usd=cost, **(models or {})))
        for n, cost in enumerate(costs)
    ]


_RECOVERABLE_BLOCKERS = [
    pytest.param(
        [_log_line(_request("C", cost_usd=1e308)), _log_line(_request("C", cost_usd=1e308))],
        id="an unasked row whose costs overflow",
    ),
    pytest.param(
        [
            _log_line(_request("C", input_tokens=1e308)),
            _log_line(_request("C", input_tokens=1e308)),
        ],
        id="an unasked row whose tokens overflow",
    ),
    pytest.param([_log_line(_request("C", run=_UNHASHABLE))], id="an unasked unbuildable key"),
    pytest.param(
        [_log_line(_request("C", run=_UNHASHABLE, model=_MISSING))],
        id="an unasked unbuildable key on a record with no model",
    ),
]


def _spilling(monkeypatch, rows=2):
    monkeypatch.setattr(_stream_read, "_RESIDENT_ROWS", rows)


def _a_figure_too_large_stops_agents(records):
    """Whether some session holds a figure too large for a float and is not left out by anything
    else: `agents` cannot leave a session out for that figure of a row, so a session that still
    cannot be built with that figure of that row set to zero is left out for another reason, and
    what it holds stops nothing."""

    def too_large(record):
        return {
            name
            for name in stream_usage.SUMMED_FIELDS
            if not _stream_read._fits_a_float(stream_usage.as_number(record.record_attrs.get(name)))
        }

    by_session = {}
    for record in records:
        by_session.setdefault(str(stream_usage._attr(record, "session.id")), []).append(record)
    for own in by_session.values():
        figures_by_row = {}
        for record in own:
            found = too_large(record)
            if found:
                figures_by_row.setdefault(_stream_read._row_key(record, None, label_attrs=_inputs().records._label_attrs), set()).update(found)
        if not figures_by_row:
            continue
        zeroed = [
            replace(
                record,
                record_attrs={
                    **record.record_attrs,
                    **dict.fromkeys(figures_by_row.get(_stream_read._row_key(record, None, label_attrs=_inputs().records._label_attrs), ()), 0),
                },
            )
            for record in own
        ]
        try:
            stream_usage.agent_rows(zeroed, ())
        except (TypeError, ValueError, OverflowError):
            continue  # left out by another figure or row of its own
        return True
    return False


def _form_one_oracle(lines, ids):
    """What the lookup should answer, with form one read as CP-717 states it: `agents`'s own rows
    for each asked id, and a session left out when `agents --where session.id=<id>` stops on the
    stream but shows each of the session's rows standing alone, and shows the stream with every
    cost of the session set to zero. `agents` ranks a session's costs whichever models its rows
    hold, and `_agents_stops` prints the rows with no such reading, so that question is asked with
    each model of the session that is not text made text; models that cannot share a row have
    raised by then."""
    try:
        records = stream_usage.read_log_lines(list(lines)).records
        # A session whose rows cannot be built is left out by `agents`, and the others keep their
        # place; where a session that is not left out holds a figure too large for a float,
        # `agents` can stop and the lookup answers as it did before, a failure of the data raised.
        stopped = _a_figure_too_large_stops_agents(records)
        answer = []
        for session in dict.fromkeys(ids):
            try:
                rows = stream_usage.agent_rows(records, (("session.id", session),))
            except (TypeError, ValueError, OverflowError):
                if stopped:
                    raise
                continue
            if not rows:
                continue
            text = [_models_as_text(line, session) for line in lines]
            in_form_one = (
                _agents_stops(text, session)
                and not _agents_stops([_zero_costs(line, session) for line in text], session)
                and not any(_agents_stops(row, session) for row in _row_lines(text, session))
            )
            if not in_form_one:
                answer.append(session)
        return ("value", tuple(answer))
    except Exception as failure:  # the test compares failures, so it must catch any
        return ("raised", type(failure))


def _agents_stops(lines, session):
    """Whether `agents --where session.id=<session>` stops on `lines`: the whole-file report built,
    with no metrics file, and printed as the command prints it."""
    try:
        report = _batch_report(lines, None, where=(("session.id", session),))
        stream_usage.render(
            report.rows,
            report.subagent_rows,
            report.metrics_check,
            report.skipped_lines,
            report.compare,
            skipped_metric_lines=report.skipped_metric_lines,
            subagents_filtered_out=report.subagents_filtered_out,
            metrics_state=report.metrics_state,
            metrics_reason=report.metrics_reason,
            directory=_STREAM,
        )
    except Exception:  # whatever stops the command
        return True
    return False


def _models_as_text(line, session):
    """`line` with each model of a record of `session` that is not text made text."""
    export = json.loads(line)
    for resource in export["body"]["resourceLogs"]:
        for scope in resource["scopeLogs"]:
            for record in scope["logRecords"]:
                attributes = record["attributes"]
                ours = {"key": "session.id", "value": {"stringValue": session}} in attributes
                for attribute in attributes:
                    is_model = attribute["key"] == "model"
                    if ours and is_model and "stringValue" not in attribute["value"]:
                        attribute["value"] = {"stringValue": "m"}
    return json.dumps(export)


def _zero_costs(line, session):
    """`line` with the `cost_usd` of every record of `session` set to zero."""
    export = json.loads(line)
    for resource in export["body"]["resourceLogs"]:
        for scope in resource["scopeLogs"]:
            for record in scope["logRecords"]:
                attributes = record["attributes"]
                ours = {"key": "session.id", "value": {"stringValue": session}} in attributes
                for attribute in attributes:
                    if ours and attribute["key"] == "cost_usd":
                        attribute["value"] = {"intValue": 0}
    return json.dumps(export)


def _row_lines(lines, session):
    """The lines of `session`'s `api_request` records, one list for each row `agents` builds of
    them, its keys compared as Python compares them."""
    rows = []
    where = (("session.id", session),)
    for line in lines:
        for record in stream_usage.api_request_records(
            stream_usage.read_log_lines([line]).records, where
        ):
            key = _stream_read._row_key(record, None, label_attrs=_inputs().records._label_attrs)
            row = next((row for row_key, row in rows if row_key == key), None)
            if row is None:
                rows.append((key, [line]))
            else:
                row.append(line)
    return [row for _, row in rows]


class _ScanBreaks:
    """A scratch database whose ordered read of the row costs fails after its first row."""

    def __init__(self, database):
        self._database = database

    def __enter__(self):
        self._database.__enter__()
        return self

    def __exit__(self, *exc):
        return self._database.__exit__(*exc)

    def executemany(self, *args):
        return self._database.executemany(*args)

    def close(self):
        self._database.close()

    def execute(self, sql, *args):
        cursor = self._database.execute(sql, *args)
        if not sql.startswith("SELECT"):
            return cursor
        return _BreaksAfterFirst(cursor)


class _BreaksAfterFirst:
    """A cursor that yields its first row and then fails, as a read that breaks part way does."""

    def __init__(self, cursor):
        self._cursor = cursor

    def __iter__(self):
        import sqlite3

        yield next(iter(self._cursor))
        raise sqlite3.OperationalError("scan broke")

    def close(self):
        self._cursor.close()


class _WatchedFiles(stream_usage.Files):
    """The real port, watched: remembers each scratch directory it handed out and what the
    directory held when its context closed."""

    def __init__(self) -> None:
        self.directories: list[Path] = []
        self.held_at_close: list[list[str]] = []

    def temporary_directory(self):
        inner = super().temporary_directory()
        files = self

        class _Watched:
            def __enter__(self):
                directory = Path(inner.__enter__())
                files.directories.append(directory)
                return str(directory)

            def __exit__(self, *exc):
                directory = files.directories[-1]
                files.held_at_close.append(sorted(path.name for path in directory.iterdir()))
                return inner.__exit__(*exc)

        return _Watched()


class _WatchedFilesOver:
    """A port feeding scripted lines whose scratch directories are those of a `_WatchedFiles`."""

    def __init__(self, watched, lines):
        self._watched = watched
        self._lines = tuple(lines)

    def temporary_directory(self):
        return self._watched.temporary_directory()

    def fold_outcome(self, path, new_fold):
        fold = new_fold()
        for line in self._lines:
            fold.add_line(line)
        return _FoldAnswer(state=stream_usage.ReadState.READ, fold=fold)


def _many_rows(count, *, session="A", cost=0.5):
    return [_log_line(_request(session, agent=f"agent-{n}", cost_usd=cost)) for n in range(count)]


class _ScratchContext:
    """A scratch context that says what it was asked to do, and fails where it is told to."""

    def __init__(self, directory, *, enter_failure=None, exit_failure=None):
        self.directory = directory
        self.enter_failure = enter_failure
        self.exit_failure = exit_failure
        self.entered = 0
        self.exited = 0
        self.exit_arguments = None

    def __enter__(self):
        self.entered += 1
        if self.enter_failure is not None:
            raise self.enter_failure
        return str(self.directory)

    def __exit__(self, *exc):
        self.exited += 1
        self.exit_arguments = exc
        if self.exit_failure is not None:
            raise self.exit_failure
        return False


class _ScriptedScratchPort(_LinePort):
    def __init__(self, lines, context, **options):
        super().__init__(lines, **options)
        self._context = context

    def temporary_directory(self):
        self.scratch_allocations += 1
        return self._context


def _fresh_directory(parent, name):
    """A new empty directory: the port hands every lookup one of its own."""
    directory = parent / name
    directory.mkdir()
    return directory


def _kind(outcome):
    """An outcome with the type of what it raised set aside."""
    return ("raised",) if outcome[0] == "raised" else outcome


def _write_stream(directory, logs, metrics=None, *, raw_logs=None):
    (directory / "logs.jsonl").write_bytes(
        raw_logs if raw_logs is not None else "\n".join(logs).encode() + b"\n"
    )
    if metrics is not None:
        (directory / "metrics.jsonl").write_bytes("\n".join(metrics).encode() + b"\n")


def _default_reader(directory):
    return stream_usage.Reader(files=stream_usage.Files(), directory=directory)


class _Port:
    """A hand-written port: only `read_outcome`, answering from scripted outcomes, and counting."""

    def __init__(self, **outcomes):
        self._outcomes = outcomes
        self.calls = []

    def read_outcome(self, path):
        self.calls.append(path.name)
        return self._outcomes[path.name]


def _reader_over(port):
    return stream_usage.Reader(files=port, directory=Path("/stream"))


def _read(lines):
    return stream_usage.ReadOutcome(state=stream_usage.ReadState.READ, lines=tuple(lines))


def _random_request(generator):
    values = [0, 1, 2, 0.1, 0.25, 1e16, -1e16, "3", "x", True, None, 2**53 + 1, "1e3", _MISSING]
    labels = {}
    if generator.random() < 0.5:
        labels["team.name"] = generator.choice(["alpha", "beta", "alpha\x00" + "00E9"])
    if generator.random() < 0.3:
        labels["team.run_id"] = generator.choice(["r1", "r2"])
    if generator.random() < 0.5:
        labels["arm"] = generator.choice(["a", "b", "c"])
    return _request(
        generator.choice(["s1", "s2", "s3", None]),
        agent=generator.choice(["a1", "a2", _MISSING]),
        model=generator.choice(["m1", "m2", _MISSING]),
        run=generator.choice(["r1", _MISSING]),
        **{name: generator.choice(values) for name in stream_usage.SUMMED_FIELDS},
        **labels,
    )


def _random_completed(generator):
    values = [0, 3, 1.5, "4", "slow", True, None, _MISSING]
    return _completed(
        generator.choice(["s1", "s2", None]),
        generator.choice(["general", "explore", _MISSING]),
        duration_ms=generator.choice(values),
        total_tool_uses=generator.choice(values),
    )


def _random_logs(generator):
    lines = []
    for _ in range(generator.randint(0, 12)):
        if generator.random() < 0.1:
            lines.append(generator.choice(["", "junk", "{}", "[]", '{"body": {}}']))
            continue
        records = [
            _random_request(generator) if generator.random() < 0.8 else _random_completed(generator)
            for _ in range(generator.randint(1, 4))
        ]
        resource = {}
        if generator.random() < 0.3:
            resource = {"arm": generator.choice(["a", "b"]), "team.name": "gamma"}
        lines.append(_log_line(*records, resource=resource))
    return lines


def _random_metrics(generator):
    if generator.random() < 0.2:
        return None
    lines = []
    for _ in range(generator.randint(0, 6)):
        if generator.random() < 0.15:
            lines.append(generator.choice(["", "bad", "{}"]))
            continue
        points = [
            (
                generator.choice(["s1", "s2", "s3", None]),
                generator.choice([0.1, 0.25, 0.6, 1e16, -1e16, 1, "bad", True]),
                generator.choice(["asDouble", "asInt"]),
            )
            for _ in range(generator.randint(1, 3))
        ]
        lines.append(_metric_line(*points))
    return lines


def _random_options(generator):
    options = {}
    if generator.random() < 0.4:
        options["prefix"] = "team"
    if generator.random() < 0.4:
        options["where"] = generator.choice(
            [(("arm", "a"),), (("team.name", "alpha"),), (("agent.name", "a1"), ("arm", "b"))]
        )
    if generator.random() < 0.4:
        options["comparison"] = generator.choice(
            [("arm", "a", "b"), ("arm", "a", "a"), ("team.name", "alpha", "beta")]
        )
    return options


def _accepted_collision_record(number, *, cost=0.5):
    import sys

    record, = stream_usage.read_log_lines([
        _log_line(_request("A", run=number * sys.hash_info.modulus, cost_usd=cost))
    ]).records
    rows = stream_usage.agent_rows((record,), where=(("session.id", "A"),))
    assert len(rows) == 1 and rows[0].cost_usd == cost
    return record


_COST_TOTAL_INDEX = stream_usage.SUMMED_FIELDS.index("cost_usd")


def _check_totals(check):
    check.validate()
    return tuple(total.result() for total in check._totals)


@pytest.fixture
def collision_store():
    import tempfile
    from contextlib import contextmanager

    @contextmanager
    def populated(count):
        import pickle

        with tempfile.TemporaryDirectory() as directory:
            store = _stream_read._ScratchRowChecks(Path(directory), new_check=partial(_stream_read._RowCheck, bindings=_inputs()), bindings=_inputs())
            try:
                database = store._opened()
                keys = []
                expected = []
                for number in range(1, count + 1):
                    record = _accepted_collision_record(number, cost=number + 0.5)
                    key = _stream_read._row_key(
                        record, None, label_attrs=_inputs().records._label_attrs
                    )
                    check = _stream_read._RowCheck( bindings=_inputs())
                    check.add(record)
                    keys.append(key)
                    expected.append(_check_totals(check))
                    database.execute(
                        "INSERT INTO rows (bucket, key, state) VALUES (?, ?, ?)",
                        (hash(key), store._dumped_key(key), pickle.dumps(check)),
                    )
                database.commit()
                run_ids = sorted(key[1] for key in keys)
                assert len(run_ids) == count
                assert all(first < second for first, second in zip(run_ids, run_ids[1:]))
                assert all(hash(key) == hash(keys[0]) for key in keys)
                assert database.execute("SELECT count(*) FROM rows").fetchone() == (count,)
                assert database.execute(
                    "SELECT count(*) FROM rows WHERE bucket = ?", (hash(keys[0]),)
                ).fetchone() == (count,)
                yield store, keys, expected
            finally:
                store.close()
        assert not Path(directory).exists()

    return populated


def _collision_search_peak(collision_store, count, *, present):
    import sys
    import tracemalloc

    with collision_store(count) as (store, keys, expected):
        traversal = list(store._database.execute(
            "SELECT id, key, state FROM rows WHERE bucket = ?", (hash(keys[0]),)
        ))
        if present:
            target_id, encoded, _ = traversal[-1]
            key = store._loaded_key(encoded)
            assert len(traversal) == count and target_id != traversal[0][0]
            assert all(store._loaded_key(row[1]) != key for row in traversal[:-1])
            expected_totals = expected[key[1] // sys.hash_info.modulus - 1]
        else:
            key = _stream_read._row_key(_accepted_collision_record(count + 1), None, label_attrs=_inputs().records._label_attrs)
            assert hash(key) == hash(keys[0]) and key not in keys
        del traversal
        tracemalloc.start()
        try:
            result = store._stored(key)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        if present:
            assert result is not None and result[0] == target_id
            assert _check_totals(result[1]) == expected_totals
        else:
            assert result is None
        assert peak > 0
        return peak


class _ComparedTuple(tuple):
    __hash__ = tuple.__hash__

    def __new__(cls, key):
        instance = super().__new__(cls, key)
        instance.compared = []
        return instance

    def __eq__(self, other):
        self.compared.append(other)
        return tuple.__eq__(self, other)


class _ObservedSearchRows:
    def __init__(self, *, fail_after=None):
        self.fail_after = fail_after
        self.searches = {}

    def __call__(self, cursor, row):
        if tuple(column[0] for column in cursor.description) == ("id", "key", "state"):
            consumed = self.searches.setdefault(cursor, 0)
            if consumed == self.fail_after:
                raise OSError("collision scan failed")
            self.searches[cursor] = consumed + 1
        return row

    def assert_released(self):
        import sqlite3

        assert self.searches
        for cursor in self.searches:
            with pytest.raises(sqlite3.ProgrammingError, match="closed"):
                cursor.fetchone()


class _ObservedCollisionFiles(_WatchedFiles):
    def __init__(self, row_factory):
        super().__init__()
        self.row_factory = row_factory
        self.databases = []

    def fold_outcome(self, path, new_fold):
        def observed_fold():
            fold = new_fold()
            database = fold._reading_past._rows._opened()
            database.row_factory = self.row_factory
            self.databases.append(database)
            return fold

        return super().fold_outcome(path, observed_fold)


def _rejected_line(*records, session="s1", agent="a1", **fields):
    """A line that holds usable records and one resource whose `resource` is of the wrong kind, so
    the reader rejects the whole line."""
    usable = records or (_request(session, agent=agent, **fields),)
    export = {
        "resourceLogs": [
            {
                "resource": {"attributes": []},
                "scopeLogs": [{"logRecords": [{"attributes": _attributes(r)} for r in usable]}],
            },
            {"resource": 5, "scopeLogs": []},
        ]
    }
    return json.dumps({"body": export})


def _report_without_the_tally(logs, metrics=None, **options):
    """The folded report with `skipped_lines` set aside, as text, so two reports compare on what
    they show and the tally is asserted on its own."""
    report = _assert_same_report(logs, metrics, **options)[1]
    return repr(replace(report, skipped_lines=0)), report.skipped_lines


_VALID_AMONG = [
    _log_line(_request("s1", agent="a1", cost_usd=0.25), _completed("s1", "general")),
    _log_line(_request("s2", agent="a2", cost_usd=1.5, arm="b"), resource={"arm": "a"}),
    _log_line(_request("s3", agent="a1", cost_usd=0.5, model="m2")),
]


_METRICS = [_metric_line(("s1", 0.25), ("s2", 1.5), ("s3", 0.5))]


def _attempt_over(reader, **options):
    """The private attempt `agents` makes, over `reader`, with the options a bare call has."""
    options = {"prefix": None, "where": (), "comparison": None, **options}
    return _stream_read._agents_read(reader, **options, bindings=_inputs())


class _ScratchPort(_Port):
    """A hand-written port with a scratch seam, answering `read_outcome` from scripted outcomes."""

    def __init__(self, **outcomes):
        super().__init__(**outcomes)
        self.scratch_allocations = 0

    def temporary_directory(self):
        import tempfile

        self.scratch_allocations += 1
        return tempfile.TemporaryDirectory()


class _FakeDirectory:
    """A directory whose children are scripted paths, so a read can fail where it is told to."""

    def __init__(self, **children):
        self._children = children

    def __truediv__(self, name):
        return self._children[name]


def _fake_reader(logs, metrics=None):
    absent = FileNotFoundError(2, "No such file")
    metrics = metrics or _FakePath(open_error=absent, stat_error=absent)
    return stream_usage.Reader(
        files=stream_usage.Files(),
        directory=_FakeDirectory(**{"logs.jsonl": logs, "metrics.jsonl": metrics}),
    )


def _logs_path(lines):
    return _FakePath(_FakeHandle(["\n".join(lines).encode() + b"\n"]))


def _agents_stream(tmp_path, logs, metrics=None):
    _write_stream(tmp_path, logs, metrics)
    return _default_reader(tmp_path)


_REFERENCE_LINES = [
    _log_line(_request("s1", cost_usd=0.25), _request("s1", agent="a2", cost_usd=0.5)),
    _log_line(_request("s2", model="m2", cost_usd=1.5), _completed("s1")),
    "not json",
    _log_line(_request("s1", cost_usd=0.125, **{"team.name": "alpha"})),
]


def _watch_scratch(monkeypatch):
    made = []
    original = stream_usage.Files.temporary_directory

    def watched(self):
        inner = original(self)

        class Context:
            def __enter__(self):
                directory = Path(inner.__enter__())
                made.append(directory)
                return str(directory)

            def __exit__(self, *exc):
                return inner.__exit__(*exc)

        return Context()

    monkeypatch.setattr(stream_usage.Files, "temporary_directory", watched)
    return made


_EXCLUSION_STREAM = [
    [_request("A", cost_usd=1e16, arm="x"), _request("B", cost_usd=1.0, arm="x")],
    [_request("B", agent="x", cost_usd=2.5, arm="y"), _completed("B"), _completed("A")],
    [_request(_MISSING, cost_usd=0.25, arm="y", model="mn")],
    "garbage {",
    [_request("A", cost_usd=-1e16, arm="x")],
    [_request("B", cost_usd=0.125, arm="y", model="m2")],
    [_request("A", cost_usd=1.0, arm="y")],
    [_request("C", model="m2", cost_usd=0.125, arm="x")],
    [_request("B", cost_usd=3.0, arm="x")],
]


def _stream_lines(entries, *, without=frozenset(), resource=None):
    """The lines of `entries`; `without` names sessions whose `api_request` records are deleted
    while the lines that held them stay."""

    def kept(record):
        removed = record.get("event.name") == "api_request" and record.get("session.id") in without
        return not removed

    return [
        entry if isinstance(entry, str)
        else _log_line(*[r for r in entry if kept(r)], resource=resource)
        for entry in entries
    ]


def _excluding_report(lines, *, excluded=None, **options):
    options = {"prefix": None, "where": (), "comparison": None, **options}
    if excluded is not None:
        options["excluded_sessions"] = excluded
    fold = _stream_read._ReportFold(**options, bindings=_inputs())
    for line in lines:
        fold.add_line(line)
    return fold.report(None, stream_usage.ReadState.NOTHING_RECEIVED, None)


_EXCLUSION_OPTIONS = [
    {},
    {"where": (("arm", "x"),)},
    {"where": (("arm", "y"),), "comparison": ("arm", "x", "y")},
    {"comparison": ("arm", "x", "y")},
    {"comparison": ("session.id", "A", "B")},
]


_FIGURES = stream_usage.SUMMED_FIELDS


_BIG = 1e308


def _diagnosis(entries, **options):
    options = {"prefix": None, "where": (), **options}
    return _stream_read._diagnose(_stream_lines(entries), **options, bindings=_inputs())


def _named(diagnosis):
    """What the diagnosis says to print: each named session with its figures and its models."""
    return {
        found.session_id: (found.figures_not_added_up, found.models_not_compared)
        for found in diagnosis.left_out
    }


def _pair(session="B", **fields):
    """Two requests of one row, each carrying `fields`."""
    return [_request(session, **fields), _request(session, **fields)]


_LIST_MODEL = {"stringValue": ["x"]}


_RECOVERY_ENTRIES = [
    [_request("A", cost_usd=0.25, model="claude-x")],
    _pair("B", cost_usd=_BIG),
    [_request("C", model="m"), _request("C", model=7)],
    [_request("D", model="m", cost_usd=_BIG), _request("D", model=7, cost_usd=_BIG)],
    [_completed("B")],
    "garbage {",
]


_RECOVERY_METRICS = [_metric_line(("A", 0.25))]


_RECOVERY_OPTIONS = [
    {},
    {"where": (("session.id", "A"),)},
    {"where": (("session.id", "B"),)},
    {"prefix": "team"},
    {"comparison": ("session.id", "A", "B")},
]


def _recover(reader, **options):
    """What `main` does after the original read failed: the original, then `recover()`."""
    with _attempt_over(reader, **options) as attempt:
        _outcome(attempt.original)
        return attempt.recover()


def _metrics_paths():
    absent = FileNotFoundError(2, "No such file")
    denied = PermissionError(13, "Permission denied")
    return {
        "read": lambda: _FakePath(_FakeHandle([_metric_line(("A", 0.5)).encode() + b"\n"])),
        "absent": lambda: _FakePath(open_error=absent, stat_error=absent),
        "unopenable": lambda: _FakePath(open_error=denied),
        "uninspectable": lambda: _FakePath(open_error=denied, stat_error=denied),
    }


def _check_diagnosis(entries):
    return _stream_read._diagnose(_stream_lines(entries), prefix=None, where=(), for_check=True, bindings=_inputs())


def _check_recover(reader):
    """What `check_main` does after the original failed: the original, then `recover(for_check)`."""
    with _attempt_over(reader) as attempt:
        _outcome(attempt.original)
        return attempt.recover(for_check=True)


def _costs(session, *values, agent="a1"):
    return [_request(session, agent=agent, cost_usd=value) for value in values]


def _stream_dir(tmp_path, logs):
    _write_stream(tmp_path, logs, None)
    return tmp_path


class _RecordedScratchFiles(stream_usage.Files):
    """A hand-written `Files` port that hands out the real port's scratch and records each one it
    hands out, so a test can see whether it was removed; every read is the real port's."""

    def __init__(self):
        super().__init__()
        self.made: list[Path] = []

    def temporary_directory(self):
        inner = super().temporary_directory()
        made = self.made

        class Recorded:
            def __enter__(self):
                directory = Path(inner.__enter__())
                made.append(directory)
                return str(directory)

            def __exit__(self, *exc):
                return inner.__exit__(*exc)

        return Recorded()


class _NoScratchFiles(stream_usage.Files):
    """A hand-written `Files` port whose scratch seam refuses, every read left as the real port's."""

    def temporary_directory(self):
        raise OSError(errno.ENOSPC, "no space")


_MODES = ("strict", "text", "json")


_RECOVERING_MODES = ("text", "json")


def _side_over(*requests, value="x", prefix=None):
    """A `--compare` side that has been given `requests`, one record each, in order."""
    side = _stream_read._CompareSide( bindings=_inputs())
    for request in requests:
        for record in stream_usage.read_log_lines([_log_line(request)]).records:
            side.add(record, prefix)
    return side


def _across_sessions(field, first, second, **rest):
    """Two sessions, each holding one request that carries `first` / `second` for `field`."""
    return (_request("s1", **{field: first}, **rest), _request("s2", **{field: second}, **rest))


def _unavailable(group):
    """The totals of `group` that came back as `None`, by field name."""
    return {name for name in _FIGURES if getattr(group.totals, name) is None}


_SIDES = ("agent.name", "x", "y")


def _overflowing_sides():
    """Two sessions of `x` whose costs overflow together, and `C` of `y`."""
    return [
        [_request("A", agent="x", cost_usd=_BIG)],
        [_request("B", agent="x", cost_usd=_BIG)],
        [_request("C", agent="y", cost_usd=0.25)],
    ]


def _compare_a(result):
    return result.report.compare.a


_STRUCTURED_LIST = {"stringValue": ["m"]}


_STRUCTURED_OBJECT = {"stringValue": {"n": "m"}}


_MODEL_POLICIES = ("agents-text", "agents-json", "check")


def _stream_in(tmp_path, name, entries, metrics=None):
    """A reader over a stream of its own, so one test can hold several."""
    directory = tmp_path / name
    directory.mkdir()
    return _agents_stream(directory, _stream_lines(entries), metrics)


def _original_in(tmp_path, name, entries, policy=None, **options):
    """The attempt's `original()` over `entries`: legacy with no policy, projected with one."""
    reader = _stream_in(tmp_path, name, entries)
    if policy is not None:
        options["model_policy"] = policy
    with _attempt_over(reader, **options) as attempt:
        return attempt.original()


def _models_by_session(result):
    return {row.session_id: row.models for row in result.report.rows}


def _record_of(*records, resource=None):
    """The one `LogRecord` a line of `records` reads as."""
    return stream_usage.read_log_lines([_log_line(*records, resource=resource)]).records[0]


def _not_used(tmp_path, name, entries, policy, *, recovering=False, **options):
    """`models_not_used` after the report the command would print: the original, or, when that
    raises, the recovery."""
    reader = _stream_in(tmp_path, name, entries)
    with _attempt_over(reader, model_policy=policy, **options) as attempt:
        if recovering:
            _outcome(attempt.original)
            assert attempt.recover(for_check=policy == "check") is not None
        else:
            assert attempt.original().report is not None
        return attempt.models_not_used


_ROW_KEYS = ("session.id", "workflow.run_id", "query_source", "agent.name")


_VALUE_ENVELOPES = ("stringValue", "intValue", "doubleValue", "boolValue")


_ROW_KEY_LIST = {"stringValue": ["s"]}


_ROW_KEY_OBJECT = {"stringValue": {"n": "s"}}


_OVERFLOWING_B = [
    _request("B", agent=_ROW_KEY_LIST, cost_usd=1e308),
    _request("B", agent=_MISSING, cost_usd=1e308),
]


_STRUCTURED_ROW_VALUES = [["s"], {"n": "s"}, [], {}, [[1], {"a": []}], {"a": {"b": [1]}}]


def _is_structured_envelope(value):
    return isinstance(value, dict) and any(isinstance(v, (list, dict)) for v in value.values())


def _without_structured_row_keys(entries):
    """`entries` as the same stream with each structured row key deleted from its `api_request`
    record: the edit the commands are defined to make, written out the long way."""

    def edit(record):
        if record.get("event.name") != "api_request":
            return record
        return {
            key: value
            for key, value in record.items()
            if not (key in _ROW_KEYS and _is_structured_envelope(value))
        }

    return [entry if isinstance(entry, str) else [edit(r) for r in entry] for entry in entries]


def _row_key_reader(tmp_path, name, entries, metrics=None):
    """A reader over `entries`; the lines are not hashed, as a structured row key cannot be."""
    directory = tmp_path / name
    directory.mkdir()
    lines = [e if isinstance(e, str) else _log_line(*e) for e in entries]
    return _agents_stream(directory, lines, metrics)


def _row_key_options(policy, omit, **options):
    given = dict(options)
    if policy is not None:
        given["model_policy"] = policy
    if omit:
        given["omit_structured_row_keys"] = True
    return given


def _observed(reader, policy, omit, *, for_check=False, **options):
    """Everything an attempt answers for one stream: the first report, the same report asked
    again, the report in another mode, the recovery, and the models it names."""
    with _attempt_over(reader, **_row_key_options(policy, omit, **options)) as attempt:
        first = _outcome(attempt.original)
        again = _outcome(attempt.original)
        in_json = _outcome(lambda: attempt.original(totals_mode="json"))
        recovery = _outcome(lambda: attempt.recover(for_check=for_check))
        recovered_json = _outcome(lambda: attempt.recover(for_check=for_check, totals_mode="json"))
        return tuple(
            repr(part) for part in (first, again, in_json, recovery, recovered_json)
        ) + (attempt.models_not_used,)


def _assert_reads_the_edited_stream(tmp_path, entries, policy, *, metrics=None, **options):
    opted = _row_key_reader(tmp_path, "opted", entries, metrics)
    edited = _row_key_reader(tmp_path, "edited", _without_structured_row_keys(entries), metrics)
    for_check = policy == "check"
    expected = _observed(edited, policy, False, for_check=for_check, **options)
    assert _observed(opted, policy, True, for_check=for_check, **options) == expected
    return expected


_ROW_KEY_ENTRIES = [
    [
        _request(_ROW_KEY_LIST, cost_usd=0.5),
        _request("A", agent=_ROW_KEY_LIST, cost_usd=0.25),
        _request("A", agent=_MISSING, cost_usd=0.5),  # merges with the one above once it is gone
    ],
    [_request("B", source=_ROW_KEY_OBJECT, run=_ROW_KEY_LIST, cost_usd=0.125, **{"team.n": "a"})],
    [_completed("A")],
    "not json",
    [
        _request("C", model="m", agent=_ROW_KEY_OBJECT, cost_usd=0.1),
        _request("D", model=7, cost_usd=0.2, **{"team.n": "b"}),
    ],
    [_request({"intValue": [1]}, agent="a2", cost_usd=2.0), _request("E", cost_usd=0.75)],
]


_ROW_KEY_OPTION_SETS = [
    {},
    {"where": (("session.id", "A"),)},
    {"where": (("agent.name", "a1"),)},
    {"where": (("session.id", "nobody"),)},
    {"comparison": ("agent.name", "a1", "a2")},
    {"prefix": "team"},
    {"prefix": "team", "where": (("team.n", "a"),)},
]


_FIXED_ORDER = ("session.id", "workflow.run_id", "query_source", "agent.name")


def _keys_of(tmp_path, name, entries, *, policy="agents-text", left_out=frozenset(), **options):
    """The keys the attempt names after its report: the first one, or the rebuilt one when the
    stream's first report fails."""
    reader = _row_key_reader(tmp_path, name, entries)
    with _attempt_over(reader, **_row_key_options(policy, True, **options)) as attempt:
        if _outcome(attempt.original)[0] == "raised":
            assert attempt.recover() is not None
        return attempt.row_keys_not_used(left_out)


class _TrackedScratchPort(_ScratchPort):
    """A port that remembers where its scratch directories were made."""

    def __init__(self, **outcomes):
        super().__init__(**outcomes)
        self.scratch_paths = []

    def temporary_directory(self):
        import tempfile

        directory = tempfile.TemporaryDirectory()
        self.scratch_paths.append(Path(directory.name))
        self.scratch_allocations += 1
        return directory


_LABEL_LIST = _ROW_KEY_LIST


_LABEL_OBJECT = _ROW_KEY_OBJECT


_NOT_STRUCTURED_LABELS = [
    {"stringValue": "t"},
    {"intValue": 7},
    {"intValue": "7"},
    {"doubleValue": 1.5},
    {"boolValue": True},
    {"boolValue": False},
    {"stringValue": None},
    {},
    _MISSING,
]


def _group_directory(tmp_path):
    import tempfile

    return Path(tempfile.mkdtemp(dir=tmp_path))


def _group_reader(tmp_path, lines, metrics=None):
    """A reader over a stream written to a directory of its own."""
    return _agents_stream(_group_directory(tmp_path), lines, metrics)


def _group_lines(entries):
    return [e if isinstance(e, str) else _log_line(*e) for e in entries]


def _group_options(policy=None, *, group=True, **options):
    """What both commands pass: the row-key edit, and the group edit unless `group` is off."""
    given = {"omit_structured_row_keys": True, **options}
    if policy is not None:
        given["model_policy"] = policy
    if group:
        given["omit_structured_group_keys"] = True
    return given


def _without_structured_labels(entries, prefix):
    """`entries` as the same stream with each structured label of `prefix` deleted from its
    `api_request` record: the edit the commands are defined to make, written out the long way."""

    def edit(record):
        if record.get("event.name") != "api_request":
            return record
        return {
            key: value
            for key, value in record.items()
            if not (key.startswith(f"{prefix}.") and _is_structured_envelope(value))
        }

    return [entry if isinstance(entry, str) else [edit(r) for r in entry] for entry in entries]


def _read_labels(tmp_path, lines, *, policy=None, left_out=frozenset(), metrics=None, **options):
    """The report an opted-in attempt gives and the labels it names."""
    reader = _group_reader(tmp_path, lines, metrics)
    with _attempt_over(reader, **_group_options(policy, **options)) as attempt:
        report = attempt.original().report
        return report, attempt.labels_not_used(left_out)


def _single_row(report):
    (row,) = report.rows
    return row


_GROUP_POLICIES = [None, *_MODEL_POLICIES]


def _read_subagents(tmp_path, lines, *, policy=None, group=True, **options):
    """The report an attempt gives and the subagent keys it names."""
    reader = _group_reader(tmp_path, lines)
    with _attempt_over(reader, **_group_options(policy, group=group, **options)) as attempt:
        report = attempt.original().report
        return report, attempt.subagent_keys_not_used


def _subagent_row(report):
    (row,) = report.subagent_rows
    return row


_SESSION_A_LOGS = [_log_line(_request("A", cost_usd=0.5))]


def _session_attribute(value):
    return {"key": "session.id", "value": _envelope(value)}


def _metric_export(*points, name="claude_code.cost.usage", resource=None):
    """One `metrics.jsonl` line whose points are `(attributes, value)`, `attributes` being the
    OTLP list as the exporter wrote it, so a key can repeat."""
    data_points = [{"attributes": attributes, "asDouble": value} for attributes, value in points]
    export = {
        "resourceMetrics": [
            {
                "resource": {"attributes": _attributes(resource or {})},
                "scopeMetrics": [{"metrics": [{"name": name, "sum": {"dataPoints": data_points}}]}],
            }
        ]
    }
    return json.dumps({"body": export})


def _read_metric_keys(tmp_path, metrics, *, logs=_SESSION_A_LOGS, policy=None, group=True):
    """The report an attempt gives over `metrics`, and the metric keys it names."""
    reader = _group_reader(tmp_path, logs, metrics)
    with _attempt_over(reader, **_group_options(policy, group=group)) as attempt:
        report = attempt.original().report
        return report, attempt.metric_keys_not_used


def _check_of(report, session="A"):
    (check,) = [check for check in report.metrics_check if check.session_id == session]
    return check


_OFF_STREAMS = {
    "subagent session.id": (
        [_log_line(_request("A", cost_usd=0.5), _completed(_LABEL_LIST))],
        None,
    ),
    "subagent agent_type": (
        [_log_line(_request("A", cost_usd=0.5), _completed("A", agent_type=_LABEL_OBJECT))],
        None,
    ),
    "metric session.id": (_SESSION_A_LOGS, [_metric_line((_LABEL_LIST, 0.5))]),
    "metric session.id, cost not a number": (_SESSION_A_LOGS, [_metric_line((_LABEL_OBJECT, "x"))]),
}


_NUMBER_MODELS = {
    "integer": 7,
    "double": 7.5,
    "boolean": True,
    "numeric string": {"intValue": "7"},
}


_STRUCTURED_MODELS = {
    "list": {"stringValue": ["m"]},
    "object": {"stringValue": {"n": "x"}},
}


def _generated_stream(seed):
    """A stream of asked sessions `A`, `B`, `C` (one of them may overflow, any may be absent) and
    unasked sessions that hold structured and text-and-number models, and the same stream with
    every such value made ordinary: a structured row key taken off its record, and a structured or
    non-comparable model made text. A structured row key sits only on an asked session: on an
    unasked one it is a recovery of its own (the left-out sessions), so none holds a key or a cost
    the model cannot explain, and `agents` finishes on both. Returns the ask as well."""
    rng = random.Random(seed)
    asked = [rng.choice(["A", "B", "C", "absent"]) for _ in range(rng.randint(1, 6))]
    structured = list(_STRUCTURED_MODELS.values())
    stream, ordinary = [], []

    def add(record, plain):
        stream.append(_log_line(record))
        ordinary.append(_log_line(plain))

    for session in "ABC":
        if rng.random() < 0.2:
            continue
        for row in range(rng.randint(1, 3)):
            model = rng.choice(["m", "n", rng.choice(structured)])
            run = rng.choice(["r1", "r2", rng.choice(structured)])
            if session not in asked and isinstance(run, dict):
                run = "r1"
            plain_model = "m" if isinstance(model, dict) else model
            plain_run = _MISSING if isinstance(run, dict) else run
            add(
                _request(session, agent=f"row-{row}", model=model, run=run),
                _request(session, agent=f"row-{row}", model=plain_model, run=plain_run),
            )
    if rng.random() < 0.4:
        for row, cost in enumerate((1e308, 1e308)):
            record = _request("C", agent=f"over-{row}", cost_usd=cost)
            add(record, record)
    for unasked in ("U1", "U2", "U3"):
        kind = rng.choice(["clean", "structured", "mixed", "mixed structured", "absent"])
        if kind == "absent":
            continue
        models = {
            "clean": ["m"],
            "structured": [rng.choice(structured)],
            "mixed": ["m", rng.choice(list(_NUMBER_MODELS.values()))],
            "mixed structured": ["m", rng.choice(list(_NUMBER_MODELS.values())), structured[0]],
        }[kind]
        for model in models:
            plain_model = "m" if not isinstance(model, str) else model
            add(_request(unasked, model=model), _request(unasked, model=plain_model))
    order = list(range(len(stream)))
    rng.shuffle(order)
    return [stream[n] for n in order], [ordinary[n] for n in order], asked


def _one_row_costing(session, *costs, agent="one-row"):
    """One record for each cost, all in the one row of `agent`."""
    return [_log_line(_request(session, agent=agent, cost_usd=cost)) for cost in costs]


_CLEAN_B = _log_line(_request("B"))


_STOPPER = _log_line(_request("U", agent="stopper", cost_usd=10**400))


_STOPPING_NEIGHBOURS = {
    "an unasked list model": [_log_line(_request("W", model=_UNHASHABLE))],
    "an unasked object model": [_log_line(_request("W", model={"stringValue": {"n": "x"}}))],
    "an unasked text and number model": [
        _log_line(_request("W", model="m")),
        _log_line(_request("W", model=7)),
    ],
}


class _FaultAt:
    """Counts the operations the lookup makes on its scratch databases and raises at the `at`th."""

    def __init__(self, at):
        self.at = at
        self.count = 0

    @property
    def fired(self):
        return self.count >= self.at

    def tick(self, what):
        import sqlite3

        self.count += 1
        if self.count == self.at:
            raise sqlite3.OperationalError(f"injected at {what}")


class _FaultyDatabase:
    """A scratch database whose every write, scan row and close counts as one operation."""

    def __init__(self, database, fault):
        self._database = database
        self._fault = fault

    def __enter__(self):
        self._database.__enter__()
        return self

    def __exit__(self, *exc):
        return self._database.__exit__(*exc)

    def execute(self, sql, *args):
        self._fault.tick("execute")
        cursor = self._database.execute(sql, *args)
        return _FaultyCursor(cursor, self._fault) if sql.startswith("SELECT") else cursor

    def executemany(self, *args):
        self._fault.tick("executemany")
        return self._database.executemany(*args)

    def close(self):
        self._database.close()  # closed for real, so a fault here leaves nothing open
        self._fault.tick("close")


class _FaultyCursor:
    def __init__(self, cursor, fault):
        self._cursor = cursor
        self._fault = fault

    def __iter__(self):
        for row in self._cursor:
            self._fault.tick("scan")
            yield row

    def close(self):
        self._cursor.close()


def _stream_touching_every_store():
    """Rows of asked sessions (the rows, the effective-session rows and the costs), an overflowing
    asked session, and unasked sessions left out and kept (the other rows and the verdicts)."""
    return [
        *_many_rows(5, session="A"),
        *_rows_costing("O", 1e308, 1e308),
        _log_line(_request("B", agent="b")),
        *[_log_line(_request(f"U{n}", model="m")) for n in range(4)],
        *[_log_line(_request(f"U{n}", model=7)) for n in range(4)],
        *[_log_line(_request(f"K{n}", agent=f"k{n}")) for n in range(3)],
    ]


def _form_one(session="B"):
    row = _log_line(_request(session, cost_usd=1e308))
    return [row, row]


def _form_two(session="B", *, reverse=False):
    pair = [
        _log_line(_request(session, model="m", cost_usd=1)),
        _log_line(_request(session, model=7, cost_usd=1)),
    ]
    return pair[::-1] if reverse else pair


_CLEAN_A = _log_line(_request("A", cost_usd=0.25))


_LEFT_OUT_FORMS = {
    "form one": _form_one,
    "form two": _form_two,
    "form two reversed": lambda session="B": _form_two(session, reverse=True),
}


def _real_reader(directory, lines):
    (directory / "logs.jsonl").write_text("".join(f"{line}\n" for line in lines))
    return stream_usage.build_reader(directory)


def _asked_of(directory, lines, ids):
    reader = _real_reader(directory, lines)
    return stream_usage.agent_session_matches(tuple(ids), reader)


_DOMAIN_STREAMS = {
    "input tokens too large to add": [
        _log_line(_request("B", input_tokens=1e308)),
        _log_line(_request("B", input_tokens=1e308)),
    ],
    "text beside a double": [
        _log_line(_request("B", model="m")),
        _log_line(_request("B", model={"doubleValue": 2.5})),
    ],
    "text beside a boolean": [
        _log_line(_request("B", model="m")),
        _log_line(_request("B", model={"boolValue": True})),
    ],
}


def _stream_with_recoverable_rejections():
    """Valid records for every store, then sessions `agents` leaves out by a row of their own."""
    return [*_stream_touching_every_store(), *_form_two("R"), *_form_one("Q")]


_REJECTING_ASK = ("A", "O", "R", "B", "Q")


def _agents_command(directory, lines, session):
    """The real `ka-telemetry agents --where session.id=<session>` over `lines`: exit status and
    whether it shows a row for `session`."""
    import subprocess
    import sys

    (directory / "logs.jsonl").write_text("".join(f"{line}\n" for line in lines))
    product = Path(__file__).resolve().parent.parent
    result = subprocess.run(
        [sys.executable, "-B", "-m", "ka_telemetry", "agents", "--dir", str(directory),
         "--where", f"session.id={session}"],
        capture_output=True, text=True, check=False, cwd=directory,
        env={"HOME": str(directory), "PYTHONPATH": str(product)},
    )
    return result.returncode, f"session={session} " in result.stdout


def _resource_only(model):
    return _log_line(_request(_MISSING, model=model), resource={"session.id": "R"})


_REJECTED_KEYS = {
    "keys equal in Python": [(1, "m"), (1.0, 7)],
    "keys whose hash collides, then a bad pair": [(-1, "m"), (-2, "m"), (-1, 7)],
    "a key holding NaN": [({"doubleValue": float("nan")}, "m"), ({"doubleValue": float("nan")}, 7)],
}


def _subagent_pairs(types, session="s"):
    """The `(session, agent type)` pairs of the report both reads give for one session's records,
    after asserting the fold and the batch give the same report."""
    outcome = _assert_same_report([_log_line(*[_completed(session, each) for each in types])])
    assert outcome[0] == "value", outcome
    return [(row.session_id, row.agent_type) for row in outcome[1].subagent_rows], outcome[1]


def _row(session, agent_type):
    return stream_usage.SubagentRow(
        session_id=session, agent_type=agent_type, count=1, duration_ms=0, total_tool_uses=0,
        duration_ms_invalid=0, total_tool_uses_invalid=0,
    )


def _numeric_types(tmp_path, entries, **options):
    """What an attempt that read `entries` gives as `agent_types_not_used`, as reprs."""
    reader = _group_reader(tmp_path, _group_lines(entries))
    with _attempt_over(reader, **options) as attempt:
        assert attempt.original().report is not None
        return [repr(value) for value in attempt.agent_types_not_used]


def _numeric_pairs(tmp_path, entries):
    """What an attempt that read `entries` gives as `agent_type_sessions_not_used`, as reprs."""
    reader = _group_reader(tmp_path, _group_lines(entries))
    with _attempt_over(reader) as attempt:
        assert attempt.original().report is not None
        held = attempt.agent_type_sessions_not_used
        assert isinstance(held, tuple)
        rows = attempt.original().report.subagent_rows
        expected = [
            (row.session_id, row.agent_type)
            for row in rows
            if _stream_read._is_numeric_agent_type(row.agent_type)
        ]
        assert [(repr(a), repr(b)) for a, b in held] == [(repr(a), repr(b)) for a, b in expected]
        return [(repr(session), repr(value)) for session, value in held]


_OVERFLOWING_SESSION = [
    _request("B", cost_usd=1e308),
    _request("B", cost_usd=1e308),
]


def _completed_sessions(logs):
    """The subagent lines of the report both reads give, as `(session, agent type)` pairs, after
    asserting the fold and the batch give the same report."""
    outcome = _assert_same_report(logs)
    assert outcome[0] == "value", outcome
    return [(row.session_id, row.agent_type) for row in outcome[1].subagent_rows]


_SPELLINGS_SHARED = {
    "text 7 left out, number 7 kept": ("7", 7),
    "number 7 left out, text 7 kept": (7, "7"),
    "true left out, text True kept": (True, "True"),
}


def _resource_records(session, records, *, one_line=False):
    """`records` (mappings that name no session) as lines whose resource names `session`."""
    resource = {"session.id": session} if session is not None else None
    if one_line:
        return [_log_line(*records, resource=resource)]
    return [_log_line(record, resource=resource) for record in records]


def _overflowing(**fields):
    return [_request(_MISSING, cost_usd=1e308, **fields) for _ in range(2)]


def _text_and_number(*, reverse=False, **fields):
    pair = [
        _request(_MISSING, model="m", cost_usd=1, **fields),
        _request(_MISSING, model=7, cost_usd=1, **fields),
    ]
    return pair[::-1] if reverse else pair


def _stream_one(*, one_line=False, reverse=False):
    records = _overflowing(agent="worker")
    return [_CLEAN_A, *_resource_records("R", records[::-1] if reverse else records, one_line=one_line)]


def _stream_two(*, one_line=False, reverse=False):
    records = _text_and_number(reverse=reverse, agent="worker")
    return [_CLEAN_A, *_resource_records("R", records, one_line=one_line)]


def _silent_answer(lines, ids, capsys):
    """What `transcript_notes.matched_sessions` answers over `lines`, having written nothing."""
    from ka_telemetry import transcript_notes

    capsys.readouterr()
    reader = stream_usage.Reader(files=_LinePort(lines), directory=_STREAM)
    answer = transcript_notes.matched_sessions(list(ids), reader)
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", ""), ids
    return answer


def _answers(lines, asks, capsys):
    """For each ask: the facade's outcome and the wrapper's answer, the wrapper silent."""
    found = {}
    for ask in asks:
        found[ask] = (_lookup_outcome(lines, list(ask)), _silent_answer(lines, ask, capsys))
    return found


_SURVIVOR_ASKS = {("A",): ("A",), ("A", "R"): ("A",), ("R", "A"): ("A",), ("R",): ()}


def _assert_survivor_answers(lines, capsys):
    found = _answers(lines, _SURVIVOR_ASKS, capsys)
    assert found == {
        ask: (("value", answer), answer) for ask, answer in _SURVIVOR_ASKS.items()
    }


def _bad_group_forms():
    """The ways one session's requests in the shared group get it left out, each as the records of
    an `S` under agent `bad`, with the agent `R` and the clean `A` stay clean beside it."""
    return {
        "same-row cost overflow": _overflowing(agent="bad"),
        "text and number model": _text_and_number(agent="bad"),
        "text and boolean model": [
            _request(_MISSING, model="m", agent="bad"),
            _request(_MISSING, model=True, agent="bad"),
        ],
        "a non-cost figure that cannot be added": [
            _request(_MISSING, agent="bad", input_tokens=1e308) for _ in range(2)
        ],
    }


_SHARED_KEYS = {
    "keys equal in Python": [(1, "m"), (1.0, 7)],
    "keys whose hash collides, then a bad pair": [(-1, "m"), (-2, "m"), (-1, 7)],
    "a key holding NaN": [
        ({"doubleValue": float("nan")}, "m"), ({"doubleValue": float("nan")}, 7)
    ],
}


def _shared_store_lines():
    """`A` on its record, and enough distinct shared rows to push the store out of its set."""
    return [
        _CLEAN_A,
        *[
            _log_line(
                _request(_MISSING, agent=f"shared-{n}", cost_usd=0.25),
                resource={"session.id": "R"},
            )
            for n in range(6)
        ],
    ]


def _fail_the_shared_store(monkeypatch, where):
    """Make `where` of the shared store raise `OSError`, and no other store's."""
    method = "checks" if where == "cursor_close" else where
    original = getattr(_stream_read._ScratchRowChecks, method)

    def is_the_shared_store(store):
        return store._file_name == _stream_read._SHARED_ROWS_FILE

    if where == "checks":

        def failing(self):
            if is_the_shared_store(self):
                raise OSError(errno.EIO, "shared store read refused")
            return original(self)

    elif where == "cursor_close":  # every row read, then the cursor over them refuses to close

        def failing(self):
            yield from original(self)
            if is_the_shared_store(self):
                raise OSError(errno.EIO, "shared store cursor close refused")

        where = "checks"
    elif where == "close":

        def failing(self):
            original(self)
            if is_the_shared_store(self):
                raise OSError(errno.EIO, "shared store close refused")

    else:  # _opened, _push_out

        def failing(self, *args, **kwargs):
            if is_the_shared_store(self):
                raise OSError(errno.EIO, f"shared store {where} refused")
            return original(self, *args, **kwargs)

    monkeypatch.setattr(_stream_read._ScratchRowChecks, where, failing)


_SHARED_STORE_FAILURES = ["_opened", "_push_out", "checks", "cursor_close", "close"]


def _cost_metrics_line(body_places=None):
    point = {
        "attributes": [{"key": "session.id", "value": {"stringValue": "s1"}}],
        "asDouble": 0.5,
    }
    metric = {"name": "claude_code.cost.usage", "sum": {"dataPoints": [point]}}
    body = {"resourceMetrics": [{"scopeMetrics": [{"metrics": [metric]}]}]}
    if body_places:
        body["resourceMetrics"][0]["scopeMetrics"][0]["metrics"].append(body_places)
    return json.dumps({"signal": "metrics", "body": body})


_STATE = stream_usage.ReadState


def _failed(state, reason="Is a directory"):
    return stream_usage.ReadOutcome(state=state, reason=reason)


_ABSENT_FILE = stream_usage.ReadOutcome(state=_STATE.NOTHING_RECEIVED)


_GOOD_LOGS = [_log_line(_request("s1")), "not json", _log_line(_request("s2"))]


_ONE_BAD_LOG = 1  # `"not json"` above


_METRICS_WITH_TWO_BAD_LINES = [_metric_line(("s1", 0.5)), "garbage", '{"body": {"resourceMetrics": 0}}']


def _coverage_of(**outcomes):
    """The attempt's coverage after its original result settles, and the port's calls."""
    port = _ScratchPort(**outcomes)
    with _attempt_over(_reader_over(port)) as attempt:
        attempt.original()
        return attempt.coverage(), port.calls


def _not_read(name, state, reason):
    return {"file": name, "state": state, "reason": reason}


_DECISION_TABLE = [
    pytest.param(
        {"logs.jsonl": _ABSENT_FILE},
        {"files_read": 0, "records_read": 0,
         "files_not_read": [_not_read("logs.jsonl", "nothing_received", None),
                            _not_read("metrics.jsonl", "not_read_without_requests", None)],
         "unreadable_records": 0},
        ["logs.jsonl"],
        id="logs-nothing-received-reads-no-metrics",
    ),
    pytest.param(
        {"logs.jsonl": _read(_GOOD_LOGS), "metrics.jsonl": _read(_METRICS_WITH_TWO_BAD_LINES)},
        {"files_read": 2, "records_read": 3, "files_not_read": [], "unreadable_records": 3},
        ["logs.jsonl", "metrics.jsonl"],
        id="both-read",
    ),
    pytest.param(
        {"logs.jsonl": _read(_GOOD_LOGS), "metrics.jsonl": _ABSENT_FILE},
        {"files_read": 1, "records_read": 2,
         "files_not_read": [_not_read("metrics.jsonl", "nothing_received", None)],
         "unreadable_records": 1},
        ["logs.jsonl", "metrics.jsonl"],
        id="logs-read-metrics-absent",
    ),
    pytest.param(
        {"logs.jsonl": _read(_GOOD_LOGS), "metrics.jsonl": _failed(_STATE.UNOPENABLE)},
        {
            "files_read": 1,
            "records_read": 2,
            "files_not_read": [_not_read("metrics.jsonl", "unopenable", "Is a directory")],
            "unreadable_records": _ONE_BAD_LOG,
        },
        ["logs.jsonl", "metrics.jsonl"],
        id="logs-read-metrics-unopenable",
    ),
    pytest.param(
        {
            "logs.jsonl": _read(_GOOD_LOGS),
            "metrics.jsonl": _failed(_STATE.UNINSPECTABLE, "Permission denied"),
        },
        {
            "files_read": 1,
            "records_read": 2,
            "files_not_read": [_not_read("metrics.jsonl", "uninspectable", "Permission denied")],
            "unreadable_records": _ONE_BAD_LOG,
        },
        ["logs.jsonl", "metrics.jsonl"],
        id="logs-read-metrics-uninspectable",
    ),
    pytest.param(
        {
            "logs.jsonl": _failed(_STATE.UNOPENABLE),
            "metrics.jsonl": _read(_METRICS_WITH_TWO_BAD_LINES),
        },
        {
            "files_read": 1,
            "records_read": 1,
            "files_not_read": [_not_read("logs.jsonl", "unopenable", "Is a directory")],
            "unreadable_records": 2,
        },
        ["logs.jsonl", "metrics.jsonl"],
        id="logs-unopenable-metrics-read",
    ),
    pytest.param(
        {
            "logs.jsonl": _failed(_STATE.UNINSPECTABLE, "Permission denied"),
            "metrics.jsonl": _read(_METRICS_WITH_TWO_BAD_LINES),
        },
        {
            "files_read": 1,
            "records_read": 1,
            "files_not_read": [_not_read("logs.jsonl", "uninspectable", "Permission denied")],
            "unreadable_records": 2,
        },
        ["logs.jsonl", "metrics.jsonl"],
        id="logs-uninspectable-metrics-read",
    ),
    pytest.param(
        {
            "logs.jsonl": _failed(_STATE.UNOPENABLE),
            "metrics.jsonl": _failed(_STATE.UNINSPECTABLE, "Permission denied"),
        },
        {
            "files_read": 0,
            "records_read": 0,
            "files_not_read": [
                _not_read("logs.jsonl", "unopenable", "Is a directory"),
                _not_read("metrics.jsonl", "uninspectable", "Permission denied"),
            ],
            "unreadable_records": 0,
        },
        ["logs.jsonl", "metrics.jsonl"],
        id="both-failed-logs-first",
    ),
    pytest.param(
        {"logs.jsonl": _failed(_STATE.UNOPENABLE), "metrics.jsonl": _ABSENT_FILE},
        {
            "files_read": 0,
            "records_read": 0,
            "files_not_read": [
                _not_read("logs.jsonl", "unopenable", "Is a directory"),
                _not_read("metrics.jsonl", "nothing_received", None),
            ],
            "unreadable_records": 0,
        },
        ["logs.jsonl", "metrics.jsonl"],
        id="logs-failed-metrics-absent",
    ),
]


def _metrics_path_failing(*, read_error=None, close_error=None):
    handle = _FakeHandle(
        ["\n".join(_METRICS_WITH_TWO_BAD_LINES).encode() + b"\n"],
        read_error=read_error,
        close_error=close_error,
    )
    return _FakePath(handle)


_UNREADABLE_LOGS = _FakePath(
    open_error=OSError(21, "Is a directory"), stat_error=None
)


def _two_requests_in_one_line():
    return _log_line(_request("s1"), _request("s1", agent="a2"))


def _coverage_over_directory(directory, **options):
    with _attempt_over(_default_reader(directory), **options) as attempt:
        attempt.original()
        return attempt.coverage()


_PUBLISHED_KEYS = ["files_read", "records_read", "files_not_read", "unreadable_records"]


def _failing_everywhere(error):
    return _FakePath(open_error=error, stat_error=None)


class _PresencePort(_ScratchPort):
    """A scratch port that also answers `is_missing` from a script, and counts the questions."""

    def __init__(self, answers, **outcomes):
        super().__init__(**outcomes)
        self._answers = list(answers)
        self.presence_queries = []

    def is_missing(self, path):
        self.presence_queries.append(path.name)
        return self._answers.pop(0)


