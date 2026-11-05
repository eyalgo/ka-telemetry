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
import json
import math
from collections import OrderedDict
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, fields, replace
from enum import Enum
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

    def sums_leaving_out_unaddable(self, *, cost_must_print: bool) -> list[int | float | None]:
        """The sums as `sums` gives them, except that one which cannot be added up is `None` and
        the others are kept, each judged on its own. With `cost_must_print`, a whole-number
        `cost_usd` too large for the float the text report prints it as is such a sum too. A sum
        that comes out as `inf`, `-inf` or `nan` is a sum: finiteness is not the test."""
        finished: list[int | float | None] = []
        for name, total in zip(self._names, self._totals):
            try:
                value: int | float | None = total.result()
            except (OverflowError, ValueError):
                value = None
            else:
                if cost_must_print and name == "cost_usd" and not _fits_a_float(value):
                    value = None
            finished.append(value)
        return finished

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


def _session_sort_key(session: Any) -> tuple[int, Any]:
    """The key every session-id ordering sorts by, so ids held as text and ids held as numbers sort
    together: text first, compared as text, then numbers and booleans, each compared by its own
    value (a boolean as `0` or `1`). The id itself is the second component, untouched: it is never
    turned into text, an integer is never turned into a float, and a number that has no place in an
    order (`NaN`) is accepted and promised none. A caller that treats a missing or falsy session as
    an empty id does so before asking for the key."""
    return (0, session) if isinstance(session, str) else (1, session)


def _agent_type_sort_key(agent_type: Any) -> tuple[int, Any]:
    """The key a session's agent types are ordered by, so a type held as text and one held as a
    number or a boolean sort together: first the empty ones (absent, `0`, `false`, `""`), which tie
    and so keep the order they were first read in; then text, compared as text; then every other
    number or boolean, each by its own value (a boolean as `0` or `1`). The type itself is the
    second component, untouched: it is never turned into text, an integer is never turned into a
    float, and a number that has no place in an order (`NaN`) is accepted and promised none."""
    if not agent_type:
        return (0, "")
    return (1, agent_type) if isinstance(agent_type, str) else (2, agent_type)


def _subagent_sort_key(row: stream_usage.SubagentRow) -> tuple[tuple[int, Any], tuple[int, Any]]:
    """The one key every completed-agent row ordering sorts by, the folded rows and the batch rows
    alike: the session as the session ordering reads it (a missing or falsy id is the empty id),
    then the agent type as `_agent_type_sort_key` reads it. It orders rows and groups none."""
    return (_session_sort_key(row.session_id or ""), _agent_type_sort_key(row.agent_type))


def _is_numeric_agent_type(agent_type: Any) -> bool:
    """Whether `agent_type` is held as a number or a boolean other than `0` and `false`: the
    values the reports show as held, which `check` does not show at all."""
    return isinstance(agent_type, (int, float)) and bool(agent_type)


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
            self._rows = tuple(sorted(built, key=_subagent_sort_key))
        return self._rows

    def numeric_agent_types(self) -> tuple:
        """The numeric agent types of every session, each once, by value, in the order of the
        values. The groups are read in the order their first record arrived, so of two equal
        values the first arriving is the one named. A tuple the caller owns; it raises nothing,
        and is read after `rows`, which releases any held failure."""
        named: dict[Any, Any] = {}
        for _, agent_type in self._groups:
            if _is_numeric_agent_type(agent_type):
                named.setdefault(agent_type, agent_type)
        return tuple(sorted(named))

    def numeric_agent_type_sessions(self) -> tuple[tuple[Any, Any], ...]:
        """One `(session_id, agent_type)` pair, as held, for each numeric completed-agent row, in
        the order `rows` gives those rows: never arrival order, and never the value-only summary
        above. A tuple the caller owns; read after `rows`, which releases any held failure."""
        return tuple(
            (row.session_id, row.agent_type)
            for row in self.rows()
            if _is_numeric_agent_type(row.agent_type)
        )


# ── One side of `--compare` ──────────────────────────────────────────────────


class TotalsMode(str, Enum):
    """How a `--compare` side finishes a sum across sessions. `STRICT` keeps every failure; `TEXT`
    and `JSON` leave out a cross-session figure that cannot be added up, and `TEXT` also one the
    text report cannot print. A `str` as well, so the spelling `"text"` is the member `TEXT`."""

    STRICT = "strict"
    TEXT = "text"
    JSON = "json"


def _checked_mode(totals_mode: TotalsMode | str) -> TotalsMode:
    """The mode `totals_mode` names; a value that is none of the three modes raises `ValueError`."""
    try:
        return TotalsMode(totals_mode)
    except ValueError:
        modes = [mode.value for mode in TotalsMode]
        raise ValueError(f"totals_mode must be one of {modes}, not {totals_mode!r}") from None


_NO_SESSION_YET = object()


class _CompareSide:
    """The records one `--compare` value matched: the runs they came from, their six sums, and
    whether they came from more than one session (`None`, for a request that carries no session,
    is a session like any other), which is the only case a sum can be left out of."""

    __slots__ = ("matched", "_runs", "_figures", "_session", "_spans_sessions")

    def __init__(self) -> None:
        self.matched = False
        self._runs: set[str] = set()
        self._figures = _Figures(stream_usage.SUMMED_FIELDS)
        self._session: Any = _NO_SESSION_YET
        self._spans_sessions = False

    def add(self, record: stream_usage.LogRecord, prefix: str | None) -> None:
        self.matched = True
        self._runs.add(stream_usage._run_key(record, prefix))
        self._figures.add(record)
        session = record.record_attrs.get(_SESSION_ID_KEY)
        if self._session is _NO_SESSION_YET:
            self._session = session
        elif session is not self._session and session != self._session:
            self._spans_sessions = True

    def group(
        self, value: str, *, totals_mode: TotalsMode | str = TotalsMode.STRICT
    ) -> stream_usage.CompareGroup | None:
        """The side's group, or `None` when nothing matched. In `text` or `json` mode a sum over
        more than one session that cannot be added up is `None` in the group, as is the mean
        derived from it; `strict` raises, as does a sum over a single session in any mode."""
        if not self.matched:
            return None
        mode = _checked_mode(totals_mode)
        if mode is TotalsMode.STRICT or not self._spans_sessions:
            sums: list[int | float | None] = list(self._figures.sums())
        else:
            sums = self._figures.sums_leaving_out_unaddable(cost_must_print=mode is TotalsMode.TEXT)
        return _compare_group_of(
            value,
            len(self._runs),
            stream_usage.CompareTotals(**dict(zip(stream_usage.SUMMED_FIELDS, sums))),
            self._figures.invalid_counts(),
        )


def _compare_group_of(
    value: str,
    run_count: int,
    totals: stream_usage.CompareTotals,
    invalid_values: dict[str, int],
) -> stream_usage.CompareGroup:
    """One compare side from its value, the runs it came from, its six sums and the counts of
    values left out of them: each sum divided by the run count, none when there are no runs. A sum
    that is `None` has a mean that is `None`. The one body behind `stream_usage.compare` and the
    folded report."""

    def mean_of(total: int | float | None) -> float | None:
        if total is None:
            return None
        return total / run_count if run_count else 0.0

    mean_per_run = stream_usage.CompareTotals(
        **{figure.name: mean_of(getattr(totals, figure.name)) for figure in fields(totals)}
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
    when A's is not zero. Both are `None` unless both sides matched something and both sides'
    mean cost is available."""
    diff = None
    ratio = None
    if (
        a is not None
        and b is not None
        and a.mean_cost_per_run is not None
        and b.mean_cost_per_run is not None
    ):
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


def _without_structured_session(raw_line: str) -> tuple[str, bool]:
    """`raw_line`, one `metrics.jsonl` line, without the `session.id` of each cost data point whose
    effective value (the last entry of the key, as `_flatten_attributes` reads it) is a list or an
    object, and whether any was removed. Every entry of the key goes, so an earlier duplicate cannot
    take its place. The line is first held to the legacy parser's admission test (`_cost_datapoints`
    walks the complete export), so a line the parser skips is returned as it is and names nothing.
    A line with nothing to remove is returned as it is."""
    try:
        outer = json.loads(raw_line.strip())
    except (ValueError, TypeError):
        return raw_line, False
    body = outer.get("body") if isinstance(outer, dict) else None
    if not isinstance(body, dict) or not body:
        return raw_line, False
    points = stream_usage._cost_datapoints(body)
    if points is None:
        return raw_line, False
    removed = False
    for point in points:
        attributes = point.get("attributes")
        if not isinstance(attributes, list):
            continue
        effective = stream_usage._flatten_attributes(attributes).get(_SESSION_ID_KEY)
        if isinstance(effective, (list, dict)):
            point["attributes"] = [
                attribute
                for attribute in attributes
                if not (isinstance(attribute, dict) and attribute.get("key") == _SESSION_ID_KEY)
            ]
            removed = True
    return (json.dumps(outer), True) if removed else (raw_line, False)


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
        "_omit_structured_session",
        "session_removed",
    )

    def __init__(self, omit_structured_session: bool = False) -> None:
        self.skipped = 0
        self.invalid_cost_values_by_session: dict[str, int] = {}
        self._cost_by_session: dict[Any, float] = {}
        self._parse = _Held()
        self._sessions = _Held()
        # A command that opts in reads each cost data point without a `session.id` that is a list
        # or an object; `session_removed` says one was, and is only read from a finished fold, so a
        # file that failed to read names nothing.
        self._omit_structured_session = omit_structured_session
        self.session_removed = False

    def add_line(self, raw_line: str) -> None:
        if self._parse.failure is not None:
            return
        removed = False
        if self._omit_structured_session:
            raw_line, removed = _without_structured_session(raw_line)
        try:
            parsed = stream_usage._parse_metric_lines([raw_line])
        except Exception as failure:  # raised where the whole file's parse would raise
            self._parse.hold(failure)
            return
        self.session_removed = self.session_removed or removed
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


class _MetricLineCount:
    """The unreadable lines of `metrics.jsonl`, counted and nothing else: the read `agents` and
    `check` make of a metrics file beside logs they could not read, so that its coverage can be
    stated. It keeps a line counter only, takes the same JSON and body decisions as
    `_parse_metric_lines`, and leaves the shape of the cost path to the one admission both share,
    `_cost_datapoints`. It flattens no attribute, converts no cost and groups no session, so a
    file of any length, with a different session on every line or a cost too large for a float,
    holds one counter. A line too deeply nested for the JSON reader counts as unreadable here,
    where the report's own parse would stop on it: this read states a count and must not stop."""

    __slots__ = ("skipped",)

    def __init__(self) -> None:
        self.skipped = 0

    def add_line(self, raw_line: str) -> None:
        line = raw_line.strip()
        if not line:
            return
        try:
            outer = json.loads(line)
        except (ValueError, TypeError, RecursionError):
            self.skipped += 1
            return
        body = outer.get("body") if isinstance(outer, dict) else None
        if not isinstance(body, dict) or not body or stream_usage._cost_datapoints(body) is None:
            self.skipped += 1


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
        project: Callable[[stream_usage.LogRecord], stream_usage.LogRecord] | None = None,
    ) -> None:
        self._prefix = prefix
        self._where = where
        self._comparison = comparison
        # What every record is read through before it is selected, grouped or compared. None by
        # default, so every other caller folds the records as they were received.
        self._project = project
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
            self._add_record(record if self._project is None else self._project(record))

    @property
    def skipped_lines(self) -> int:
        """The unreadable lines of the whole source, whatever the options excluded or filtered."""
        return self._skipped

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

    def numeric_agent_types(self) -> tuple:
        """The numeric agent types of the mixed sessions this fold read, once `report` has
        finished the completed-agent rows (`_SubagentTable.numeric_agent_types`)."""
        return self._completed.numeric_agent_types()

    def numeric_agent_type_sessions(self) -> tuple[tuple[Any, Any], ...]:
        """The session and agent type of each numeric completed-agent row, in the order of the
        rows (`_SubagentTable.numeric_agent_type_sessions`)."""
        return self._completed.numeric_agent_type_sessions()

    def report(
        self,
        metrics: _MetricFold | None,
        metrics_state: stream_usage.ReadState,
        metrics_reason: str | None,
        totals_mode: TotalsMode | str = TotalsMode.STRICT,
    ) -> stream_usage.StreamReport:
        """The finished report. `metrics` is the fold of a metrics file that was read, or `None`
        for one that was not (absent, or a failed read); `metrics_state` and `metrics_reason` are
        that read's outcome. `totals_mode` is how the `--compare` sides finish their sums
        (`_CompareSide.group`)."""
        rows = self.ranked_rows()
        if metrics is not None:
            metrics.release_parse()
        checks = None
        if metrics_state in (stream_usage.ReadState.READ, stream_usage.ReadState.NOTHING_RECEIVED):
            checks = self._checks(rows, metrics)
        compare_result = self._compare_result(totals_mode)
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

    def _compare_result(self, totals_mode: TotalsMode | str) -> stream_usage.CompareResult | None:
        if self._comparison is None:
            return None
        attr, a_value, b_value = self._comparison
        return _compare_result_of(
            attr,
            a_value,
            b_value,
            self._sides[0].group(a_value, totals_mode=totals_mode),
            self._sides[1].group(b_value, totals_mode=totals_mode),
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
    # The lines of the whole file that hold anything but white space, whatever the fold made of
    # them: counted as the file is read, and published only with a read that came to its end.
    source_lines: int = 0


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
    source_lines = 0
    try:
        for line in _logical_lines(handle):
            fold.add_line(line)
            source_lines += bool(line.strip())
    except OSError as read_failure:
        failure = read_failure
    finally:
        try:
            handle.close()
        except OSError as close_failure:
            failure = failure or close_failure
    if failure is not None:
        return _failed(files, path, failure)
    return _FoldOutcome(state=stream_usage.ReadState.READ, fold=fold, source_lines=source_lines)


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
            # Without its traceback: that points at this frame, and this frame at the check, so a
            # row pushed out of the working set would wait for a full collection to be freed, and
            # the rows of many sessions would pile up.
            self._failure = failure.with_traceback(None)

    def validate(self) -> None:
        """Raise what building this row's models raises."""
        if self._failure is not None:
            raise self._failure

    def cannot_be_compared(self) -> bool:
        """Whether building this row's models raises, which for the models a row holds once a
        structured one is read past is a text model beside a number or a boolean."""
        return self._failure is not None


_COST_INDEX = stream_usage.SUMMED_FIELDS.index("cost_usd")
# The session the lookup files a record under when its own `session.id` was read past: `agents`
# counts such a record under no session, so it is no session's, and its row in the other sessions'
# store stays its own. The shared group takes it in as `agents` does, under the key `None`.
_SESSION_READ_PAST = "\x00a session.id read past"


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

    __slots__ = (
        "session_id",
        "session",
        "session_ids",
        "_keyed_by_session",
        "_totals",
        "_oversized",
        "_models",
    )

    def __init__(self) -> None:
        self.session_id: str | None = None
        # The session as every record of the row has it, the key's first part.
        self.session: Any = None
        # The sessions the records of a row keyed by its session name: more than one only where
        # keys equal in Python (`1`, `1.0` and `True`) are one row, which `agents` builds as one.
        self.session_ids: tuple[str, ...] = ()
        self._keyed_by_session = False
        self._totals = tuple(_Total() for _ in stream_usage.SUMMED_FIELDS)
        self._oversized = 0  # a bit for each figure that met a value too large for a float
        self._models = _ModelCheck()

    def add(self, record: stream_usage.LogRecord) -> None:
        attrs = record.record_attrs
        if self.session_id is None:
            self.session_id = str(stream_usage._attr(record, _SESSION_ID_KEY))
            # Every record of a row shares its key, whose first part is this attribute.
            self.session = attrs.get(_SESSION_ID_KEY)
            self._keyed_by_session = self.session not in (None, _SESSION_READ_PAST)
            if self._keyed_by_session:
                self.session_ids = (self.session_id,)
        elif self._keyed_by_session and type(attrs.get(_SESSION_ID_KEY)) is not str:
            # A later record whose key is equal to the row's in Python and is not the same text.
            self._note_session(str(stream_usage._attr(record, _SESSION_ID_KEY)))
        for index, (total, name) in enumerate(zip(self._totals, stream_usage.SUMMED_FIELDS)):
            number = stream_usage.as_number(attrs.get(name))
            if not _fits_a_float(number):
                self._oversized |= 1 << index
            total.add(number)
        self._models.add(record)

    def _note_session(self, session_id: str) -> None:
        if session_id not in self.session_ids:
            self.session_ids += (session_id,)

    def validate(self) -> None:
        """Raise what building this row raises: its models first, then its sums."""
        self._models.validate()
        for total in self._totals:
            total.result()

    def validate_models(self) -> None:
        """Raise what building this row's models raises, and nothing about its sums."""
        self._models.validate()

    def leaves_the_session_out(self) -> bool:
        """Whether `agents` leaves out the session this row belongs to because of it: its models
        cannot be held and sorted, or one of its figures cannot be added up. A figure that met a
        single value too large for a float is not one of those: `agents` cannot leave a session out
        for it and stops."""
        if self._models.cannot_be_compared():
            return True
        for index, total in enumerate(self._totals):
            if self._oversized & (1 << index):
                continue
            if index == _COST_INDEX:
                if _cannot_be_added(total):
                    return True
                continue
            try:
                total.result()
            except (OverflowError, ValueError):
                return True
        return False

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

    def ranks_whatever_its_models(self) -> bool:
        """Whether `agents` ranks this row by its cost and leaves its session out if the ranked
        costs do not add, whichever models it holds: the row names its session on its own record,
        and its cost converts to a float. Valid once the row has validated."""
        return self._keyed_by_session and _fits_a_float(self.cost())


# How many rows' checks the lookup keeps in memory at once. A row beyond this waits in the scratch
# directory until a record reaches it again, so the lookup's memory is this many rows and the asked
# ids, however many rows the file has.
_RESIDENT_ROWS = 1024
_ROWS_FILE = "rows.db"
_OTHER_ROWS_FILE = "other_rows.db"
_SESSION_ROWS_FILE = "session_rows.db"
_VERDICTS_FILE = "verdicts.db"
_NUMERIC_ROWS_FILE = "numeric_rows.db"
_SHARED_ROWS_FILE = "shared_rows.db"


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

    def __init__(
        self, directory: Path, file_name: str = _ROWS_FILE, new_check: Callable[[], Any] = _RowCheck
    ) -> None:
        self._directory = directory
        self._file_name = file_name  # the database in the scratch directory
        self._new_check = new_check  # what a key's first record meets: a row's check by default
        self._resident: OrderedDict[tuple, list[Any]] = OrderedDict()  # key -> [row id, check]
        self._database: Any = None
        # Each `NaN` object a written key held, by position, kept alive so its identity holds; JSON
        # gives one shared `NaN`, so this holds one float at most for a stream.
        self._nans: list[float] = []

    def add(self, key: tuple, item: Any) -> None:
        entry = self._resident.get(key)
        if entry is None:
            entry = self._stored(key) or [None, self._new_check()]
            self._resident[key] = entry
            if len(self._resident) > _RESIDENT_ROWS:
                self._push_out(keep=max(1, _RESIDENT_ROWS // 2))
        else:
            self._resident.move_to_end(key)
        entry[1].add(item)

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


class _SessionVerdict:
    """What the lookup keeps of one session it was not asked about, from the rows of it that either
    leave it out or stop `agents`: whether `agents` leaves the session out, which drops all of its
    requests, and whether some row of it stops `agents` for every session. A row that stops it and
    does not leave its session out holds a single value too large for a float, which `agents`
    cannot leave a session out for. A session left out stops nothing, wherever the stopping row
    sits: its requests are not in the report that is rebuilt. Kept in a store of its own
    (`_ScratchRowChecks`), a row at a time, so the arrival order of the rows does not matter and
    nothing grows with the sessions in memory. An asked session is judged the same way, from the
    rows of the asked store: one `agents` leaves out is left out of the answer alone, and a row
    of it that would stop `agents` stops nothing. `session` and `session_ids` say which session
    this is, and every text a session equal to it in Python goes by."""

    __slots__ = ("left_out", "stops", "session", "session_ids")

    def __init__(self) -> None:
        self.left_out = False
        self.stops = False
        self.session: Any = None
        self.session_ids: tuple[str, ...] = ()

    def add(self, row: _RowCheck) -> None:
        self.left_out = self.left_out or row.leaves_the_session_out()
        self.stops = self.stops or row.stops_agents()
        self.session = row.session
        self.session_ids += tuple(name for name in row.session_ids if name not in self.session_ids)

    def stops_the_command(self) -> bool:
        return self.stops and not self.left_out


_COSTS_FILE = "costs.db"
# A session ranked whole, whatever groups its rows came from; and the one group of the report keys
# that are not equal to themselves.
_WHOLE = object()
_NOT_A_NUMBER = object()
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

    A session is judged only when each of its rows can be ranked (`_add_session_row_cost` says when
    one can), because a session `agents` stops on for another reason is not one it stops on for
    this. A cost that is not a
    number has no rank, and the session holding one is not judged either. A session named on a
    record and by the resource alone is judged group by group: `agents` ranks the costs of each
    report group apart, so `add` takes the group a row belongs to, and the session fails when any
    of its groups does and the costs of all its rows fail too: `agents` looks for a group to leave
    out only once the report of those rows cannot be built, so a group's negative costs that
    overflow alone leave nothing out where a higher cost of another group brings the sum back. A
    group of its own is a slot beyond the asked sessions' own, and only the sessions named both ways
    have more than one, so the slots stay bounded by the asked ids.
    Costs wait in a bounded
    list and are written to a database in the scratch directory when it fills, to be read back in
    order, one slot after another, so nothing here grows with the number of rows. Equal costs
    are interchangeable in a total, so their order is not kept."""

    def __init__(
        self, directory: Path, asked: tuple[str, ...], file_name: str = _COSTS_FILE
    ) -> None:
        self._directory = directory
        self._file_name = file_name  # the database in the scratch directory
        self._index = {session_id: number for number, session_id in enumerate(asked)}
        self._asked = asked
        # The asked session each slot belongs to: the first slots are the sessions' own, whole.
        self._owner: list[int] = list(range(len(asked)))
        self._slots: dict[tuple[int, Any], int] = {}
        self._waiting: list[tuple[int, int | float]] = []
        self._database: Any = None
        self._unjudged: set[int] = set()

    def add(
        self, session_id: str, cost: int | float, *, prints_alone: bool, group: Any = _WHOLE
    ) -> None:
        """Keep the cost of one row of `session_id`, under the session whole and, where the session
        is judged group by group, in `group` as well. `group` is compared as Python compares the
        report's own group key."""
        number = self._index[session_id]
        for slot in (number,) if group is _WHOLE else (number, self._slot(number, group)):
            if not prints_alone or cost != cost:
                self._unjudged.add(slot)
                continue
            self._waiting.append((slot, cost))
            if len(self._waiting) >= _RESIDENT_ROWS:
                self._write_waiting()

    def _slot(self, number: int, group: Any) -> int:
        if group is _WHOLE:
            return number
        if group != group:  # not a number: each such value is unequal to every other, itself too
            group = _NOT_A_NUMBER
        slot = self._slots.get((number, group))
        if slot is None:
            slot = self._slots[(number, group)] = len(self._owner)
            self._owner.append(number)
        return slot

    def failing_sessions(self) -> frozenset[str]:
        """The asked sessions that print row by row and whose ranked costs cannot be added: a
        session judged whole by those costs, and one judged group by group by the costs of one of
        its groups once all its rows' costs fail as well, or hold one with no rank to tell by."""
        if self._database is None:
            totals: dict[int, _Total] = {}
            for number, cost in sorted(self._waiting, key=lambda entry: entry[1], reverse=True):
                totals.setdefault(number, _Total()).add(cost)
            failing = {number for number, total in totals.items() if _cannot_be_added(total)}
        else:
            failing = self._failing_stored()
        count = len(self._asked)
        judged = failing - self._unjudged
        by_a_group = {self._owner[slot] for slot in judged if slot >= count}
        apart = set(self._owner[count:])
        return frozenset(
            self._asked[number]
            for number in range(count)
            if (number in by_a_group and (number in failing or number in self._unjudged))
            or (number not in apart and number in judged)
        )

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

            database = sqlite3.connect(self._directory / self._file_name)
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


# What `agents` raises on data it cannot build; any other failure met by a fold is its storage's.
_FAILURES_OF_THE_DATA = (TypeError, ValueError, OverflowError)


class _SessionRowFold:
    """`logs.jsonl` folded one line at a time into what the asked sessions' pointers need: which
    asked sessions have an `api_request` row, whether every such row can be built, which other
    sessions `agents` leaves out, and whether anything else on the stream stops `agents` for every
    session. `add_line` decodes the line and sends each `api_request` record to one of two row
    checks under the row key `agents` groups it by: an asked session's, with the filter `agents
    --where session.id=` applies, and any other session's, which `agents` builds into its whole-
    session rows. An asked session's record goes into a third check too, under its effective
    session and its row key, so the costs a session is judged on are its own records' costs and not
    those of another session that shares a row key with it. A failure of a read, a store or a
    cleanup is held and raised by `matches`, after the read has settled, as the report fold does,
    so a read that fails is a failed read first, and no partial answer comes out of it.

    It reads the stream in one of two ways, told by `reading_past`. Reading past, it takes a list
    or an object off a record's model and row keys before the record is grouped, as `agents` does,
    and it leaves a session out when `agents` would (text beside a number in one row, a figure of
    one row that cannot be added up), asked or not. An unasked session left out stops nothing; an
    asked one is left out of the answer alone, with all its rows, whatever order its records and
    the asked ids come in, and the other asked sessions keep their place. A session left out stops
    nothing, wherever its stopping row sits. The requests that name no session on the record are
    one group to `agents`, whichever resource names a session for them. The group is judged as
    `agents` judges it, from its complete rows (`shared_rows`, fed before a record goes to either
    side), and one `agents` leaves out takes away the sessions named only on the resource and
    nothing from a session named on its records. A session with requests that only the resource
    names for it is judged by those requests as well, once every record has arrived
    (`_left_out_for_their_own_rows`), a session named on a record too included: a row of its own
    that `agents` cannot build or add up takes it out of the answer with all its rows, whoever
    shares the row key with it and whether or not they are asked. The costs of the rows that
    remain are ranked highest first, a number for a model or not, and a session named both ways is
    ranked group by group, the requests its records name apart from the ones only the resource
    names, as `agents` ranks the rows of each report group. Not reading past, it is the
    lookup as it was before: nothing is taken off, and an asked row `agents` cannot build, an
    unasked session's models that cannot be held, or its row that stops `agents`, stop the lookup,
    and `shared_rows` is `None`. `stopped` says, once `matches` has answered, whether something
    stopped `agents` for every session; there the answer is the one the lookup gave before, and a
    failure of the data a row held is raised by `raise_the_failure_of_a_stopped_stream`."""

    def __init__(
        self,
        asked: tuple[str, ...],
        *,
        rows: Any,
        others: Any,
        session_rows: Any,
        verdicts: Any,
        numeric_rows: Any,
        shared_rows: Any,
        costs: _CostOrder,
        reading_past: bool,
    ) -> None:
        self._asked = asked
        self._asked_set = frozenset(asked)
        self._reading_past = reading_past
        self._rows = rows
        self._others = others
        self._session_rows = session_rows
        self._verdicts = verdicts
        self._numeric_rows = numeric_rows
        self._shared_rows = shared_rows
        self._costs = costs
        self._matched: set[str] = set()
        # Which asked ids name themselves on a record, and which sit in the shared group through the
        # resource of a record there: bounded by the asked ids, whatever the group holds.
        self._named_on_a_record: set[str] = set()
        self._in_the_shared_group: set[str] = set()
        # The asked ids named on a record and, on other requests, by the resource alone. Known
        # only once every record has arrived, which `matches` settles before any cost is ranked.
        self._named_both_ways: frozenset[str] = frozenset()
        # What a row of the shared group raised before the group was judged whole. It is raised
        # only where `agents` stops, which keeps the answer the lookup gave before.
        self._shared_failure: Exception | None = None
        # Whether the asked or the unasked part of a shared row stops `agents` by itself, which is
        # as far as the lookup looked before the group was judged whole.
        self._a_shared_part_stops = False
        self._other_key_failed = False
        self._held = _Held()
        self._data_failure: Exception | None = None
        self._numeric_session = False
        self.stopped = False

    def add_line(self, raw_line: str) -> None:
        if self._held.failure is not None:
            return
        try:
            for record in stream_usage.read_log_lines([raw_line]).records:
                self._add_record(record)
        except Exception as failure:  # raised where `agents` would raise
            self._held.hold(failure)

    def close(self) -> None:
        _close_all(
            self._rows,
            self._others,
            self._session_rows,
            self._verdicts,
            self._numeric_rows,
            self._shared_rows,
            self._costs,
        )

    def release_a_failed_store(self) -> None:
        """Raise what the read held if it is not a failure of the data. The rest of what is held
        is what `agents` raises, and means something only to the lookup that answers; a store that
        failed is no part of any answer, and it ends the lookup whichever fold answers."""
        failure = self._held.failure
        if failure is not None and not isinstance(failure, _FAILURES_OF_THE_DATA):
            raise failure

    def _read(self, record: stream_usage.LogRecord) -> stream_usage.LogRecord:
        return _without_structured_values(record) if self._reading_past else record

    def _read_unasked(self, record: stream_usage.LogRecord) -> stream_usage.LogRecord:
        read = self._read(record)
        if read is record or _SESSION_ID_KEY in read.record_attrs:
            return read
        if _SESSION_ID_KEY not in record.record_attrs:
            return read
        attrs = {**read.record_attrs, _SESSION_ID_KEY: _SESSION_READ_PAST}
        return replace(read, record_attrs=attrs)

    def _add_record(self, record: stream_usage.LogRecord) -> None:
        if self._reading_past and isinstance(
            record.record_attrs.get(_SESSION_ID_KEY), (int, float)
        ):
            self._add_numeric_session_record(record)
        shown = stream_usage._attr(record, _SESSION_ID_KEY)
        session_id = None if shown is None else str(shown)
        if session_id not in self._asked_set:
            self._add_unasked_record(self._read_unasked(record))
            return
        where = ((_SESSION_ID_KEY, session_id),)
        record = self._read(record)
        if not stream_usage.api_request_records((record,), where, prefix=None):
            return
        self._matched.add(session_id)
        key = _row_key(record, None)
        self._rows.add(key, record)
        # The same record again, under its effective session: a stream that names its sessions on
        # the resource gives their records one row key, and the cost each session is judged on is
        # that session's own.
        self._session_rows.add((session_id, key), record)
        self._add_to_the_shared_group(record, key, session_id)

    def _add_numeric_session_record(self, record: stream_usage.LogRecord) -> None:
        """Keep a record of a session named by a number, asked or not, in rows of its own: `1`,
        `1.0` and `True` are one session to `agents` whichever of them was asked about."""
        self._numeric_session = True
        read = self._read(record)
        if not stream_usage.api_request_records((read,)):
            return
        try:
            key = _row_key(read, None)
            hash(key)
        except TypeError:  # noted where the record is kept
            return
        self._numeric_rows.add(key, read)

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
        self._add_to_the_shared_group(record, key, None)

    def _add_to_the_shared_group(
        self, record: stream_usage.LogRecord, key: tuple, asked_id: str | None
    ) -> None:
        """Keep an accepted `api_request` record in the shared group's complete rows when it names
        no session on the record itself, whichever resource names one and whether or not it is
        asked about: `agents` holds all of them as one session, and a row of it is built from the
        records of every session on the resource. A `session.id` holding null, or a list or an
        object read past, names none. `asked_id` is the asked session the record belongs to, `None`
        for one that was not asked; which asked ids sit in the group, and which name themselves on
        a record, is all this keeps of where a record came from."""
        if self._shared_rows is None:
            return
        if record.record_attrs.get(_SESSION_ID_KEY) not in (None, _SESSION_READ_PAST):
            if asked_id is not None:
                self._named_on_a_record.add(asked_id)
            return
        self._shared_rows.add((None, *key[1:]), record)
        if asked_id is not None:
            self._in_the_shared_group.add(asked_id)

    def _add_session_row_cost(
        self, check: Any, left_out: frozenset[str], own_rows_judged: frozenset[str] = frozenset()
    ) -> None:
        """Rank the cost of one row of one asked session, as that session alone has it. A row that
        cannot be built on its own stays unjudged: the shared rows, or for a session named only on
        the resource its own rows (`own_rows_judged`, which `_left_out_for_their_own_rows` already
        judged), decided whether the session is left out, and a session is left out for a cost
        only if it can be shown to have one. A session left out already is not ranked. Reading
        past, a model that is not text does not keep a row off the ranking, as it does not in
        `agents`; a session in `own_rows_judged` has its models judged already, so what keeps its
        cost off the ranking is a cost too large for a float, which `agents` stops on. A session
        named both ways is ranked group by group, the way `agents` ranks the rows of each report
        group: the requests only the resource names for it are one group, and the requests whose
        own record names it are a group for each session value they hold."""
        if check.session_id in left_out:
            return
        try:
            check.validate()
            cost, prints_alone = check.cost(), check.prints_alone()
            if self._reading_past:
                prints_alone = prints_alone or check.ranks_whatever_its_models()
                prints_alone = prints_alone or (
                    check.session_id in own_rows_judged and _fits_a_float(cost)
                )
        except _FAILURES_OF_THE_DATA:
            cost, prints_alone = 0, False
        group = _WHOLE
        if check.session_id in self._named_both_ways:
            group = None if self._names_no_session(check) else check.session
        self._costs.add(check.session_id, cost, prints_alone=prints_alone, group=group)

    @staticmethod
    def _names_no_session(check: Any) -> bool:
        """Whether the row's records name no session on the record itself, whichever resource
        names one for them: the group `Session None` of the report."""
        return check.session in (None, _SESSION_READ_PAST)

    def _left_out_for_their_own_rows(
        self, left_out: frozenset[str]
    ) -> tuple[frozenset[str], frozenset[str]]:
        """The sessions with requests only the resource names for them that `agents --where`
        leaves out for a row of their own, and the sessions judged that way, as `(left out,
        judged)`. Placement is known only once every record has arrived: an asked session in the
        shared group, whether or not a record names it too. A row of such requests is its records
        under its own id, so it is judged as `agents` judges the session alone, whoever shares the
        row key with it: a model it cannot compare, or one of the six figures it cannot add up,
        takes the session and all its rows. A session named both ways is judged on those requests
        alone here, because the requests its records name are judged with their own group
        (`_matches_session_by_session`). The rows are read a row at a time and only the ids are
        kept. A session already left out is not judged again."""
        judged = frozenset(self._in_the_shared_group & (self._matched - left_out))
        if not judged:
            return frozenset(), judged
        taken = {
            check.session_id
            for check in self._session_rows.checks()
            if check.session_id in judged
            and self._names_no_session(check)
            and check.leaves_the_session_out()
        }
        return frozenset(taken), judged

    def _stopped_by_other_sessions(self, stopped: bool) -> bool:
        """Whether `stopped`, or an unasked session, stops `agents` for every session."""
        if not self._reading_past:
            for check in self._others.checks():
                check.validate_models()
                stopped = stopped or check.stops_agents()
            return stopped
        # A session of the other rows is left out by `agents` when a row of it holds text and a
        # number, or a figure it cannot add up, and then stops nothing; one that is not left out
        # stops `agents` for every session when a row of it holds a value too large for a float.
        # Only the rows that decide either are kept, a session at a time. A row that names no
        # session on its record belongs to the one group `None`, which every session named on the
        # resource shares; the group is judged whole, from its complete rows, by `matches`.
        for check in self._others.checks():
            if check.session is None:
                self._note_the_failure_of_a_shared_row(check)
            elif self._numeric_session or check.leaves_the_session_out() or check.stops_agents():
                self._verdicts.add((check.session,), check)
        for verdict in self._verdicts.checks():
            stopped = stopped or verdict.stops_the_command()
        return stopped

    def _note_the_failure_of_a_shared_row(self, check: Any) -> None:
        """Keep what building this part of a shared row raises, and whether it stops `agents` by
        itself, for the lookup that stays where `agents` stops; the shared group's own verdict is
        `_shared_group_verdict`'s."""
        self._a_shared_part_stops = self._a_shared_part_stops or check.stops_agents()
        try:
            check.validate_models()
        except _FAILURES_OF_THE_DATA as failure:
            self._shared_failure = self._shared_failure or self._data_failure or failure

    def _shared_group_verdict(self) -> _SessionVerdict:
        """What `agents` does with the shared group, taken from its complete rows a row at a time:
        whether it leaves the group out for a row of it, and whether a row of it stops `agents`. A
        constant amount is kept, whatever the group holds. A row that cannot be built is a verdict
        and not a failure; a store that cannot be read raises."""
        verdict = _SessionVerdict()
        for check in self._shared_rows.checks():
            verdict.add(check)
        return verdict

    def _names_left_out_with_their_equals(self) -> set[str]:
        """Every name of a session `agents` leaves out for rows of its own, asked or not. A session
        equal in Python to one it leaves out is left out with it, so each of its spellings is
        named. A spelling that a session `agents` keeps goes by too (the text `7` beside the number
        `7`, two sessions of one spelling) is not left out: `agents --where` shows that one. A
        session named both ways is the exception, because it is judged on all its own requests and
        `agents` names it left out for either spelling. Only a stream that names a session by a
        number holds such equals to find, and only there does every session have a verdict."""
        names: set[str] = set()
        kept: set[str] = set()
        if not self._numeric_session:
            return names
        for verdict in self._verdicts.checks():
            (names if verdict.left_out else kept).update(verdict.session_ids)
        return names - (kept - self._named_both_ways)

    def matches(self) -> tuple[str, ...]:
        """The matched ids in the order they were asked, once every row has been judged; raises
        what the read held, so no match is ever published from a failed fold. Reading past, a
        session `agents` leaves out is left out of the answer alone, and so are the sessions named
        only on the resource when `agents` leaves the shared group out; not reading past, an asked
        row `agents` cannot build raises, as the lookup did before."""
        self._held.release()
        if self._reading_past:
            return self._matches_session_by_session()
        # Something that stops `agents` for every session stops it for a session whose costs are
        # all zero too, so no session's costs are what stop it, and none is left out for them.
        stopped = self._other_key_failed
        for check in self._rows.checks():
            check.validate()
            stopped = stopped or check.stops_agents()
        self.stopped = self._stopped_by_other_sessions(stopped)
        for check in self._session_rows.checks():
            self._add_session_row_cost(check, frozenset())
        left_out = frozenset() if self.stopped else self._costs.failing_sessions()
        return tuple(
            session_id
            for session_id in self._asked
            if session_id in self._matched and session_id not in left_out
        )

    def _matches_session_by_session(self) -> tuple[str, ...]:
        """The reading-past answer: each asked session is judged on the rows of its own, so a
        session `agents` leaves out is left out alone. The first failure of the data that an asked
        row would have raised is kept for `raise_the_failure_of_a_stopped_stream`, which a stream
        `agents` stops on still gets. The rows that name no session on the record are judged apart,
        as one group, from their complete rows: a group `agents` leaves out stops nothing and takes
        the sessions named only on the resource with it, never one named on its records."""
        stopped = self._other_key_failed
        left_out: set[str] = set()
        stopping: set[str] = set()
        self._named_both_ways = frozenset(
            self._in_the_shared_group & self._named_on_a_record & self._matched
        )
        for check in self._rows.checks():
            try:
                check.validate()
            except _FAILURES_OF_THE_DATA as failure:
                if check.session is None:
                    self._shared_failure = self._shared_failure or self._data_failure or failure
                else:
                    self._data_failure = self._data_failure or failure
            if check.session is None:
                self._a_shared_part_stops = self._a_shared_part_stops or check.stops_agents()
                continue
            if self._numeric_session:
                # Judged by its session's verdict and not by its spelling, which a session of
                # another kind can share: the text `7` left out does not stop the number `7` kept.
                self._verdicts.add((check.session,), check)
                continue
            if check.leaves_the_session_out():
                left_out.update(check.session_ids)
            if check.stops_agents():
                stopping.update(check.session_ids)
        for check in self._numeric_rows.checks():
            self._verdicts.add((check.session,), check)
        stopped = self._stopped_by_other_sessions(stopped)
        group = self._shared_group_verdict()
        # Where only the whole row stops `agents`, the lookup before this judgement read on, and
        # where `agents` stops that answer stays. A part that stops it alone and a whole that does
        # not is a row `agents` finishes, as cancelling costs make it.
        stopped = stopped or (group.stops_the_command() and self._a_shared_part_stops)
        left_out |= self._names_left_out_with_their_equals()
        if group.left_out:
            # The group is left out, and the sessions that are only in it go with it. One that also
            # names itself on a record is judged on its own requests instead, those the resource
            # names for it as well as those its records name.
            left_out |= self._in_the_shared_group - self._named_on_a_record
        # A session left out stops nothing, wherever the row that would stop `agents` sits.
        self.stopped = stopped or bool(stopping - left_out)
        kept_out = frozenset(left_out)
        own_rows_judged: frozenset[str] = frozenset()
        if not self.stopped:  # where `agents` stops, the answer stays the one the lookup gave
            taken, own_rows_judged = self._left_out_for_their_own_rows(kept_out)
            kept_out |= taken
        for check in self._session_rows.checks():
            self._add_session_row_cost(check, kept_out, own_rows_judged)
        costing = frozenset() if self.stopped else self._costs.failing_sessions()
        return tuple(
            session_id
            for session_id in self._asked
            if session_id in self._matched
            and session_id not in kept_out
            and session_id not in costing
        )

    def raise_the_failure_of_a_stopped_stream(self) -> None:
        """Raise the first failure of the data that a row held, as the lookup raised it before a
        session `agents` leaves out was left out alone: a row of the shared group first, as it was
        met first. Called only where `agents` stops, which is the answer that stays."""
        failure = self._shared_failure or self._data_failure
        if failure is not None:
            raise failure


class _PointerFold:
    """The two readings of one stream, taken from one read of it: the lookup that reads past what
    `agents` reads past, and the lookup as it was before. The first answers, except on a stream
    `agents` stops on for a reason it cannot read past (a single value too large for a float): the
    pointer there is the one the lookup gave before, a held failure included, and nothing is added
    to it. Both are bounded by the asked ids, each in scratch files of its own."""

    def __init__(self, reading_past: _SessionRowFold, before: _SessionRowFold) -> None:
        self._reading_past = reading_past
        self._before = before

    def add_line(self, raw_line: str) -> None:
        self._reading_past.add_line(raw_line)
        self._before.add_line(raw_line)

    def close(self) -> None:
        _close_all(self._reading_past, self._before)

    def matches(self) -> tuple[str, ...]:
        answer = self._reading_past.matches()
        if self._reading_past.stopped:
            self._reading_past.raise_the_failure_of_a_stopped_stream()
        self._before.release_a_failed_store()
        return self._before.matches() if self._reading_past.stopped else answer


def _close_all(*stores: Any) -> None:
    """Close every store, each one even when an earlier one fails to; raise the first failure. A
    store a fold does not keep is `None` and is passed over."""
    first: Exception | None = None
    for store in stores:
        if store is None:  # a fold that keeps no such store
            continue
        try:
            store.close()
        except Exception as failure:
            first = first or failure
    if first is not None:
        raise first


def _scratch_fold(
    asked: tuple[str, ...], scratch: Path, *, reading_past: bool, prefix: str
) -> _SessionRowFold:
    """A fold over stores of its own in the scratch directory, their files named with `prefix`."""
    return _SessionRowFold(
        asked,
        rows=_ScratchRowChecks(scratch, f"{prefix}{_ROWS_FILE}"),
        others=_ScratchRowChecks(scratch, f"{prefix}{_OTHER_ROWS_FILE}"),
        session_rows=_ScratchRowChecks(scratch, f"{prefix}{_SESSION_ROWS_FILE}"),
        verdicts=_ScratchRowChecks(scratch, f"{prefix}{_VERDICTS_FILE}", _SessionVerdict),
        numeric_rows=_ScratchRowChecks(scratch, f"{prefix}{_NUMERIC_ROWS_FILE}"),
        shared_rows=(
            _ScratchRowChecks(scratch, f"{prefix}{_SHARED_ROWS_FILE}") if reading_past else None
        ),
        costs=_CostOrder(scratch, asked, f"{prefix}{_COSTS_FILE}"),
        reading_past=reading_past,
    )


def _agent_session_matches(session_ids: Any, reader: stream_usage.Reader) -> tuple[str, ...]:
    """`stream_usage.agent_session_matches`: the asked ids `agents --where session.id=` would show
    a row for, in the order first asked, `()` for no ids (before any file or scratch is touched) and
    for a stream that was not read. The rows' state lives in a scratch directory the port hands out
    and removes before the answer is published, on every exit, and a cleanup that fails raises.
    A session `agents` leaves out for rows of its own is left out of the answer alone, and the
    other asked sessions keep their place. A failure while reading, deciding or cleaning up is a
    genuine one: it raises, with nothing published, and no partial answer. Lists and objects that
    `agents` reads past, and sessions it leaves out, stop nothing; on a stream it stops on all the
    same (a single value too large for a float, or a row key it cannot build), the answer is the
    one the lookup gave before, a raised failure of the data included."""
    asked = tuple(dict.fromkeys(session_ids))
    if not asked:
        return ()
    files = reader.files
    with files.temporary_directory() as scratch:
        directory = Path(scratch)
        fold = _PointerFold(
            _scratch_fold(asked, directory, reading_past=True, prefix=""),
            _scratch_fold(asked, directory, reading_past=False, prefix="before_"),
        )
        try:
            logs = files.fold_outcome(reader.directory / stream_usage.LOGS_FILE, lambda: fold)
            matches = () if logs.state is not stream_usage.ReadState.READ else logs.fold.matches()
        finally:
            fold.close()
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
    source_lines = 0
    for line in outcome.lines:
        fold.add_line(line)
        source_lines += bool(line.strip())
    return _FoldOutcome(state=stream_usage.ReadState.READ, fold=fold, source_lines=source_lines)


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



# ── Which models a command cannot use: the policy, the evidence and the projection ────────────────


class _ModelPolicy(str, Enum):
    """Which `model` values a command reads past. `AGENTS_TEXT` is the per-agent text table: every
    structured model, and every non-text scalar one on a record the `--where` selects.
    `AGENTS_JSON` and `CHECK` read past structured models only. A `str` as well, so the spelling
    `"check"` is the member `CHECK`. Private: no caller outside the commands names one."""

    AGENTS_TEXT = "agents-text"
    AGENTS_JSON = "agents-json"
    CHECK = "check"


def _checked_policy(policy: _ModelPolicy | str | None) -> _ModelPolicy | None:
    """The policy `policy` names, `None` for the legacy path; a value that is none of the three
    raises `ValueError`."""
    if policy is None:
        return None
    try:
        return _ModelPolicy(policy)
    except ValueError:
        values = [member.value for member in _ModelPolicy]
        raise ValueError(f"model_policy must be one of {values}, not {policy!r}") from None


_SCALAR_MODEL_TYPES = (bool, int, float)  # a bool is a scalar, as `_ModelKinds` takes it
_TEXT_SEEN, _SCALAR_SEEN = 1, 2


class _ModelEvidence:
    """The first read of a stream under a policy: which sessions hold, in one unprefixed row, both
    a text model and a non-text scalar one. That is a fact about the whole stream, so no record can
    be projected before the read is over. Structured models are ignored here, as the rule that
    leaves such a session out ignores them. What is kept is a few flags for each row that holds a
    text or scalar model, never a line, a record or a model value."""

    __slots__ = ("_rows", "_sessions", "_project")

    def __init__(
        self,
        project: Callable[[stream_usage.LogRecord], stream_usage.LogRecord] | None = None,
    ) -> None:
        self._rows: dict[tuple, int] = {}
        self._sessions: set[Any] = set()
        # What every record is read through first: the edited view, when the command asks for one.
        self._project = project

    def add_line(self, line: str) -> None:
        """Best-effort: a line that does not parse adds no evidence. The report fold parses it
        again from the replay, and reports it there as it always has."""
        try:
            records = stream_usage.read_log_lines([line]).records
        except Exception:  # raised again where the report folds the line, which reports it
            return
        for record in records:
            self._add_record(record if self._project is None else self._project(record))

    def _add_record(self, record: stream_usage.LogRecord) -> None:
        attrs = record.record_attrs
        if attrs.get("event.name") != stream_usage.EVENT_API_REQUEST:
            return
        model = attrs.get("model")
        if isinstance(model, str):
            seen = _TEXT_SEEN
        elif isinstance(model, _SCALAR_MODEL_TYPES):
            seen = _SCALAR_SEEN
        else:
            return
        try:
            key = _row_key(record, None)
            seen |= self._rows.get(key, 0)
        except TypeError:  # a key part that cannot be hashed fails where the report fails
            return
        self._rows[key] = seen
        if seen == _TEXT_SEEN | _SCALAR_SEEN:
            self._sessions.add(key[0])

    def exception_sessions(self) -> frozenset:
        """The sessions whose text and scalar models stay: they are left out as they always were."""
        return frozenset(self._sessions)


class _ModelProjection:
    """A record as the command reads it: the same record without a `model` attribute the policy
    reads past. The decision is taken on the record as received, with the `--where` and prefix the
    command was given; what the fold selects and groups on afterwards is the record this returns,
    so a filter or a comparison on `model` sees what the same file with the attribute deleted would
    show. The record is a copy and never altered, and a record that is not a request, or whose
    model is text, absent or one the policy keeps, is returned as it is.

    It also remembers which sessions a model was removed from on a record the `--where` selects,
    as received and as returned: the identities and nothing else, so what it holds is bounded by
    the sessions and never grows with the records or the size of a model."""

    __slots__ = ("_policy", "_where", "_prefix", "_exception_sessions", "_named")

    def __init__(
        self,
        policy: _ModelPolicy | str,
        *,
        where: tuple[tuple[str, str], ...],
        prefix: str | None,
        exception_sessions: frozenset = frozenset(),
    ) -> None:
        checked = _checked_policy(policy)
        assert checked is not None, "a projection needs a policy"
        self._policy = checked
        self._where = where
        self._prefix = prefix
        self._exception_sessions = exception_sessions
        self._named: dict[Any, None] = {}  # the sessions, in the order each was first named

    def __call__(self, record: stream_usage.LogRecord) -> stream_usage.LogRecord:
        attrs = record.record_attrs
        if attrs.get("event.name") != stream_usage.EVENT_API_REQUEST:
            return record
        model = attrs.get("model")
        if model is None or isinstance(model, str):
            return record
        selected = bool(
            stream_usage.api_request_records((record,), self._where, prefix=self._prefix)
        )
        if isinstance(model, _SCALAR_MODEL_TYPES) and not (
            self._policy is _ModelPolicy.AGENTS_TEXT
            and selected
            and not self._is_exception(record)
        ):
            return record  # a scalar is read past only in the text table, and on a selected record
        projected = replace(
            record, record_attrs={key: value for key, value in attrs.items() if key != "model"}
        )
        # Named only for a request the report counts: a `--where` on the model selects the record
        # as received and not once its model is gone, so the report holds nothing of it.
        if selected and stream_usage.api_request_records(
            (projected,), self._where, prefix=self._prefix
        ):
            self._name(record)
        return projected

    def named(self) -> tuple:
        """The native identity of each session a model was removed from on a selected record,
        `None` for requests that carry none, in the order each was first named."""
        return tuple(self._named)

    def _name(self, record: stream_usage.LogRecord) -> None:
        try:
            self._named.setdefault(record.record_attrs.get(_SESSION_ID_KEY), None)
        except TypeError:  # a session id that cannot be hashed fails where the report fails
            pass

    def _is_exception(self, record: stream_usage.LogRecord) -> bool:
        try:
            return record.record_attrs.get(_SESSION_ID_KEY) in self._exception_sessions
        except TypeError:  # a session id that cannot be hashed is no session's
            return False



# ── Which row keys a command cannot use: the edited record and what was removed ───────────────

_ROW_KEYS = ("session.id", "workflow.run_id", "query_source", "agent.name")  # the notice order


class _RowKeyProjection:
    """A record as a command that opts in reads it: the same `api_request` record without a row key
    (`_ROW_KEYS`) whose value is a list or an object, however its envelope held it. Text, numbers,
    booleans, an absent key and a value that decodes to nothing stay, and so does every other
    attribute, every other event and the resource attributes. The record is never altered: a
    record with nothing to remove is returned as it is, otherwise a copy is.

    It also remembers which keys it removed from which session, as that session reads once the key
    is gone (`None` where `session.id` itself was removed): a four-key membership for each session
    and nothing for each request, so what it holds is bounded by the sessions. Every pass over the
    stream records the same removals, so a repeated pass changes nothing."""

    __slots__ = ("_removed",)

    def __init__(self) -> None:
        self._removed: dict[Any, int] = {}  # effective session -> a bit for each key removed

    def __call__(self, record: stream_usage.LogRecord) -> stream_usage.LogRecord:
        attrs = record.record_attrs
        if attrs.get("event.name") != stream_usage.EVENT_API_REQUEST:
            return record
        structured = [key for key in _ROW_KEYS if isinstance(attrs.get(key), (list, dict))]
        if not structured:
            return record
        projected = replace(
            record,
            record_attrs={key: value for key, value in attrs.items() if key not in structured},
        )
        session = projected.record_attrs.get(_SESSION_ID_KEY)
        bits = self._removed.get(session, 0)
        for key in structured:
            bits |= 1 << _ROW_KEYS.index(key)
        self._removed[session] = bits
        return projected

    def keys_not_used(self, left_out: frozenset = frozenset()) -> tuple[str, ...]:
        """The keys removed from a session outside `left_out`, each once, in `_ROW_KEYS` order."""
        seen = 0
        for session, bits in self._removed.items():
            if session not in left_out:
                seen |= bits
        return tuple(key for index, key in enumerate(_ROW_KEYS) if seen & (1 << index))


# What the pointer lookup reads past on a record, asked session or not: a row key and a model whose
# value is a list or an object, as `agents` reads them past.
_STRUCTURED = (*_ROW_KEYS, "model")


def _without_structured_values(record: stream_usage.LogRecord) -> stream_usage.LogRecord:
    """An `api_request` record as `agents` reads it for the pointer lookup: without each of
    `_STRUCTURED` whose value is a list or an object. Those are read past, so a structured model
    contributes no model and a structured key no part of its row's key. Nothing is remembered
    about what was removed. A record with nothing to remove is returned as it is, otherwise a copy
    is, and the received record is never altered."""
    attrs = record.record_attrs
    if attrs.get("event.name") != stream_usage.EVENT_API_REQUEST:
        return record
    structured = [key for key in _STRUCTURED if isinstance(attrs.get(key), (list, dict))]
    if not structured:
        return record
    return replace(
        record, record_attrs={key: value for key, value in attrs.items() if key not in structured}
    )


# ── Which labels a command cannot use: the edited record and what was removed ─────────────────


class _LabelProjection:
    """A record as a command that opts in reads it: the same `api_request` record without a label
    of the chosen prefix whose value is a list or an object. A label's value is the record's own
    when the record carries the key and the resource's otherwise, as a report reads it; one that is
    structured is removed from both mappings, so the resource's value cannot take its place. Text,
    numbers, booleans, an absent value and a label under another prefix stay, and so does every
    other attribute and event. The record is never altered: a record with nothing to remove is
    returned as it is, otherwise a copy is.

    The decision is taken on the record as received, so it holds after the row-key edit has taken
    the record-side value of a key that is also a label. What it remembers is for each session, as
    the report reads it, the distinct labels removed from a request the report counts: bounded by
    the sessions and the label names, never by the records or the size of a value."""

    __slots__ = ("_prefix", "_named")

    def __init__(self, prefix: str) -> None:
        self._prefix = prefix
        self._named: dict[Any, set[str]] = {}  # effective session -> the labels removed there

    def removed_from(self, record: stream_usage.LogRecord) -> tuple[str, ...]:
        """The labels of `record` the report would read as a list or an object."""
        if record.record_attrs.get("event.name") != stream_usage.EVENT_API_REQUEST:
            return ()
        keys = {*record.record_attrs, *record.resource_attrs}
        return tuple(
            key
            for key in keys
            if isinstance(key, str)
            and stream_usage._is_label(key, self._prefix)
            and isinstance(stream_usage._attr(record, key), (list, dict))
        )

    def without(
        self, record: stream_usage.LogRecord, removed: tuple[str, ...]
    ) -> stream_usage.LogRecord:
        """`record` without the `removed` labels in either mapping: the record itself when none."""
        if not removed:
            return record
        return replace(
            record,
            record_attrs={k: v for k, v in record.record_attrs.items() if k not in removed},
            resource_attrs={k: v for k, v in record.resource_attrs.items() if k not in removed},
        )

    def __call__(self, record: stream_usage.LogRecord) -> stream_usage.LogRecord:
        return self.without(record, self.removed_from(record))

    def note(self, session: Any, removed: tuple[str, ...]) -> None:
        """`removed` came off a request the report counts, of `session`."""
        self._named.setdefault(session, set()).update(removed)

    def names(self, left_out: frozenset = frozenset()) -> tuple[str, ...]:
        """The labels removed from a session outside `left_out`, each once, by code point."""
        seen: set[str] = set()
        for session, labels in self._named.items():
            if session not in left_out:
                seen |= labels
        return tuple(sorted(seen))


# ── Which subagent keys a command cannot use: the edited record and what was removed ───────────

_SUBAGENT_KEYS = ("session.id", "agent_type")  # the notice order


class _SubagentKeyProjection:
    """A record as a command that opts in reads it: the same `subagent_completed` record without a
    key of `_SUBAGENT_KEYS` whose value, among the record's own attributes, is a list or an object.
    The resource's value for the key is no substitute, and the record and its figures stay, so the
    subagent table groups it under `None` as it groups a record that carries none. Every other
    attribute and event stays, and the record is never altered.

    It also remembers which keys it removed, as one bit for each, whatever the request selection
    and however many records repeat the value."""

    __slots__ = ("_removed",)

    def __init__(self) -> None:
        self._removed = 0

    def __call__(self, record: stream_usage.LogRecord) -> stream_usage.LogRecord:
        attrs = record.record_attrs
        if attrs.get("event.name") != stream_usage.EVENT_SUBAGENT_COMPLETED:
            return record
        structured = [key for key in _SUBAGENT_KEYS if isinstance(attrs.get(key), (list, dict))]
        if not structured:
            return record
        for key in structured:
            self._removed |= 1 << _SUBAGENT_KEYS.index(key)
        return replace(
            record,
            record_attrs={key: value for key, value in attrs.items() if key not in structured},
        )

    def keys_not_used(self) -> tuple[str, ...]:
        """The keys removed from any record, each once, in `_SUBAGENT_KEYS` order."""
        return tuple(
            key for index, key in enumerate(_SUBAGENT_KEYS) if self._removed & (1 << index)
        )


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


# The entry state for `metrics.jsonl` left unread beside absent logs while something may be at its
# path. It names an entry only: no `ReadState` member is added for it.
_NOT_READ_WITHOUT_REQUESTS = "not_read_without_requests"


def _not_read(name: str, outcome: _FoldOutcome) -> dict[str, Any]:
    """The coverage entry for the file `name` whose read came to `outcome`: its state, and the
    system's reason, which an absent file has none of."""
    absent = outcome.state is stream_usage.ReadState.NOTHING_RECEIVED
    return {
        "file": name,
        "state": outcome.state.value,
        "reason": None if absent else outcome.reason,
    }


class _AgentsAttempt:
    """What `agents` and `check` read one stream through. `original` is the report
    `read_report_result` gives, or the failure it raises; the source log is read once for it, and
    every logical line is kept in scratch storage so that the same input can be read again without
    opening the source twice.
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
        model_policy: _ModelPolicy | None = None,
        omit_structured_row_keys: bool = False,
        omit_structured_group_keys: bool = False,
    ) -> None:
        self._reader: stream_usage.Reader | None = reader
        self._replay_path = scratch / _REPLAY_FILE
        self._prefix = prefix
        self._where = where
        self._comparison = comparison
        self._policy = model_policy
        # The edited view of a record, when the command opts in: it comes first in every pass.
        self._row_keys = _RowKeyProjection() if omit_structured_row_keys else None
        # The group keys a command also reads past: a label is only read when a prefix is chosen.
        self._labels = (
            _LabelProjection(prefix) if omit_structured_group_keys and prefix is not None else None
        )
        self._subagent_keys = _SubagentKeyProjection() if omit_structured_group_keys else None
        self._group_keys = omit_structured_group_keys
        self._projection: _ModelProjection | None = None
        self._models_not_used: tuple = ()
        self._agent_types: tuple = ()
        self._agent_type_sessions: tuple = ()
        self._reported = False  # set once a report has been produced, never before
        self._logs: _FoldOutcome | None = None
        self._metrics: _FoldOutcome | None = None
        self._counted_metrics: _FoldOutcome | None = None
        self._metrics_missing: bool | None = None
        self._source_unsettled = False

    def _read(self, name: str, new_fold: Any) -> _FoldOutcome:
        """A completed source outcome; coverage stays unavailable if this call raises."""
        reader = self._reader
        assert reader is not None, "the attempt is closed"
        self._source_unsettled = True
        outcome = _reading_through(reader.files)(reader.directory / name, new_fold)
        self._source_unsettled = False
        return outcome

    def _logs_outcome(self) -> _FoldOutcome:
        if self._logs is None:
            writer = _ReplayWriter(self._replay_path)
            capture: list[_CapturingFold] = []

            def new_fold() -> _CapturingFold:
                capture.append(_CapturingFold(self._first_read_fold(), writer))
                return capture[0]

            try:
                outcome = self._read(stream_usage.LOGS_FILE, new_fold)
            finally:
                writer.close()
            if outcome.state is stream_usage.ReadState.READ:
                if capture[0].failure is not None:
                    raise capture[0].failure
                outcome = _FoldOutcome(
                    state=outcome.state,
                    fold=self._report_fold_of(capture[0].fold),
                    source_lines=outcome.source_lines,
                )
            self._logs = outcome
        return self._logs

    def _first_read_fold(self) -> Any:
        """What the source's one read feeds: the report itself on the legacy path, and under a
        policy only the evidence the projection needs, the report being folded from the replay once
        the read is over."""
        if self._policy is None:
            return _ReportFold(
                prefix=self._prefix,
                where=self._where,
                comparison=self._comparison,
                project=self._view(),
            )
        return _ModelEvidence(project=self._editing_only())

    def _report_fold_of(self, first_read: Any) -> _ReportFold:
        if self._policy is None:
            return first_read
        self._projection = _ModelProjection(
            self._policy,
            where=self._where,
            prefix=self._prefix,
            exception_sessions=first_read.exception_sessions(),
        )
        return self._folded_replay()

    def _folded_replay(self, excluded: frozenset = frozenset()) -> _ReportFold:
        """A fresh report fold over every replayed line, through the projection when there is one,
        with the requests of `excluded` sessions left out."""
        fold = _ReportFold(
            prefix=self._prefix,
            where=self._where,
            comparison=self._comparison,
            excluded_sessions=excluded,
            project=self._view(),
        )
        for line in self.replay():
            fold.add_line(line)
        return fold

    def _edit(self, record: stream_usage.LogRecord) -> tuple[stream_usage.LogRecord, tuple]:
        """`record` through the edits the command opted in to, with the labels it removed. Which
        labels go is decided on the record as received; the row-key edit comes first so that it
        sees every key the record held, and the labels are taken out of its result."""
        removed = () if self._labels is None else self._labels.removed_from(record)
        if self._row_keys is not None:
            record = self._row_keys(record)
        if removed:
            record = self._labels.without(record, removed)
        if self._subagent_keys is not None:
            record = self._subagent_keys(record)
        return record, removed

    def _editing(self) -> bool:
        return not (self._row_keys is None and self._labels is None and self._subagent_keys is None)

    def _editing_only(self) -> Callable[[stream_usage.LogRecord], stream_usage.LogRecord] | None:
        """The edits alone, naming nothing: what the first read of a stream under a policy feeds,
        before the model view that decides which requests the report counts exists."""
        if not self._editing():
            return None
        return lambda record: self._edit(record)[0]

    def _view(self) -> Callable[[stream_usage.LogRecord], stream_usage.LogRecord] | None:
        """What every replayed record is read through: the edits first, then the model view, so
        the model rules see the identity the edited record has. A label is named from the record
        this returns, the one the report selects on. None when there is neither edit nor model
        view, so every other caller folds the records as they were received."""
        models = self._projection
        if not self._editing():
            return models

        def view(record: stream_usage.LogRecord) -> stream_usage.LogRecord:
            edited, removed = self._edit(record)
            counted = edited if models is None else models(edited)
            if removed:
                self._name_labels(counted, removed)
            return counted

        return view

    def _name_labels(self, record: stream_usage.LogRecord, removed: tuple[str, ...]) -> None:
        if not stream_usage.api_request_records((record,), self._where, prefix=self._prefix):
            return
        try:
            self._labels.note(record.record_attrs.get(_SESSION_ID_KEY), removed)
        except TypeError:  # a session id that cannot be hashed fails where the report fails
            pass

    def metrics(self) -> _FoldOutcome:
        if self._metrics is None:
            omit = self._group_keys

            def new_fold() -> _MetricFold:
                return _MetricFold(omit_structured_session=omit)

            self._metrics = self._read(stream_usage.METRICS_FILE, new_fold)
        return self._metrics

    def coverage(self) -> dict[str, Any] | None:
        """What the attempt read, whole: a fresh mapping the caller owns, once a source outcome has
        settled, holding `files_read`, `records_read` (the non-blank lines of the files read, less
        their unreadable lines), `files_not_read` (each entry `{file, state, reason}`, `logs.jsonl`
        before `metrics.jsonl`, `reason` `None` where the file has none to give) and
        `unreadable_records`. `None` before an outcome, after a source call that raised, and after
        close. Answered from the outcomes the attempt already holds, so a repeat reads nothing
        again. Beside logs that could not be read, `metrics.jsonl` is read once by
        `_MetricLineCount`; beside absent logs it is not read at all, and its entry says whether
        nothing is there or the file was left alone. A file that fails on open, in the middle or on
        close counts as not read and adds neither a record nor an unreadable line."""
        logs = self._logs
        if self._reader is None or logs is None or self._source_unsettled:
            return None
        read: list[tuple[int, int]] = []  # (non-blank lines, unreadable lines) of each file read
        not_read: dict[str, dict[str, Any]] = {}
        if logs.state is stream_usage.ReadState.READ:
            read.append((logs.source_lines, logs.fold.skipped_lines))
            metrics = self.metrics()
            if metrics.state is stream_usage.ReadState.READ:
                read.append((metrics.source_lines, metrics.fold.skipped))
            else:
                not_read[stream_usage.METRICS_FILE] = _not_read(stream_usage.METRICS_FILE, metrics)
        else:
            not_read[stream_usage.LOGS_FILE] = _not_read(stream_usage.LOGS_FILE, logs)
            if logs.state is stream_usage.ReadState.NOTHING_RECEIVED:
                not_read[stream_usage.METRICS_FILE] = self._metrics_left_unread()
            else:
                if self._counted_metrics is None:
                    self._counted_metrics = self._read(stream_usage.METRICS_FILE, _MetricLineCount)
                counted = self._counted_metrics
                if counted.state is stream_usage.ReadState.READ:
                    read.append((counted.source_lines, counted.fold.skipped))
                else:
                    not_read[stream_usage.METRICS_FILE] = _not_read(
                        stream_usage.METRICS_FILE, counted
                    )
        return {
            "files_read": len(read),
            "records_read": sum(lines - unreadable for lines, unreadable in read),
            "files_not_read": [
                not_read[name]
                for name in (stream_usage.LOGS_FILE, stream_usage.METRICS_FILE)
                if name in not_read
            ],
            "unreadable_records": sum(unreadable for _, unreadable in read),
        }

    def _metrics_left_unread(self) -> dict[str, Any]:
        """The entry for `metrics.jsonl` beside absent logs: never opened, so it has no reason from
        the system. It is `nothing_received` where inspecting the path establishes that nothing is
        there, and `not_read_without_requests` otherwise, whatever is at the path: the file is not
        judged readable or not. The one presence question is asked once, through the port's own
        `is_missing`; a port that has none establishes nothing."""
        if self._metrics_missing is None:
            reader = self._reader
            is_missing = getattr(reader.files, "is_missing", None)
            self._metrics_missing = bool(
                is_missing is not None and is_missing(reader.directory / stream_usage.METRICS_FILE)
            )
        state = "nothing_received" if self._metrics_missing else _NOT_READ_WITHOUT_REQUESTS
        return {"file": stream_usage.METRICS_FILE, "state": state, "reason": None}

    @property
    def models_not_used(self) -> tuple:
        """The sessions whose requests the most recent report counts, though some of their models
        were read past, as their native `session.id` (`None` for requests that carry none),
        ordered by the text each prints as and, among equal texts, as they first arrived. Empty
        until a report is produced, after the attempt is closed, and when there is no policy. A
        session the report leaves out is never named."""
        return self._models_not_used

    def row_keys_not_used(self, left_out_session_ids: frozenset = frozenset()) -> tuple[str, ...]:
        """The row keys removed from the records the stream holds, each once, in the order of
        `_ROW_KEYS`, leaving out a key removed only from sessions in `left_out_session_ids` (their
        native `session.id`, `None` for requests that carry none: the sessions the report names as
        left out, which is not the same set as the sessions it excluded). Empty until a report is
        produced, when the option is off, on a source that was not read, and after the attempt is
        closed. A tuple the caller owns."""
        if not self._reported or self._row_keys is None:
            return ()
        return self._row_keys.keys_not_used(left_out_session_ids)

    def labels_not_used(self, left_out_session_ids: frozenset = frozenset()) -> tuple[str, ...]:
        """The labels removed from a request the most recent report counts, each once, as the
        stream spells them, by Unicode code point, leaving out a label removed only from sessions in
        `left_out_session_ids` (their native `session.id`, `None` for requests that carry none: the
        sessions the report names as left out). Empty until a report is produced, when the option
        is off, with no prefix, on a source that was not read, and after the attempt is closed. A
        tuple the caller owns."""
        if not self._reported or self._labels is None:
            return ()
        return self._labels.names(left_out_session_ids)

    @property
    def subagent_keys_not_used(self) -> tuple[str, ...]:
        """The `subagent_completed` keys, `session.id` before `agent_type`, removed from any record
        the stream holds, whatever the options and the sessions left out. Empty until a report is
        produced, when the option is off, on a source that was not read, and after the attempt is
        closed. A tuple the caller owns."""
        if not self._reported or self._subagent_keys is None:
            return ()
        return self._subagent_keys.keys_not_used()

    @property
    def agent_types_not_used(self) -> tuple:
        """The numeric agent types, as the stream holds them, of every session: the values `check`
        prints no row for. Each once, by value; two values equal to each other are named by the
        one read first. Taken from the fold that produced the report returned, so an original and
        a recovered report each publish their own. Empty until a report is produced, when no
        session holds one, on a source that was not read, and after the attempt is closed. A tuple
        the caller owns."""
        return self._agent_types if self._reported else ()

    @property
    def agent_type_sessions_not_used(self) -> tuple[tuple[Any, Any], ...]:
        """One `(session_id, agent_type)` pair, as held, for each numeric completed-agent row, in
        the order `agents` lists those rows. The same fold, and the same emptiness, as
        `agent_types_not_used`. A tuple the caller owns."""
        return self._agent_type_sessions if self._reported else ()

    @property
    def metric_keys_not_used(self) -> tuple[str, ...]:
        """`("session.id",)` when a `claude_code.cost.usage` data point of an admitted metrics line
        was read without a `session.id` that is a list or an object, else `()`. Empty until a
        report is produced, when the option is off, when `metrics.jsonl` was not read in full, and
        after the attempt is closed. A tuple the caller owns."""
        if not self._reported or self._metrics is None or self._metrics.fold is None:
            return ()
        return (_SESSION_ID_KEY,) if self._metrics.fold.session_removed else ()

    def _name_models_not_used(self, excluded: frozenset = frozenset()) -> None:
        if self._projection is None:
            return
        named = (session for session in self._projection.named() if session not in excluded)
        self._models_not_used = tuple(sorted(named, key=str))

    def original(
        self, *, totals_mode: TotalsMode | str = TotalsMode.STRICT
    ) -> stream_usage.ReportResult:
        """`read_report_result`'s answer: the same steps in the same order as `_read_report`.
        `totals_mode` is how its `--compare` sides finish their sums; it can be asked again in
        another mode after a failure, and gives what a first call in that mode would, from the
        source read once and the metrics outcome already held."""
        _checked_mode(totals_mode)
        logs = self._logs_outcome()
        if logs.state is not stream_usage.ReadState.READ:
            return stream_usage.ReportResult(state=logs.state, reason=logs.reason)
        logs.fold.ranked_rows()  # the logs alone settle the rows, before any metric is read
        metrics = self.metrics()
        report = logs.fold.report(
            metrics.fold, metrics.state, metrics.reason, totals_mode=totals_mode
        )
        self._name_models_not_used()
        self._agent_types = logs.fold.numeric_agent_types()
        self._agent_type_sessions = logs.fold.numeric_agent_type_sessions()
        self._reported = True
        return stream_usage.ReportResult(state=stream_usage.ReadState.READ, report=report)

    def recover(
        self, *, for_check: bool = False, totals_mode: TotalsMode | str = TotalsMode.STRICT
    ) -> _Recovery | None:
        """The report rebuilt without the sessions the command cannot put together, with the ones
        to name; `None` when the source could not be read or when no session is in that class, so
        the caller keeps the original failure. The replay is diagnosed, then folded again into a
        fresh report with the diagnosed sessions' requests dropped, beside the metrics outcome the
        original read already holds. A failure outside the class that the rebuild meets raises.
        `for_check` selects `check`'s diagnosis; the default is `agents`'s. The rebuilt report
        finishes its `--compare` sides in `totals_mode`, as `original` does."""
        _checked_mode(totals_mode)
        logs = self._logs_outcome()
        if logs.state is not stream_usage.ReadState.READ:
            return None
        diagnosis = _diagnose(
            self.replay(),
            prefix=self._prefix,
            where=self._where,
            for_check=for_check,
            project=self._view(),
        )
        if not diagnosis.excluded:
            return None
        fold = self._folded_replay(diagnosis.excluded)
        fold.ranked_rows()  # the logs alone settle the rows, before any metric is read
        metrics = self.metrics()
        report = fold.report(metrics.fold, metrics.state, metrics.reason, totals_mode=totals_mode)
        result = stream_usage.ReportResult(state=stream_usage.ReadState.READ, report=report)
        self._name_models_not_used(diagnosis.excluded)
        self._agent_types = fold.numeric_agent_types()
        self._agent_type_sessions = fold.numeric_agent_type_sessions()
        self._reported = True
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
        self._row_keys = None
        self._labels = None
        self._subagent_keys = None
        self._group_keys = False
        self._projection = None
        self._models_not_used = ()
        self._agent_types = ()
        self._agent_type_sessions = ()
        self._reported = False
        self._logs = None
        self._metrics = None
        self._counted_metrics = None
        self._metrics_missing = None
        self._source_unsettled = False


@contextmanager
def _agents_read(
    reader: stream_usage.Reader,
    *,
    prefix: str | None,
    where: tuple[tuple[str, str], ...],
    comparison: tuple[str, str, str] | None,
    model_policy: _ModelPolicy | str | None = None,
    omit_structured_row_keys: bool = False,
    omit_structured_group_keys: bool = False,
) -> Iterator[_AgentsAttempt]:
    """The attempt `agents` and `check` make at one stream. Its scratch storage comes from the
    reader's port and is removed when the `with` ends, on every exit; an error from that storage is
    raised. `model_policy` names which `model` values the command reads past (`_ModelPolicy`); the
    default `None` reads every record as it was received. A value that names no policy is
    refused. `omit_structured_row_keys` reads each `api_request` record without a row key whose
    value is a list or an object (`_RowKeyProjection`), before the model policy and in every pass;
    the default `False` reads every record as it was received. `omit_structured_group_keys` reads
    each `api_request` record without a `--prefix` label whose value is a list or an object
    (`_LabelProjection`) and each `subagent_completed` record without a `session.id` or `agent_type`
    of its own that is a list or an object (`_SubagentKeyProjection`), in the same passes and by
    the same default."""
    policy = _checked_policy(model_policy)
    with reader.files.temporary_directory() as scratch:
        attempt = _AgentsAttempt(
            reader,
            Path(scratch),
            prefix=prefix,
            where=where,
            comparison=comparison,
            model_policy=policy,
            omit_structured_row_keys=omit_structured_row_keys,
            omit_structured_group_keys=omit_structured_group_keys,
        )
        try:
            yield attempt
        finally:
            attempt.close()


# ── Which sessions `agents` and `check` cannot put together ───────────────────────────────────────


@dataclass(frozen=True)
class _LeftOut:
    """One session to name, for `agents` or `check`: its identity as its records carry it (`None`
    for the requests that carry none), the figures that could not be added up in `SUMMED_FIELDS`
    order, and whether its models could not be compared."""

    session_id: Any
    figures_not_added_up: tuple[str, ...]
    models_not_compared: bool


@dataclass(frozen=True)
class _Diagnosis:
    """`excluded` is every session the report must leave out, selected or not; `left_out` is the
    ones among them to name: for `agents` the ones the `--where` selects a request of, for `check`
    every one."""

    excluded: frozenset
    left_out: tuple[_LeftOut, ...]


@dataclass(frozen=True)
class _Recovery:
    """What `recover` gives: the report rebuilt without the sessions that could not be put together,
    and the ones among them to name, for the command that asked."""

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

    def cannot_be_added_for_check(self, session_id: Any) -> bool:
        """`check`'s answer: the same, except that a whole-number cost too large for a float is
        left to the metric read for the session `None`, which `check` never lists."""
        if self._oversized:
            return False
        if self._is_cost and session_id is not None:
            return _cannot_be_added(self._total)
        return self.cost() is None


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
    lines: Any,
    *,
    prefix: str | None,
    where: tuple[tuple[str, str], ...],
    for_check: bool = False,
    project: Callable[[stream_usage.LogRecord], stream_usage.LogRecord] | None = None,
) -> _Diagnosis:
    """Diagnose the replayed `lines` against the rules for a session the command cannot put
    together. `for_check` selects `check`'s rules (`_check_diagnosis`), otherwise `agents`'s
    (`_agents_diagnosis`). Rows are the unprefixed rows. A line the parser refuses, and a record
    whose row key cannot be hashed, add nothing: they fail again where the report is rebuilt. With
    `project`, each record is diagnosed as that projection gives it, as the rebuild folds it."""
    rows: dict[tuple, _RowEvidence] = {}
    for line in lines:
        try:
            records = stream_usage.read_log_lines([line]).records
        except Exception:  # raised again by the rebuild, which is where it is reported
            continue
        for record in records:
            if project is not None:
                record = project(record)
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
    return _check_diagnosis(rows) if for_check else _agents_diagnosis(rows)


def _check_diagnosis(rows: dict[tuple, _RowEvidence]) -> _Diagnosis:
    """`check`'s sessions: a figure of one of a session's rows that cannot be added up, or models
    of one row that are text and not text together, in any row of the session. Costs are never
    added across rows, and every session found is named, `None` included."""
    failed: dict[Any, set[int]] = {}
    models: set[Any] = set()
    for key, evidence in rows.items():
        session_id = key[0]
        found = failed.setdefault(session_id, set())
        for index, figure in enumerate(evidence.whole):
            if figure.cannot_be_added_for_check(session_id):
                found.add(index)
        if evidence.models.cannot_be_compared():
            models.add(session_id)
    left_out = tuple(
        _LeftOut(
            session_id=session_id,
            figures_not_added_up=tuple(_FIGURES[index] for index in sorted(found)),
            models_not_compared=session_id in models,
        )
        for session_id, found in failed.items()
        if found or session_id in models
    )
    return _Diagnosis(
        excluded=frozenset(item.session_id for item in left_out), left_out=left_out
    )


def _agents_diagnosis(rows: dict[tuple, _RowEvidence]) -> _Diagnosis:
    """`agents`'s sessions: a figure of one of its rows that cannot be added up, the same figure's
    cost over its shown rows, or models of one row that are text and not text together."""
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
