"""Immutable, explicit inputs for a stream-reading attempt, independent of its public facade."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class LogRecord:
    record_attrs: dict[str, Any]
    resource_attrs: dict[str, Any]


class AgentRow:
    session_id: Any
    cost_usd: int | float
    invalid_values: dict[str, int]


class SubagentRow:
    session_id: Any
    agent_type: Any


class CompareTotals:
    input_tokens: int | float
    output_tokens: int | float
    cache_read_tokens: int | float
    cache_creation_tokens: int | float
    cost_usd: int | float
    duration_ms: int | float


class CompareGroup:
    value: str
    run_count: int
    totals: CompareTotals
    mean_per_run: CompareTotals
    mean_cost_per_run: float | None


class CompareResult:
    a: CompareGroup | None
    b: CompareGroup | None


class MetricPoint:
    attrs: dict[str, Any]
    value: int | float


class SessionMetricsCheck:
    session_id: Any
    log_cost_usd: int | float
    metric_cost_usd: int | float | None
    within_tolerance: bool | None


class StreamReport:
    rows: tuple[AgentRow, ...]
    subagent_rows: tuple[SubagentRow, ...]


class LogLines:
    records: tuple[LogRecord, ...]
    skipped: int


class MetricLines:
    points: tuple[MetricPoint, ...]
    skipped: int


class ParsedMetrics:
    lines: MetricLines
    invalid_cost_values_by_session: dict[str, int]


class ReadOutcome:
    state: str
    lines: tuple[str, ...]
    reason: str | None


class ReportResult:
    state: str
    report: StreamReport | None
    reason: str | None


class Files:
    def read_outcome(self, path: Path) -> ReadOutcome:
        raise NotImplementedError

    def fold_outcome(self, path: Path, new_fold: Callable[[], Any]) -> Any:
        raise NotImplementedError

    def temporary_directory(self) -> Any:
        raise NotImplementedError


class Reader:
    files: Files
    directory: Path


class ReadStates:
    READ: str
    NOTHING_RECEIVED: str
    UNOPENABLE: str
    UNINSPECTABLE: str


@dataclass(frozen=True)
class RecordOperations:
    _attr: Callable[[LogRecord, str], Any]
    _by_cost: Callable[..., Any]
    _cost_datapoints: Callable[[dict], list[dict] | None]
    _flatten_attributes: Callable[[Any], dict[str, Any]]
    _invalid_costs_by_session: Callable[..., Any]
    _is_label: Callable[..., Any]
    _label_attrs: Callable[[LogRecord, str | None], dict[str, Any]]
    _number_or_none: Callable[[Any], int | float | None]
    _parse_metric_lines: Callable[[list[str] | None], ParsedMetrics]
    _report_value: Callable[..., Any]
    _run_key: Callable[..., Any]
    _shown_sessions_only: Callable[..., Any]
    api_request_records: Callable[..., Any]
    as_number: Callable[[Any], int | float]
    metrics_check: Callable[..., Any]
    read_log_lines: Callable[[list[str]], LogLines]
    subagent_records: Callable[..., Any]
    EVENT_API_REQUEST: str
    EVENT_SUBAGENT_COMPLETED: str


@dataclass(frozen=True)
class ValueFactories:
    AgentRow: Callable[..., AgentRow]
    CompareGroup: Callable[..., CompareGroup]
    CompareResult: Callable[..., CompareResult]
    CompareTotals: Callable[..., CompareTotals]
    MetricPoint: Callable[..., MetricPoint]
    SessionMetricsCheck: Callable[..., SessionMetricsCheck]
    StreamReport: Callable[..., StreamReport]
    SubagentRow: Callable[..., SubagentRow]
    SUMMED_FIELDS: tuple[str, ...]
    SUBAGENT_FIELDS: tuple[str, ...]
    ReportResult: Callable[..., ReportResult]


@dataclass(frozen=True)
class ReadInputs:
    states: ReadStates
    ReadOutcome: Callable[..., ReadOutcome]
    _failed_read_state: Callable[[Any], str]
    _FAILED_METRICS_STATES: tuple[str, ...]
    LOGS_FILE: str
    METRICS_FILE: str
    is_default_port: Callable[[Files], bool]


@dataclass(frozen=True)
class RowInputs:
    fields: tuple[str, ...]
    attr: Callable[[LogRecord, str], Any]
    as_number: Callable[[Any], int | float]


@dataclass(frozen=True)
class ReaderBindings:
    records: RecordOperations
    values: ValueFactories
    read: ReadInputs
    rows: RowInputs
