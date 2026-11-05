"""stream_usage — what each agent spent, read off the telemetry stream the receiver wrote.

The receiver (`ka_telemetry.receiver`) appends every request Claude Code sends to `logs.jsonl` and
`metrics.jsonl` in one directory. This module reads those two files, and is the one reader in the
package that reads that stream rather than a transcript. It reads it three ways: a per-agent report
(`read_report`, printed by `main`), a comparison of two values of one attribute (`compare`), and a
totals check that holds each session's request costs against Claude Code's own cost metric
(`metrics_check`, printed alone by `check_main`).

What the stream carries, and what this reader assumes of it:

1. **The logs carry the rows.** An `api_request` record carries `session.id`, `query_source`,
   `agent.name`, `workflow.run_id`, `model`, the four token classes, `cost_usd` and `duration_ms`.
   `query_source` is not a closed set, and this reader assumes none of its values.
2. **The metrics are the check, not the source.** `claude_code.cost.usage` data points are deltas
   (`aggregationTemporality: 1`), so a reader that takes only the last export undercounts: they are
   summed per session across every export.
3. **`subagent_completed` counts Agent-tool agents only.** A Workflow step's own requests emit none.
   Its `total_tokens` is one lumped figure, which this reader never shows beside the four token
   classes it keeps apart everywhere else.
4. **Every value arrives inside a typed envelope**, and the key is not fixed per field: an int64
   may arrive as `{"intValue": "43"}` as easily as `{"intValue": 43}`, and a numeric field has been
   seen arriving as a `stringValue`. A reader that trusts one key per field reads nothing on the
   day the vendor picks the other.

**Labels are the caller's.** No attribute is a label unless the caller names a prefix: a label is
an attribute whose key starts with the prefix and a dot. With a prefix, rows that differ in a label
are kept apart; without one, labels do not exist and nothing is split by them.

**A label is read in the form it was typed, not the form Claude Code delivers it.** Claude Code
hands over each character the turn-on encoded as one NUL and the last four of its six hexadecimal
digits, as measured on what Claude Code delivers. `_shown_value` turns that back into the typed
character, once, and only for a label; everything that groups, selects or compares a label reads
its shown value, and nothing downstream decodes again. A value that is not a label is compared as
received.

**No price model, no currency.** `cost_usd` is the figure Claude Code reported; this counts it and
prices nothing itself.

Imports: the standard library and `ka_telemetry.stream_paths`, nothing else. The two stream
modules never import each other.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import InitVar, asdict, dataclass, field, fields
from enum import Enum
from pathlib import Path
from typing import Any

from ka_telemetry import stream_paths

__version__ = "0.3.0"

EVENT_API_REQUEST = "api_request"
EVENT_SUBAGENT_COMPLETED = "subagent_completed"
LOGS_FILE = "logs.jsonl"
METRICS_FILE = "metrics.jsonl"

# The keys of a row in the JSON report. A label prefix equal to one would put the labels under a key
# the row already has, so such a prefix is refused.
ROW_KEYS = (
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

# The six fields a row sums, in the order the JSON report lists their counts of invalid values.
SUMMED_FIELDS = (
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_creation_tokens",
    "cost_usd",
    "duration_ms",
)


# ── A value is read whatever envelope it arrives in ──────────────────────────


def decode_value(value: dict[str, Any] | None) -> Any:
    """An OTLP attribute `value` object, decoded from whichever of `stringValue`, `intValue`,
    `doubleValue` or `boolValue` it carries — never assumed to be one fixed key. `intValue` is
    read as an `int` whether it arrived as a JSON number or (OTLP/JSON's other legal shape for an
    int64) a JSON string. A value carrying none of the four keys, that is not itself a dict, or an
    `intValue` string that is not a number, decodes to `None` rather than raising — a record this
    reader cannot make sense of is a record it reports nothing for, not one that stops the read."""
    if not isinstance(value, dict):
        return None
    if "stringValue" in value:
        return value["stringValue"]
    if "intValue" in value:
        raw = value["intValue"]
        if not isinstance(raw, str):
            return raw
        try:
            return int(raw)
        except ValueError:
            return None
    if "doubleValue" in value:
        return value["doubleValue"]
    if "boolValue" in value:
        return value["boolValue"]
    return None


def _number_or_none(raw: Any) -> int | float | None:
    """`raw` as the number it reads as, or `None` when it reads as none: the one acceptance rule
    `as_number` and the counting of invalid values share. An `int`/`float` passes through; a `str`
    that parses as one is parsed, integer first; a `bool`, `None`, any other type and a string that
    parses as neither is `None`. A valid zero is `0`, so it never reads as `None`."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return raw
    if isinstance(raw, str):
        try:
            return int(raw)
        except ValueError:
            try:
                return float(raw)
            except ValueError:
                return None
    return None


def as_number(raw: Any) -> int | float:
    """Coerce a decoded attribute value to a number for summing. An `int`/`float` passes through;
    a `str` that parses as one is parsed (the numeric-field-arriving-as-a-string case `decode_value`
    itself cannot rule out); anything else — `None`, a non-numeric string, a `bool` — reads as
    zero. A summary that stops on one malformed field is worse than one that under-counts a
    single field it could not read."""
    number = _number_or_none(raw)
    return 0 if number is None else number


def _flatten_attributes(attrs: list[dict] | None) -> dict[str, Any]:
    """An OTLP `attributes` list — `[{"key": ..., "value": {...}}, ...]` — flattened to
    `{key: decoded value}`. A malformed entry (not a dict, or carrying no `key`) is skipped
    rather than raising."""
    flat: dict[str, Any] = {}
    for attr in attrs or []:
        if not isinstance(attr, dict):
            continue
        key = attr.get("key")
        if key is None:
            continue
        flat[key] = decode_value(attr.get("value"))
    return flat


def _has_array_or_object_key(attrs: Any) -> bool:
    """Whether any entry of the OTLP `attributes` list `attrs` is an object whose `key` is an array
    or an object — the two kinds `_flatten_attributes` cannot use to index its map. A number,
    boolean, string or `null` key is not one: it is read as it always was. `attrs` is `None` or
    something a `for` loop accepts; a caller that cannot say so checks that first."""
    return any(
        isinstance(attr, dict) and isinstance(attr.get("key"), (list, dict))
        for attr in attrs or []
    )


@dataclass(frozen=True)
class LogRecord:
    """One OTLP log record, flattened to two attribute maps: its own, and the resource attributes
    of the export batch it arrived in. Kept apart rather than merged, because a label, a filter and
    a comparison all read the record first and the resource second — merging here would discard
    which side a value came from."""

    record_attrs: dict[str, Any]
    resource_attrs: dict[str, Any]


@dataclass(frozen=True)
class LogLines:
    """`read_log_lines`'s whole answer — the records found, and how many lines could not be read
    at all. `skipped` is reported, never silent: a line skipped for being malformed is a
    different fact from a line that legitimately carried no log records."""

    records: tuple[LogRecord, ...]
    skipped: int


def read_log_lines(lines: list[str]) -> LogLines:
    """Parse `logs.jsonl`'s lines into flattened records. A blank line is ignored. A line that is
    not JSON, whose outer object is not a dict, or whose `body` is missing or empty (`{}` — the
    receiver's own shape for an export it had nothing to store) is skipped and counted; it never
    stops the read of the rest. A line holding a container of the wrong kind — `resourceLogs`,
    `scopeLogs`, `logRecords` or an `attributes` list that is not an array, or a `resource` that
    is not an object (`null` and absence read as empty) — is skipped and counted whole, once, and
    gives none of its records. So is a line holding an attribute, of a record or of a resource,
    whose `key` is an array or an object: it cannot index the flattened map. So is a line whose
    `resourceLogs`, a `scopeLogs` or a `logRecords` holds an entry that is not an object, `null`
    included, and one whose `attributes` list holds an entry that is not an object or an object
    whose `key` is absent or `null`. A `body` naming no `resourceLogs`, and an empty or `null`
    container, are not counted."""

    def is_wrong_kind(container: Any, kind: type) -> bool:
        return container is not None and not isinstance(container, kind)

    def is_stray(entries: Any) -> bool:
        """Whether the array `entries` (`None` reads as empty) holds an entry that is not an
        object, `null` included."""
        return any(not isinstance(entry, dict) for entry in entries or [])

    def has_unusable_attribute(attributes: Any) -> bool:
        """Whether the `attributes` list holds an entry that is not an object, an object whose
        `key` is absent or `null`, or one whose `key` is an array or an object."""
        return (
            is_stray(attributes)
            or any(attribute.get("key") is None for attribute in attributes or [])
            or _has_array_or_object_key(attributes)
        )

    def has_unreadable_shape(body: dict) -> bool:
        """Whether any container place under `body` holds the wrong kind, any array it walks
        holds an entry that is not an object, or any attribute it visits has no usable `key`.
        The line is accepted or rejected before any of it is flattened."""
        resource_logs = body.get("resourceLogs")
        if is_wrong_kind(resource_logs, list) or is_stray(resource_logs):
            return True
        for resource_log in resource_logs or []:
            resource = resource_log.get("resource")
            if is_wrong_kind(resource, dict):
                return True
            resource_attributes = (resource or {}).get("attributes")
            if is_wrong_kind(resource_attributes, list):
                return True
            if has_unusable_attribute(resource_attributes):
                return True
            scope_logs = resource_log.get("scopeLogs")
            if is_wrong_kind(scope_logs, list) or is_stray(scope_logs):
                return True
            for scope_log in scope_logs or []:
                log_records = scope_log.get("logRecords")
                if is_wrong_kind(log_records, list) or is_stray(log_records):
                    return True
                for log_record in log_records or []:
                    record_attributes = log_record.get("attributes")
                    if is_wrong_kind(record_attributes, list):
                        return True
                    if has_unusable_attribute(record_attributes):
                        return True
        return False

    records: list[LogRecord] = []
    skipped = 0
    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        try:
            outer = json.loads(line)
        except (ValueError, TypeError):
            skipped += 1
            continue
        if not isinstance(outer, dict):
            skipped += 1
            continue
        body = outer.get("body")
        if not isinstance(body, dict) or not body:
            skipped += 1
            continue
        if has_unreadable_shape(body):
            skipped += 1
            continue
        for resource_log in body.get("resourceLogs") or []:
            resource_attrs = _flatten_attributes(
                (resource_log.get("resource") or {}).get("attributes")
            )
            for scope_log in resource_log.get("scopeLogs") or []:
                for log_record in scope_log.get("logRecords") or []:
                    records.append(
                        LogRecord(
                            record_attrs=_flatten_attributes(log_record.get("attributes")),
                            resource_attrs=resource_attrs,
                        )
                    )
    return LogLines(records=tuple(records), skipped=skipped)


# ── A label prefix is chosen, never assumed ──────────────────────────────────


class PrefixProblem(Enum):
    """Why a label prefix is refused. The value is the reason in the library's own words."""

    EMPTY = "it is empty"
    TRAILING_DOT = "it ends with a dot"
    ROW_KEY = "it is the name of a field in each row of the JSON report"


def check_prefix(prefix: str | None) -> PrefixProblem | None:
    """What is wrong with `prefix`, or `None` when it can be used — `None` itself (no labels) is
    always usable. One rule for the library and for the command line: a prefix that is empty, ends
    with a dot, or names a row field cannot be shown as a label key without collision."""
    if prefix is None:
        return None
    if prefix == "":
        return PrefixProblem.EMPTY
    if prefix.endswith("."):
        return PrefixProblem.TRAILING_DOT
    if prefix in ROW_KEYS:
        return PrefixProblem.ROW_KEY
    return None


def validate_prefix(prefix: str | None) -> None:
    """Raise `ValueError` when `check_prefix` finds a problem. The command-line refusals are worded
    for a person who typed `--prefix`; a library caller typed no flag, so this error is its own."""
    problem = check_prefix(prefix)
    if problem is not None:
        raise ValueError(f"invalid label prefix {prefix!r}: {problem.value}")


# ── One row per agent ────────────────────────────────────────────────────────


def _attr(record: LogRecord, key: str) -> Any:
    """`key`'s value read off `record`'s own attributes first, the resource's second — the
    resolution a label, `--where` and `--compare` all share."""
    if key in record.record_attrs:
        return record.record_attrs[key]
    return record.resource_attrs.get(key)


_ESCAPE_MARKER = "\x00"
_ESCAPE_DIGIT_COUNT = 4
_ESCAPE_DIGITS = frozenset("0123456789ABCDEF")
_SURROGATES = range(0xD800, 0xE000)


def _shown_value(received: Any) -> Any:
    """`received` as the person typed it. Each NUL followed by four uppercase hexadecimal digits
    naming a code point outside the surrogates is replaced by that one character; every other part
    is kept as received, and a part that is not an escape never stops the scan of what follows it.
    The scan is a single pass over `received`, so a replacement is never read again. A value that
    is not a string is its own shown value, unchanged in type."""
    if not isinstance(received, str) or _ESCAPE_MARKER not in received:
        return received
    shown: list[str] = []
    position = 0
    while position < len(received):
        character = received[position]
        digits = received[position + 1 : position + 1 + _ESCAPE_DIGIT_COUNT]
        if (
            character == _ESCAPE_MARKER
            and len(digits) == _ESCAPE_DIGIT_COUNT
            and _ESCAPE_DIGITS.issuperset(digits)
            and int(digits, 16) not in _SURROGATES
        ):
            shown.append(chr(int(digits, 16)))
            position += 1 + _ESCAPE_DIGIT_COUNT
        else:
            shown.append(character)
            position += 1
    return "".join(shown)


def _is_label(key: str, prefix: str | None) -> bool:
    """Whether `key` is a label under `prefix` — it starts with the prefix and a dot, exactly and
    case-sensitively. With no prefix nothing is."""
    return prefix is not None and key.startswith(f"{prefix}.")


def _report_value(record: LogRecord, key: str, prefix: str | None) -> Any:
    """`key`'s value as the report reads it: resolved through `_attr` first — record before
    resource — and then, for a label alone, turned into its shown value. The one place a label is
    decoded, so grouping, `--where`, `--compare` and run identity all see the same value."""
    value = _attr(record, key)
    return _shown_value(value) if _is_label(key, prefix) else value


def _label_attrs(record: LogRecord, prefix: str | None) -> dict[str, Any]:
    """Every label this record carries — an attribute whose key starts with `prefix` and a dot,
    exactly and case-sensitively — at its shown value, over the union of keys either side names.
    With no prefix there are no labels."""
    if prefix is None:
        return {}
    keys = {k for k in record.record_attrs if _is_label(k, prefix)}
    keys |= {k for k in record.resource_attrs if _is_label(k, prefix)}
    return {key: _report_value(record, key, prefix) for key in keys}


def _where_matches(
    record: LogRecord, where: tuple[tuple[str, str], ...], prefix: str | None = None
) -> bool:
    """A record lacking `key` never matches — `str(None)` is `"None"`, and `--where KEY=None` must
    not select every record that carries no such key. A label is matched at its shown value, any
    other key at its received one."""
    return all(
        (actual := _report_value(record, key, prefix)) is not None and str(actual) == value
        for key, value in where
    )


def _summed_field(records: tuple[LogRecord, ...], field: str) -> int | float:
    """`field` summed across `records`' own attributes via `as_number` — the one summation
    `agent_rows` and `_compare_group` both perform over the same four token classes, `cost_usd`
    and `duration_ms`, on two different groupings of the same records."""
    return _total(as_number(r.record_attrs.get(field)) for r in records)


def _total(values) -> int | float:
    """`values` added up the same way on every supported Python: whole counts as integers, and
    any sum with a fraction in it by `math.fsum`, correctly rounded. Plain `sum` of floats changed
    in Python 3.12, so the same records once gave a cost of 0.9501514 on 3.14 and
    0.9501514000000001 on 3.11."""
    values = list(values)
    if any(isinstance(value, float) for value in values):
        return math.fsum(values)
    return sum(values)


def api_request_records(
    records: tuple[LogRecord, ...],
    where: tuple[tuple[str, str], ...] = (),
    *,
    prefix: str | None = None,
) -> tuple[LogRecord, ...]:
    """Every `api_request` record in `records`, `--where`-filtered before anything groups
    them — `compare` filters through this same function, on the same rule. With a `prefix`, a
    `--where` on a label of that prefix matches its shown value; without one, every value is
    matched as received."""
    return tuple(
        r
        for r in records
        if r.record_attrs.get("event.name") == EVENT_API_REQUEST
        and _where_matches(r, where, prefix)
    )


@dataclass(frozen=True)
class AgentRow:
    """One agent's spend, folded from every `api_request` record sharing its key — `session.id`,
    `workflow.run_id`, `query_source` and `agent.name`, further split (never merged) when the
    group's records disagree on a label of the chosen prefix. The four token classes, `cost_usd`
    and `duration_ms` are sums; `models` is the distinct set of models seen, sorted; `labels` is
    empty when no prefix was chosen. The six figures are sums of the values that were numbers:
    `invalid_values` holds, for each of them, how many of the row's records carried a value that
    was present and not a number (positive counts only, empty when there are none)."""

    session_id: str | None
    workflow_run_id: str | None
    query_source: str | None
    agent_name: str | None
    labels: dict[str, Any]
    models: tuple[str, ...]
    request_count: int
    input_tokens: int | float
    output_tokens: int | float
    cache_read_tokens: int | float
    cache_creation_tokens: int | float
    cost_usd: int | float
    duration_ms: int | float
    invalid_values: dict[str, int] = field(default_factory=dict)


def _invalid_value_counts(
    records: tuple[LogRecord, ...], fields: tuple[str, ...] = SUMMED_FIELDS
) -> dict[str, int]:
    """For each of `fields` in the order given, `SUMMED_FIELDS` by default, how many of `records`
    carry it among their own attributes with a value that is not a number. Absent is not invalid:
    a field only the resource carries, or no attribute at all, counts nothing. Only positive
    counts are kept."""
    counts: dict[str, int] = {}
    for name in fields:
        invalid = sum(
            1
            for record in records
            if name in record.record_attrs and _number_or_none(record.record_attrs[name]) is None
        )
        if invalid:
            counts[name] = invalid
    return counts


def agent_rows(
    records: tuple[LogRecord, ...],
    where: tuple[tuple[str, str], ...] = (),
    *,
    prefix: str | None = None,
) -> tuple[AgentRow, ...]:
    """One `AgentRow` per distinct (`session.id`, `workflow.run_id`, `query_source`, `agent.name`,
    label-signature) key among `records`'s `api_request` records, in the order each key is first
    seen. The label signature — the sorted `(key, value)` pairs `_label_attrs` reads — is part of
    the grouping key precisely so two records that would otherwise share a row, but disagree on a
    label, land on two rows instead of one merged (and therefore wrong) row. Raises `ValueError`
    for a prefix `check_prefix` refuses."""
    from ka_telemetry import _stream_read

    validate_prefix(prefix)
    groups: dict[tuple, list[LogRecord]] = {}
    for record in api_request_records(records, where, prefix=prefix):
        groups.setdefault(_stream_read._row_key(record, prefix), []).append(record)

    rows = []
    for key, group in groups.items():
        session_id, workflow_run_id, query_source, agent_name, label_items = key
        seen_models = {
            g.record_attrs.get("model") for g in group if g.record_attrs.get("model") is not None
        }
        models = tuple(sorted(seen_models))
        rows.append(
            AgentRow(
                session_id=session_id,
                workflow_run_id=workflow_run_id,
                query_source=query_source,
                agent_name=agent_name,
                labels=dict(label_items),
                models=models,
                request_count=len(group),
                input_tokens=_summed_field(tuple(group), "input_tokens"),
                output_tokens=_summed_field(tuple(group), "output_tokens"),
                cache_read_tokens=_summed_field(tuple(group), "cache_read_tokens"),
                cache_creation_tokens=_summed_field(tuple(group), "cache_creation_tokens"),
                cost_usd=_summed_field(tuple(group), "cost_usd"),
                duration_ms=_summed_field(tuple(group), "duration_ms"),
                invalid_values=_invalid_value_counts(tuple(group)),
            )
        )
    return tuple(rows)


def _by_cost(rows: tuple[AgentRow, ...]) -> tuple[AgentRow, ...]:
    """`rows` highest `cost_usd` first. The sort is stable, so rows that tie keep the order in
    which each one's first record appeared."""
    return tuple(sorted(rows, key=lambda r: r.cost_usd, reverse=True))


# ── The metrics check ────────────────────────────────────────────────────────

METRIC_COST_USAGE = "claude_code.cost.usage"


@dataclass(frozen=True)
class MetricPoint:
    """One `claude_code.cost.usage` datapoint — its attributes, flattened, and its `asDouble` /
    `asInt` value, decoded through `as_number` the same as any other numeric field. A datapoint
    of any other metric name is never turned into one of these — `read_metric_lines` filters
    before this type is ever built."""

    attrs: dict[str, Any]
    value: float


@dataclass(frozen=True)
class MetricLines:
    """`_parse_metric_lines`'s whole answer — the cost datapoints found, and how many lines could
    not be read at all. As `LogLines.skipped` does for the logs, `skipped` counts a line that is
    not an export (not JSON, not an object, no usable `body`) and a line whose cost path or
    datapoint attribute key cannot be read (`_cost_datapoints`); a readable export that holds no
    cost datapoint is a different fact and is not counted."""

    points: tuple[MetricPoint, ...]
    skipped: int


@dataclass(frozen=True)
class _ParsedMetrics:
    """`_parse_metric_lines`'s whole answer: the legacy `MetricLines`, and beside it, for the
    report path only, how many cost datapoints of each session carried a value that was present
    and not a number. The legacy projection reads such a value as `0.0` and keeps the point, so
    the count has to be taken before that projection loses it. Only positive counts are kept."""

    lines: MetricLines
    invalid_cost_values_by_session: dict[str, int]


def _stops_a_loop(container: Any) -> bool:
    """Whether `for item in container or []` raises: a truthy value that cannot be iterated, which
    is a nonzero number or `true`. A string, an array or an object iterates (its entries are then
    walked past unless they are objects), and a falsy value reads as empty."""
    return bool(container) and not isinstance(container, (str, list, dict))


def _cost_datapoints(body: dict) -> list[dict] | None:
    """The datapoints of `body`'s `claude_code.cost.usage` metrics, in export order, or `None` when
    the line cannot be read. It cannot be read when `resourceMetrics`, an object entry's
    `scopeMetrics` or `metrics`, or under a cost metric `sum.dataPoints`, holds anything but an
    array or `null` (`0`, `""`, `false` and `{}` included), or an array holding an entry that is
    not an object, `null` included; when a cost metric's `sum` holds anything but an object or
    `null`; when a cost datapoint's `attributes` is a list holding an entry that is not an object
    or an object whose `key` is absent or `null`; or when such an attribute has a `key` that is
    an array or an object, or the `attributes` are a number or `true`. The walk finishes before
    the caller projects anything, so a defect in a later sibling removes an earlier valid one. It
    reads the places the projection reads and no wider: a metric of another name, whatever its
    `sum` holds, and a metric's resource are walked past, and so are a datapoint's `attributes`
    that are not a list and did not stop the read before."""

    def is_walkable(container: Any) -> bool:
        """Whether `container` is `null` or an array of objects."""
        return container is None or (
            isinstance(container, list) and all(isinstance(entry, dict) for entry in container)
        )

    def has_unusable_entry(attributes: Any) -> bool:
        return isinstance(attributes, list) and (
            not is_walkable(attributes)
            or any(attribute.get("key") is None for attribute in attributes)
        )

    points: list[dict] = []
    resource_metrics = body.get("resourceMetrics")
    if not is_walkable(resource_metrics):
        return None
    for resource_metric in resource_metrics or []:
        scope_metrics = resource_metric.get("scopeMetrics")
        if not is_walkable(scope_metrics):
            return None
        for scope_metric in scope_metrics or []:
            metrics = scope_metric.get("metrics")
            if not is_walkable(metrics):
                return None
            for metric in metrics or []:
                if metric.get("name") != METRIC_COST_USAGE:
                    continue
                summed = metric.get("sum")
                if summed is not None and not isinstance(summed, dict):
                    return None
                data_points = (summed or {}).get("dataPoints")
                if not is_walkable(data_points):
                    return None
                for point in data_points or []:
                    attributes = point.get("attributes")
                    if (
                        _stops_a_loop(attributes)
                        or _has_array_or_object_key(attributes)
                        or has_unusable_entry(attributes)
                    ):
                        return None
                    points.append(point)
    return points


def _parse_metric_lines(lines: list[str] | None) -> _ParsedMetrics:
    """Parse `metrics.jsonl`'s lines into `claude_code.cost.usage` datapoints only — every other
    metric name is walked past — and count the lines that are not exports. `lines` of `None` (the
    file does not exist) reads as no points and none skipped. A blank line is ignored. A line that
    is not JSON, whose outer value is not an object, or whose `body` is missing, not an object or
    empty is skipped and counted: the test `read_log_lines` applies to its own lines. So is a line
    whose cost path holds a value that would stop the read, or whose cost datapoint has an attribute
    `key` that is an array or an object (`_cost_datapoints`); it gives no point and no invalid-value
    count. Each export
    is one delta reading (`aggregationTemporality: 1`); summing across every export, never reading
    only the last one, is `metrics_check`'s job — this function only decodes what is there. A
    point's value is its `asDouble` when that is present and not `null`, and otherwise its
    `asInt`; a selected value that is not a number is counted against the point's `session.id`
    (a point with none counts nowhere), and the point is kept with the value `0.0` as always."""
    if lines is None:
        return _ParsedMetrics(MetricLines(points=(), skipped=0), {})
    points: list[MetricPoint] = []
    invalid_by_session: dict[str, int] = {}
    skipped = 0
    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        try:
            outer = json.loads(line)
        except (ValueError, TypeError):
            skipped += 1
            continue
        body = outer.get("body") if isinstance(outer, dict) else None
        if not isinstance(body, dict) or not body:
            skipped += 1
            continue
        cost_datapoints = _cost_datapoints(body)
        if cost_datapoints is None:
            skipped += 1
            continue
        for point in cost_datapoints:
            raw_value = point.get("asDouble")
            if raw_value is None:
                raw_value = point.get("asInt")
            attrs = _flatten_attributes(point.get("attributes"))
            session_id = attrs.get("session.id")
            if (
                session_id is not None
                and raw_value is not None
                and _number_or_none(raw_value) is None
            ):
                invalid_by_session[session_id] = invalid_by_session.get(session_id, 0) + 1
            points.append(MetricPoint(attrs=attrs, value=float(as_number(raw_value))))
    return _ParsedMetrics(
        MetricLines(points=tuple(points), skipped=skipped), invalid_by_session
    )


def read_metric_lines(lines: list[str] | None) -> tuple[MetricPoint, ...]:
    """The `claude_code.cost.usage` datapoints of `metrics.jsonl`'s lines, in export order — the
    points `_parse_metric_lines` finds, without its count. `None` (no file) reads as `()`."""
    return _parse_metric_lines(lines).lines.points


# The causes a session's check cannot tell apart, in the order they are shown. The tool observed
# one thing — no cost datapoint for a session, or two totals over 1% apart — so it names each way
# that can come about as a possibility and claims none. Held once: the text line, the JSON entry
# and the library result all read them from the check.
NO_METRIC_CAUSES = (
    "the session may have ended before Claude Code exported a cost metric for it",
    "the session may still be running",
    "the receiver (ka-telemetry receive) may not have been running when Claude Code sent the "
    "cost metric",
)
MISMATCH_CAUSES = (
    "the session may still be running, or may have ended before Claude Code exported all of it, "
    "so one of its two totals may not have caught up with the other",
    "the receiver (ka-telemetry receive) may not have been running for part of the session, so "
    "some of what Claude Code sent may never have arrived",
    "Claude Code's request costs and its cost metric may really disagree",
)


@dataclass(frozen=True)
class SessionMetricsCheck:
    """One session's cost held against the vendor's own metric — the summed `api_request`
    `cost_usd` from the log stream, and the summed `claude_code.cost.usage` datapoints from the
    metrics stream. `metric_cost_usd` and `within_tolerance` are both `None` for a session with
    requests but no metric export at all — a different fact from a metric that agrees.

    `possible_causes` is derived from those two, never passed: the causes of a missing metric, the
    causes of a total outside the tolerance, or `()` for a session that agrees. Selecting from the
    state the check already holds keeps it following a custom `tolerance`.

    `invalid_log_cost_count` and `invalid_metric_cost_count` say how many request costs and how
    many cost datapoints of the session were present and not a number, and so left out of the
    figure beside them. They are read-only and sit outside the dataclass's fields — the report
    path passes them at construction only, so the five fields, their order and `asdict` stay what
    they were, and a check built from the four arguments reads both as 0."""

    session_id: str
    log_cost_usd: float
    metric_cost_usd: float | None
    within_tolerance: bool | None
    possible_causes: tuple[str, ...] = field(init=False)
    log_cost_invalid: InitVar[int] = field(default=0, kw_only=True)
    metric_cost_invalid: InitVar[int] = field(default=0, kw_only=True)

    def __post_init__(self, log_cost_invalid: int, metric_cost_invalid: int) -> None:
        object.__setattr__(self, "_invalid_log_cost_count", log_cost_invalid)
        object.__setattr__(self, "_invalid_metric_cost_count", metric_cost_invalid)
        if self.metric_cost_usd is None:
            causes = NO_METRIC_CAUSES
        elif self.within_tolerance is False:
            causes = MISMATCH_CAUSES
        else:
            causes = ()
        object.__setattr__(self, "possible_causes", causes)

    @property
    def invalid_log_cost_count(self) -> int:
        """How many of the session's request costs were present and not a number."""
        return self._invalid_log_cost_count

    @property
    def invalid_metric_cost_count(self) -> int:
        """How many of the session's cost datapoints held a value present and not a number."""
        return self._invalid_metric_cost_count


def metrics_check(
    rows: tuple[AgentRow, ...],
    metric_points: tuple[MetricPoint, ...],
    tolerance: float = 0.01,
) -> tuple[SessionMetricsCheck, ...]:
    """Every session named by `rows`, held against `metric_points` summed per `session.id` —
    across every export the points came from, never only the last. A session absent from
    `metric_points` entirely reports `metric_cost_usd=None`; one present is flagged when the two
    figures differ by more than `tolerance` (relative to the log figure, or to the metric figure
    when the log figure is exactly zero). Sessions come in the order
    `_stream_read._session_sort_key` gives: text first, then numbers by value."""
    from ka_telemetry import _stream_read

    log_cost_by_session: dict[str, float] = {}
    for row in rows:
        if row.session_id is None:
            continue
        prior = log_cost_by_session.get(row.session_id, 0.0)
        log_cost_by_session[row.session_id] = prior + row.cost_usd

    metric_cost_by_session: dict[str, float] = {}
    for point in metric_points:
        session_id = point.attrs.get("session.id")
        if session_id is None:
            continue
        prior = metric_cost_by_session.get(session_id, 0.0)
        metric_cost_by_session[session_id] = prior + point.value

    checks = []
    for session_id in sorted(log_cost_by_session, key=_stream_read._session_sort_key):
        log_cost = log_cost_by_session[session_id]
        metric_cost = metric_cost_by_session.get(session_id)
        if metric_cost is None:
            checks.append(SessionMetricsCheck(session_id, log_cost, None, None))
            continue
        denominator = log_cost if log_cost else metric_cost
        relative_gap = abs(metric_cost - log_cost) / denominator if denominator else 0.0
        within = relative_gap <= tolerance
        checks.append(SessionMetricsCheck(session_id, log_cost, metric_cost, within))
    return tuple(checks)


# ── The Agent-tool agent count ───────────────────────────────────────────────

SUBAGENT_COVERAGE_NOTE = (
    "subagent_completed counts Agent-tool agents only — a Workflow step's own requests "
    '(query_source "agent:builtin:workflow-subagent") emit no subagent_completed record, so '
    "this count does not cover them."
)


# The completed-agents section's two absences. Both print directly under the coverage note, and they
# are two states: the stream holds no `subagent_completed` record, or it holds some and `--where`
# left none of them in a session the rows show. The second line's words are `change_text.md`'s.
NO_SUBAGENT_RECORDS_LINE = "No subagent_completed records read."
SUBAGENTS_FILTERED_OUT_LINE = (
    "subagent_completed records were read, but none is in a session the rows show. "
    "Run without --where to list them."
)


def subagent_records(records: tuple[LogRecord, ...]) -> tuple[LogRecord, ...]:
    """Every `subagent_completed` record in `records`."""
    return tuple(r for r in records if r.record_attrs.get("event.name") == EVENT_SUBAGENT_COMPLETED)


@dataclass(frozen=True)
class SubagentRow:
    """One `(session.id, agent_type)`'s Agent-tool agent count — `duration_ms` and
    `total_tool_uses` summed across every `subagent_completed` record sharing that key.
    **Carries no `total_tokens`** — that figure is a single lumped total on the source record,
    the one shape this reader forbids beside the four token classes it keeps apart everywhere
    else, so it is never read onto this row at all.

    `invalid_duration_ms_count` and `invalid_total_tool_uses_count` say how many of the row's
    records carried that value and it was not a number, and so was left out of the figure beside
    it. They are read-only and sit outside the dataclass's fields — the report path passes them at
    construction only, so the five fields, their order and `asdict` stay what they were, and a row
    built from the five arguments reads both as 0."""

    session_id: str | None
    agent_type: str | None
    count: int
    duration_ms: int | float
    total_tool_uses: int | float
    duration_ms_invalid: InitVar[int] = field(default=0, kw_only=True)
    total_tool_uses_invalid: InitVar[int] = field(default=0, kw_only=True)

    def __post_init__(self, duration_ms_invalid: int, total_tool_uses_invalid: int) -> None:
        object.__setattr__(self, "_invalid_duration_ms_count", duration_ms_invalid)
        object.__setattr__(self, "_invalid_total_tool_uses_count", total_tool_uses_invalid)

    @property
    def invalid_duration_ms_count(self) -> int:
        """How many of the row's records held a `duration_ms` present and not a number."""
        return self._invalid_duration_ms_count

    @property
    def invalid_total_tool_uses_count(self) -> int:
        """How many of the row's records held a `total_tool_uses` present and not a number."""
        return self._invalid_total_tool_uses_count


SUBAGENT_FIELDS = ("duration_ms", "total_tool_uses")


def subagent_rows(records: tuple[LogRecord, ...]) -> tuple[SubagentRow, ...]:
    """One `SubagentRow` per distinct `(session.id, agent_type)` among `records`'s
    `subagent_completed` records, sorted for a deterministic reading. See `SUBAGENT_COVERAGE_NOTE`
    for what this count does not reach."""
    groups: dict[tuple, list[LogRecord]] = {}
    for record in subagent_records(records):
        key = (record.record_attrs.get("session.id"), record.record_attrs.get("agent_type"))
        groups.setdefault(key, []).append(record)

    rows = []
    for (session_id, agent_type), group in groups.items():
        members = tuple(group)
        invalid = _invalid_value_counts(members, SUBAGENT_FIELDS)
        rows.append(
            SubagentRow(
                session_id=session_id,
                agent_type=agent_type,
                count=len(members),
                duration_ms=_summed_field(members, "duration_ms"),
                total_tool_uses=_summed_field(members, "total_tool_uses"),
                duration_ms_invalid=invalid.get("duration_ms", 0),
                total_tool_uses_invalid=invalid.get("total_tool_uses", 0),
            )
        )
    from ka_telemetry import _stream_read

    return tuple(sorted(rows, key=_stream_read._subagent_sort_key))


# ── `--compare ATTR A B` ─────────────────────────────────────────────────────


@dataclass(frozen=True)
class CompareTotals:
    """The four token classes, `cost_usd` and `duration_ms`, summed over one `--compare` group's
    `api_request` records — the same figures `AgentRow` sums, over a different grouping. A figure
    is `None` when it could not be added up across sessions and the report leaves it out; that is
    never a zero, and `agents`'s default reading never makes one."""

    input_tokens: int | float | None = 0
    output_tokens: int | float | None = 0
    cache_read_tokens: int | float | None = 0
    cache_creation_tokens: int | float | None = 0
    cost_usd: int | float | None = 0.0
    duration_ms: int | float | None = 0


@dataclass(frozen=True)
class CompareGroup:
    """One side of a `--compare` — the attribute value it matched, how many runs it covers, its
    summed totals, and each of those totals' mean per run; a total that is `None` has a mean that
    is `None`. `mean_cost_per_run` is `mean_per_run.cost_usd`, kept by name because the `B − A`
    and `B / A` figures are taken on it. `invalid_values` is, per summed field, how many of the
    side's own records carried a value for it that was not a number — only positive counts are
    kept, and a missing key reads as 0. It takes part in equality but not in the hash, so a side
    stays hashable as it was before the counts: two equal sides still hash alike, because they
    agree on every field the hash reads."""

    value: str
    run_count: int
    totals: CompareTotals
    mean_per_run: CompareTotals
    mean_cost_per_run: float | None
    invalid_values: dict[str, int] = field(default_factory=dict, hash=False)


@dataclass(frozen=True)
class CompareResult:
    """`compare`'s whole answer. `a`/`b` are `None` exactly when that value matched no records —
    "no runs," never a zero-filled group standing in for absence. `diff` and `ratio` are `None`
    together whenever either side is empty or either side's mean cost is `None`; `ratio` is
    `None` alone when `a`'s mean is zero, since dividing by it would be the exact zero-division
    this reader refuses."""

    attr: str
    a_value: str
    b_value: str
    a: CompareGroup | None
    b: CompareGroup | None
    diff: float | None
    ratio: float | None


def _run_key(record: LogRecord, prefix: str | None) -> str:
    """A run's identity for the per-run mean — the record's `{prefix}.run_id` (record first,
    resource second) when a prefix is chosen and the record carries one, else its `session.id`."""
    if prefix is not None:
        run_id = _report_value(record, f"{prefix}.run_id", prefix)
        if run_id is not None:
            return str(run_id)
    return str(record.record_attrs.get("session.id"))


def _compare_group(
    records: tuple[LogRecord, ...], attr: str, value: str, prefix: str | None
) -> CompareGroup | None:
    matching = tuple(r for r in records if str(_report_value(r, attr, prefix)) == value)
    if not matching:
        return None
    run_count = len({_run_key(r, prefix) for r in matching})
    totals = CompareTotals(
        input_tokens=_summed_field(matching, "input_tokens"),
        output_tokens=_summed_field(matching, "output_tokens"),
        cache_read_tokens=_summed_field(matching, "cache_read_tokens"),
        cache_creation_tokens=_summed_field(matching, "cache_creation_tokens"),
        cost_usd=_summed_field(matching, "cost_usd"),
        duration_ms=_summed_field(matching, "duration_ms"),
    )
    from ka_telemetry import _stream_read

    return _stream_read._compare_group_of(
        value, run_count, totals, _invalid_value_counts(matching)
    )


def compare(
    records: tuple[LogRecord, ...],
    attr: str,
    a_value: str,
    b_value: str,
    where: tuple[tuple[str, str], ...] = (),
    *,
    prefix: str | None = None,
) -> CompareResult:
    """Group `api_request` records — `--where`-filtered first, the same rule `agent_rows` uses —
    by `attr`'s value (record first, resource second; a record without `attr` has the value
    `None`), keeping only the `a_value` and `b_value` groups, and difference their per-run mean
    `cost_usd`. `prefix` decides which attributes are labels, read at their shown value — `attr`
    and the `where` filters included — and what a run is (`_run_key`). Raises `ValueError` for a
    prefix `check_prefix` refuses."""
    validate_prefix(prefix)
    filtered = api_request_records(records, where, prefix=prefix)
    from ka_telemetry import _stream_read

    return _stream_read._compare_result_of(
        attr,
        a_value,
        b_value,
        _compare_group(filtered, attr, a_value, prefix),
        _compare_group(filtered, attr, b_value, prefix),
    )


# ── Reading the stream ───────────────────────────────────────────────────────


class ReadState(str, Enum):
    """What one attempt to read a stream file came to. `NOTHING_RECEIVED` and `UNOPENABLE` are the
    two failed reads where looking at the path says which they are: nothing is at it, or something
    is. `UNINSPECTABLE` is a failed read where looking at the path fails as well, so neither is
    known."""

    READ = "read"
    NOTHING_RECEIVED = "nothing_received"
    UNOPENABLE = "unopenable"
    UNINSPECTABLE = "uninspectable"


class Presence(Enum):
    """What inspecting a path, without reading it, establishes."""

    ABSENT = "absent"
    PRESENT = "present"
    UNINSPECTABLE = "uninspectable"


@dataclass(frozen=True)
class ReadOutcome:
    """One read attempt's whole answer: the lines when it read, and otherwise the system's reason
    for the failure, held as data from the one attempt and never recovered by a second."""

    state: ReadState
    lines: tuple[str, ...] = ()
    reason: str | None = None


class Files:
    """Every filesystem touch this reader makes: reading a stream file's lines whole, keeping what
    went wrong when it cannot be read; and telling a path that is absent from one that is there but
    cannot be read."""

    def read_outcome(self, path: Path) -> ReadOutcome:
        # Imported here and not at module level: `_stream_read` imports this module at its top, so
        # a module-level import back would cycle at load time. `_stream_read` is this module's own
        # private implementation, not another reader, and the package's import-boundary test
        # (tests/test_package.py) names it as the one package module this one may import besides
        # `stream_paths`.
        from ka_telemetry import _stream_read

        return _stream_read._legacy_read_outcome(self, path)

    def _fold_outcome(self, path: Path, new_fold: Any) -> Any:
        """The reports' read: `path` once, a line at a time, into a fold from `new_fold()` that is
        handed back only when the file was read to its end and closed. Private to the reader."""
        from ka_telemetry import _stream_read  # see `read_outcome`

        return _stream_read._fold_outcome(self, path, new_fold)

    def fold_outcome(self, path: Path, new_fold: Any) -> Any:
        """The line-by-line read, offered to a caller that holds no private name: `path` once, a
        line at a time, into a fresh fold from `new_fold()`, handed back only when the file was read
        to its end and closed. The answer is `_fold_outcome`'s, `state`, `fold` and `reason`."""
        return self._fold_outcome(path, new_fold)

    def temporary_directory(self) -> Any:
        """A context manager whose entered value names a private scratch directory, removed when
        the context closes on any exit; a cleanup that fails raises out of the context. The port's
        one seam for scratch storage, so a caller's use of it can be faked."""
        import tempfile  # only this method needs it; kept local so the facade gains no name

        return tempfile.TemporaryDirectory(prefix="ka-telemetry-")

    def read_lines(self, path: Path) -> list[str] | None:
        outcome = self.read_outcome(path)
        return list(outcome.lines) if outcome.state is ReadState.READ else None

    def is_missing(self, path: Path) -> bool:
        """`True` only when inspecting `path` establishes that nothing is there — it or a part of
        its path is not found. A path that exists, and a path that could not be inspected for any
        other reason, are not established absent."""
        return self._presence(path) is Presence.ABSENT

    def _presence(self, path: Path) -> Presence:
        try:
            path.stat()
        except (FileNotFoundError, NotADirectoryError):
            return Presence.ABSENT
        except OSError:
            return Presence.UNINSPECTABLE
        return Presence.PRESENT


# The two failed reads that keep the system's reason: something is there and cannot be read, or the
# path itself cannot be looked at. An absent file has nothing to say about why.
_FAILED_METRICS_STATES = (ReadState.UNOPENABLE, ReadState.UNINSPECTABLE)


def _failed_read_state(presence: Presence) -> ReadState:
    if presence is Presence.ABSENT:
        return ReadState.NOTHING_RECEIVED
    if presence is Presence.PRESENT:
        return ReadState.UNOPENABLE
    return ReadState.UNINSPECTABLE


@dataclass(frozen=True)
class Reader:
    """The reader's whole environment: the one port it reaches the world through, plus the
    telemetry directory resolved to a concrete `Path` — the one environment reach `build_reader`
    performs itself."""

    files: Files
    directory: Path


def build_reader(directory: Path | str | None = None) -> Reader:
    """Wire the real port. The only place `Files()` is constructed, and the only place the default
    directory is expanded: an explicit directory has a leading `~` expanded, and none given means
    `stream_paths.DEFAULT_STREAM_DIRECTORY` expanded — never an argparse default, never resolved
    again inside a command's own body."""
    chosen = directory if directory is not None else stream_paths.DEFAULT_STREAM_DIRECTORY
    return Reader(files=Files(), directory=Path(chosen).expanduser())


@dataclass(frozen=True)
class StreamReport:
    """`read_report`'s whole answer. `rows` is highest cost first. `metrics_state` is what reading
    `metrics.jsonl` came to, and `metrics_reason` the system's reason in the two failed states
    (`UNOPENABLE`, `UNINSPECTABLE`) and `None` otherwise; a report read off a directory always
    carries a state, and `None` is only a hand-built report that was given none. `metrics_check`
    holds one check per shown session when the file was read or is absent (an absent file gives
    every one its no-metric reading), an empty tuple when there is no session to check, and `None`
    in the two failed states, where no session could be checked. `compare` is `None` unless a
    comparison was asked for. `skipped_metric_lines` counts the unreadable lines of the whole
    `metrics.jsonl`, whatever `where` narrowed, and is 0 when none was read. `subagent_rows` is the
    whole stream's unless a `--where` was given, and then only the sessions `rows` show;
    `subagents_filtered_out` says that the stream holds completed agents and that exactly such a
    `--where` left none of them in a shown session — a fact an empty `subagent_rows` cannot carry,
    because it cannot tell "none read" from "none selected"."""

    rows: tuple[AgentRow, ...]
    subagent_rows: tuple[SubagentRow, ...]
    metrics_check: tuple[SessionMetricsCheck, ...] | None
    skipped_lines: int
    compare: CompareResult | None
    skipped_metric_lines: int = 0
    subagents_filtered_out: bool = False
    metrics_state: ReadState | None = None
    metrics_reason: str | None = None


def _invalid_costs_by_session(rows: tuple[AgentRow, ...]) -> dict[str, int]:
    """For each session `rows` name, how many of its requests' `cost_usd` were present and not a
    number: the sum of its rows' own counts. A row with no session counts nowhere."""
    counts: dict[str, int] = {}
    for row in rows:
        if row.session_id is not None:
            counts[row.session_id] = counts.get(row.session_id, 0) + row.invalid_values.get(
                "cost_usd", 0
            )
    return counts


def _shown_checks(
    records: tuple[LogRecord, ...],
    shown_rows: tuple[AgentRow, ...],
    metrics: _ParsedMetrics,
) -> tuple[SessionMetricsCheck, ...]:
    """The metric is a whole session's, so it is held against the session's whole log cost —
    never the `--where`-narrowed rows, which would report a false gap for every session a filter
    narrower than a session touches. The narrowed rows still decide which sessions are shown. The
    two counts of values left out follow the figure they stand beside: the request-cost count is
    taken over the same whole-session rows, and the metric count over every export."""
    from ka_telemetry import _stream_read

    return _stream_read._shown_checks_of(
        agent_rows(records),
        metrics.lines.points,
        metrics.invalid_cost_values_by_session,
        {row.session_id for row in shown_rows},
    )


def _shown_sessions_only(
    completed: tuple[SubagentRow, ...], shown_rows: tuple[AgentRow, ...]
) -> tuple[SubagentRow, ...]:
    """The completed-agent rows in a session some agent row shows. A session is kept or dropped as
    a whole and by equality of identity, so a missing identity is held to the same test as any
    other; a request-attribute filter is never replayed against a completed record, which carries
    none of a request's attributes."""
    shown = {row.session_id for row in shown_rows}
    return tuple(row for row in completed if row.session_id in shown)


@dataclass(frozen=True)
class ReportResult:
    """What reading a directory's report came to: the report when `logs.jsonl` was read, and
    otherwise the failed read's state and the system's reason for it."""

    state: ReadState
    report: StreamReport | None = None
    reason: str | None = None


def read_report_result(
    reader: Reader,
    *,
    prefix: str | None = None,
    where: tuple[tuple[str, str], ...] = (),
    comparison: tuple[str, str, str] | None = None,
) -> ReportResult:
    """The report off `reader`'s directory with the state of the one `logs.jsonl` read behind it.
    `comparison` is `(ATTR, A, B)`. Raises `ValueError` for a prefix `check_prefix` refuses, before
    any file is read."""
    validate_prefix(prefix)
    from ka_telemetry import _stream_read  # see `Files.read_outcome`

    return _stream_read._read_report(reader, prefix=prefix, where=where, comparison=comparison)


def agent_session_matches(session_ids: tuple[str, ...], reader: Reader) -> tuple[str, ...]:
    """The distinct ids among `session_ids`, in first-asked order, that `ka-telemetry agents
    --where session.id=<id>` would show a row for: `logs.jsonl` read once, a line at a time, and
    every row of every asked session built as `agents` builds it. What `agents` reads past takes
    no asked session's place, what it leaves out takes no other session's place, and where it
    stops the answer is the one named below:

    - A `model` or a row key (`session.id`, `workflow.run_id`, `query_source`, `agent.name`)
      held as a list or an object is read past, as `agents` reads it past, on an asked session
      and on any other. A structured model contributes no model and a structured key no part of
      its row's key, so the session keeps its place. Text beside a number or a boolean in one
      row of an asked session is not read past.
    - A session `agents` leaves out is left out here, whether asked or not, and takes nothing
      from the others. The reasons are `agents`'s, and they include a row that holds text beside
      a number or a boolean, a figure of a row that cannot be added up, and finished row costs
      that cannot be added in the order `agents` ranks them (an intermediate overflow counts,
      even where a later negative cost would cancel it) or that add to a whole number too large
      for a float. An unasked one stops nothing, and an asked session beside it is judged as it
      is without it. An asked one is left out of the answer with all its rows, clean ones
      included, whatever order its records and the asked ids come in; every other asked session
      keeps its place and nothing is raised.
    - A single value too large for a float can stop `agents`, and then it stops `agents` for
      every session. The answer there is the one the lookup gave before lists and objects were
      read past: asked sessions kept, or a raised failure, with nothing added to it. On a stream
      holding such a value where `agents` finishes, the answer can still leave out a session
      `agents` shows.
    - The requests that name no session on the record are one group to `agents`, whichever
      resource names a session for them, and the group is judged as `agents` judges it, from
      all of its rows. A group `agents` leaves out takes away the sessions named only on the
      resource and nothing from a session named on its records; where `agents` finishes, the
      data failure that left it out is no failure of the lookup.

    No ids asked reads nothing; a stream that cannot be read answers `()`. Any other failure
    while reading, deciding or cleaning up raises, and no id comes back. Prints nothing and
    swallows nothing."""
    from ka_telemetry import _stream_read  # see `Files.read_outcome`

    return _stream_read._agent_session_matches(session_ids, reader)


def read_report(
    reader: Reader,
    *,
    prefix: str | None = None,
    where: tuple[tuple[str, str], ...] = (),
    comparison: tuple[str, str, str] | None = None,
) -> StreamReport | None:
    """The whole report off `reader`'s directory, or `None` when `logs.jsonl` could not be read —
    the one answer that means "no stream here", apart from a stream that is empty. `comparison`
    is `(ATTR, A, B)`. Raises `ValueError` for a prefix `check_prefix` refuses, before any file
    is read."""
    return read_report_result(reader, prefix=prefix, where=where, comparison=comparison).report


# ── Presenting it ────────────────────────────────────────────────────────────

# One statement about every cost a report shows: the text reports print it on a line of their own
# and the JSON reports carry it as `cost_estimate_note`. It covers a total, a mean and a difference
# as well as each figure Claude Code reported, so it does not say "as reported" of all of them.
COST_ESTIMATE_NOTE = (
    "Every cost here is an estimate: Claude Code's own, in US dollars as Claude Code reported it, "
    "or a total, mean or difference of those estimates. None is a bill."
)
COST_ESTIMATE_NOTE_MEMBER = "cost_estimate_note"

# The JSON member that counts the `metrics.jsonl` lines a report could not read. It stands first.
UNREADABLE_METRIC_LINES_MEMBER = "unreadable_metric_lines"

SKIPPED_LINES_MEMBER = "skipped_lines"

# What a report says when `metrics.jsonl` holds lines it could not read. `agents` already counts
# unreadable `logs.jsonl` lines at the start of its first line, so its extension says "also";
# `check` has no earlier count and says "skipped" alone. Both name the totals check the lines were
# left out of.
AGENTS_METRIC_COVERAGE = (
    "Unreadable lines in metrics.jsonl, also skipped and left out of the totals check: "
    "{count}."
)
CHECK_METRIC_COVERAGE = (
    "Unreadable lines in metrics.jsonl, skipped and left out of the totals check: {count}."
)
CHECK_LOGS_COVERAGE = (
    "Unreadable lines in logs.jsonl, skipped and left out of the totals check: {count}."
)

# What `agents` and `check` say after their no-stream line when nothing is at `logs.jsonl` in the
# directory: what the directory holds, and the two things to check with the command that sets each
# right. A directory can lack the file after receiving a great deal (deleting it is safe), so the
# first line states what was observed and does not claim that nothing was ever received. The JSON
# forms carry these same strings, the no-stream line left out.
NOTHING_RECEIVED_LINES = (
    "This directory holds no requests received from Claude Code yet.",
    "Check that Claude Code's telemetry is turned on: ka-telemetry turn-on writes the settings "
    "that turn it on.",
    "Check that the receiver is running and writing to {directory}: ka-telemetry receive runs it, "
    "and its --dir option sets the directory it writes to.",
)

# What `agents` and `check` say when something is at `logs.jsonl` and reading it fails: the system's
# own words for the failure, after what the tool was doing, and the one action true whatever the
# reason was. The JSON forms carry this statement and the reason on its own.
UNOPENABLE_STATEMENT = (
    "There is a logs.jsonl at {directory}, but ka-telemetry could not read it: {reason}. "
    "Run this command again once logs.jsonl can be read."
)

# What the totals block says when `metrics.jsonl` could not be read, and when it is not there. The
# two failed reads follow the shape of the `logs.jsonl` statements and add that no session was
# checked; the undetermined one claims neither presence nor absence, and its reason is the read's
# alone. The absence line stands above the existing heading and session lines, which say each
# session's possible causes, so it gives no next action. The words are `change_text.md`'s; the JSON
# forms carry the two failed statements and the reason on its own.
METRICS_UNOPENABLE_STATEMENT = (
    "There is a metrics.jsonl at {directory}, but ka-telemetry could not read it: {reason}. "
    "No session was checked in the totals check. "
    "Run this command again once metrics.jsonl can be read."
)
METRICS_UNDETERMINED_STATEMENT = (
    "In {directory}, ka-telemetry could not read metrics.jsonl: {reason}. "
    "It could not tell whether metrics.jsonl is there either. "
    "No session was checked in the totals check. "
    "Run this command again once ka-telemetry can read metrics.jsonl or tell that it is not there."
)
METRICS_ABSENT_LINE = (
    "No metrics.jsonl was found in {directory}, so no session has a cost metric to check against."
)

# The JSON member that states `metrics.jsonl`'s state. It stands directly after the unreadable
# `metrics.jsonl` line count, ahead of everything else.
METRICS_FILE_MEMBER = "metrics_file"

# What `agents` and `check` say when `logs.jsonl` could not be read and looking at its path failed
# too, so neither its presence nor its absence is known. The reason is the read's alone: the failed
# look keeps none of its own. The JSON forms carry this statement and the reason on its own.
UNDETERMINED_LOGS_STATEMENT = (
    "In {directory}, ka-telemetry could not read logs.jsonl: {reason}. "
    "It could not tell whether logs.jsonl is there either. "
    "Run this command again once ka-telemetry can read logs.jsonl or tell that it is not there."
)

# What the per-agent report says when a printed row shows an agent as `custom`: why it reads that
# way, and what lets a person tell such runs apart. It does not tell the reader to turn Claude
# Code's detailed tool logging on, which puts tool inputs into the files the receiver writes.
CUSTOM_AGENT_NAME = "custom"
CUSTOM_AGENT_EXPLANATION = (
    "Claude Code reports an agent you defined yourself as custom, and names it only when Claude "
    "Code's detailed tool logging is on. To tell such agents apart, label your runs with "
    "ka-telemetry turn-on --prefix PREFIX --label KEY=VALUE and read this report with --prefix "
    "PREFIX: rows from runs you labelled differently are shown apart."
)

# What a session line says after `no metric export` or `MISMATCH >1%`: the lead-in, then the
# session's own causes. The lead-in names who cannot tell them apart, so no cause reads as found.
CAUSES_LEAD_IN = "possible causes, which ka-telemetry cannot tell apart: "


def _parse_where(pairs: list[str] | None) -> tuple[tuple[str, str], ...]:
    parsed = []
    for pair in pairs or []:
        key, sep, value = pair.partition("=")
        if not sep:
            raise SystemExit(f"error: --where expects KEY=VALUE, got {pair!r}")
        parsed.append((key, value))
    return tuple(parsed)


def _shows_custom_agent(rows: tuple[AgentRow, ...], sub_rows: tuple[SubagentRow, ...]) -> bool:
    """Whether a row about to be printed names a `custom` agent, matched exactly and
    case-sensitively. Decided from the rows as presented — the agent rows `--where` narrowed and
    the Agent-tool rows it does not — never from the raw records."""
    return any(row.agent_name == CUSTOM_AGENT_NAME for row in rows) or any(
        sub_row.agent_type == CUSTOM_AGENT_NAME for sub_row in sub_rows
    )


def _row_label(row: AgentRow) -> str:
    return (
        f"session={row.session_id} workflow_run_id={row.workflow_run_id} "
        f"query_source={row.query_source} agent={row.agent_name}"
    )


def _causes_text(check: SessionMetricsCheck) -> str:
    """What follows a session line's marker: ` — `, the lead-in and the causes joined by `; `, or
    nothing for a session with none."""
    if not check.possible_causes:
        return ""
    return f" — {CAUSES_LEAD_IN}{'; '.join(check.possible_causes)}"


_FAILED_METRICS_STATEMENTS = {
    ReadState.UNOPENABLE: METRICS_UNOPENABLE_STATEMENT,
    ReadState.UNINSPECTABLE: METRICS_UNDETERMINED_STATEMENT,
}


def _metrics_failure(
    metrics_state: ReadState | None,
    metrics_reason: str | None,
    directory: Path | str | None,
) -> str | None:
    """The one statement for a `metrics.jsonl` that could not be read, or `None` for every other
    state. The text report prints it and the JSON `message` carries it, so both come from here."""
    template = _FAILED_METRICS_STATEMENTS.get(metrics_state)
    if template is None:
        return None
    return template.format(directory=_context_directory(directory), reason=metrics_reason)


def _context_directory(directory: Path | str | None) -> str:
    if directory is None:
        raise ValueError("a directory is needed to state a metrics.jsonl that was not read")
    return str(directory)


def _check_lines(
    checks: tuple[SessionMetricsCheck, ...] | None,
    *,
    metrics_state: ReadState | None = None,
    metrics_reason: str | None = None,
    directory: Path | str | None = None,
) -> list[str]:
    """The totals block, the one place it is worded, for `agents` and for `check` alike. With no
    `metrics_state` (a call that was told nothing about the file) it is one line saying why there
    is no check, or the heading and one line per session. Given the state: one statement when
    `metrics.jsonl` could not be read, the absence line above the heading and the sessions when it
    is not there, and the heading and sessions when it was read. A session the check cannot settle
    names its possible causes on its own line."""
    failure = _metrics_failure(metrics_state, metrics_reason, directory)
    if failure is not None:
        return [failure]
    lines: list[str] = []
    if metrics_state is ReadState.NOTHING_RECEIVED:
        lines.append(METRICS_ABSENT_LINE.format(directory=_context_directory(directory)))
        checks = checks or ()
    elif checks is None:
        return ["No metrics.jsonl found — totals check skipped."]
    lines.append("Totals check (claude_code.cost.usage vs summed cost_usd):")
    if not checks:
        lines.append("  No sessions to check.")
    for check in checks:
        log_figure = _marked(f"log_cost_usd={check.log_cost_usd:.6f}", check.invalid_log_cost_count)
        if check.metric_cost_usd is None:
            lines.append(
                f"  session={check.session_id}  {log_figure}  no metric export{_causes_text(check)}"
            )
            continue
        metric_figure = _marked(
            f"metric_cost_usd={check.metric_cost_usd:.6f}", check.invalid_metric_cost_count
        )
        verdict = "" if check.within_tolerance else f"  MISMATCH >1%{_causes_text(check)}"
        lines.append(f"  session={check.session_id}  {log_figure}  {metric_figure}{verdict}")
    return lines


def render_checks(
    checks: tuple[SessionMetricsCheck, ...] | None,
    *,
    skipped_metric_lines: int = 0,
    skipped_lines: int | None = None,
    metrics_state: ReadState | None = None,
    metrics_reason: str | None = None,
    directory: Path | str | None = None,
) -> str:
    """The totals block as text, ending in one newline — what `check` prints, and the block
    inside what `agents` prints — framed, as the block itself never is: led by a line stating the
    unreadable `metrics.jsonl` lines when there are any, then one stating the unreadable
    `logs.jsonl` lines when `skipped_lines` is given and not 0, and followed, when it shows at
    least one session, by the cost marking. `metrics_state`, `metrics_reason` and `directory` say
    what reading `metrics.jsonl` came to; the commands always give them, and a call that omits
    them prints what it always has."""
    lines = _check_lines(
        checks, metrics_state=metrics_state, metrics_reason=metrics_reason, directory=directory
    )
    if skipped_lines:
        lines.insert(0, CHECK_LOGS_COVERAGE.format(count=skipped_lines))
    if skipped_metric_lines:
        lines.insert(0, CHECK_METRIC_COVERAGE.format(count=skipped_metric_lines))
    if checks:
        lines.append(COST_ESTIMATE_NOTE)
    return "\n".join(lines) + "\n"


def _check_payload(check: SessionMetricsCheck) -> dict[str, Any]:
    """One session's `metrics_check` entry: the five legacy members, then, only when the session
    left a value out, `invalid_values` with the count of each figure that did, log before metric."""
    entry: dict[str, Any] = {
        "session_id": check.session_id,
        "log_cost_usd": check.log_cost_usd,
        "metric_cost_usd": check.metric_cost_usd,
        "within_tolerance": check.within_tolerance,
        "possible_causes": list(check.possible_causes),
    }
    invalid: dict[str, int] = {}
    if check.invalid_log_cost_count:
        invalid["log_cost_usd"] = check.invalid_log_cost_count
    if check.invalid_metric_cost_count:
        invalid["metric_cost_usd"] = check.invalid_metric_cost_count
    if invalid:
        entry[INVALID_VALUES_MEMBER] = invalid
    return entry


def _checks_payload(checks: tuple[SessionMetricsCheck, ...] | None) -> list[dict[str, Any]] | None:
    if checks is None:
        return None
    return [_check_payload(check) for check in checks]


def _metrics_file_member(
    metrics_state: ReadState | None,
    metrics_reason: str | None,
    directory: Path | str | None,
) -> dict[str, Any] | None:
    """`metrics_file`: the state alone for a file that was read or is absent, and for the two
    failed reads the state, the system's reason and the statement the text report prints. `None`
    for a call that was given no state."""
    if metrics_state is None:
        return None
    member: dict[str, Any] = {"state": metrics_state.value}
    failure = _metrics_failure(metrics_state, metrics_reason, directory)
    if failure is not None:
        member["reason"] = metrics_reason
        member["message"] = failure
    return member


def _with_leading_members(
    payload: dict[str, Any],
    skipped_metric_lines: int | None,
    metrics_file: dict[str, Any] | None,
    skipped_lines: int | None = None,
) -> dict[str, Any]:
    """`payload` led by the unreadable-`metrics.jsonl`-line count when one is given — `0` included
    — then by `metrics_file`, then by the unreadable-`logs.jsonl`-line count, each when it is
    given, and `payload` itself when none is, so a direct renderer call keeps its old output."""
    leading: dict[str, Any] = {}
    if skipped_metric_lines is not None:
        leading[UNREADABLE_METRIC_LINES_MEMBER] = skipped_metric_lines
    if metrics_file is not None:
        leading[METRICS_FILE_MEMBER] = metrics_file
    if skipped_lines is not None:
        leading[SKIPPED_LINES_MEMBER] = skipped_lines
    return {**leading, **payload}


def render_checks_json(
    checks: tuple[SessionMetricsCheck, ...] | None,
    *,
    skipped_metric_lines: int | None = None,
    skipped_lines: int | None = None,
    metrics_state: ReadState | None = None,
    metrics_reason: str | None = None,
    directory: Path | str | None = None,
) -> str:
    """The totals block as JSON — what `check --json` prints, and the `metrics_check` value
    inside what `agents --json` prints. A non-empty check carries the cost marking after it; an
    absent or empty one shows no cost and keeps the bare payload. `skipped_metric_lines`, when
    given, is the first member, `metrics_file` the one after it, and `skipped_lines` the one after
    that; the commands always give all three. A `metrics.jsonl` that could not be read has no
    `metrics_check` member: no session was checked, which `null` would not say."""
    payload: dict[str, Any] = {}
    if metrics_state not in _FAILED_METRICS_STATEMENTS:
        payload["metrics_check"] = _checks_payload(checks)
    if checks:
        payload[COST_ESTIMATE_NOTE_MEMBER] = COST_ESTIMATE_NOTE
    metrics_file = _metrics_file_member(metrics_state, metrics_reason, directory)
    return json.dumps(
        _with_leading_members(payload, skipped_metric_lines, metrics_file, skipped_lines),
        indent=2,
    )


# The row's second text line: each figure's label in the report, and the row field it prints.
_SECOND_LINE_FIGURES = (
    ("input", "input_tokens"),
    ("output", "output_tokens"),
    ("cache_read", "cache_read_tokens"),
    ("cache_creation", "cache_creation_tokens"),
    ("duration_ms", "duration_ms"),
)

# A `--compare` side's text figures: each summed field's label in the report, in `SUMMED_FIELDS`
# order.
_COMPARE_LABELS = (
    ("input", "input_tokens"),
    ("output", "output_tokens"),
    ("cache_read", "cache_read_tokens"),
    ("cache_creation", "cache_creation_tokens"),
    ("cost_usd", "cost_usd"),
    ("duration_ms", "duration_ms"),
)

INVALID_VALUES_MEMBER = "invalid_values"
TOTAL_COST_INVALID_KEY = "total_cost_usd"


def _positive_counts(invalid_values: dict[str, int]) -> dict[str, int]:
    """The positive counts of `invalid_values`, one per summed field, in `SUMMED_FIELDS` order
    whatever order they were put in."""
    return {
        name: invalid_values[name] for name in SUMMED_FIELDS if invalid_values.get(name, 0) >= 1
    }


def _marked(figure: str, count: int) -> str:
    """`figure` as the text report shows it: followed by one space and `(invalid: count)` when
    `count` is 1 or more, and unchanged — no mark, no extra line — when it is 0."""
    return f"{figure} (invalid: {count})" if count else figure


def _total_cost_invalid(rows: tuple[AgentRow, ...]) -> int:
    """How many cost values the shown rows left out, in all: the sum of their `cost_usd` counts."""
    return sum(row.invalid_values.get("cost_usd", 0) for row in rows)


# What names a figure group `agents` could not add up and left out: the report total, a
# `--compare` side's figures, and a side's figures with `cost_usd` among them. Whole sentences, as
# the lines that name a session left out are.
_NOT_ADDED_UP = (
    "The total cost_usd of the rows is left out of this report: "
    "ka-telemetry could not add up their cost_usd values.",
    "The {figures} figures of --compare side {side} are left out of this report: "
    "ka-telemetry could not add up the side's {figures} values.",
    "The {figures} figures of --compare side {side} are left out of this report, and so are the "
    "{b} - {a} and {b} / {a} lines: ka-telemetry could not add up the side's {figures} values.",
)


def _report_total(
    ordered: tuple[AgentRow, ...], *, omit: bool, printed_as_text: bool
) -> int | float | None:
    """The rows' cost, added in the order the report lists them. With `omit`, `None` when it
    cannot be added up (the addition fails, or in text the whole number cannot be printed as a
    float); only those two failures are read as that, and any other propagates."""
    if not omit:
        return _total(r.cost_usd for r in ordered)
    try:
        total = _total(r.cost_usd for r in ordered)
        if printed_as_text:
            format(total, ".6f")
    except (OverflowError, ValueError):
        return None
    return total


def _not_added_up_groups(
    total_left_out: bool, compare_result: CompareResult | None
) -> list[tuple[str | None, tuple[str, ...]]]:
    """The figure groups left out, in the order they are named: the report total (side `None`),
    then side A, then side B, each side's figures in `SUMMED_FIELDS` order. Taken by position, so
    two sides with one value are two groups."""
    groups: list[tuple[str | None, tuple[str, ...]]] = []
    if total_left_out:
        groups.append((None, ("cost_usd",)))
    if compare_result is not None:
        for group, value in (
            (compare_result.a, compare_result.a_value),
            (compare_result.b, compare_result.b_value),
        ):
            if group is None:
                continue
            figures = tuple(n for n in SUMMED_FIELDS if getattr(group.totals, n) is None)
            if figures:
                groups.append((value, figures))
    return groups


def _not_added_up_notice(
    side: str | None, figures: tuple[str, ...], compare_result: CompareResult | None
) -> str:
    """The one line that names a figure group left out, by the sentence for its kind."""
    if side is None:
        return _NOT_ADDED_UP[0]
    assert compare_result is not None
    labels = ", ".join(_FIGURE_LABELS.get(name, name) for name in figures)
    return _NOT_ADDED_UP[2 if "cost_usd" in figures else 1].format(
        figures=labels, side=side, a=compare_result.a_value, b=compare_result.b_value
    )


def render(
    rows: tuple[AgentRow, ...],
    sub_rows: tuple[SubagentRow, ...],
    checks: tuple[SessionMetricsCheck, ...] | None,
    skipped_lines: int,
    compare_result: CompareResult | None,
    *,
    prefix: str | None = None,
    skipped_metric_lines: int = 0,
    subagents_filtered_out: bool = False,
    metrics_state: ReadState | None = None,
    metrics_reason: str | None = None,
    directory: Path | str | None = None,
    omit_unaddable_totals: bool = False,
) -> str:
    """The human table — agent rows led by `cost_usd`, highest first, with the total stated;
    the Agent-tool agent count, always carrying `SUBAGENT_COVERAGE_NOTE`; the totals check, or a
    stated reason it did not run; and, when asked for, the `--compare` block. Every section
    states its own absence in words rather than rendering an empty table. A row that carries
    labels gets one more line, headed by the chosen `prefix`. A figure whose row left out values
    that were not numbers is followed by ` (invalid: n)` on its own line, as is the total cost line
    by the sum of the rows' cost counts; a count of zero adds nothing. Unreadable `metrics.jsonl`
    lines, when there are any, are stated at the end of the first line, after the unchanged
    `logs.jsonl` count. With `subagents_filtered_out`, an empty completed-agents section says a
    `--where` left nothing in it, rather than that nothing was read. `metrics_state`,
    `metrics_reason` and `directory` say what reading `metrics.jsonl` came to, as `render_checks`
    takes them. With `omit_unaddable_totals`, a `--compare` figure that is `None` is left out of
    the lines that show it, and so are the lines that depend on a side's cost; without it such a
    figure raises, as it always has. It also leaves out the `Total cost_usd:` line when the rows'
    cost cannot be added up, and names each figure group left out in a line directly after the
    first."""
    validate_prefix(prefix)
    ordered = _by_cost(rows)
    total_cost = _report_total(ordered, omit=omit_unaddable_totals, printed_as_text=True)
    total_cost_invalid = _total_cost_invalid(ordered)

    first = f"{len(ordered)} agent row(s), {skipped_lines} unreadable line(s) skipped."
    if skipped_metric_lines:
        first += " " + AGENTS_METRIC_COVERAGE.format(count=skipped_metric_lines)
    lines: list[str] = [first]
    if omit_unaddable_totals:
        for side, figures in _not_added_up_groups(total_cost is None, compare_result):
            lines.append(_not_added_up_notice(side, figures, compare_result))
    for row in ordered:
        lines.append(
            f"  {_row_label(row)}  requests={row.request_count}  "
            f"models={','.join(row.models) or '(none)'}  "
            + _marked(f"cost_usd={row.cost_usd:.6f}", row.invalid_values.get("cost_usd", 0))
        )
        lines.append(
            "    "
            + " ".join(
                _marked(
                    f"{label}={getattr(row, field_name)}",
                    row.invalid_values.get(field_name, 0),
                )
                for label, field_name in _SECOND_LINE_FIGURES
            )
        )
        if prefix is not None and row.labels:
            label_text = ", ".join(f"{k}={v}" for k, v in sorted(row.labels.items()))
            lines.append(f"    {prefix}: {label_text}")
    if total_cost is not None:
        lines.append(_marked(f"Total cost_usd: {total_cost:.6f}", total_cost_invalid))
    lines.append(COST_ESTIMATE_NOTE)
    if _shows_custom_agent(ordered, sub_rows):
        lines.append(CUSTOM_AGENT_EXPLANATION)
    lines.append("")

    lines.append(SUBAGENT_COVERAGE_NOTE)
    if not sub_rows:
        lines.append(
            SUBAGENTS_FILTERED_OUT_LINE if subagents_filtered_out else NO_SUBAGENT_RECORDS_LINE
        )
    for sub_row in sub_rows:
        duration = _marked(f"duration_ms={sub_row.duration_ms}", sub_row.invalid_duration_ms_count)
        tool_uses = _marked(
            f"total_tool_uses={sub_row.total_tool_uses}", sub_row.invalid_total_tool_uses_count
        )
        lines.append(
            f"  session={sub_row.session_id} agent_type={sub_row.agent_type} "
            f"count={sub_row.count} {duration} {tool_uses}"
        )
    lines.append("")

    lines.extend(
        _check_lines(
            checks, metrics_state=metrics_state, metrics_reason=metrics_reason, directory=directory
        )
    )
    lines.append("")

    if compare_result is not None:
        lines.extend(_render_compare(compare_result, omit_unaddable_totals))

    return "\n".join(lines).rstrip() + "\n"


def _compare_figures_text(
    figures: CompareTotals, invalid_values: dict[str, int], omit_unaddable: bool
) -> str:
    """The four token classes, `cost_usd` and `duration_ms` on one line — a summed count prints
    as the integer it is, a per-run mean to two places, and cost to six, as everywhere else. A
    figure whose side counts invalid values for it is followed by that count. A figure that is
    `None` is left out, with its count, when `omit_unaddable`, and the others keep their order,
    one space apart; otherwise it raises."""

    def count(value: int | float) -> str:
        return str(value) if isinstance(value, int) else f"{value:.2f}"

    items = []
    for label, name in _COMPARE_LABELS:
        value = getattr(figures, name)
        if value is None and omit_unaddable:
            continue
        shown = f"{value:.6f}" if name == "cost_usd" else count(value)
        items.append(_marked(f"{label}={shown}", invalid_values.get(name, 0)))
    return " ".join(items)


def _render_compare(result: CompareResult, omit_unaddable: bool) -> list[str]:
    lines = [f"--compare {result.attr} {result.a_value} {result.b_value}:"]
    cost_left_out = False
    for group, label in ((result.a, result.a_value), (result.b, result.b_value)):
        if group is None:
            lines.append(f"  {label}: no runs")
            continue
        side_cost_left_out = omit_unaddable and (
            group.totals.cost_usd is None or group.mean_cost_per_run is None
        )
        cost_left_out = cost_left_out or side_cost_left_out
        first = f"  {label}: runs={group.run_count}"
        if not side_cost_left_out:
            cost_invalid = group.invalid_values.get("cost_usd", 0)
            first += (
                "  "
                + _marked(f"mean_cost_per_run={group.mean_cost_per_run:.6f}", cost_invalid)
                + "  "
                + _marked(f"total_cost_usd={group.totals.cost_usd:.6f}", cost_invalid)
            )
        lines.append(first)
        for heading, figures in (("totals: ", group.totals), ("per run:", group.mean_per_run)):
            shown = _compare_figures_text(figures, group.invalid_values, omit_unaddable)
            lines.append(f"    {heading} {shown}")
    if result.diff is not None and not cost_left_out:
        lines.append(f"  {result.b_value} - {result.a_value} = {result.diff:.6f}")
        if result.ratio is not None:
            lines.append(f"  {result.b_value} / {result.a_value} = {result.ratio:.6f}")
        else:
            lines.append(f"  {result.b_value} / {result.a_value}: ratio undefined (zero mean)")
    return lines


def _compare_group_json(
    group: CompareGroup | None, omit_unaddable: bool
) -> dict[str, Any] | None:
    """One `--compare` side keyed for `--json` — the figures the table prints, or `None` for a
    value that matched no runs. A figure that is `None` prints as `null` with its member kept
    when `omit_unaddable`, and raises otherwise. `invalid_values` comes last, only when a count
    is positive."""
    if group is None:
        return None
    if not omit_unaddable and None in (
        *(getattr(group.totals, name) for name in SUMMED_FIELDS),
        *(getattr(group.mean_per_run, name) for name in SUMMED_FIELDS),
        group.mean_cost_per_run,
    ):
        raise TypeError("a figure that could not be added up is only left out with omit_unaddable")
    side: dict[str, Any] = {
        "run_count": group.run_count,
        "mean_cost_per_run": group.mean_cost_per_run,
        "total_cost_usd": group.totals.cost_usd,
        "totals": asdict(group.totals),
        "mean_per_run": asdict(group.mean_per_run),
    }
    counts = _positive_counts(group.invalid_values)
    if counts:
        side[INVALID_VALUES_MEMBER] = counts
    return side


def _row_json(row: AgentRow, prefix: str | None) -> dict[str, Any]:
    """One row keyed for `--json`. With a prefix, its labels sit under that prefix as the key,
    between `agent_name` and `models` — never under a fixed name of this module's own."""
    entry: dict[str, Any] = {
        "session_id": row.session_id,
        "workflow_run_id": row.workflow_run_id,
        "query_source": row.query_source,
        "agent_name": row.agent_name,
    }
    if prefix is not None:
        entry[prefix] = row.labels
    entry.update(
        {
            "models": list(row.models),
            "request_count": row.request_count,
            "input_tokens": row.input_tokens,
            "output_tokens": row.output_tokens,
            "cache_read_tokens": row.cache_read_tokens,
            "cache_creation_tokens": row.cache_creation_tokens,
            "cost_usd": row.cost_usd,
            "duration_ms": row.duration_ms,
        }
    )
    counts = _positive_counts(row.invalid_values)
    if counts:
        entry[INVALID_VALUES_MEMBER] = counts
    return entry


def _subagent_row_json(row: SubagentRow) -> dict[str, Any]:
    """One Agent-tool agents row keyed for `--json`: its five members, then `invalid_values` last
    when at least one of its two counts is positive, holding the positive counts in field order."""
    entry: dict[str, Any] = {
        "session_id": row.session_id,
        "agent_type": row.agent_type,
        "count": row.count,
        "duration_ms": row.duration_ms,
        "total_tool_uses": row.total_tool_uses,
    }
    counts = {
        name: count
        for name, count in (
            ("duration_ms", row.invalid_duration_ms_count),
            ("total_tool_uses", row.invalid_total_tool_uses_count),
        )
        if count >= 1
    }
    if counts:
        entry[INVALID_VALUES_MEMBER] = counts
    return entry


def render_json(
    rows: tuple[AgentRow, ...],
    sub_rows: tuple[SubagentRow, ...],
    checks: tuple[SessionMetricsCheck, ...] | None,
    skipped_lines: int,
    compare_result: CompareResult | None,
    *,
    prefix: str | None = None,
    skipped_metric_lines: int | None = None,
    metrics_state: ReadState | None = None,
    metrics_reason: str | None = None,
    directory: Path | str | None = None,
    omit_unaddable_totals: bool = False,
) -> str:
    """The machine rows — the same figures `render` prints, keyed rather than columned, and the
    cost marking as the last member. A row that left out values that were not numbers ends with an
    `invalid_values` member of per-figure counts, and the document carries `invalid_values` with
    `total_cost_usd` straight after `total_cost_usd`; neither member exists at a count of zero.
    `skipped_metric_lines`, when given, is the first member and `metrics_file` the one after
    it; the commands always give both, as `render_checks_json` takes them. A `metrics.jsonl`
    that could not be read leaves out `metrics_check`. With `omit_unaddable_totals`, a `--compare`
    figure that is `None` prints as `null`, its member kept; without it such a figure raises. It
    also prints the rows' `total_cost_usd` as `null` when it cannot be added up, and names each
    figure group left out in a `totals_not_added_up` member directly after `skipped_lines`."""
    validate_prefix(prefix)
    ordered = _by_cost(rows)
    total_cost = _report_total(ordered, omit=omit_unaddable_totals, printed_as_text=False)
    payload: dict[str, Any] = {"skipped_lines": skipped_lines}
    groups = []
    if omit_unaddable_totals:
        groups = _not_added_up_groups(total_cost is None, compare_result)
    if groups:
        payload["totals_not_added_up"] = [
            {"compare_side": side, "figures_not_added_up": list(figures)}
            for side, figures in groups
        ]
    payload["total_cost_usd"] = total_cost
    total_cost_invalid = _total_cost_invalid(ordered)
    if total_cost_invalid:
        payload[INVALID_VALUES_MEMBER] = {TOTAL_COST_INVALID_KEY: total_cost_invalid}
    payload |= {
        "rows": [_row_json(row, prefix) for row in ordered],
        "subagent_coverage_note": SUBAGENT_COVERAGE_NOTE,
        "subagent_rows": [_subagent_row_json(row) for row in sub_rows],
    }
    if metrics_state not in _FAILED_METRICS_STATEMENTS:
        payload["metrics_check"] = _checks_payload(checks)
    if compare_result is not None:
        payload["compare"] = {
            "attr": compare_result.attr,
            "a_value": compare_result.a_value,
            "b_value": compare_result.b_value,
            "a": _compare_group_json(compare_result.a, omit_unaddable_totals),
            "b": _compare_group_json(compare_result.b, omit_unaddable_totals),
            "diff": compare_result.diff,
            "ratio": compare_result.ratio,
        }
    payload[COST_ESTIMATE_NOTE_MEMBER] = COST_ESTIMATE_NOTE
    metrics_file = _metrics_file_member(metrics_state, metrics_reason, directory)
    return json.dumps(_with_leading_members(payload, skipped_metric_lines, metrics_file), indent=2)


# ── The two commands ─────────────────────────────────────────────────────────

_DIR_HELP = (
    "the directory the receiver writes to, holding logs.jsonl and metrics.jsonl "
    "(default: ~/.ka-telemetry)"
)

_PREFIX_REFUSALS = {
    PrefixProblem.EMPTY: lambda prefix: (
        "--prefix is empty; give the text your label keys start with, without the dot after "
        "it — for labels such as team.run_id, use --prefix team"
    ),
    PrefixProblem.TRAILING_DOT: lambda prefix: (
        f"--prefix {prefix!r} ends with a dot; give it without the dot — for labels such as "
        "team.run_id, use --prefix team"
    ),
    PrefixProblem.ROW_KEY: lambda prefix: (
        f"--prefix {prefix!r} is also the name of a field in each row of the --json output, so "
        "labels under it cannot be shown; use --where to select requests by those attributes "
        "instead"
    ),
}

# `agents` alone refuses this prefix: only a row that left out an invalid value carries the member,
# so the shared row-key refusal ("a field in each row") would not be true of it, and setup, which
# shares `check_prefix`, keeps accepting it.
_INVALID_VALUES_PREFIX_REFUSAL = (
    "--prefix 'invalid_values' is also the name of a field the --json output adds to a row that "
    "left out an invalid value, so labels under it cannot be shown; use --where to select "
    "requests by those attributes instead"
)


class _CommandParser(argparse.ArgumentParser):
    """The parser a `ka-telemetry` command builds: an option may not be abbreviated, and a
    usage error ends with the next step to take, on its own last line. The stream modules import
    nothing from each other or from the transcript readers, so each builds this itself."""

    def __init__(self, *, next_step: str, **kwargs) -> None:
        super().__init__(allow_abbrev=False, **kwargs)
        self._next_step = next_step

    def error(self, message: str) -> None:
        self.print_usage(sys.stderr)
        self.exit(2, f"{self.prog}: error: {message}\n{self._next_step}\n")


def _agents_parser() -> _CommandParser:
    parser = _CommandParser(
        prog="ka-telemetry agents",
        next_step="Run `ka-telemetry agents --help` to see what it accepts.",
        description=(
            "Reports the tokens, cost and duration of each agent, read from the files the "
            "receiver writes. Each row is one session, workflow run, query source and agent, "
            "highest cost first, with its requests, its models, its cost and the four token "
            "classes (input, output, cache_read, cache_creation), which are never added "
            "together. Every cost in it comes from the cost_usd Claude Code reported with each "
            "request. Under the rows come the Agent-tool agents Claude Code reported as "
            "completed, then the totals check that ka-telemetry check prints, for the sessions "
            "the rows show."
        ),
    )
    parser.add_argument("--dir", metavar="DIR", help=_DIR_HELP)
    parser.add_argument(
        "--prefix",
        metavar="PREFIX",
        help="read every attribute whose key starts with PREFIX and a dot, such as "
        "PREFIX.run_id, as one of your labels: rows that differ in a label are shown apart, "
        "each row lists its labels, and --compare counts a run as one PREFIX.run_id value, or "
        "as one session where a request has none. Without this flag, no attribute is a label.",
    )
    parser.add_argument(
        "--where",
        action="append",
        metavar="KEY=VALUE",
        help="keep only the requests whose attribute KEY equals VALUE, looked up on the "
        "request first and its resource second; repeat the flag to require every pair",
    )
    parser.add_argument(
        "--compare",
        nargs=3,
        metavar=("ATTR", "A", "B"),
        help="compare the requests whose attribute ATTR is A with those whose ATTR is B: runs, "
        "totals and mean per run for each, then B minus A and B divided by A of the mean cost "
        "per run. A request without ATTR counts as having the value None.",
    )
    parser.add_argument(
        "--json", action="store_true", help="print the report as JSON instead of a table"
    )
    return parser


def _check_parser() -> _CommandParser:
    parser = _CommandParser(
        prog="ka-telemetry check",
        next_step="Run `ka-telemetry check --help` to see what it accepts.",
        description=(
            "Prints the totals check for each session that has at least one request in the "
            "files the receiver writes: the cost_usd Claude Code reported with each request, "
            "added up, against Claude Code's claude_code.cost.usage metric, added up over every "
            "export. A session whose two costs differ by more than 1% of the request total (of "
            "the metric total, when the request total is 0) is marked MISMATCH >1%, and a "
            "session with no data point in that metric is marked no metric export. Neither is "
            "an error: the command exits 0."
        ),
    )
    parser.add_argument("--dir", metavar="DIR", help=_DIR_HELP)
    parser.add_argument(
        "--json", action="store_true", help="print the check as JSON instead of a table"
    )
    return parser


def _no_stream_line(reader: Reader) -> str:
    return f"No stream at {reader.directory} — no {LOGS_FILE} there."


def _unread_state_payload(reader: Reader, result: ReportResult) -> dict[str, Any]:
    """The document for a directory whose `logs.jsonl` could not be read, for each of the three
    states that name themselves — the one source both commands, and both forms, draw their words
    from."""
    directory = str(reader.directory)
    payload: dict[str, Any] = {"state": result.state.value, "directory": directory}
    if result.state is ReadState.NOTHING_RECEIVED:
        statement, *checks = (line.format(directory=directory) for line in NOTHING_RECEIVED_LINES)
        payload["message"] = statement
        payload["checks"] = checks
    else:
        template = (
            UNOPENABLE_STATEMENT
            if result.state is ReadState.UNOPENABLE
            else UNDETERMINED_LOGS_STATEMENT
        )
        payload["message"] = template.format(directory=directory, reason=result.reason)
        payload["reason"] = result.reason
    return payload


def _print_unread_state(reader: Reader, result: ReportResult, *, as_json: bool) -> None:
    """What a command prints when `logs.jsonl` could not be read: the document in `--json`, and in
    text the same statement, led by the no-stream line only where nothing is at the path."""
    payload = _unread_state_payload(reader, result)
    if as_json:
        print(json.dumps(payload, indent=2))
    elif result.state is ReadState.NOTHING_RECEIVED:
        print("\n".join([_no_stream_line(reader), payload["message"], *payload["checks"]]))
    else:
        print(payload["message"])


# What names a session left out of a command's output, shared by `agents` and `check`. Each command
# has its own whole sentences, for the three reasons: figures only, models only, both. A sentence
# is never built from a noun phrase swapped in at run time.
_FIGURE_LABELS = {
    "input_tokens": "input",
    "output_tokens": "output",
    "cache_read_tokens": "cache_read",
    "cache_creation_tokens": "cache_creation",
}
_AGENTS_LEFT_OUT = (
    "Session {session}'s requests are left out of this report: "
    "ka-telemetry could not add up their {figures} values.",
    "Session {session}'s requests are left out of this report: "
    "some of their models are text and some are not, so ka-telemetry could not compare them.",
    "Session {session}'s requests are left out of this report: "
    "ka-telemetry could not add up their {figures} values, and some of their "
    "models are text and some are not, so it could not compare the models.",
)
_CHECK_LEFT_OUT = (
    "Session {session}'s requests are left out of the totals check: "
    "ka-telemetry could not add up their {figures} values.",
    "Session {session}'s requests are left out of the totals check: "
    "some of their models are text and some are not, so ka-telemetry could not compare them.",
    "Session {session}'s requests are left out of the totals check: "
    "ka-telemetry could not add up their {figures} values, and some of their "
    "models are text and some are not, so it could not compare the models.",
)


def _left_out_notice(item: Any, sentences: tuple[str, str, str]) -> str:
    """The one line that names a session left out, and why: the sentence of `sentences` for the
    reasons `item` (a `_stream_read._LeftOut`) holds — figures only, models only, or both."""
    figures = ", ".join(_FIGURE_LABELS.get(name, name) for name in item.figures_not_added_up)
    if not item.models_not_compared:
        sentence = sentences[0]
    elif not item.figures_not_added_up:
        sentence = sentences[1]
    else:
        sentence = sentences[2]
    return sentence.format(session=item.session_id, figures=figures)


def _left_out_entry(item: Any) -> dict[str, Any]:
    """The `left_out_sessions` entry for one session left out, native `session_id` and all."""
    return {
        "session_id": item.session_id,
        "figures_not_added_up": list(item.figures_not_added_up),
        "models_not_compared": item.models_not_compared,
    }


def main(argv: list[str] | None = None) -> int:
    """`ka-telemetry agents`: the per-agent report. A usage error exits 2, and a `--where` with no
    `=` exits 1 — both before the directory is looked at, so they hold with or without a stream."""
    parser = _agents_parser()
    args = parser.parse_args(argv)
    problem = check_prefix(args.prefix)
    if problem is not None:
        parser.error(_PREFIX_REFUSALS[problem](args.prefix))
    if args.prefix == INVALID_VALUES_MEMBER:
        parser.error(_INVALID_VALUES_PREFIX_REFUSAL)
    where = _parse_where(args.where)

    from ka_telemetry._stream_read import _agents_read, _LeftOut, _ModelPolicy

    reader = build_reader(args.dir)
    comparison = tuple(args.compare) if args.compare else None
    policy = _ModelPolicy.AGENTS_JSON if args.json else _ModelPolicy.AGENTS_TEXT

    def printed(report: StreamReport, *, omit_unaddable_totals: bool = False) -> str:
        """The report as the person is shown it, whole: nothing is written until it is built. With
        `omit_unaddable_totals`, a figure across sessions that could not be added up is left out
        and named."""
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
            "directory": reader.directory,
        }
        if args.json:
            return render_json(
                *shown,
                prefix=args.prefix,
                skipped_metric_lines=report.skipped_metric_lines,
                omit_unaddable_totals=omit_unaddable_totals,
                **metrics_file,
            )
        return render(
            *shown,
            prefix=args.prefix,
            skipped_metric_lines=report.skipped_metric_lines,
            subagents_filtered_out=report.subagents_filtered_out,
            omit_unaddable_totals=omit_unaddable_totals,
            **metrics_file,
        )

    def with_left_out(output: str, left_out: list[_LeftOut]) -> str:
        """`output` with the sessions left out named: lines directly under the first line in text,
        a `left_out_sessions` member directly after `skipped_lines` in `--json`."""
        if not args.json:
            first, _, rest = output.partition("\n")
            lines = "".join(f"{_left_out_notice(item, _AGENTS_LEFT_OUT)}\n" for item in left_out)
            return first + "\n" + lines + rest
        members = json.loads(output)
        keys = list(members)
        position = keys.index("skipped_lines") + 1
        named = [_left_out_entry(item) for item in left_out]
        return json.dumps(
            {
                **{key: members[key] for key in keys[:position]},
                "left_out_sessions": named,
                **{key: members[key] for key in keys[position:]},
            },
            indent=2,
        )

    def with_models_not_used(output: str, sessions: tuple, after_lines: int) -> str:
        """`output` with the sessions whose models could not be used named, each by the published
        sentence with the session as its only placeholder: lines after the first `after_lines`
        lines in text (the first line and the left-out lines), a `models_not_used` member directly
        after `left_out_sessions` when that is present, otherwise after `skipped_lines`, in
        `--json`. No model value is printed. The sentence and this composition stay local to the
        entry point, so the module gains no name."""
        if args.json:
            members = json.loads(output)
            keys = list(members)
            after = "left_out_sessions" if "left_out_sessions" in members else "skipped_lines"
            position = keys.index(after) + 1
            return json.dumps(
                {
                    **{key: members[key] for key in keys[:position]},
                    "models_not_used": [{"session_id": session} for session in sessions],
                    **{key: members[key] for key in keys[position:]},
                },
                indent=2,
            )
        sentence = (
            "Session {session}'s requests are counted in this report, but some of their models "
            "are not text, so ka-telemetry could not use those models and does not list them."
        )
        lines = output.splitlines(keepends=True)
        notices = [f"{sentence.format(session=session)}\n" for session in sessions]
        return "".join([*lines[:after_lines], *notices, *lines[after_lines:]])

    def with_row_keys_not_used(output: str, keys: tuple[str, ...], after_lines: int) -> str:
        """`output` with the row keys ka-telemetry could not use named: one line after the first
        `after_lines` lines in text (the first line, the left-out lines and the model lines), a
        `row_keys_not_used` member directly after `models_not_used`, else `left_out_sessions`, else
        `skipped_lines`, in `--json`. The words are `change_text.md`'s, and no value is printed."""
        if args.json:
            members = json.loads(output)
            names = list(members)
            after = next(
                name
                for name in ("models_not_used", "left_out_sessions", "skipped_lines")
                if name in members
            )
            position = names.index(after) + 1
            return json.dumps(
                {
                    **{name: members[name] for name in names[:position]},
                    "row_keys_not_used": [{"key": key} for key in keys],
                    **{name: members[name] for name in names[position:]},
                },
                indent=2,
            )
        sentence = (
            "ka-telemetry could not use some requests' {keys}, because those values are lists or "
            "objects rather than text; it counts those requests as if those values were absent."
        )
        lines = output.splitlines(keepends=True)
        notice = sentence.format(keys=", ".join(keys))
        return "".join([*lines[:after_lines], f"{notice}\n", *lines[after_lines:]])

    def with_group_keys_not_used(
        output: str,
        labels: tuple[str, ...],
        subagent_keys: tuple[str, ...],
        metric_keys: tuple[str, ...],
        after_lines: int,
    ) -> str:
        """`output` with the labels, subagent keys and metric session ka-telemetry could not use
        named: one line each after the first `after_lines` lines in text, and a member each
        directly after the last of `skipped_lines`, `left_out_sessions`, `models_not_used` and
        `row_keys_not_used` that is present, in the order labels, subagent keys, metric session, in
        `--json`. An empty place adds nothing. The words are `change_text.md`'s, and no value is
        printed."""
        if args.json:
            members = json.loads(output)
            names = list(members)
            after = [
                name
                for name in (
                    "skipped_lines",
                    "left_out_sessions",
                    "models_not_used",
                    "row_keys_not_used",
                )
                if name in members
            ][-1]
            position = names.index(after) + 1
            added = {
                name: [{"key": key} for key in keys]
                for name, keys in (
                    ("labels_not_used", labels),
                    ("subagent_keys_not_used", subagent_keys),
                    ("metric_keys_not_used", metric_keys),
                )
                if keys
            }
            return json.dumps(
                {
                    **{name: members[name] for name in names[:position]},
                    **added,
                    **{name: members[name] for name in names[position:]},
                },
                indent=2,
            )
        label_sentence = (
            "ka-telemetry could not use some requests' {labels} label values, because they are "
            "lists or objects rather than text; it counts those requests as if those values were "
            "absent, and uses no value from a request's resource in their place."
        )
        agent_type_sentence = (
            "ka-telemetry could not use some subagent_completed records' agent_type, because "
            "those values are lists or objects rather than text; it counts those records as if "
            "those values were absent."
        )
        session_sentence = (
            "ka-telemetry could not use some subagent_completed records' {keys}, because those "
            "values are lists or objects rather than text; it counts those records as if those "
            "values were absent, so a record whose session.id it could not use is counted under "
            "session=None."
        )
        metric_sentence = (
            "ka-telemetry could not use some claude_code.cost.usage data points' session.id, "
            "because those values are lists or objects rather than text; those data points are in "
            "no session's line of the totals check."
        )
        notices = []
        if labels:
            notices.append(label_sentence.format(labels=", ".join(labels)))
        if subagent_keys:
            has_session = "session.id" in subagent_keys
            subagent_sentence = session_sentence if has_session else agent_type_sentence
            notices.append(subagent_sentence.format(keys=", ".join(subagent_keys)))
        if metric_keys:
            notices.append(metric_sentence)
        lines = output.splitlines(keepends=True)
        added_lines = [f"{notice}\n" for notice in notices]
        return "".join([*lines[:after_lines], *added_lines, *lines[after_lines:]])

    def published_coverage(private: dict[str, Any]) -> dict[str, Any]:
        """The reader's observation as the report publishes it: the four members in order, each
        file not read with `file` then `reason`. The reader keeps no wording; the whys that are
        not the system's own are `change_text.md`'s words, and `metrics.jsonl` beside absent logs
        says the report looked for it, because it never went to read it."""
        logs_absent = any(
            entry["file"] == LOGS_FILE and entry["state"] == ReadState.NOTHING_RECEIVED.value
            for entry in private["files_not_read"]
        )
        entries = []
        for entry in private["files_not_read"]:
            reason = entry["reason"]
            if entry["state"] == ReadState.NOTHING_RECEIVED.value:
                reason = "nothing was there when ka-telemetry went to read it"
                if logs_absent and entry["file"] == METRICS_FILE:
                    reason = "nothing was there when ka-telemetry looked for it"
            elif entry["state"] == "not_read_without_requests":
                reason = (
                    "ka-telemetry did not read it, because a cost metric is only checked against "
                    "the costs of requests, and this directory holds no requests"
                )
            entries.append({"file": entry["file"], "reason": reason})
        return {
            "files_read": private["files_read"],
            "records_read": private["records_read"],
            "files_not_read": entries,
            "unreadable_lines": private["unreadable_records"],
        }

    def coverage_lines(private: dict[str, Any], published: dict[str, Any]) -> list[str]:
        """The statement the report ends with, one string a line: the figures, the files read, one
        line for each file not read, `logs.jsonl` first, and the verdict, which the *Nothing
        received yet* state does not print. The words are `change_text.md`'s."""
        not_read = {entry["file"]: entry for entry in private["files_not_read"]}
        reasons = {entry["file"]: entry["reason"] for entry in published["files_not_read"]}
        failed = (ReadState.UNOPENABLE.value, ReadState.UNINSPECTABLE.value)
        lines = [
            f"Files read: {published['files_read']}. Records read: {published['records_read']}. "
            f"Unreadable lines: {published['unreadable_lines']}."
        ]
        read = [name for name in (LOGS_FILE, METRICS_FILE) if name not in not_read]
        if len(read) == 2:
            lines.append(
                f"ka-telemetry read {LOGS_FILE} and {METRICS_FILE} to their end, "
                f"so no file was left unread."
            )
        elif read:
            lines.append(f"ka-telemetry read {read[0]} to its end.")
        for name in (LOGS_FILE, METRICS_FILE):
            if name not in not_read:
                continue
            if not_read[name]["state"] in failed:
                line = f"Not read: {name} — ka-telemetry could not read it: {reasons[name]}."
                if (
                    name == METRICS_FILE
                    and LOGS_FILE in not_read
                    and not_read[LOGS_FILE]["state"] in failed
                ):
                    line += " Run this command again once it can be read."
            else:
                line = f"Not read: {name} — {reasons[name]}."
            lines.append(line)
        logs_state = not_read.get(LOGS_FILE, {}).get("state")
        if logs_state != ReadState.NOTHING_RECEIVED.value:
            if published["files_read"] == 2 and published["unreadable_lines"] == 0:
                lines.append(
                    "Everything the figures above come from was read, with no line unreadable."
                )
            else:
                lines.append("The figures above leave out what this report could not read.")
        return lines

    def with_coverage(output: str, private: dict[str, Any]) -> str:
        """`output` with the coverage stated after everything else: the statement as the last
        lines in text, a `coverage` member after every other member in `--json`."""
        published = published_coverage(private)
        if args.json:
            document = {**json.loads(output), "coverage": published}
            return json.dumps(document, indent=2)
        return output + "\n".join(coverage_lines(private, published)) + "\n"

    def unread_state(private: dict[str, Any], result: ReportResult) -> None:
        """What is printed when `logs.jsonl` could not be read: the document or the statement the
        state always made, then the coverage."""
        payload = _unread_state_payload(reader, result)
        published = published_coverage(private)
        if args.json:
            print(json.dumps({**payload, "coverage": published}, indent=2))
            return
        if result.state is ReadState.NOTHING_RECEIVED:
            head = [_no_stream_line(reader), payload["message"], *payload["checks"]]
        else:
            head = [payload["message"]]
        print("\n".join([*head, *coverage_lines(private, published)]))

    left_out: list[_LeftOut] = []
    coverage: dict[str, Any] | None = None
    models_not_used: tuple = ()
    row_keys_not_used: tuple[str, ...] = ()
    labels_not_used: tuple[str, ...] = ()
    subagent_keys_not_used: tuple[str, ...] = ()
    metric_keys_not_used: tuple[str, ...] = ()
    with _agents_read(
        reader,
        prefix=args.prefix,
        where=where,
        comparison=comparison,
        model_policy=policy,
        omit_structured_row_keys=True,
        omit_structured_group_keys=True,
    ) as attempt:
        try:
            result = attempt.original()
            output = "" if result.report is None else printed(result.report)
        except (OverflowError, ValueError, TypeError) as failure:
            # The report as first asked for cannot be built or printed. Whether that is a session
            # that cannot be put together, a figure across sessions that cannot be added up, or
            # something else that must still stop the command, is for the attempt and the
            # report to say; with no answer the original failure is the one raised. The sessions
            # that cannot be put together are left out first, then the figures that cannot be added
            # up across the rest.
            mode = "json" if args.json else "text"
            recovery = attempt.recover(totals_mode=mode)
            try:
                if recovery is None:
                    result = attempt.original(totals_mode=mode)
                else:
                    result = recovery.result
                    left_out = sorted(recovery.left_out, key=lambda item: str(item.session_id))
                output = printed(result.report, omit_unaddable_totals=True)
            except (OverflowError, ValueError, TypeError):
                raise failure from None
        models_not_used = attempt.models_not_used  # the attempt is cleared when this block ends
        row_keys_not_used = attempt.row_keys_not_used(
            frozenset(item.session_id for item in left_out)
        )
        labels_not_used = attempt.labels_not_used(frozenset(item.session_id for item in left_out))
        subagent_keys_not_used = attempt.subagent_keys_not_used
        metric_keys_not_used = attempt.metric_keys_not_used
        coverage = attempt.coverage()
    if result.report is None:
        if coverage is None:
            _print_unread_state(reader, result, as_json=args.json)
        else:
            unread_state(coverage, result)
        return 0
    printed_lines = len(output.splitlines())
    if left_out:
        output = with_left_out(output, left_out)
    if models_not_used:
        output = with_models_not_used(output, models_not_used, 1 + len(left_out))
    if row_keys_not_used:
        # After the first line and every line the notices above took, counted rather than assumed
        # one a notice: a session id is the stream's text, and may hold a line break.
        notice_lines = len(output.splitlines()) - printed_lines
        output = with_row_keys_not_used(output, row_keys_not_used, 1 + notice_lines)
    if labels_not_used or subagent_keys_not_used or metric_keys_not_used:
        notice_lines = len(output.splitlines()) - printed_lines
        output = with_group_keys_not_used(
            output, labels_not_used, subagent_keys_not_used, metric_keys_not_used, 1 + notice_lines
        )
    if coverage is not None:
        output = with_coverage(output, coverage)
    print(output, end="\n" if args.json else "")
    return 0


def check_main(argv: list[str] | None = None) -> int:
    """`ka-telemetry check`: the totals check alone, the same block `agents` prints. A session whose
    figures cannot be added up, or whose models cannot be compared, is left out of it and named."""
    args = _check_parser().parse_args(argv)

    from ka_telemetry._stream_read import _agents_read, _ModelPolicy

    reader = build_reader(args.dir)

    def printed(report: StreamReport) -> str:
        """The check as the person is shown it, whole: nothing is written until it is built."""
        shown = {
            "skipped_metric_lines": report.skipped_metric_lines,
            "skipped_lines": report.skipped_lines,
            "metrics_state": report.metrics_state,
            "metrics_reason": report.metrics_reason,
            "directory": reader.directory,
        }
        if args.json:
            return render_checks_json(report.metrics_check, **shown) + "\n"
        return render_checks(report.metrics_check, **shown)

    def with_left_out(output: str, report: StreamReport, left_out: list[Any]) -> str:
        """`output` with the sessions left out named: lines after the unreadable-line statements
        the report's two counters say were printed, in text, and a `left_out_sessions` member
        directly after `skipped_lines` in `--json`."""
        if not args.json:
            statements = bool(report.skipped_metric_lines) + bool(report.skipped_lines)
            lines = output.splitlines(keepends=True)
            notices = [f"{_left_out_notice(item, _CHECK_LEFT_OUT)}\n" for item in left_out]
            return "".join([*lines[:statements], *notices, *lines[statements:]])
        members = json.loads(output)
        keys = list(members)
        position = keys.index("skipped_lines") + 1
        return (
            json.dumps(
                {
                    **{key: members[key] for key in keys[:position]},
                    "left_out_sessions": [_left_out_entry(item) for item in left_out],
                    **{key: members[key] for key in keys[position:]},
                },
                indent=2,
            )
            + "\n"
        )

    def with_models_not_used(
        output: str, report: StreamReport, sessions: tuple, left_out_count: int
    ) -> str:
        """`output` with the sessions whose models could not be used named, each by the published
        sentence with the session as its only placeholder: lines after the unreadable-line
        statements the report's two counters say were printed and after any left-out lines in
        text, a `models_not_used` member directly after `left_out_sessions` when that is present,
        otherwise after `skipped_lines`, in `--json`. No model value is printed. The sentence and
        this composition stay local to the entry point, so the module gains no name."""
        if args.json:
            members = json.loads(output)
            keys = list(members)
            after = "left_out_sessions" if "left_out_sessions" in members else "skipped_lines"
            position = keys.index(after) + 1
            return (
                json.dumps(
                    {
                        **{key: members[key] for key in keys[:position]},
                        "models_not_used": [{"session_id": session} for session in sessions],
                        **{key: members[key] for key in keys[position:]},
                    },
                    indent=2,
                )
                + "\n"
            )
        sentence = (
            "Session {session}'s requests are counted in the totals check, but some of their "
            "models are not text, so ka-telemetry could not use those models."
        )
        statements = bool(report.skipped_metric_lines) + bool(report.skipped_lines)
        after_lines = statements + left_out_count
        lines = output.splitlines(keepends=True)
        notices = [f"{sentence.format(session=session)}\n" for session in sessions]
        return "".join([*lines[:after_lines], *notices, *lines[after_lines:]])

    def with_row_keys_not_used(
        output: str, report: StreamReport, keys: tuple[str, ...], after_lines: int
    ) -> str:
        """`output` with the row keys ka-telemetry could not use named: one line after the
        unreadable-line statements, the left-out lines and the model lines in text, a
        `row_keys_not_used` member directly after `models_not_used`, else `left_out_sessions`, else
        `skipped_lines`, in `--json`. The words are `change_text.md`'s, the second sentence when
        `session.id` is among the keys, and no value is printed."""
        if args.json:
            members = json.loads(output)
            names = list(members)
            after = next(
                name
                for name in ("models_not_used", "left_out_sessions", "skipped_lines")
                if name in members
            )
            position = names.index(after) + 1
            return (
                json.dumps(
                    {
                        **{name: members[name] for name in names[:position]},
                        "row_keys_not_used": [{"key": key} for key in keys],
                        **{name: members[name] for name in names[position:]},
                    },
                    indent=2,
                )
                + "\n"
            )
        sentence = (
            "ka-telemetry could not use some requests' {keys}, because those values are lists or "
            "objects rather than text; it counts those requests as if those values were absent"
        )
        if "session.id" in keys:
            sentence += (
                ", so a request whose session.id it could not use is in no session's line of "
                "the totals check"
            )
        notice = (sentence + ".").format(keys=", ".join(keys))
        statements = bool(report.skipped_metric_lines) + bool(report.skipped_lines)
        lines = output.splitlines(keepends=True)
        position = statements + after_lines
        return "".join([*lines[:position], f"{notice}\n", *lines[position:]])

    def with_group_keys_not_used(
        output: str,
        report: StreamReport,
        subagent_keys: tuple[str, ...],
        agent_types: tuple,
        agent_type_sessions: tuple,
        metric_keys: tuple[str, ...],
        after_lines: int,
    ) -> str:
        """`output` with the subagent keys, the numeric agent types and the metric session
        ka-telemetry could not use named: one line each after the unreadable-line statements and
        the `after_lines` lines the notices above took in text, and a member each directly after
        the last of `skipped_lines`, `left_out_sessions`, `models_not_used` and `row_keys_not_used`
        that is present, in the order subagent keys, agent types, the session of each agent type,
        metric session, in `--json`. `check` reads no label and prints no subagent figure, so its
        subagent sentence makes no claim about where those records are counted. The words are
        `change_text.md`'s. No value is printed for a key or the metric session; the agent types
        are values, so the agent-type line prints each session and value as `agents` prints its
        row, in the order of the rows, and the members hold each as the stream held it."""
        if args.json:
            members = json.loads(output)
            names = list(members)
            after = [
                name
                for name in (
                    "skipped_lines",
                    "left_out_sessions",
                    "models_not_used",
                    "row_keys_not_used",
                )
                if name in members
            ][-1]
            position = names.index(after) + 1
            added: dict[str, list] = {}
            if subagent_keys:
                added["subagent_keys_not_used"] = [{"key": key} for key in subagent_keys]
            if agent_types:
                added["agent_types_not_used"] = list(agent_types)
            if agent_type_sessions:
                added["agent_type_sessions_not_used"] = [
                    {"session_id": session_id, "agent_type": agent_type}
                    for session_id, agent_type in agent_type_sessions
                ]
            if metric_keys:
                added["metric_keys_not_used"] = [{"key": key} for key in metric_keys]
            return (
                json.dumps(
                    {
                        **{name: members[name] for name in names[:position]},
                        **added,
                        **{name: members[name] for name in names[position:]},
                    },
                    indent=2,
                )
                + "\n"
            )
        subagent_sentence = (
            "ka-telemetry could not use some subagent_completed records' {keys}, because those "
            "values are lists or objects rather than text."
        )
        agent_type_sentence = (
            "The totals check could not use the agent_type of some subagent_completed records, "
            "held as numbers or booleans rather than text: {agent_type_pairs}; run "
            "`ka-telemetry agents` on the same directory to see their rows."
        )
        metric_sentence = (
            "ka-telemetry could not use some claude_code.cost.usage data points' session.id, "
            "because those values are lists or objects rather than text; those data points are in "
            "no session's line of the totals check."
        )
        notices = []
        if subagent_keys:
            notices.append(subagent_sentence.format(keys=", ".join(subagent_keys)))
        if agent_type_sessions:
            shown = ", ".join(
                f"session={session_id} agent_type={agent_type}"
                for session_id, agent_type in agent_type_sessions
            )
            notices.append(agent_type_sentence.format(agent_type_pairs=shown))
        if metric_keys:
            notices.append(metric_sentence)
        statements = bool(report.skipped_metric_lines) + bool(report.skipped_lines)
        lines = output.splitlines(keepends=True)
        position = statements + after_lines
        added_lines = [f"{notice}\n" for notice in notices]
        return "".join([*lines[:position], *added_lines, *lines[position:]])

    def published_coverage(private: dict[str, Any]) -> dict[str, Any]:
        """The reader's observation as the report publishes it: the four members in order, each
        file not read with `file` then `reason`. The reader keeps no wording; the whys that are
        not the system's own are `change_text.md`'s words, and `metrics.jsonl` beside absent logs
        says the report looked for it, because it never went to read it."""
        logs_absent = any(
            entry["file"] == LOGS_FILE and entry["state"] == ReadState.NOTHING_RECEIVED.value
            for entry in private["files_not_read"]
        )
        entries = []
        for entry in private["files_not_read"]:
            reason = entry["reason"]
            if entry["state"] == ReadState.NOTHING_RECEIVED.value:
                reason = "nothing was there when ka-telemetry went to read it"
                if logs_absent and entry["file"] == METRICS_FILE:
                    reason = "nothing was there when ka-telemetry looked for it"
            elif entry["state"] == "not_read_without_requests":
                reason = (
                    "ka-telemetry did not read it, because a cost metric is only checked against "
                    "the costs of requests, and this directory holds no requests"
                )
            entries.append({"file": entry["file"], "reason": reason})
        return {
            "files_read": private["files_read"],
            "records_read": private["records_read"],
            "files_not_read": entries,
            "unreadable_lines": private["unreadable_records"],
        }

    def coverage_lines(private: dict[str, Any], published: dict[str, Any]) -> list[str]:
        """The statement the report ends with, one string a line: the figures, the files read, one
        line for each file not read, `logs.jsonl` first, and the verdict, which the *Nothing
        received yet* state does not print. The words are `change_text.md`'s."""
        not_read = {entry["file"]: entry for entry in private["files_not_read"]}
        reasons = {entry["file"]: entry["reason"] for entry in published["files_not_read"]}
        failed = (ReadState.UNOPENABLE.value, ReadState.UNINSPECTABLE.value)
        lines = [
            f"Files read: {published['files_read']}. Records read: {published['records_read']}. "
            f"Unreadable lines: {published['unreadable_lines']}."
        ]
        read = [name for name in (LOGS_FILE, METRICS_FILE) if name not in not_read]
        if len(read) == 2:
            lines.append(
                f"ka-telemetry read {LOGS_FILE} and {METRICS_FILE} to their end, "
                f"so no file was left unread."
            )
        elif read:
            lines.append(f"ka-telemetry read {read[0]} to its end.")
        for name in (LOGS_FILE, METRICS_FILE):
            if name not in not_read:
                continue
            if not_read[name]["state"] in failed:
                line = f"Not read: {name} — ka-telemetry could not read it: {reasons[name]}."
                if (
                    name == METRICS_FILE
                    and LOGS_FILE in not_read
                    and not_read[LOGS_FILE]["state"] in failed
                ):
                    line += " Run this command again once it can be read."
            else:
                line = f"Not read: {name} — {reasons[name]}."
            lines.append(line)
        logs_state = not_read.get(LOGS_FILE, {}).get("state")
        if logs_state != ReadState.NOTHING_RECEIVED.value:
            if published["files_read"] == 2 and published["unreadable_lines"] == 0:
                lines.append(
                    "Everything the figures above come from was read, with no line unreadable."
                )
            else:
                lines.append("The figures above leave out what this report could not read.")
        return lines

    def with_coverage(output: str, private: dict[str, Any]) -> str:
        """`output` with the coverage stated after everything else: the statement as the last
        lines in text, a `coverage` member after every other member in `--json`."""
        published = published_coverage(private)
        if args.json:
            document = {**json.loads(output), "coverage": published}
            return json.dumps(document, indent=2) + "\n"
        return output + "\n".join(coverage_lines(private, published)) + "\n"

    def unread_state(private: dict[str, Any], result: ReportResult) -> None:
        """What is printed when `logs.jsonl` could not be read: the document or the statement the
        state always made, then the coverage."""
        payload = _unread_state_payload(reader, result)
        published = published_coverage(private)
        if args.json:
            print(json.dumps({**payload, "coverage": published}, indent=2))
            return
        if result.state is ReadState.NOTHING_RECEIVED:
            head = [_no_stream_line(reader), payload["message"], *payload["checks"]]
        else:
            head = [payload["message"]]
        print("\n".join([*head, *coverage_lines(private, published)]))

    left_out: list[Any] = []
    coverage: dict[str, Any] | None = None
    models_not_used: tuple = ()
    row_keys_not_used: tuple[str, ...] = ()
    subagent_keys_not_used: tuple[str, ...] = ()
    agent_types_not_used: tuple = ()
    agent_type_sessions_not_used: tuple = ()
    metric_keys_not_used: tuple[str, ...] = ()
    with _agents_read(
        reader,
        prefix=None,
        where=(),
        comparison=None,
        model_policy=_ModelPolicy.CHECK,
        omit_structured_row_keys=True,
        omit_structured_group_keys=True,
    ) as attempt:
        try:
            result = attempt.original()
            output = "" if result.report is None else printed(result.report)
        except (OverflowError, ValueError, TypeError):
            # The check as first asked for cannot be built or printed. Whether that is a session
            # that cannot be put together, or something else that must still stop the command, is
            # for the attempt to say; with no answer the original failure is the one raised.
            recovery = attempt.recover(for_check=True)
            if recovery is None:
                raise
            result = recovery.result
            output = printed(result.report)
            left_out = sorted(recovery.left_out, key=lambda item: str(item.session_id))
        models_not_used = attempt.models_not_used  # the attempt is cleared when this block ends
        row_keys_not_used = attempt.row_keys_not_used(
            frozenset(item.session_id for item in left_out)
        )
        subagent_keys_not_used = attempt.subagent_keys_not_used
        agent_types_not_used = attempt.agent_types_not_used
        agent_type_sessions_not_used = attempt.agent_type_sessions_not_used
        metric_keys_not_used = attempt.metric_keys_not_used
        coverage = attempt.coverage()
    if result.report is None:
        if coverage is None:
            _print_unread_state(reader, result, as_json=args.json)
        else:
            unread_state(coverage, result)
        return 0
    printed_lines = len(output.splitlines())
    if left_out:
        output = with_left_out(output, result.report, left_out)
    if models_not_used:
        output = with_models_not_used(output, result.report, models_not_used, len(left_out))
    if row_keys_not_used:
        # After every line the notices above took, counted rather than assumed one a notice: a
        # session id is the stream's text, and may hold a line break.
        notice_lines = len(output.splitlines()) - printed_lines
        output = with_row_keys_not_used(output, result.report, row_keys_not_used, notice_lines)
    if subagent_keys_not_used or agent_types_not_used or metric_keys_not_used:
        notice_lines = len(output.splitlines()) - printed_lines
        output = with_group_keys_not_used(
            output,
            result.report,
            subagent_keys_not_used,
            agent_types_not_used,
            agent_type_sessions_not_used,
            metric_keys_not_used,
            notice_lines,
        )
    if coverage is not None:
        output = with_coverage(output, coverage)
    print(output, end="")
    return 0
