"""Shared fixtures for the `stream_usage.py` tests — one row per agent, off the OTLP telemetry stream.

**The captured fixture below is a real payload, not invented.** `CAPTURED_LOGS_LINE` is cut from
`~/.kensaiapp/telemetry/logs.jsonl` on this machine, read 2026-09-11:

- Its `api_request` and `subagent_completed` records are line 398, counted from 1 (`received_at`
  `2026-09-10T16:03:12.507333+00:00`), session `41a62ae0-6d62-47b0-a0b5-3614fe3411d6` — one export
  that happened to carry both kinds for the same agent. The line's other records
  (`user_prompt`, `hook_execution_start`, `hook_execution_complete`, `assistant_response`) are
  dropped; neither carries spend or agent identity, and `assistant_response` and `user_prompt`
  carry redacted prompt/response text this station never keeps.
- Its one `hook_registered` record is spliced in from line 12 (`received_at`
  `2026-09-10T07:30:04.379949+00:00`), session `4d893290-19b6-4f47-b6d0-67bd73f315d3` — chosen
  because line 398 carries no `hook_registered` of its own, and this one carries `kensai.arm` /
  `kensai.run_id` at the record level, real values for the same attributes Task 2 reads. The plan
  asks for one payload line; none holds all three kinds (0 of 2,020 lines, counted 2026-09-11), so
  two real lines are the nearest a real capture can come.
- `user.*` and `organization.id` are stripped off all three records, per the guardrail. Every
  other attribute, and its exact OTLP envelope (`stringValue` / `intValue` / `doubleValue` /
  `boolValue`), is what the receiver actually stored — including `safe_mode`, which arrived as
  the *string* `"false"`, not a bool.

`_attr(key, value)` below is a compaction, not an invention: it picks the OTLP envelope key by
the Python type of `value`, and every value it is called with is the real one the payload
carried — the helper only saves re-typing `{"key": ..., "value": {"stringValue": ...}}` by hand.
"""


from __future__ import annotations


import dataclasses


import errno


import json


import math


import os


import re


from pathlib import Path


import pytest


from e2e.test_stream_coverage import base_output, base_document


from conftest import sealed_paths


from ka_telemetry import stream_usage


def _attr(key: str, value) -> dict:
    if isinstance(value, bool):
        kind = "boolValue"
    elif isinstance(value, int):
        kind = "intValue"
    elif isinstance(value, float):
        kind = "doubleValue"
    else:
        kind = "stringValue"
    return {"key": key, "value": {kind: value}}


_API_REQUEST_RECORD = {
    "timeUnixNano": "1789056188302000000",
    "observedTimeUnixNano": "1789056188302000000",
    "body": {"stringValue": "claude_code.api_request"},
    "attributes": [
        _attr("session.id", "41a62ae0-6d62-47b0-a0b5-3614fe3411d6"),
        _attr("terminal.type", "Apple_Terminal"),
        _attr("event.name", "api_request"),
        _attr("event.timestamp", "2026-09-10T16:03:08.302Z"),
        _attr("event.sequence", 547),
        _attr("prompt.id", "012a824f-5de0-4363-a5a6-07e69167cc54"),
        _attr("model", "claude-opus-5"),
        _attr("input_tokens", 32),
        _attr("output_tokens", 2315),
        _attr("cache_read_tokens", 295809),
        _attr("cache_creation_tokens", 1684),
        _attr("cost_usd", 0.2164645),
        _attr("cost_usd_micros", 216465),
        _attr("duration_ms", 25645),
        _attr("request_id", "req_011Cev3Jqf1hwhuxPxZ7DJUU"),
        _attr("client_request_id", "1b531883-efae-4e87-ba97-6b30b19fdc41"),
        _attr("speed", "normal"),
        _attr("query_source", "agent:custom"),
        _attr("effort", "high"),
        _attr("agent.name", "custom"),
    ],
    "droppedAttributesCount": 0,
}


_SUBAGENT_COMPLETED_RECORD = {
    "timeUnixNano": "1789056188304000000",
    "observedTimeUnixNano": "1789056188304000000",
    "body": {"stringValue": "claude_code.subagent_completed"},
    "attributes": [
        _attr("session.id", "41a62ae0-6d62-47b0-a0b5-3614fe3411d6"),
        _attr("terminal.type", "Apple_Terminal"),
        _attr("event.name", "subagent_completed"),
        _attr("event.timestamp", "2026-09-10T16:03:08.304Z"),
        _attr("event.sequence", 549),
        _attr("prompt.id", "012a824f-5de0-4363-a5a6-07e69167cc54"),
        _attr("agent_type", "custom"),
        _attr("agent.source", "projectSettings"),
        _attr("is_built_in", False),
        _attr("is_async", True),
        _attr("total_tokens", 299840),
        _attr("total_tool_uses", 77),
        _attr("duration_ms", 278394),
        _attr("model", "claude-opus-5[1m]"),
        _attr("final_model", "claude-opus-5[1m]"),
        _attr("model_swapped", False),
    ],
    "droppedAttributesCount": 0,
}


_HOOK_REGISTERED_RECORD = {
    "timeUnixNano": "1789025401255000000",
    "observedTimeUnixNano": "1789025401255000000",
    "body": {"stringValue": "claude_code.hook_registered"},
    "attributes": [
        _attr("kensai.arm", "fg-control-093000"),
        _attr("kensai.run_id", "ab3b5267-3f21-404b-9015-3fa7ddcf74f1"),
        _attr("session.id", "4d893290-19b6-4f47-b6d0-67bd73f315d3"),
        _attr("terminal.type", "Apple_Terminal"),
        _attr("event.name", "hook_registered"),
        _attr("event.timestamp", "2026-09-10T07:30:01.255Z"),
        _attr("event.sequence", 0),
        _attr("hook_event", "PreToolUse"),
        _attr("hook_type", "command"),
        _attr("hook_source", "userSettings"),
        _attr("safe_mode", "false"),  # arrived as a string, not a bool — kept faithfully
    ],
    "droppedAttributesCount": 0,
}


CAPTURED_LOGS_LINE = {
    "signal": "logs",
    "received_at": "2026-09-10T16:03:12.507333+00:00",
    "body": {
        "resourceLogs": [
            {
                "resource": {
                    "attributes": [
                        _attr("host.arch", "arm64"),
                        _attr("os.type", "darwin"),
                        _attr("os.version", "25.6.0"),
                        _attr("service.name", "claude-code"),
                        _attr("service.version", "2.1.267"),
                    ],
                    "droppedAttributesCount": 0,
                },
                "scopeLogs": [
                    {
                        "scope": {
                            "name": "com.anthropic.claude_code.events",
                            "version": "2.1.267",
                        },
                        "logRecords": [
                            _API_REQUEST_RECORD,
                            _SUBAGENT_COMPLETED_RECORD,
                            _HOOK_REGISTERED_RECORD,
                        ],
                    }
                ],
            }
        ]
    },
}


def _record(record_attrs: dict, resource_attrs: dict | None = None) -> stream_usage.LogRecord:
    return stream_usage.LogRecord(record_attrs=record_attrs, resource_attrs=resource_attrs or {})


def _api_request(**overrides) -> stream_usage.LogRecord:
    attrs = {
        "event.name": "api_request",
        "session.id": "sid-1",
        "query_source": "agent:custom",
        "agent.name": "custom",
        "model": "claude-opus-5",
        "input_tokens": 10,
        "output_tokens": 20,
        "cache_read_tokens": 0,
        "cache_creation_tokens": 0,
        "cost_usd": 0.1,
        "duration_ms": 100,
    }
    attrs.update(overrides)
    return _record(attrs)


def _cost_metric(data_points: list[dict]) -> dict:
    return {
        "resourceMetrics": [
            {
                "scopeMetrics": [
                    {
                        "metrics": [
                            {
                                "name": "claude_code.cost.usage",
                                "unit": "USD",
                                "sum": {"aggregationTemporality": 1, "dataPoints": data_points},
                            }
                        ]
                    }
                ]
            }
        ]
    }


def _cost_datapoint(session_id: str, value: float) -> dict:
    return {
        "attributes": [_attr("session.id", session_id), _attr("query_source", "main")],
        "startTimeUnixNano": "1788989273064000000",
        "timeUnixNano": "1788989273225000000",
        "asDouble": value,
    }


def _metrics_line(body: dict) -> str:
    return json.dumps(
        {"signal": "metrics", "received_at": "2026-09-11T00:00:00+00:00", "body": body}
    )


def _skipped_metric_lines(tmp_path: Path, metric_lines: list[str]) -> int:
    """The unreadable-metrics-line count `read_report` carries for `metric_lines` on disk."""
    request = _logs_line([{"event.name": "api_request", "session.id": "s"}])
    _write_stream(tmp_path, [request], metric_lines)
    report = stream_usage.read_report(stream_usage.build_reader(tmp_path))
    assert report is not None
    return report.skipped_metric_lines


_NO_COST_EXPORT = _metrics_line({"resourceMetrics": [{"scopeMetrics": [{"metrics": []}]}]})


def _subagent_completed(**overrides) -> stream_usage.LogRecord:
    attrs = {
        "event.name": "subagent_completed",
        "session.id": "sid-1",
        "agent_type": "custom",
        "duration_ms": 100,
        "total_tool_uses": 5,
        "total_tokens": 999,
    }
    attrs.update(overrides)
    return _record(attrs)


_AS_ROOT = os.geteuid() == 0


_needs_a_non_root_user = pytest.mark.skipif(
    _AS_ROOT, reason="mode 000 does not stop a read at effective uid 0"
)


def _write_stream(
    tmp_path: Path, logs_lines: list[str] | None, metrics_lines: list[str] | None = None
) -> Path:
    if logs_lines is not None:
        (tmp_path / "logs.jsonl").write_text("\n".join(logs_lines) + "\n")
    if metrics_lines is not None:
        (tmp_path / "metrics.jsonl").write_text("\n".join(metrics_lines) + "\n")
    return tmp_path


def _logs_line(record_attr_maps: list[dict], resource_attrs: dict | None = None) -> str:
    return json.dumps(
        {
            "signal": "logs",
            "received_at": "2026-09-11T00:00:00+00:00",
            "body": {
                "resourceLogs": [
                    {
                        "resource": {
                            "attributes": [_attr(k, v) for k, v in (resource_attrs or {}).items()]
                        },
                        "scopeLogs": [
                            {
                                "scope": {},
                                "logRecords": [
                                    {"attributes": [_attr(k, v) for k, v in attrs.items()]}
                                    for attrs in record_attr_maps
                                ],
                            }
                        ],
                    }
                ]
            },
        }
    )


RESERVED_ROW_KEYS = (
    "session_id",
    "workflow_run_id",
    "query_source",
    "agent_name",
    "models",
    "request_count",
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_creation_tokens",
    "cost_usd",
    "duration_ms",
)


INVALID_PREFIXES = (*RESERVED_ROW_KEYS, "", "team.", ".")


AGENTS_NEXT_STEP = "Run `ka-telemetry agents --help` to see what it accepts."


FIGURE_NAMES = (
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_creation_tokens",
    "cost_usd",
    "duration_ms",
)


def _totals_block(table: str) -> str:
    """The totals-check block of an `agents` table: from its first line to the line before the
    next empty one, plus one newline."""
    lines = table.splitlines()
    start = next(
        i
        for i, line in enumerate(lines)
        if line.startswith(
            ("Totals check", "No metrics.jsonl found", "No metrics.jsonl was")
        )
    )
    end = start
    while end < len(lines) and lines[end] != "":
        end += 1
    return "\n".join(lines[start:end]) + "\n"


_COST_MARKING = (
    "Every cost here is an estimate: Claude Code's own, in US dollars as Claude Code reported it, "
    "or a total, mean or difference of those estimates. None is a bill."
)


_NO_METRIC_CAUSES = [
    "the session may have ended before Claude Code exported a cost metric for it",
    "the session may still be running",
    "the receiver (ka-telemetry receive) may not have been running when Claude Code sent the "
    "cost metric",
]


_MISMATCH_CAUSES = [
    "the session may still be running, or may have ended before Claude Code exported all of it, "
    "so one of its two totals may not have caught up with the other",
    "the receiver (ka-telemetry receive) may not have been running for part of the session, so "
    "some of what Claude Code sent may never have arrived",
    "Claude Code's request costs and its cost metric may really disagree",
]


_NO_METRIC_REASON = (
    "possible causes, which ka-telemetry cannot tell apart: the session may have ended before "
    "Claude Code exported a cost metric for it; the session may still be running; the receiver "
    "(ka-telemetry receive) may not have been running when Claude Code sent the cost metric"
)


_MISMATCH_REASON = (
    "possible causes, which ka-telemetry cannot tell apart: the session may still be running, or "
    "may have ended before Claude Code exported all of it, so one of its two totals may not have "
    "caught up with the other; the receiver (ka-telemetry receive) may not have been running for "
    "part of the session, so some of what Claude Code sent may never have arrived; Claude Code's "
    "request costs and its cost metric may really disagree"
)


_CUSTOM_EXPLANATION = (
    "Claude Code reports an agent you defined yourself as custom, and names it only when Claude "
    "Code's detailed tool logging is on. To tell such agents apart, label your runs with "
    "ka-telemetry turn-on --prefix PREFIX --label KEY=VALUE and read this report with --prefix "
    "PREFIX: rows from runs you labelled differently are shown apart."
)


_OLD_REPORT_MEMBERS = [
    "skipped_lines",
    "total_cost_usd",
    "rows",
    "subagent_coverage_note",
    "subagent_rows",
    "metrics_check",
    "cost_estimate_note",
]


_COUNT_MEMBER = "unreadable_metric_lines"


def _stream_report(tmp_path: Path, *, with_metrics: bool = True) -> stream_usage.StreamReport:
    metrics = [_metrics_line(_cost_metric([_cost_datapoint("s1", 0.25)]))] if with_metrics else None
    _write_stream(
        tmp_path,
        [
            _logs_line(
                [
                    {"event.name": "api_request", "session.id": "s1", "kensai.arm": "A",
                     "cost_usd": 0.25},
                    {"event.name": "api_request", "session.id": "s2", "kensai.arm": "B",
                     "cost_usd": 0.5},
                ]
            )
        ],
        metrics,
    )
    return stream_usage.read_report(
        stream_usage.build_reader(tmp_path), comparison=("kensai.arm", "A", "B")
    )


def _renderer_args(report: stream_usage.StreamReport) -> tuple:
    return (
        report.rows,
        report.subagent_rows,
        report.metrics_check,
        report.skipped_lines,
        report.compare,
    )


_NOTHING_RECEIVED_TEXT = (
    "This directory holds no requests received from Claude Code yet.",
    "Check that Claude Code's telemetry is turned on: ka-telemetry turn-on writes the settings "
    "that turn it on.",
    "Check that the receiver is running and writing to {directory}: ka-telemetry receive runs it, "
    "and its --dir option sets the directory it writes to.",
)


def _nothing_received_lines(directory: Path) -> list[str]:
    """CP-325's four lines, written out from `change_text.md`, not read from the product."""
    first, second, third = _NOTHING_RECEIVED_TEXT
    return [
        f"No stream at {directory} \u2014 no logs.jsonl there.",
        first,
        second,
        third.format(directory=directory),
    ]


def _nothing_received_document(directory: Path) -> dict:
    _, statement, first_check, second_check = _nothing_received_lines(directory)
    return {
        "state": "nothing_received",
        "directory": str(directory),
        "message": statement,
        "checks": [first_check, second_check],
    }


def _unopenable_statement(directory: Path, reason: str) -> str:
    return (
        f"There is a logs.jsonl at {directory}, but ka-telemetry could not read it: {reason}. "
        "Run this command again once logs.jsonl can be read."
    )


def _unopenable_document(directory: Path, reason: str) -> dict:
    return {
        "state": "unopenable",
        "directory": str(directory),
        "message": _unopenable_statement(directory, reason),
        "reason": reason,
    }


def _undetermined_logs_statement(directory: Path, reason: str) -> str:
    """CP-354's statement, written out from `change_text.md`, not read from the product."""
    return (
        f"In {directory}, ka-telemetry could not read logs.jsonl: {reason}. "
        "It could not tell whether logs.jsonl is there either. "
        "Run this command again once ka-telemetry can read logs.jsonl or tell that it is not there."
    )


def _undetermined_logs_document(directory: Path, reason: str) -> dict:
    return {
        "state": "uninspectable",
        "directory": str(directory),
        "message": _undetermined_logs_statement(directory, reason),
        "reason": reason,
    }


def _unread_entry(file_name: str, state: str, reason: str | None) -> dict:
    return {"file": file_name, "state": state, "reason": reason}


def _coverage_of_unread_logs_with_absent_metrics(state: str, reason: str) -> dict:
    """The `coverage` member of a directory whose `logs.jsonl` cannot be read and whose
    `metrics.jsonl` is not there (CP-965), written out from `change_spec.md`."""
    return {
        "files_read": 0,
        "files_not_read": [
            _unread_entry("logs.jsonl", state, reason),
            _unread_entry("metrics.jsonl", "nothing_received", None),
        ],
        "unreadable_records": 0,
    }


def _coverage_line_of_unread_logs_with_absent_metrics(reason: str) -> str:
    """The coverage line for that state, as `change_text.md` gives it."""
    return (
        f"Coverage: 0 of 2 files read. Not read: logs.jsonl ({reason}). "
        "No metrics.jsonl was found. Unreadable lines: 0."
    )


def _coverage_of_two_unreadable_files(
    logs_state: str, metrics_state: str, reason: str = "Permission denied"
) -> dict:
    return {
        "files_read": 0,
        "files_not_read": [
            _unread_entry("logs.jsonl", logs_state, reason),
            _unread_entry("metrics.jsonl", metrics_state, reason),
        ],
        "unreadable_records": 0,
    }


def _coverage_line_of_two_unreadable_files(reason: str = "Permission denied") -> str:
    return (
        f"Coverage: 0 of 2 files read. Not read: logs.jsonl ({reason}) and "
        f"metrics.jsonl ({reason}). Unreadable lines: 0."
    )


def _coverage_line_of_unreadable_metrics(reason: str, count: int = 1) -> str:
    """The coverage line where `logs.jsonl` is read and `metrics.jsonl` is not."""
    return (
        f"Coverage: 1 of 2 files read. Not read: metrics.jsonl ({reason}). "
        f"Unreadable lines in logs.jsonl: {count}."
    )


def _with_coverage(document: dict, coverage: dict) -> dict:
    """`document` with the `coverage` member after every other member."""
    return {**document, "coverage": coverage}


def _nothing_received_directories(tmp_path: Path) -> dict[str, Path]:
    """Every way looking at `<dir>/logs.jsonl` finds nothing there (CP-325)."""
    (tmp_path / "a-file").write_text("")
    dangling = tmp_path / "dangling"
    dangling.mkdir()
    (dangling / "logs.jsonl").symlink_to(tmp_path / "no-such-target")
    empty = tmp_path / "empty"
    empty.mkdir()
    return {
        "empty-directory": empty,
        "absent-directory": tmp_path / "absent",
        "path-through-a-file": tmp_path / "a-file" / "child",
        "dangling-symlink": dangling,
    }


@pytest.fixture
def mode_000_logs(tmp_path: Path):
    """A directory holding a `logs.jsonl` this user may not read; restored on exit."""
    directory = tmp_path / "refused"
    directory.mkdir()
    logs = directory / "logs.jsonl"
    logs.write_text("secret\n")
    logs.chmod(0)
    yield directory
    logs.chmod(0o600)


@pytest.fixture
def directory_named_logs(tmp_path: Path) -> Path:
    directory = tmp_path / "named"
    (directory / "logs.jsonl").mkdir(parents=True)
    return directory


@pytest.fixture
def mode_000_directory(tmp_path: Path, seal) -> Path:
    """A directory holding a `logs.jsonl`, which the user may not look into."""
    directory = tmp_path / "sealed"
    directory.mkdir()
    (directory / "logs.jsonl").write_text("secret\n")
    return seal(directory)


@pytest.fixture
def logs_link_into_mode_000_directory(tmp_path: Path, seal) -> Path:
    """A readable directory whose `logs.jsonl` is a link into a directory the user may not look
    into: the directory opens, and the link cannot be followed."""
    inner = tmp_path / "inner"
    inner.mkdir()
    (inner / "logs.jsonl").write_text("secret\n")
    seal(inner)
    stream = tmp_path / "stream"
    stream.mkdir()
    (stream / "logs.jsonl").symlink_to(inner / "logs.jsonl")
    return stream


_ENTRIES = pytest.mark.parametrize("entry", ["main", "check_main"])


_NOTHING_VARIANTS = pytest.mark.parametrize(
    "variant", ["empty-directory", "absent-directory", "path-through-a-file", "dangling-symlink"]
)


_VALID_AGENTS_OPTIONS = [
    [],
    ["--prefix", "kensai"],
    ["--where", "session.id=x"],
    ["--compare", "kensai.arm", "a", "b"],
    ["--prefix", "kensai", "--where", "session.id=x", "--compare", "kensai.arm", "a", "b"],
]


_STORED_SET = Path(__file__).resolve().parent / "stream_parity"


_CHECK_HEADING = "Totals check (claude_code.cost.usage vs summed cost_usd):"


_CHECK_LOGS_COUNT = (
    "Unreadable lines in logs.jsonl, skipped and left out of the totals check: {count}."
)


_CHECK_METRICS_COUNT = (
    "Unreadable lines in metrics.jsonl, skipped and left out of the totals check: {count}."
)


def _stored_set_copy(
    directory: Path, *, drop_logs_line: int | None = None, extra_metrics=()
) -> Path:
    """A copy of the stored data set, optionally without one `logs.jsonl` line (counted from 1)
    and with unreadable lines appended to `metrics.jsonl`."""
    directory.mkdir(parents=True)
    logs = (_STORED_SET / "logs.jsonl").read_text().splitlines(keepends=True)
    if drop_logs_line is not None:
        del logs[drop_logs_line - 1]
    (directory / "logs.jsonl").write_text("".join(logs))
    metrics = (_STORED_SET / "metrics.jsonl").read_text()
    appended = "".join(f"{line}\n" for line in extra_metrics)
    (directory / "metrics.jsonl").write_text(metrics + appended)
    return directory


NUL = "\x00"


WHITESPACE = (
    " \t\n\x0b\x0c\r\x1c\x1d\x1e\x1f\x85\xa0 "
    "           "
    "    　"
)


PUNCTUATION = '",;\\=%'


def _delivered(typed: str) -> str:
    """`typed` as Claude Code delivers it, written for this test and not shared with the code."""
    return "".join(
        f"{NUL}{ord(c):04X}" if c in WHITESPACE or c in PUNCTUATION else c for c in typed
    )


def _noted(
    value, *, session: str = "s-1", on: str = "resource", **record
) -> stream_usage.LogRecord:
    """One `api_request` carrying `team.note=value` on its resource (default) or on its record."""
    attrs = {"event.name": "api_request", "session.id": session, "cost_usd": 0.25, **record}
    resource: dict = {}
    (resource if on == "resource" else attrs)["team.note"] = value
    return _record(attrs, resource)


def _shown(value, *, on: str = "resource"):
    rows = stream_usage.agent_rows((_noted(value, on=on),), prefix="team")
    return rows[0].labels["team.note"]


def _report(records, *, as_json: bool = False):
    rows = stream_usage.agent_rows(records, prefix="team")
    show = stream_usage.render_json if as_json else stream_usage.render
    return show(rows, (), None, 0, None, prefix="team")


def _g_records() -> tuple[stream_usage.LogRecord, ...]:
    """Fixture G of the spec: three requests, one per session, each costing 0.25."""
    return (
        _noted("two" + NUL + "0020words", session="s-encoded"),
        _noted("plain", session="s-plain"),
        _noted(
            "a" + NUL + "002Cb" + NUL + "003Bc" + NUL + "0022d" + NUL + "003De",
            session="s-punct",
        ),
    )


def _sessions(rows) -> list[str]:
    return sorted(row.session_id for row in rows)


NOTHING_READ_LINE = "No subagent_completed records read."


def _completed(session: str | None, agent_type: str, **extra) -> dict:
    attrs: dict = {"event.name": "subagent_completed", "agent_type": agent_type, **extra}
    if session is not None:
        attrs["session.id"] = session
    return attrs


def _g_stream(tmp_path: Path, *, metrics: bool = False) -> Path:
    """Fixture G written to `tmp_path`: three requests in three sessions, each with the delivered
    label `team.note` on its resource, and two completed agents — `s-encoded` and `s-plain`."""
    notes = {
        "s-encoded": "two" + NUL + "0020words",
        "s-plain": "plain",
        "s-punct": "a" + NUL + "002Cb" + NUL + "003Bc" + NUL + "0022d" + NUL + "003De",
    }
    lines = [
        _logs_line(
            [{"event.name": "api_request", "session.id": session, "cost_usd": 0.25}],
            {"team.note": note},
        )
        for session, note in notes.items()
    ]
    lines.append(
        _logs_line([_completed("s-encoded", "general-purpose"), _completed("s-plain", "Explore")])
    )
    metric_lines = None
    if metrics:
        points = [_cost_datapoint(session, 0.25) for session in notes]
        metric_lines = [_metrics_line(_cost_metric(points))]
    return _write_stream(tmp_path, lines, metric_lines)


def _agents_out(tmp_path: Path, capsys, *arguments: str) -> str:
    assert stream_usage.main(["--dir", str(tmp_path), *arguments]) == 0
    return capsys.readouterr().out


def _completed_section(text: str) -> list[str]:
    """The lines under the coverage note, up to the blank line that ends the section."""
    lines = text.splitlines()
    start = lines.index(stream_usage.SUBAGENT_COVERAGE_NOTE) + 1
    end = lines.index("", start)
    return lines[start:end]


def _completed_sessions(text: str) -> list[str]:
    return sorted(
        line.split()[0].removeprefix("session=")
        for line in _completed_section(text)
        if line.startswith("  session=")
    )


def _metrics_unopenable_statement(directory: Path, reason: str) -> str:
    """CP-351's statement, written out from `change_text.md`, not read from the product."""
    return (
        f"There is a metrics.jsonl at {directory}, but ka-telemetry could not read it: {reason}. "
        "No session was checked in the totals check. "
        "Run this command again once metrics.jsonl can be read."
    )


def _metrics_undetermined_statement(directory: Path, reason: str) -> str:
    """CP-352's statement, written out from `change_text.md`."""
    return (
        f"In {directory}, ka-telemetry could not read metrics.jsonl: {reason}. "
        "It could not tell whether metrics.jsonl is there either. "
        "No session was checked in the totals check. Run this command again once "
        "ka-telemetry can read metrics.jsonl or tell that it is not there."
    )


def _metrics_absent_line(directory: Path) -> str:
    """CP-358's absence line, written out from `change_text.md`."""
    return (
        f"No metrics.jsonl was found in {directory}, "
        "so no session has a cost metric to check against."
    )


_SESSION_WITH_NO_METRIC = "7931ae7c-d999-4286-b091-261680002258"


_SKIPPED_TEXT = "No metrics.jsonl found — totals check skipped."


_METRICS_STATES = ("read", "absent", "unopenable", "uninspectable")


def _stored_set_without_metrics(directory: Path) -> Path:
    _stored_set_copy(directory)
    (directory / "metrics.jsonl").unlink()
    return directory


def _stored_set_with_metrics_as(directory: Path, state: str, seal) -> Path:
    """The stored set with `metrics.jsonl` in one of CP-353's four states."""
    if state == "read":
        return _stored_set_copy(directory, extra_metrics=["not json {"])
    _stored_set_without_metrics(directory)
    metrics = directory / "metrics.jsonl"
    if state == "unopenable":
        metrics.write_text("secret\n")
        seal(metrics)
    elif state == "uninspectable":
        inner = directory.parent / f"{directory.name}-inner"
        inner.mkdir()
        (inner / "metrics.jsonl").write_text("secret\n")
        seal(inner)
        metrics.symlink_to(inner / "metrics.jsonl")
    return directory


@pytest.fixture
def metrics_is_a_directory(tmp_path: Path) -> Path:
    directory = _stored_set_without_metrics(tmp_path / "dir-metrics")
    (directory / "metrics.jsonl").mkdir()
    return directory


@pytest.fixture
def metrics_mode_000(tmp_path: Path, seal) -> Path:
    return _stored_set_with_metrics_as(tmp_path / "refused-metrics", "unopenable", seal)


@pytest.fixture
def metrics_link_into_mode_000_directory(tmp_path: Path, seal) -> Path:
    return _stored_set_with_metrics_as(tmp_path / "linked-metrics", "uninspectable", seal)


def _text_of(run, directory: Path, capsys, *options: str) -> str:
    assert run(["--dir", str(directory), *options]) == 0
    captured = capsys.readouterr()
    assert captured.err == "" and "Traceback" not in captured.out
    return captured.out


def _json_of(run, directory: Path, capsys, *options: str) -> dict:
    return json.loads(_text_of(run, directory, capsys, "--json", *options))


def _session_lines(text: str) -> list[str]:
    """The totals check's session lines: the ones that say what the metric did."""
    return [line for line in text.splitlines() if "no metric export" in line]


_AGENTS_HELP_AT_EAF839C = """\
usage: ka-telemetry agents [-h] [--dir DIR] [--prefix PREFIX]
                           [--where KEY=VALUE] [--compare ATTR A B] [--json]

Reports the tokens, cost and duration of each agent, read from the files the
receiver writes. Each row is one session, workflow run, query source and
agent, highest cost first, with its requests, its models, its cost and the
four token classes (input, output, cache_read, cache_creation), which are
never added together. Every cost in it comes from the cost_usd Claude Code
reported with each request. Under the rows come the Agent-tool agents Claude
Code reported as completed, then the totals check that ka-telemetry check
prints, for the sessions the rows show.

options:
  -h, --help          show this help message and exit
  --dir DIR           the directory the receiver writes to, holding logs.jsonl
                      and metrics.jsonl (default: ~/.ka-telemetry)
  --prefix PREFIX     read every attribute whose key starts with PREFIX and a
                      dot, such as PREFIX.run_id, as one of your labels: rows
                      that differ in a label are shown apart, each row lists
                      its labels, and --compare counts a run as one
                      PREFIX.run_id value, or as one session where a request
                      has none. Without this flag, no attribute is a label.
  --where KEY=VALUE   keep only the requests whose attribute KEY equals VALUE,
                      looked up on the request first and its resource second;
                      repeat the flag to require every pair
  --compare ATTR A B  compare the requests whose attribute ATTR is A with
                      those whose ATTR is B: runs, totals and mean per run for
                      each, then B minus A and B divided by A of the mean cost
                      per run. A request without ATTR counts as having the
                      value None.
  --json              print the report as JSON instead of a table
"""


_CHECK_USAGE_AT_EAF839C = "usage: ka-telemetry check [-h] [--dir DIR] [--json]\n"


_CHECK_OPTIONS_AT_EAF839C = """\
options:
  -h, --help  show this help message and exit
  --dir DIR   the directory the receiver writes to, holding logs.jsonl and
              metrics.jsonl (default: ~/.ka-telemetry)
  --json      print the check as JSON instead of a table
"""


def _help_text(entry, monkeypatch, capsys):
    monkeypatch.setenv("COLUMNS", "80")
    with pytest.raises(SystemExit) as helped:
        getattr(stream_usage, entry)(["--help"])
    assert helped.value.code == 0
    return capsys.readouterr().out


SUMMED_FIELDS = (
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_creation_tokens",
    "cost_usd",
    "duration_ms",
)


NOT_A_NUMBER_VALUES = pytest.param("abc", id="string"), pytest.param(True, id="true"), pytest.param(
    False, id="false"
)


def _raw_logs_line(attribute_lists: list[list[dict]]) -> str:
    """One `logs.jsonl` line whose records carry exactly the attribute lists given, envelopes and
    all — so a value arrives in whatever shape the test names, through the real decoder."""
    return json.dumps(
        {
            "signal": "logs",
            "received_at": "2026-10-23T00:00:00+00:00",
            "body": {
                "resourceLogs": [
                    {
                        "resource": {"attributes": []},
                        "scopeLogs": [
                            {
                                "scope": {},
                                "logRecords": [{"attributes": attrs} for attrs in attribute_lists],
                            }
                        ],
                    }
                ]
            },
        }
    )


def _request_attributes(**envelopes) -> list[dict]:
    """The attributes of one `api_request` whose summed fields carry the envelopes given
    (`field=<OTLP value object>`); a field left out is absent, not zero."""
    attributes = [
        _attr("event.name", "api_request"),
        _attr("session.id", "sid-1"),
        _attr("query_source", "sdk"),
    ]
    attributes.extend({"key": key, "value": value} for key, value in envelopes.items())
    return attributes


_NO_COUNT_TEXT_AT_6DE1734 = (
    "2 agent row(s), 0 unreadable line(s) skipped.\n"
    "  session=s1 workflow_run_id=None query_source=sdk agent=a  requests=2  models=m  "
    "cost_usd=0.500000\n"
    "    input=10 output=20 cache_read=30 cache_creation=40 duration_ms=60\n"
    "  session=s2 workflow_run_id=None query_source=sdk agent=b  requests=1  models=m  "
    "cost_usd=0.250000\n"
    "    input=1 output=2 cache_read=3 cache_creation=4 duration_ms=6\n"
    "    team: team.x=1\n"
    "Total cost_usd: 0.750000\n"
    "Every cost here is an estimate: Claude Code's own, in US dollars as Claude Code reported it, "
    "or a total, mean or difference of those estimates. None is a bill.\n"
    "\n"
    "subagent_completed counts Agent-tool agents only — a Workflow step's own requests "
    '(query_source "agent:builtin:workflow-subagent") emit no subagent_completed record, so this '
    "count does not cover them.\n"
    "No subagent_completed records read.\n"
    "\n"
    "Totals check (claude_code.cost.usage vs summed cost_usd):\n"
    "  No sessions to check.\n"
)


_NO_COUNT_JSON_AT_6DE1734 = (
    '{\n  "skipped_lines": 0,\n  "total_cost_usd": 0.75,\n  "rows": [\n    {\n'
    '      "session_id": "s1",\n      "workflow_run_id": null,\n      "query_source": "sdk",\n'
    '      "agent_name": "a",\n      "team": {},\n      "models": [\n        "m"\n      ],\n'
    '      "request_count": 2,\n      "input_tokens": 10,\n      "output_tokens": 20,\n'
    '      "cache_read_tokens": 30,\n      "cache_creation_tokens": 40,\n'
    '      "cost_usd": 0.5,\n      "duration_ms": 60\n    },\n    {\n'
    '      "session_id": "s2",\n      "workflow_run_id": null,\n      "query_source": "sdk",\n'
    '      "agent_name": "b",\n      "team": {\n        "team.x": "1"\n      },\n'
    '      "models": [\n        "m"\n      ],\n      "request_count": 1,\n'
    '      "input_tokens": 1,\n      "output_tokens": 2,\n      "cache_read_tokens": 3,\n'
    '      "cache_creation_tokens": 4,\n      "cost_usd": 0.25,\n      "duration_ms": 6\n'
    "    }\n  ],\n"
    '  "subagent_coverage_note": "subagent_completed counts Agent-tool agents only \\u2014 a '
    "Workflow step's own requests (query_source \\\"agent:builtin:workflow-subagent\\\") emit no "
    'subagent_completed record, so this count does not cover them.",\n'
    '  "subagent_rows": [],\n  "metrics_check": [],\n'
    '  "cost_estimate_note": "Every cost here is an estimate: Claude Code\'s own, in US dollars '
    'as Claude Code reported it, or a total, mean or difference of those estimates. None is a '
    'bill."\n}'
)


def _counted_row(counts: dict[str, int] | None = None, **overrides) -> stream_usage.AgentRow:
    fields = dict(
        session_id="s1",
        workflow_run_id=None,
        query_source="sdk",
        agent_name="a",
        labels={},
        models=("m",),
        request_count=2,
        input_tokens=10,
        output_tokens=20,
        cache_read_tokens=30,
        cache_creation_tokens=40,
        cost_usd=0.5,
        duration_ms=60,
    )
    fields.update(overrides)
    if counts is not None:
        fields["invalid_values"] = counts
    return stream_usage.AgentRow(**fields)


def _rendered(rows, *, prefix=None) -> str:
    return stream_usage.render(rows, (), (), 0, None, prefix=prefix)


def _rendered_json(rows, *, prefix=None) -> dict:
    return json.loads(stream_usage.render_json(rows, (), (), 0, None, prefix=prefix))


_UNSET = object()


def _enveloped_attribute(key: str, value) -> dict:
    """One OTLP attribute carrying `value` as the envelope given, whole; `_UNSET` leaves out the
    `value` member altogether."""
    attribute = {"key": key}
    if value is not _UNSET:
        attribute["value"] = value
    return attribute


def _raw_request(
    session_id: str | None,
    cost=_UNSET,
    *,
    event: str = "api_request",
    query_source: str = "sdk",
    agent: str | None = None,
) -> dict:
    """An `api_request` log record whose `cost_usd` arrives as the envelope `cost` (`_UNSET`: no
    `cost_usd` attribute at all)."""
    attributes = [
        _attr("event.name", event),
        _attr("query_source", query_source),
    ]
    if session_id is not None:
        attributes.append(_attr("session.id", session_id))
    if agent is not None:
        attributes.append(_attr("agent.name", agent))
    if cost is not _UNSET:
        attributes.append(_enveloped_attribute("cost_usd", cost))
    return {"attributes": attributes}


def _raw_logs_export_line(
    records: list[dict], resource_attributes: list[dict] | None = None
) -> str:
    return json.dumps(
        {
            "signal": "logs",
            "received_at": "2026-09-11T00:00:00+00:00",
            "body": {
                "resourceLogs": [
                    {
                        "resource": {"attributes": resource_attributes or []},
                        "scopeLogs": [{"logRecords": records}],
                    }
                ]
            },
        }
    )


def _raw_point(session_id: str | None, **members) -> dict:
    """A cost datapoint whose `asDouble` / `asInt` members are exactly `members` (a member left
    out of the call is absent from the point)."""
    attributes = [_attr("query_source", "main")]
    if session_id is not None:
        attributes.append(_attr("session.id", session_id))
    return {
        "attributes": attributes,
        "startTimeUnixNano": "1788989273064000000",
        "timeUnixNano": "1788989273225000000",
        **members,
    }


def _counted_report(
    tmp_path: Path,
    records: list[dict],
    points: list[dict] | list[list[dict]] | None,
    **report_arguments,
) -> stream_usage.StreamReport:
    """The report over real files: one logs export holding `records`, and one metrics export per
    list of points (a flat list is one export); `None` leaves `metrics.jsonl` out."""
    exports = None
    if points is not None:
        groups = points if points and isinstance(points[0], list) else [points]
        exports = [_metrics_line(_cost_metric(group)) for group in groups]
    _write_stream(tmp_path, [_raw_logs_export_line(records)], exports)
    return stream_usage.read_report(stream_usage.build_reader(tmp_path), **report_arguments)


def _counts(report: stream_usage.StreamReport) -> dict[str, tuple[int, int]]:
    """Per shown session: (request-cost count, metric-point count)."""
    return {
        check.session_id: (check.invalid_log_cost_count, check.invalid_metric_cost_count)
        for check in report.metrics_check
    }


_VALID_COST = {"doubleValue": 0.4}


COMPLETED_FIELDS = ("duration_ms", "total_tool_uses")


COUNT_PROPERTIES = {
    "duration_ms": "invalid_duration_ms_count",
    "total_tool_uses": "invalid_total_tool_uses_count",
}


def _completed_attributes(**envelopes) -> list[dict]:
    """A `subagent_completed` record's attribute list, each value in the envelope the test names."""
    attributes = [
        _attr("event.name", "subagent_completed"),
        _attr("session.id", "s1"),
        _attr("agent_type", "Explore"),
    ]
    attributes += [{"key": key, "value": envelope} for key, envelope in envelopes.items()]
    return attributes


def _rows_read(*attribute_lists: list[dict]) -> tuple[stream_usage.SubagentRow, ...]:
    read = stream_usage.read_log_lines([_raw_logs_line(list(attribute_lists))])
    assert read.skipped == 0
    return stream_usage.subagent_rows(read.records)


def _row_counts(row: stream_usage.SubagentRow) -> tuple[int, int]:
    return row.invalid_duration_ms_count, row.invalid_total_tool_uses_count


def _attr_request_only(session: str, *, query_source: str) -> list[dict]:
    """An `api_request` record's attribute list: its session and a `query_source`, which no
    `subagent_completed` record carries."""
    return [
        _attr("event.name", "api_request"),
        _attr("session.id", session),
        _attr("query_source", query_source),
    ]


COMPARE_ARM = "kensai.arm"


def _arm_request(arm: str, session: str = "sid-1", **overrides) -> stream_usage.LogRecord:
    return _api_request(**{COMPARE_ARM: arm, "session.id": session}, **overrides)


def _arm_attributes(arm: str, **envelopes) -> list[dict]:
    """The attributes of one `api_request` of side `arm` whose summed fields carry the envelopes
    given."""
    return [*_request_attributes(**envelopes), _attr(COMPARE_ARM, arm)]


def _built_side(label: str, **counts) -> stream_usage.CompareGroup:
    """A side built in code: one run, a cost of 0.5 and `counts` as its `invalid_values`."""
    totals = stream_usage.CompareTotals(input_tokens=3, cost_usd=0.5)
    return stream_usage.CompareGroup(
        value=label,
        run_count=1,
        totals=totals,
        mean_per_run=totals,
        mean_cost_per_run=0.5,
        **({"invalid_values": counts} if counts else {}),
    )


_ABSENT = object()


_ARRAY_PLACES = (
    "resourceLogs",
    "scopeLogs",
    "resource.attributes",
    "logRecords",
    "record.attributes",
)


_OBJECT_PLACES = ("resource",)


_ALL_PLACES = _ARRAY_PLACES + _OBJECT_PLACES


_NOT_AN_ARRAY = (0, 1, -3, 2.5, "text", "", True, False, {}, {"key": 1})


_NOT_AN_OBJECT = (0, 1, -3, 2.5, "text", "", True, False, [], [1])


_MEASURED_LINE = '{"signal": "logs", "body": {"resourceLogs": 5}}'


def _usable_record(session: str = "s1", event: str = "api_request") -> dict:
    return {
        "attributes": [
            _attr("event.name", event),
            _attr("session.id", session),
            _attr("cost_usd", 0.5),
        ]
    }


def _shaped_export(places: dict | None = None) -> dict:
    """One export holding one usable record, with each place named in `places` set to the value
    given (`_ABSENT` leaves the place out). The body is never empty."""
    record = _usable_record()
    scope = {"logRecords": [record]}
    resource = {"attributes": [_attr("service.name", "svc")]}
    entry = {"resource": resource, "scopeLogs": [scope]}
    body = {"resourceLogs": [entry], "note": 1}
    holders = {
        "resourceLogs": (body, "resourceLogs"),
        "resource": (entry, "resource"),
        "scopeLogs": (entry, "scopeLogs"),
        "resource.attributes": (resource, "attributes"),
        "logRecords": (scope, "logRecords"),
        "record.attributes": (record, "attributes"),
    }
    for place, value in (places or {}).items():
        holder, key = holders[place]
        if value is _ABSENT:
            holder.pop(key, None)
        else:
            holder[key] = value
    return body


def _shaped_line(places: dict | None = None) -> str:
    return json.dumps({"signal": "logs", "body": _shaped_export(places)})


def _body_line(body: dict) -> str:
    return json.dumps({"signal": "logs", "body": body})


_WRONG_KIND_CASES = [(place, value) for place in _ARRAY_PLACES for value in _NOT_AN_ARRAY] + [
    (place, value) for place in _OBJECT_PLACES for value in _NOT_AN_OBJECT
]


def _records_expected_with(place: str, value) -> int:
    """How many records the one-record export gives once `place` holds the named kind, `null` or
    nothing: the three walked containers hold the record, so emptying them loses it."""
    emptied = value is _ABSENT or value is None or value in ([], {})
    return 0 if place in ("resourceLogs", "scopeLogs", "logRecords") and emptied else 1


_ACCEPTED_CASES = [
    (place, value)
    for place in _ARRAY_PLACES
    for value in ([], None, _ABSENT)
] + [(place, value) for place in _OBJECT_PLACES for value in ({}, None, _ABSENT)]


def _line_of(*resources: dict) -> str:
    return _body_line({"resourceLogs": list(resources), "note": 1})


def _resource_of(*scopes: dict, resource: object = None) -> dict:
    entry = {"scopeLogs": list(scopes)}
    if resource is not None:
        entry["resource"] = resource
    return entry


_USABLE_REQUEST = _usable_record("s1")


_USABLE_SUBAGENT = _usable_record("s1", "subagent_completed")


def _records_of(*lines: str) -> tuple[stream_usage.LogRecord, ...]:
    return stream_usage.read_log_lines(list(lines)).records


_GOOD_A = _shaped_line()


_GOOD_B = _body_line(
    {
        "resourceLogs": [
            {
                "resource": {"attributes": [_attr("service.name", "other")]},
                "scopeLogs": [
                    {
                        "logRecords": [
                            _usable_record("s2"),
                            _usable_record("s2", "subagent_completed"),
                        ]
                    }
                ],
            }
        ]
    }
)


_BAD_LINE = _shaped_line({"scopeLogs": {"not": "a list"}})


_BAD_OTHER = _MEASURED_LINE


def _good_entry(place: str) -> list:
    export = _shaped_export()
    entry = export["resourceLogs"][0]
    return [
        {
            "resourceLogs": entry,
            "scopeLogs": entry["scopeLogs"][0],
            "logRecords": entry["scopeLogs"][0]["logRecords"][0],
        }[place]
    ]


_ODD_ATTRIBUTE_ENTRIES = [
    5,
    None,
    "text",
    [],
    {"value": {"stringValue": "keyless"}},
    {"key": None},
    {"key": None, "value": {"stringValue": "x"}},
]


_BAD_KEYS = ([], ["k"], {}, {"a": 1})


_LOG_ATTRIBUTE_PLACES = ("record.attributes", "resource.attributes")


def _bad_attr(bad_key) -> dict:
    return {"key": bad_key, "value": {"stringValue": "x"}}


_STRAY_ENTRIES = (5, None)


_CONTAINER_PLACES = ("resourceLogs", "scopeLogs", "logRecords")


_METRIC_ITERATED_PLACES = ("resourceMetrics", "scopeMetrics", "metrics", "dataPoints", "attributes")


_METRIC_PLACES = (*_METRIC_ITERATED_PLACES[:3], "sum", *_METRIC_ITERATED_PLACES[3:])


_JSON_KINDS = (5, 1.5, True, False, 0, "", "x", [], [1], {}, {"a": 1}, None)


_EMPTY_AT_AN_ARRAY_PLACE = ([], None)


_EMPTY_AT_SUM = ({}, {"a": 1}, None)


_COUNTED_AT_ATTRIBUTES = (5, 1.5, True, [1])


def _same_kind(value, listed) -> bool:
    """Whether `value` is one of `listed`, `True` and `1` told apart."""
    return any(type(value) is type(item) and value == item for item in listed)


def _is_counted(place: str, value) -> bool:
    if place == "attributes":
        return _same_kind(value, _COUNTED_AT_ATTRIBUTES)
    return not _same_kind(value, _EMPTY_AT_SUM if place == "sum" else _EMPTY_AT_AN_ARRAY_PLACE)


def _cost_export(places: dict | None = None, *, session: str = "sid-1", value: float = 1.0) -> dict:
    """One export holding one cost metric with one datapoint, each place named in `places` set to
    the value given."""
    point = _cost_datapoint(session, value)
    summed = {"aggregationTemporality": 1, "dataPoints": [point]}
    metric = {"name": "claude_code.cost.usage", "unit": "USD", "sum": summed}
    scope = {"metrics": [metric]}
    resource = {"scopeMetrics": [scope]}
    body = {"resourceMetrics": [resource]}
    holders = {
        "resourceMetrics": (body, "resourceMetrics"),
        "scopeMetrics": (resource, "scopeMetrics"),
        "metrics": (scope, "metrics"),
        "sum": (metric, "sum"),
        "dataPoints": (summed, "dataPoints"),
        "attributes": (point, "attributes"),
    }
    for place, replacement in (places or {}).items():
        holder, key = holders[place]
        holder[key] = replacement
    return body


def _parsed(*bodies: dict):
    return stream_usage._parse_metric_lines([_metrics_line(body) for body in bodies])


def _cost_metric_of(*points: dict) -> dict:
    return {"name": "claude_code.cost.usage", "sum": {"dataPoints": list(points)}}


def _export_of(*resources: list[dict]) -> dict:
    """An export with one resource per list of metrics given."""
    return {"resourceMetrics": [{"scopeMetrics": [{"metrics": metrics}]} for metrics in resources]}


_ARRAY_PLACES_WITH_ENTRIES = ("resourceMetrics", "scopeMetrics", "metrics", "dataPoints")


_COMPARE_LABELS = dict(
    zip(
        SUMMED_FIELDS,
        ("input", "output", "cache_read", "cache_creation", "cost_usd", "duration_ms"),
    )
)


_SIDE_TOTALS = dict(zip(SUMMED_FIELDS, (30, 20, 10, 5, 1.5, 400)))


def _figure_side(label, *, unavailable=(), counts=None):
    """A side of two runs, built in code, whose figures in `unavailable` are `None`."""
    totals = {name: None if name in unavailable else v for name, v in _SIDE_TOTALS.items()}
    means = {name: None if v is None else v / 2 for name, v in totals.items()}
    return stream_usage.CompareGroup(
        value=label,
        run_count=2,
        totals=stream_usage.CompareTotals(**totals),
        mean_per_run=stream_usage.CompareTotals(**means),
        mean_cost_per_run=means["cost_usd"],
        **({"invalid_values": counts} if counts else {}),
    )


def _figure_result(a=None, b=None, *, diff=0.25, ratio=2.0):
    return stream_usage.CompareResult("arm", "x", "y", a, b, diff, ratio)


def _compare_text(result, *, omit=True):
    text = stream_usage.render((), (), None, 0, result, omit_unaddable_totals=omit)
    return text.split("--compare arm x y:\n")[1].splitlines()


def _compare_json(result, *, omit=True):
    document = stream_usage.render_json((), (), None, 0, result, omit_unaddable_totals=omit)
    return json.loads(document)["compare"]


_TOTAL_NOTICE = (
    "The total cost_usd of the rows is left out of this report: "
    "ka-telemetry could not add up their cost_usd values."
)


_BIG_COST = 1e308


def _side_notice(side, figures, other="y", *, cost=False):
    """The change text's sentence for a side: with `cost` the one that adds the two lines."""
    if cost:
        return (
            f"The {figures} figures of --compare side {side} are left out of this report, and so "
            f"are the {other} - {side} and {other} / {side} lines: ka-telemetry could not add up "
            f"the side's {figures} values."
        )
    return (
        f"The {figures} figures of --compare side {side} are left out of this report: "
        f"ka-telemetry could not add up the side's {figures} values."
    )


def _cost_rows(*costs):
    return tuple(_counted_row(session_id=f"s{n}", cost_usd=cost) for n, cost in enumerate(costs))


def _omitting_text(rows, result=None, **options):
    return stream_usage.render(rows, (), (), 0, result, omit_unaddable_totals=True, **options)


def _omitting_json(rows, result=None, **options):
    document = stream_usage.render_json(
        rows, (), (), 0, result, omit_unaddable_totals=True, **options
    )
    return json.loads(document)


def _total_line(text):
    return [line for line in text.splitlines() if line.startswith("Total cost_usd:")]


def _sides(a, b, a_value="x", b_value="y"):
    return stream_usage.CompareResult("arm", a_value, b_value, a, b, None, None)


