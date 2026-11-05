"""_stream_read — the private support `stream_usage` reads the receiver's files with, by line.

`stream_usage.read_report_result` used to hold each stream file whole and then a tuple of every
record parsed from it, so a report's memory grew with the files. This module is the other way: it
frames a file into the lines `str.splitlines()` would give, folds each line into report-sized state
as it arrives, and keeps nothing per line. Space depends on the longest single line and on what the
report prints, never on how many lines there are.

Private on purpose: no name here is offered to a caller, and `stream_usage` stays the one facade.
The report it builds from this module's fold is byte-for-byte the report the whole-file path built.

Imports: the standard library and `ka_telemetry.stream_usage`, nothing else.
"""

from __future__ import annotations

import codecs
import math
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any

from ka_telemetry import stream_usage

# ── An exact total that keeps no addends ─────────────────────────────────────


class _Total:
    """`stream_usage._total` taken one value at a time. Whole counts add as integers while every
    value is one; the moment any value is a float, the answer is what `math.fsum` gives over all of
    them, correctly rounded, whatever order they arrived in.

    `math.fsum` keeps a short list of nonoverlapping floating partials and never the addends, and
    so does this: the partials are advanced with the same steps, in the same order, as the
    interpreter's own `fsum`, so the rounding, the final type, and the point where an overflow or a
    `-inf + inf` is raised are the interpreter's. Each integer is converted to a float on its own,
    as `fsum` converts the items it is handed, and never as an already-combined subtotal.

    Whether the answer will use `fsum` is not known until the last value, so the partials are always
    advanced and anything that goes wrong in them is held, not raised. A total that never met a
    float answers with the integer sum and never sees the held failure; one that did raises it from
    `result`, where `fsum` would have raised it."""

    __slots__ = ("_integers", "_float_seen", "_partials", "_special", "_infinite", "_failure")

    def __init__(self) -> None:
        self._integers = 0
        self._float_seen = False
        self._partials: list[float] = []
        self._special = 0.0
        self._infinite = 0.0
        self._failure: Exception | None = None

    def add(self, value: int | float) -> None:
        if isinstance(value, float):
            self._float_seen = True
        else:
            self._integers += value
        if self._failure is None:
            try:
                self._advance_partials(float(value))
            except (OverflowError, ValueError) as failure:
                self._failure = failure

    def _advance_partials(self, addend: float) -> None:
        """One step of `math.fsum` over the partials, with a nonfinite addend or an intermediate
        overflow ending the exact part, as the interpreter's loop does."""
        carried = addend
        kept = 0
        partials = self._partials
        for partial in partials:
            if abs(carried) < abs(partial):
                larger, smaller = partial, carried
            else:
                larger, smaller = carried, partial
            high = larger + smaller
            low = smaller - (high - larger)
            if low != 0.0:
                partials[kept] = low
                kept += 1
            carried = high
        del partials[kept:]
        if carried == 0.0:
            return
        if math.isfinite(carried):
            partials.append(carried)
            return
        if math.isfinite(addend):
            raise OverflowError("intermediate overflow in fsum")
        if math.isinf(addend):
            self._infinite += addend
        self._special += addend
        partials.clear()

    def result(self) -> int | float:
        if not self._float_seen:
            return self._integers
        if self._failure is not None:
            raise self._failure
        if self._special != 0.0:
            if math.isnan(self._infinite):
                raise ValueError("-inf + inf in fsum")
            return self._special
        return _rounded(self._partials)


def _rounded(partials: list[float]) -> float:
    """The sum of nonoverlapping `partials`, rounded half to even across all of them: the closing
    step of `math.fsum`."""
    remaining = len(partials)
    if remaining == 0:
        return 0.0
    remaining -= 1
    high = partials[remaining]
    low = 0.0
    while remaining > 0:
        previous = high
        remaining -= 1
        step = partials[remaining]
        high = previous + step
        low = step - (high - previous)
        if low != 0.0:
            break
    below = partials[remaining - 1] if remaining > 0 else 0.0
    if (low < 0.0 and below < 0.0) or (low > 0.0 and below > 0.0):
        doubled = low * 2.0
        candidate = high + doubled
        if doubled == candidate - high:
            high = candidate
    return high


# ── A file divided into lines as `str.splitlines()` divides it ───────────────

# The size of one read. A line longer than this is still one line, so the size bounds the work
# done at a time and not the length of anything.
_CHUNK_SIZE = 1 << 20


def _logical_lines(handle: Any, chunk_size: int = _CHUNK_SIZE) -> Iterator[str]:
    """The lines `str.splitlines()` would give for everything `handle` holds, decoded as UTF-8 with
    replacement, read `chunk_size` at a time so only the line still unfinished is carried forward.
    `handle` answers `read(size)` with bytes or text and an empty answer at the end.

    The division is `str.splitlines()`'s own, applied to each chunk, so every break it recognises
    is a break here. Two places need more than that. A chunk can end in a carriage return, which
    ends its line at once and may be the first half of a CRLF: the line feed that opens the next
    chunk is then part of that break and is dropped. A chunk can also end in the middle of a line,
    which is held until the chunk that finishes it."""
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    unfinished: list[str] = []
    drop_line_feed = False
    while True:
        raw = handle.read(chunk_size)
        text = decoder.decode(raw, final=not raw) if isinstance(raw, bytes) else raw
        if text and drop_line_feed:
            text = text.removeprefix("\n")
            drop_line_feed = False
        if text:
            drop_line_feed = text.endswith("\r")
            lines = text.splitlines()
            cut_mid_line = bool(lines[-1]) and text.endswith(lines[-1])
            finished = lines[:-1] if cut_mid_line else lines
            if finished:
                finished[0] = "".join(unfinished) + finished[0]
                unfinished.clear()
                yield from finished
            if cut_mid_line:
                unfinished.append(lines[-1])
        if not raw:
            break
    if unfinished:
        yield "".join(unfinished)


# ── An error that waits for the phase that would have raised it ──────────────


class _Held:
    """The first exception met in one piece of the work, kept and not raised.

    The whole-file path read a file, parsed all of it, and only then built rows, checks and the
    comparison, each in its own phase; an exception in the data came out of whichever phase met it,
    after every earlier phase had finished. The fold meets the same data a line at a time, so it
    holds what it meets and the report releases it at the phase that would have raised it."""

    __slots__ = ("failure",)

    def __init__(self) -> None:
        self.failure: Exception | None = None

    def hold(self, failure: Exception) -> None:
        if self.failure is None:
            self.failure = failure

    def release(self) -> None:
        if self.failure is not None:
            raise self.failure


# ── The sums one group keeps ─────────────────────────────────────────────────


class _Figures:
    """For one group of records, one `_Total` for each named field and the count of records whose
    value for it was present and not a number: what `_summed_field` and `_invalid_value_counts`
    compute over a group's records, taken a record at a time."""

    __slots__ = ("_names", "_totals", "_invalid")

    def __init__(self, names: tuple[str, ...]) -> None:
        self._names = names
        self._totals = tuple(_Total() for _ in names)
        self._invalid = [0] * len(names)

    def add(self, record: stream_usage.LogRecord) -> None:
        attrs = record.record_attrs
        for index, name in enumerate(self._names):
            self._totals[index].add(stream_usage.as_number(attrs.get(name)))
            if name in attrs and stream_usage._number_or_none(attrs[name]) is None:
                self._invalid[index] += 1

    def sums(self) -> list[int | float]:
        return [total.result() for total in self._totals]

    def invalid_counts(self) -> dict[str, int]:
        return {name: count for name, count in zip(self._names, self._invalid) if count}


# ── One row per agent ────────────────────────────────────────────────────────


def _row_key(record: stream_usage.LogRecord, prefix: str | None) -> tuple:
    """The key `agent_rows` groups a record under: the four identifying attributes, and the sorted
    labels the chosen prefix reads."""
    attrs = record.record_attrs
    return (
        attrs.get("session.id"),
        attrs.get("workflow.run_id"),
        attrs.get("query_source"),
        attrs.get("agent.name"),
        tuple(sorted(stream_usage._label_attrs(record, prefix).items())),
    )


class _RowGroup:
    """What one agent row needs of its records: the models seen, how many records, the six sums."""

    __slots__ = ("_models", "_model_failure", "_count", "_figures")

    def __init__(self) -> None:
        self._models: set[Any] = set()
        self._model_failure: TypeError | None = None
        self._count = 0
        self._figures = _Figures(stream_usage.SUMMED_FIELDS)

    def add(self, record: stream_usage.LogRecord) -> None:
        self._count += 1
        model = record.record_attrs.get("model")
        if model is not None and self._model_failure is None:
            try:
                self._models.add(model)
            except TypeError as failure:  # a model that cannot be hashed; raised with its row
                self._model_failure = failure
        self._figures.add(record)

    def row(self, key: tuple) -> stream_usage.AgentRow:
        if self._model_failure is not None:
            raise self._model_failure
        session_id, workflow_run_id, query_source, agent_name, label_items = key
        models = tuple(sorted(self._models))
        sums = self._figures.sums()
        return stream_usage.AgentRow(
            session_id=session_id,
            workflow_run_id=workflow_run_id,
            query_source=query_source,
            agent_name=agent_name,
            labels=dict(label_items),
            models=models,
            request_count=self._count,
            input_tokens=sums[0],
            output_tokens=sums[1],
            cache_read_tokens=sums[2],
            cache_creation_tokens=sums[3],
            cost_usd=sums[4],
            duration_ms=sums[5],
            invalid_values=self._figures.invalid_counts(),
        )


class _RowTable:
    """The agent rows of one grouping, in the order each key was first seen. Its size is the
    number of distinct rows, never the number of records."""

    __slots__ = ("_prefix", "_groups", "_held", "_rows")

    def __init__(self, prefix: str | None) -> None:
        self._prefix = prefix
        self._groups: dict[tuple, _RowGroup] = {}
        self._held = _Held()
        self._rows: tuple[stream_usage.AgentRow, ...] | None = None

    def add(self, record: stream_usage.LogRecord) -> None:
        if self._held.failure is not None:
            return
        try:
            key = _row_key(record, self._prefix)
            group = self._groups.get(key)
            if group is None:
                group = self._groups[key] = _RowGroup()
            group.add(record)
        except Exception as failure:  # a key that cannot be hashed; raised where agent_rows raises
            self._held.hold(failure)

    def rows(self) -> tuple[stream_usage.AgentRow, ...]:
        if self._rows is None:
            self._held.release()
            self._rows = tuple(group.row(key) for key, group in self._groups.items())
        return self._rows


# ── The Agent-tool agents ────────────────────────────────────────────────────


class _SubagentGroup:
    __slots__ = ("count", "figures")

    def __init__(self) -> None:
        self.count = 0
        self.figures = _Figures(stream_usage.SUBAGENT_FIELDS)


class _SubagentTable:
    """The completed-agent rows: one group per `(session.id, agent_type)`."""

    __slots__ = ("_groups", "_held", "_rows")

    def __init__(self) -> None:
        self._groups: dict[tuple, _SubagentGroup] = {}
        self._held = _Held()
        self._rows: tuple[stream_usage.SubagentRow, ...] | None = None

    def add(self, record: stream_usage.LogRecord) -> None:
        if self._held.failure is not None:
            return
        try:
            key = (record.record_attrs.get("session.id"), record.record_attrs.get("agent_type"))
            group = self._groups.get(key)
            if group is None:
                group = self._groups[key] = _SubagentGroup()
            group.count += 1
            group.figures.add(record)
        except Exception as failure:  # a key that cannot be hashed; raised where subagent_rows does
            self._held.hold(failure)

    def rows(self) -> tuple[stream_usage.SubagentRow, ...]:
        if self._rows is None:
            self._held.release()
            built = []
            for (session_id, agent_type), group in self._groups.items():
                invalid = group.figures.invalid_counts()
                duration_ms, total_tool_uses = group.figures.sums()
                built.append(
                    stream_usage.SubagentRow(
                        session_id=session_id,
                        agent_type=agent_type,
                        count=group.count,
                        duration_ms=duration_ms,
                        total_tool_uses=total_tool_uses,
                        duration_ms_invalid=invalid.get("duration_ms", 0),
                        total_tool_uses_invalid=invalid.get("total_tool_uses", 0),
                    )
                )
            self._rows = tuple(
                sorted(built, key=lambda r: (r.session_id or "", r.agent_type or ""))
            )
        return self._rows


# ── One side of `--compare` ──────────────────────────────────────────────────


class _CompareSide:
    """The records one `--compare` value matched: the runs they came from and their six sums."""

    __slots__ = ("matched", "_runs", "_figures")

    def __init__(self) -> None:
        self.matched = False
        self._runs: set[str] = set()
        self._figures = _Figures(stream_usage.SUMMED_FIELDS)

    def add(self, record: stream_usage.LogRecord, prefix: str | None) -> None:
        self.matched = True
        self._runs.add(stream_usage._run_key(record, prefix))
        self._figures.add(record)

    def group(self, value: str) -> stream_usage.CompareGroup | None:
        """The side's group, or `None` when nothing matched."""
        if not self.matched:
            return None
        return _compare_group_of(
            value,
            len(self._runs),
            stream_usage.CompareTotals(
                **dict(zip(stream_usage.SUMMED_FIELDS, self._figures.sums()))
            ),
            self._figures.invalid_counts(),
        )


def _compare_group_of(
    value: str,
    run_count: int,
    totals: stream_usage.CompareTotals,
    invalid_values: dict[str, int],
) -> stream_usage.CompareGroup:
    """One compare side from its value, the runs it came from, its six sums and the counts of
    values left out of them: each sum divided by the run count, none when there are no runs. The
    one body behind `stream_usage.compare` and the folded report."""
    mean_per_run = stream_usage.CompareTotals(
        **{
            figure.name: (getattr(totals, figure.name) / run_count if run_count else 0.0)
            for figure in fields(stream_usage.CompareTotals)
        }
    )
    return stream_usage.CompareGroup(
        value=value,
        run_count=run_count,
        totals=totals,
        mean_per_run=mean_per_run,
        mean_cost_per_run=mean_per_run.cost_usd,
        invalid_values=invalid_values,
    )


def _compare_result_of(
    attr: str,
    a_value: str,
    b_value: str,
    a: stream_usage.CompareGroup | None,
    b: stream_usage.CompareGroup | None,
) -> stream_usage.CompareResult:
    """The two sides held against each other: B's per-run mean cost less A's, and B's over A's
    when A's is not zero. Both are `None` unless both sides matched something."""
    diff = None
    ratio = None
    if a is not None and b is not None:
        diff = b.mean_cost_per_run - a.mean_cost_per_run
        if a.mean_cost_per_run:
            ratio = b.mean_cost_per_run / a.mean_cost_per_run
    return stream_usage.CompareResult(
        attr=attr, a_value=a_value, b_value=b_value, a=a, b=b, diff=diff, ratio=ratio
    )


def _shown_checks_of(
    whole_session_rows: tuple[stream_usage.AgentRow, ...],
    metric_points: Any,
    invalid_metric_values: dict[str, int],
    shown_sessions: set[str | None],
) -> tuple[stream_usage.SessionMetricsCheck, ...]:
    """The metric is a whole session's, so it is held against the session's whole log cost, never
    the `--where`-narrowed rows: `whole_session_rows` are every row of every session, and only the
    sessions in `shown_sessions` are kept. The two counts of values left out follow the figure
    they stand beside: the request-cost count is taken over the same whole-session rows, and the
    metric count is `invalid_metric_values`. The one body behind `stream_usage._shown_checks` and
    the folded report."""
    invalid_log = stream_usage._invalid_costs_by_session(whole_session_rows)
    return tuple(
        stream_usage.SessionMetricsCheck(
            check.session_id,
            check.log_cost_usd,
            check.metric_cost_usd,
            check.within_tolerance,
            log_cost_invalid=invalid_log.get(check.session_id, 0),
            metric_cost_invalid=invalid_metric_values.get(check.session_id, 0),
        )
        for check in stream_usage.metrics_check(whole_session_rows, metric_points)
        if check.session_id in shown_sessions
    )


# ── The metrics file ─────────────────────────────────────────────────────────


class _MetricFold:
    """What the report takes from `metrics.jsonl`: each session's cost deltas added in the order
    they arrived, the cost values that were not numbers, and the lines that were not exports.
    One fold is one file's read, and is dropped with it when the read fails."""

    __slots__ = (
        "skipped",
        "invalid_cost_values_by_session",
        "_cost_by_session",
        "_parse",
        "_sessions",
    )

    def __init__(self) -> None:
        self.skipped = 0
        self.invalid_cost_values_by_session: dict[str, int] = {}
        self._cost_by_session: dict[Any, float] = {}
        self._parse = _Held()
        self._sessions = _Held()

    def add_line(self, raw_line: str) -> None:
        if self._parse.failure is not None:
            return
        try:
            parsed = stream_usage._parse_metric_lines([raw_line])
        except Exception as failure:  # raised where the whole file's parse would raise
            self._parse.hold(failure)
            return
        self.skipped += parsed.lines.skipped
        for session_id, count in parsed.invalid_cost_values_by_session.items():
            self.invalid_cost_values_by_session[session_id] = (
                self.invalid_cost_values_by_session.get(session_id, 0) + count
            )
        for point in parsed.lines.points:
            self._add_point(point)

    def _add_point(self, point: stream_usage.MetricPoint) -> None:
        session_id = point.attrs.get("session.id")
        if session_id is None or self._sessions.failure is not None:
            return
        try:
            prior = self._cost_by_session.get(session_id, 0.0)
            self._cost_by_session[session_id] = prior + point.value
        except Exception as failure:  # a session id that cannot be hashed; raised by the check
            self._sessions.hold(failure)

    def release_parse(self) -> None:
        self._parse.release()

    def cost_points(self) -> tuple[stream_usage.MetricPoint, ...]:
        """One point for each session holding its summed deltas: `metrics_check` adds a session's
        points to `0.0`, so a point that carries the finished sum gives it the same figure."""
        self._sessions.release()
        return tuple(
            stream_usage.MetricPoint(attrs={"session.id": session_id}, value=total)
            for session_id, total in self._cost_by_session.items()
        )


# ── The report ───────────────────────────────────────────────────────────────

_SESSION_ID_KEY = "session.id"


class _ReportFold:
    """`logs.jsonl` folded into the report one line at a time. `add_line` parses one line with the
    retained parser and updates the grouped state; nothing of the line stays. `report` finishes the
    state, with the metrics beside it, into the `StreamReport` the whole-file path built, raising
    any held error at the phase that would have raised it."""

    def __init__(
        self,
        *,
        prefix: str | None,
        where: tuple[tuple[str, str], ...],
        comparison: tuple[str, str, str] | None,
        excluded_sessions: frozenset = frozenset(),
    ) -> None:
        self._prefix = prefix
        self._where = where
        self._comparison = comparison
        # The `session.id` keys, as the records carry them, whose requests the report leaves out;
        # the `agents` recovery names them. None by default, so every other caller folds as before.
        self._excluded = excluded_sessions
        self._skipped = 0
        self._parse = _Held()
        self._selected = _RowTable(prefix)
        # Without a filter or a prefix the whole-session rows are the shown rows: one table.
        self._whole = self._selected if not where and prefix is None else _RowTable(None)
        self._completed = _SubagentTable()
        self._sides = (_CompareSide(), _CompareSide())
        self._shown: tuple[stream_usage.AgentRow, ...] | None = None

    def add_line(self, raw_line: str) -> None:
        if self._parse.failure is not None:
            return
        try:
            parsed = stream_usage.read_log_lines([raw_line])
        except Exception as failure:  # raised where the whole file's parse would raise
            self._parse.hold(failure)
            return
        self._skipped += parsed.skipped
        for record in parsed.records:
            self._add_record(record)

    def _is_excluded(self, record: stream_usage.LogRecord) -> bool:
        """Whether `record` is a request of an excluded session. The key is the record's own
        `session.id`, `None` when it carries none, exactly as the unprefixed row key begins; a key
        that cannot be hashed is no session's and is kept, to fail where it fails without this."""
        if not self._excluded or not stream_usage.api_request_records((record,)):
            return False
        try:
            return record.record_attrs.get(_SESSION_ID_KEY) in self._excluded
        except TypeError:
            return False

    def _add_record(self, record: stream_usage.LogRecord) -> None:
        if self._is_excluded(record):
            return
        if stream_usage.api_request_records((record,), self._where, prefix=self._prefix):
            self._selected.add(record)
            if self._comparison is not None:
                attr, *values = self._comparison
                shown = str(stream_usage._report_value(record, attr, self._prefix))
                for side, value in zip(self._sides, values):
                    if shown == value:
                        side.add(record, self._prefix)
        if self._whole is not self._selected and stream_usage.api_request_records((record,)):
            self._whole.add(record)
        if stream_usage.subagent_records((record,)):
            self._completed.add(record)

    def ranked_rows(self) -> tuple[stream_usage.AgentRow, ...]:
        """The report's rows, highest cost first: what the logs alone settle, before any metric."""
        if self._shown is None:
            self._parse.release()
            self._shown = stream_usage._by_cost(self._selected.rows())
        return self._shown

    def report(
        self,
        metrics: _MetricFold | None,
        metrics_state: stream_usage.ReadState,
        metrics_reason: str | None,
    ) -> stream_usage.StreamReport:
        """The finished report. `metrics` is the fold of a metrics file that was read, or `None`
        for one that was not (absent, or a failed read); `metrics_state` and `metrics_reason` are
        that read's outcome."""
        rows = self.ranked_rows()
        if metrics is not None:
            metrics.release_parse()
        checks = None
        if metrics_state in (stream_usage.ReadState.READ, stream_usage.ReadState.NOTHING_RECEIVED):
            checks = self._checks(rows, metrics)
        compare_result = self._compare_result()
        completed = self._completed.rows()
        shown_completed = (
            stream_usage._shown_sessions_only(completed, rows) if self._where else completed
        )
        return stream_usage.StreamReport(
            rows=rows,
            subagent_rows=shown_completed,
            metrics_check=checks,
            skipped_lines=self._skipped,
            compare=compare_result,
            skipped_metric_lines=0 if metrics is None else metrics.skipped,
            subagents_filtered_out=bool(self._where and completed and not shown_completed),
            metrics_state=metrics_state,
            metrics_reason=(
                metrics_reason if metrics_state in stream_usage._FAILED_METRICS_STATES else None
            ),
        )

    def _checks(
        self, shown_rows: tuple[stream_usage.AgentRow, ...], metrics: _MetricFold | None
    ) -> tuple[stream_usage.SessionMetricsCheck, ...]:
        """The checks over the folded whole-session rows and metric sessions, by the one body the
        non-folded report also calls."""
        return _shown_checks_of(
            self._whole.rows(),
            () if metrics is None else metrics.cost_points(),
            {} if metrics is None else metrics.invalid_cost_values_by_session,
            {row.session_id for row in shown_rows},
        )

    def _compare_result(self) -> stream_usage.CompareResult | None:
        if self._comparison is None:
            return None
        attr, a_value, b_value = self._comparison
        return _compare_result_of(
            attr, a_value, b_value, self._sides[0].group(a_value), self._sides[1].group(b_value)
        )


# ── One file, read once, published whole or not at all ───────────────────────


@dataclass(frozen=True)
class _FoldOutcome:
    """What one consuming read of a stream file came to: its state, and when it read, the fold of
    every line. A failed read carries the system's reason and no fold, so nothing the lines before
    the failure added can reach the report."""

    state: stream_usage.ReadState
    fold: Any = None
    reason: str | None = None


def _fold_outcome(files: stream_usage.Files, path: Any, new_fold: Any) -> _FoldOutcome:
    """Read `path` once, feeding each of its lines to a fresh fold from `new_fold()`, and publish
    that fold only when the file was read to its end and closed without an error.

    The whole-file read took a failure at any point as a failed read of the whole file. Folding as
    the lines arrive would otherwise leave counts from the lines before a failure in the report, so
    a failure on open, in the middle, or on close drops the fold, and the state is the one the
    existing presence policy gives, with the reason the system gave on that one attempt. When a read
    fails and so does the close that follows it, the read's reason is the one kept."""
    fold = new_fold()
    try:
        handle = path.open("rb")
    except OSError as failure:
        return _failed(files, path, failure)
    failure: OSError | None = None
    try:
        for line in _logical_lines(handle):
            fold.add_line(line)
    except OSError as read_failure:
        failure = read_failure
    finally:
        try:
            handle.close()
        except OSError as close_failure:
            failure = failure or close_failure
    if failure is not None:
        return _failed(files, path, failure)
    return _FoldOutcome(state=stream_usage.ReadState.READ, fold=fold)


def _failed(files: stream_usage.Files, path: Any, failure: OSError) -> _FoldOutcome:
    return _FoldOutcome(
        state=stream_usage._failed_read_state(files._presence(path)),
        reason=failure.strerror or str(failure),
    )


# ── The asked sessions' rows, validated before any session is offered ───────


class _ModelCheck:
    """Whether the models of one agent row can be held and sorted, and nothing else about it.

    The models of a row sort only when they are comparable with each other, and the values a
    stream can carry (text, numbers, booleans) are comparable within a kind and not across kinds,
    so one model stands for all of them: a model is held against it with Python's own `<`, the
    comparison `sorted` makes, and one that cannot be compared fails the row. What the row holds
    is the same however many distinct models it meets."""

    __slots__ = ("_model", "_failure", "all_text")

    def __init__(self) -> None:
        self._model: Any = None
        self._failure: TypeError | None = None
        self.all_text = True  # the text report joins the models, which needs every one to be text

    def add(self, record: stream_usage.LogRecord) -> None:
        model = record.record_attrs.get("model")
        if model is None or self._failure is not None:
            return
        self.all_text = self.all_text and isinstance(model, str)
        try:
            hash(model)  # the set `agent_rows` keeps the models in needs this
            if self._model is None:
                self._model = model
            else:
                bool(model < self._model)  # the comparison `sorted` makes is the test
        except TypeError as failure:  # unhashable, or not comparable with the models held
            self._failure = failure

    def validate(self) -> None:
        """Raise what building this row's models raises."""
        if self._failure is not None:
            raise self._failure


_COST_INDEX = stream_usage.SUMMED_FIELDS.index("cost_usd")


def _fits_a_float(number: int | float) -> bool:
    """Whether `number` converts to a float, as the cost `agents` prints and checks must."""
    try:
        float(number)
    except OverflowError:  # an integer too large for a float
        return False
    return True


class _RowCheck:
    """What validating one agent row needs of its records, and nothing the row would print: the
    six sums, taken a record at a time with `_Total` so the answers are `agents`'s own, whether the
    row's models can be held and sorted, and what the cost lookup needs of the finished row."""

    __slots__ = ("session_id", "_keyed_by_session", "_totals", "_models")

    def __init__(self) -> None:
        self.session_id: str | None = None
        self._keyed_by_session = False
        self._totals = tuple(_Total() for _ in stream_usage.SUMMED_FIELDS)
        self._models = _ModelCheck()

    def add(self, record: stream_usage.LogRecord) -> None:
        attrs = record.record_attrs
        if self.session_id is None:
            self.session_id = str(stream_usage._attr(record, _SESSION_ID_KEY))
            # Every record of a row shares its key, whose first part is this attribute.
            self._keyed_by_session = attrs.get(_SESSION_ID_KEY) is not None
        for total, name in zip(self._totals, stream_usage.SUMMED_FIELDS):
            total.add(stream_usage.as_number(attrs.get(name)))
        self._models.add(record)

    def validate(self) -> None:
        """Raise what building this row raises: its models first, then its sums."""
        self._models.validate()
        for total in self._totals:
            total.result()

    def validate_models(self) -> None:
        """Raise what building this row's models raises, and nothing about its sums."""
        self._models.validate()

    def stops_agents(self) -> bool:
        """Whether `agents` stops on this row whichever session it is asked about, for a reason
        other than its models: it builds every session's rows to check each session's cost, so a
        sum of this row it cannot take stops it, and so does a cost too large for the float that
        check adds it to, in a row keyed by a session. The models are `validate_models`'s."""
        for total in self._totals:
            try:
                total.result()
            except (OverflowError, ValueError):
                return True
        return self._keyed_by_session and not _fits_a_float(self.cost())

    def cost(self) -> int | float:
        """The row's `cost_usd`, as `agents` builds it; valid once the row has validated."""
        return self._totals[_COST_INDEX].result()

    def prints_alone(self) -> bool:
        """Whether `agents` prints this row standing on a stream of its own: its models are text,
        which the report joins, and its cost converts to the float it is printed as. Valid once the
        row has validated."""
        return _fits_a_float(self.cost()) and self._models.all_text


# How many rows' checks the lookup keeps in memory at once. A row beyond this waits in the scratch
# directory until a record reaches it again, so the lookup's memory is this many rows and the asked
# ids, however many rows the file has.
_RESIDENT_ROWS = 1024
_ROWS_FILE = "rows.db"
_OTHER_ROWS_FILE = "other_rows.db"
_SESSION_ROWS_FILE = "session_rows.db"


class _ScratchRowChecks:
    """The checks of every row of a set of rows, by row key, in a fixed working set backed by a
    database in a scratch directory: the asked sessions' rows, and in a database of their own the
    other sessions' rows. One narrow seam: `add` a record under its key, `checks` or `validate`
    every row, `close`.

    A row's key is grouped by Python equality, so keys that are equal in Python (`1`, `1.0` and
    `True`) are one row; the database cannot compare them, so it is asked only for the rows whose
    key has the same `hash`, which equal keys share, and each of those is compared with `==`.
    Python finds a key by identity before equality, and JSON reads every `NaN` as one shared
    float, so two records whose keys hold it share a row in `agents` though `NaN == NaN` is false.
    A key is therefore written with each `NaN` in it kept as the object itself, and read back
    holding that same object. A row that is not in the working set is read back whole, with the
    sums and the held failures it had, and a row pushed out is written back whole, so a record
    always meets the state every earlier record of its row left, in the order they came. Nothing is
    written until a row is first pushed out, so a file with few rows never touches the directory.
    `validate` writes the working set back and reads the rows one at a time."""

    def __init__(self, directory: Path, file_name: str = _ROWS_FILE) -> None:
        self._directory = directory
        self._file_name = file_name  # the database in the scratch directory
        self._resident: OrderedDict[tuple, list[Any]] = OrderedDict()  # key -> [row id, check]
        self._database: Any = None
        # Each `NaN` object a written key held, by position, kept alive so its identity holds; JSON
        # gives one shared `NaN`, so this holds one float at most for a stream.
        self._nans: list[float] = []

    def add(self, key: tuple, record: stream_usage.LogRecord) -> None:
        entry = self._resident.get(key)
        if entry is None:
            entry = self._stored(key) or [None, _RowCheck()]
            self._resident[key] = entry
            if len(self._resident) > _RESIDENT_ROWS:
                self._push_out(keep=max(1, _RESIDENT_ROWS // 2))
        else:
            self._resident.move_to_end(key)
        entry[1].add(record)

    def checks(self) -> Iterator[Any]:
        """Every row's check, one at a time, each as it stands after the last record."""
        if self._database is None:
            yield from (check for _, check in self._resident.values())
            return
        self._push_out(keep=0)
        import pickle  # with the database, which is its only user

        states = self._database.execute("SELECT state FROM rows")
        try:
            for (state,) in states:
                yield pickle.loads(state)
        finally:
            states.close()

    def validate(self) -> None:
        for check in self.checks():
            check.validate()

    def close(self) -> None:
        self._resident.clear()
        if self._database is not None:
            self._database.close()
            self._database = None

    def _opened(self) -> Any:
        if self._database is None:
            # Imported here and not at the top: a report never needs a database, and a Python
            # built without one then fails only the lookup that outgrows its working set.
            import sqlite3

            database = sqlite3.connect(self._directory / self._file_name)
            database.execute("PRAGMA journal_mode = OFF")
            database.execute("PRAGMA synchronous = OFF")
            database.execute("PRAGMA cache_size = -1024")  # one mebibyte of pages
            database.execute(
                "CREATE TABLE rows (id INTEGER PRIMARY KEY, bucket INTEGER NOT NULL,"
                " key BLOB NOT NULL, state BLOB NOT NULL)"
            )
            database.execute("CREATE INDEX rows_bucket ON rows (bucket)")
            self._database = database
        return self._database

    def _stored(self, key: tuple) -> list[Any] | None:
        """The row `key` already has in the database, with its id, or `None` when it has none."""
        if self._database is None:
            return None
        import pickle

        candidates = self._database.execute(
            "SELECT id, key, state FROM rows WHERE bucket = ?", (hash(key),)
        )
        try:
            for row_id, stored_key, state in candidates:
                if self._loaded_key(stored_key) == key:
                    return [row_id, pickle.loads(state)]
            return None
        finally:
            candidates.close()

    def _dumped_key(self, key: tuple) -> bytes:
        """`key` pickled with every `NaN` in it written as a reference to the object itself."""
        import io
        import pickle

        buffer = io.BytesIO()
        pickler = pickle.Pickler(buffer, pickle.HIGHEST_PROTOCOL)
        pickler.persistent_id = self._nan_reference
        pickler.dump(key)
        return buffer.getvalue()

    def _loaded_key(self, data: bytes) -> tuple:
        """A key `_dumped_key` wrote, holding the very `NaN` objects it held when written."""
        import io
        import pickle

        unpickler = pickle.Unpickler(io.BytesIO(data))
        unpickler.persistent_load = self._nans.__getitem__
        return unpickler.load()

    def _nan_reference(self, value: Any) -> int | None:
        if not (isinstance(value, float) and math.isnan(value)):
            return None
        for position, kept in enumerate(self._nans):
            if kept is value:
                return position
        self._nans.append(value)
        return len(self._nans) - 1

    def _push_out(self, *, keep: int) -> None:
        """Write the least recently used rows back, one transaction, until `keep` remain."""
        import pickle

        database = self._opened()
        with database:
            while len(self._resident) > keep:
                key, (row_id, check) = self._resident.popitem(last=False)
                state = pickle.dumps(check, pickle.HIGHEST_PROTOCOL)
                if row_id is None:
                    database.execute(
                        "INSERT INTO rows (bucket, key, state) VALUES (?, ?, ?)",
                        (hash(key), self._dumped_key(key), state),
                    )
                else:
                    database.execute("UPDATE rows SET state = ? WHERE id = ?", (state, row_id))


_COSTS_FILE = "costs.db"
_LOWEST, _NEGATIVE, _NONNEGATIVE, _HIGHEST = b"\x00", b"\x01", b"\x02", b"\x03"
_FLOAT_RESOLUTION_BITS = 1074  # every finite float is a whole multiple of 2 ** -1074


def _order_key(cost: int | float) -> bytes:
    """Bytes whose order is the numeric order of `cost`, exactly, an integer and a float compared as
    Python compares them. A finite number is scaled to a whole number of the smallest step a float
    has, so neither a large integer nor a float's fraction is rounded, and written as its sign
    class, then its length, then its bytes (complemented for a negative one, which sorts the other
    way). Not a number has no place in an order and has no key."""
    if isinstance(cost, float) and math.isinf(cost):
        return _HIGHEST if cost > 0 else _LOWEST
    if isinstance(cost, float):
        numerator, denominator = cost.as_integer_ratio()
        scaled = numerator * ((1 << _FLOAT_RESOLUTION_BITS) // denominator)
    else:
        scaled = cost << _FLOAT_RESOLUTION_BITS
    magnitude = abs(scaled).to_bytes((abs(scaled).bit_length() + 7) // 8, "big")
    length = len(magnitude).to_bytes(8, "big")
    if scaled >= 0:
        return _NONNEGATIVE + length + magnitude
    return _NEGATIVE + bytes(255 - byte for byte in length) + bytes(255 - b for b in magnitude)


def _cannot_be_added(total: _Total) -> bool:
    """Whether the costs `total` was given, in that order, fail to add, as the total `agents`
    prints does, or add to a whole number too large for the float that total is printed as."""
    try:
        return not _fits_a_float(total.result())
    except (OverflowError, ValueError):
        return True


class _CostOrder:
    """The finished cost of every row of the asked sessions, kept to answer which session's costs
    cannot be added in the order `agents` ranks its rows in, highest cost first. The total is the
    one `agents` prints under the rows, taken over the ranked costs, so an overflow on the way
    counts even where a later negative cost would bring the sum back.

    A session is judged only when `agents` would print each of its rows alone, because a session
    `agents` stops on for another reason is not one it stops on for this. A cost that is not a
    number has no rank, and the session holding one is not judged either. Costs wait in a bounded
    list and are written to a database in the scratch directory when it fills, to be read back in
    order, one session after another, so nothing here grows with the number of rows. Equal costs
    are interchangeable in a total, so their order is not kept."""

    def __init__(self, directory: Path, asked: tuple[str, ...]) -> None:
        self._directory = directory
        self._index = {session_id: number for number, session_id in enumerate(asked)}
        self._asked = asked
        self._waiting: list[tuple[int, int | float]] = []
        self._database: Any = None
        self._unjudged: set[int] = set()

    def add(self, session_id: str, cost: int | float, *, prints_alone: bool) -> None:
        number = self._index[session_id]
        if not prints_alone or cost != cost:
            self._unjudged.add(number)
            return
        self._waiting.append((number, cost))
        if len(self._waiting) >= _RESIDENT_ROWS:
            self._write_waiting()

    def failing_sessions(self) -> frozenset[str]:
        """The asked sessions that print row by row and whose ranked costs cannot be added."""
        if self._database is None:
            totals: dict[int, _Total] = {}
            for number, cost in sorted(self._waiting, key=lambda entry: entry[1], reverse=True):
                totals.setdefault(number, _Total()).add(cost)
            failing = {number for number, total in totals.items() if _cannot_be_added(total)}
        else:
            failing = self._failing_stored()
        return frozenset(self._asked[number] for number in failing - self._unjudged)

    def close(self) -> None:
        self._waiting.clear()
        if self._database is not None:
            self._database.close()
            self._database = None

    def _failing_stored(self) -> set[int]:
        import pickle

        self._write_waiting()
        failing: set[int] = set()
        rows = self._database.execute("SELECT session, cost FROM costs ORDER BY session, rank DESC")
        try:
            current: int | None = None
            total = _Total()
            for number, stored in rows:
                if number != current:
                    if current is not None and _cannot_be_added(total):
                        failing.add(current)
                    current, total = number, _Total()
                total.add(pickle.loads(stored))
            if current is not None and _cannot_be_added(total):
                failing.add(current)
        finally:
            rows.close()
        return failing

    def _write_waiting(self) -> None:
        import pickle

        if not self._waiting:
            return
        database = self._opened()
        with database:
            database.executemany(
                "INSERT INTO costs (session, rank, cost) VALUES (?, ?, ?)",
                (
                    (number, _order_key(cost), pickle.dumps(cost, pickle.HIGHEST_PROTOCOL))
                    for number, cost in self._waiting
                ),
            )
        self._waiting.clear()

    def _opened(self) -> Any:
        if self._database is None:
            import sqlite3  # see `_ScratchRowChecks._opened`

            database = sqlite3.connect(self._directory / _COSTS_FILE)
            database.execute("PRAGMA journal_mode = OFF")
            database.execute("PRAGMA synchronous = OFF")
            database.execute("PRAGMA cache_size = -1024")  # one mebibyte of pages
            database.execute(
                "CREATE TABLE costs (session INTEGER NOT NULL, rank BLOB NOT NULL,"
                " cost BLOB NOT NULL)"
            )
            database.execute("CREATE INDEX costs_ranked ON costs (session, rank DESC)")
            self._database = database
        return self._database


class _SessionRowFold:
    """`logs.jsonl` folded one line at a time into what the asked sessions' pointers need: which
    asked sessions have an `api_request` row, whether every such row can be built, whether the
    models of the other sessions' rows can be, and whether anything else on the stream stops
    `agents` for every session. `add_line` decodes the line and sends each `api_request` record to
    one of two row checks under the row key `agents` groups it by: an asked session's, with the
    filter `agents --where session.id=` applies, and any other session's, which `agents` builds into
    its whole-session rows. An asked session's record goes into a third check too, under its
    effective session and its row key, so the costs a session is judged on are its own records'
    costs and not those of another session that shares a row key with it. Anything that goes wrong
    is held and raised by `matches`, after the read has settled, as the report fold does, so a read
    that fails is a failed read first."""

    def __init__(
        self, asked: tuple[str, ...], rows: Any, others: Any, session_rows: Any, costs: _CostOrder
    ) -> None:
        self._asked = asked
        self._asked_set = frozenset(asked)
        self._rows = rows
        self._others = others
        self._session_rows = session_rows
        self._costs = costs
        self._matched: set[str] = set()
        self._other_key_failed = False
        self._held = _Held()

    def add_line(self, raw_line: str) -> None:
        if self._held.failure is not None:
            return
        try:
            for record in stream_usage.read_log_lines([raw_line]).records:
                self._add_record(record)
        except Exception as failure:  # raised where `agents` would raise
            self._held.hold(failure)

    def _add_record(self, record: stream_usage.LogRecord) -> None:
        shown = stream_usage._attr(record, _SESSION_ID_KEY)
        session_id = None if shown is None else str(shown)
        if session_id not in self._asked_set:
            self._add_unasked_record(record)
            return
        where = ((_SESSION_ID_KEY, session_id),)
        if not stream_usage.api_request_records((record,), where, prefix=None):
            return
        self._matched.add(session_id)
        key = _row_key(record, None)
        self._rows.add(key, record)
        # The same record again, under its effective session: a stream that names its sessions on
        # the resource gives their records one row key, and the cost each session is judged on is
        # that session's own.
        self._session_rows.add((session_id, key), record)

    def _add_unasked_record(self, record: stream_usage.LogRecord) -> None:
        """Keep an `api_request` record of a session not asked for, in the other sessions' rows. A
        row key `agents` cannot build is noted and not kept: it stops `agents` for every session,
        but it is not a failure of the models."""
        if not stream_usage.api_request_records((record,)):
            return
        try:
            key = _row_key(record, None)
            hash(key)
        except TypeError:  # a key part that cannot be hashed or sorted
            self._other_key_failed = True
            return
        self._others.add(key, record)

    def _add_session_row_cost(self, check: Any) -> None:
        """Rank the cost of one row of one asked session, as that session alone has it. A row that
        cannot be built on its own stays unjudged: the shared rows decided whether the call fails,
        and a session is left out only for a cost it can be shown to have."""
        try:
            check.validate()
            cost, prints_alone = check.cost(), check.prints_alone()
        except (OverflowError, ValueError):
            cost, prints_alone = 0, False
        self._costs.add(check.session_id, cost, prints_alone=prints_alone)

    def matches(self) -> tuple[str, ...]:
        """The matched ids in the order they were asked, once every row has validated; raises
        what the read or a row raised, so no match is ever published from a failed fold."""
        self._held.release()
        # Something that stops `agents` for every session stops it for a session whose costs are
        # all zero too, so no session's costs are what stop it, and none is left out for them.
        stopped = self._other_key_failed
        for check in self._rows.checks():
            check.validate()
            stopped = stopped or check.stops_agents()
        for check in self._others.checks():
            check.validate_models()
            stopped = stopped or check.stops_agents()
        for check in self._session_rows.checks():
            self._add_session_row_cost(check)
        left_out = frozenset() if stopped else self._costs.failing_sessions()
        return tuple(
            session_id
            for session_id in self._asked
            if session_id in self._matched and session_id not in left_out
        )


def _close_all(*stores: Any) -> None:
    """Close every store, each one even when an earlier one fails to; raise the first failure."""
    first: Exception | None = None
    for store in stores:
        try:
            store.close()
        except Exception as failure:
            first = first or failure
    if first is not None:
        raise first


def _agent_session_matches(session_ids: Any, reader: stream_usage.Reader) -> tuple[str, ...]:
    """`stream_usage.agent_session_matches`: the asked ids `agents --where session.id=` would show
    a row for, in the order first asked, `()` for no ids (before any file or scratch is touched) and
    for a stream that was not read. The rows' state lives in a scratch directory the port hands out
    and removes before the answer is published, on every exit, and a cleanup that fails raises.
    Raises, with nothing published, when any asked session's rows cannot be built or when the
    models of another session's rows cannot be, which stops `agents` for every session."""
    asked = tuple(dict.fromkeys(session_ids))
    if not asked:
        return ()
    files = reader.files
    with files.temporary_directory() as scratch:
        rows = _ScratchRowChecks(Path(scratch))
        others = _ScratchRowChecks(Path(scratch), _OTHER_ROWS_FILE)
        session_rows = _ScratchRowChecks(Path(scratch), _SESSION_ROWS_FILE)
        costs = _CostOrder(Path(scratch), asked)
        try:
            logs = files.fold_outcome(
                reader.directory / stream_usage.LOGS_FILE,
                lambda: _SessionRowFold(asked, rows, others, session_rows, costs),
            )
            matches = () if logs.state is not stream_usage.ReadState.READ else logs.fold.matches()
        finally:
            _close_all(rows, others, session_rows, costs)
    return matches


# ── The legacy read, kept whole for the callers that want the lines in hand ──


def _legacy_read_outcome(files: stream_usage.Files, path: Any) -> stream_usage.ReadOutcome:
    """`Files.read_outcome`: the whole file read at once and divided into a tuple of lines. Kept for
    the callers that hold the lines (the transcript lookup, a hand-written port's own shape); the
    reports do not read this way."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as failure:
        return stream_usage.ReadOutcome(
            state=stream_usage._failed_read_state(files._presence(path)),
            reason=failure.strerror or str(failure),
        )
    return stream_usage.ReadOutcome(
        state=stream_usage.ReadState.READ, lines=tuple(text.splitlines())
    )


# ── The report, read through whichever port the reader holds ─────────────────


def _is_default_port(files: Any) -> bool:
    """Whether `files` is the unmodified concrete `Files`: exactly that class, no `read_outcome` set
    on the instance, and the class's own `read_outcome` still the one `stream_usage` defines. A
    hand-written port, a subclass and a patched method each answer `False`, and are called through
    `read_outcome` as before. The method is judged by where it was defined and not by its presence,
    which an inherited override would satisfy too."""
    if type(files) is not stream_usage.Files or "read_outcome" in vars(files):
        return False
    # Judged by the code the method runs, not by its `__module__` and `__qualname__`: a wrapper
    # made with `functools.wraps` copies both, and would be read past as if it were the original.
    code = getattr(vars(stream_usage.Files).get("read_outcome"), "__code__", None)
    return (
        code is not None
        and code.co_qualname == "Files.read_outcome"
        and code.co_filename == stream_usage.__file__
    )


def _fold_of_outcome(outcome: stream_usage.ReadOutcome, new_fold: Any) -> _FoldOutcome:
    """A port's tuple-valued answer folded the way a file is: its lines into a fresh fold when it
    read, and its failed state and reason otherwise."""
    if outcome.state is not stream_usage.ReadState.READ:
        return _FoldOutcome(state=outcome.state, reason=outcome.reason)
    fold = new_fold()
    for line in outcome.lines:
        fold.add_line(line)
    return _FoldOutcome(state=stream_usage.ReadState.READ, fold=fold)


def _reading_through(files: Any) -> Any:
    """The read of one stream file `files` offers, as a function of the file's path and the fold it
    feeds: a default port a line at a time, any other port once per file through `read_outcome`. The
    one dispatch behind `_read_report` and the `agents` attempt."""
    if _is_default_port(files):

        def read(path: Any, new_fold: Any) -> _FoldOutcome:
            return files._fold_outcome(path, new_fold)

    else:

        def read(path: Any, new_fold: Any) -> _FoldOutcome:
            return _fold_of_outcome(files.read_outcome(path), new_fold)

    return read


def _read_report(
    reader: stream_usage.Reader,
    *,
    prefix: str | None,
    where: tuple[tuple[str, str], ...],
    comparison: tuple[str, str, str] | None,
) -> stream_usage.ReportResult:
    """`read_report_result` after the prefix is validated: `logs.jsonl` read once and folded, its
    rows settled, then `metrics.jsonl` read once, only if the logs were. A default port is read a
    line at a time; any other port is asked once per file through `read_outcome`."""
    read = _reading_through(reader.files)
    logs = read(
        reader.directory / stream_usage.LOGS_FILE,
        lambda: _ReportFold(prefix=prefix, where=where, comparison=comparison),
    )
    if logs.state is not stream_usage.ReadState.READ:
        return stream_usage.ReportResult(state=logs.state, reason=logs.reason)
    logs.fold.ranked_rows()  # the logs alone settle the rows, before the metrics file is touched

    metrics = read(reader.directory / stream_usage.METRICS_FILE, _MetricFold)
    report = logs.fold.report(metrics.fold, metrics.state, metrics.reason)
    return stream_usage.ReportResult(state=stream_usage.ReadState.READ, report=report)



# ── The `agents` command's read: one pass over the source, kept to be read again ─────────────────

_FRAME_LENGTH_BYTES = 8  # each replayed line is this many bytes of length, then the line itself
_REPLAY_FILE = "logs.replay"


class _ReplayWriter:
    """The logical lines of one source read, written to a file in scratch storage as frames: the
    line's length, then its UTF-8 bytes. A length rather than a newline delimits a frame, because
    the lines `_logical_lines` gives have already been split at every break. Only the line being
    written is in memory."""

    __slots__ = ("_handle",)

    def __init__(self, path: Path) -> None:
        self._handle = path.open("wb")

    def write(self, line: str) -> None:
        # `surrogatepass`: a port that hands over lines of its own may hand over a lone surrogate,
        # which the replay must give back exactly as it was given.
        data = line.encode("utf-8", "surrogatepass")
        self._handle.write(len(data).to_bytes(_FRAME_LENGTH_BYTES, "big"))
        self._handle.write(data)

    def close(self) -> None:
        self._handle.close()


class _CapturingFold:
    """A report fold that also writes each line it is given to the replay. A failure of the write is
    held and raised after the read, never raised into it: the read treats an `OSError` from a fold
    as the source failing, and a scratch that cannot be written is not a source that cannot be
    read."""

    __slots__ = ("fold", "_writer", "failure")

    def __init__(self, fold: _ReportFold, writer: _ReplayWriter) -> None:
        self.fold = fold
        self._writer = writer
        self.failure: OSError | None = None

    def add_line(self, line: str) -> None:
        self.fold.add_line(line)
        if self.failure is None:
            try:
                self._writer.write(line)
            except OSError as failure:
                self.failure = failure


class _AgentsAttempt:
    """What `agents` reads one stream through. `original` is the report `read_report_result` gives,
    or the failure it raises; the source log is read once for it, and every logical line is kept in
    scratch storage so that the same input can be read again without opening the source twice.
    `metrics` is the `metrics.jsonl` outcome, read the first time any use of the attempt reaches
    it and the same outcome after that. A source that could not be read has a state and a reason and
    no replay, so nothing it read can reach a report."""

    def __init__(
        self,
        reader: stream_usage.Reader,
        scratch: Path,
        *,
        prefix: str | None,
        where: tuple[tuple[str, str], ...],
        comparison: tuple[str, str, str] | None,
    ) -> None:
        self._reader: stream_usage.Reader | None = reader
        self._replay_path = scratch / _REPLAY_FILE
        self._prefix = prefix
        self._where = where
        self._comparison = comparison
        self._logs: _FoldOutcome | None = None
        self._metrics: _FoldOutcome | None = None

    def _read(self, name: str, new_fold: Any) -> _FoldOutcome:
        reader = self._reader
        assert reader is not None, "the attempt is closed"
        return _reading_through(reader.files)(reader.directory / name, new_fold)

    def _logs_outcome(self) -> _FoldOutcome:
        if self._logs is None:
            writer = _ReplayWriter(self._replay_path)
            capture: list[_CapturingFold] = []

            def new_fold() -> _CapturingFold:
                capture.append(
                    _CapturingFold(
                        _ReportFold(
                            prefix=self._prefix, where=self._where, comparison=self._comparison
                        ),
                        writer,
                    )
                )
                return capture[0]

            try:
                outcome = self._read(stream_usage.LOGS_FILE, new_fold)
            finally:
                writer.close()
            if outcome.state is stream_usage.ReadState.READ:
                if capture[0].failure is not None:
                    raise capture[0].failure
                outcome = _FoldOutcome(state=outcome.state, fold=capture[0].fold)
            self._logs = outcome
        return self._logs

    def metrics(self) -> _FoldOutcome:
        if self._metrics is None:
            self._metrics = self._read(stream_usage.METRICS_FILE, _MetricFold)
        return self._metrics

    def original(self) -> stream_usage.ReportResult:
        """`read_report_result`'s answer: the same steps in the same order as `_read_report`."""
        logs = self._logs_outcome()
        if logs.state is not stream_usage.ReadState.READ:
            return stream_usage.ReportResult(state=logs.state, reason=logs.reason)
        logs.fold.ranked_rows()  # the logs alone settle the rows, before any metric is read
        metrics = self.metrics()
        report = logs.fold.report(metrics.fold, metrics.state, metrics.reason)
        return stream_usage.ReportResult(state=stream_usage.ReadState.READ, report=report)

    def recover(self) -> _Recovery | None:
        """The report rebuilt without the sessions `agents` cannot put together, with the ones to
        name; `None` when the source could not be read or when no session is in that class, so the
        caller keeps the original failure. The replay is diagnosed, then folded again into a fresh
        report with the diagnosed sessions' requests dropped, beside the metrics outcome the
        original read already holds. A failure outside the class that the rebuild meets raises."""
        logs = self._logs_outcome()
        if logs.state is not stream_usage.ReadState.READ:
            return None
        diagnosis = _diagnose(self.replay(), prefix=self._prefix, where=self._where)
        if not diagnosis.excluded:
            return None
        fold = _ReportFold(
            prefix=self._prefix,
            where=self._where,
            comparison=self._comparison,
            excluded_sessions=diagnosis.excluded,
        )
        for line in self.replay():
            fold.add_line(line)
        fold.ranked_rows()  # the logs alone settle the rows, before any metric is read
        metrics = self.metrics()
        report = fold.report(metrics.fold, metrics.state, metrics.reason)
        result = stream_usage.ReportResult(state=stream_usage.ReadState.READ, report=report)
        return _Recovery(result=result, left_out=diagnosis.left_out)

    def replay(self) -> Iterator[str]:
        """Every logical line of the source read, in arrival order, exactly as it was given."""
        with self._replay_path.open("rb") as handle:
            while header := handle.read(_FRAME_LENGTH_BYTES):
                size = int.from_bytes(header, "big")
                yield handle.read(size).decode("utf-8", "surrogatepass")

    def close(self) -> None:
        """Let go of everything read: nothing report-sized outlives the attempt."""
        self._reader = None
        self._logs = None
        self._metrics = None


@contextmanager
def _agents_read(
    reader: stream_usage.Reader,
    *,
    prefix: str | None,
    where: tuple[tuple[str, str], ...],
    comparison: tuple[str, str, str] | None,
) -> Iterator[_AgentsAttempt]:
    """The attempt `agents` makes at one stream. Its scratch storage comes from the reader's port
    and is removed when the `with` ends, on every exit; an error from that storage is raised."""
    with reader.files.temporary_directory() as scratch:
        attempt = _AgentsAttempt(
            reader, Path(scratch), prefix=prefix, where=where, comparison=comparison
        )
        try:
            yield attempt
        finally:
            attempt.close()


# ── Which sessions `agents` cannot put together ──────────────────────────────────────────────────


@dataclass(frozen=True)
class _LeftOut:
    """One session to name: its identity as its records carry it (`None` for the requests that
    carry none), the figures that could not be added up in `SUMMED_FIELDS` order, and whether its
    models could not be compared."""

    session_id: Any
    figures_not_added_up: tuple[str, ...]
    models_not_compared: bool


@dataclass(frozen=True)
class _Diagnosis:
    """`excluded` is every session the report must leave out, selected or not; `left_out` is the
    ones among them the `--where` selects a request of, which are the ones named."""

    excluded: frozenset
    left_out: tuple[_LeftOut, ...]


@dataclass(frozen=True)
class _Recovery:
    """What `recover` gives: the report rebuilt without the sessions that could not be put together,
    and the ones among them to name."""

    result: stream_usage.ReportResult
    left_out: tuple[_LeftOut, ...]


class _FigureEvidence:
    """One figure of one row, taken a value at a time with `_Total` so the answer is `agents`'s own,
    and whether any one value was too large for a float on its own, which is outside the class."""

    __slots__ = ("_total", "_oversized", "_is_cost")

    def __init__(self, *, is_cost: bool) -> None:
        self._total = _Total()
        self._oversized = False
        self._is_cost = is_cost

    def add(self, value: int | float) -> None:
        self._oversized = self._oversized or not _fits_a_float(value)
        self._total.add(value)

    def cost(self) -> int | float | None:
        """The total, or `None` when it cannot be taken."""
        try:
            return self._total.result()
        except (OverflowError, ValueError):
            return None

    def cannot_be_added(self) -> bool:
        if self._oversized:
            return False
        return _cannot_be_added(self._total) if self._is_cost else self.cost() is None


class _ModelKinds:
    """The kinds of model one row holds: text, a number or boolean, or something no set can hold."""

    __slots__ = ("text", "scalar", "other")

    def __init__(self) -> None:
        self.text = self.scalar = self.other = False

    def add(self, model: Any) -> None:
        if model is None:
            return
        if isinstance(model, str):
            self.text = True
        elif isinstance(model, (int, float)):
            self.scalar = True
        else:
            self.other = True

    def cannot_be_compared(self) -> bool:
        return self.text and self.scalar and not self.other


class _RowEvidence:
    """What the diagnosis keeps of one unprefixed row: the six figures over all its records and over
    the ones the `--where` selects, its models, and the selected cost for the cross-row check."""

    __slots__ = ("whole", "selected_figures", "models", "selected_count")

    def __init__(self) -> None:
        self.whole = tuple(_FigureEvidence(is_cost=name == "cost_usd") for name in _FIGURES)
        self.selected_figures = tuple(
            _FigureEvidence(is_cost=name == "cost_usd") for name in _FIGURES
        )
        self.models = _ModelKinds()
        self.selected_count = 0

    def add(self, record: stream_usage.LogRecord, *, shown: bool) -> None:
        attrs = record.record_attrs
        self.models.add(attrs.get("model"))
        for index, name in enumerate(_FIGURES):
            value = stream_usage.as_number(attrs.get(name))
            self.whole[index].add(value)
            if shown:
                self.selected_figures[index].add(value)
        self.selected_count += shown


_FIGURES = stream_usage.SUMMED_FIELDS


class _CostSummary:
    """A shown row's cost, ranked by `_by_cost` as the row itself is."""

    __slots__ = ("session_id", "cost_usd")

    def __init__(self, session_id: Any, cost_usd: int | float) -> None:
        self.session_id = session_id
        self.cost_usd = cost_usd


def _diagnose(
    lines: Any, *, prefix: str | None, where: tuple[tuple[str, str], ...]
) -> _Diagnosis:
    """Diagnose the replayed `lines` against the rules for a session `agents` cannot put together:
    a figure of one of its rows that cannot be added up, the same figure's cost over its shown rows,
    or models of one row that are text and not text together. Rows are the unprefixed rows. A line
    the parser refuses, and a record whose row key cannot be hashed, add nothing: they fail again
    where the report is rebuilt."""
    rows: dict[tuple, _RowEvidence] = {}
    for line in lines:
        try:
            records = stream_usage.read_log_lines([line]).records
        except Exception:  # raised again by the rebuild, which is where it is reported
            continue
        for record in records:
            if not stream_usage.api_request_records((record,)):
                continue
            try:
                key = _row_key(record, None)
                evidence = rows.get(key)
                if evidence is None:
                    evidence = rows[key] = _RowEvidence()
            except TypeError:  # a key part that cannot be hashed
                continue
            shown = bool(stream_usage.api_request_records((record,), where, prefix=prefix))
            evidence.add(record, shown=shown)

    cost_index = _FIGURES.index("cost_usd")
    failed: dict[Any, set[int]] = {}
    models: set[Any] = set()
    selected: set[Any] = set()
    summaries: list[_CostSummary] = []
    unranked: set[Any] = set()  # sessions whose shown rows cannot all be ranked by a cost
    for key, evidence in rows.items():
        session_id = key[0]
        found = failed.setdefault(session_id, set())
        for index in range(len(_FIGURES)):
            whole, chosen = evidence.whole[index], evidence.selected_figures[index]
            if whole.cannot_be_added() or chosen.cannot_be_added():
                found.add(index)
        if evidence.models.cannot_be_compared():
            models.add(session_id)
        if evidence.selected_count:
            selected.add(session_id)
            chosen_cost = evidence.selected_figures[cost_index]
            cost = chosen_cost.cost()
            if cost is None or not _fits_a_float(cost) or chosen_cost._oversized:
                unranked.add(session_id)
            else:
                summaries.append(_CostSummary(session_id, cost))
    totals: dict[Any, _Total] = {}
    for summary in stream_usage._by_cost(tuple(summaries)):
        totals.setdefault(summary.session_id, _Total()).add(summary.cost_usd)
    for session_id, total in totals.items():
        if session_id not in unranked and _cannot_be_added(total):
            failed[session_id].add(cost_index)

    excluded = frozenset(
        session_id for session_id, found in failed.items() if found or session_id in models
    )
    left_out = tuple(
        _LeftOut(
            session_id=session_id,
            figures_not_added_up=tuple(_FIGURES[index] for index in sorted(failed[session_id])),
            models_not_compared=session_id in models,
        )
        for session_id in failed
        if session_id in excluded and session_id in selected
    )
    return _Diagnosis(excluded=excluded, left_out=left_out)
